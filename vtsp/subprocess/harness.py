"""子进程线协议 Python 参考实现。

供其他语言参照实现该线协议；也允许对 .py 脚本/插件以子进程形式运行。
用法: python -m vtsp.subprocess.harness <目标文件>

脚本模块需定义 async def run(ctx)；插件模块需定义 PluginBase 子类。

模式判定：与其它语言子进程一视同仁，按协议父进程启动子进程后首个
写入 stdin 的帧为模式帧 {"mode":"script"|"plugin"}，以其为准；不设
命令行模式参数，模式帧缺失或无效即协议错误，向 stderr 报告后退出。
"""

import argparse
import asyncio
import importlib.util
import inspect
import re
import sys
from pathlib import Path
from typing import Any
from collections.abc import Callable

from .protocol import (
    MODE_PLUGIN,
    MODE_SCRIPT,
    RpcError,
    RpcRegistry,
    decode_frame,
    encode_frame,
)


def main(argv: list[str] | None = None) -> int:
    """子进程线协议参考实现入口。"""
    parser = argparse.ArgumentParser(
        prog="vtsp.subprocess.harness",
        description="子进程线协议 Python 参考实现（脚本/插件两种模式）",
    )
    parser.add_argument("target", help="脚本或插件文件路径")
    args = parser.parse_args(argv)
    _reconfigure_stdio()
    mode = _read_mode_frame()
    if mode is None:
        print(
            "未收到有效模式帧，运行模式须经 stdin 首帧 {\"mode\":\"script\"|\"plugin\"} 指明",
            file=sys.stderr,
        )
        return 2
    try:
        return asyncio.run(_serve(args.target, mode))
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1


def _read_mode_frame() -> str | None:
    """读取父进程的模式帧；缺失或无效时返回 None。

    与其它语言子进程一致，不提供命令行模式参数回退。
    """
    try:
        first = sys.stdin.readline()
    except Exception:
        return None
    if not first:
        return None
    try:
        frame = decode_frame(first)
    except Exception:
        return None
    announced = frame.get("mode") if isinstance(frame, dict) else None
    if announced in (MODE_SCRIPT, MODE_PLUGIN):
        return announced
    return None


def _reconfigure_stdio() -> None:
    """把 stdin/stdout/stderr 重配为 UTF-8（失败时忽略）。"""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass


async def _serve(target: str, mode: str) -> int:
    """运行子进程服务循环。"""
    module = _load_module(target)
    registry = RpcRegistry()
    peer = _StdioPeer(registry)
    if mode == MODE_SCRIPT:
        run_fn = getattr(module, "run", None)
        if not callable(run_fn):
            raise ValueError(f"脚本模块需定义可调用 run(ctx): {target}")

        async def _run(params: dict[str, Any] | None = None) -> dict[str, Any]:
            result = await run_fn(_RemoteScriptContext(peer))
            return {"ok": True, "result": result}

        registry.method(_run, "run")
    else:
        plugin_cls = _find_plugin_class(module)
        plugin = plugin_cls()

        async def _load(params: dict[str, Any] | None = None) -> dict[str, Any]:
            ctx = _RemoteContext(peer)
            await plugin.load(ctx)
            await ctx.flush()
            return {"ok": True, "name": plugin.name}

        async def _unload(params: dict[str, Any] | None = None) -> dict[str, Any]:
            ctx = _RemoteContext(peer)
            await plugin.unload()
            await ctx.flush()
            return {"ok": True}

        registry.method(_load, "load")
        registry.method(_unload, "unload")

    await peer.start()
    await peer.notify({"ready": True})
    try:
        await peer.wait_closed()
    finally:
        await peer.stop()
    return 0


def _load_module(path: str) -> Any:
    """从文件加载模块。"""
    p = Path(path).resolve()
    name = "_vtsp_harness_" + re.sub(r"[^A-Za-z0-9_]", "_", str(p))
    spec = importlib.util.spec_from_file_location(name, p)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载模块: {p}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _find_plugin_class(module: Any) -> type:
    """在模块中查找 PluginBase 子类。"""
    from ..plugins import PluginBase

    for value in vars(module).values():
        if (
            isinstance(value, type)
            and issubclass(value, PluginBase)
            and value is not PluginBase
        ):
            return value
    raise ValueError("插件模块未定义 PluginBase 子类")


