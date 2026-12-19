"""VTS 客户端封装。

基于 coovts.Plugin 连接 VTS WebSocket，处理连接/认证钩子、事件订阅、参数列表读取与参数注入。
线结构与语义对照： https://github.com/DenchiSoft/VTubeStudio
"""

from collections.abc import Callable
from typing import Any, Protocol, TypeVar

from coovts.plugin import Plugin, PluginState
from coovts.types.api import (
    ExpressionActivationRequest,
    ExpressionActivationResponse,
    ExpressionStateRequest,
    ExpressionStateResponse,
    HotkeyTriggerRequest,
    HotkeyTriggerResponse,
    HotkeysInCurrentModelRequest,
    HotkeysInCurrentModelResponse,
    InjectParameterDataRequest,
    InputParameterListRequest,
    InputParameterListResponse,
    Live2DParameterListRequest,
    Live2DParameterListResponse,
    ParameterValue,
)

from .logging_util import get_logger
from .status import StatusView

T = TypeVar("T")


class DisposableCallable(Protocol):
    """订阅句柄：按原样调用，另有异步 dispose 释放订阅。"""

    def __call__(self, *args: Any, **kwargs: Any) -> Any: ...

    async def dispose(self) -> Any: ...


class VTSClient:
    """coovts.Plugin 封装。

    host: VTS 主机名

    port: VTS WebSocket 端口

    token: 认证 token，可为空（空时 VTS 弹窗授权）

    plugin_name: 插件名

    plugin_developer: 插件开发者名
    """

    def __init__(
        self,
        host: str,
        port: int,
        token: str,
        plugin_name: str,
        plugin_developer: str,
        *,
        status: StatusView | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.token = token
        self.plugin_name = plugin_name
        self.plugin_developer = plugin_developer
        self.plugin: Plugin | None = None
        self._token_sink: Callable[[str], None] | None = None
        self._status = status

    @property
    def endpoint(self) -> str:
        """WebSocket 端点地址。"""
        return f"ws://{self.host}:{self.port}"

    @property
    def state(self) -> str:
        """当前连接状态名（PluginState 成员名）。"""
        if self.plugin is None:
            return PluginState.STOPPED.name
        return self.plugin.state.name

    @property
    def connected(self) -> bool:
        """是否已认证连接。"""
        return self.plugin is not None and self.plugin.state is PluginState.AUTHENTICATED

    def set_token_sink(self, sink: Callable[[str], None]) -> None:
        """设置 token 回写回调（获得新 token 时调用，明文）。"""
        self._token_sink = sink

    async def start(self) -> None:
        """构造 Plugin、注册钩子并启动运行。"""
        plugin = Plugin(
            plugin_name=self.plugin_name,
            plugin_developer=self.plugin_developer,
            authentication_token=self.token or None,
            endpoint=self.endpoint,
        )
        self.plugin = plugin
        self._register_hooks()
        plugin.run()
        self._publish()
        get_logger().info("VTS 客户端启动: %s", self.endpoint)

    async def stop(self) -> None:
        """停止并清理客户端。"""
        if self.plugin is not None:
            await self.plugin.stop()
            self.plugin = None
        self._publish()

    async def reconnect(self) -> None:
        """请求重连（断线重连）。"""
        if self.plugin is not None:
            await self.plugin.reconnect()

    async def get_input_parameters(self) -> InputParameterListResponse:
        """读取 VTS 追踪参数列表（default/custom 分列）。"""
        return await self.plugin.call_api(InputParameterListRequest())

    async def get_live2d_parameters(self) -> Live2DParameterListResponse:
        """读取全部 Live2D 参数实时值。"""
        return await self.plugin.call_api(Live2DParameterListRequest())

    async def inject_parameters(
        self,
        items: list[ParameterValue],
        *,
        face_found: bool = False,
        mode: str = "set",
    ) -> None:
        """向 VTS 注入参数数据。

        items: 参数值列表

        face_found: 是否检测到面部

        mode: set=直接设置，add=叠加
        """
        request = InjectParameterDataRequest(
            face_found=face_found,
            mode=mode,
            parameter_values=items,
        )
        await self.plugin.call_api(request)

    async def get_expressions(self) -> ExpressionStateResponse:
        """读取当前模型可用表情列表（含 active 状态与 details 信息）。"""
        return await self.plugin.call_api(ExpressionStateRequest(details=True))

    async def activate_expression(
        self,
        file: str,
        *,
        active: bool = True,
        fade_time: float = 0.25,
    ) -> ExpressionActivationResponse:
        """激活/停用表情（按 expressionFile 完整文件名精确匹配）。

        file: 表情文件名（含 .exp3.json/.exp.json 扩展名）

        active: True=激活，False=停用

        fade_time: 淡入秒数（0-2，默认 0.25）
        """
        get_logger().debug(
            "发送表情激活请求: file=%s active=%s fade=%s", file, active, fade_time
        )
        return await self.plugin.call_api(
            ExpressionActivationRequest(
                expression_file=file,
                fade_time=fade_time,
                active=active,
            )
        )

    async def get_hotkeys(self) -> HotkeysInCurrentModelResponse:
        """读取当前模型可用热键列表。"""
        return await self.plugin.call_api(HotkeysInCurrentModelRequest())

    async def trigger_hotkey(self, hotkey_id: str) -> HotkeyTriggerResponse:
        """按热键 ID 触发热键。

        hotkey_id: 热键唯一 ID
        """
        get_logger().debug("发送热键触发请求: id=%s", hotkey_id)
        return await self.plugin.call_api(
            HotkeyTriggerRequest(hotkey_id=hotkey_id)
        )

    def subscribe_event(
        self, model: type[T] | str, handler: Callable[[Any], Any]
    ) -> DisposableCallable:
        """订阅 VTS 事件并挂接处理器，返回带 dispose 的句柄。

        model: 事件数据模型类型或事件名（wire 名）

        dispose 只释放本句柄：从该事件注册中移除本处理器；事件不再有
        任何处理器时才向 VTS 退订。
        """
        registration = self.plugin.subscribe_event(model)
        return self._safe_disposable(registration, handler)

    def handle_event(
        self, model: type[T] | str, handler: Callable[[Any], Any]
    ) -> DisposableCallable:
        """注册 VTS 事件处理器（不立即订阅），返回带 dispose 的句柄。

        model: 事件数据模型类型或事件名（wire 名）

        dispose 语义同 subscribe_event：只移除本处理器，事件无其他处理器时才退订。
        """
        registration = self.plugin.handle_event(model)
        return self._safe_disposable(registration, handler)

    def _safe_disposable(
        self, registration: Any, handler: Callable[[Any], Any]
    ) -> DisposableCallable:
        """包装订阅句柄：dispose 仅移除本处理器，事件无其他处理器时才退订。"""
        base = getattr(registration, "_registration", registration)
        wrapped = registration(handler)
        plugin = self.plugin
        event_name = base.event_name

        async def _dispose() -> Any:
            reg = plugin.subscriptions.get(event_name) if plugin is not None else None
            if reg is None or reg is not base:
                return None
            reg.handlers[:] = [
                (model, fn) for model, fn in reg.handlers if fn is not handler
            ]
            if reg.handlers:
                return None
            return await reg.dispose()

        wrapped.dispose = _dispose
        return wrapped

    def _register_hooks(self) -> None:
        """注册生命周期钩子（仅记录日志与 token 回写）。"""
        plugin = self.plugin
        plugin.on_connecting(self._on_connecting)
        plugin.on_connected(self._on_connected)
        plugin.on_authenticated(self._on_authenticated)
        plugin.on_authentication_token_got(self._on_token_got)
        plugin.on_authenticate_failed(self._on_auth_failed)
        plugin.on_connection_closed(self._on_closed)
        plugin.on_connect_failed(self._on_connect_failed)
        plugin.on_subscribe_failed(self._on_subscribe_failed)

    def _publish(self) -> None:
        """发布连接状态到状态视图。"""
        if self._status is not None:
            self._status.update(
                vts={"state": self.state, "connected": self.connected}
            )

    async def _on_connecting(self) -> None:
        """连接中。"""
        self._publish()
        get_logger().info("VTS 连接中: %s", self.endpoint)

    async def _on_connected(self) -> None:
        """已连接。"""
        self._publish()
        get_logger().info("VTS 已连接: %s", self.endpoint)

    async def _on_authenticated(self) -> None:
        """认证成功。"""
        self._publish()
        get_logger().info("VTS 认证成功，事件订阅已重发")

    async def _on_token_got(self, token: str) -> None:
        """获得新认证 token（明文回写配置，不回显日志）。"""
        self._publish()
        get_logger().info("VTS 已获取认证 token（已回写配置）")
        if self._token_sink is not None:
            self._token_sink(token)

    async def _on_auth_failed(self, error: Exception) -> None:
        """认证失败。"""
        self._publish()
        get_logger().error("VTS 认证失败: %s", error)

    async def _on_closed(self, error: Exception) -> None:
        """连接关闭。"""
        self._publish()
        get_logger().warning("VTS 连接关闭: %s", error)

    async def _on_connect_failed(self, error: Exception) -> None:
        """连接失败。"""
        self._publish()
        get_logger().warning("VTS 连接失败: %s", error)

    async def _on_subscribe_failed(self, registration: Any, error: Exception) -> None:
        """事件订阅发送失败（如公测版专属事件在正式版被拒）。"""
        name = getattr(registration, "event_name", registration)
        get_logger().warning("事件订阅失败: %s (%s)", name, error)
