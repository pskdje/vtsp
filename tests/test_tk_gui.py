"""Tkinter GUI 纯逻辑与主题测试（窗口级测试无显示环境自动跳过）。"""

import unittest
import sys
from types import SimpleNamespace
from unittest import mock

from vtsp.ui.tk_gui import (
    _DARK,
    _DARK_POLL_TICKS,
    _LIGHT,
    _LOG_SEP,
    _REFRESH_INTERVAL,
    _THEME_TOOLTIP,
    _VIEW_HELP_TEXTS,
    _animation_state,
    _detect_system_dark,
    _expression_state,
    _split_log,
    _Placeholder,
    TkGUI,
)


class _FakeRegKey:
    """假注册表键（支持 with 上下文）。"""

    def __enter__(self) -> _FakeRegKey:
        """进入上下文。"""
        return self

    def __exit__(self, *_args) -> bool:
        """退出上下文。"""
        return False


class _FakeStatus:
    """假状态视图（snapshot 供状态页，get 供实时状态）。"""

    def __init__(self) -> None:
        self._live: dict[str, object] = {}

    def snapshot(self) -> dict[str, object]:
        """状态快照。"""
        return {
            "vts": {"state": "connected", "connected": True},
            "action": None,
            "controlled_params": [],
            "loaded_actions": ["smile"],
            "scripts": [],
            "plugins": [],
        }

    def get(self, key: str, default: object = None) -> object:
        """读取单个状态字段。"""
        if key == "live":
            return self._live
        return default

    def set_live(self, live: dict[str, object]) -> None:
        """设置实时状态。"""
        self._live = live


class _FakeController:
    """假控制器（直接执行同步函数，协程原样返回）。"""

    def __init__(self) -> None:
        self.nowait_calls = 0

    def submit_sync(self, fn, *, timeout=None):
        """同步提交。"""
        return fn()

    def submit(self, coro, *, timeout=None):
        """协程提交。"""
        return coro

    def submit_nowait(self, coro, *, timeout=None):
        """非阻塞提交。"""
        self.nowait_calls += 1
        return None


class _FakeCore:
    """假核心（仅 TkGUI 构造所需属性）。"""

    def __init__(self) -> None:
        self.controller = _FakeController()
        self.status = _FakeStatus()
        self.config = SimpleNamespace(ui_log_level="info")


class AnimationStateTest(unittest.TestCase):
    """动画显示状态判定。"""

    def test_playing(self) -> None:
        """播放列表中显示播放中。"""
        self.assertEqual(_animation_state("a", ["a"], None), "播放中")

    def test_idle(self) -> None:
        """待机动画显示待机。"""
        self.assertEqual(_animation_state("b", [], "b"), "待机")

    def test_free(self) -> None:
        """其余显示空闲。"""
        self.assertEqual(_animation_state("c", [], None), "空闲")


class ExpressionStateTest(unittest.TestCase):
    """表情显示状态判定。"""

    def test_active(self) -> None:
        """激活显示激活。"""
        self.assertEqual(_expression_state(True), "激活")

    def test_inactive(self) -> None:
        """未激活显示未激活。"""
        self.assertEqual(_expression_state(False), "未激活")


class SplitLogTest(unittest.TestCase):
    """日志行三分段拆分。"""

    def test_normal(self) -> None:
        """标准行拆出时间、级别、消息。"""
        line = f"12:00:00{_LOG_SEP}INFO{_LOG_SEP}消息"
        self.assertEqual(_split_log(line), ("12:00:00", "INFO", "消息"))

    def test_malformed(self) -> None:
        """格式不符返回 None。"""
        self.assertIsNone(_split_log("普通文本"))


class ThemeTest(unittest.TestCase):
    """亮/暗主题颜色字典。"""

    def test_light_and_dark_have_same_keys(self) -> None:
        """两套主题键集合一致。"""
        self.assertEqual(set(_LIGHT), set(_DARK))

    def test_log_tag_colors_present(self) -> None:
        """日志 tag 所需颜色齐全。"""
        for colors in (_LIGHT, _DARK):
            for key in (
                "log_time",
                "log_message",
                "log_debug",
                "log_info",
                "log_warning",
                "log_error",
            ):
                self.assertIn(key, colors)

    def test_theme_tooltip_present(self) -> None:
        """主题按钮悬停提示文本齐全。"""
        self.assertTrue(_THEME_TOOLTIP.strip())
        self.assertIn(
            f"{_DARK_POLL_TICKS * _REFRESH_INTERVAL:g} 秒", _THEME_TOOLTIP
        )


