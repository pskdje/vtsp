"""内置参数过渡器插件。

提供 linear/ease_in/ease_out/ease_in_out/sine/bezier 六种过渡器
（仅用标准库 math），参数定义对齐 actions.schema.json。
内置插件跟随程序生命周期。
"""

import math
from typing import Any

from .. import __version__
from . import PluginBase
from ..context import Context

TRANSITION_NAMES: tuple[str, ...] = (
    "linear",
    "ease_in",
    "ease_out",
    "ease_in_out",
    "sine",
    "bezier",
)
"""内置过渡器名列表。"""


class TransitionsPlugin(PluginBase):
    """参数过渡器内置插件。"""

    name: str = "transitions"
    version: str = __version__
    description: str = "内置参数过渡器（linear/ease_in/ease_out/ease_in_out/sine/bezier）"

    async def load(self, ctx: Context) -> None:
        """注册六种过渡器。

        ctx: 完整上下文环境
        """
        self._ctx = ctx
        registry = ctx.transitions
        registry.register("linear", _linear)
        registry.register("ease_in", _ease_in)
        registry.register("ease_out", _ease_out)
        registry.register("ease_in_out", _ease_in_out)
        registry.register("sine", _sine)
        registry.register("bezier", _bezier)
        ctx.register_extension("transitions:registry", list(TRANSITION_NAMES))

    async def unload(self) -> None:
        """注销六种过渡器并清理扩展注册。"""
        registry = self._ctx.transitions
        for name in TRANSITION_NAMES:
            registry.unregister(name)
        self._ctx.unregister_extension("transitions:registry")


def _linear(ratio: float, config: dict[str, Any]) -> float:
    """线性过渡：y = r，匀速。"""
    return ratio


def _ease_in(ratio: float, config: dict[str, Any]) -> float:
    """慢进快出：y = r^p（p 取 power 首元素，缺省 2），开始慢、结尾快。"""
    power = config.get("power") or [2.0]
    return ratio ** power[0]


def _ease_out(ratio: float, config: dict[str, Any]) -> float:
    """快进慢出：y = 1-(1-r)^p（p 取 power 首元素，缺省 2），开始快、结尾慢。"""
    power = config.get("power") or [2.0]
    return 1 - (1 - ratio) ** power[0]


def _ease_in_out(ratio: float, config: dict[str, Any]) -> float:
    """两头慢中间快：r<0.5 ? ½(2r)^p1 : 1-½(2-2r)^p2（p1、p2 取 power 第 1、2 元素，缺省 2）。"""
    power = config.get("power") or [2.0]
    p1 = power[0]
    p2 = power[1] if len(power) > 1 else p1
    if ratio < 0.5:
        return 0.5 * (2 * ratio) ** p1
    return 1 - 0.5 * (2 - 2 * ratio) ** p2


def _sine(ratio: float, config: dict[str, Any]) -> float:
    """三角函数过渡：y = (1-cos(πr))/2，正弦缓入缓出。"""
    return (1 - math.cos(math.pi * ratio)) / 2


def _bezier(ratio: float, config: dict[str, Any]) -> float:
    """贝塞尔曲线过渡：三次贝塞尔，P0=(0,0)、P3=(1,1)，控制点 points。

    对 t 二分求解 Bx(t)=ratio 后取 By(t)。
    """
    (x1, y1), (x2, y2) = config["points"]
    x1 = min(1.0, max(0.0, x1))
    x2 = min(1.0, max(0.0, x2))
    lo, hi = 0.0, 1.0
    for _ in range(32):
        t = (lo + hi) / 2
        bx = 3 * (1 - t) ** 2 * t * x1 + 3 * (1 - t) * t**2 * x2 + t**3
        if bx < ratio:
            lo = t
        else:
            hi = t
    t = (lo + hi) / 2
    return 3 * (1 - t) ** 2 * t * y1 + 3 * (1 - t) * t**2 * y2 + t**3
