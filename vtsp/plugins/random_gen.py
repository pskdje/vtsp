"""内置随机参数生成器插件。

提供 uniform/triangular/binary/normal 四种生成器（仅用标准库 random），
参数定义对齐 actions.schema.json。内置插件跟随程序生命周期。
"""

import random
from typing import Any

from .. import __version__
from . import PluginBase
from ..context import Context

GENERATOR_NAMES: tuple[str, ...] = ("uniform", "triangular", "binary", "normal")
"""内置生成器名列表。"""


class RandomGenPlugin(PluginBase):
    """随机参数生成器内置插件。"""

    name: str = "random_gen"
    version: str = __version__
    description: str = "内置随机参数生成器（uniform/triangular/binary/normal）"

    async def load(self, ctx: Context) -> None:
        """注册四种生成器。

        ctx: 完整上下文环境
        """
        self._ctx = ctx
        registry = ctx.generators
        registry.register("uniform", _uniform)
        registry.register("triangular", _triangular)
        registry.register("binary", _binary)
        registry.register("normal", _normal)
        ctx.register_extension("random_gen:generators", list(GENERATOR_NAMES))

    async def unload(self) -> None:
        """注销四种生成器并清理扩展注册。"""
        registry = self._ctx.generators
        for name in GENERATOR_NAMES:
            registry.unregister(name)
        self._ctx.unregister_extension("random_gen:generators")


def _uniform(config: dict[str, Any]) -> float:
    """完全随机：在 [min, max] 内均匀取值。"""
    return random.uniform(config["min"], config["max"])


def _triangular(config: dict[str, Any]) -> float:
    """加权随机（三角分布）：取值偏向 mode，mode 缺省 (min+max)/2。"""
    low = config["min"]
    high = config["max"]
    mode = config.get("mode", (low + high) / 2)
    return random.triangular(low, high, mode)


def _binary(config: dict[str, Any]) -> float:
    """随机开关：随机取 min 或 max。"""
    return random.choice([config["min"], config["max"]])


def _normal(config: dict[str, Any]) -> float:
    """随机正态分布：mean 为中心、std 为标准差，min/max 可选截断。"""
    value = random.gauss(config["mean"], config["std"])
    low = config.get("min")
    high = config.get("max")
    if low is not None:
        value = max(value, low)
    if high is not None:
        value = min(value, high)
    return value
