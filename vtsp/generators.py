"""参数生成器注册表。

生成器把配置字典采样为数值。内置生成器由内置插件 random_gen 注册（跟随程序生命周期）；扩展生成器由注册方自行校验维护参数。
"""

from typing import Any, Callable

from .logging_util import get_logger

type GeneratorFn = Callable[[dict[str, Any]], float]


class GeneratorRegistry:
    """生成器注册表。"""

    def __init__(self) -> None:
        self._generators: dict[str, GeneratorFn] = {}

    def register(self, name: str, fn: GeneratorFn) -> None:
        """注册生成器（同名覆盖并告警）。"""
        get_logger().debug("注册生成器: %s", name)
        if name in self._generators:
            get_logger().warning("生成器已存在，覆盖: %s", name)
        self._generators[name] = fn

    def unregister(self, name: str) -> None:
        """注销生成器。"""
        get_logger().debug("注销生成器: %s", name)
        self._generators.pop(name, None)

    def sample(self, name: str, config: dict[str, Any]) -> float:
        """采样生成器。

        name: 生成器类型名

        config: 生成器参数（min/max/mode/mean/std 等）
        """
        fn = self._generators.get(name)
        if fn is None:
            raise ValueError(f"未知生成器: {name}")
        return float(fn(config))

    def names(self) -> list[str]:
        """已注册生成器名列表。"""
        return sorted(self._generators)
