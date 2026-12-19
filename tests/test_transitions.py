"""参数过渡器测试（含内置 transitions 插件）。"""

import asyncio
import unittest

from vtsp.plugins.transitions import TRANSITION_NAMES, TransitionsPlugin
from vtsp.transitions import TransitionRegistry


class _FakeCtx:
    """内置插件所需的假上下文（过渡器 + 扩展注册）。"""

    def __init__(self) -> None:
        self.transitions = TransitionRegistry()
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


class RegistryTest(unittest.TestCase):
    """过渡器注册表基础行为。"""

    def test_unknown_falls_back_linear(self) -> None:
        """未知过渡器告警回退 linear（原比例）。"""
        registry = TransitionRegistry()
        self.assertEqual(registry.apply("no_such", 0.3), 0.3)
        self.assertEqual(registry.names(), [])

    def test_register_apply_unregister(self) -> None:
        """注册后生效，注销后回退 linear。"""
        registry = TransitionRegistry()
        registry.register("double", lambda r, c: min(1.0, r * 2))
        self.assertEqual(registry.apply("double", 0.3), 0.6)
        registry.unregister("double")
        self.assertEqual(registry.apply("double", 0.3), 0.3)
        self.assertEqual(registry.names(), [])

    def test_exception_propagates(self) -> None:
        """过渡器异常不吞（由调用方决定回退）。"""
        registry = TransitionRegistry()
        registry.register("boom", lambda r, c: 1 / 0)
        with self.assertRaises(ZeroDivisionError):
            registry.apply("boom", 0.5)

    def test_has(self) -> None:
        """has 检查过渡器是否存在。"""
        registry = TransitionRegistry()
        self.assertFalse(registry.has("linear"))
        registry.register("double", lambda r, c: min(1.0, r * 2))
        self.assertTrue(registry.has("double"))
        registry.unregister("double")
        self.assertFalse(registry.has("double"))


class BuiltinTransitionsTest(unittest.TestCase):
    """内置插件与六种过渡器曲线。"""

    def _ctx(self) -> _FakeCtx:
        """含内置过渡器的假上下文。"""
        ctx = _FakeCtx()
        plugin = TransitionsPlugin()
        asyncio.run(plugin.load(ctx))
        return ctx

    def test_plugin_load_unload(self) -> None:
        """内置插件注册六种过渡器并清理扩展。"""
        ctx = _FakeCtx()
        plugin = TransitionsPlugin()
        asyncio.run(plugin.load(ctx))
        self.assertEqual(set(ctx.transitions.names()), set(TRANSITION_NAMES))
        self.assertEqual(ctx.keys, ["transitions:registry"])
        asyncio.run(plugin.unload())
        self.assertEqual(ctx.transitions.names(), [])
        self.assertEqual(ctx.keys, [])

    def test_endpoints(self) -> None:
        """各内置过渡器在 0→0、1→1。"""
        registry = self._ctx().transitions
        for name in TRANSITION_NAMES:
            config = {"points": [[0.42, 0], [1, 1]]} if name == "bezier" else {}
            self.assertAlmostEqual(registry.apply(name, 0.0, config), 0.0)
            self.assertAlmostEqual(registry.apply(name, 1.0, config), 1.0)

    def test_linear_identity(self) -> None:
        """线性过渡原比例返回。"""
        registry = self._ctx().transitions
        self.assertEqual(registry.apply("linear", 0.3), 0.3)

    def test_ease_in_midpoint_less_than_linear(self) -> None:
        """慢进快出中点小于线性中点。"""
        registry = self._ctx().transitions
        self.assertLess(registry.apply("ease_in", 0.5), 0.5)

    def test_ease_out_midpoint_greater_than_linear(self) -> None:
        """快进慢出中点大于线性中点。"""
        registry = self._ctx().transitions
        self.assertGreater(registry.apply("ease_out", 0.5), 0.5)

    def test_ease_in_out_symmetric(self) -> None:
        """两头慢中间快缺省对称。"""
        registry = self._ctx().transitions
        self.assertAlmostEqual(
            registry.apply("ease_in_out", 0.2), 1 - registry.apply("ease_in_out", 0.8)
        )

    def test_ease_in_out_asymmetric_power(self) -> None:
        """power 第 1、2 元素分别作用于前后半。"""
        registry = self._ctx().transitions
        self.assertAlmostEqual(
            registry.apply("ease_in_out", 0.25, {"power": [2.0, 4.0]}), 0.125
        )
        self.assertAlmostEqual(
            registry.apply("ease_in_out", 0.75, {"power": [2.0, 4.0]}), 0.96875
        )

    def test_sine_midpoint(self) -> None:
        """三角函数过渡中点为 0.5。"""
        registry = self._ctx().transitions
        self.assertAlmostEqual(registry.apply("sine", 0.5), 0.5)

    def test_bezier_control_points(self) -> None:
        """贝塞尔控制点生效（接近 ease_in 与 ease_out）。"""
        registry = self._ctx().transitions
        self.assertLess(
            registry.apply("bezier", 0.5, {"points": [[0.42, 0], [1, 1]]}), 0.5
        )
        self.assertGreater(
            registry.apply("bezier", 0.5, {"points": [[0, 0], [0.58, 1]]}), 0.5
        )

    def test_bezier_missing_points_raises(self) -> None:
        """缺 points 抛 KeyError（由行动 prepare 捕获回退 linear）。"""
        registry = self._ctx().transitions
        with self.assertRaises(KeyError):
            registry.apply("bezier", 0.5)


if __name__ == "__main__":
    unittest.main()
