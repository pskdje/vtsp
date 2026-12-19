"""生成器测试（含内置 random_gen 插件）。"""

import asyncio
import unittest

from vtsp.generators import GeneratorRegistry
from vtsp.plugins.random_gen import GENERATOR_NAMES, RandomGenPlugin


class _FakeCtx:
    """内置插件所需的假上下文（生成器 + 扩展注册）。"""

    def __init__(self) -> None:
        self.generators = GeneratorRegistry()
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


class GeneratorsTest(unittest.TestCase):
    """生成器注册表与内置随机生成器。"""

    def test_register_sample_unknown(self) -> None:
        """注册/采样/注销/未知生成器报错。"""
        registry = GeneratorRegistry()
        registry.register("const", lambda config: config["v"])
        self.assertEqual(registry.sample("const", {"v": 3.0}), 3.0)
        self.assertIn("const", registry.names())
        registry.unregister("const")
        self.assertNotIn("const", registry.names())
        with self.assertRaises(ValueError):
            registry.sample("const", {})

    def test_builtin_random_gen(self) -> None:
        """内置插件四种生成器范围与卸载清理。"""
        ctx = _FakeCtx()
        plugin = RandomGenPlugin()
        asyncio.run(plugin.load(ctx))
        self.assertEqual(set(ctx.generators.names()), set(GENERATOR_NAMES))
        self.assertIn("random_gen:generators", ctx.keys)

        uniform = ctx.generators.sample("uniform", {"min": 1.0, "max": 5.0})
        self.assertGreaterEqual(uniform, 1.0)
        self.assertLessEqual(uniform, 5.0)

        binary = ctx.generators.sample("binary", {"min": -1.0, "max": 1.0})
        self.assertIn(binary, (-1.0, 1.0))

        normal = ctx.generators.sample(
            "normal", {"mean": 0.0, "std": 1.0, "min": -2.0, "max": 2.0}
        )
        self.assertGreaterEqual(normal, -2.0)
        self.assertLessEqual(normal, 2.0)

        triangular = ctx.generators.sample(
            "triangular", {"min": 0.0, "max": 10.0, "mode": 5.0}
        )
        self.assertGreaterEqual(triangular, 0.0)
        self.assertLessEqual(triangular, 10.0)

        asyncio.run(plugin.unload())
        self.assertEqual(ctx.generators.names(), [])
        self.assertNotIn("random_gen:generators", ctx.keys)


if __name__ == "__main__":
    unittest.main()