class _StdioPeer:
    """stdin/stdout 流对端（跨平台，经 run_in_executor 做阻塞 IO）。"""

    def __init__(self, registry: RpcRegistry) -> None:
        self._registry = registry
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._next_id: int = 0
        self._read_task: asyncio.Task | None = None
        self._request_tasks: set[asyncio.Task] = set()
        self._write_lock = asyncio.Lock()
        self._event_handlers: dict[str, Callable[[Any], Any]] = {}

    def on_event(
        self, event_name: str, handler: Callable[[Any], Any] | None
    ) -> None:
        """注册/注销事件通知处理（handler=None 注销）。"""
        if handler is None:
            self._event_handlers.pop(event_name, None)
        else:
            self._event_handlers[event_name] = handler

    async def start(self) -> None:
        """启动读循环。"""
        self._read_task = asyncio.create_task(self._read_loop())

    async def wait_closed(self) -> None:
        """等待读循环结束（EOF）。"""
        if self._read_task is not None:
            await self._read_task

    async def stop(self) -> None:
        """停止读循环并等待/取消请求任务。"""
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
        """发送请求并等待响应。"""
        loop = asyncio.get_running_loop()
        self._next_id += 1
        request_id = self._next_id
        future = loop.create_future()
        self._pending[request_id] = future
        frame: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            frame["params"] = params
        await self._write(encode_frame(frame))
        try:
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:
            self._pending.pop(request_id, None)
            raise RpcError(-32000, f"调用超时: {method}") from None

    async def notify(self, result: Any) -> None:
        """发送通知帧（id=null，无需响应）。"""
        frame = {"jsonrpc": "2.0", "id": None, "result": result}
        await self._write(encode_frame(frame))

    async def _write(self, text: str) -> None:
        """序列化写入一行（UTF-8）。"""
        loop = asyncio.get_running_loop()
        async with self._write_lock:
            await loop.run_in_executor(None, sys.stdout.write, text)
            await loop.run_in_executor(None, sys.stdout.flush)

    async def _read_loop(self) -> None:
        """读循环：请求并发处理，响应唤醒等待的调用。"""
        loop = asyncio.get_running_loop()
        while True:
            line = await loop.run_in_executor(None, sys.stdin.readline)
            if not line:
                break
            try:
                frame = decode_frame(line)
            except Exception:
                continue
            if "method" in frame:
                method = frame["method"]
                if isinstance(method, str) and method.startswith("event/"):
                    self._dispatch_event(method[6:], frame.get("params"))
                    continue
                task = asyncio.create_task(self._handle_request(frame))
                self._request_tasks.add(task)
                task.add_done_callback(self._request_tasks.discard)
            else:
                self._resolve_response(frame)

    def _dispatch_event(self, event_name: str, data: Any) -> None:
        """分发父进程推送的事件通知到注册的处理器。"""
        handler = self._event_handlers.get(event_name)
        if handler is None:
            print(f"未订阅的事件通知: {event_name}", file=sys.stderr)
            return
        asyncio.create_task(self._run_event(handler, data))

    async def _run_event(
        self, handler: Callable[[Any], Any], data: Any
    ) -> None:
        """运行事件处理器（支持同步/异步函数，异常记录不中断）。"""
        try:
            result = handler(data)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:
            print(f"事件处理失败: {exc}", file=sys.stderr)

    async def _handle_request(self, frame: dict[str, Any]) -> None:
        """处理请求并回写响应。"""
        try:
            response = await self._registry.dispatch_async(frame)
        except Exception as exc:
            print(f"请求处理失败: {exc}", file=sys.stderr)
            return
        if response is not None:
            await self._write(response)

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