class ViewHelpTest(unittest.TestCase):
    """各标签页帮助文本齐全。"""

    def test_all_tabs_have_help(self) -> None:
        """全部标签页名都有非空帮助文本（含默认兜底）。"""
        for tab in ("状态", "行动", "插件", "参数", "实时", "日志", "默认"):
            self.assertIn(tab, _VIEW_HELP_TEXTS)
            self.assertTrue(_VIEW_HELP_TEXTS[tab].strip())

    def test_actions_help_mentions_enter(self) -> None:
        """行动页帮助含回车执行说明。"""
        self.assertIn("回车", _VIEW_HELP_TEXTS["行动"])

    def test_live_help_mentions_enter_and_space(self) -> None:
        """实时页帮助含回车与空格说明。"""
        text = _VIEW_HELP_TEXTS["实时"]
        self.assertIn("回车", text)
        self.assertIn("空格", text)


class SystemDarkDetectTest(unittest.TestCase):
    """系统暗色探测（mock 平台命令）。"""

    def test_windows_dark(self) -> None:
        """Windows AppsUseLightTheme=0 判暗色。"""
        fake_winreg = SimpleNamespace(
            HKEY_CURRENT_USER="hku",
            OpenKey=lambda *_args, **_kwargs: _FakeRegKey(),
            QueryValueEx=lambda *_args, **_kwargs: (0, 1),
        )
        with mock.patch.dict(sys.modules, {"winreg": fake_winreg}):
            with mock.patch("vtsp.ui.tk_gui.sys.platform", "win32"):
                self.assertIs(_detect_system_dark(), True)

    def test_windows_light(self) -> None:
        """Windows AppsUseLightTheme=1 判亮色。"""
        fake_winreg = SimpleNamespace(
            HKEY_CURRENT_USER="hku",
            OpenKey=lambda *_args, **_kwargs: _FakeRegKey(),
            QueryValueEx=lambda *_args, **_kwargs: (1, 1),
        )
        with mock.patch.dict(sys.modules, {"winreg": fake_winreg}):
            with mock.patch("vtsp.ui.tk_gui.sys.platform", "win32"):
                self.assertIs(_detect_system_dark(), False)

    def test_windows_unknown_returns_none(self) -> None:
        """Windows 读取失败返回 None。"""
        fake_winreg = SimpleNamespace(
            HKEY_CURRENT_USER="hku",
            OpenKey=lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError),
            QueryValueEx=lambda *_args, **_kwargs: None,
        )
        with mock.patch.dict(sys.modules, {"winreg": fake_winreg}):
            with mock.patch("vtsp.ui.tk_gui.sys.platform", "win32"):
                self.assertIsNone(_detect_system_dark())

    def test_macos_dark(self) -> None:
        """macOS AppleInterfaceStyle=Dark 判暗色。"""
        with mock.patch("vtsp.ui.tk_gui.sys.platform", "darwin"):
            with mock.patch(
                "vtsp.ui.tk_gui.subprocess.run",
                return_value=SimpleNamespace(returncode=0, stdout="Dark\n"),
            ):
                self.assertIs(_detect_system_dark(), True)

    def test_macos_unset_is_light(self) -> None:
        """macOS 未设置（非零退出）判亮色。"""
        with mock.patch("vtsp.ui.tk_gui.sys.platform", "darwin"):
            with mock.patch(
                "vtsp.ui.tk_gui.subprocess.run",
                return_value=SimpleNamespace(returncode=1, stdout=""),
            ):
                self.assertIs(_detect_system_dark(), False)

    def test_macos_error_returns_none(self) -> None:
        """macOS 命令异常返回 None。"""
        with mock.patch("vtsp.ui.tk_gui.sys.platform", "darwin"):
            with mock.patch(
                "vtsp.ui.tk_gui.subprocess.run", side_effect=OSError
            ):
                self.assertIsNone(_detect_system_dark())

    def test_linux_prefer_dark(self) -> None:
        """Linux color-scheme=prefer-dark 判暗色。"""
        with mock.patch("vtsp.ui.tk_gui.sys.platform", "linux"):
            with mock.patch(
                "vtsp.ui.tk_gui.subprocess.run",
                return_value=SimpleNamespace(returncode=0, stdout="'prefer-dark'\n"),
            ):
                self.assertIs(_detect_system_dark(), True)

    def test_linux_gtk_theme_fallback(self) -> None:
        """Linux color-scheme 缺失时按 gtk-theme 判断。"""
        results = [
            SimpleNamespace(returncode=1, stdout=""),
            SimpleNamespace(returncode=0, stdout="'Adwaita-dark'\n"),
        ]
        with mock.patch("vtsp.ui.tk_gui.sys.platform", "linux"):
            with mock.patch(
                "vtsp.ui.tk_gui.subprocess.run", side_effect=results
            ):
                self.assertIs(_detect_system_dark(), True)

    def test_linux_all_fail_returns_none(self) -> None:
        """Linux 全部命令失败返回 None。"""
        with mock.patch("vtsp.ui.tk_gui.sys.platform", "linux"):
            with mock.patch(
                "vtsp.ui.tk_gui.subprocess.run", side_effect=OSError
            ):
                self.assertIsNone(_detect_system_dark())

    def test_unknown_platform_returns_none(self) -> None:
        """未知平台返回 None。"""
        with mock.patch("vtsp.ui.tk_gui.sys.platform", "freebsd"):
            self.assertIsNone(_detect_system_dark())


