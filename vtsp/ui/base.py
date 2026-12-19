"""UI 抽象基类与日志 handler 桥。"""

from abc import ABC, abstractmethod
from logging import Handler, LogRecord
from typing import Callable


class UI(ABC):
    """界面抽象基类。"""

    @abstractmethod
    def start(self) -> None:
        """启动界面。"""

    @abstractmethod
    def stop(self) -> None:
        """停止界面并清理资源。"""


class LogHandlerBridge(Handler):
    """把统一日志记录转发到 UI 日志区的 handler。

    sink: 接收格式化后日志文本的回调
    """

    def __init__(self, sink: Callable[[str], None]) -> None:
        super().__init__()
        self._sink = sink

    def emit(self, record: LogRecord) -> None:
        """格式化并转发单条日志记录。"""
        try:
            message = self.format(record)
        except Exception:
            return
        self._sink(message)
