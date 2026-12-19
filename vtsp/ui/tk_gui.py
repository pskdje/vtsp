"""Tkinter GUI（ttk 控件，亮/暗主题，多视图）。

Tk 主循环运行于独立守护线程，所有 Tk 调用集中于该线程（tkinter 非线程安全）；
主线程 asyncio 事件循环不变，操作经 core.controller 提交、状态经 core.status 读取。
"""

import logging
import subprocess
import sys
import threading
import tkinter as tk
from collections import deque
from logging import Formatter, LogRecord
from tkinter import ttk
from typing import TYPE_CHECKING, Any

from ..logging_util import add_handler, get_logger, remove_handler
from .base import LogHandlerBridge, UI

if TYPE_CHECKING:
    from ..core import PluginCore

_LOG_SEP: str = "\x1f"
"""日志行三分段分隔符（时间、级别、消息）。"""

_DARK_POLL_TICKS: int = 10
"""系统暗色轮询间隔（刷新周期数，间隔=刷新周期×周期数 秒）。"""

_REFRESH_INTERVAL: float = 0.5
"""界面定时刷新间隔（秒）。"""

_RECENT_MAX_LINES: int = 20
"""状态页最近日志保留最大行数（超出清除，不显示的累积行删除）。"""

_PLACEHOLDER_COLOR: str = "#a0a0a0"
"""输入框占位提示文字颜色（亮/暗主题下均可见的灰）。"""

_THEME_CYCLE: tuple[str, str, str] = ("system", "light", "dark")
"""主题模式循环顺序（跟随 → 亮色 → 暗色）。"""

_THEME_LABELS: dict[str, str] = {
    "system": "主题: 跟随",
    "light": "主题: 亮色",
    "dark": "主题: 暗色",
}
"""主题模式 → 工具栏按钮文本。"""

_THEME_TOOLTIP: str = (
    "主题模式（点击循环：跟随 → 亮色 → 暗色）\n"
    f"跟随: 每 {_DARK_POLL_TICKS * _REFRESH_INTERVAL:g} 秒自动探测一次系统暗色并切换\n"
    "亮色/暗色: 手动固定，不再跟随系统\n"
    "切换回跟随会立即重新探测"
)
"""主题按钮悬停提示。"""

_LEVEL_TAGS: dict[str, str] = {
    "debug": "log_debug",
    "info": "log_info",
    "warning": "log_warning",
    "error": "log_error",
}
"""日志级别 → 文本 tag 名。"""

_LIGHT: dict[str, str] = {
    "bg": "#f2f2f2",
    "fg": "#1a1a1a",
    "field_bg": "#ffffff",
    "field_fg": "#1a1a1a",
    "select_bg": "#cce4ff",
    "select_fg": "#1a1a1a",
    "button_bg": "#e0e0e0",
    "button_fg": "#1a1a1a",
    "button_active": "#d0d0d0",
    "tab_bg": "#dcdcdc",
    "tab_selected": "#ffffff",
    "log_time": "#0066cc",
    "log_debug": "#808080",
    "log_info": "#008000",
    "log_warning": "#b58900",
    "log_error": "#cc0000",
    "log_message": "#404040",
}
"""亮色主题颜色表（控件与日志 tag 共用）。"""

_DARK: dict[str, str] = {
    "bg": "#1e1e1e",
    "fg": "#e0e0e0",
    "field_bg": "#2b2b2b",
    "field_fg": "#e0e0e0",
    "select_bg": "#264f78",
    "select_fg": "#ffffff",
    "button_bg": "#3a3a3a",
    "button_fg": "#e0e0e0",
    "button_active": "#4a4a4a",
    "tab_bg": "#333333",
    "tab_selected": "#1e1e1e",
    "log_time": "#6cb8ff",
    "log_debug": "#9e9e9e",
    "log_info": "#7ecb7e",
    "log_warning": "#e5c07b",
    "log_error": "#ff6b6b",
    "log_message": "#c8c8c8",
}
"""暗色主题颜色表（控件与日志 tag 共用）。"""