class ThemeModeTest(unittest.TestCase):
    """主题三模式（跟随/亮色/暗色）与系统轮询跟随。"""

    def test_system_follows_change(self) -> None:
        """跟随模式：系统状态变化时切换。"""
        gui = TkGUI(_FakeCore())
        gui._theme = "system"
        gui._last_detected = False
        with mock.patch("vtsp.ui.tk_gui._detect_system_dark", return_value=True):
            gui._poll_system_dark()
        self.assertTrue(gui._last_detected)
        self.assertEqual(gui._active_colors(), _DARK)

    def test_system_ignores_unknown(self) -> None:
        """跟随模式：探测未知不动作。"""
        gui = TkGUI(_FakeCore())
        gui._theme = "system"
        gui._last_detected = False
        with mock.patch("vtsp.ui.tk_gui._detect_system_dark", return_value=None):
            gui._poll_system_dark()
        self.assertFalse(gui._last_detected)

    def test_manual_mode_not_followed(self) -> None:
        """手动模式：系统状态变化不跟随。"""
        gui = TkGUI(_FakeCore())
        gui._theme = "light"
        gui._last_detected = False
        with mock.patch("vtsp.ui.tk_gui._detect_system_dark", return_value=True):
            gui._poll_system_dark()
        self.assertFalse(gui._last_detected)
        self.assertEqual(gui._active_colors(), _LIGHT)

    def test_cycle_order(self) -> None:
        """主题按钮循环：跟随 → 亮色 → 暗色 → 跟随。"""
        gui = TkGUI(_FakeCore())
        self.assertEqual(gui._theme, "system")
        gui._toggle_theme()
        self.assertEqual(gui._theme, "light")
        gui._toggle_theme()
        self.assertEqual(gui._theme, "dark")
        gui._toggle_theme()
        self.assertEqual(gui._theme, "system")

    def test_cycle_to_system_resyncs(self) -> None:
        """切回跟随模式时重新探测系统状态。"""
        gui = TkGUI(_FakeCore())
        gui._theme = "dark"
        gui._last_detected = False
        with mock.patch("vtsp.ui.tk_gui._detect_system_dark", return_value=True):
            gui._toggle_theme()
        self.assertEqual(gui._theme, "system")
        self.assertTrue(gui._last_detected)


def _tk_available() -> bool:
    """探测 Tk 是否可用（无显示环境返回 False）。"""
    try:
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        root.destroy()
        return True
    except Exception:
        return False


