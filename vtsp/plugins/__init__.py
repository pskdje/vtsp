"""插件系统：可热加载、可访问完整上下文环境的扩展插件。

插件有 Python 模块与子进程两种形式，统一由 PluginManager 管理。
"""

from abc import ABC, abstractmethod

from ..context import Context


class PluginBase(ABC):
    """插件基类。

    name: 插件名

    version: 版本号

    description: 插件说明
    """

    name: str = "plugin"
    version: str = "0.0.0"
    description: str = ""

    @abstractmethod
    async def load(self, ctx: Context) -> None:
        """加载插件（主动向上下文注册功能）。

        ctx: 完整上下文环境
        """

    @abstractmethod
    async def unload(self) -> None:
        """卸载插件（完全清理注册的数据）。"""


from .manager import OwnedContext, PluginManager  # noqa: E402
from .random_gen import RandomGenPlugin  # noqa: E402
from .transitions import TransitionsPlugin  # noqa: E402

__all__: list[str] = [
    "PluginBase",
    "PluginManager",
    "OwnedContext",
    "RandomGenPlugin",
    "TransitionsPlugin",
]
"""公开导出列表。"""
