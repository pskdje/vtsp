"""上下文环境测试。"""

import asyncio
import unittest
import warnings
from types import SimpleNamespace
from unittest import mock

from coovts.errors import NetworkError

from vtsp.actions import ActionRunner, ActionStore
from vtsp.context import DefaultContext
from vtsp.generators import GeneratorRegistry
from vtsp.plugins.transitions import TransitionsPlugin
from vtsp.scripts import ScriptManager
from vtsp.transitions import TransitionRegistry


class _FakeVts:
    """假 VTS 客户端（连接状态与参数响应可控）。"""

    def __init__(self) -> None:
        self.connected = False
        self.error: Exception | None = None
        self.injected: list[list[tuple[str, float, float]]] = []
        self.expression_calls: list[tuple[str, bool]] = []
        self.hotkey_calls: list[str] = []

    async def get_live2d_parameters(self):
        if self.error is not None:
            raise self.error
        return SimpleNamespace(
            parameters=[
                SimpleNamespace(name="A", value=1.0),
                SimpleNamespace(name="B", value=2.0),
            ]
        )

    async def inject_parameters(
        self, items, *, face_found: bool = False, mode: str = "set"
    ) -> None:
        if self.error is not None:
            raise self.error
        self.injected.append([(i.id, i.value, i.weight) for i in items])

    async def get_expressions(self):
        """表情列表响应。"""
        if self.error is not None:
            raise self.error
        return SimpleNamespace(
            expressions=[
                SimpleNamespace(
                    name="EyesCry", file="EyesCry.exp3.json", active=False
                ),
                SimpleNamespace(
                    name="Smile", file="Smile.exp.json", active=True
                ),
            ]
        )

    async def activate_expression(
        self, file, *, active: bool = True, fade_time: float = 0.25
    ) -> None:
        """激活/停用表情。"""
        if self.error is not None:
            raise self.error
        self.expression_calls.append((file, active))

    async def get_hotkeys(self):
        """热键列表响应（含动画/表情/无关类型）。"""
        if self.error is not None:
            raise self.error
        return SimpleNamespace(
            available_hotkeys=[
                SimpleNamespace(
                    name="Wave",
                    type="TriggerAnimation",
                    file="wave.motion3.json",
                    hotkey_id="hk-wave",
                ),
                SimpleNamespace(
                    name="Idle",
                    type="ChangeIdleAnimation",
                    file="idle.motion.json",
                    hotkey_id="hk-idle",
                ),
                SimpleNamespace(
                    name="Eyes Cry",
                    type="ToggleExpression",
                    file="EyesCry.exp3.json",
                    hotkey_id="hk-eyes",
                ),
                SimpleNamespace(
                    name="Unset",
                    type="Unset",
                    file="",
                    hotkey_id="hk-none",
                ),
            ]
        )

    async def trigger_hotkey(self, hotkey_id):
        """触发热键。"""
        if self.error is not None:
            raise self.error
        self.hotkey_calls.append(hotkey_id)


def _builtin_transitions() -> TransitionRegistry:
    """带内置过渡器注册表（经 TransitionsPlugin 注册）。"""
    registry = TransitionRegistry()

    class _Ctx:
        transitions = registry
        keys: list[str] = []

        def register_extension(self, key: str, obj: object) -> None:
            self.keys.append(key)

        def unregister_extension(self, key: str) -> bool:
            if key in self.keys:
                self.keys.remove(key)
                return True
            return False

    asyncio.run(TransitionsPlugin().load(_Ctx()))
    return registry


class _Ctx:
    """测试上下文夹具。"""

    def __init__(self) -> None:
        self.vts = _FakeVts()
        self.transitions = _builtin_transitions()
        self.runner = ActionRunner(
            self.vts, GeneratorRegistry(), transitions=self.transitions, resend_interval=0.02
        )
        self.store = ActionStore()
        self.scripts = ScriptManager(None)
        self.ctx = DefaultContext(
            self.vts,
            self.runner,
            self.store,
            self.scripts,
            GeneratorRegistry(),
            self.transitions,
            None,
        )


