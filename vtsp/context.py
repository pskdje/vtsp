"""上下文环境。

插件提供统一的上下文环境供插件访问；行动编排脚本经中间层（ScriptContext）
有限访问。上下文提供实时参数、快照参数、设置/归还参数、生成器、行动存储、
VTS 事件与行动编排入口。
"""

from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, TypeVar
import warnings

from coovts.errors import NetworkError
from coovts.types.api import ParameterValue

from .actions import ActionRunner, ActionStore
from .generators import GeneratorRegistry
from .transitions import TransitionRegistry
from .logging_util import get_logger
from .models import ActionData, ParamTarget, TransitionSpec, coerce_target
from .status import StatusView
from .vtsclient import DisposableCallable, VTSClient

if TYPE_CHECKING:
    from logging import Logger
    from .plugins import PluginManager
    from .scripts import ScriptManager

T = TypeVar("T")

_SNAPSHOT_TTL: float = 60.0
"""快照新鲜度阈值（秒）：获取快照时距上次更新超过该值先刷新。"""

_EXPRESSION_SUFFIXES: tuple[str, ...] = (".exp3.json", ".exp.json")
"""表情文件扩展名。"""

_ANIMATION_SUFFIXES: tuple[str, ...] = (".motion3.json", ".motion.json")
"""动画文件扩展名。"""

_ANIMATION_HOTKEY_TYPES: frozenset[str] = frozenset(
    {"TriggerAnimation", "ChangeIdleAnimation"}
)
"""可用于触发/切换动画的热键类型。"""


def _strip_suffix(name: str, suffixes: tuple[str, ...]) -> str:
    """去掉名称末尾匹配的文件扩展名（不区分大小写）。"""
    lower = name.lower()
    for suffix in suffixes:
        if lower.endswith(suffix):
            return name[: -len(suffix)]
    return name


