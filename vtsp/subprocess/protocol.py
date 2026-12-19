"""子进程线协议中间层。

协议处理由 zeromcp.jsonrpc 负责，本模块为中间层封装，防止依赖更换时
影响其余模块。帧为单行 JSON 对象（UTF-8）：stdin 输入，stdout 输出，
stderr 任意数据。

线协议（供第三方语言实现参考）：
1. 父→子（stdin）首帧为模式帧 {"mode":"script"|"plugin"}；
2. 子→父（stdout）须在 5 秒内输出任一合法 JSON-RPC 帧（建议
   {"jsonrpc":"2.0","id":null,"result":{"ready":true}}）；
3. 之后双向 JSON-RPC：脚本方法 run；插件方法 load/unload；上下文方法
   （父进程按模式注册并转发到上下文环境）：
   - 脚本模式：context/get_snapshot、context/set_parameters、
     context/transition_parameters、context/return_parameters、
     context/generators/names、context/generators/sample、
     context/get_expressions、context/use_expression、context/get_animations、
     context/use_animation；
   - 插件模式：上述全部 + context/get_live_parameters、context/run_action、
     context/actions/list、context/actions/get、context/register_extension、
     context/unregister_extension、context/subscribe_event、
     context/unsubscribe_event、context/get_status、context/request_shutdown、
     context/plugins/list、context/plugins/load、context/plugins/unload；
4. 事件推送（仅插件模式）：子进程插件经 context/subscribe_event 订阅，
   父进程事件到达时向该子进程发通知帧
   {"jsonrpc":"2.0","id":null,"method":"event/<事件名>","params":{数据}}；
   插件卸载时父进程按登记统一取消订阅；
5. stderr 任意文本 → 父进程统一日志。
"""

import asyncio
import json
from collections.abc import Callable
from typing import Any

from zeromcp.jsonrpc import JsonRpcRegistry

from ..logging_util import get_logger
from ..context import Context

MODE_SCRIPT: str = "script"
"""子进程模式：行动编排脚本。"""

MODE_PLUGIN: str = "plugin"
"""子进程模式：插件。"""


class RpcError(Exception):
    """JSON-RPC 错误（包装 JsonRpcException）。"""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        self.code = code
        self.message = message
        self.data = data
        super().__init__(message)


class RpcRegistry:
    """JSON-RPC 注册表包装（中间层，防依赖更换）。

    peer: 事件推送回写目标（spawn 后由 SubprocessManager 绑定）
    """

    def __init__(self) -> None:
        self._registry = JsonRpcRegistry()
        self.peer: "RpcPeer | None" = None

    @property
    def raw(self) -> JsonRpcRegistry:
        """底层注册表（供高级使用）。"""
        return self._registry

    def method(self, func: Callable[..., Any], name: str | None = None) -> Callable[..., Any]:
        """注册方法。

        func: 处理方法

        name: 方法名，缺省用函数名
        """
        return self._registry.method(func, name)

    async def dispatch_async(self, frame: dict[str, Any] | str | bytes) -> str | None:
        """异步分发一帧，返回写回输出流的帧（通知返回 None）。"""
        result = await self._registry.dispatch_async(frame)
        if result is None:
            return None
        return encode_frame(result)