class GetLiveParametersTest(unittest.TestCase):
    """实时参数读取：未连接降级。"""

    def test_not_connected_returns_none(self) -> None:
        """未连接返回 None 且不更新快照。"""
        fixture = _Ctx()
        fixture.vts.connected = False

        async def scenario() -> None:
            self.assertIsNone(await fixture.ctx.get_live_parameters())
            self.assertEqual(fixture.runner.snapshot(), {})

        asyncio.run(scenario())

    def test_connected_returns_values(self) -> None:
        """已连接返回参数并缓存快照。"""
        fixture = _Ctx()
        fixture.vts.connected = True

        async def scenario() -> None:
            values = await fixture.ctx.get_live_parameters()
            self.assertEqual(values, {"A": 1.0, "B": 2.0})
            self.assertEqual(fixture.runner.snapshot(), {"A": 1.0, "B": 2.0})

        asyncio.run(scenario())

    def test_network_error_returns_none(self) -> None:
        """上游 NetworkError 返回 None 且不更新快照。"""
        fixture = _Ctx()
        fixture.vts.connected = True
        fixture.vts.error = NetworkError("not connected")

        async def scenario() -> None:
            self.assertIsNone(await fixture.ctx.get_live_parameters())
            self.assertEqual(fixture.runner.snapshot(), {})

        asyncio.run(scenario())


class GetSnapshotParametersTest(unittest.TestCase):
    """快照参数读取：无快照且未连接返回 None，有快照仍返回快照。"""

    def test_no_cache_not_connected_returns_none(self) -> None:
        """无快照且未连接返回 None。"""
        fixture = _Ctx()
        fixture.vts.connected = False

        async def scenario() -> None:
            self.assertIsNone(await fixture.ctx.get_snapshot_parameters())

        asyncio.run(scenario())

    def test_cached_not_connected_returns_snapshot(self) -> None:
        """已有快照时未连接仍返回快照。"""
        fixture = _Ctx()
        fixture.vts.connected = True

        async def scenario() -> None:
            await fixture.ctx.get_live_parameters()
            fixture.vts.connected = False
            self.assertEqual(
                await fixture.ctx.get_snapshot_parameters(), {"A": 1.0, "B": 2.0}
            )
            self.assertEqual(
                await fixture.ctx.get_snapshot_parameters(["A"]), {"A": 1.0}
            )

        asyncio.run(scenario())

    def test_connected_no_cache_fetches(self) -> None:
        """已连接无快照时先取实时。"""
        fixture = _Ctx()
        fixture.vts.connected = True

        async def scenario() -> None:
            values = await fixture.ctx.get_snapshot_parameters()
            self.assertEqual(values, {"A": 1.0, "B": 2.0})

        asyncio.run(scenario())

    def test_stale_snapshot_refreshes(self) -> None:
        """快照超 60 秒未更新时先刷新再返回。"""
        fixture = _Ctx()
        fixture.vts.connected = True

        async def scenario() -> None:
            await fixture.ctx.get_live_parameters()
            with mock.patch.object(
                fixture.vts,
                "get_live2d_parameters",
                wraps=fixture.vts.get_live2d_parameters,
            ) as live:
                values = await fixture.ctx.get_snapshot_parameters()
                live.assert_not_called()
                self.assertEqual(values, {"A": 1.0, "B": 2.0})
            fixture.runner._snapshot_at -= 61
            with mock.patch.object(
                fixture.vts,
                "get_live2d_parameters",
                wraps=fixture.vts.get_live2d_parameters,
            ) as live:
                values = await fixture.ctx.get_snapshot_parameters()
                live.assert_called_once()
                self.assertEqual(values, {"A": 1.0, "B": 2.0})
            await fixture.runner.stop()

        asyncio.run(scenario())

    def test_stale_not_connected_returns_old(self) -> None:
        """快照过期且未连接时沿用旧快照。"""
        fixture = _Ctx()

        async def scenario() -> None:
            fixture.vts.connected = True
            await fixture.ctx.get_live_parameters()
            fixture.vts.connected = False
            fixture.runner._snapshot_at -= 61
            values = await fixture.ctx.get_snapshot_parameters()
            self.assertEqual(values, {"A": 1.0, "B": 2.0})
            await fixture.runner.stop()

        asyncio.run(scenario())


