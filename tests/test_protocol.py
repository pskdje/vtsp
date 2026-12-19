"""子进程线协议中间层测试。"""

import asyncio
import unittest

from vtsp.subprocess.protocol import (
    MODE_PLUGIN,
    MODE_SCRIPT,
    RpcPeer,
    RpcRegistry,
    decode_frame,
    encode_frame,
    register_context_methods,
)


class ProtocolTest(unittest.TestCase):
    """帧编解码与注册表分发。"""

    def test_modes(self) -> None:
        """模式常量。"""
        self.assertEqual(MODE_SCRIPT, "script")
        self.assertEqual(MODE_PLUGIN, "plugin")

    def test_frame_roundtrip(self) -> None:
        """帧编解码往返一致。"""
        msg = {"jsonrpc": "2.0", "id": 1, "method": "run", "params": {"a": 1}}
        self.assertEqual(decode_frame(encode_frame(msg)), msg)
        with self.assertRaises(Exception):
            decode_frame(b"not json")

    def test_registry_dispatch(self) -> None:
        """分发请求返回结果帧。"""
        registry = RpcRegistry()

        async def _ping() -> dict:
            return {"ok": True}

        registry.method(_ping, "ping")
        out = asyncio.run(
            registry.dispatch_async({"jsonrpc": "2.0", "id": 1, "method": "ping"})
        )
        frame = decode_frame(out)
        self.assertEqual(frame["result"], {"ok": True})
        self.assertEqual(frame["id"], 1)

    def test_registry_unknown_method(self) -> None:
        """未知方法返回错误帧。"""
        registry = RpcRegistry()
        out = asyncio.run(
            registry.dispatch_async({"jsonrpc": "2.0", "id": 1, "method": "nope"})
        )
        frame = decode_frame(out)
        self.assertIn("error", frame)

    def test_notification_no_id(self) -> None:
        """无 id 的通知返回 None。"""
        registry = RpcRegistry()

        async def _pong() -> dict:
            return {"ok": True}

        registry.method(_pong, "pong")
        out = asyncio.run(registry.dispatch_async({"jsonrpc": "2.0", "method": "pong"}))
        self.assertIsNone(out)


class _FakeGenerators:
    """假生成器。"""

    def __init__(self) -> None:
        self._names = ["g1"]

    def names(self) -> list[str]:
        """生成器名。"""
        return self._names

    def sample(self, name: str, config: dict) -> float:
        """采样。"""
        return 1.0


class _FakeActions:
    """假行动存储。"""

    def __init__(self) -> None:
        self._data: dict[str, object] = {}

    def list(self) -> list[str]:
        """行动 id 列表。"""
        return list(self._data)

    def get(self, action_id: str) -> object | None:
        """按 id 获取。"""
        return self._data.get(action_id)


class _FakePlugins:
    """假插件管理器。"""

    def __init__(self) -> None:
        self.names_list: list[str] = ["p1"]
        self.loaded: list[str] = []
        self.unloaded: list[str] = []

    def names(self) -> list[str]:
        """插件名列表。"""
        return self.names_list

    async def load(self, path: str) -> str:
        """加载插件。"""
        self.loaded.append(path)
        return "p1"

    async def unload(self, name: str) -> None:
        """卸载插件。"""
        self.unloaded.append(name)


