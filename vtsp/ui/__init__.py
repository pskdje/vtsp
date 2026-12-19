"""内置的 UI 界面：名单与统一创建入口。

模块顶层仅导入基础件与纯日志界面；其余界面在 create_ui 的创建分支内按需
导入，避免因导入重量级 GUI 依赖产生顶层负担。
"""

import sys
from typing import TYPE_CHECKING, Callable

from ..logging_util import get_logger
from ..terminal import is_terminal
from .base import LogHandlerBridge, UI
from .log_ui import LogUI

if TYPE_CHECKING:
    from ..core import PluginCore


def _create_terminal_gui(core: "PluginCore") -> UI:
    """创建终端 GUI；stdout 非终端时告警回退到日志界面。

    core: 插件核心
    """
    if not is_terminal(sys.stdout):
        get_logger().warning("stdout 非终端，回退到日志界面")
        return LogUI()
    from .gui import TerminalGUI

    return TerminalGUI(core)


def _create_tk_gui(core: "PluginCore") -> UI:
    """创建 Tk GUI；tkinter 不可用时告警回退到日志界面。

    core: 插件核心
    """
    try:
        from .tk_gui import TkGUI
    except Exception as exc:
        get_logger().warning("Tk GUI 不可用（%s），回退到日志界面", exc)
        return LogUI()
    return TkGUI(core)


_UI_FACTORIES: dict[str, Callable[["PluginCore"], UI]] = {
    "log": lambda _core: LogUI(),
    "gui": _create_terminal_gui,
    "tk": _create_tk_gui,
}
"""UI 名字 → 延迟工厂（顶层不导入对应 UI 类）。"""


def names() -> list[str]:
    """可用 UI 名字列表（cli 的 --ui choices 引用）。"""
    return list(_UI_FACTORIES)


def create_ui(name: str, core: "PluginCore") -> UI:
    """按名字创建 UI；未知名字/不可用均告警回退到日志界面。

    name: UI 名字

    core: 插件核心
    """
    factory = _UI_FACTORIES.get(name)
    if factory is None:
        get_logger().warning("未知界面类型 %r，回退到日志界面", name)
        return LogUI()
    return factory(core)


__all__: list[str] = ["UI", "LogHandlerBridge", "LogUI", "names", "create_ui"]
"""公开导出列表。"""
