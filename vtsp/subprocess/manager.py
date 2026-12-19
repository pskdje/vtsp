"""子进程管理：spawn/握手/超时/管道/清理。

脚本与插件共用的运行形式；按扩展名从配置 interpreters 查解释器，
无定义则尝试直接执行（.py 经本包 harness 参考实现运行）。
"""

import asyncio
import sys
from pathlib import Path
from typing import Any

from ..logging_util import get_logger
from .protocol import (
    MODE_PLUGIN,
    MODE_SCRIPT,
    RpcError,
    RpcPeer,
    RpcRegistry,
    decode_frame,
    encode_frame,
)

_MODE_VALUES = (MODE_SCRIPT, MODE_PLUGIN)


class SubprocessManager:
    """子进程管理器。

    interpreters: 扩展名→解释器映射（config.interpreters）

    peer_ready_timeout: 模式帧后等待首帧的超时（秒）

    data_error_timeout: 数据错误后等待子进程恢复的超时（秒）
    """

    def __init__(
        self,
        interpreters: dict[str, str] | None = None,
        *,
        peer_ready_timeout: float = 5.0,
        data_error_timeout: float = 1.0,
    ) -> None:
        self._interpreters: dict[str, str] = dict(interpreters or {})
        self._entries: dict[str, tuple[asyncio.subprocess.Process, RpcPeer]] = {}
        self._stderr_tasks: dict[str, asyncio.Task] = {}
        self._next_id: int = 0
        self._ready_timeout = peer_ready_timeout
        self._data_error_timeout = data_error_timeout

    async def spawn(
        self,
        path: str | Path,
        mode: str,
        *,
        registry: RpcRegistry | None = None,
        interpreter: str | None = None,
    ) -> str:
        """启动子进程并完成模式握手，返回 proc_id。

        path: 脚本或插件文件路径

        mode: script（脚本）或 plugin（插件）

        registry: 本地注册表（处理子进程发来的请求）

        interpreter: 指定解释器，缺省按扩展名映射
        """
        p = Path(path).resolve()
        if mode not in _MODE_VALUES:
            raise ValueError(f"未知子进程模式: {mode}")
        command = self._build_command(p, interpreter)
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        local_registry = registry or RpcRegistry()
        peer = RpcPeer(
            process.stdout,
            process.stdin,
            local_registry,
            data_error_timeout=self._data_error_timeout,
        )
        local_registry.peer = peer
        process.stdin.write(encode_frame({"mode": mode}).encode("utf-8"))
        await process.stdin.drain()
        try:
            line = await asyncio.wait_for(
                process.stdout.readline(), self._ready_timeout
            )
        except asyncio.TimeoutError:
            await self._kill(process)
            raise RpcError(
                -32000,
                f"子进程启动超时（{self._ready_timeout}s 无响应）: {p}",
            ) from None
        if not line:
            await self._kill(process)
            raise RpcError(-32000, f"子进程启动失败（无输出即退出）: {p}")
        decode_frame(line)  # 首帧必须是合法 JSON-RPC 帧
        self._next_id += 1
        proc_id = f"proc-{self._next_id}"
        self._entries[proc_id] = (process, peer)
        self._stderr_tasks[proc_id] = asyncio.create_task(self._drain_stderr(proc_id, process))
        peer.start()
        get_logger().info(
            "子进程启动: %s (%s, mode=%s)", proc_id, p, mode
        )
        return proc_id

    async def call(
        self,
        proc_id: str,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 5.0,
    ) -> Any:
        """调用子进程方法。

        proc_id: spawn 返回的进程 id

        method: 方法名

        params: 参数字典
        """
        entry = self._entries.get(proc_id)
        if entry is None:
            raise RpcError(-32000, f"子进程不存在或已终止: {proc_id}")
        _, peer = entry
        return await peer.call(method, params, timeout=timeout)

    async def terminate(self, proc_id: str) -> None:
        """终止子进程并清理条目。"""
        entry = self._entries.pop(proc_id, None)
        if entry is None:
            return
        process, peer = entry
        stderr_task = self._stderr_tasks.pop(proc_id, None)
        await peer.stop()
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 2.0)
            except asyncio.TimeoutError:
                await self._kill(process)
        await self._close_transports(process)
        if stderr_task is not None and not stderr_task.done():
            stderr_task.cancel()
            try:
                await stderr_task
            except asyncio.CancelledError:
                pass
        get_logger().info(
            "子进程终止: %s (退出码 %s)", proc_id, process.returncode
        )

    @staticmethod
    async def _close_transports(process: asyncio.subprocess.Process) -> None:
        """显式关闭管道 transport（避免 Windows Proactor 资源告警）。"""
        for stream in (process.stdin, process.stdout, process.stderr):
            transport = getattr(stream, "_transport", None)
            if transport is not None and not transport.is_closing():
                transport.close()

    async def stop_all(self) -> None:
        """终止全部子进程。"""
        for proc_id in list(self._entries):
            await self.terminate(proc_id)

    def _build_command(
        self, path: Path, interpreter: str | None
    ) -> list[str]:
        """构造启动命令。"""
        if path.suffix.lower() == ".py":
            return [
                sys.executable,
                "-m",
                "vtsp.subprocess.harness",
                str(path),
            ]
        exe = interpreter or self._interpreters.get(path.suffix.lower())
        if exe:
            return [exe, str(path)]
        return [str(path)]

    async def _drain_stderr(
        self, proc_id: str, process: asyncio.subprocess.Process
    ) -> None:
        """读取子进程 stderr 并写入统一日志。"""
        while True:
            line = await process.stderr.readline()
            if not line:
                break
            text = line.decode("utf-8", errors="replace").rstrip()
            get_logger().debug("[%s stderr] %s", proc_id, text)

    async def _kill(self, process: asyncio.subprocess.Process) -> None:
        """强制结束进程并关闭管道。"""
        if process.returncode is None:
            process.kill()
            try:
                await asyncio.wait_for(process.wait(), 2.0)
            except asyncio.TimeoutError:
                pass
        await self._close_transports(process)