class _FakeCtx:
    """假上下文（记录转发调用）。"""

    def __init__(self) -> None:
        self.snapshot_calls: list[list[str] | None] = []
        self.set_calls: list[list[dict]] = []
        self.transition_calls: list[list[dict]] = []
        self.returned_calls: list[list[str]] = []
        self.run_action_calls: list[tuple[str | None, list | None]] = []
        self.expression_calls: list[bool] = []
        self.animation_calls: list[str] = []
        self.subscribe_calls: list[str] = []
        self.disposed: list[str] = []
        self.generators = _FakeGenerators()
        self.actions = _FakeActions()
        self.plugins = _FakePlugins()
        self.status_calls: int = 0
        self.shutdown_calls: int = 0

    async def get_live_parameters(self) -> dict[str, float]:
        """实时参数。"""
        return {"P": 1.0}

    async def get_snapshot_parameters(self, names: list[str] | None = None) -> dict[str, float]:
        """快照参数。"""
        self.snapshot_calls.append(names)
        return {}

    async def set_parameters(self, items: list[dict]) -> None:
        """设置参数。"""
        self.set_calls.append(items)

    async def transition_parameters(self, items: list[dict]) -> None:
        """过渡参数。"""
        self.transition_calls.append(items)

    async def return_parameters(self, names: list[str]) -> None:
        """归还参数。"""
        self.returned_calls.append(names)

    async def run_action(self, action_id: str, tracks: list | None = None) -> dict:
        """执行行动。"""
        self.run_action_calls.append((action_id, tracks))
        return {"status": "ok"}

    async def get_expressions(self) -> list[dict]:
        """表情列表。"""
        return [{"name": "EyesCry", "file": "EyesCry.exp3.json", "active": False}]

    async def use_expression(self, name: str, *, active: bool = True) -> bool:
        """调用表情。"""
        self.expression_calls.append(active)
        return True

    async def get_animations(self) -> list[dict]:
        """动画列表。"""
        return [{"name": "wave", "file": "wave.motion3.json", "type": "TriggerAnimation"}]

    async def use_animation(self, name: str) -> bool:
        """调用动画。"""
        self.animation_calls.append(name)
        return True

    def subscribe_event(self, event_name: str, handler) -> object:
        """订阅事件（返回带 dispose 的句柄）。"""
        self.subscribe_calls.append(event_name)
        disposed = self.disposed

        class _Disposable:
            async def dispose(self) -> None:
                disposed.append(event_name)

        return _Disposable()

    def register_extension(self, key: str, obj: object) -> None:
        """注册扩展。"""
        return None

    def unregister_extension(self, key: str) -> bool:
        """注销扩展。"""
        return True

    async def get_status(self) -> dict[str, object]:
        """状态快照。"""
        self.status_calls += 1
        return {"plugins": 1}

    async def request_shutdown(self) -> bool:
        """请求退出。"""
        self.shutdown_calls += 1
        return True


class ContextMethodsTest(unittest.TestCase):
    """上下文方法注册与转发。"""

    def test_context_forwarding(self) -> None:
        """context/* 方法转发到上下文环境。"""
        registry = RpcRegistry()
        ctx = _FakeCtx()
        register_context_methods(registry, ctx)

        async def scenario() -> None:
            async def call(method: str, params: dict | None = None) -> dict:
                frame = {"jsonrpc": "2.0", "id": 1, "method": method}
                if params is not None:
                    frame["params"] = params
                out = await registry.dispatch_async(frame)
                assert out is not None
                return decode_frame(out)

            result = await call("context/get_snapshot", {"names": ["a"]})
            self.assertEqual(result["result"], {})
            self.assertEqual(ctx.snapshot_calls, [["a"]])

            result = await call("context/set_parameters", {"items": [{"name": "p", "value": 1}]})
            self.assertIn("result", result)
            self.assertEqual(ctx.set_calls, [[{"name": "p", "value": 1}]])

            result = await call("context/transition_parameters", {"items": [{"name": "p", "value": 2, "duration": 1}]})
            self.assertIn("result", result)
            self.assertEqual(ctx.transition_calls, [[{"name": "p", "value": 2, "duration": 1}]])

            result = await call("context/return_parameters", {"names": ["p"]})
            self.assertIn("result", result)
            self.assertEqual(ctx.returned_calls, [["p"]])

            result = await call("context/generators/names")
            self.assertEqual(result["result"], ["g1"])

            result = await call("context/generators/sample", {"name": "g1", "config": {}})
            self.assertEqual(result["result"], 1.0)

            result = await call("context/get_expressions")
            self.assertEqual(result["result"], [{"name": "EyesCry", "file": "EyesCry.exp3.json", "active": False}])

            result = await call("context/use_expression", {"name": "EyesCry", "active": False})
            self.assertEqual(result["result"], True)
            self.assertEqual(ctx.expression_calls, [False])

            result = await call("context/get_animations")
            self.assertEqual(result["result"], [{"name": "wave", "file": "wave.motion3.json", "type": "TriggerAnimation"}])

            result = await call("context/use_animation", {"name": "wave"})
            self.assertEqual(result["result"], True)
            self.assertEqual(ctx.animation_calls, ["wave"])

            # 脚本模式不注册行动/事件方法
            result = await call("context/actions/list")
            self.assertIn("error", result)
            result = await call("context/run_action", {"action_id": "x"})
            self.assertIn("error", result)
            result = await call("context/subscribe_event", {"event_name": "X"})
            self.assertIn("error", result)
            result = await call("context/get_status")
            self.assertIn("error", result)
            result = await call("context/request_shutdown")
            self.assertIn("error", result)
            result = await call("context/plugins/list")
            self.assertIn("error", result)

        asyncio.run(scenario())

    def test_plugin_mode_methods(self) -> None:
        """插件模式额外注册行动/扩展/事件方法。"""
        registry = RpcRegistry()
        ctx = _FakeCtx()
        keys: list[str] = []
        subs: list[tuple[str, object]] = []
        register_context_methods(
            registry,
            ctx,
            mode=MODE_PLUGIN,
            extension_keys=keys,
            subscriptions=subs,
        )

        async def scenario() -> None:
            async def call(method: str, params: dict | None = None) -> dict:
                frame = {"jsonrpc": "2.0", "id": 1, "method": method}
                if params is not None:
                    frame["params"] = params
                out = await registry.dispatch_async(frame)
                assert out is not None
                return decode_frame(out)

            result = await call("context/get_live_parameters")
            self.assertEqual(result["result"], {"P": 1.0})

            result = await call("context/actions/list")
            self.assertEqual(result["result"], [])

            result = await call("context/run_action", {"action_id": "x", "tracks": None})
            self.assertEqual(result["result"], {"status": "ok"})
            self.assertEqual(ctx.run_action_calls, [("x", None)])

            result = await call("context/register_extension", {"key": "k1", "obj": {"v": 1}})
            self.assertIn("result", result)
            self.assertEqual(keys, ["k1"])

            result = await call("context/subscribe_event", {"event_name": "ModelAnimationEvent"})
            self.assertIn("result", result)
            self.assertEqual(ctx.subscribe_calls, ["ModelAnimationEvent"])
            self.assertEqual(len(subs), 1)
            self.assertEqual(subs[0][0], "ModelAnimationEvent")

            await subs[0][1].dispose()
            self.assertEqual(ctx.disposed, ["ModelAnimationEvent"])

            result = await call("context/get_status")
            self.assertEqual(result["result"], {"plugins": 1})
            self.assertEqual(ctx.status_calls, 1)

            result = await call("context/request_shutdown")
            self.assertEqual(result["result"], True)
            self.assertEqual(ctx.shutdown_calls, 1)

            result = await call("context/plugins/list")
            self.assertEqual(result["result"], ["p1"])

            result = await call("context/plugins/load", {"path": "x.py"})
            self.assertEqual(result["result"], "p1")
            self.assertEqual(ctx.plugins.loaded, ["x.py"])

            result = await call("context/plugins/unload", {"name": "p1"})
            self.assertIn("result", result)
            self.assertEqual(ctx.plugins.unloaded, ["p1"])

        asyncio.run(scenario())