class SetParametersTest(unittest.TestCase):
    """参数设置：hold 语义与未连接降级。"""

    def test_hold_true_not_connected_registers(self) -> None:
        """hold=True 未连接仍登记并返回 True。"""
        fixture = _Ctx()
        fixture.vts.connected = False

        async def scenario() -> None:
            ok = await fixture.ctx.set_parameters(
                [{"name": "P", "value": 5.0}], hold=True
            )
            self.assertTrue(ok)
            self.assertEqual(fixture.runner.values(), {"P": 5.0})
            self.assertEqual(fixture.vts.injected, [])
            await fixture.runner.stop()

        asyncio.run(scenario())

    def test_hold_false_not_connected_returns_false(self) -> None:
        """hold=False 未连接返回 False 且不注入。"""
        fixture = _Ctx()
        fixture.vts.connected = False

        async def scenario() -> None:
            ok = await fixture.ctx.set_parameters(
                [{"name": "P", "value": 5.0}], hold=False
            )
            self.assertFalse(ok)
            self.assertEqual(fixture.vts.injected, [])

        asyncio.run(scenario())

    def test_hold_false_connected_injects(self) -> None:
        """hold=False 已连接注入成功返回 True。"""
        fixture = _Ctx()
        fixture.vts.connected = True

        async def scenario() -> None:
            ok = await fixture.ctx.set_parameters(
                [{"name": "P", "value": 5.0, "weight": 0.5}], hold=False
            )
            self.assertTrue(ok)
            self.assertEqual(fixture.vts.injected, [[("P", 5.0, 0.5)]])

        asyncio.run(scenario())

    def test_hold_false_network_error_returns_false(self) -> None:
        """hold=False 上游 NetworkError 返回 False。"""
        fixture = _Ctx()
        fixture.vts.connected = True
        fixture.vts.error = NetworkError("not connected")

        async def scenario() -> None:
            ok = await fixture.ctx.set_parameters(
                [{"name": "P", "value": 5.0}], hold=False
            )
            self.assertFalse(ok)
            self.assertEqual(fixture.vts.injected, [])

        asyncio.run(scenario())

    def test_invalid_item_raises(self) -> None:
        """参数校验失败抛 ValueError。"""
        fixture = _Ctx()
        fixture.vts.connected = True

        async def scenario() -> None:
            with self.assertRaises(ValueError):
                await fixture.ctx.set_parameters([{"name": "P"}], hold=False)

        asyncio.run(scenario())


class TransitionParametersTest(unittest.TestCase):
    """手动参数过渡：context 层数据校验与登记。"""

    def test_not_controlled_raises(self) -> None:
        """未受控参数抛异常。"""
        fixture = _Ctx()
        fixture.vts.connected = True

        async def scenario() -> None:
            with self.assertRaises(ValueError):
                await fixture.ctx.transition_parameters(
                    [{"name": "X", "value": 1.0, "duration": 1.0}]
                )
            await fixture.runner.stop()

        asyncio.run(scenario())

    def test_bad_duration_raises(self) -> None:
        """duration 缺失/非法抛异常。"""
        fixture = _Ctx()
        fixture.vts.connected = True

        async def scenario() -> None:
            await fixture.ctx.set_parameters([{"name": "P", "value": 0.0}])
            for item in [
                {"name": "P", "value": 1.0},
                {"name": "P", "value": 1.0, "duration": 0},
                {"name": "P", "value": 1.0, "duration": -1},
                {"name": "P", "value": 1.0, "duration": "x"},
            ]:
                with self.assertRaises(ValueError):
                    await fixture.ctx.transition_parameters([item])
            await fixture.runner.stop()

        asyncio.run(scenario())

    def test_unknown_easing_warns_and_falls_back_linear(self) -> None:
        """未知 easing 经 warnings 告警并回退 linear。"""
        fixture = _Ctx()
        fixture.vts.connected = True

        async def scenario() -> None:
            await fixture.ctx.set_parameters([{"name": "P", "value": 0.0}])
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                await fixture.ctx.transition_parameters(
                    [{"name": "P", "value": 1.0, "duration": 1.0, "easing": "no_such"}]
                )
            self.assertTrue(any("回退 linear" in str(w.message) for w in caught))
            self.assertEqual(fixture.runner._pending["P"].easing, ("linear", {}))
            await fixture.runner.stop()

        asyncio.run(scenario())

    def test_invalid_easing_params_raises(self) -> None:
        """非法 easing 参数（bezier 缺 points）抛异常。"""
        fixture = _Ctx()
        fixture.vts.connected = True

        async def scenario() -> None:
            await fixture.ctx.set_parameters([{"name": "P", "value": 0.0}])
            with self.assertRaises(ValueError):
                await fixture.ctx.transition_parameters(
                    [
                        {
                            "name": "P",
                            "value": 1.0,
                            "duration": 1.0,
                            "easing": {"type": "bezier"},
                        }
                    ]
                )
            await fixture.runner.stop()

        asyncio.run(scenario())

    def test_atomic_validation(self) -> None:
        """任一项非法不登记任何过渡。"""
        fixture = _Ctx()
        fixture.vts.connected = True

        async def scenario() -> None:
            await fixture.ctx.set_parameters([{"name": "P", "value": 0.0}])
            with self.assertRaises(ValueError):
                await fixture.ctx.transition_parameters(
                    [
                        {"name": "P", "value": 2.0, "duration": 1.0},
                        {"name": "X", "value": 3.0, "duration": 1.0},
                    ]
                )
            self.assertNotIn("P", fixture.runner._pending)
            await fixture.runner.stop()

        asyncio.run(scenario())

    def test_registers_transition(self) -> None:
        """正常登记过渡（easing 指定生效）。"""
        fixture = _Ctx()
        fixture.vts.connected = True

        async def scenario() -> None:
            await fixture.ctx.set_parameters([{"name": "P", "value": 0.0}])
            await fixture.ctx.transition_parameters(
                [{"name": "P", "value": 10.0, "duration": 1.0, "easing": "ease_in"}]
            )
            pending = fixture.runner._pending["P"]
            self.assertEqual(pending.target_value, 10.0)
            self.assertEqual(pending.duration, 1.0)
            self.assertEqual(pending.easing[0], "ease_in")
            await fixture.runner.stop()

        asyncio.run(scenario())