@unittest.skipUnless(_tk_available(), "无显示环境")
class TkWindowThemeTest(unittest.TestCase):
    """窗口级主题切换（无显示环境自动跳过）。"""

    def test_apply_theme_switches_colors(self) -> None:
        """亮/暗切换后根窗口与按钮/表格样式颜色随之改变。"""
        import tkinter as tk
        from tkinter import ttk

        gui = TkGUI(_FakeCore())
        root = tk.Tk()
        root.withdraw()
        try:
            gui._theme = "light"
            gui._root = root
            gui._style = ttk.Style(root)
            gui._style.theme_use("clam")
            gui._log_text = tk.Text(root)
            gui._apply_theme()
            self.assertEqual(root.cget("bg"), _LIGHT["bg"])
            self.assertEqual(gui._style.lookup("TButton", "background"), _LIGHT["button_bg"])
            self.assertEqual(gui._style.lookup("Treeview", "background"), _LIGHT["field_bg"])
            gui._theme = "dark"
            gui._apply_theme()
            self.assertEqual(root.cget("bg"), _DARK["bg"])
            self.assertEqual(gui._style.lookup("TButton", "background"), _DARK["button_bg"])
            self.assertEqual(gui._style.lookup("Treeview", "background"), _DARK["field_bg"])
        finally:
            root.destroy()

    def test_apply_theme_configures_level_tags(self) -> None:
        """级别 tag 颜色随主题配置（状态页/日志页文本区共用）。"""
        import tkinter as tk
        from tkinter import ttk

        gui = TkGUI(_FakeCore())
        root = tk.Tk()
        root.withdraw()
        try:
            gui._theme = "light"
            gui._root = root
            gui._style = ttk.Style(root)
            gui._style.theme_use("clam")
            gui._log_text = tk.Text(root)
            gui._recent_text = tk.Text(root)
            gui._apply_theme()
            for tag in ("log_debug", "log_info", "log_warning", "log_error"):
                self.assertEqual(gui._log_text.tag_cget(tag, "foreground"), _LIGHT[tag])
                self.assertEqual(gui._recent_text.tag_cget(tag, "foreground"), _LIGHT[tag])
            gui._theme = "dark"
            gui._apply_theme()
            for tag in ("log_debug", "log_info", "log_warning", "log_error"):
                self.assertEqual(gui._log_text.tag_cget(tag, "foreground"), _DARK[tag])
        finally:
            root.destroy()

    def test_quit_destroys_window_first(self) -> None:
        """退出先关闭窗口，再非阻塞提交退出请求。"""
        import tkinter as tk

        gui = TkGUI(_FakeCore())
        root = tk.Tk()
        root.withdraw()
        try:
            gui._root = root
            gui._quit()
            self.assertFalse(gui._running.is_set())
            with self.assertRaises(tk.TclError):
                root.winfo_exists()
            self.assertEqual(gui._controller.nowait_calls, 1)
        finally:
            try:
                root.destroy()
            except Exception:
                pass

    def test_teardown_clears_widget_refs(self) -> None:
        """线程清理后控件引用清空（Tcl 解释器于创建线程释放）。"""
        import tkinter as tk
        from tkinter import ttk

        gui = TkGUI(_FakeCore())
        root = tk.Tk()
        root.withdraw()
        try:
            gui._root = root
            gui._style = ttk.Style(root)
            gui._log_text = tk.Text(root)
            gui._teardown_widgets()
            self.assertIsNone(gui._style)
            self.assertIsNone(gui._notebook)
            self.assertIsNone(gui._log_text)
            self.assertEqual(gui._trees, {})
        finally:
            root.destroy()


@unittest.skipUnless(_tk_available(), "无显示环境")
class TkTreeRefreshTest(unittest.TestCase):
    """表格刷新保留选中项（窗口级，无显示环境自动跳过）。"""

    def test_unchanged_keeps_selection(self) -> None:
        """内容未变不重建，选中项保持。"""
        import tkinter as tk
        from tkinter import ttk

        gui = TkGUI(_FakeCore())
        root = tk.Tk()
        root.withdraw()
        try:
            tree = ttk.Treeview(root, columns=("id", "value"), show="headings")
            tree.insert("", "end", iid="a", values=("a", "1"))
            tree.selection_set("a")
            children = tree.get_children()
            gui._refresh_tree(tree, [("a", ("a", "1"))])
            self.assertEqual(tree.get_children(), children)
            self.assertEqual(tree.selection(), ("a",))
        finally:
            root.destroy()

    def test_changed_rebuilds_and_keeps_remaining(self) -> None:
        """内容变化时重建，仍存在的选中项保留、移除项不恢复。"""
        import tkinter as tk
        from tkinter import ttk

        gui = TkGUI(_FakeCore())
        root = tk.Tk()
        root.withdraw()
        try:
            tree = ttk.Treeview(root, columns=("id", "value"), show="headings")
            tree.insert("", "end", iid="a", values=("a", "1"))
            tree.insert("", "end", iid="b", values=("b", "2"))
            tree.selection_set(("a", "b"))
            gui._refresh_tree(tree, [("a", ("a", "1")), ("c", ("c", "3"))])
            self.assertEqual(tree.get_children(), ("a", "c"))
            self.assertEqual(tree.selection(), ("a",))
        finally:
            root.destroy()

    def test_value_change_triggers_rebuild(self) -> None:
        """值变化时重建并保留选中项。"""
        import tkinter as tk
        from tkinter import ttk

        gui = TkGUI(_FakeCore())
        root = tk.Tk()
        root.withdraw()
        try:
            tree = ttk.Treeview(root, columns=("id", "value"), show="headings")
            tree.insert("", "end", iid="a", values=("a", "1"))
            tree.selection_set("a")
            gui._refresh_tree(tree, [("a", ("a", "2"))])
            self.assertEqual(tree.item("a", "values"), ("a", "2"))
            self.assertEqual(tree.selection(), ("a",))
        finally:
            root.destroy()


