"""日志装配测试。"""

import logging
import os
import sys
import tempfile
import unittest
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from logging import FileHandler, LogRecord, StreamHandler
from pathlib import Path

from vtsp.logging_util import colorize_log_parts, get_logger, setup
from vtsp.terminal import FG_BRIGHT_BLACK, FG_BRIGHT_BLUE, RESET


def _writable(root: Path) -> bool:
    """目录根下能否写删文件（不创建子目录）。"""
    try:
        probe = root / f"_vtsp_probe_{uuid.uuid4().hex}.tmp"
        probe.write_text("x", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _temp_root() -> Path:
    """宿主临时目录（优先 TEMP/TMP，其次 tempfile 解析，取可写者）。"""
    for name in ("TEMP", "TMP"):
        value = os.environ.get(name)
        if value and _writable(Path(value)):
            return Path(value)
    root = Path(tempfile.gettempdir())
    return root if _writable(root) else Path.cwd()


@contextmanager
def _temp_file(prefix: str, suffix: str = ".log") -> Iterator[Path]:
    """测试临时文件路径。"""
    with tempfile.NamedTemporaryFile(
        prefix=f"{prefix}_", suffix=suffix, delete=False, dir=_temp_root()
    ) as f:
        path = Path(f.name)
    path.unlink(missing_ok=True)
    try:
        yield path
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


class SetupTest(unittest.TestCase):
    """setup 的 handler 装配。"""

    def tearDown(self) -> None:
        """清理本测试装配的 handler。"""
        get_logger().handlers.clear()

    def _console_handlers(self) -> list[StreamHandler]:
        """当前挂接在 stderr 的控制台 handler 列表。"""
        return [
            handler
            for handler in get_logger().handlers
            if isinstance(handler, StreamHandler) and handler.stream is sys.stderr
        ]

    def test_console_default(self) -> None:
        """默认挂接控制台输出。"""
        setup("info")
        self.assertEqual(len(self._console_handlers()), 1)

    def test_console_disabled(self) -> None:
        """console=False 不挂接控制台输出。"""
        setup("info", console=False)
        self.assertEqual(self._console_handlers(), [])

    def test_file_kept_without_console(self) -> None:
        """console=False 时文件输出仍装配。"""
        with _temp_file("log_test") as path:
            setup("info", str(path), console=False)
            file_handlers = [
                handler
                for handler in get_logger().handlers
                if isinstance(handler, FileHandler)
            ]
            self.assertEqual(len(file_handlers), 1)
            get_logger().info("测试消息")
            file_handlers[0].close()
            content = path.read_text(encoding="utf-8")
            self.assertIn("测试消息", content)


class ColorPartsTest(unittest.TestCase):
    """统一日志配色（时间亮蓝、级别按等级、内容亮黑，各段重置）。"""

    def _record(self, level: int = logging.INFO) -> LogRecord:
        """构造日志记录。"""
        return LogRecord("vtsp", level, __file__, 1, "消息", None, None)

    def test_parts_colored_and_reset(self) -> None:
        """三段配色：时间亮蓝、内容亮黑，各段含重置。"""
        time_part, level_part, message_part = colorize_log_parts(
            self._record(), "12:00:00", "消息"
        )
        self.assertTrue(time_part.startswith(FG_BRIGHT_BLUE))
        self.assertTrue(time_part.endswith(RESET))
        self.assertIn(RESET, level_part)
        self.assertTrue(message_part.startswith(FG_BRIGHT_BLACK))
        self.assertTrue(message_part.endswith(RESET))

    def test_console_formatter_uses_palette(self) -> None:
        """控制台彩色格式器输出含亮蓝时间与亮黑内容，各段重置一次。"""
        from vtsp.logging_util import _ColorFormatter

        record = self._record()
        out = _ColorFormatter(
            "%(asctime)s.%(msecs)03d [%(levelname)s]: %(message)s", "%H:%M:%S"
        ).format(record)
        self.assertIn(FG_BRIGHT_BLUE, out)
        self.assertIn(FG_BRIGHT_BLACK, out)
        self.assertEqual(out.count(RESET), 3)