class GetExpressionsTest(unittest.TestCase):
    """表情列表获取：未连接降级与去扩展名。"""

    def test_not_connected_returns_none(self) -> None:
        """未连接返回 None。"""
        fixture = _Ctx()
        fixture.vts.connected = False

        async def scenario() -> None:
            self.assertIsNone(await fixture.ctx.get_expressions())

        asyncio.run(scenario())

    def test_connected_returns_list(self) -> None:
        """已连接返回去扩展名后的列表。"""
        fixture = _Ctx()
        fixture.vts.connected = True

        async def scenario() -> None:
            items = await fixture.ctx.get_expressions()
            self.assertEqual(
                items,
                [
                    {"name": "EyesCry", "file": "EyesCry.exp3.json", "active": False},
                    {"name": "Smile", "file": "Smile.exp.json", "active": True},
                ],
            )

        asyncio.run(scenario())

    def test_network_error_returns_none(self) -> None:
        """上游 NetworkError 返回 None。"""
        fixture = _Ctx()
        fixture.vts.connected = True
        fixture.vts.error = NetworkError("not connected")

        async def scenario() -> None:
            self.assertIsNone(await fixture.ctx.get_expressions())

        asyncio.run(scenario())


class UseExpressionTest(unittest.TestCase):
    """表情调用：匹配、停用与未连接降级。"""

    def test_not_connected_returns_false(self) -> None:
        """未连接返回 False。"""
        fixture = _Ctx()
        fixture.vts.connected = False

        async def scenario() -> None:
            self.assertFalse(await fixture.ctx.use_expression("EyesCry"))

        asyncio.run(scenario())

    def test_connected_activates(self) -> None:
        """已连接按名激活表情。"""
        fixture = _Ctx()
        fixture.vts.connected = True

        async def scenario() -> None:
            self.assertTrue(await fixture.ctx.use_expression("EyesCry"))
            self.assertEqual(
                fixture.vts.expression_calls, [("EyesCry.exp3.json", True)]
            )

        asyncio.run(scenario())

    def test_connected_deactivates(self) -> None:
        """active=False 停用表情。"""
        fixture = _Ctx()
        fixture.vts.connected = True

        async def scenario() -> None:
            self.assertTrue(
                await fixture.ctx.use_expression("Smile", active=False)
            )
            self.assertEqual(fixture.vts.expression_calls, [("Smile.exp.json", False)])

        asyncio.run(scenario())

    def test_unknown_name_raises(self) -> None:
        """名称未匹配抛 ValueError。"""
        fixture = _Ctx()
        fixture.vts.connected = True

        async def scenario() -> None:
            with self.assertRaises(ValueError):
                await fixture.ctx.use_expression("Nope")

        asyncio.run(scenario())

    def test_network_error_returns_false(self) -> None:
        """上游 NetworkError 返回 False。"""
        fixture = _Ctx()
        fixture.vts.connected = True
        fixture.vts.error = NetworkError("not connected")

        async def scenario() -> None:
            self.assertFalse(await fixture.ctx.use_expression("EyesCry"))

        asyncio.run(scenario())


