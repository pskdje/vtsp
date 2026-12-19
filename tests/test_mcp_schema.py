"""MCP 工具与资源 schema 测试。"""

import asyncio
import threading
import time
import unittest

from zeromcp import McpToolError

from vtsp.controller import Controller
from vtsp.mcp.server import McpServerBridge
from vtsp.status import StatusView


class _LoopThread:
    """后台事件循环运行器。"""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, daemon=True)

    def __enter__(self) -> asyncio.AbstractEventLoop:
        self._thread.start()
        return self.loop

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join()
        self.loop.close()


class _FakeStore:
    """假行动存储。"""

    def list(self) -> list[str]:
        """行动 id 列表。"""
        return ["demo_smile"]

    def get(self, action_id: str) -> object | None:
        """按 id 获取。"""
        return {"id": action_id} if action_id == "demo_smile" else None


class _FakeScripts:
    """假脚本管理器。"""

    def list(self) -> list[str]:
        """脚本 id 列表。"""
        return ["demo_script"]

    def has(self, script_id: str) -> bool:
        """是否已注册。"""
        return script_id == "demo_script"


class _FakeCtx:
    """假上下文。"""

    def __init__(self) -> None:
        self.actions = _FakeStore()
        self.scripts = _FakeScripts()
        self.run_action_calls: list[tuple[str | None, list | None]] = []

    async def set_parameters(self, items: list) -> None:
        """设置参数。"""

    async def run_action(
        self, action_id: str, tracks: list | None = None
    ) -> dict:
        """执行行动。"""
        self.run_action_calls.append((action_id, tracks))
        return {
            "status": "running",
            "action_id": "__temp__" + action_id if tracks is not None else action_id,
        }

    async def restore_all(self) -> list:
        """恢复全部参数。"""
        return []


class _FakeVts:
    """假 VTS 客户端。"""

    connected = False


