"""交互式 ANSI 终端 GUI。

顶部常驻状态栏（连接状态、编排状态、插件数量、已加载静态编排数量、受控参数数、脚本数）；
多视图经键盘切换与操作。输入线程读取按键并经 Controller 提交命令，渲染线程每 0.5 秒重绘（读 StatusView）。
Windows 控制台 msvcrt 为主，POSIX termios 回退； stdout 非 TTY 时由 ui 工厂回退到日志界面。
"""

import logging
import os
import select
import shutil
import sys
import threading
import time
from collections import deque
from logging import Formatter, LogRecord
from typing import TYPE_CHECKING, Any

from ..controller import Controller
from ..logging_util import add_handler, colorize_log_parts, get_logger, remove_handler
from ..status import StatusView
from ..terminal import BOLD, CLEAR, CYAN, GREEN, RED, RESET, YELLOW, enable_vt
from .base import LogHandlerBridge, UI

if TYPE_CHECKING:
    from ..core import PluginCore

_VIEW_NAMES: tuple[str, ...] = ("status", "actions", "plugins", "params", "live", "logs")
"""视图名（顺序即编号，对应数字键 1-6）。"""

_VIEW_KEYS: dict[str, str] = {
    "a": "actions",
    "p": "plugins",
    "m": "params",
    "e": "live",
    "l": "logs",
}
"""字母快捷键 → 视图。"""

_WIN_EXT_KEYS: dict[str, str] = {
    "H": "up",
    "P": "down",
    "K": "left",
    "M": "right",
}
"""Windows 扩展键第二字节 → 语义键（↑↓←→）。"""

_HELP_LINES: list[str] = [
    "[按键帮助]",
    "  ↑/↓ 或 j/k   移动选择",
    "  ←/→ 或 Tab   切换视图（1-6 直接切换）",
    "  a/p/m/l/e     切到行动/插件/参数/实时/日志视图",
    "  Enter         执行选中行动 / 卸载选中插件",
    "  s             停止当前行动/脚本",
    "  r             恢复全部受控参数",
    "  R             重连 VTS",
    "  n             输入插件路径加载",
    "  ?             显示/关闭本帮助",
    "  Esc           返回状态视图 / 关闭帮助",
    "  q             退出",
]
"""帮助视图按键说明行。"""


class _NoExcFormatter(Formatter):
    """GUI 日志格式化器：仅消息行，不附加异常堆栈，按统一配色上色。"""

    def format(self, record: LogRecord) -> str:
        """按消息格式化（不含 exc_info/stack_info，含统一配色）。"""
        if not self.usesTime():
            return record.getMessage()
        time_part, level_part, message_part = colorize_log_parts(
            record, self.formatTime(record, self.datefmt), record.getMessage()
        )
        return f"{time_part} {level_part} {message_part}"


def _fit_body(body: list[str], available: int) -> list[str]:
    """把视图正文截断到可用行数内（保留尾部，超出加省略标记行）。

    body: 视图正文行列表

    available: 可用行数
    """
    if available <= 0 or len(body) <= available:
        return body
    if available == 1:
        return body[-1:]
    kept = body[-(available - 1):]
    return [f"… 省略 {len(body) - len(kept)} 行"] + kept


def _read_key_windows() -> str | None:
    """Windows 控制台按键读取（msvcrt，无输入返回 None）。"""
    import msvcrt

    if not msvcrt.kbhit():
        return None
    ch = msvcrt.getwch()
    if ch in ("\x00", "\xe0"):
        return _WIN_EXT_KEYS.get(msvcrt.getwch(), ch)
    if ch == "\x1b":
        return "esc"
    return ch


