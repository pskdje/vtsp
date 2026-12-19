"""插件管理器。

统一插件的 Python 模块与子进程两种形式：.py 且非强制 → 模块形式（进程内）；
否则 → 子进程 + PluginProxy。插件可热加载，卸载时完全清除其注册的扩展。
"""

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any

from ..context import Context
from ..logging_util import get_logger
from ..status import StatusView
from ..subprocess.manager import SubprocessManager
from ..subprocess.protocol import MODE_PLUGIN, RpcError, RpcRegistry, register_context_methods
from . import PluginBase


class PluginManager:
    """插件管理器"""

    def __init__(
        self,
        ctx: Context,
        *,
        interpreters: dict[str, str] | None = None,
        force_subprocess: bool = False,
        subprocess: SubprocessManager | None = None,
        status: StatusView | None = None,
    ) -> None:
        """初始化插件管理器。

        ctx: 上下文环境

        interpreters: 扩展名→解释器映射

        force_subprocess: 强制 .py 也走子进程形式

        subprocess: 子进程管理器（可注入，默认新建）

        status: 状态视图（可选，发布插件数量）
        """
        self._ctx = ctx
        self._force = force_subprocess
        self._subprocess = subprocess or SubprocessManager(interpreters)
        self._status = status
        self._plugins: dict[str, PluginBase] = {}
        self._extension_keys: dict[str, list[str]] = {}
        self._subscriptions: dict[str, list[tuple[str, Any]]] = {}
        self._proc_ids: dict[str, str] = {}
        self._publish()

    def _publish(self) -> None:
        """发布插件数量到状态视图。"""
        if self._status is not None:
            self._status.update(plugins=self.count())

    async def load(
        self, path: str | Path, *, force_subprocess: bool = False
    ) -> str:
        """加载插件，返回插件名。

        path: 插件文件路径

        force_subprocess: 强制子进程形式
        """
        p = Path(path).resolve()
        if p.suffix.lower() == ".py" and not (force_subprocess or self._force):
            return await self._load_module(p)
        return await self._load_subprocess(p)

    async def unload(self, name: str) -> None:
        """卸载插件：调 unload、取消事件监听、清除注册的扩展、终止子进程（如有）。"""
        plugin = self._plugins.pop(name, None)
        proc_id = self._proc_ids.pop(name, None)
        if plugin is None and proc_id is None:
            return
        if plugin is not None:
            try:
                await plugin.unload()
            except Exception as exc:
                get_logger().exception("插件卸载失败: %s (%s)", name, exc)
        for _event_name, disposable in self._subscriptions.pop(name, []):
            try:
                await disposable.dispose()
                get_logger().info("插件事件监听已清除: %s", name)
            except Exception as exc:
                get_logger().error("插件事件监听清除失败: %s (%s)", name, exc)
        for key in self._extension_keys.pop(name, []):
            if self._ctx.unregister_extension(key):
                get_logger().info("扩展已清除: %s", key)
        if proc_id is not None:
            await self._subprocess.terminate(proc_id)
        get_logger().info("插件已卸载: %s", name)
        self._publish()

    async def unload_all(self) -> None:
        """卸载全部插件。"""
        for name in list(self._plugins):
            await self.unload(name)
        for proc_id in list(self._proc_ids):
            await self._subprocess.terminate(proc_id)
        self._proc_ids.clear()
        self._publish()

    def names(self) -> list[str]:
        """已加载插件名列表。"""
        return sorted(self._plugins)

    def count(self) -> int:
        """已加载插件数量。"""
        return len(self._plugins)

    def get(self, name: str) -> PluginBase | None:
        """按名获取插件。"""
        return self._plugins.get(name)

    async def _load_module(self, p: Path) -> str:
        """模块形式加载（进程内）。"""
        module = _load_module_file(p)
        plugin_cls = _find_plugin_class(module)
        plugin = plugin_cls()
        owned = OwnedContext(self._ctx, owner=plugin.name)
        try:
            await plugin.load(owned)
        except Exception:
            get_logger().error("插件加载失败: %s (%s)", plugin.name, p)
            raise
        self._plugins[plugin.name] = plugin
        self._extension_keys[plugin.name] = list(owned.keys)
        self._subscriptions[plugin.name] = list(owned.subscriptions)
        self._publish()
        get_logger().info(
            "插件已加载: %s v%s (%s)", plugin.name, plugin.version, p
        )
        return plugin.name

    async def _load_subprocess(self, p: Path) -> str:
        """子进程形式加载（PluginProxy 桥接）。"""
        registry = RpcRegistry()
        keys: list[str] = []
        subs: list[tuple[str, Any]] = []
        register_context_methods(
            registry,
            self._ctx,
            mode=MODE_PLUGIN,
            extension_keys=keys,
            subscriptions=subs,
        )
        proc_id = await self._subprocess.spawn(
            p, MODE_PLUGIN, registry=registry
        )
        try:
            result = await self._subprocess.call(proc_id, "load")
        except Exception:
            await self._subprocess.terminate(proc_id)
            raise
        name = result.get("name") if isinstance(result, dict) else None
        name = name or p.stem
        proxy = PluginProxy(name, proc_id, self._subprocess)
        self._plugins[name] = proxy
        self._proc_ids[name] = proc_id
        self._extension_keys[name] = list(keys)
        self._subscriptions[name] = list(subs)
        self._publish()
        get_logger().info("插件已加载（子进程）: %s (%s)", name, p)
        return name