class GetAnimationsTest(unittest.TestCase):
    """动画列表获取：未连接降级与类型过滤。"""

    def test_not_connected_returns_none(self) -> None:
        """未连接返回 None。"""
        fixture = _Ctx()
        fixture.vts.connected = False

        async def scenario() -> None:
            self.assertIsNone(await fixture.ctx.get_animations())

        asyncio.run(scenario())

    def test_connected_returns_filtered(self) -> None:
        """已连接只返回动画类热键，name 去扩展名。"""
        fixture = _Ctx()
        fixture.vts.connected = True

        async def scenario() -> None:
            items = await fixture.ctx.get_animations()
            self.assertEqual(
                items,
                [
                    {"name": "wave", "file": "wave.motion3.json", "type": "TriggerAnimation"},
                    {"name": "idle", "file": "idle.motion.json", "type": "ChangeIdleAnimation"},
                ],
            )

        asyncio.run(scenario())


class UseAnimationTest(unittest.TestCase):
    """动画调用：匹配与未连接降级。"""

    def test_not_connected_returns_false(self) -> None:
        """未连接返回 False。"""
        fixture = _Ctx()
        fixture.vts.connected = False

        async def scenario() -> None:
            self.assertFalse(await fixture.ctx.use_animation("wave"))

        asyncio.run(scenario())

    def test_connected_triggers(self) -> None:
        """已连接按名触发动画热键。"""
        fixture = _Ctx()
        fixture.vts.connected = True

        async def scenario() -> None:
            self.assertTrue(await fixture.ctx.use_animation("wave"))
            self.assertEqual(fixture.vts.hotkey_calls, ["hk-wave"])

        asyncio.run(scenario())

    def test_unknown_name_raises(self) -> None:
        """名称未匹配抛 ValueError。"""
        fixture = _Ctx()
        fixture.vts.connected = True

        async def scenario() -> None:
            with self.assertRaises(ValueError):
                await fixture.ctx.use_animation("Nope")

        asyncio.run(scenario())

    def test_network_error_returns_false(self) -> None:
        """上游 NetworkError 返回 False。"""
        fixture = _Ctx()
        fixture.vts.connected = True
        fixture.vts.error = NetworkError("not connected")

        async def scenario() -> None:
            self.assertFalse(await fixture.ctx.use_animation("wave"))

        asyncio.run(scenario())


class StatusMethodsTest(unittest.TestCase):
    """get_status 与 request_shutdown（本轮新增上下文能力）。"""

    def _ctx(self, **kwargs) -> DefaultContext:
        """构造带指定新参数的默认上下文。"""
        vts = _FakeVts()
        runner = ActionRunner(
            vts, GeneratorRegistry(), transitions=TransitionRegistry(), resend_interval=0.02
        )
        return DefaultContext(
            vts,
            runner,
            ActionStore(),
            ScriptManager(None),
            GeneratorRegistry(),
            TransitionRegistry(),
            None,
            **kwargs,
        )

    def test_transitions_property(self) -> None:
        """transitions 属性返回注入的过渡器注册表。"""
        ctx = self._ctx()
        self.assertIsInstance(ctx.transitions, TransitionRegistry)

    def test_get_status_empty_without_status(self) -> None:
        """status 未提供时返回空字典。"""
        ctx = self._ctx()

        async def scenario() -> None:
            self.assertEqual(await ctx.get_status(), {})

        asyncio.run(scenario())

    def test_get_status_returns_snapshot(self) -> None:
        """status 提供时返回快照副本。"""
        from vtsp.status import StatusView

        status = StatusView()
        status.update(plugins=3, loaded_actions=["a"])
        vts = _FakeVts()
        runner = ActionRunner(
            vts, GeneratorRegistry(), transitions=TransitionRegistry(), resend_interval=0.02
        )
        ctx = DefaultContext(
            vts,
            runner,
            ActionStore(),
            ScriptManager(None),
            GeneratorRegistry(),
            TransitionRegistry(),
            status,
        )

        async def scenario() -> None:
            data = await ctx.get_status()
            self.assertEqual(data["plugins"], 3)
            self.assertEqual(data["loaded_actions"], ["a"])

        asyncio.run(scenario())

    def test_request_shutdown_allowed(self) -> None:
        """允许时调用退出回调并返回 True。"""
        called: list[bool] = []
        ctx = self._ctx(shutdown=lambda: called.append(True))

        async def scenario() -> None:
            self.assertTrue(await ctx.request_shutdown())

        asyncio.run(scenario())
        self.assertEqual(called, [True])

    def test_request_shutdown_denied_by_config(self) -> None:
        """配置拒绝时返回 False 且不调用回调。"""
        called: list[bool] = []
        ctx = self._ctx(
            allow_request_shutdown=False, shutdown=lambda: called.append(True)
        )

        async def scenario() -> None:
            self.assertFalse(await ctx.request_shutdown())

        asyncio.run(scenario())
        self.assertEqual(called, [])

    def test_request_shutdown_without_callback(self) -> None:
        """无退出回调时返回 False。"""
        ctx = self._ctx()

        async def scenario() -> None:
            self.assertFalse(await ctx.request_shutdown())

        asyncio.run(scenario())

    def test_plugins_unbound_raises(self) -> None:
        """未 bind 插件管理器时访问抛 RuntimeError。"""
        ctx = self._ctx()
        with self.assertRaises(RuntimeError):
            _ = ctx.plugins

    def test_bind_plugins(self) -> None:
        """bind_plugins 后 plugins 返回同一实例。"""
        ctx = self._ctx()
        manager = SimpleNamespace(names=lambda: ["p1"])
        ctx.bind_plugins(manager)
        self.assertIs(ctx.plugins, manager)


