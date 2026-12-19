"""终端颜色支持检测与 ANSI 颜色常量。

Windows 控制台需启用 VT 模式；非 TTY、NO_COLOR 或 TERM=dumb时判定不支持颜色。日志显示与终端 GUI 共用本模块。常量按代码升序排列。
"""

import os
import sys
from typing import TextIO

CLEAR: str = "\x1b[2J\x1b[H"
"""清屏并回到左上角。"""

RESET: str = "\x1b[0m"
"""样式重置。"""

BOLD: str = "\x1b[1m"
"""粗体。"""

FAINT: str = "\x1b[2m"
"""弱化（低亮度）。"""

ITALIC: str = "\x1b[3m"
"""斜体。"""

UNDERLINE: str = "\x1b[4m"
"""下划线。"""

BLINK: str = "\x1b[5m"
"""闪烁。"""

DOUBLE_UNDERLINE: str = "\x1b[21m"
"""双下划线。"""

NORMAL_INTENSITY: str = "\x1b[22m"
"""恢复正常强度。"""

ITALIC_OFF: str = "\x1b[23m"
"""关闭斜体。"""

UNDERLINE_OFF: str = "\x1b[24m"
"""关闭下划线。"""

BLINK_OFF: str = "\x1b[25m"
"""关闭闪烁。"""

FG_BLACK: str = "\x1b[30m"
"""黑色（前景）。"""

FG_RED: str = "\x1b[31m"
"""红色（前景）。"""

RED: str = FG_RED
"""红色。"""

FG_GREEN: str = "\x1b[32m"
"""绿色（前景）。"""

GREEN: str = FG_GREEN
"""绿色。"""

FG_YELLOW: str = "\x1b[33m"
"""黄色（前景）。"""

YELLOW: str = FG_YELLOW
"""黄色。"""

FG_BLUE: str = "\x1b[34m"
"""蓝色（前景）。"""

FG_MAGENTA: str = "\x1b[35m"
"""品红（前景）。"""

FG_CYAN: str = "\x1b[36m"
"""青色（前景）。"""

CYAN: str = FG_CYAN
"""青色。"""

FG_WHITE: str = "\x1b[37m"
"""白色（前景）。"""

FG_DEFAULT: str = "\x1b[39m"
"""默认前景色。"""

BG_BLACK: str = "\x1b[40m"
"""黑色（背景）。"""

BG_RED: str = "\x1b[41m"
"""红色（背景）。"""

BG_GREEN: str = "\x1b[42m"
"""绿色（背景）。"""

BG_YELLOW: str = "\x1b[43m"
"""黄色（背景）。"""

BG_BLUE: str = "\x1b[44m"
"""蓝色（背景）。"""

BG_MAGENTA: str = "\x1b[45m"
"""品红（背景）。"""

BG_CYAN: str = "\x1b[46m"
"""青色（背景）。"""

BG_WHITE: str = "\x1b[47m"
"""白色（背景）。"""

BG_DEFAULT: str = "\x1b[49m"
"""默认背景色。"""

FG_BRIGHT_BLACK: str = "\x1b[90m"
"""亮黑（前景）。"""

FG_BRIGHT_RED: str = "\x1b[91m"
"""亮红（前景）。"""

FG_BRIGHT_GREEN: str = "\x1b[92m"
"""亮绿（前景）。"""

FG_BRIGHT_YELLOW: str = "\x1b[93m"
"""亮黄（前景）。"""

FG_BRIGHT_BLUE: str = "\x1b[94m"
"""亮蓝（前景）。"""

FG_BRIGHT_MAGENTA: str = "\x1b[95m"
"""亮品红（前景）。"""

FG_BRIGHT_CYAN: str = "\x1b[96m"
"""亮青（前景）。"""

FG_BRIGHT_WHITE: str = "\x1b[97m"
"""亮白（前景）。"""

BG_BRIGHT_BLACK: str = "\x1b[100m"
"""亮黑（背景）。"""

BG_BRIGHT_RED: str = "\x1b[101m"
"""亮红（背景）。"""

BG_BRIGHT_GREEN: str = "\x1b[102m"
"""亮绿（背景）。"""

BG_BRIGHT_YELLOW: str = "\x1b[103m"
"""亮黄（背景）。"""

BG_BRIGHT_BLUE: str = "\x1b[104m"
"""亮蓝（背景）。"""

BG_BRIGHT_MAGENTA: str = "\x1b[105m"
"""亮品红（背景）。"""

BG_BRIGHT_CYAN: str = "\x1b[106m"
"""亮青（背景）。"""

BG_BRIGHT_WHITE: str = "\x1b[107m"
"""亮白（背景）。"""


def fg256(code: int) -> str:
    """生成 256 色前景转义序列。"""
    return f"\x1b[38;5;{code}m"


def bg256(code: int) -> str:
    """生成 256 色背景转义序列。"""
    return f"\x1b[48;5;{code}m"


def is_terminal(stream: TextIO) -> bool:
    """判断流是否终端（无 isatty 或异常按否处理）。"""
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError):
        return False


def enable_vt() -> bool:
    """启用 Windows 控制台 ANSI 转义支持，返回是否成功。

    非 Windows 恒为成功；Windows 对 stdout/stderr 均尝试启用。
    """
    if os.name != "nt":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        ok = False
        for handle_id in (-11, -12):
            handle = kernel32.GetStdHandle(handle_id)
            mode = ctypes.c_uint32()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
                ok = True
        return ok
    except Exception:
        return False


def supports_color(stream: TextIO | None = None) -> bool:
    """检测流所在终端是否支持 ANSI 颜色。

    stream: 输出流，缺省 sys.stdout
    """
    if stream is None:
        stream = sys.stdout
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    if not is_terminal(stream):
        return False
    return enable_vt()
