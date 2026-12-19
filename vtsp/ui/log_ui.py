"""纯日志界面。

时间+级别+内容输出。
"""

from ..logging_util import get_logger
from .base import UI


class LogUI(UI):
    """纯日志输出界面（无额外界面元素）。"""

    def start(self) -> None:
        """记录启动日志。"""
        get_logger().info("界面模式: log")

    def stop(self) -> None:
        """记录停止日志。"""
        get_logger().info("界面已停止")