class PrintInfoTest(unittest.TestCase):
    """打印信息（ctx.log）输出到统一日志 DEBUG 级别。"""

    def test_log_writes_debug(self) -> None:
        """ctx.log 消息写入 DEBUG 级日志。"""
        ctx = _Ctx().ctx
        with self.assertLogs("vtsp", level="DEBUG") as captured:
            ctx.log("测试打印信息")
        self.assertIn("测试打印信息", captured.output[0])


class RunActionScriptMutexTest(unittest.TestCase):
    """run_action 脚本互斥：脚本运行中再次执行脚本被拒，静态行动豁免。"""

    def _fixture_with_running_script(self) -> tuple[_Ctx, mock.Mock]:
        """带 mock 脚本管理器的夹具：start 行为可控。"""
        fixture = _Ctx()
        manager = mock.Mock()
        manager.has.return_value = True
        fixture.ctx._scripts = manager
        return fixture, manager

    def test_second_script_run_rejected(self) -> None:
        """脚本运行中再次执行脚本抛 ValueError，执行器脚本标记被清除。"""
        fixture, manager = self._fixture_with_running_script()
        running: dict[str, str | None] = {"script_id": None}

        async def start_fn(script_id: str) -> dict[str, object]:
            if running["script_id"] is not None:
                raise ValueError(f"脚本已在运行: {running['script_id']}")
            running["script_id"] = script_id
            return {"status": "running", "action_id": script_id}

        manager.start.side_effect = start_fn

        async def scenario() -> None:
            result = await fixture.ctx.run_action("s1")
            self.assertEqual(result["status"], "running")
            self.assertEqual(fixture.runner.status()["state"], "running")
            self.assertEqual(
                fixture.runner.status()["action"],
                {"type": "script", "id": "s1"},
            )
            with self.assertRaises(ValueError):
                await fixture.ctx.run_action("s2")
            self.assertIsNone(fixture.runner.status()["action"])
            fixture.ctx._on_script_done("s1")
            self.assertEqual(fixture.runner.status()["state"], "idle")
            await fixture.runner.stop()

        asyncio.run(scenario())

    def test_static_action_not_blocked_by_running_script(self) -> None:
        """脚本运行中执行静态行动不受互斥限制（替换语义）。"""
        fixture, manager = self._fixture_with_running_script()

        async def start_fn(script_id: str) -> dict[str, object]:
            return {"status": "running", "action_id": script_id}

        manager.start.side_effect = start_fn
        fixture.store.load_data(
            {
                "version": 1,
                "actions": [
                    {
                        "id": "a1",
                        "tracks": [
                            {"param": "A", "keys": [{"t": 0.0, "value": 0.0}]}
                        ],
                    }
                ],
            }
        )

        async def scenario() -> None:
            await fixture.ctx.run_action("s1")
            result = await fixture.ctx.run_action("a1")
            self.assertEqual(result["status"], "running")
            self.assertEqual(
                fixture.runner.status()["action"]["type"], "action"
            )
            fixture.ctx._on_script_done("s1")
            await fixture.runner.stop()

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()