@unittest.skipUnless(_tk_available(), "无显示环境")
class TkKeyBindingTest(unittest.TestCase):
    """回车/空格按键分发（窗口级，无显示环境自动跳过）。"""

    def _make_gui(self) -> tuple[tk.Tk, TkGUI, ttk.Notebook]:
        """构造带行动/实时/参数三页的 GUI（实时页经构建函数创建）。"""
        import tkinter as tk
        from tkinter import ttk

        gui = TkGUI(_FakeCore())
        root = tk.Tk()
        root.withdraw()
        notebook = ttk.Notebook(root)
        actions_page = ttk.Frame(notebook)
        live_page = ttk.Frame(notebook)
        params_page = ttk.Frame(notebook)
        notebook.add(actions_page, text="行动")
        notebook.add(live_page, text="实时")
        notebook.add(params_page, text="参数")
        gui._notebook = notebook
        gui._build_live_page(notebook)
        gui._trees["actions"] = ttk.Treeview(
            actions_page, columns=("id",), show="headings"
        )
        return root, gui, notebook

    def test_live_trees_bind_active_tracking(self) -> None:
        """实时两表绑定单击跟踪（最后操作的一方）。"""
        root, gui, _notebook = self._make_gui()
        try:
            self.assertTrue(gui._trees["live_expr"].bind("<Button-1>"))
            self.assertTrue(gui._trees["live_anim"].bind("<Button-1>"))
        finally:
            root.destroy()

    def test_enter_runs_action_on_actions_page(self) -> None:
        """行动页回车执行选中行动。"""
        root, gui, notebook = self._make_gui()
        try:
            notebook.select(0)
            with mock.patch.object(gui, "_run_action") as run:
                gui._on_enter_key()
            run.assert_called_once_with()
        finally:
            root.destroy()

    def test_enter_ignored_on_other_pages(self) -> None:
        """非行动/实时页回车不响应。"""
        root, gui, notebook = self._make_gui()
        try:
            notebook.select(2)
            with mock.patch.object(gui, "_run_action") as run, mock.patch.object(
                gui, "_toggle_expression"
            ) as toggle:
                gui._on_enter_key()
            run.assert_not_called()
            toggle.assert_not_called()
        finally:
            root.destroy()

    def test_enter_live_single_selection(self) -> None:
        """实时页单方选中：回车执行对应动作。"""
        root, gui, notebook = self._make_gui()
        try:
            notebook.select(1)
            gui._trees["live_expr"].insert("", "end", iid="e", values=("e", "状态"))
            gui._trees["live_expr"].selection_set("e")
            with mock.patch.object(gui, "_toggle_expression") as toggle, mock.patch.object(
                gui, "_trigger_animation"
            ) as trigger:
                gui._on_enter_key()
            toggle.assert_called_once_with()
            trigger.assert_not_called()
            gui._trees["live_expr"].selection_remove("e")
            gui._trees["live_anim"].insert("", "end", iid="a", values=("a", "状态"))
            gui._trees["live_anim"].selection_set("a")
            with mock.patch.object(gui, "_toggle_expression") as toggle2, mock.patch.object(
                gui, "_trigger_animation"
            ) as trigger2:
                gui._on_enter_key()
            toggle2.assert_not_called()
            trigger2.assert_called_once_with()
        finally:
            root.destroy()

    def test_enter_live_both_selected_uses_last_operated(self) -> None:
        """实时页两树都有选中：回车执行最后操作的一方。"""
        root, gui, notebook = self._make_gui()
        try:
            notebook.select(1)
            gui._trees["live_expr"].insert("", "end", iid="e", values=("e", "状态"))
            gui._trees["live_anim"].insert("", "end", iid="a", values=("a", "状态"))
            gui._trees["live_expr"].selection_set("e")
            gui._trees["live_anim"].selection_set("a")
            gui._active_live_tree = "live_anim"
            with mock.patch.object(gui, "_toggle_expression") as toggle, mock.patch.object(
                gui, "_trigger_animation"
            ) as trigger:
                gui._on_enter_key()
            toggle.assert_not_called()
            trigger.assert_called_once_with()
            gui._active_live_tree = "live_expr"
            with mock.patch.object(gui, "_toggle_expression") as toggle2, mock.patch.object(
                gui, "_trigger_animation"
            ) as trigger2:
                gui._on_enter_key()
            toggle2.assert_called_once_with()
            trigger2.assert_not_called()
        finally:
            root.destroy()

    def test_space_toggles_expression_on_live_page(self) -> None:
        """实时页空格切换表情（两树都有选中时也不触发动画）。"""
        root, gui, notebook = self._make_gui()
        try:
            notebook.select(1)
            gui._trees["live_expr"].insert("", "end", iid="e", values=("e", "状态"))
            gui._trees["live_expr"].selection_set("e")
            gui._trees["live_anim"].insert("", "end", iid="a", values=("a", "状态"))
            gui._trees["live_anim"].selection_set("a")
            with mock.patch.object(gui, "_toggle_expression") as toggle, mock.patch.object(
                gui, "_trigger_animation"
            ) as trigger:
                gui._on_space_key()
            toggle.assert_called_once_with()
            trigger.assert_not_called()
        finally:
            root.destroy()

    def test_space_ignored_on_other_pages(self) -> None:
        """非实时页空格不响应。"""
        root, gui, notebook = self._make_gui()
        try:
            notebook.select(2)
            with mock.patch.object(gui, "_toggle_expression") as toggle:
                gui._on_space_key()
            toggle.assert_not_called()
        finally:
            root.destroy()


