"""终端 GUI 按键分发状态机测试。

仅测纯逻辑（_handle_key/_switch_view/_move 的视图与选择转移、
_fit_body 的按行数截断）；真实终端按键读取、渲染与线程交互不在本
文件范围，由人工验证。
"""

import logging
import os
import sys
import unittest
from logging import Formatter, LogRecord
from types import SimpleNamespace
from unittest import mock

from vtsp.ui.base import LogHandlerBridge
from vtsp.ui.gui import TerminalGUI, _NoExcFormatter, _fit_body


class _FakeStatus:
    """假状态视图（snapshot 供行动列表，get 供实时状态）。"""

    def __init__(self) -> None:
        self._live: dict[str, object] = {}

    def snapshot(self) -> dict[str, object]:
        """行动与脚本列表快照。"""
        return {
            "loaded_actions": ["smile", "wave"],
            "scripts": ["demo_script"],
        }

    def get(self, key: str, default: object = None) -> object:
        """读取单个状态字段（实时状态）。"""
        if key == "live":
            return self._live
        return default

    def set_live(self, live: dict[str, object]) -> None:
        """设置实时状态。"""
        self._live = live


class _FakeController:
    """假控制器：直接执行提交的同步函数，协程原样返回。"""

    def submit_sync(self, fn, *, timeout=None):
        """同步提交。"""
        return fn()

    def submit(self, coro, *, timeout=None):
        """协程提交（不执行）。"""
        return coro


class _FakePlugins:
    """假插件管理器。"""

    def __init__(self) -> None:
        self.names_calls: int = 0

    def names(self) -> list[str]:
        """插件名列表。"""
        self.names_calls += 1
        return ["p1", "p2"]


class _FakeCore:
    """假核心（仅 TerminalGUI 构造所需属性）。"""

    def __init__(self, ui_log_level: str = "info") -> None:
        self.controller = _FakeController()
        self.status = _FakeStatus()
        self.config = SimpleNamespace(ui_log_level=ui_log_level)
        self.ctx = SimpleNamespace(plugins=_FakePlugins())


class FitBodyTest(unittest.TestCase):
    """_fit_body 按可用行数截断。"""

    def test_within_limit_unchanged(self) -> None:
        """未超限时原样返回。"""
        body = ["a", "b", "c"]
        self.assertEqual(_fit_body(body, 5), body)

    def test_truncates_keeps_tail(self) -> None:
        """超限时保留尾部并加省略标记。"""
        body = [f"line{i}" for i in range(10)]
        fitted = _fit_body(body, 4)
        self.assertEqual(len(fitted), 4)
        self.assertTrue(fitted[0].startswith("… 省略 "))
        self.assertEqual(fitted[1:], body[-3:])

    def test_single_row_keeps_last(self) -> None:
        """可用 1 行时仅保留最后一行。"""
        body = ["a", "b"]
        self.assertEqual(_fit_body(body, 1), ["b"])


class BodyRowsTest(unittest.TestCase):
    """_body_rows 扣减固定行与光标行。"""

    def test_subtracts_four_rows(self) -> None:
        """高度 24 时正文可用 20 行。"""
        gui = TerminalGUI(_FakeCore())
        with mock.patch(
            "shutil.get_terminal_size", return_value=os.terminal_size((80, 24))
        ):
            self.assertEqual(gui._body_rows(), 20)

    def test_minimum_one(self) -> None:
        """高度不足时最少 1 行。"""
        gui = TerminalGUI(_FakeCore())
        with mock.patch(
            "shutil.get_terminal_size", return_value=os.terminal_size((80, 1))
        ):
            self.assertEqual(gui._body_rows(), 1)