def register_context_methods(
    registry: RpcRegistry,
    ctx: Context,
    *,
    mode: str = MODE_SCRIPT,
    extension_keys: list[str] | None = None,
    subscriptions: list[tuple[str, Any]] | None = None,
) -> None:
    """注册上下文转发方法（父进程侧，供子进程经 JSON-RPC 调用）。

    registry: 目标注册表

    ctx: 上下文环境（DefaultContext 或等价对象）

    mode: 子进程模式；脚本模式不注册行动/事件等扩展方法，插件模式全量

    extension_keys: 可选收集列表，子进程插件注册的扩展键写入其中
        （供 PluginManager 卸载时清理；未传则仅转发不收集）

    subscriptions: 可选收集列表，子进程插件订阅的事件登记
        [(事件名, DisposableCallable)]（供 PluginManager 卸载时取消）
    """
    is_plugin = mode == MODE_PLUGIN

    async def _get_snapshot(names: list[str] | None = None) -> dict[str, float] | None:
        return await ctx.get_snapshot_parameters(names)

    async def _set_parameters(items: list[dict[str, Any]]) -> bool:
        return await ctx.set_parameters(items)

    async def _transition_parameters(items: list[dict[str, Any]]) -> None:
        await ctx.transition_parameters(items)

    async def _return_parameters(names: list[str]) -> None:
        await ctx.return_parameters(names)

    async def _generators_names() -> list[str]:
        return ctx.generators.names()

    async def _generators_sample(name: str, config: dict[str, Any] | None = None) -> float:
        return ctx.generators.sample(name, config or {})

    async def _get_expressions() -> list[dict[str, Any]] | None:
        return await ctx.get_expressions()

    async def _use_expression(name: str, active: bool = True) -> bool:
        return await ctx.use_expression(name, active=active)

    async def _get_animations() -> list[dict[str, Any]] | None:
        return await ctx.get_animations()

    async def _use_animation(name: str) -> bool:
        return await ctx.use_animation(name)

    registry.method(_get_snapshot, "context/get_snapshot")
    registry.method(_set_parameters, "context/set_parameters")
    registry.method(_transition_parameters, "context/transition_parameters")
    registry.method(_return_parameters, "context/return_parameters")
    registry.method(_generators_names, "context/generators/names")
    registry.method(_generators_sample, "context/generators/sample")
    registry.method(_get_expressions, "context/get_expressions")
    registry.method(_use_expression, "context/use_expression")
    registry.method(_get_animations, "context/get_animations")
    registry.method(_use_animation, "context/use_animation")

    if not is_plugin:
        return

    async def _get_live_parameters() -> dict[str, float] | None:
        return await ctx.get_live_parameters()

    async def _run_action(
        action_id: str,
        tracks: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        return await ctx.run_action(action_id=action_id, tracks=tracks)

    async def _actions_list() -> list[str]:
        return ctx.actions.list()

    async def _actions_get(action_id: str) -> dict[str, Any] | None:
        data = ctx.actions.get(action_id)
        return data.model_dump() if data is not None else None

    async def _register_extension(key: str, obj: Any) -> None:
        ctx.register_extension(key, obj)
        if extension_keys is not None and key not in extension_keys:
            extension_keys.append(key)

    async def _unregister_extension(key: str) -> bool:
        return ctx.unregister_extension(key)

    async def _subscribe_event(event_name: str) -> None:
        if subscriptions is not None:
            for index, (name, disposable) in enumerate(subscriptions):
                if name == event_name:
                    await disposable.dispose()
                    subscriptions.pop(index)
                    break

        async def _push(data: Any) -> None:
            if registry.peer is not None:
                await registry.peer.notify_method(f"event/{event_name}", data)

        disposable = ctx.subscribe_event(event_name, _push)
        if subscriptions is not None:
            subscriptions.append((event_name, disposable))

    async def _unsubscribe_event(event_name: str) -> None:
        if subscriptions is None:
            return
        for index, (name, disposable) in enumerate(subscriptions):
            if name == event_name:
                await disposable.dispose()
                subscriptions.pop(index)
                break

    registry.method(_get_live_parameters, "context/get_live_parameters")
    registry.method(_run_action, "context/run_action")
    registry.method(_actions_list, "context/actions/list")
    registry.method(_actions_get, "context/actions/get")
    registry.method(_register_extension, "context/register_extension")
    registry.method(_unregister_extension, "context/unregister_extension")
    registry.method(_subscribe_event, "context/subscribe_event")
    registry.method(_unsubscribe_event, "context/unsubscribe_event")

    async def _get_status() -> dict[str, Any]:
        return await ctx.get_status()

    async def _request_shutdown() -> bool:
        return await ctx.request_shutdown()

    async def _plugins_list() -> list[str]:
        return ctx.plugins.names()

    async def _plugins_load(path: str) -> str:
        return await ctx.plugins.load(path)

    async def _plugins_unload(name: str) -> None:
        await ctx.plugins.unload(name)

    registry.method(_get_status, "context/get_status")
    registry.method(_request_shutdown, "context/request_shutdown")
    registry.method(_plugins_list, "context/plugins/list")
    registry.method(_plugins_load, "context/plugins/load")
    registry.method(_plugins_unload, "context/plugins/unload")


def encode_frame(msg: dict[str, Any]) -> str:
    """把消息编码为单行 JSON 帧（含换行）。"""
    return json.dumps(msg, ensure_ascii=False) + "\n"


def decode_frame(frame: str | bytes) -> dict[str, Any]:
    """解析一帧为字典。"""
    if isinstance(frame, bytes):
        frame = frame.decode("utf-8")
    data = json.loads(frame)
    if not isinstance(data, dict):
        raise ValueError("帧不是 JSON 对象")
    return data


class RpcPeer:
    """JSON-RPC 对端：处理双向请求与响应。

    reader: 输入流（对端输出）

    writer: 输出流（对端输入）

    registry: 本地注册表（处理对端发来的请求）

    data_error_timeout: 数据错误后等待对端恢复的超时（秒）

    on_closed: 读循环结束回调（对端关闭/EOF）
    """

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        registry: RpcRegistry,
        *,
        data_error_timeout: float = 1.0,
        on_closed: Callable[[], None] | None = None,
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._registry = registry
        self._data_error_timeout = data_error_timeout
        self._on_closed = on_closed
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._next_id: int = 0
        self._read_task: asyncio.Task | None = None
        self._request_tasks: set[asyncio.Task] = set()
        self._stopped: bool = False

    @property
    def closed(self) -> bool:
        """读循环是否已结束。"""
        return self._read_task is None or self._read_task.done()

    def start(self) -> None:
        """启动读循环。"""
        if self._read_task is None or self._read_task.done():
            self._read_task = asyncio.create_task(self._read_loop())

    async def stop(self) -> None:
        """停止读循环并等待/取消请求任务。"""
        self._stopped = True
        task = self._read_task
        self._read_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        for req in list(self._request_tasks):
            req.cancel()
        if self._request_tasks:
            await asyncio.gather(*self._request_tasks, return_exceptions=True)
            self._request_tasks.clear()

    async def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 5.0,
    ) -> Any:
        """发送请求并等待响应。

        method: 方法名

        params: 参数字典

        timeout: 响应等待上限（秒），超时抛 RpcError
        """
        if self._stopped or self._writer.is_closing():
            raise RpcError(-32000, "对端已关闭")
        self._next_id += 1
        request_id = self._next_id
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        frame: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            frame["params"] = params
        self._writer.write(encode_frame(frame).encode("utf-8"))
        try:
            await self._writer.drain()
        except Exception:
            self._pending.pop(request_id, None)
            raise
        try:
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:
            self._pending.pop(request_id, None)
            raise RpcError(-32000, f"调用超时: {method}") from None

    async def notify(self, result: Any) -> None:
        """发送通知帧（id=null，无需响应）。"""
        if self._stopped or self._writer.is_closing():
            return
        self._writer.write(
            encode_frame({"jsonrpc": "2.0", "id": None, "result": result}).encode(
                "utf-8"
            )
        )
        await self._writer.drain()

    async def notify_method(self, method: str, params: Any = None) -> None:
        """发送方法通知帧（id=null，无需响应，供事件推送）。

        method: 方法名（如 event/ModelAnimationEvent）

        params: 通知参数
        """
        if self._stopped or self._writer.is_closing():
            return
        frame: dict[str, Any] = {"jsonrpc": "2.0", "id": None, "method": method}
        if params is not None:
            frame["params"] = params
        self._writer.write(encode_frame(frame).encode("utf-8"))
        await self._writer.drain()

    async def _read_loop(self) -> None:
        """读循环：处理请求与响应，数据错误发错误帧并在超时后关闭。"""
        deadline: float | None = None
        try:
            while True:
                try:
                    line = await self._reader.readline()
                except Exception:
                    break
                if not line:
                    break
                try:
                    frame = decode_frame(line)
                except Exception:
                    deadline = asyncio.get_running_loop().time() + self._data_error_timeout
                    await self._send_error(-32700, "JSON 帧解析错误")
                    continue
                if deadline is not None:
                    if asyncio.get_running_loop().time() > deadline:
                        break
                    deadline = None
                if "method" in frame:
                    task = asyncio.create_task(self._handle_request(frame))
                    self._request_tasks.add(task)
                    task.add_done_callback(self._request_tasks.discard)
                else:
                    self._resolve_response(frame)
        finally:
            if not self._stopped and self._on_closed is not None:
                self._on_closed()

    async def _handle_request(self, frame: dict[str, Any]) -> None:
        """处理对端发来的请求并回写响应。"""
        try:
            response = await self._registry.dispatch_async(frame)
        except Exception as exc:
            get_logger().error("请求处理失败: %s", exc)
            return
        if response is not None and not self._stopped and not self._writer.is_closing():
            self._writer.write(response.encode("utf-8"))
            await self._writer.drain()

    def _resolve_response(self, frame: dict[str, Any]) -> None:
        """解析响应帧并唤醒等待的调用。"""
        request_id = frame.get("id")
        future = self._pending.pop(request_id, None)
        if future is None or future.done():
            return
        if "error" in frame:
            error = frame["error"]
            future.set_exception(
                RpcError(
                    error.get("code", -32000),
                    error.get("message", "RPC 错误"),
                    error.get("data"),
                )
            )
        else:
            future.set_result(frame.get("result"))

    async def _send_error(self, code: int, message: str) -> None:
        """向对端发送错误帧。"""
        if self._stopped or self._writer.is_closing():
            return
        frame = {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": code, "message": message},
        }
        self._writer.write(encode_frame(frame).encode("utf-8"))
        try:
            await self._writer.drain()
        except Exception:
            pass