class TkLogViewTest(unittest.TestCase):
    """日志视图只读/底部跟随/最近行清除（纯逻辑与 mock，无窗口依赖）。"""

    def _gui(self) -> TkGUI:
        """空 GUI 实例。"""
        return TkGUI(_FakeCore())

    def test_insert_log_tags_level_by_name(self) -> None:
        """大写级别名映射到对应颜色 tag。"""
        gui = self._gui()
        text = mock.Mock()
        gui._insert_log(text, f"12:00:00{_LOG_SEP}WARNING{_LOG_SEP}消息")
        calls = text.insert.call_args_list
        self.assertEqual(calls[0], mock.call("end", "12:00:00 ", "log_time"))
        self.assertEqual(calls[1], mock.call("end", "WARNING ", "log_warning"))
        self.assertEqual(calls[2], mock.call("end", "消息\n", "log_message"))

    def test_insert_log_unknown_level_falls_back(self) -> None:
        """未知级别回退到消息颜色。"""
        gui = self._gui()
        text = mock.Mock()
        gui._insert_log(text, f"12:00:00{_LOG_SEP}TRACE{_LOG_SEP}消息")
        calls = text.insert.call_args_list
        self.assertEqual(calls[1], mock.call("end", "TRACE ", "log_message"))

    def test_readonly_blocks_editing_keys(self) -> None:
        """普通字符与编辑键被拦截。"""
        gui = self._gui()
        for keysym in ("a", "space", "BackSpace", "Delete", "Return", "Tab"):
            self.assertEqual(
                gui._readonly_key(SimpleNamespace(state=0, keysym=keysym)),
                "break",
            )

    def test_readonly_allows_navigation_and_copy(self) -> None:
        """方向键/翻页与复制/全选等 Ctrl 组合放行。"""
        gui = self._gui()
        for keysym in ("Left", "Right", "Up", "Down", "Home", "End", "Prior", "Next"):
            self.assertEqual(
                gui._readonly_key(SimpleNamespace(state=0, keysym=keysym)), ""
            )
        for state, keysym in ((0x4, "c"), (0x4, "a"), (0x1, "Up"), (0x4, "Insert")):
            self.assertEqual(
                gui._readonly_key(SimpleNamespace(state=state, keysym=keysym)), ""
            )

    def test_readonly_blocks_paste_and_cut(self) -> None:
        """Ctrl+V/Ctrl+X 被拦截（防粘贴剪切）。"""
        gui = self._gui()
        for keysym in ("v", "V", "x", "X"):
            self.assertEqual(
                gui._readonly_key(SimpleNamespace(state=0x4, keysym=keysym)),
                "break",
            )

    def test_at_bottom_true_when_scroll_at_bottom(self) -> None:
        """滚动条贴底判为底部。"""
        gui = self._gui()
        text = mock.Mock()
        text.yview.return_value = (0.0, 1.0)
        self.assertTrue(gui._at_log_bottom(text))

    def test_at_bottom_true_when_last_line_visible(self) -> None:
        """最后一行可见（未完全贴底）也判为底部。"""
        gui = self._gui()
        text = mock.Mock()
        text.yview.return_value = (0.3, 0.8)
        text.dlineinfo.return_value = (0, 0, 100, 100, 10)
        self.assertTrue(gui._at_log_bottom(text))

    def test_at_bottom_false_when_scrolled_up(self) -> None:
        """向上滚动查看历史（末尾不可见）不判为底部。"""
        gui = self._gui()
        text = mock.Mock()
        text.yview.return_value = (0.3, 0.8)
        text.dlineinfo.return_value = None
        self.assertFalse(gui._at_log_bottom(text))

    def test_at_bottom_false_on_error(self) -> None:
        """yview 异常返回 False。"""
        gui = self._gui()
        text = mock.Mock()
        text.yview.side_effect = Exception
        self.assertFalse(gui._at_log_bottom(text))

    def test_drain_follows_bottom_when_at_bottom(self) -> None:
        """位于底部时新日志自动滚动到底。"""
        gui = self._gui()
        log_text = mock.Mock()
        log_text.yview.return_value = (0.0, 1.0)
        log_text.dlineinfo.return_value = (0, 0, 100, 100, 10)
        gui._log_text = log_text
        gui._recent_text = None
        gui._logs.append("普通行")
        gui._drain_logs()
        log_text.see.assert_called_once_with("end")

    def test_drain_keeps_position_when_scrolled_up(self) -> None:
        """向上滚动查看历史时新日志不强制滚动到底。"""
        gui = self._gui()
        log_text = mock.Mock()
        log_text.yview.return_value = (0.3, 0.8)
        log_text.dlineinfo.return_value = None
        gui._log_text = log_text
        gui._recent_text = None
        gui._logs.append("普通行")
        gui._drain_logs()
        log_text.see.assert_not_called()

    def test_drain_recent_always_scrolls_to_bottom(self) -> None:
        """状态页最近日志始终滚动到底（作为状态预览，不受跟随条件影响）。"""
        gui = self._gui()
        log_text = mock.Mock()
        log_text.yview.return_value = (0.3, 0.8)
        log_text.dlineinfo.return_value = None
        recent_text = mock.Mock()
        recent_text.yview.return_value = (0.3, 0.8)
        recent_text.dlineinfo.return_value = None
        recent_text.index.return_value = "1.0"
        gui._log_text = log_text
        gui._recent_text = recent_text
        gui._logs.append("普通行")
        gui._drain_logs()
        log_text.see.assert_not_called()
        recent_text.see.assert_called_once_with("end")

    def test_drain_follows_when_insert_offsets_view(self) -> None:
        """插入新行使视口脱离底部时仍跟随（插入前判定，而非插入后）。"""
        gui = self._gui()
        log_text = mock.Mock()
        log_text.yview.return_value = (0.0, 1.0)
        log_text.dlineinfo.return_value = None
        gui._log_text = log_text
        gui._recent_text = None
        gui._logs.append("普通行")
        gui._drain_logs()
        log_text.see.assert_called_once_with("end")

    def test_trim_recent_keeps_last_lines(self) -> None:
        """超出上限时清除头部行，仅保留最后若干行。"""
        gui = self._gui()
        text = mock.Mock()
        text.index.return_value = "30.0"
        gui._trim_recent(text)
        text.delete.assert_called_once_with("1.0", "11.0")

    def test_trim_recent_under_limit_noop(self) -> None:
        """未超上限不删除。"""
        gui = self._gui()
        text = mock.Mock()
        text.index.return_value = "5.0"
        gui._trim_recent(text)
        text.delete.assert_not_called()