class HelpViewTest(unittest.TestCase):
    """? 帮助视图切换。"""

    def test_question_mark_toggles_help(self) -> None:
        """按 ? 进入帮助，再按 ? 返回原视图。"""
        gui = TerminalGUI(_FakeCore())
        gui._handle_key("a")
        gui._handle_key("?")
        self.assertEqual(gui._view, "help")
        gui._handle_key("?")
        self.assertEqual(gui._view, "actions")

    def test_esc_from_help_returns_last_view(self) -> None:
        """帮助视图按 Esc 返回原视图。"""
        gui = TerminalGUI(_FakeCore())
        gui._handle_key("p")
        gui._handle_key("?")
        self.assertEqual(gui._view, "help")
        gui._handle_key("esc")
        self.assertEqual(gui._view, "plugins")

    def test_help_body_lines(self) -> None:
        """帮助正文含按键说明。"""
        gui = TerminalGUI(_FakeCore())
        gui._handle_key("?")
        body = gui._view_body()
        self.assertGreater(len(body), 5)
        self.assertTrue(any(line.startswith("  ? ") for line in body))

    def test_switch_leaves_help(self) -> None:
        """帮助视图按 Tab 进入正常视图循环。"""
        gui = TerminalGUI(_FakeCore())
        gui._handle_key("?")
        gui._handle_key("\t")
        self.assertEqual(gui._view, "status")


class LogsViewTest(unittest.TestCase):
    """日志视图多行拆行逻辑。"""

    def test_multiline_log_split(self) -> None:
        """多行日志拆为多行显示。"""
        gui = TerminalGUI(_FakeCore())
        gui._logs.append("第一行\n第二行")
        self.assertEqual(gui._logs_view_body(), ["  第一行", "  第二行"])


class NoExcFormatterTest(unittest.TestCase):
    """GUI 日志格式化不附加异常堆栈。"""

    def _record(self, message: str) -> LogRecord:
        """带活跃异常信息的记录。"""
        record = LogRecord("vtsp", logging.ERROR, __file__, 1, message, None, None)
        try:
            raise ValueError("boom")
        except ValueError:
            record.exc_info = sys.exc_info()
        return record

    def test_no_traceback(self) -> None:
        """仅消息行，无堆栈。"""
        record = self._record("测试异常")
        self.assertEqual(_NoExcFormatter("%(message)s").format(record), "测试异常")

    def test_default_formatter_keeps_traceback(self) -> None:
        """默认格式化器仍附完整堆栈（文件记录）。"""
        record = self._record("测试异常")
        self.assertIn("Traceback", Formatter("%(message)s").format(record))

    def test_bridge_strips_traceback(self) -> None:
        """经 GUI 日志桥的 exception 记录不含堆栈。"""
        received: list[str] = []
        handler = LogHandlerBridge(received.append)
        handler.setFormatter(_NoExcFormatter("%(message)s"))
        logger = logging.getLogger("vtsp_test_noexc")
        logger.handlers.clear()
        logger.addHandler(handler)
        logger.setLevel(logging.ERROR)
        try:
            try:
                raise ValueError("boom")
            except ValueError:
                logger.exception("发生异常")
        finally:
            logger.removeHandler(handler)
        self.assertEqual(received, ["发生异常"])

    def test_colored_with_time(self) -> None:
        """含时间格式时按统一配色上色（时间亮蓝、内容亮黑、各段重置）。"""
        from vtsp.terminal import FG_BRIGHT_BLACK, FG_BRIGHT_BLUE, RESET

        record = LogRecord("vtsp", logging.INFO, __file__, 1, "消息", None, None)
        formatter = _NoExcFormatter(
            "%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"
        )
        out = formatter.format(record)
        self.assertIn(FG_BRIGHT_BLUE, out)
        self.assertIn(FG_BRIGHT_BLACK, out)
        self.assertEqual(out.count(RESET), 3)


