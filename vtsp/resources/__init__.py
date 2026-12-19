"""包内资源读取。

用 importlib.resources 函数式 API 读取包内 JSON 资源，缺失/损坏时返回 None 并记录告警。
"""

import importlib.resources
import json
from typing import Any

from ..logging_util import get_logger

_PACKAGE: str = "vtsp.resources"
"""包内资源所在子包名。"""


def read_json(name: str) -> dict[str, Any] | None:
    """读取包内 JSON 资源并解析为字典。

    name: 资源文件名（如 parameters.json）

    返回解析结果；缺失/损坏返回 None（调用方自行处理）。
    """
    logger = get_logger()
    try:
        data = importlib.resources.read_text(_PACKAGE, name, encoding="utf-8")
    except (FileNotFoundError, OSError) as exc:
        logger.warning("包内资源缺失: %s (%s)", name, exc)
        return None
    try:
        obj = json.loads(data)
    except json.JSONDecodeError as exc:
        logger.warning("包内资源解析失败: %s (%s)", name, exc)
        return None
    if not isinstance(obj, dict):
        logger.warning("包内资源格式错误（应为对象）: %s", name)
        return None
    return obj
