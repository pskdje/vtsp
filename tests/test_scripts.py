"""行动编排脚本管理器测试：后台启动、运行查询、停止与完成回调。"""

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vtsp.actions import ActionStore
from vtsp.scripts import ScriptInfo, ScriptManager


class _FakeCtx:
    """假上下文（脚本管理器登记所需的 actions 存储）。"""

    def __init__(self) -> None:
        self.actions = ActionStore()
        self.restored: int = 0

    async def restore_all(self) -> list[str]:
        """记录恢复调用，返回空列表。"""
        self.restored += 1
        return []


def _write_script(body: str) -> str:
    """写临时脚本文件并返回路径。"""
    fd, path = tempfile.mkstemp(prefix="vtsp_script_", suffix=".py")
    os.close(fd)
    Path(path).write_text(body, encoding="utf-8")
    return path


class ScriptManagerStartTest(unittest.TestCase):
    """脚本后台 start/stop/running/stop_all 与完成回调。"""

    def setUp(self) -> None:
        self.ctx = _FakeCtx()
        self.manager = ScriptManager(self.ctx)
        self.done: list[str] = []
        self.manager.set_done_callback(self.done.append)

    def test_start_unregistered_raises(self) -> None:
        """未注册脚本抛 ValueError。"""

        async def scenario() -> None:
            with self.assertRaises(ValueError):
                await self.manager.start("no_such")

        asyncio.run(scenario())

    def test_start_background_and_running(self) -> None:
        """模块脚本后台启动，running 返回 id，完成后清理并触发回调。"""
        path = _write_script(
            "import asyncio\nasync def run(ctx):\n    await asyncio.sleep(0.05)\n"
        )

        async def scenario() -> None:
            script_id = await self.manager.register(path)
            result = await self.manager.start(script_id)
            self.assertEqual(
                result, {"status": "running", "action_id": script_id}
            )
            self.assertEqual(self.manager.running(), script_id)
            await asyncio.sleep(0.1)
            self.assertIsNone(self.manager.running())
            self.assertEqual(self.done, [script_id])

        asyncio.run(scenario())

    def test_start_while_running_raises(self) -> None:
        """已在运行再次 start 抛 ValueError。"""
        path = _write_script(
            "import asyncio\nasync def run(ctx):\n    await asyncio.sleep(0.2)\n"
        )

        async def scenario() -> None:
            script_id = await self.manager.register(path)
            await self.manager.start(script_id)
            with self.assertRaises(ValueError):
                await self.manager.start(script_id)
            await self.manager.stop(script_id)

        asyncio.run(scenario())

    def test_stop_cancels_module_script(self) -> None:
        """stop 取消模块脚本任务并触发完成回调。"""
        path = _write_script(
            "import asyncio\nasync def run(ctx):\n    await asyncio.sleep(10)\n"
        )

        async def scenario() -> None:
            script_id = await self.manager.register(path)
            await self.manager.start(script_id)
            self.assertEqual(self.manager.running(), script_id)
            stopped = await self.manager.stop(script_id)
            self.assertTrue(stopped)
            self.assertIsNone(self.manager.running())
            await asyncio.sleep(0)
            self.assertEqual(self.done, [script_id])

        asyncio.run(scenario())

    def test_stop_not_running_returns_false(self) -> None:
        """未运行脚本 stop 返回 False。"""

        async def scenario() -> None:
            path = _write_script(
                "import asyncio\nasync def run(ctx):\n    await asyncio.sleep(0.01)\n"
            )
            script_id = await self.manager.register(path)
            self.assertFalse(await self.manager.stop(script_id))

        asyncio.run(scenario())

    def test_stop_terminates_subprocess(self) -> None:
        """子进程脚本 stop 终止子进程。"""
        sub = mock.Mock()
        sub.terminate = mock.AsyncMock()
        self.manager._subprocess = sub
        self.manager._scripts["s1"] = ScriptInfo("s1", "x.js", "subprocess")

        async def scenario() -> None:
            async def run_task() -> None:
                await asyncio.sleep(10)

            task = asyncio.create_task(run_task())
            self.manager._tasks["s1"] = task
            self.manager._proc_ids["s1"] = "p1"
            stopped = await self.manager.stop("s1")
            self.assertTrue(stopped)
            sub.terminate.assert_called_once_with("p1")

        asyncio.run(scenario())

    def test_stop_all_clears(self) -> None:
        """stop_all 停止全部运行并清空注册。"""
        path = _write_script(
            "import asyncio\nasync def run(ctx):\n    await asyncio.sleep(10)\n"
        )

        async def scenario() -> None:
            script_id = await self.manager.register(path)
            await self.manager.start(script_id)
            await self.manager.stop_all()
            self.assertIsNone(self.manager.running())
            self.assertEqual(self.manager.list(), [])

        asyncio.run(scenario())

    def test_run_failure_logged_and_finishes(self) -> None:
        """脚本运行异常记日志、恢复受控参数、任务结束并触发完成回调。"""
        path = _write_script(
            "async def run(ctx):\n    raise RuntimeError('boom')\n"
        )

        async def scenario() -> None:
            script_id = await self.manager.register(path)
            await self.manager.start(script_id)
            await asyncio.sleep(0.1)
            self.assertIsNone(self.manager.running())
            self.assertEqual(self.done, [script_id])
            self.assertEqual(self.ctx.restored, 1)

        asyncio.run(scenario())

    def test_stop_times_out_when_cancel_swallowed(self) -> None:
        """脚本吞掉取消继续运行时 stop 超时返回不阻塞，任务被终止。"""
        path = _write_script(
            "import asyncio\n"
            "async def run(ctx):\n"
            "    try:\n"
            "        await asyncio.sleep(30)\n"
            "    except asyncio.CancelledError:\n"
            "        await asyncio.sleep(30)\n"
        )

        async def scenario() -> None:
            script_id = await self.manager.register(path)
            await self.manager.start(script_id)
            await asyncio.sleep(0.05)
            with mock.patch("vtsp.scripts.manager._STOP_TIMEOUT", 0.1):
                stopped = await self.manager.stop(script_id)
            self.assertTrue(stopped)
            await asyncio.sleep(0.05)
            self.assertIsNone(self.manager.running())
            self.assertEqual(self.done, [script_id])

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