class HandleKeyTest(unittest.TestCase):
    """_handle_key 分发逻辑。"""

    def test_arrow_left_right_wrap_views(self) -> None:
        """←/→ 循环切换视图（回绕）。"""
        gui = TerminalGUI(_FakeCore())
        self.assertEqual(gui._view, "status")
        gui._handle_key("right")
        self.assertEqual(gui._view, "actions")
        gui._handle_key("right")
        self.assertEqual(gui._view, "plugins")
        gui._handle_key("left")
        self.assertEqual(gui._view, "actions")
        gui._handle_key("left")
        self.assertEqual(gui._view, "status")
        gui._handle_key("left")
        self.assertEqual(gui._view, "logs")

    def test_arrow_up_down_select(self) -> None:
        """↑/↓ 在行动视图移动选择并在边界回绕。"""
        gui = TerminalGUI(_FakeCore())
        gui._handle_key("a")
        self.assertEqual(gui._view, "actions")
        gui._handle_key("up")
        self.assertEqual(gui._sel, 2)
        gui._handle_key("down")
        self.assertEqual(gui._sel, 0)
        gui._handle_key("down")
        self.assertEqual(gui._sel, 1)
        gui._handle_key("down")
        self.assertEqual(gui._sel, 2)
        gui._handle_key("down")
        self.assertEqual(gui._sel, 0)
        gui._handle_key("up")
        self.assertEqual(gui._sel, 2)
        gui._handle_key("up")
        gui._handle_key("up")
        self.assertEqual(gui._sel, 0)

    def test_esc_back_to_status(self) -> None:
        """Esc 返回状态视图并重置选择。"""
        gui = TerminalGUI(_FakeCore())
        gui._handle_key("l")
        gui._sel = 3
        gui._handle_key("esc")
        self.assertEqual(gui._view, "status")
        self.assertEqual(gui._sel, 0)

    def test_tab_next_view(self) -> None:
        """Tab 切换下一视图。"""
        gui = TerminalGUI(_FakeCore())
        gui._handle_key("\t")
        self.assertEqual(gui._view, "actions")
        gui._handle_key("\t")
        self.assertEqual(gui._view, "plugins")

    def test_digit_switch_view(self) -> None:
        """数字键 1-6 直接切换视图。"""
        gui = TerminalGUI(_FakeCore())
        gui._handle_key("3")
        self.assertEqual(gui._view, "plugins")
        gui._handle_key("4")
        self.assertEqual(gui._view, "params")
        gui._handle_key("5")
        self.assertEqual(gui._view, "live")
        gui._handle_key("6")
        self.assertEqual(gui._view, "logs")

    def test_letter_switch_view(self) -> None:
        """a/p/m/l 直接切换视图。"""
        gui = TerminalGUI(_FakeCore())
        gui._handle_key("p")
        self.assertEqual(gui._view, "plugins")
        gui._handle_key("m")
        self.assertEqual(gui._view, "params")

    def test_switch_resets_selection(self) -> None:
        """切视图后选择归零。"""
        gui = TerminalGUI(_FakeCore())
        gui._handle_key("a")
        gui._handle_key("down")
        self.assertEqual(gui._sel, 1)
        gui._handle_key("left")
        self.assertEqual(gui._view, "status")
        self.assertEqual(gui._sel, 0)

    def test_unknown_key_ignored(self) -> None:
        """未映射按键不改变视图。"""
        gui = TerminalGUI(_FakeCore())
        gui._handle_key("x")
        self.assertEqual(gui._view, "status")


