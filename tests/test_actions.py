"""行动存储与执行器测试。"""

import asyncio
import json
import os
import tempfile
import time
import unittest
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from vtsp.actions import ActionRunner, ActionStore
from vtsp.generators import GeneratorRegistry
from vtsp.models import ActionData, ParamTarget
from vtsp.plugins.transitions import TransitionsPlugin
from vtsp.transitions import TransitionRegistry


def _writable(root: Path) -> bool:
    """目录根下能否写删文件（不创建子目录）。"""
    try:
        probe = root / f"_vtsp_probe_{uuid.uuid4().hex}.tmp"
        probe.write_text("x", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _temp_root() -> Path:
    """宿主临时目录（优先 TEMP/TMP，其次 tempfile 解析，取可写者）。"""
    for name in ("TEMP", "TMP"):
        value = os.environ.get(name)
        if value and _writable(Path(value)):
            return Path(value)
    root = Path(tempfile.gettempdir())
    return root if _writable(root) else Path.cwd()


@contextmanager
def _temp_file(prefix: str) -> Iterator[Path]:
    """测试临时文件路径。"""
    with tempfile.NamedTemporaryFile(
        prefix=f"{prefix}_", suffix=".json", delete=False, dir=_temp_root()
    ) as f:
        path = Path(f.name)
    path.unlink(missing_ok=True)
    try:
        yield path
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


class _FakeVts:
    """假 VTS 客户端（记录注入）。"""

    def __init__(self) -> None:
        self.connected = False
        self.injected: list[list[tuple[str, float, float]]] = []

    async def inject_parameters(
        self, items, *, face_found: bool = False, mode: str = "set"
    ) -> None:
        """记录注入参数。"""
        self.injected.append([(i.id, i.value, i.weight) for i in items])


class _FakeRegistryCtx:
    """假上下文（仅过渡器注册表与扩展登记）。"""

    def __init__(self, transitions: TransitionRegistry) -> None:
        self.transitions = transitions
        self.keys: list[str] = []

    def register_extension(self, key: str, obj: object) -> None:
        """记录扩展键。"""
        self.keys.append(key)

    def unregister_extension(self, key: str) -> bool:
        """移除扩展键。"""
        if key in self.keys:
            self.keys.remove(key)
            return True
        return False


def _builtin_registry() -> TransitionRegistry:
    """内置过渡器注册表（经 TransitionsPlugin 注册）。"""
    registry = TransitionRegistry()
    asyncio.run(TransitionsPlugin().load(_FakeRegistryCtx(registry)))
    return registry


class ActionStoreTest(unittest.TestCase):
    """行动存储：加载/合并/卸载。"""

    def setUp(self) -> None:
        self.store = ActionStore()

    def test_load_data(self) -> None:
        """从字典加载行动。"""
        data = {
            "version": 1,
            "actions": [
                {"id": "a1", "tracks": [{"param": "P", "keys": [{"t": 0, "value": 1}]}]},
                {"id": "a2", "tracks": [{"param": "Q", "keys": [{"t": 0, "value": 2}]}]},
            ],
        }
        ids = self.store.load_data(data)
        self.assertEqual(ids, ["a1", "a2"])
        self.assertEqual(self.store.list(), ["a1", "a2"])
        self.assertIsNotNone(self.store.get("a1"))

    def test_merge_overwrite(self) -> None:
        """同 id 后加载覆盖。"""
        base = {"version": 1, "actions": [{"id": "a1", "tracks": [{"param": "P", "keys": [{"t": 0, "value": 1}]}]}]}
        new = {"version": 1, "actions": [{"id": "a1", "name": "new", "tracks": [{"param": "P", "keys": [{"t": 0, "value": 9}]}]}]}
        self.store.load_data(base)
        self.store.load_data(new)
        self.assertEqual(len(self.store.list()), 1)
        self.assertEqual(self.store.get("a1").name, "new")

    def test_load_file(self) -> None:
        """从文件加载行动。"""
        with _temp_file("actions") as path:
            path.write_text(
                json.dumps({"version": 1, "actions": [{"id": "x", "tracks": []}]}),
                encoding="utf-8",
            )
            self.store.load_file(path)
            self.assertIn("x", self.store.list())

    def test_load_file_bad(self) -> None:
        """损坏文件抛 ValueError。"""
        with _temp_file("bad") as path:
            path.write_text("nope", encoding="utf-8")
            with self.assertRaises(ValueError):
                self.store.load_file(path)

    def test_unload(self) -> None:
        """卸载行动。"""
        self.store.load_data({"version": 1, "actions": [{"id": "a", "tracks": [{"param": "P", "keys": [{"t": 0, "value": 1}]}]}]})
        self.assertTrue(self.store.unload("a"))
        self.assertFalse(self.store.unload("a"))
        self.assertEqual(self.store.list(), [])


class ActionRunnerTest(unittest.TestCase):
    """行动执行器：状态、手动集、归还、恢复。"""

    def setUp(self) -> None:
        self.vts = _FakeVts()
        self.runner = ActionRunner(
            self.vts, GeneratorRegistry(), transitions=_builtin_registry(), resend_interval=0.02
        )

    def test_start_stop_action(self) -> None:
        """启动/停止行动状态迁移。"""

        async def scenario() -> None:
            await self.runner.start_action(
                {"id": "t", "tracks": [{"param": "P", "keys": [{"t": 0, "value": 1}, {"t": 1, "value": 0}]}]}
            )
            self.assertEqual(self.runner.status()["state"], "running")
            await self.runner.stop_action()
            self.assertEqual(self.runner.status()["state"], "idle")
            await self.runner.stop()

        asyncio.run(scenario())

    def test_manual_and_values(self) -> None:
        """手动设置进入受控集合并可读值。"""

        async def scenario() -> None:
            await self.runner.set_manual([{"name": "P", "value": 5.0}])
            self.assertEqual(self.runner.values(), {"P": 5.0})
            self.assertIn("P", self.runner.status()["controlled_params"])
            await self.runner.stop()

        asyncio.run(scenario())

    def test_release_stops_control(self) -> None:
        """归还参数停止控制且不注入值。"""
        self.vts.connected = True

        async def scenario() -> None:
            await self.runner.set_manual([{"name": "P", "value": 5.0}])
            restored = await self.runner.release(["P"])
            self.assertEqual(restored, ["P"])
            self.assertEqual(self.runner.values(), {})
            self.assertEqual(self.runner.status()["controlled_params"], [])
            await self.runner.stop()

        asyncio.run(scenario())
        self.assertEqual(self.vts.injected, [])

    def test_tick_injects_when_connected(self) -> None:
        """连接时按周期注入参数。"""
        self.vts.connected = True

        async def scenario() -> None:
            await self.runner.set_manual([{"name": "P", "value": 7.0}])
            await asyncio.sleep(0.07)
            await self.runner.stop()

        asyncio.run(scenario())
        self.assertTrue(self.vts.injected)
        self.assertEqual(self.vts.injected[-1][0][0], "P")

    def test_loop_action_completes(self) -> None:
        """循环 N 次行动按 N×时长完成。"""
        self.vts.connected = True

        async def scenario() -> None:
            await self.runner.start_action(
                {
                    "id": "t",
                    "loop": 2,
                    "duration": 0.1,
                    "tracks": [{"param": "P", "keys": [{"t": 0, "value": 1}, {"t": 0.1, "value": 0}]}],
                }
            )
            await asyncio.sleep(0.26)
            self.assertIsNone(self.runner.status()["action"])
            self.assertEqual(self.runner.status()["state"], "idle")
            await self.runner.stop()

        asyncio.run(scenario())

    def test_restore_all_returns_controlled(self) -> None:
        """恢复全部返回当前受控参数名并清空。"""
        self.vts.connected = True

        async def scenario() -> None:
            await self.runner.set_manual([{"name": "P", "value": 5.0}])
            await self.runner.start_action(
                {"id": "t", "tracks": [{"param": "Q", "keys": [{"t": 0, "value": 9}]}]}
            )
            restored = await self.runner.restore_all()
            self.assertEqual(set(restored), {"P", "Q"})
            self.assertEqual(self.runner.status()["state"], "idle")
            self.assertEqual(self.runner.values(), {})
            await self.runner.stop()

        asyncio.run(scenario())

    def test_restore_after_stop(self) -> None:
        """行动停止后已不受控，恢复全部返回空。"""
        self.vts.connected = True

        async def scenario() -> None:
            await self.runner.start_action(
                {"id": "t", "tracks": [{"param": "P", "keys": [{"t": 0, "value": 9}]}]}
            )
            await self.runner.stop_action()
            restored = await self.runner.restore_all()
            self.assertEqual(restored, [])
            await self.runner.stop()

        asyncio.run(scenario())

    def test_remaining_counts_down(self) -> None:
        """行动剩余时间随经过时间递减。"""

        async def scenario() -> None:
            await self.runner.start_action(
                {
                    "id": "t",
                    "duration": 0.3,
                    "tracks": [{"param": "P", "keys": [{"t": 0, "value": 1}, {"t": 0.3, "value": 0}]}],
                }
            )
            await asyncio.sleep(0.05)
            remaining = self.runner.status()["action"]["remaining"]
            self.assertLess(remaining, 0.3)
            await self.runner.stop()

        asyncio.run(scenario())


class ActionAfterTest(unittest.TestCase):
    """行动结束后的 after 调用。"""

    def test_after_called_on_completion(self) -> None:
        """行动完成时按序执行 after 回调。"""
        calls: list[str] = []

        async def caller(call) -> None:
            calls.append(call.action or call.expression or call.animation)

        vts = _FakeVts()
        vts.connected = True
        runner = ActionRunner(
            vts, GeneratorRegistry(), transitions=_builtin_registry(), resend_interval=0.02, after_caller=caller
        )

        async def scenario() -> None:
            await runner.start_action(
                {
                    "id": "t",
                    "duration": 0.1,
                    "tracks": [{"param": "P", "keys": [{"t": 0, "value": 1}, {"t": 0.1, "value": 0}]}],
                    "after": [{"action": "next"}, {"expression": "EyesCry"}],
                }
            )
            await asyncio.sleep(0.2)
            await runner.stop()

        asyncio.run(scenario())
        self.assertEqual(calls, ["next", "EyesCry"])

    def test_after_skips_on_error(self) -> None:
        """after 回调异常告警跳过，不中断后续项。"""
        calls: list[str] = []

        async def caller(call) -> None:
            if call.action:
                raise RuntimeError("boom")
            calls.append(call.expression)

        vts = _FakeVts()
        vts.connected = True
        runner = ActionRunner(
            vts, GeneratorRegistry(), transitions=_builtin_registry(), resend_interval=0.02, after_caller=caller
        )

        async def scenario() -> None:
            await runner.start_action(
                {
                    "id": "t",
                    "duration": 0.1,
                    "tracks": [{"param": "P", "keys": [{"t": 0, "value": 1}, {"t": 0.1, "value": 0}]}],
                    "after": [{"action": "next"}, {"expression": "EyesCry"}],
                }
            )
            await asyncio.sleep(0.2)
            await runner.stop()

        asyncio.run(scenario())
        self.assertEqual(calls, ["EyesCry"])


class TrackValueTest(unittest.TestCase):
    """轨道取值：缺省阶梯直发与按段 easing 过渡。"""

    def setUp(self) -> None:
        self.vts = _FakeVts()
        self.runner = ActionRunner(
            self.vts, GeneratorRegistry(), transitions=_builtin_registry(), resend_interval=0.02
        )

    async def _start(self, keys: list[dict]) -> None:
        """启动单参数轨道行动。"""
        await self.runner.start_action(
            {"id": "t", "tracks": [{"param": "P", "keys": keys}]}
        )

    def test_default_steps_to_next_key(self) -> None:
        """easing 缺省：段内保持起始关键帧值，到下一关键帧时刻直发目标值。"""

        async def scenario() -> None:
            await self._start([{"t": 0, "value": 0}, {"t": 1, "value": 1}])
            track = self.runner._action.tracks[0]
            self.assertEqual(self.runner._track_value(track, 0.5), (0.0, 1.0))
            self.assertEqual(self.runner._track_value(track, 1.0), (1.0, 1.0))
            self.assertEqual(self.runner._track_value(track, 1.5), (1.0, 1.0))
            await self.runner.stop()

        asyncio.run(scenario())

    def test_linear_easing_interpolates(self) -> None:
        """easing=linear：段内线性过渡。"""

        async def scenario() -> None:
            await self._start([{"t": 0, "value": 0, "easing": "linear"}, {"t": 1, "value": 1}])
            track = self.runner._action.tracks[0]
            self.assertAlmostEqual(self.runner._track_value(track, 0.5)[0], 0.5)
            await self.runner.stop()

        asyncio.run(scenario())

    def test_ease_in_midpoint_less_than_linear(self) -> None:
        """easing=ease_in：中点值小于线性中点（开始慢）。"""

        async def scenario() -> None:
            await self._start([{"t": 0, "value": 0, "easing": "ease_in"}, {"t": 1, "value": 1}])
            track = self.runner._action.tracks[0]
            self.assertLess(self.runner._track_value(track, 0.5)[0], 0.5)
            await self.runner.stop()

        asyncio.run(scenario())

    def test_unknown_easing_falls_back_linear(self) -> None:
        """未知过渡器告警回退 linear。"""

        async def scenario() -> None:
            await self._start([{"t": 0, "value": 0, "easing": "no_such"}, {"t": 1, "value": 1}])
            track = self.runner._action.tracks[0]
            self.assertAlmostEqual(self.runner._track_value(track, 0.5)[0], 0.5)
            await self.runner.stop()

        asyncio.run(scenario())

    def test_bezier_easing_object(self) -> None:
        """easing=bezier 对象：控制点生效。"""

        async def scenario() -> None:
            await self._start(
                [
                    {
                        "t": 0,
                        "value": 0,
                        "easing": {"type": "bezier", "points": [[0.42, 0], [1, 1]]},
                    },
                    {"t": 1, "value": 1},
                ]
            )
            track = self.runner._action.tracks[0]
            self.assertLess(self.runner._track_value(track, 0.5)[0], 0.5)
            await self.runner.stop()

        asyncio.run(scenario())

    def test_bad_easing_params_fall_back_linear(self) -> None:
        """bezier 缺 points 告警回退 linear。"""

        async def scenario() -> None:
            await self._start(
                [{"t": 0, "value": 0, "easing": {"type": "bezier"}}, {"t": 1, "value": 1}]
            )
            track = self.runner._action.tracks[0]
            self.assertAlmostEqual(self.runner._track_value(track, 0.5)[0], 0.5)
            await self.runner.stop()

        asyncio.run(scenario())

    def test_track_easing_inherited_by_keys(self) -> None:
        """轨道级 easing 作为未指定关键帧的缺省。"""

        async def scenario() -> None:
            await self.runner.start_action(
                {
                    "id": "t",
                    "tracks": [
                        {
                            "param": "P",
                            "easing": "ease_in",
                            "keys": [{"t": 0, "value": 0}, {"t": 1, "value": 1}],
                        }
                    ],
                }
            )
            track = self.runner._action.tracks[0]
            self.assertLess(self.runner._track_value(track, 0.5)[0], 0.5)
            await self.runner.stop()

        asyncio.run(scenario())

    def test_action_easing_inherited_by_track(self) -> None:
        """行动级 easing 作为未指定轨道的缺省。"""

        async def scenario() -> None:
            await self.runner.start_action(
                {
                    "id": "t",
                    "easing": "ease_in",
                    "tracks": [
                        {"param": "P", "keys": [{"t": 0, "value": 0}, {"t": 1, "value": 1}]}
                    ],
                }
            )
            track = self.runner._action.tracks[0]
            self.assertLess(self.runner._track_value(track, 0.5)[0], 0.5)
            await self.runner.stop()

        asyncio.run(scenario())

    def test_key_easing_overrides_track(self) -> None:
        """关键帧级 easing 覆盖轨道级。"""

        async def scenario() -> None:
            await self.runner.start_action(
                {
                    "id": "t",
                    "tracks": [
                        {
                            "param": "P",
                            "easing": "linear",
                            "keys": [
                                {"t": 0, "value": 0, "easing": "ease_in"},
                                {"t": 1, "value": 1},
                            ],
                        }
                    ],
                }
            )
            track = self.runner._action.tracks[0]
            self.assertLess(self.runner._track_value(track, 0.5)[0], 0.5)
            await self.runner.stop()

        asyncio.run(scenario())

    def test_invalid_track_easing_falls_back_linear(self) -> None:
        """轨道级未知过渡器告警回退 linear。"""

        async def scenario() -> None:
            await self.runner.start_action(
                {
                    "id": "t",
                    "tracks": [
                        {
                            "param": "P",
                            "easing": "no_such",
                            "keys": [{"t": 0, "value": 0}, {"t": 1, "value": 1}],
                        }
                    ],
                }
            )
            track = self.runner._action.tracks[0]
            self.assertAlmostEqual(self.runner._track_value(track, 0.5)[0], 0.5)
            await self.runner.stop()

        asyncio.run(scenario())


class TransitionManualTest(unittest.TestCase):
    """手动参数过渡：校验、窗口插值、取消。"""

    def setUp(self) -> None:
        self.vts = _FakeVts()
        self.vts.connected = True
        self.runner = ActionRunner(
            self.vts, GeneratorRegistry(), transitions=_builtin_registry(), resend_interval=0.02
        )

    def test_not_controlled_raises(self) -> None:
        """未受控参数抛异常。"""

        async def scenario() -> None:
            with self.assertRaises(ValueError):
                await self.runner.transition_manual(
                    [(ParamTarget(name="X", value=1.0), 1.0, ("linear", {}))]
                )

        asyncio.run(scenario())

    def test_atomic_validation(self) -> None:
        """任一项未受控不登记任何过渡。"""

        async def scenario() -> None:
            await self.runner.set_manual([ParamTarget(name="P", value=0.0)])
            with self.assertRaises(ValueError):
                await self.runner.transition_manual(
                    [
                        (ParamTarget(name="P", value=2.0), 1.0, ("linear", {})),
                        (ParamTarget(name="X", value=3.0), 1.0, ("linear", {})),
                    ]
                )
            self.assertNotIn("P", self.runner._pending)
            await self.runner.stop()

        asyncio.run(scenario())

    def test_transition_window_interpolation(self) -> None:
        """过渡窗口插值，结束更新手动集并移除条目。"""

        async def scenario() -> None:
            await self.runner.set_manual([ParamTarget(name="P", value=0.0)])
            await self.runner.transition_manual(
                [(ParamTarget(name="P", value=10.0), 1.0, ("linear", {}))]
            )
            pending = self.runner._pending["P"]
            pending.start_t = time.monotonic() - 0.25
            value, _weight = self.runner._transition_value(pending)
            self.assertAlmostEqual(value, 2.5, places=2)
            pending = self.runner._pending["P"]
            pending.start_t = time.monotonic() - 1.0
            value, _weight = self.runner._transition_value(pending)
            self.assertAlmostEqual(value, 10.0)
            self.assertNotIn("P", self.runner._pending)
            self.assertAlmostEqual(self.runner._manual["P"].value, 10.0)
            await self.runner.stop()

        asyncio.run(scenario())

    def test_release_cancels(self) -> None:
        """release 取消对应过渡。"""

        async def scenario() -> None:
            await self.runner.set_manual([ParamTarget(name="P", value=0.0)])
            await self.runner.transition_manual(
                [(ParamTarget(name="P", value=1.0), 1.0, ("linear", {}))]
            )
            self.assertIn("P", self.runner._pending)
            await self.runner.release(["P"])
            self.assertNotIn("P", self.runner._pending)

        asyncio.run(scenario())

    def test_restore_all_cancels(self) -> None:
        """restore_all 清全部过渡。"""

        async def scenario() -> None:
            await self.runner.set_manual([ParamTarget(name="P", value=0.0)])
            await self.runner.transition_manual(
                [(ParamTarget(name="P", value=1.0), 1.0, ("linear", {}))]
            )
            await self.runner.restore_all()
            self.assertEqual(self.runner._pending, {})

        asyncio.run(scenario())

    def test_set_manual_cancels_same(self) -> None:
        """set_manual 覆盖同名清除过渡。"""

        async def scenario() -> None:
            await self.runner.set_manual([ParamTarget(name="P", value=0.0)])
            await self.runner.transition_manual(
                [(ParamTarget(name="P", value=1.0), 1.0, ("linear", {}))]
            )
            await self.runner.set_manual([ParamTarget(name="P", value=5.0)])
            self.assertNotIn("P", self.runner._pending)
            await self.runner.stop()

        asyncio.run(scenario())

    def test_start_action_cancels(self) -> None:
        """start_action 清全部过渡（行动切换重置）。"""

        async def scenario() -> None:
            await self.runner.set_manual([ParamTarget(name="P", value=0.0)])
            await self.runner.transition_manual(
                [(ParamTarget(name="P", value=1.0), 1.0, ("linear", {}))]
            )
            action = ActionData.model_validate(
                {
                    "id": "a",
                    "tracks": [{"param": "Q", "keys": [{"t": 0, "value": 0.0}]}],
                }
            )
            await self.runner.start_action(action)
            self.assertEqual(self.runner._pending, {})
            await self.runner.stop()

        asyncio.run(scenario())

    def test_segment_value(self) -> None:
        """_segment_value 直发/曲线插值。"""

        async def scenario() -> None:
            self.assertEqual(
                self.runner._segment_value(0.0, 1.0, 0.5, 0.5, None, 0.5),
                (0.0, 0.5),
            )
            value, weight = self.runner._segment_value(
                0.0, 1.0, 0.0, 1.0, ("linear", {}), 0.5
            )
            self.assertAlmostEqual(value, 0.5)
            self.assertAlmostEqual(weight, 0.5)
            value, _weight = self.runner._segment_value(
                0.0, 1.0, 0.0, 1.0, ("ease_in", {}), 0.5
            )
            self.assertLess(value, 0.5)

        asyncio.run(scenario())

    def test_values_reflects_transition_window(self) -> None:
        """values() 过渡期间返回插值，结束后返回目标值。"""

        async def scenario() -> None:
            await self.runner.set_manual([ParamTarget(name="P", value=0.0)])
            await self.runner.transition_manual(
                [(ParamTarget(name="P", value=10.0), 1.0, ("linear", {}))]
            )
            pending = self.runner._pending["P"]
            pending.start_t = time.monotonic() - 0.25
            self.assertAlmostEqual(self.runner.values()["P"], 2.5, places=1)
            pending.start_t = time.monotonic() - 1.0
            self.assertAlmostEqual(self.runner.values()["P"], 10.0, places=1)
            self.assertNotIn("P", self.runner._pending)
            await self.runner.stop()

        asyncio.run(scenario())

    def test_script_mark_state(self) -> None:
        """mark_script/clear_script 状态合成与 type 键。"""

        async def scenario() -> None:
            self.runner.mark_script("s1")
            st = self.runner.status()
            self.assertEqual(st["state"], "running")
            self.assertEqual(st["action"], {"type": "script", "id": "s1"})
            self.runner.clear_script()
            st = self.runner.status()
            self.assertEqual(st["state"], "idle")
            self.assertIsNone(st["action"])
            await self.runner.stop()

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()