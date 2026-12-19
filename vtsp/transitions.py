"""参数过渡器注册表。

过渡器把关键帧段内插值比例 r（0→1）整形为过渡后的比例，用于关键帧之间的平滑过渡（与 VTS 内部平滑互相配合）。
内置过渡器由内置插件 transitions 注册（跟随程序生命周期）；扩展过渡器由注册方自行校验维护参数。
"""

from typing import Any, Callable

from .logging_util import get_logger

type TransitionFn = Callable[[float, dict[str, Any]], float]


class TransitionRegistry:
    """过渡器注册表。"""

    def __init__(self) -> None:
        self._transitions: dict[str, TransitionFn] = {}

    def register(self, name: str, fn: TransitionFn) -> None:
        """注册过渡器（同名覆盖并告警）。"""
        get_logger().debug("注册过渡器: %s", name)
        if name in self._transitions:
            get_logger().warning("过渡器已存在，覆盖: %s", name)
        self._transitions[name] = fn

    def unregister(self, name: str) -> None:
        """注销过渡器。"""
        get_logger().debug("注销过渡器: %s", name)
        self._transitions.pop(name, None)

    def apply(
        self, name: str, ratio: float, config: dict[str, Any] | None = None
    ) -> float:
        """应用过渡器。

        name: 过渡器类型名

        ratio: 插值比例（0 到 1）

        config: 过渡器参数
        """
        fn = self._transitions.get(name)
        if fn is None:
            get_logger().warning("未知过渡器，回退 linear: %s", name)
            return ratio
        return float(fn(ratio, config or {}))

    def has(self, name: str) -> bool:
        """过渡器是否存在。"""
        return name in self._transitions

    def names(self) -> list[str]:
        """已注册过渡器名列表。"""
        return sorted(self._transitions)
