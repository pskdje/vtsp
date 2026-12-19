"""线程安全状态视图。

共享可变状态只在事件循环内修改；GUI 线程与 MCP 服务端经本视图
锁保护地读取状态快照。
"""

from threading import Lock
from typing import Any


class StatusView:
    """锁保护的状态容器。

    状态写入均在事件循环内进行（update/set），读取可来自任意线程
    （snapshot/get），读写均加锁。
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._data: dict[str, Any] = {}

    def update(self, **changes: Any) -> None:
        """合并更新多个状态字段。"""
        with self._lock:
            self._data.update(changes)

    def set(self, key: str, value: Any) -> None:
        """设置单个状态字段。"""
        with self._lock:
            self._data[key] = value

    def get(self, key: str, default: Any = None) -> Any:
        """读取单个状态字段。"""
        with self._lock:
            return self._data.get(key, default)

    def snapshot(self) -> dict[str, Any]:
        """返回状态字典副本。"""
        with self._lock:
            return dict(self._data)