def _read_key_posix() -> str | None:
    """POSIX 终端按键读取（select + 原始模式，无输入返回 None）。"""
    ready, _, _ = select.select([sys.stdin], [], [], 0.05)
    if not ready:
        return None
    ch = os.read(sys.stdin.fileno(), 1).decode("utf-8", "replace")
    if ch == "\x1b":
        ready, _, _ = select.select([sys.stdin], [], [], 0.05)
        if ready:
            seq = os.read(sys.stdin.fileno(), 2).decode("utf-8", "replace")
            return {"[A": "up", "[B": "down", "[C": "right", "[D": "left"}.get(seq, seq)
        return "esc"
    return ch


def _posix_raw(on: bool) -> None:
    """切换 POSIX 终端原始模式（失败忽略）。"""
    if os.name == "nt":
        return
    import termios

    try:
        fd = sys.stdin.fileno()
        attrs = termios.tcgetattr(fd)
        if on:
            attrs[3] &= ~(termios.ICANON | termios.ECHO)
            attrs[6][termios.VMIN] = 0
            attrs[6][termios.VTIME] = 0
        else:
            attrs[3] |= termios.ICANON | termios.ECHO
        termios.tcsetattr(fd, termios.TCSADRAIN, attrs)
    except Exception:
        pass


class TerminalGUI(UI):
    """交互式 ANSI 终端 GUI。

    core: 插件核心（经控制器提交命令、读状态视图渲染；界面日志等级取 core.config.ui_log_level）
    """

    def __init__(self, core: "PluginCore") -> None:
        self._core = core
        self._controller: Controller = core.controller
        self._status: StatusView = core.status
        self._running = threading.Event()
        self._view = "status"
        self._last_view = "status"
        self._sel = 0
        self._logs: deque[str] = deque(maxlen=60)
        self._logs_lock = threading.Lock()
        self._log_handler = LogHandlerBridge(self._append_log)
        self._log_handler.setFormatter(
            _NoExcFormatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S")
        )
        level = getattr(logging, core.config.ui_log_level.upper(), None)
        if not isinstance(level, int):
            raise ValueError(f"未知日志等级: {core.config.ui_log_level}")
        self._log_handler.setLevel(level)
        self._input_thread: threading.Thread | None = None
        self._render_thread: threading.Thread | None = None
        self._stdout = sys.stdout

    def start(self) -> None:
        """启动输入与渲染线程并挂接日志桥。"""
        self._running.set()
        add_handler(self._log_handler)
        enable_vt()
        _posix_raw(True)
        self._input_thread = threading.Thread(
            target=self._input_loop, name="vtsp-gui-input", daemon=True
        )
        self._render_thread = threading.Thread(
            target=self._render_loop, name="vtsp-gui-render", daemon=True
        )
        self._input_thread.start()
        self._render_thread.start()
        get_logger().info("界面模式: gui")
        self._append_log("GUI 已启动：Tab/1-6 或 a/p/m/l/e 切换视图，q 退出")

    def stop(self) -> None:
        """停止线程、移除日志桥、恢复终端模式。"""
        self._running.clear()
        for thread in (self._input_thread, self._render_thread):
            if thread is not None:
                thread.join(timeout=2.0)
        self._input_thread = None
        self._render_thread = None
        remove_handler(self._log_handler)
        _posix_raw(False)
        get_logger().info("界面已停止")

    def _append_log(self, message: str) -> None:
        """追加一条日志到界面日志区。"""
        with self._logs_lock:
            self._logs.append(message)

    def _input_loop(self) -> None:
        """输入线程：读取按键并处理。"""
        while self._running.is_set():
            try:
                key = _read_key_windows() if os.name == "nt" else _read_key_posix()
            except Exception as exc:
                get_logger().exception("按键读取异常: %s", exc)
                time.sleep(0.1)
                continue
            if key is None:
                time.sleep(0.05)
                continue
            try:
                self._handle_key(key)
            except Exception as exc:
                get_logger().exception("按键处理异常: %s", exc)

    def _render_loop(self) -> None:
        """渲染线程：每 0.5 秒重绘一帧。"""
        while self._running.is_set():
            try:
                self._draw()
            except Exception as exc:
                get_logger().exception("渲染异常: %s", exc)
            time.sleep(0.5)

    def _draw(self) -> None:
        """绘制一帧（状态栏 + 视图 + 帮助栏，正文按终端高度截断）。"""
        lines = [self._status_bar(), self._view_header()]
        lines.extend(_fit_body(self._view_body(), self._body_rows()))
        lines.append(self._help_bar())
        self._stdout.write(CLEAR + "\n".join(lines) + "\n")
        self._stdout.flush()

    def _body_rows(self) -> int:
        """终端高度减去状态栏、标题、帮助栏与光标行后的正文可用行数。"""
        try:
            height = shutil.get_terminal_size().lines
        except (OSError, ValueError):
            height = 24
        return max(1, height - 4)

    def _status_bar(self) -> str:
        """顶部常驻状态栏（六项要素）。"""
        status = self._status.snapshot()
        vts = status.get("vts") or {}
        vts_state = vts.get("state", "STOPPED")
        vts_conn = vts.get("connected", False)
        runner_state = status.get("runner_state", "idle")
        plugins = status.get("plugins", 0)
        loaded_actions = len(status.get("loaded_actions") or [])
        controlled = len(status.get("controlled_params") or [])
        scripts = len(status.get("scripts") or [])
        color = GREEN if vts_conn else (YELLOW if vts_state == "CONNECTING" else RED)
        return (
            f"{BOLD}{CYAN} vtsp {RESET}"
            f" VTS: {color}{vts_state}{RESET}"
            f" | 行动: {runner_state}"
            f" | 插件: {plugins}"
            f" | 静态行动: {loaded_actions}"
            f" | 受控参数: {controlled}"
            f" | 脚本: {scripts}"
        )

    def _view_header(self) -> str:
        """视图标题行。"""
        return f"[视图: {self._view}]（←/→ Tab/1-6 或 a/p/m/l/e 切换，? 帮助）"

    def _help_bar(self) -> str:
        """底部帮助栏。"""
        return (
            f"{CYAN}↑/↓ j/k 选择 | Enter 执行/确认 | s 停止行动/脚本 | r 恢复全部 | "
            f"R 重连 VTS | Esc 返回 | q 退出{RESET}"
        )

    def _view_body(self) -> list[str]:
        """按当前视图生成正文行。"""
        if self._view == "help":
            return self._help_body()
        if self._view == "status":
            return self._status_view_body()
        if self._view == "actions":
            return self._actions_view_body()
        if self._view == "plugins":
            return self._plugins_view_body()
        if self._view == "params":
            return self._params_view_body()
        if self._view == "live":
            return self._live_view_body()
        return self._logs_view_body()

    def _status_view_body(self) -> list[str]:
        """状态视图：当前行动 + 受控参数实时值 + 最近日志。"""
        lines: list[str] = []
        action = self._status.get("action")
        if not action:
            lines.append(f"{BOLD}当前行动:{RESET} 无")
        elif action.get("type") == "script":
            lines.append(f"{BOLD}当前行动:{RESET} {action.get('id')}（脚本）")
        else:
            lines.append(
                f"{BOLD}当前行动:{RESET} {action.get('id')}"
                f" 剩余 {action.get('remaining', 0.0):.1f}s"
                f" / {action.get('duration', 0.0):.1f}s"
                f" 循环 {action.get('loop')}"
            )
        controlled = self._status.get("controlled_params") or []
        if controlled:
            values = self._runner_values()
            lines.append(f"{BOLD}受控参数:{RESET}")
            for name in controlled:
                lines.append(f"  {name}: {values.get(name, 0.0):.3f}")
        lines.append(f"{BOLD}最近日志:{RESET}")
        with self._logs_lock:
            recent = list(self._logs)[-6:]
        for line in recent:
            lines.extend(f"  {part}" for part in line.split("\n"))
        return lines

    def _actions_view_body(self) -> list[str]:
        """行动视图：静态行动与脚本列表。"""
        items = self._action_items()
        if not items:
            return ["（无行动或脚本）", "  Enter 执行 | s 停止当前行动/脚本"]
        lines = [
            f"{'>' if index == self._sel else ' '} [{kind}] {item_id}"
            for index, (item_id, kind) in enumerate(items)
        ]
        lines.append("  Enter 执行 | s 停止当前行动/脚本 | ↑/↓ 选择")
        return lines

    def _plugins_view_body(self) -> list[str]:
        """插件视图：已加载插件列表。"""
        names = self._plugin_names()
        if not names:
            return ["（无已加载插件）", "  n 输入路径加载"]
        lines = [
            f"{'>' if index == self._sel else ' '} {name}"
            for index, name in enumerate(names)
        ]
        lines.append("  Enter 卸载 | n 输入路径加载 | ↑/↓ 选择")
        return lines

    def _params_view_body(self) -> list[str]:
        """参数视图：受控参数监视。"""
        values = self._runner_values()
        if not values:
            return ["（无受控参数）"]
        return [f"  {name}: {value:.3f}" for name, value in sorted(values.items())]

    def _live_view_body(self) -> list[str]:
        """实时视图：表情激活状态与动画播放/待机状态（读核心 live 状态）。"""
        live = self._status.get("live") or {}
        expressions = live.get("expressions") or []
        animations = live.get("animations") or []
        playing = set(live.get("playing") or [])
        idle = live.get("idle")
        connected = bool(live.get("connected"))
        lines = [f"{BOLD}表情 (Enter 切换激活/停用):{RESET}"]
        if not connected:
            lines.append("  （未连接 VTS）")
        elif not expressions:
            lines.append("  （无表情）")
        else:
            for index, item in enumerate(expressions):
                active = bool(item.get("active", False))
                marker = f"{GREEN}● 激活{RESET}" if active else "○ 未激活"
                sel = ">" if index == self._sel else " "
                lines.append(f"  {sel} [{marker}] {item.get('name')}")
        lines.append(f"{BOLD}动画 (Enter 触发):{RESET}")
        offset = len(expressions)
        if not connected:
            lines.append("  （未连接 VTS）")
        elif not animations:
            lines.append("  （无动画）")
        else:
            for index, item in enumerate(animations):
                name = item.get("name", "")
                if item.get("type") == "ChangeIdleAnimation":
                    state = f"{GREEN}▶ 待机{RESET}" if name == idle else "  空闲"
                else:
                    state = f"{GREEN}▶ 播放中{RESET}" if name in playing else "  空闲"
                sel = ">" if offset + index == self._sel else " "
                lines.append(f"  {sel} [{state}] {name}")
        return lines

    def _logs_view_body(self) -> list[str]:
        """日志视图：滚动查看日志尾部（多行日志拆行显示）。"""
        with self._logs_lock:
            logs = list(self._logs)
        if not logs:
            return ["（暂无日志）"]
        rows: list[str] = []
        for line in logs:
            rows.extend(f"  {part}" for part in line.split("\n"))
        return rows

    def _handle_key(self, key: str) -> None:
        """处理单个按键。"""
        if key in ("up", "k"):
            self._move(-1)
        elif key in ("down", "j"):
            self._move(1)
        elif key in ("\t", "left", "right", "1", "2", "3", "4", "5", "6"):
            self._switch_view(key)
        elif key in _VIEW_KEYS:
            self._view = _VIEW_KEYS[key]
            self._sel = 0
        elif key == "?":
            self._toggle_help()
        elif key == "esc":
            if self._view == "help":
                self._view = self._last_view
            else:
                self._view = "status"
            self._sel = 0
        elif key in ("\r", "\n"):
            self._activate()
        elif key == "s":
            self._stop_action()
        elif key == "r":
            self._restore()
        elif key == "R":
            self._reconnect()
        elif key == "n":
            self._load_plugin_prompt()
        elif key == "q":
            self._quit()

    def _switch_view(self, key: str) -> None:
        """按 ←/→、Tab 或数字键切换视图。"""
        if key in ("\t", "right"):
            index = (
                _VIEW_NAMES.index(self._view)
                if self._view in _VIEW_NAMES
                else -1
            )
            self._view = _VIEW_NAMES[(index + 1) % len(_VIEW_NAMES)]
        elif key == "left":
            index = (
                _VIEW_NAMES.index(self._view)
                if self._view in _VIEW_NAMES
                else 0
            )
            self._view = _VIEW_NAMES[(index - 1) % len(_VIEW_NAMES)]
        else:
            index = int(key) - 1
            if 0 <= index < len(_VIEW_NAMES):
                self._view = _VIEW_NAMES[index]
        self._sel = 0

    def _toggle_help(self) -> None:
        """?：切换帮助视图（再次按 ? 或 Esc 返回原视图）。"""
        if self._view == "help":
            self._view = self._last_view
        else:
            self._last_view = self._view
            self._view = "help"
        self._sel = 0

    def _help_body(self) -> list[str]:
        """帮助视图按键说明。"""
        return list(_HELP_LINES)

    def _move(self, delta: int) -> None:
        """移动当前视图选择（越界回绕到另一端）。"""
        count = self._view_count()
        if count <= 0:
            self._sel = 0
            return
        self._sel = (self._sel + delta) % count

    def _view_count(self) -> int:
        """当前视图可选条目数。"""
        if self._view == "actions":
            return len(self._action_items())
        if self._view == "plugins":
            return len(self._plugin_names())
        if self._view == "params":
            return len(self._runner_values())
        if self._view == "live":
            live = self._status.get("live") or {}
            return len(live.get("expressions") or []) + len(
                live.get("animations") or []
            )
        if self._view == "logs":
            with self._logs_lock:
                return len(self._logs)
        return 0

    def _activate(self) -> None:
        """Enter：行动视图执行选中项，插件视图卸载选中项。"""
        if self._view == "actions":
            items = self._action_items()
            if 0 <= self._sel < len(items):
                item_id, kind = items[self._sel]
                ctx = getattr(self._core, "ctx", None)
                if ctx is None:
                    return
                try:
                    result = self._controller.submit(
                        ctx.run_action(action_id=item_id)
                    )
                    self._append_log(
                        f"已提交执行 {kind}: {item_id} ({result.get('status')})"
                    )
                except Exception as exc:
                    get_logger().exception("执行失败: %s", exc)
                    self._append_log(f"执行失败: {item_id}")
        elif self._view == "plugins":
            names = self._plugin_names()
            if 0 <= self._sel < len(names):
                name = names[self._sel]
                plugins = self._core.ctx.plugins
                if plugins is None:
                    return
                try:
                    self._controller.submit(plugins.unload(name))
                    self._append_log(f"已卸载插件: {name}")
                except Exception as exc:
                    get_logger().exception("插件卸载失败: %s", exc)
        elif self._view == "live":
            self._activate_live(self._sel)

    def _activate_live(self, index: int) -> None:
        """Enter：表情切换激活/停用，动画触发播放。"""
        live = self._status.get("live") or {}
        expressions = live.get("expressions") or []
        animations = live.get("animations") or []
        ctx = getattr(self._core, "ctx", None)
        if ctx is None:
            return
        if index < len(expressions):
            item = expressions[index]
            name = item.get("name")
            active = bool(item.get("active", False))
            try:
                ok = self._controller.submit(
                    ctx.use_expression(name, active=not active)
                )
                self._append_log(f"表情 {'停用' if active else '激活'}: {name} ({ok})")
                self._refresh_live_now()
            except Exception as exc:
                get_logger().exception("表情调用失败: %s", exc)
                self._append_log(f"表情调用失败: {name}")
        elif index < len(expressions) + len(animations):
            item = animations[index - len(expressions)]
            name = item.get("name")
            try:
                ok = self._controller.submit(ctx.use_animation(name))
                self._append_log(f"动画触发: {name} ({ok})")
            except Exception as exc:
                get_logger().exception("动画触发失败: %s", exc)
                self._append_log(f"动画触发失败: {name}")

    def _refresh_live_now(self) -> None:
        """触发核心立即刷新一次实时状态。"""
        monitor = getattr(self._core, "model_state", None)
        if monitor is None:
            return
        try:
            self._controller.submit(monitor.refresh(), timeout=1.0)
        except Exception:
            pass

    def _stop_action(self) -> None:
        """s：停止当前行动或脚本。"""
        ctx = getattr(self._core, "ctx", None)
        if ctx is not None and ctx.running_script is not None:
            try:
                self._controller.submit(ctx.scripts.stop(ctx.running_script))
                self._append_log("已停止当前脚本")
            except Exception as exc:
                get_logger().exception("停止脚本失败: %s", exc)
            return
        runner = getattr(self._core, "runner", None)
        if runner is None:
            return
        try:
            self._controller.submit(runner.stop_action())
            self._append_log("已停止当前行动")
        except Exception as exc:
            get_logger().exception("停止行动失败: %s", exc)

    def _restore(self) -> None:
        """r：恢复全部受控参数。"""
        ctx = getattr(self._core, "ctx", None)
        if ctx is None:
            return
        try:
            restored = self._controller.submit(ctx.restore_all())
            self._append_log(f"已恢复参数: {restored}")
        except Exception as exc:
            get_logger().exception("恢复参数失败: %s", exc)

    def _reconnect(self) -> None:
        """R：重连 VTS。"""
        vts = getattr(self._core, "vts", None)
        if vts is None:
            return
        try:
            self._controller.submit(vts.reconnect())
            self._append_log("已请求重连 VTS")
        except Exception as exc:
            get_logger().error("重连失败: %s", exc)

    def _load_plugin_prompt(self) -> None:
        """n：输入插件路径加载。"""
        if self._view != "plugins":
            return
        self._append_log("输入插件路径后回车（输入 q 取消）:")
        try:
            line = self._read_line()
        except Exception as exc:
            get_logger().exception("读取输入失败: %s", exc)
            return
        line = line.strip()
        if not line or line == "q":
            return
        plugins = self._core.ctx.plugins
        if plugins is None:
            return
        try:
            name = self._controller.submit(plugins.load(line))
            self._append_log(f"已加载插件: {name}")
        except Exception as exc:
            get_logger().exception("插件加载失败: %s (%s)", line, exc)
            self._append_log(f"插件加载失败: {line}")

    def _read_line(self) -> str:
        """读取一行输入（POSIX 原始模式下逐字符读取至回车）。"""
        if os.name == "nt":
            return sys.stdin.readline()
        chars: list[str] = []
        while True:
            ch = os.read(sys.stdin.fileno(), 1).decode("utf-8", "replace")
            if ch in ("\r", "\n"):
                break
            chars.append(ch)
        return "".join(chars)

    def _quit(self) -> None:
        """q：请求退出（触发干净卸载）。"""
        self._append_log("请求退出…")
        try:
            self._controller.submit_sync(self._core.request_shutdown)
        except Exception:
            pass
        self._running.clear()

    def _runner_values(self) -> dict[str, float]:
        """读取当前受控参数值（经控制器提交到事件循环）。"""
        runner = getattr(self._core, "runner", None)
        if runner is None:
            return {}
        try:
            return self._controller.submit_sync(runner.values)
        except Exception:
            return {}

    def _plugin_names(self) -> list[str]:
        """读取已加载插件名（经控制器提交到事件循环）。"""
        plugins = self._core.ctx.plugins
        if plugins is None:
            return []
        try:
            return self._controller.submit_sync(plugins.names)
        except Exception:
            return []

    def _action_items(self) -> list[tuple[str, str]]:
        """行动/脚本可执行项列表 [(id, 类型)]。"""
        status = self._status.snapshot()
        items = [(a, "action") for a in status.get("loaded_actions") or []]
        items.extend((s, "script") for s in status.get("scripts") or [])
        return items