@unittest.skipUnless(_tk_available(), "无显示环境")
class TkLogBindTest(unittest.TestCase):
    """日志文本区按键拦截绑定（窗口级，无显示环境自动跳过）。"""

    def test_build_pages_bind_readonly(self) -> None:
        """状态页与日志页构建的文本区均绑定按键拦截。"""
        import tkinter as tk
        from tkinter import ttk

        gui = TkGUI(_FakeCore())
        root = tk.Tk()
        root.withdraw()
        try:
            notebook = ttk.Notebook(root)
            gui._build_status_page(notebook)
            gui._build_logs_page(notebook)
            self.assertTrue(gui._recent_text.bind("<KeyPress>"))
            self.assertTrue(gui._log_text.bind("<KeyPress>"))
        finally:
            root.destroy()


@unittest.skipUnless(_tk_available(), "无显示环境")
class TkPlaceholderTest(unittest.TestCase):
    """插件路径输入框占位提示与悬停提示（窗口级，无显示环境自动跳过）。"""

    def _make_plugins_page(self) -> tuple[tk.Tk, TkGUI, ttk.Notebook]:
        """构造插件页（经构建函数创建）。"""
        import tkinter as tk
        from tkinter import ttk

        gui = TkGUI(_FakeCore())
        root = tk.Tk()
        root.withdraw()
        notebook = ttk.Notebook(root)
        gui._build_plugins_page(notebook)
        return root, gui, notebook

    def test_placeholder_shown_initially(self) -> None:
        """初始未输入时显示占位提示。"""
        root, gui, _notebook = self._make_plugins_page()
        try:
            self.assertEqual(gui._plugin_entry.get(), "输入插件路径")
        finally:
            root.destroy()

    def test_placeholder_clears_on_focus(self) -> None:
        """聚焦时占位清除、前景恢复。"""
        root, gui, _notebook = self._make_plugins_page()
        try:
            gui._plugin_placeholder._focus_in()
            self.assertEqual(gui._plugin_entry.get(), "")
            self.assertFalse(gui._plugin_placeholder._active)
        finally:
            root.destroy()

    def test_placeholder_restored_when_empty_on_focus_out(self) -> None:
        """失焦且为空时恢复占位。"""
        root, gui, _notebook = self._make_plugins_page()
        try:
            gui._plugin_placeholder._focus_in()
            gui._plugin_placeholder._focus_out()
            self.assertEqual(gui._plugin_entry.get(), "输入插件路径")
            self.assertTrue(gui._plugin_placeholder._active)
        finally:
            root.destroy()

    def test_placeholder_kept_when_typed_on_focus_out(self) -> None:
        """失焦但有输入时不清除内容。"""
        root, gui, _notebook = self._make_plugins_page()
        try:
            gui._plugin_placeholder._focus_in()
            gui._plugin_entry.insert(0, "C:/plugins/demo.py")
            gui._plugin_placeholder._focus_out()
            self.assertEqual(gui._plugin_entry.get(), "C:/plugins/demo.py")
            self.assertFalse(gui._plugin_placeholder._active)
        finally:
            root.destroy()

    def test_entry_and_load_button_have_tooltips(self) -> None:
        """输入框与加载按钮均绑定悬停提示。"""
        import tkinter as tk
        from tkinter import ttk

        root, gui, notebook = self._make_plugins_page()
        try:
            entry = gui._plugin_entry
            self.assertTrue(entry.bind("<Enter>"))
            self.assertTrue(entry.bind("<Leave>"))
            pages = {
                notebook.tab(child, "text"): child
                for child in notebook.winfo_children()
            }
            page = pages["插件"]
            bar = next(
                child for child in page.winfo_children() if isinstance(child, ttk.Frame)
            )
            load = next(
                child
                for child in bar.winfo_children()
                if isinstance(child, ttk.Button) and child.cget("text") == "加载"
            )
            self.assertTrue(load.bind("<Enter>"))
            self.assertTrue(load.bind("<Leave>"))
        finally:
            root.destroy()