class Context(ABC):
    """上下文环境抽象基类。"""

    @property
    def logger(self) -> Logger:
        """统一日志记录器。"""
        return get_logger()

    @property
    @abstractmethod
    def running_script(self) -> str | None:
        """当前正在运行的脚本 id（无则 None，脚本互斥）。"""

    @abstractmethod
    def log(self, message: str) -> None:
        """打印信息。"""

    @property
    @abstractmethod
    def generators(self) -> GeneratorRegistry:
        """参数生成器注册表。"""

    @property
    @abstractmethod
    def transitions(self) -> TransitionRegistry:
        """参数过渡器注册表。"""

    @property
    @abstractmethod
    def actions(self) -> ActionStore:
        """行动存储。"""

    @property
    @abstractmethod
    def scripts(self) -> ScriptManager:
        """行动编排脚本管理器。"""

    @abstractmethod
    async def get_live_parameters(self) -> dict[str, float] | None:
        """获取实时参数并缓存为快照。"""

    @abstractmethod
    async def get_snapshot_parameters(
        self, names: list[str] | None = None
    ) -> dict[str, float] | None:
        """获取快照参数（无快照时先取实时）。"""

    @abstractmethod
    async def set_parameters(
        self, items: list[ParamTarget | dict[str, Any]], *, hold: bool = True
    ) -> bool:
        """设置参数（hold=True 进入重发集合）。"""

    @abstractmethod
    async def transition_parameters(
        self, items: list[dict[str, Any]]
    ) -> None:
        """指定时长从当前受控值过渡到目标值（未受控/参数非法抛 ValueError）。"""

    @abstractmethod
    async def return_parameters(self, names: list[str]) -> None:
        """归还参数。"""

    @abstractmethod
    async def restore_all(self) -> list[str]:
        """恢复全部受控参数并归还控制，返回当前受控的参数名。"""

    @abstractmethod
    async def run_action(
        self,
        action_id: str,
        tracks: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """执行行动（静态→脚本→临时）。"""

    @abstractmethod
    async def get_expressions(self) -> list[dict[str, Any]] | None:
        """获取模型可用表情列表（name 去扩展名，含 file/active）。"""

    @abstractmethod
    async def use_expression(
        self, name: str, *, active: bool = True
    ) -> bool:
        """调用表情（激活/停用）。"""

    @abstractmethod
    async def get_animations(self) -> list[dict[str, Any]] | None:
        """获取模型可用动画列表（name 去扩展名，含 file/type）。"""

    @abstractmethod
    async def use_animation(self, name: str) -> bool:
        """调用动画（经热键触发）。"""

    @abstractmethod
    def subscribe_event(
        self, model: type[T] | str, handler: Any
    ) -> DisposableCallable:
        """订阅 VTS 事件。"""

    @abstractmethod
    def handle_event(
        self, model: type[T] | str, handler: Any
    ) -> DisposableCallable:
        """注册 VTS 事件处理器（不立即订阅）。"""

    @abstractmethod
    def register_extension(self, key: str, obj: Any) -> None:
        """插件注册功能。"""

    @abstractmethod
    def unregister_extension(self, key: str) -> bool:
        """注销扩展，返回是否存在。"""

    @property
    @abstractmethod
    def plugins(self) -> PluginManager:
        """插件管理器。"""

    @abstractmethod
    async def get_status(self) -> dict[str, Any]:
        """获取状态快照。"""

    @abstractmethod
    async def request_shutdown(self) -> bool:
        """请求退出（配置拒绝时返回 False）。"""


class DefaultContext(Context):
    """默认上下文实现。"""

    def __init__(
        self,
        vts: VTSClient,
        runner: ActionRunner,
        store: ActionStore,
        scripts: ScriptManager,
        generators: GeneratorRegistry,
        transitions: TransitionRegistry,
        status: StatusView,
        *,
        plugins: PluginManager | None = None,
        allow_request_shutdown: bool = True,
        shutdown: Callable[[], None] | None = None,
    ) -> None:
        self._vts = vts
        self._runner = runner
        self._store = store
        self._scripts = scripts
        self._generators = generators
        self._transitions = transitions
        self._status = status
        self._plugins: PluginManager | None = plugins
        self._allow_request_shutdown = allow_request_shutdown
        self._shutdown = shutdown
        self._extensions: dict[str, Any] = {}
        self._expression_files: dict[str, str] = {}
        self._animation_hotkeys: dict[str, str] = {}
        self._scripts.set_done_callback(self._on_script_done)

    @property
    def generators(self) -> GeneratorRegistry:
        """参数生成器注册表。"""
        return self._generators

    @property
    def transitions(self) -> TransitionRegistry:
        """参数过渡器注册表。"""
        return self._transitions

    @property
    def actions(self) -> ActionStore:
        """行动存储。"""
        return self._store

    @property
    def scripts(self) -> ScriptManager:
        """行动编排脚本管理器。"""
        return self._scripts

    @property
    def plugins(self) -> PluginManager:
        """插件管理器（未装配时抛 RuntimeError）。"""
        if self._plugins is None:
            raise RuntimeError("插件管理器未就绪")
        return self._plugins

    @property
    def running_script(self) -> str | None:
        """当前正在运行的脚本 id（无则 None，读脚本管理器）。"""
        return self._scripts.running()

    def _on_script_done(self, script_id: str) -> None:
        """脚本运行结束后清除执行器脚本状态标记。

        script_id: 已结束的脚本 id（仅作回调签名，不据此过滤）
        """
        self._runner.clear_script()

    def bind_plugins(self, plugins: PluginManager) -> None:
        """装配后注入插件管理器（避免构造循环依赖）。"""
        self._plugins = plugins

    def log(self, message: str) -> None:
        """打印信息。"""
        get_logger().debug("%s", message)

    async def get_status(self) -> dict[str, Any]:
        """获取状态快照（StatusView 锁保护副本；未提供时返回空字典）。"""
        if self._status is None:
            return {}
        return self._status.snapshot()

    async def request_shutdown(self) -> bool:
        """请求退出；配置拒绝或未提供退出回调时返回 False。"""
        if not self._allow_request_shutdown or self._shutdown is None:
            get_logger().warning("请求退出被配置拒绝")
            return False
        self._shutdown()
        return True

    async def get_live_parameters(self) -> dict[str, float] | None:
        """获取实时参数并缓存为快照（未连接返回 None 且不更新快照）。"""
        if not self._vts.connected:
            return None
        try:
            resp = await self._vts.get_live2d_parameters()
        except NetworkError:
            return None
        values = {p.name: p.value for p in resp.parameters}
        self._runner.set_snapshot(values)
        return dict(values)

    async def get_snapshot_parameters(
        self, names: list[str] | None = None
    ) -> dict[str, float] | None:
        """获取快照参数（快照为空或超 60 秒未更新时先取实时，未连接沿用旧快照）。

        names: 参数名过滤列表，缺省返回全部
        """
        if not self._runner.snapshot_fresh(_SNAPSHOT_TTL):
            await self.get_live_parameters()
        snapshot = self._runner.snapshot()
        if not snapshot:
            return None
        if names is None:
            return snapshot
        return {n: snapshot[n] for n in names if n in snapshot}

    async def set_parameters(
        self, items: list[ParamTarget | dict[str, Any]], *, hold: bool = True
    ) -> bool:
        """设置参数；返回是否成功。

        items: 参数目标列表（对象或字典）

        hold: True=进入重发集合（未连接也登记，连接后生效），False=立即注入一次
        """
        targets = [coerce_target(item) for item in items]
        if hold:
            await self._runner.set_manual(targets)
            return True
        if not self._vts.connected:
            return False
        try:
            await self._vts.inject_parameters(
                [
                    ParameterValue(id=t.name, value=t.value, weight=t.weight)
                    for t in targets
                ]
            )
        except NetworkError:
            return False
        return True

    async def transition_parameters(
        self, items: list[dict[str, Any]]
    ) -> None:
        """指定时长从当前受控值过渡到目标值；未受控/参数非法抛 ValueError。

        items: 每项 {name, value, weight?, duration, easing?}
        """
        entries: list[tuple[ParamTarget, float, tuple[str, dict[str, Any]]]] = []
        for item in items:
            if not isinstance(item, dict):
                raise ValueError(f"过渡项须为对象: {item}")
            target = ParamTarget.model_validate(item)
            duration = item.get("duration")
            if (
                not isinstance(duration, (int, float))
                or isinstance(duration, bool)
                or duration <= 0
            ):
                raise ValueError(f"过渡时长必须为正数: {target.name}")
            easing_raw = item.get("easing")
            if easing_raw is None:
                easing: tuple[str, dict[str, Any]] = ("linear", {})
            elif isinstance(easing_raw, str):
                easing = (easing_raw, {})
            elif isinstance(easing_raw, dict):
                spec = TransitionSpec.model_validate(easing_raw)
                easing = (spec.type, spec.model_dump(exclude={"type"}))
            else:
                raise ValueError(f"过渡 easing 无效: {easing_raw}")
            if not self._transitions.has(easing[0]):
                warnings.warn(f"未知过渡器，回退 linear: {easing[0]}", stacklevel=2)
                easing = ("linear", {})
            else:
                try:
                    self._transitions.apply(easing[0], 0.5, easing[1])
                except Exception as exc:
                    raise ValueError(
                        f"过渡器参数非法: {easing[0]} ({exc})"
                    ) from exc
            entries.append((target, float(duration), easing))
        await self._runner.transition_manual(entries)

    async def return_parameters(self, names: list[str]) -> None:
        """归还参数。

        names: 要归还的参数名列表
        """
        await self._runner.release(list(names))

    async def restore_all(self) -> list[str]:
        """恢复全部受控参数并归还控制，返回当前受控的参数名。"""
        return await self._runner.restore_all()

    async def run_action(
        self,
        action_id: str,
        tracks: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """执行行动（静态→脚本→临时）。

        action_id: 行动/脚本 id，提供 tracks 时作为临时编排标识名

        tracks: 临时轨道编排列表（提供时按 __temp__+action_id 执行）
        """
        if tracks is not None:
            action = ActionData(id="__temp__" + action_id, tracks=tracks)
            await self._runner.start_action(action)
            return {"status": "running", "action_id": action.id}
        data = self._store.get(action_id)
        if data is not None:
            await self._runner.start_action(data)
            return {"status": "running", "action_id": action_id}
        if self._scripts.has(action_id):
            self._runner.mark_script(action_id)
            try:
                await self._scripts.start(action_id)
            except ValueError:
                self._runner.clear_script()
                raise
            return {"status": "running", "action_id": action_id}
        raise ValueError(f"未找到行动或脚本: {action_id}")

    async def get_expressions(self) -> list[dict[str, Any]] | None:
        """获取模型可用表情列表（name 去扩展名，含 file/active）。

        未连接返回 None；已连接刷新表情文件名缓存。
        """
        if not self._vts.connected:
            return None
        try:
            resp = await self._vts.get_expressions()
        except NetworkError:
            return None
        items: list[dict[str, Any]] = []
        self._expression_files.clear()
        for expr in resp.expressions:
            name = _strip_suffix(expr.file, _EXPRESSION_SUFFIXES)
            self._expression_files[name] = expr.file
            items.append({"name": name, "file": expr.file, "active": expr.active})
        return items

    async def use_expression(self, name: str, *, active: bool = True) -> bool:
        """调用表情（激活/停用）。

        name: 表情名（去扩展名，也接受带扩展名的文件名）

        active: True=激活，False=停用
        """
        if not self._vts.connected:
            return False
        file = self._match_expression(name)
        if file is None:
            if await self.get_expressions() is None:
                return False
            file = self._match_expression(name)
        if file is None:
            raise ValueError(f"未找到表情: {name}")
        try:
            await self._vts.activate_expression(file, active=active)
        except NetworkError:
            return False
        except Exception as exc:
            get_logger().warning("表情调用失败: %s (%s)", name, exc)
            return False
        return True

    async def get_animations(self) -> list[dict[str, Any]] | None:
        """获取模型可用动画列表（name 去扩展名，含 file/type）。

        未连接返回 None；已连接刷新动画热键 ID 缓存。
        """
        if not self._vts.connected:
            return None
        try:
            resp = await self._vts.get_hotkeys()
        except NetworkError:
            return None
        items: list[dict[str, Any]] = []
        self._animation_hotkeys.clear()
        for hotkey in resp.available_hotkeys:
            if hotkey.type not in _ANIMATION_HOTKEY_TYPES or not hotkey.file:
                continue
            name = _strip_suffix(hotkey.file, _ANIMATION_SUFFIXES)
            self._animation_hotkeys[name] = hotkey.hotkey_id
            items.append({"name": name, "file": hotkey.file, "type": hotkey.type})
        return items

    async def use_animation(self, name: str) -> bool:
        """调用动画（经热键触发）。

        name: 动画名（去扩展名，也接受带扩展名的文件名）
        """
        if not self._vts.connected:
            return False
        hotkey_id = self._match_animation(name)
        if hotkey_id is None:
            if await self.get_animations() is None:
                return False
            hotkey_id = self._match_animation(name)
        if hotkey_id is None:
            raise ValueError(f"未找到动画: {name}")
        try:
            await self._vts.trigger_hotkey(hotkey_id)
        except NetworkError:
            return False
        except Exception as exc:
            get_logger().warning("动画调用失败: %s (%s)", name, exc)
            return False
        return True

    def _match_expression(self, name: str) -> str | None:
        """按去扩展名后的名字匹配表情文件（缓存）。"""
        stripped = _strip_suffix(name, _EXPRESSION_SUFFIXES)
        return self._expression_files.get(stripped)

    def _match_animation(self, name: str) -> str | None:
        """按去扩展名后的名字匹配动画热键 ID（缓存）。"""
        stripped = _strip_suffix(name, _ANIMATION_SUFFIXES)
        return self._animation_hotkeys.get(stripped)

    def subscribe_event(
        self, model: type[T] | str, handler: Any
    ) -> DisposableCallable:
        """订阅 VTS 事件。

        model: 事件数据模型类型或事件名（wire 名）

        handler: 事件处理器
        """
        return self._vts.subscribe_event(model, handler)

    def handle_event(
        self, model: type[T] | str, handler: Any
    ) -> DisposableCallable:
        """注册 VTS 事件处理器（不立即订阅）。

        model: 事件数据模型类型或事件名（wire 名）

        handler: 事件处理器
        """
        return self._vts.handle_event(model, handler)

    def register_extension(self, key: str, obj: Any) -> None:
        """插件注册功能。

        key: 扩展键名

        obj: 扩展对象
        """
        self._extensions[key] = obj

    def unregister_extension(self, key: str) -> bool:
        """注销扩展，返回是否存在。

        key: 扩展键名
        """
        return self._extensions.pop(key, None) is not None