class _RemoteContext:
    """经 JSON-RPC 转发到父进程的完整上下文代理（插件用）。

    register_extension/unregister_extension 为同步接口，跨进程转发
    需异步执行，故先入队，load/unload 结束后由 flush 统一发送。
    """

    def __init__(self, peer: _StdioPeer) -> None:
        self._peer = peer
        self.generators = _RemoteGenerators(peer)
        self.actions = _RemoteActions(peer)
        self.plugins = _RemotePlugins(peer)
        self._pending: list[tuple[str, dict[str, Any]]] = []

    def log(self, message: str) -> None:
        """打印信息。"""
        print(message, file=sys.stderr)

    async def get_live_parameters(self) -> dict[str, float] | None:
        """获取实时参数。"""
        return await self._peer.call("context/get_live_parameters")

    async def get_snapshot_parameters(
        self, names: list[str] | None = None
    ) -> dict[str, float] | None:
        """获取快照参数。"""
        return await self._peer.call("context/get_snapshot", {"names": names})

    async def set_parameters(self, items: list[dict[str, Any]]) -> bool:
        """设置参数。"""
        return await self._peer.call("context/set_parameters", {"items": items})

    async def transition_parameters(
        self, items: list[dict[str, Any]]
    ) -> None:
        """指定时长从当前受控值过渡到目标值。"""
        await self._peer.call("context/transition_parameters", {"items": items})

    async def return_parameters(self, names: list[str]) -> None:
        """归还参数。"""
        await self._peer.call("context/return_parameters", {"names": names})

    async def get_expressions(self) -> list[dict[str, Any]] | None:
        """获取表情列表。"""
        return await self._peer.call("context/get_expressions")

    async def use_expression(self, name: str, *, active: bool = True) -> bool:
        """调用表情（激活/停用）。"""
        return await self._peer.call(
            "context/use_expression", {"name": name, "active": active}
        )

    async def get_animations(self) -> list[dict[str, Any]] | None:
        """获取动画列表。"""
        return await self._peer.call("context/get_animations")

    async def use_animation(self, name: str) -> bool:
        """调用动画（经热键触发）。"""
        return await self._peer.call("context/use_animation", {"name": name})

    async def get_status(self) -> dict[str, Any]:
        """获取状态快照。"""
        return await self._peer.call("context/get_status")

    async def request_shutdown(self) -> bool:
        """请求退出（配置拒绝时返回 False）。"""
        return await self._peer.call("context/request_shutdown")

    async def run_action(
        self,
        action_id: str,
        tracks: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """执行行动。"""
        return await self._peer.call(
            "context/run_action", {"action_id": action_id, "tracks": tracks}
        )

    def register_extension(self, key: str, obj: Any) -> None:
        """注册扩展（值须可 JSON 序列化，load 结束后发送）。"""
        self._pending.append(("context/register_extension", {"key": key, "obj": obj}))

    def unregister_extension(self, key: str) -> bool:
        """注销扩展（入队待发送，返回是否存在未知，宽松返回 True）。"""
        self._pending.append(("context/unregister_extension", {"key": key}))
        return True

    def subscribe_event(
        self, event_name: str, handler: Callable[[Any], Any]
    ) -> None:
        """订阅 VTS 事件（父进程推送时回调 handler；load 结束后统一发送）。"""
        self._peer.on_event(event_name, handler)
        self._pending.append(("context/subscribe_event", {"event_name": event_name}))

    async def unsubscribe_event(self, event_name: str) -> None:
        """取消订阅 VTS 事件。"""
        self._peer.on_event(event_name, None)
        await self._peer.call(
            "context/unsubscribe_event", {"event_name": event_name}
        )

    async def flush(self) -> None:
        """发送全部待处理扩展注册/注销请求。"""
        pending = self._pending
        self._pending = []
        for method, params in pending:
            try:
                await self._peer.call(method, params)
            except RpcError as exc:
                print(f"扩展操作失败: {method} ({exc.message})", file=sys.stderr)


class _RemoteScriptContext:
    """脚本中间层代理（有限访问：快照/设置/过渡/归还/生成器/表情/动画）。"""

    def __init__(self, peer: _StdioPeer) -> None:
        self._peer = peer
        self.generators = _RemoteGenerators(peer)

    def log(self, message: str) -> None:
        """打印信息。"""
        print(message, file=sys.stderr)

    async def get_snapshot_parameters(
        self, names: list[str] | None = None
    ) -> dict[str, float] | None:
        """获取快照参数。"""
        return await self._peer.call("context/get_snapshot", {"names": names})

    async def set_parameters(self, items: list[dict[str, Any]]) -> bool:
        """设置参数。"""
        return await self._peer.call("context/set_parameters", {"items": items})

    async def transition_parameters(
        self, items: list[dict[str, Any]]
    ) -> None:
        """指定时长从当前受控值过渡到目标值。"""
        await self._peer.call("context/transition_parameters", {"items": items})

    async def return_parameters(self, names: list[str]) -> None:
        """归还参数。"""
        await self._peer.call("context/return_parameters", {"names": names})

    async def get_expressions(self) -> list[dict[str, Any]] | None:
        """获取表情列表。"""
        return await self._peer.call("context/get_expressions")

    async def use_expression(self, name: str, *, active: bool = True) -> bool:
        """调用表情（激活/停用）。"""
        return await self._peer.call(
            "context/use_expression", {"name": name, "active": active}
        )

    async def get_animations(self) -> list[dict[str, Any]] | None:
        """获取动画列表。"""
        return await self._peer.call("context/get_animations")

    async def use_animation(self, name: str) -> bool:
        """调用动画（经热键触发）。"""
        return await self._peer.call("context/use_animation", {"name": name})


class _RemoteGenerators:
    """只读生成器代理（子进程侧）。"""

    def __init__(self, peer: _StdioPeer) -> None:
        self._peer = peer

    async def names(self) -> list[str]:
        """生成器名列表。"""
        return await self._peer.call("context/generators/names")

    async def sample(self, name: str, config: dict[str, Any] | None = None) -> float:
        """采样生成器。"""
        return await self._peer.call(
            "context/generators/sample", {"name": name, "config": config}
        )


class _RemoteActions:
    """只读行动存储代理（子进程侧）。"""

    def __init__(self, peer: _StdioPeer) -> None:
        self._peer = peer

    async def list(self) -> list[str]:
        """行动 id 列表。"""
        return await self._peer.call("context/actions/list")

    async def get(self, action_id: str) -> dict[str, Any] | None:
        """按 id 获取行动数据。"""
        return await self._peer.call("context/actions/get", {"action_id": action_id})


class _RemotePlugins:
    """插件管理器代理（子进程侧）。"""

    def __init__(self, peer: _StdioPeer) -> None:
        self._peer = peer

    async def names(self) -> list[str]:
        """插件名列表。"""
        return await self._peer.call("context/plugins/list")

    async def load(self, path: str) -> str:
        """加载插件。"""
        return await self._peer.call("context/plugins/load", {"path": path})

    async def unload(self, name: str) -> None:
        """卸载插件。"""
        await self._peer.call("context/plugins/unload", {"name": name})


if __name__ == "__main__":
    sys.exit(main())