class PlaceholderTest(unittest.TestCase):
    """通用占位组件（mock 输入框，无窗口依赖）。"""

    def _entry(self) -> mock.Mock:
        """假输入框。"""
        entry = mock.Mock()
        entry.get.return_value = ""
        return entry

    def test_init_sets_placeholder(self) -> None:
        """构造时写入占位文本并绑定聚焦事件。"""
        entry = self._entry()
        _Placeholder(entry, "提示")
        entry.insert.assert_called_once_with(0, "提示")
        entry.configure.assert_called_once_with(foreground="#a0a0a0")
        entry.bind.assert_any_call("<FocusIn>", mock.ANY, add="+")
        entry.bind.assert_any_call("<FocusOut>", mock.ANY, add="+")

    def test_focus_in_clears_placeholder_once(self) -> None:
        """聚焦清除占位且只清除一次。"""
        entry = self._entry()
        placeholder = _Placeholder(entry, "提示")
        placeholder._focus_in()
        entry.delete.assert_called_once_with(0, "end")
        entry.configure.assert_called_with(foreground="")
        self.assertFalse(placeholder._active)
        entry.delete.reset_mock()
        placeholder._focus_in()
        entry.delete.assert_not_called()

    def test_focus_out_restores_when_empty(self) -> None:
        """失焦且为空恢复占位。"""
        entry = self._entry()
        placeholder = _Placeholder(entry, "提示")
        placeholder._focus_in()
        placeholder._focus_out()
        entry.insert.assert_called_with(0, "提示")
        entry.configure.assert_called_with(foreground="#a0a0a0")
        self.assertTrue(placeholder._active)

    def test_focus_out_keeps_typed_content(self) -> None:
        """失焦但有输入不清除内容。"""
        entry = self._entry()
        placeholder = _Placeholder(entry, "提示")
        placeholder._focus_in()
        entry.insert.reset_mock()
        entry.get.return_value = "path.py"
        placeholder._focus_out()
        entry.insert.assert_not_called()
        self.assertFalse(placeholder._active)
