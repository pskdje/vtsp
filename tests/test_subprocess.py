"""子进程线协议集成测试（spawn 真实子进程）。

DSH 沙箱禁止 stdio 管道 spawn（受限模式），检测到不可用时跳过；
真实环境（Actions/CI 等）正常执行。
"""

import asyncio
import os
import sys
import tempfile
import unittest
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from vtsp.subprocess.manager import SubprocessManager
from vtsp.subprocess.protocol import (
    MODE_PLUGIN,
    MODE_SCRIPT,
    RpcRegistry,
    register_context_methods,
)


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
def _temp_file(prefix: str, suffix: str = ".py") -> Iterator[Path]:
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


def _subprocess_available() -> bool:
    """探测子进程管道 spawn 是否可用（沙箱受限时返回 False）。"""
    try:
        with _temp_file("sub_probe") as probe:
            probe.write_text(
                "async def run(ctx):\n    return 'probe'\n", encoding="utf-8"
            )

            async def scenario() -> None:
                manager = SubprocessManager()
                proc_id = await manager.spawn(probe, MODE_SCRIPT)
                try:
                    await manager.call(proc_id, "run")
                finally:
                    await manager.terminate(proc_id)

            asyncio.run(scenario())
        return True
    except Exception:
        return False


_HAVE_SUBPROCESS: bool = _subprocess_available()


class _FakeCtx:
    """父进程侧假上下文（记录扩展注册与参数调用）。"""

    def __init__(self) -> None:
        self._extensions: dict[str, object] = {}
        self.snapshot: dict[str, float] = {}
        self.set_calls: list[list[dict[str, object]]] = []
        self.returned_calls: list[list[str]] = []

    def register_extension(self, key: str, obj: object) -> None:
        """注册扩展。"""
        self._extensions[key] = obj

    def unregister_extension(self, key: str) -> bool:
        """注销扩展。"""
        return self._extensions.pop(key, None) is not None

    async def get_live_parameters(self) -> dict[str, float]:
        """实时参数。"""
        return dict(self.snapshot)

    async def get_snapshot_parameters(
        self, names: list[str] | None = None
    ) -> dict[str, float]:
        """快照参数。"""
        if names is None:
            return dict(self.snapshot)
        return {n: self.snapshot[n] for n in names if n in self.snapshot}

    async def set_parameters(self, items: list[dict[str, object]]) -> None:
        """设置参数。"""
        self.set_calls.append(items)

    async def return_parameters(self, names: list[str]) -> None:
        """归还参数。"""
        self.returned_calls.append(names)


@unittest.skipUnless(_HAVE_SUBPROCESS, "当前环境禁止子进程管道 spawn（沙箱受限），跳过")
class SubprocessScriptTest(unittest.TestCase):
    """脚本子进程：握手、run 调用、结果回传。"""

    def test_script_run(self) -> None:
        """脚本子进程 run 返回结果。"""
        ctx = _FakeCtx()
        ctx.snapshot = {"P": 0.0}

        with _temp_file("sub_script") as script:
            script.write_text(
                "async def run(ctx):\n"
                "    snapshot = await ctx.get_snapshot_parameters(['P'])\n"
                "    await ctx.set_parameters([{'name': 'P', 'value': 1.0}])\n"
                "    return {'snapshot': snapshot}\n",
                encoding="utf-8",
            )

            async def scenario() -> None:
                registry = RpcRegistry()
                register_context_methods(registry, ctx)
                manager = SubprocessManager()
                proc_id = await manager.spawn(
                    script, MODE_SCRIPT, registry=registry
                )
                try:
                    result = await manager.call(proc_id, "run")
                    self.assertEqual(
                        result, {"ok": True, "result": {"snapshot": {"P": 0.0}}}
                    )
                    self.assertEqual(
                        ctx.set_calls, [[{"name": "P", "value": 1.0}]]
                    )
                finally:
                    await manager.terminate(proc_id)

            asyncio.run(scenario())

    def test_context_forwarding(self) -> None:
        """脚本经 context/* 调用转发到父进程上下文。"""
        ctx = _FakeCtx()

        with _temp_file("sub_forward") as script:
            script.write_text(
                "async def run(ctx):\n"
                "    await ctx.set_parameters([{'name': 'Q', 'value': 2.0}])\n"
                "    return {'ok': True}\n",
                encoding="utf-8",
            )

            async def scenario() -> None:
                registry = RpcRegistry()
                register_context_methods(registry, ctx)
                manager = SubprocessManager()
                proc_id = await manager.spawn(
                    script, MODE_SCRIPT, registry=registry
                )
                try:
                    result = await manager.call(proc_id, "run")
                    self.assertEqual(result, {"ok": True, "result": {"ok": True}})
                finally:
                    await manager.terminate(proc_id)

            asyncio.run(scenario())


@unittest.skipUnless(_HAVE_SUBPROCESS, "当前环境禁止子进程管道 spawn（沙箱受限），跳过")
class SubprocessPluginTest(unittest.TestCase):
    """插件子进程：握手、load/unload 调用、扩展注册回传。"""

    def test_plugin_load_unload(self) -> None:
        """插件子进程 load/unload 成功，扩展键回传父进程。"""
        ctx = _FakeCtx()

        with _temp_file("sub_plugin") as plugin:
            plugin.write_text(
                "from vtsp.plugins import PluginBase\n"
                "\n"
                "class DemoPlugin(PluginBase):\n"
                "    name = 'sub_demo'\n"
                "    version = '0.0.1'\n"
                "    description = 'd'\n"
                "\n"
                "    async def load(self, ctx):\n"
                "        ctx.register_extension('sub_demo:hello', {'v': 1})\n"
                "\n"
                "    async def unload(self):\n"
                "        return None\n",
                encoding="utf-8",
            )

            async def scenario() -> None:
                registry = RpcRegistry()
                keys: list[str] = []
                register_context_methods(
                    registry, ctx, mode=MODE_PLUGIN, extension_keys=keys
                )
                manager = SubprocessManager()
                proc_id = await manager.spawn(
                    plugin, MODE_PLUGIN, registry=registry
                )
                try:
                    result = await manager.call(proc_id, "load")
                    self.assertEqual(
                        result, {"ok": True, "name": "sub_demo"}
                    )
                    await manager.call(proc_id, "unload")
                finally:
                    await manager.terminate(proc_id)
                self.assertEqual(keys, ["sub_demo:hello"])
                self.assertIn("sub_demo:hello", ctx._extensions)

            asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()