_VIEW_HELP_TEXTS: dict[str, str] = {
    "状态": (
        "[状态视图]\n"
        "连接: VTS 连接状态与已连接标记。\n"
        "行动: 当前行动 id、循环次数与剩余秒数（无行动显示“无”）。\n"
        "插件/静态编排/脚本/受控: 对应数量统计。\n"
        "参数表: 当前受控参数名与值（实时刷新）。\n"
        "最近日志: 界面日志尾部（完整日志见“日志”页签）。\n"
    ),
    "行动": (
        "[行动视图]\n"
        "列表: 已加载静态行动与行动编排脚本（类型列区分）。\n"
        "运行: 双击某行，或选中后按回车 / 点击“执行选中”。\n"
        "停止: 工具栏“停止行动/脚本”按钮。\n"
    ),
    "插件": (
        "[插件视图]\n"
        "列表: 已加载插件（不含内置插件）。\n"
        "卸载: 选中后点击“卸载选中”。\n"
        "加载: 在输入框填写插件路径后点击“加载”。\n"
    ),
    "参数": (
        "[参数视图]\n"
        "当前受控参数名与值的实时监视（只读）。\n"
    ),
    "实时": (
        "[实时视图]\n"
        "表情: 上半部分，激活状态列表；双击 / 回车 / 空格切换激活/停用。\n"
        "动画: 下半部分，一次性动画播放中/待机动画/空闲；双击 / 回车触发播放。\n"
        "回车: 执行选中项（表情与动画都有选中时执行最后操作的一方）；空格: 仅切换表情。\n"
    ),
    "日志": (
        "[日志视图]\n"
        "完整界面日志（时间、级别、内容）。\n"
        "显示等级由 core.config.ui_log_level 控制。\n"
    ),
    "默认": (
        "[操作帮助]\n"
        "主题模式      工具栏按钮（跟随/亮色/暗色循环）\n"
        "帮助          工具栏 ? 按钮或按 ?（随当前标签页变化）\n"
        "停止行动/脚本 / 恢复参数 / 重连 VTS / 退出  工具栏按钮\n"
        "关闭窗口        干净退出\n"
    ),
}
"""各标签页的详细帮助文本（“默认”兜底）。"""


def _animation_state(name: str, playing: list[str], idle: str | None) -> str:
    """动画显示状态（播放中/待机/空闲）。"""
    if name in playing:
        return "播放中"
    if name == idle:
        return "待机"
    return "空闲"


def _expression_state(active: bool) -> str:
    """表情显示状态（激活/未激活）。"""
    return "激活" if active else "未激活"


def _split_log(line: str) -> tuple[str, str, str] | None:
    """日志行三分段拆分（时间、级别、消息）；格式不符返回 None。"""
    parts = line.split(_LOG_SEP)
    if len(parts) != 3:
        return None
    return parts[0], parts[1], parts[2]


def _detect_system_dark() -> bool | None:
    """探测系统暗色模式（三平台；未知返回 None）。"""
    if sys.platform == "win32":
        return _detect_dark_windows()
    if sys.platform == "darwin":
        return _detect_dark_macos()
    if sys.platform.startswith("linux"):
        return _detect_dark_linux()
    return None


def _detect_dark_windows() -> bool | None:
    """Windows 注册表应用主题（AppsUseLightTheme=0 暗色、1 亮色）。"""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        return value == 0
    except Exception:
        return None