class RpcPeerPipeTest(unittest.TestCase):
    """RpcPeer 双向对连：请求处理中再发请求不死锁。"""

    def test_nested_call_no_deadlock(self) -> None:
        """load 处理内部再发 context 请求能收到响应（回归：读循环不阻塞）。"""

        async def scenario() -> None:
            holders: list[dict[str, object]] = [{}, {}]

            async def h1(reader, writer) -> None:
                holders[0]["r"] = reader
                holders[0]["w"] = writer

            async def h2(reader, writer) -> None:
                holders[1]["r"] = reader
                holders[1]["w"] = writer

            srv1 = await asyncio.start_server(h1, "127.0.0.1", 0)
            srv2 = await asyncio.start_server(h2, "127.0.0.1", 0)
            port1 = srv1.sockets[0].getsockname()[1]
            port2 = srv2.sockets[0].getsockname()[1]

            _, a_writer = await asyncio.open_connection("127.0.0.1", port1)
            _, b_writer = await asyncio.open_connection("127.0.0.1", port2)
            await asyncio.sleep(0.1)
            b_reader = holders[0]["r"]
            a_reader = holders[1]["r"]

            reg_a = RpcRegistry()
            seen: list[tuple[str, object]] = []

            async def _reg(key: str, obj: object) -> None:
                seen.append((key, obj))

            reg_a.method(_reg, "context/register_extension")

            reg_b = RpcRegistry()
            peer_a = RpcPeer(a_reader, a_writer, reg_a)
            peer_b = RpcPeer(b_reader, b_writer, reg_b)

            async def _load() -> dict[str, object]:
                await peer_b.call(
                    "context/register_extension", {"key": "k1", "obj": {"v": 1}}
                )
                return {"ok": True, "name": "x"}

            reg_b.method(_load, "load")

            peer_a.start()
            peer_b.start()
            try:
                result = await asyncio.wait_for(peer_a.call("load"), 3.0)
                self.assertEqual(result, {"ok": True, "name": "x"})
                self.assertEqual(seen, [("k1", {"v": 1})])
            finally:
                await peer_a.stop()
                await peer_b.stop()
                a_writer.close()
                b_writer.close()
                srv1.close()
                srv2.close()

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()