class PluginProxy(PluginBase):
    """子进程插件的本地代理"""

    def __init__(
        self, name: str, proc_id: str, subprocess: SubprocessManager
    ) -> None:
        """子进程插件的本地代理。

        name: 插件名

        version: 版本号

        description: 插件说明
        """
        self.name: str = name
        self.version: str = ""
        self.description: str = ""
        self._proc_id = proc_id
        self._subprocess = subprocess

    async def load(self, ctx: Context) -> None:
        """子进程插件的加载已在 spawn 时完成。"""
        return None

    async def unload(self) -> None:
        """通知子进程卸载插件。"""
        try:
            await self._subprocess.call(self._proc_id, "unload")
        except RpcError:
            pass


class OwnedContext:
    """记录插件注册扩展键与事件订阅的上下文包装。

    插件卸载时（PluginManager.unload 或 core 内置插件卸载）按登记统一取消事件监听并清除扩展。
    """

    def __init__(self, ctx: Context, owner: str | None = None) -> None:
        """插件注册扩展键与事件订阅的上下文包装。"""
        self._ctx = ctx
        self._owner = owner
        self.keys: list[str] = []
        self.subscriptions: list[tuple[str, Any]] = []

    def register_extension(self, key: str, obj: Any) -> None:
        """注册扩展并记录归属键。"""
        self._ctx.register_extension(key, obj)
        self.keys.append(key)

    def unregister_extension(self, key: str) -> bool:
        """注销扩展。"""
        return self._ctx.unregister_extension(key)

    def subscribe_event(
        self, model: Any, handler: Any
    ) -> Any:
        """订阅 VTS 事件并记录归属订阅（返回带 dispose 的句柄）。"""
        disposable = self._ctx.subscribe_event(model, handler)
        self.subscriptions.append((model, disposable))
        return disposable

    def handle_event(
        self, model: Any, handler: Any
    ) -> Any:
        """注册 VTS 事件处理器并记录归属订阅（返回带 dispose 的句柄）。"""
        disposable = self._ctx.handle_event(model, handler)
        self.subscriptions.append((model, disposable))
        return disposable

    def log(self, message: str) -> None:
        """打印信息。"""
        if self._owner:
            self._ctx.log("[插件 %s] %s" % (self._owner, message))
        else:
            self._ctx.log(message)

    def __getattr__(self, name: str) -> Any:
        """转发其余成员到真实上下文。"""
        return getattr(self._ctx, name)


def _load_module_file(path: Path) -> Any:
    """从文件加载模块。"""
    name = "_vtsp_plugin_" + re.sub(r"[^A-Za-z0-9_]", "_", str(path))
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载插件模块: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _find_plugin_class(module: Any) -> type:
    """在模块中查找 PluginBase 子类。"""
    for value in vars(module).values():
        if (
            isinstance(value, type)
            and issubclass(value, PluginBase)
            and value is not PluginBase
        ):
            return value
    raise ValueError("插件模块未定义 PluginBase 子类")