def _detect_dark_macos() -> bool | None:
    """macOS 全局 AppleInterfaceStyle（Dark 为暗色）。"""
    try:
        result = subprocess.run(
            ["defaults", "read", "-g", "AppleInterfaceStyle"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if result.returncode == 0:
            return "dark" in result.stdout.lower()
        return False
    except Exception:
        return None


def _detect_dark_linux() -> bool | None:
    """Linux 桌面主题（gsettings color-scheme/gtk-theme，KDE ColorScheme）。"""
    for command in (
        ["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
        ["gsettings", "get", "org.gnome.desktop.interface", "gtk-theme"],
    ):
        try:
            result = subprocess.run(
                command, capture_output=True, text=True, timeout=2
            )
        except Exception:
            continue
        if result.returncode != 0:
            continue
        value = result.stdout.strip().lower()
        if "dark" in value:
            return True
        if value and value != "''":
            return False
    for command in (
        ["kreadconfig5", "--group", "KDE", "--key", "ColorScheme"],
        ["kreadconfig6", "--group", "KDE", "--key", "ColorScheme"],
    ):
        try:
            result = subprocess.run(
                command, capture_output=True, text=True, timeout=2
            )
        except Exception:
            continue
        if result.returncode == 0 and "dark" in result.stdout.lower():
            return True
    return None


class _Tooltip:
    """按钮悬停提示（Enter 显示、Leave 隐藏）。"""

    def __init__(self, widget: tk.Widget, text: str) -> None:
        self._widget = widget
        self._text = text
        self._tip: tk.Toplevel | None = None
        widget.bind("<Enter>", self._show, add="+")
        widget.bind("<Leave>", self._hide, add="+")

    def _show(self, _event=None) -> None:
        """在控件下方显示提示小窗。"""
        if self._tip is not None:
            return
        x = self._widget.winfo_rootx() + 16
        y = self._widget.winfo_rooty() + self._widget.winfo_height() + 4
        tip = tk.Toplevel(self._widget)
        tip.wm_overrideredirect(True)
        tip.wm_geometry(f"+{x}+{y}")
        label = tk.Label(
            tip, text=self._text, justify="left", bg="#ffffe0", relief="solid", borderwidth=1
        )
        label.pack()
        self._tip = tip

    def _hide(self, _event=None) -> None:
        """隐藏提示小窗。"""
        if self._tip is not None:
            self._tip.destroy()
            self._tip = None


class _Placeholder:
    """输入框占位提示：空时显示灰色提示，聚焦或输入后消失。"""

    def __init__(self, entry: ttk.Entry, text: str) -> None:
        self._entry = entry
        self._text = text
        self._active = True
        entry.insert(0, text)
        entry.configure(foreground=_PLACEHOLDER_COLOR)
        entry.bind("<FocusIn>", self._focus_in, add="+")
        entry.bind("<FocusOut>", self._focus_out, add="+")

    def _focus_in(self, _event: tk.Event | None = None) -> None:
        """聚焦时若为占位状态则清空并恢复前景色。"""
        if self._active:
            self._entry.delete(0, "end")
            self._entry.configure(foreground="")
            self._active = False

    def _focus_out(self, _event: tk.Event | None = None) -> None:
        """失焦且为空时恢复占位提示。"""
        if not self._entry.get():
            self._entry.insert(0, self._text)
            self._entry.configure(foreground=_PLACEHOLDER_COLOR)
            self._active = True


class _TkLogFormatter(Formatter):
    """Tk 日志格式化：时间、级别、消息三分段经分隔符连接。"""

    def format(self, record: LogRecord) -> str:
        """按三分段格式化。"""
        if not self.usesTime():
            return f"{_LOG_SEP}{record.levelname}{_LOG_SEP}{record.getMessage()}"
        time_part = self.formatTime(record, self.datefmt)
        return f"{time_part}{_LOG_SEP}{record.levelname}{_LOG_SEP}{record.getMessage()}"


class TkGUI(UI):
    """Tkinter GUI：Notebook 多视图、亮/暗切换、日志 tag 配色。
    """

    def __init__(self, core: "PluginCore") -> None:
        """Tkinter GUI

        core: 插件核心
        """
        self._core = core
        self._controller = core.controller
        self._status = core.status
        self._running = threading.Event()
        self._theme: str = "system"
        self._last_detected: bool | None = _detect_system_dark()
        self._poll_count = 0
        self._theme_button: ttk.Button | None = None
        self._logs: deque[str] = deque(maxlen=200)
        self._log_handler = LogHandlerBridge(self._append_log)
        self._log_handler.setFormatter(
            _TkLogFormatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S")
        )
        level = getattr(logging, core.config.ui_log_level.upper(), None)
        if not isinstance(level, int):
            raise ValueError(f"未知日志等级: {core.config.ui_log_level}")
        self._log_handler.setLevel(level)
        self._tk_thread: threading.Thread | None = None
        self._root: tk.Tk | None = None
        self._style: ttk.Style | None = None
        self._notebook: ttk.Notebook | None = None
        self._status_labels: dict[str, ttk.Label] = {}
        self._trees: dict[str, ttk.Treeview] = {}
        self._plugin_entry: ttk.Entry | None = None
        self._log_text: tk.Text | None = None
        self._recent_text: tk.Text | None = None
        self._active_live_tree: str = "live_expr"
        self._plugin_placeholder: _Placeholder | None = None

    def start(self) -> None:
        """启动 Tk 线程并挂接日志桥。"""
        self._running.set()
        add_handler(self._log_handler)
        self._tk_thread = threading.Thread(
            target=self._tk_main, name="vtsp-tk-gui", daemon=True
        )
        self._tk_thread.start()
        get_logger().info("界面模式: tk")

    def stop(self) -> None:
        """停止 Tk 线程、移除日志桥。"""
        self._running.clear()
        if self._tk_thread is not None:
            self._tk_thread.join(timeout=2.0)
        self._tk_thread = None
        remove_handler(self._log_handler)
        get_logger().info("界面已停止")

    def _tk_main(self) -> None:
        """Tk 线程主循环（构建界面、定时刷新、mainloop）。"""
        try:
            root = tk.Tk()
        except Exception as exc:
            get_logger().warning("Tk GUI 启动失败（%s）", exc)
            return
        self._root = root
        root.title("vtsp")
        self._style = ttk.Style(root)
        try:
            self._style.theme_use("clam")
        except Exception as exc:
            get_logger().warning("ttk 主题设置失败（%s）", exc)
        self._build_ui(root)
        self._apply_theme()
        root.protocol("WM_DELETE_WINDOW", self._quit)
        root.bind("<question>", lambda _event: self._show_help())
        root.bind("<q>", lambda _event: self._quit())
        root.bind("<Return>", self._on_enter_key)
        root.bind("<space>", self._on_space_key)
        self._refresh()
        root.mainloop()
        self._teardown_widgets()
        self._root = None

    def _teardown_widgets(self) -> None:
        """在 Tk 线程清空全部控件引用（使 Tcl 解释器在本线程释放）。"""
        self._style = None
        self._notebook = None
        self._status_labels = {}
        self._trees = {}
        self._plugin_entry = None
        self._plugin_placeholder = None
        self._theme_button = None
        self._log_text = None
        self._recent_text = None

    def _build_ui(self, root: tk.Tk) -> None:
        """构建工具栏与 Notebook 多视图。"""
        toolbar = ttk.Frame(root, padding=4)
        toolbar.pack(fill="x")
        self._theme_button = ttk.Button(
            toolbar, text=_THEME_LABELS["system"], command=self._toggle_theme
        )
        self._theme_button.pack(side="left", padx=2)
        _Tooltip(self._theme_button, _THEME_TOOLTIP)
        ttk.Button(toolbar, text="停止行动", command=self._stop_action).pack(
            side="left", padx=2
        )
        ttk.Button(toolbar, text="恢复参数", command=self._restore).pack(
            side="left", padx=2
        )
        ttk.Button(toolbar, text="重连 VTS", command=self._reconnect).pack(
            side="left", padx=2
        )
        help_button = ttk.Button(toolbar, text="?", width=3, command=self._show_help)
        help_button.pack(side="right", padx=2)
        _Tooltip(help_button, "查看当前标签页帮助（快捷键 ?）")
        ttk.Button(toolbar, text="退出", command=self._quit).pack(side="right", padx=2)
        notebook = ttk.Notebook(root)
        notebook.pack(fill="both", expand=True)
        self._notebook = notebook
        self._build_status_page(notebook)
        self._build_actions_page(notebook)
        self._build_plugins_page(notebook)
        self._build_params_page(notebook)
        self._build_live_page(notebook)
        self._build_logs_page(notebook)

    def _build_status_page(self, notebook: ttk.Notebook) -> None:
        """状态页：状态栏标签 + 受控参数表 + 最近日志。"""
        page = ttk.Frame(notebook, padding=6)
        notebook.add(page, text="状态")
        for key in ("vts", "action", "counts"):
            label = ttk.Label(page)
            label.pack(anchor="w")
            self._status_labels[key] = label
        tree = ttk.Treeview(page, columns=("name", "value"), show="headings", height=10)
        tree.heading("name", text="参数")
        tree.heading("value", text="值")
        tree.pack(fill="both", expand=True, pady=(6, 0))
        self._trees["params"] = tree
        recent = tk.Text(page, wrap="none", height=5)
        recent.bind("<KeyPress>", self._readonly_key)
        recent.pack(fill="x", pady=(6, 0))
        self._recent_text = recent

    def _build_actions_page(self, notebook: ttk.Notebook) -> None:
        """行动页：行动/脚本列表，双击或按钮执行。"""
        page = ttk.Frame(notebook, padding=6)
        notebook.add(page, text="行动")
        tree = ttk.Treeview(page, columns=("id", "kind"), show="headings")
        tree.heading("id", text="id")
        tree.heading("kind", text="类型")
        tree.bind("<Double-1>", lambda _event: self._run_action())
        tree.pack(fill="both", expand=True)
        bar = ttk.Frame(page)
        bar.pack(fill="x", pady=(4, 0))
        ttk.Button(bar, text="执行选中", command=self._run_action).pack(side="left")
        self._trees["actions"] = tree

    def _build_plugins_page(self, notebook: ttk.Notebook) -> None:
        """插件页：插件列表、卸载与路径加载。"""
        page = ttk.Frame(notebook, padding=6)
        notebook.add(page, text="插件")
        tree = ttk.Treeview(page, columns=("name",), show="headings")
        tree.heading("name", text="插件")
        tree.pack(fill="both", expand=True)
        bar = ttk.Frame(page)
        bar.pack(fill="x", pady=(4, 0))
        ttk.Button(bar, text="卸载选中", command=self._unload_plugin).pack(side="left")
        entry = ttk.Entry(bar, width=40)
        entry.pack(side="left", padx=4)
        load_button = ttk.Button(bar, text="加载", command=self._load_plugin)
        load_button.pack(side="left")
        self._trees["plugins"] = tree
        self._plugin_entry = entry
        self._plugin_placeholder = _Placeholder(entry, "输入插件路径")
        _Tooltip(entry, "填写插件文件路径（模块或子进程脚本），点击“加载”载入")
        _Tooltip(load_button, "按输入路径加载插件")

    def _build_params_page(self, notebook: ttk.Notebook) -> None:
        """参数页：受控参数监视。"""
        page = ttk.Frame(notebook, padding=6)
        notebook.add(page, text="参数")
        tree = ttk.Treeview(page, columns=("name", "value"), show="headings")
        tree.heading("name", text="参数")
        tree.heading("value", text="值")
        tree.pack(fill="both", expand=True)
        self._trees["params_page"] = tree

    def _build_live_page(self, notebook: ttk.Notebook) -> None:
        """实时页：表情激活状态与动画播放状态（上下两块）。"""
        page = ttk.Frame(notebook, padding=6)
        notebook.add(page, text="实时")
        ttk.Label(page, text="表情（双击 / 回车 / 空格切换）").pack(anchor="w")
        expr = ttk.Treeview(page, columns=("name", "state"), show="headings", height=6)
        expr.heading("name", text="表情")
        expr.heading("state", text="状态")
        expr.bind("<Double-1>", lambda _event: self._toggle_expression())
        expr.bind("<Button-1>", lambda _event: self._set_active_live("live_expr"), add="+")
        expr.pack(fill="both", expand=True, pady=(0, 6))
        ttk.Label(page, text="动画（双击 / 回车触发播放）").pack(anchor="w")
        anim = ttk.Treeview(page, columns=("name", "state"), show="headings", height=6)
        anim.heading("name", text="动画")
        anim.heading("state", text="状态")
        anim.bind("<Double-1>", lambda _event: self._trigger_animation())
        anim.bind("<Button-1>", lambda _event: self._set_active_live("live_anim"), add="+")
        anim.pack(fill="both", expand=True)
        self._trees["live_expr"] = expr
        self._trees["live_anim"] = anim

    def _build_logs_page(self, notebook: ttk.Notebook) -> None:
        """日志页：完整日志文本区。"""
        page = ttk.Frame(notebook, padding=6)
        notebook.add(page, text="日志")
        text = tk.Text(page, wrap="none")
        text.bind("<KeyPress>", self._readonly_key)
        scroll = ttk.Scrollbar(page, command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self._log_text = text

    def _show_help(self) -> None:
        """弹窗显示当前标签页的详细帮助（工具栏 ? 按钮或快捷键 ? 触发）。"""
        tab = self._current_tab()
        if not tab:
            return
        text = _VIEW_HELP_TEXTS.get(tab, _VIEW_HELP_TEXTS["默认"])
        colors = self._active_colors()
        notebook = self._notebook
        top = tk.Toplevel(notebook)
        top.title(f"帮助 - {tab}")
        top.configure(bg=colors["bg"])
        body = tk.Text(
            top,
            wrap="word",
            width=64,
            height=16,
            bg=colors["field_bg"],
            fg=colors["field_fg"],
        )
        body.pack(padx=8, pady=8)
        body.insert("1.0", text)
        body.configure(state="disabled")
        ttk.Button(top, text="关闭", command=top.destroy).pack(pady=(0, 8))

    def _current_tab(self) -> str:
        """当前选中标签页文本（无 Notebook 返回空）。"""
        notebook = self._notebook
        if notebook is None:
            return ""
        return notebook.tab(notebook.select(), "text")

    def _on_enter_key(self, _event: tk.Event | None = None) -> None:
        """回车键：行动页执行选中行动，实时页执行选中项。"""
        tab = self._current_tab()
        if tab == "行动":
            self._run_action()
        elif tab == "实时":
            self._enter_on_live()

    def _on_space_key(self, _event: tk.Event | None = None) -> None:
        """空格键：实时页切换表情激活/停用。"""
        if self._current_tab() == "实时":
            self._toggle_expression()

    def _set_active_live(self, key: str) -> None:
        """记录实时页最后操作的一方（两树都有选中时消解回车歧义）。"""
        self._active_live_tree = key

    def _enter_on_live(self) -> None:
        """实时页回车：执行选中项；两树都有选中时按最后操作的一方。"""
        expr_tree = self._trees["live_expr"]
        anim_tree = self._trees["live_anim"]
        if expr_tree.selection() and anim_tree.selection():
            if self._active_live_tree == "live_anim":
                self._trigger_animation()
            else:
                self._toggle_expression()
            return
        if expr_tree.selection():
            self._toggle_expression()
        elif anim_tree.selection():
            self._trigger_animation()

    def _apply_theme(self) -> None:
        """按当前主题模式重配样式颜色（运行时即时生效）。"""
        colors = self._active_colors()
        style = self._style
        if style is not None:
            style.configure(".", background=colors["bg"], foreground=colors["fg"])
            style.configure("TFrame", background=colors["bg"])
            style.configure("TLabel", background=colors["bg"], foreground=colors["fg"])
            style.configure(
                "TButton",
                background=colors["button_bg"],
                foreground=colors["button_fg"],
            )
            style.map("TButton", background=[("active", colors["button_active"])])
            style.configure("TNotebook", background=colors["bg"], borderwidth=0)
            style.configure(
                "TNotebook.Tab",
                background=colors["tab_bg"],
                foreground=colors["fg"],
            )
            style.map(
                "TNotebook.Tab",
                background=[("selected", colors["tab_selected"])],
            )
            style.configure(
                "Treeview",
                background=colors["field_bg"],
                fieldbackground=colors["field_bg"],
                foreground=colors["field_fg"],
            )
            style.map(
                "Treeview",
                background=[("selected", colors["select_bg"])],
                foreground=[("selected", colors["select_fg"])],
            )
            style.configure(
                "Treeview.Heading",
                background=colors["field_bg"],
                foreground=colors["field_fg"],
            )
            style.configure(
                "TEntry",
                fieldbackground=colors["field_bg"],
                foreground=colors["field_fg"],
            )
        root = self._root
        if root is not None:
            root.configure(bg=colors["bg"])
        for text in (self._log_text, self._recent_text):
            if text is None:
                continue
            text.configure(
                bg=colors["field_bg"], fg=colors["field_fg"], insertbackground=colors["fg"]
            )
            text.tag_configure("log_time", foreground=colors["log_time"])
            for tag in _LEVEL_TAGS.values():
                text.tag_configure(tag, foreground=colors[tag])
            text.tag_configure("log_message", foreground=colors["log_message"])

    def _toggle_theme(self) -> None:
        """循环切换主题模式（跟随 → 亮色 → 暗色）。"""
        index = _THEME_CYCLE.index(self._theme)
        self._theme = _THEME_CYCLE[(index + 1) % len(_THEME_CYCLE)]
        if self._theme == "system":
            self._last_detected = _detect_system_dark()
        if self._theme_button is not None:
            self._theme_button.configure(text=_THEME_LABELS[self._theme])
        self._apply_theme()

    def _active_colors(self) -> dict[str, str]:
        """当前主题模式生效的颜色表。"""
        if self._theme == "light":
            return _LIGHT
        if self._theme == "dark":
            return _DARK
        return _DARK if self._last_detected else _LIGHT

    def _refresh(self) -> None:
        """定时刷新各视图（Tk 线程调用）。"""
        if not self._running.is_set():
            root = self._root
            if root is not None:
                root.destroy()
            return
        try:
            self._update_status()
            self._update_actions()
            self._update_plugins()
            self._update_params()
            self._update_live()
            self._drain_logs()
        except Exception as exc:
            get_logger().exception("Tk 刷新异常: %s", exc)
        self._poll_count += 1
        if self._poll_count >= _DARK_POLL_TICKS:
            self._poll_count = 0
            self._poll_system_dark()
        root = self._root
        if root is not None:
            root.after(int(_REFRESH_INTERVAL * 1000), self._refresh)

    def _poll_system_dark(self) -> None:
        """轮询系统暗色变化并跟随（仅跟随模式；无常驻进程）。"""
        if self._theme != "system":
            return
        detected = _detect_system_dark()
        if detected is None:
            return
        if detected != self._last_detected:
            self._last_detected = detected
            self._apply_theme()

    def _append_log(self, message: str) -> None:
        """日志桥回调：入队待写（任意线程调用，deque 操作线程安全）。"""
        self._logs.append(message)

    def _drain_logs(self) -> None:
        """把待写日志排空到日志区与最近日志区（Tk 线程调用）。"""
        log_text = self._log_text
        recent_text = self._recent_text
        if log_text is None:
            return
        follow_log = self._at_log_bottom(log_text)
        while self._logs:
            line = self._logs.popleft()
            self._insert_log(log_text, line)
            if recent_text is not None:
                self._insert_log(recent_text, line)
        if follow_log:
            log_text.see("end")
        if recent_text is not None:
            recent_text.see("end")
            self._trim_recent(recent_text)

    def _insert_log(self, text: tk.Text, line: str) -> None:
        """按 tag 插入一行日志（时间、级别、消息三分段）。"""
        parts = _split_log(line)
        if parts is None:
            text.insert("end", line + "\n")
            return
        time_part, level, message = parts
        text.insert("end", f"{time_part} ", "log_time")
        text.insert("end", f"{level} ", _LEVEL_TAGS.get(level.lower(), "log_message"))
        text.insert("end", f"{message}\n", "log_message")

    def _readonly_key(self, event: tk.Event) -> str:
        """日志文本区按键拦截：阻止编辑，保留导航与复制选择。"""
        state = event.state
        if state & 0x4:  # Control：放行复制/全选，阻止粘贴/剪切
            if event.keysym.lower() in ("v", "x"):
                return "break"
            return ""
        if state & 0x8:  # Alt
            return ""
        if event.keysym in (
            "Left", "Right", "Up", "Down", "Home", "End", "Prior", "Next",
        ):
            return ""
        return "break"

    def _at_log_bottom(self, text: tk.Text) -> bool:
        """日志视图是否位于底部（滚动条贴底或最后几行可见）。"""
        try:
            if text.yview()[1] >= 0.999:
                return True
        except Exception:
            return False
        try:
            return text.dlineinfo("end-1c") is not None
        except Exception:
            return False

    def _trim_recent(self, text: tk.Text) -> None:
        """状态页最近日志：仅保留最后若干行，清除不显示的历史行。"""
        lines = int(text.index("end-1c").split(".")[0])
        if lines > _RECENT_MAX_LINES:
            text.delete("1.0", f"{lines - _RECENT_MAX_LINES + 1}.0")

    def _update_status(self) -> None:
        """刷新状态页标签与当前行动摘要。"""
        status = self._status.snapshot()
        vts = status.get("vts") or {}
        action = status.get("action")
        labels = self._status_labels
        labels["vts"].configure(
            text=(
                f"连接: {vts.get('state')} "
                f"({'已连接' if vts.get('connected') else '未连接'})"
            )
        )
        labels["action"].configure(text=f"行动: {self._action_desc(action)}")
        labels["counts"].configure(
            text=(
                f"插件: {status.get('plugins', 0)}  "
                f"静态编排: {len(status.get('loaded_actions') or [])}  "
                f"脚本: {len(status.get('scripts') or [])}  "
                f"受控: {len(status.get('controlled_params') or [])}"
            )
        )

    def _action_desc(self, action: dict | None) -> str:
        """当前行动摘要文本（无行动返回“无”）。"""
        if not action:
            return "无"
        text = str(action.get("id", ""))
        if action.get("loop"):
            text += f" 循环 {action.get('loop')}"
        if action.get("remaining") is not None:
            text += f" 剩余 {action.get('remaining')}s"
        return text

    def _refresh_tree(
        self, tree: ttk.Treeview, rows: list[tuple[str, tuple[str, ...]]]
    ) -> None:
        """刷新树内容：仅内容变化时重建，并保留选中项。

        rows: [(iid, values)]
        """
        selection = set(tree.selection())
        children = tree.get_children()
        changed = len(children) != len(rows)
        if not changed:
            for iid, row in zip(children, rows):
                if iid != row[0] or tuple(tree.item(iid, "values")) != row[1]:
                    changed = True
                    break
        if not changed:
            return
        if children:
            tree.delete(*children)
        new_ids: set[str] = set()
        for iid, values in rows:
            tree.insert("", "end", iid=iid, values=values)
            new_ids.add(iid)
        keep = [iid for iid in selection if iid in new_ids]
        if keep:
            tree.selection_set(keep)

    def _update_actions(self) -> None:
        """刷新行动页列表。"""
        tree = self._trees["actions"]
        rows = [(item_id, (item_id, kind)) for item_id, kind in self._action_items()]
        self._refresh_tree(tree, rows)

    def _update_plugins(self) -> None:
        """刷新插件页列表。"""
        tree = self._trees["plugins"]
        rows = [(name, (name,)) for name in self._plugin_names()]
        self._refresh_tree(tree, rows)

    def _update_params(self) -> None:
        """刷新受控参数表（状态页与参数页）。"""
        values = self._runner_values()
        rows = [(name, (name, f"{value:.4f}")) for name, value in values.items()]
        for key in ("params", "params_page"):
            tree = self._trees.get(key)
            if tree is not None:
                self._refresh_tree(tree, rows)

    def _update_live(self) -> None:
        """刷新实时页表情与动画状态。"""
        live = self._status.get("live") or {}
        expressions = live.get("expressions") or []
        animations = live.get("animations") or []
        playing = list(live.get("playing") or [])
        idle = live.get("idle")
        rows = []
        for item in expressions:
            name = item.get("name")
            rows.append(
                (name, (name, _expression_state(bool(item.get("active", False)))))
            )
        self._refresh_tree(self._trees["live_expr"], rows)
        rows = []
        for item in animations:
            name = item.get("name")
            rows.append((name, (name, _animation_state(name, playing, idle))))
        self._refresh_tree(self._trees["live_anim"], rows)

    def _run_action(self) -> None:
        """执行行动/脚本视图选中项。"""
        tree = self._trees["actions"]
        selection = tree.selection()
        if not selection:
            return
        item_id = selection[0]
        ctx = getattr(self._core, "ctx", None)
        if ctx is None:
            return
        try:
            result = self._controller.submit(ctx.run_action(action_id=item_id))
            self._append_log(f"已提交执行: {item_id} ({result.get('status')})")
        except Exception as exc:
            get_logger().exception("执行失败: %s", exc)

    def _unload_plugin(self) -> None:
        """卸载插件页选中插件。"""
        tree = self._trees["plugins"]
        selection = tree.selection()
        if not selection:
            return
        name = selection[0]
        plugins = self._core.ctx.plugins
        if plugins is None:
            return
        try:
            self._controller.submit(plugins.unload(name))
            self._append_log(f"已卸载插件: {name}")
        except Exception as exc:
            get_logger().exception("插件卸载失败: %s", exc)

    def _load_plugin(self) -> None:
        """按输入路径加载插件。"""
        entry = self._plugin_entry
        if entry is None:
            return
        path = entry.get().strip()
        if not path:
            return
        plugins = self._core.ctx.plugins
        if plugins is None:
            return
        try:
            name = self._controller.submit(plugins.load(path))
            self._append_log(f"已加载插件: {name}")
        except Exception as exc:
            get_logger().exception("插件加载失败: %s (%s)", path, exc)
            self._append_log(f"插件加载失败: {path}")

    def _toggle_expression(self) -> None:
        """双击表情：切换激活/停用。"""
        tree = self._trees["live_expr"]
        selection = tree.selection()
        if not selection:
            return
        name = selection[0]
        live = self._status.get("live") or {}
        active = False
        for item in live.get("expressions") or []:
            if item.get("name") == name:
                active = bool(item.get("active", False))
                break
        ctx = getattr(self._core, "ctx", None)
        if ctx is None:
            return
        try:
            ok = self._controller.submit(ctx.use_expression(name, active=not active))
            self._append_log(f"表情 {'停用' if active else '激活'}: {name} ({ok})")
            self._refresh_live_now()
        except Exception as exc:
            get_logger().exception("表情调用失败: %s", exc)

    def _trigger_animation(self) -> None:
        """双击动画：触发播放。"""
        tree = self._trees["live_anim"]
        selection = tree.selection()
        if not selection:
            return
        name = selection[0]
        ctx = getattr(self._core, "ctx", None)
        if ctx is None:
            return
        try:
            ok = self._controller.submit(ctx.use_animation(name))
            self._append_log(f"动画触发: {name} ({ok})")
        except Exception as exc:
            get_logger().exception("动画触发失败: %s", exc)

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
        """停止当前行动或脚本。"""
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
        """恢复全部受控参数。"""
        ctx = getattr(self._core, "ctx", None)
        if ctx is None:
            return
        try:
            restored = self._controller.submit(ctx.restore_all())
            self._append_log(f"已恢复参数: {restored}")
        except Exception as exc:
            get_logger().exception("恢复参数失败: %s", exc)

    def _reconnect(self) -> None:
        """重连 VTS。"""
        vts = getattr(self._core, "vts", None)
        if vts is None:
            return
        try:
            self._controller.submit(vts.reconnect())
            self._append_log("已请求重连 VTS")
        except Exception as exc:
            get_logger().error("重连失败: %s", exc)

    def _quit(self) -> None:
        """请求退出：先关闭窗口，再非阻塞提交退出请求。"""
        self._running.clear()
        root = self._root
        if root is not None:
            root.destroy()

        async def _shutdown() -> None:
            self._core.request_shutdown()

        try:
            self._controller.submit_nowait(_shutdown())
        except Exception:
            pass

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