class LiveViewTest(unittest.TestCase):
    """实时视图（读核心 live 状态渲染）。"""

    def _gui(self, live: dict[str, object]) -> TerminalGUI:
        """带实时状态的 GUI。"""
        core = _FakeCore()
        core.status.set_live(live)
        return TerminalGUI(core)

    def test_expression_and_animation_rows(self) -> None:
        """表情/动画行含激活与播放/待机标记。"""
        live = {
            "connected": True,
            "expressions": [
                {"name": "Smile", "file": "Smile.exp3.json", "active": True},
                {"name": "Cry", "file": "Cry.exp.json", "active": False},
            ],
            "animations": [
                {
                    "name": "Wave",
                    "file": "Wave.motion3.json",
                    "type": "TriggerAnimation",
                },
                {
                    "name": "Blink",
                    "file": "Blink.motion3.json",
                    "type": "TriggerAnimation",
                },
                {
                    "name": "IdleA",
                    "file": "IdleA.motion.json",
                    "type": "ChangeIdleAnimation",
                },
            ],
            "playing": ["Wave"],
            "idle": "IdleA",
        }
        gui = self._gui(live)
        gui._view = "live"
        text = "\n".join(gui._live_view_body())
        self.assertIn("Smile", text)
        self.assertIn("● 激活", text)
        self.assertIn("○ 未激活", text)
        self.assertIn("▶ 播放中", text)
        self.assertIn("▶ 待机", text)
        self.assertIn("空闲", text)

    def test_disconnected(self) -> None:
        """未连接显示提示。"""
        gui = self._gui(
            {"connected": False, "expressions": [], "animations": [], "playing": [], "idle": None}
        )
        gui._view = "live"
        text = "\n".join(gui._live_view_body())
        self.assertIn("未连接", text)

    def test_view_count_live(self) -> None:
        """实时视图可选条目数 = 表情 + 动画。"""
        live = {
            "connected": True,
            "expressions": [{"name": "A", "active": False}],
            "animations": [{"name": "B", "type": "TriggerAnimation"}],
            "playing": [],
            "idle": None,
        }
        gui = self._gui(live)
        gui._view = "live"
        self.assertEqual(gui._view_count(), 2)

    def test_digit_five_switches_live(self) -> None:
        """数字键 5 切换到实时视图。"""
        gui = TerminalGUI(_FakeCore())
        gui._handle_key("5")
        self.assertEqual(gui._view, "live")

    def test_letter_e_switches_live(self) -> None:
        """字母 e 切换到实时视图。"""
        gui = TerminalGUI(_FakeCore())
        gui._handle_key("e")
        self.assertEqual(gui._view, "live")

    def test_help_bar_excludes_letter_tab_hints(self) -> None:
        """底部帮助栏不含 a/p/m/l 与 Tab 切换提示。"""
        gui = TerminalGUI(_FakeCore())
        bar = gui._help_bar()
        self.assertNotIn("a/p/m/l", bar)
        self.assertNotIn("Tab 切换", bar)

    def test_view_header_mentions_six_views(self) -> None:
        """第二行提示含 1-6 与 a/p/m/l/e。"""
        gui = TerminalGUI(_FakeCore())
        header = gui._view_header()
        self.assertIn("1-6", header)
        self.assertIn("a/p/m/l/e", header)


class PluginsViewTest(unittest.TestCase):
    """插件视图经 ctx.plugins 取列表。"""

    def test_plugin_names_from_ctx(self) -> None:
        """插件列表来自 core.ctx.plugins（同一实例）。"""
        core = _FakeCore()
        gui = TerminalGUI(core)
        self.assertEqual(gui._plugin_names(), ["p1", "p2"])
        self.assertEqual(core.ctx.plugins.names_calls, 1)

    def test_plugins_view_body(self) -> None:
        """插件视图正文含插件名。"""
        core = _FakeCore()
        gui = TerminalGUI(core)
        gui._view = "plugins"
        text = "\n".join(gui._plugins_view_body())
        self.assertIn("p1", text)
        self.assertIn("p2", text)


class LogLevelTest(unittest.TestCase):
    """GUI 日志 handler 等级跟随 core.config.ui_log_level。"""

    def test_default_info(self) -> None:
        """默认 info。"""
        gui = TerminalGUI(_FakeCore())
        self.assertEqual(gui._log_handler.level, logging.INFO)

    def test_follows_config_level(self) -> None:
        """按 core.config.ui_log_level 设置 handler 等级。"""
        for name, level in (
            ("debug", logging.DEBUG),
            ("warning", logging.WARNING),
            ("error", logging.ERROR),
        ):
            with self.subTest(name=name):
                gui = TerminalGUI(_FakeCore(ui_log_level=name))
                self.assertEqual(gui._log_handler.level, level)

    def test_invalid_level_raises(self) -> None:
        """无效等级抛 ValueError。"""
        with self.assertRaises(ValueError):
            TerminalGUI(_FakeCore(ui_log_level="verbose"))
