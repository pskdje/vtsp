"""模型表情/动画实时状态监听。

由插件核心统一维护：周期轮询表情/动画列表（经上下文获取方法），
订阅模型动画/热键/表情切换事件跟踪播放与待机状态，全部写入
StatusView 的 live 字段，供 GUI 等界面复用（界面不各自监听
或轮询）。事件订阅与轮询均在事件循环内运行，状态修改不跨线程。
"""

import asyncio
from typing import Any

from coovts.types.event import (
    ExpressionToggledEventConfig,
    ExpressionToggledEventData,
    HotkeyTriggeredEventData,
    ModelAnimationEventData,
)

from .logging_util import get_logger
from .status import StatusView
from .context import Context
from .vtsclient import VTSClient

_ANIMATION_SUFFIXES: tuple[str, ...] = (".motion3.json", ".motion.json")
"""动画文件扩展名。"""

_EXPRESSION_SUFFIXES: tuple[str, ...] = (".exp3.json", ".exp.json")
"""表情文件扩展名。"""

_POLL_INTERVAL: float = 1.0
"""表情/动画列表轮询间隔（秒）。"""


def _strip_suffix(name: str, suffixes: tuple[str, ...]) -> str:
    """去掉名称末尾匹配的文件扩展名（不区分大小写）。"""
    lower = name.lower()
    for suffix in suffixes:
        if lower.endswith(suffix):
            return name[: -len(suffix)]
    return name


class ModelStateMonitor:
    """模型表情/动画实时状态监听。

    ctx: 上下文（经 get_expressions/get_animations 轮询）

    vts: VTS 客户端（经 plugin 订阅事件）

    status: 状态视图（live 字段发布）
    """

    def __init__(self, ctx: Context, vts: VTSClient, status: StatusView) -> None:
        self._ctx = ctx
        self._vts = vts
        self._status = status
        self._task: asyncio.Task | None = None
        self._subscriptions: list[Any] = []
        self._expressions: list[dict[str, Any]] = []
        self._animations: list[dict[str, Any]] = []
        self._playing: set[str] = set()
        self._idle: str | None = None
        self._connected = False

    async def start(self) -> None:
        """订阅动画/热键/表情切换事件并启动轮询任务。"""
        self._subscribe(ModelAnimationEventData, self._on_animation_event)
        self._subscribe(HotkeyTriggeredEventData, self._on_hotkey_event)
        self._subscribe(
            ExpressionToggledEventData,
            self._on_expression_event,
            ExpressionToggledEventConfig(send_all_active_states_on_subscription=True),
        )
        self._task = asyncio.create_task(self._poll_loop())

    async def stop(self) -> None:
        """取消轮询任务并退订全部事件。"""
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        for subscription in self._subscriptions:
            try:
                await subscription.dispose()
            except Exception as exc:
                get_logger().warning("事件退订失败: %s", exc)
        self._subscriptions.clear()

    async def refresh(self) -> None:
        """立即轮询一次表情/动画列表并发布状态。"""
        await self._poll_once()

    async def _poll_loop(self) -> None:
        """周期轮询表情/动画列表。"""
        while True:
            try:
                await self._poll_once()
            except Exception as exc:
                get_logger().warning("模型状态轮询失败: %s", exc)
            await asyncio.sleep(_POLL_INTERVAL)

    async def _poll_once(self) -> None:
        """轮询一次表情/动画列表并发布状态。"""
        expressions = await self._ctx.get_expressions()
        animations = await self._ctx.get_animations()
        self._expressions = list(expressions or [])
        self._animations = list(animations or [])
        self._connected = expressions is not None and animations is not None
        known = {item.get("name") for item in self._animations}
        self._playing.intersection_update(known)
        if self._idle not in known:
            self._idle = None
        self._publish()

    def _on_animation_event(self, data: Any) -> None:
        """模型动画事件：一次性动画开始/结束更新播放状态（idle 忽略）。"""
        try:
            if getattr(data, "is_idle_animation", False):
                return
            name = _strip_suffix(
                getattr(data, "animation_name", ""), _ANIMATION_SUFFIXES
            )
            if not name:
                return
            event_type = getattr(data, "animation_event_type", "")
            if event_type == "End":
                self._playing.discard(name)
            elif event_type == "Start":
                self._playing.add(name)
            self._publish()
        except Exception:
            pass

    def _on_hotkey_event(self, data: Any) -> None:
        """热键事件：待机动画切换更新当前待机动画。"""
        try:
            if getattr(data, "hotkey_action", "") != "ChangeIdleAnimation":
                return
            name = _strip_suffix(
                getattr(data, "hotkey_file", ""), _ANIMATION_SUFFIXES
            )
            if name:
                self._idle = name
                self._publish()
        except Exception:
            pass

    def _on_expression_event(self, data: Any) -> None:
        """表情切换事件：更新对应表情激活状态（仅公测版 VTS 推送）。"""
        try:
            name = _strip_suffix(
                getattr(data, "expression_file", ""), _EXPRESSION_SUFFIXES
            )
            if not name:
                return
            active = bool(getattr(data, "active", False))
            for item in self._expressions:
                if item.get("name") == name:
                    item["active"] = active
                    self._publish()
                    return
        except Exception:
            pass

    def _subscribe(self, model: Any, handler: Any, config: Any = None) -> None:
        """声明事件订阅（连接认证后由 coovts 自动发送，断开重连后再次重发）。"""
        plugin = getattr(self._vts, "plugin", None)
        if plugin is None:
            return
        try:
            if config is not None:
                registration = plugin.subscribe_event(model, config)
            else:
                registration = plugin.subscribe_event(model)
            subscription = registration(handler)
            self._subscriptions.append(subscription)
        except Exception as exc:
            get_logger().warning(
                "事件订阅失败: %s (%s)", getattr(model, "__name__", model), exc
            )

    def _publish(self) -> None:
        """发布实时状态到状态视图 live 字段。"""
        self._status.update(
            live={
                "connected": self._connected,
                "expressions": list(self._expressions),
                "animations": list(self._animations),
                "playing": sorted(self._playing),
                "idle": self._idle,
            }
        )
