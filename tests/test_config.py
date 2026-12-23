"""配置模块测试。"""

import json
import os
import tempfile
import unittest
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from vtsp.config import Config, McpConfig, VtsConfig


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
def _temp_file(prefix: str) -> Iterator[Path]:
    """测试临时文件路径。"""
    with tempfile.NamedTemporaryFile(
        prefix=f"{prefix}_", suffix=".json", delete=False, dir=_temp_root()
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


class ConfigTest(unittest.TestCase):
    """Config 读写与默认值。"""

    def test_defaults(self) -> None:
        """默认配置各字段。"""
        cfg = Config()
        self.assertEqual(cfg.vts.host, "localhost")
        self.assertEqual(cfg.vts.port, 8001)
        self.assertEqual(cfg.mcp.host, "127.0.0.1")
        self.assertEqual(cfg.mcp.port, 0)
        self.assertFalse(cfg.force_subprocess)
        self.assertTrue(cfg.allow_request_shutdown)

    def test_save_load_roundtrip(self) -> None:
        """保存后加载还原全部字段。"""
        with _temp_file("config") as path:
            cfg = Config()
            cfg.token = "abc"
            cfg.vts.host = "127.0.0.1"
            cfg.vts.port = 9000
            cfg.mcp.port = 8765
            cfg.actions = ["a.json", "b.json"]
            cfg.force_subprocess = True
            cfg.save(path)
            loaded = Config.load(path)
            self.assertEqual(loaded.token, "abc")
            self.assertEqual(loaded.vts.host, "127.0.0.1")
            self.assertEqual(loaded.vts.port, 9000)
            self.assertEqual(loaded.mcp.port, 8765)
            self.assertEqual(loaded.actions, ["a.json", "b.json"])
            self.assertTrue(loaded.force_subprocess)

    def test_load_missing_creates(self) -> None:
        """文件不存在时新建默认配置。"""
        with _temp_file("config") as path:
            cfg = Config.load(path)
            self.assertTrue(path.exists())
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["ui"], "log")
            self.assertEqual(cfg.mcp.port, 0)

    def test_from_dict_unknown_keys_ignored(self) -> None:
        """未知键忽略、已知键覆盖。"""
        cfg = Config.from_dict({"unknown": 1, "vts": {"host": "h"}})
        self.assertEqual(cfg.vts.host, "h")
        self.assertEqual(cfg.mcp.port, 0)

    def test_load_bad_json(self) -> None:
        """损坏配置抛 ValueError。"""
        with _temp_file("config") as path:
            path.write_text("{bad", encoding="utf-8")
            with self.assertRaises(ValueError):
                Config.load(path)

    def test_to_dict_contains_force_subprocess(self) -> None:
        """to_dict 包含 force_subprocess 键。"""
        data = Config().to_dict()
        self.assertIn("force_subprocess", data)

    def test_to_dict_contains_allow_request_shutdown(self) -> None:
        """to_dict 包含 allow_request_shutdown 键。"""
        data = Config().to_dict()
        self.assertIn("allow_request_shutdown", data)
        self.assertTrue(data["allow_request_shutdown"])

    def test_allow_request_shutdown_from_dict(self) -> None:
        """from_dict 解析布尔值；缺键/非布尔用默认 True（旧配置升级）。"""
        self.assertFalse(
            Config.from_dict({"allow_request_shutdown": False}).allow_request_shutdown
        )
        self.assertTrue(Config.from_dict({"allow_request_shutdown": 1}).allow_request_shutdown)
        self.assertTrue(Config.from_dict({}).allow_request_shutdown)

    def test_to_dict_log_after_interpreters(self) -> None:
        """to_dict 中 log 字段位于 interpreters 之后。"""
        keys = list(Config().to_dict())
        self.assertLess(keys.index("interpreters"), keys.index("log"))

    def test_overlay_persist_view(self) -> None:
        """overlay 生成运行视图且持久基线指向原对象。"""
        base = Config()
        view = base.overlay({"vts": VtsConfig(host="h", port=9000), "ui": "tk"})
        self.assertEqual(view.vts.host, "h")
        self.assertEqual(view.ui, "tk")
        self.assertEqual(base.vts.host, "localhost")
        self.assertEqual(base.ui, "log")
        self.assertIs(view.persist(), base)
        self.assertIs(base.persist(), base)

    def test_save_ignores_cli_overrides(self) -> None:
        """新建文件场景：运行视图保存不把 CLI 覆盖写入文件。"""
        with _temp_file("config") as path:
            base = Config.load(path)
            view = base.overlay(
                {
                    "vts": VtsConfig(host="localhost", port=9000),
                    "mcp": McpConfig(host="127.0.0.1", port=8123),
                }
            )
            view.persist().token = "abc"
            view.persist().save(path)
            loaded = Config.load(path)
            self.assertEqual(loaded.token, "abc")
            self.assertEqual(loaded.vts.port, 8001)
            self.assertEqual(loaded.mcp.port, 0)

    def test_save_keeps_existing_file_values(self) -> None:
        """已有文件场景：CLI 覆盖不覆盖文件原值。"""
        with _temp_file("config") as path:
            path.write_text(
                json.dumps({"vts": {"host": "localhost", "port": 8001}}),
                encoding="utf-8",
            )
            base = Config.load(path)
            view = base.overlay({"vts": VtsConfig(host="127.0.0.1", port=9000)})
            view.persist().token = "xyz"
            view.persist().save(path)
            loaded = Config.load(path)
            self.assertEqual(loaded.token, "xyz")
            self.assertEqual(loaded.vts.host, "localhost")
            self.assertEqual(loaded.vts.port, 8001)


if __name__ == "__main__":
    unittest.main()