class McpSchemaTest(unittest.TestCase):
    """MCP 工具/资源注册与 schema。"""

    def setUp(self) -> None:
        self.bridge = McpServerBridge(
            Controller(), _FakeCtx(), StatusView(), _FakeVts()
        )
        self.server = self.bridge._server

    def test_tool_names(self) -> None:
        """注册 9 个工具。"""
        names = set(self.server.tools.methods)
        self.assertEqual(
            names,
            {
                "list_parameters",
                "set_parameters",
                "get_expressions",
                "use_expression",
                "get_animations",
                "use_animation",
                "run_action",
                "restore_parameters",
                "get_status",
            },
        )

    def test_resource_uris(self) -> None:
        """注册 2 个资源。"""
        uris = {
            getattr(func, "__resource_uri__")
            for func in self.server.resources.methods.values()
        }
        self.assertEqual(uris, {"vts://parameters", "vts://actions_schema"})

    def test_tool_schemas(self) -> None:
        """每个工具生成含 inputSchema 的 schema。"""
        for name, func in self.server.tools.methods.items():
            schema = self.server._generate_tool_schema(name, func)
            self.assertEqual(schema["name"], name)
            self.assertIn("inputSchema", schema)
            self.assertTrue(schema["description"])

    def test_list_parameters_description(self) -> None:
        """工具描述注明 vts://parameters 资源，参数含说明。"""
        func = self.server.tools.methods["list_parameters"]
        schema = self.server._generate_tool_schema("list_parameters", func)
        self.assertIn("vts://parameters", schema["description"])
        props = schema["inputSchema"]["properties"]
        self.assertIn("category", props)
        self.assertIn("names", props)
        self.assertIn("default/custom", props["category"]["description"])

    def test_run_action_temp_collision_action_raises(self) -> None:
        """临时编排 action_id 与已加载行动同名报参数错误。"""
        with self.assertRaises(McpToolError):
            self.bridge.run_action(
                action_id="demo_smile",
                tracks=[{"param": "FacePosX", "keys": [{"t": 0, "value": 0.0}]}],
            )

    def test_run_action_temp_collision_script_raises(self) -> None:
        """临时编排 action_id 与已注册脚本同名报参数错误。"""
        with self.assertRaises(McpToolError):
            self.bridge.run_action(
                action_id="demo_script",
                tracks=[{"param": "FacePosX", "keys": [{"t": 0, "value": 0.0}]}],
            )

    def test_run_action_unknown_raises(self) -> None:
        """未知 id 立即报错（不提交）。"""
        with self.assertRaises(McpToolError):
            self.bridge.run_action(action_id="no_such")

    def test_run_action_bad_tracks_raises(self) -> None:
        """非法 tracks 立即报错（不提交）。"""
        with self.assertRaises(McpToolError):
            self.bridge.run_action(
                action_id="temp_x", tracks=[{"param": "x"}]
            )

    def test_run_action_accepted(self) -> None:
        """合法 id 立即返回 accepted。"""
        with _LoopThread() as loop:
            controller = Controller(loop)
            ctx = _FakeCtx()
            bridge = McpServerBridge(controller, ctx, StatusView(), _FakeVts())
            result = bridge.run_action(action_id="demo_smile")
            self.assertEqual(
                result, {"accepted": True, "action_id": "demo_smile"}
            )
            deadline = time.time() + 2
            while not ctx.run_action_calls and time.time() < deadline:
                time.sleep(0.01)

    def test_run_action_tracks_accepted(self) -> None:
        """合法临时编排立即返回 accepted（__temp__ 前缀）。"""
        with _LoopThread() as loop:
            controller = Controller(loop)
            ctx = _FakeCtx()
            bridge = McpServerBridge(controller, ctx, StatusView(), _FakeVts())
            tracks = [
                {"param": "FacePosX", "keys": [{"t": 0, "value": 0.0}]}
            ]
            result = bridge.run_action(action_id="temp_x", tracks=tracks)
            self.assertEqual(
                result, {"accepted": True, "action_id": "__temp__temp_x"}
            )
            deadline = time.time() + 2
            while not ctx.run_action_calls and time.time() < deadline:
                time.sleep(0.01)

    def test_run_action_tracks_with_easing_accepted(self) -> None:
        """临时编排 tracks 支持轨道/关键帧级 easing。"""
        with _LoopThread() as loop:
            controller = Controller(loop)
            ctx = _FakeCtx()
            bridge = McpServerBridge(controller, ctx, StatusView(), _FakeVts())
            tracks = [
                {
                    "param": "FacePosX",
                    "easing": "linear",
                    "keys": [
                        {
                            "t": 0,
                            "value": 0.0,
                            "easing": {"type": "bezier", "points": [[0.42, 0], [1, 1]]},
                        },
                        {"t": 1, "value": 1.0},
                    ],
                }
            ]
            result = bridge.run_action(action_id="temp_easing", tracks=tracks)
            self.assertEqual(
                result, {"accepted": True, "action_id": "__temp__temp_easing"}
            )

    def test_run_action_tracks_bad_easing_raises(self) -> None:
        """tracks 中 easing 类型非法立即报错（不提交）。"""
        with self.assertRaises(McpToolError):
            self.bridge.run_action(
                action_id="temp_bad",
                tracks=[{"param": "x", "keys": [{"t": 0, "value": 0, "easing": 5}]}],
            )

    def test_run_action_background_executes(self) -> None:
        """后台任务执行完成。"""
        with _LoopThread() as loop:
            controller = Controller(loop)
            ctx = _FakeCtx()
            bridge = McpServerBridge(controller, ctx, StatusView(), _FakeVts())
            bridge.run_action(action_id="demo_smile")
            deadline = time.time() + 2
            while not ctx.run_action_calls and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(ctx.run_action_calls, [("demo_smile", None)])

    def test_list_parameters_bad_category(self) -> None:
        """category 非法报错。"""
        with self.assertRaises(McpToolError):
            self.bridge.list_parameters(category="face")

    def test_get_status(self) -> None:
        """get_status 读状态视图并返回固定字段。"""
        result = self.bridge.get_status()
        self.assertEqual(
            set(result),
            {"vts", "action", "controlled_params", "loaded_actions", "scripts", "plugins"},
        )
        self.assertFalse(result["vts"]["connected"])


if __name__ == "__main__":
    unittest.main()