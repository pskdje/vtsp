"""统一日志记录器。

整个程序共用一个 logging.Logger 实例（get_logger 单例）。
控制台与文件两种输出格式不同；UI 可经 add_handler 挂接自定义 handler。
"""

import logging
import sys
from logging import FileHandler, Formatter, Handler, StreamHandler

from .terminal import (
    BOLD,
    CYAN,
    FG_BRIGHT_BLACK,
    FG_BRIGHT_BLUE,
    GREEN,
    RED,
    RESET,
    YELLOW,
    supports_color,
)

_logger: logging.Logger | None = None
"""模块级缓存的统一日志器实例。"""

_CONSOLE_FORMAT: str = "%(asctime)s.%(msecs)03d [%(levelname)s]: %(message)s"
"""控制台输出格式：时间(毫秒)+[级别]: 内容。"""

_FILE_FORMAT: str = (
    '%(asctime)s [%(levelname)s] {pid:%(process)d} '
    '"%(module)s.%(funcName)s:%(lineno)d": %(message)s'
)
"""文件输出格式：时间+级别+pid+模块.函数:行号+消息（异常时附堆栈）。"""

_LEVEL_COLORS: dict[int, str] = {
    logging.DEBUG: CYAN,
    logging.INFO: GREEN,
    logging.WARNING: YELLOW,
    logging.ERROR: RED,
    logging.CRITICAL: BOLD + RED,
}
"""日志等级 → ANSI 颜色。"""


class _ColorFormatter(Formatter):
    """控制台彩色格式器（时间亮蓝、级别按等级着色、内容亮黑，各段后重置）。"""

    def format(self, record: logging.LogRecord) -> str:
        asctime = self.formatTime(record, self.datefmt)
        time_part, level_part, message_part = colorize_log_parts(
            record, f"{asctime}.{int(record.msecs):03d}", record.getMessage()
        )
        return f"{time_part} [{level_part}]: {message_part}"


def colorize_log_parts(
    record: logging.LogRecord, asctime: str, message: str
) -> tuple[str, str, str]:
    """按统一日志配色返回 (时间, 级别, 内容) 三段着色文本（各段已含重置）。

    时间: 亮蓝；级别: 按等级着色；内容: 亮黑。控制台与 GUI 日志区共用。

    record: 日志记录（级别名与等级号）

    asctime: 时间文本

    message: 消息文本
    """
    level_color = _LEVEL_COLORS.get(record.levelno)
    level = (
        f"{level_color}{record.levelname}{RESET}" if level_color else record.levelname
    )
    return (
        f"{FG_BRIGHT_BLUE}{asctime}{RESET}",
        level,
        f"{FG_BRIGHT_BLACK}{message}{RESET}",
    )


def get_logger() -> logging.Logger:
    """获取统一日志器（全程序单例）。"""
    global _logger
    if _logger is None:
        _logger = logging.getLogger("vtsp")
        _logger.setLevel(logging.DEBUG)
        _logger.propagate = False
    return _logger


def setup(
    ui_level: str = "info",
    file_path: str | None = None,
    console: bool = True,
) -> logging.Logger:
    """配置统一日志器的控制台与文件输出。

    ui_level: 控制台输出等级（debug/info/warning/error）

    file_path: 日志文件路径，None 表示不写文件

    console: 是否挂接控制台输出（纯日志界面才挂接）
    """
    logger = get_logger()
    logger.handlers.clear()
    if console:
        console_handler = StreamHandler(sys.stderr)
        if supports_color(sys.stderr):
            console_handler.setFormatter(
                _ColorFormatter(_CONSOLE_FORMAT, "%H:%M:%S")
            )
        else:
            console_handler.setFormatter(Formatter(_CONSOLE_FORMAT, "%H:%M:%S"))
        console_handler.setLevel(_level(ui_level))
        logger.addHandler(console_handler)
    if file_path:
        file_handler = FileHandler(file_path, encoding="utf-8")
        file_handler.setFormatter(Formatter(_FILE_FORMAT, "%Y-%m-%d %H:%M:%S"))
        file_handler.setLevel(logging.DEBUG)
        logger.addHandler(file_handler)
    return logger


def add_handler(handler: Handler, level: int | None = None) -> None:
    """挂接自定义 handler（供 UI 日志区使用）。

    handler: 已配置的 Handler 实例

    level: 该 handler 的过滤等级，None 使用 DEBUG
    """
    if level is not None:
        handler.setLevel(level)
    get_logger().addHandler(handler)


def remove_handler(handler: Handler) -> None:
    """移除自定义 handler。"""
    get_logger().removeHandler(handler)


def _level(name: str) -> int:
    """把等级名转为 logging 等级整数。"""
    level = getattr(logging, name.upper(), None)
    if isinstance(level, int):
        return level
    raise ValueError(f"未知日志等级: {name}")
