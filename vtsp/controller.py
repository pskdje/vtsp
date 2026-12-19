"""线程→事件循环安全桥。

主线程运行 asyncio 事件循环（VTSClient、行动 tick、子进程、事件处理）；
MCP HTTP 服务在独立守护线程，其工具处理函数经控制器向事件循环提交
操作（按无 GIL 显式同步设计）。
"""

import asyncio
from collections.abc import Awaitable, Callable
from concurrent.futures import Future
from typing import TypeVar

R = TypeVar("R")


class Controller:
    """向事件循环提交操作的安全桥。"""

    def __init__(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        self._loop = loop
        self._stopped = False

    @property
    def loop(self) -> asyncio.AbstractEventLoop | None:
        """绑定的事件循环引用。"""
        return self._loop

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        """绑定事件循环（主线程启动时调用）。"""
        self._loop = loop

    def stop(self) -> None:
        """标记控制器停止，此后拒绝提交。"""
        self._stopped = True

    async def call(self, coro: Awaitable[R]) -> R:
        """在事件循环内执行（供 loop 内代码直接 await 使用）。"""
        return await coro

    def submit(self, coro: Awaitable[R], *, timeout: float | None = None) -> R:
        """从其他线程提交协程到事件循环并阻塞等待结果。

        coro: 待执行的协程对象

        timeout: 阻塞等待上限（秒），None 表示不超时；超时则取消协程
        """
        loop = self._loop
        if loop is None or loop.is_closed():
            raise RuntimeError("事件循环未就绪")
        if self._stopped:
            raise RuntimeError("控制器已停止")
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            return future.result(timeout)
        finally:
            if not future.done():
                future.cancel()

    def submit_nowait(self, coro: Awaitable[R]) -> Future[R]:
        """从其他线程提交协程到事件循环，不等待结果立即返回 Future。

        coro: 待执行的协程对象
        """
        loop = self._loop
        if loop is None or loop.is_closed():
            raise RuntimeError("事件循环未就绪")
        if self._stopped:
            raise RuntimeError("控制器已停止")
        return asyncio.run_coroutine_threadsafe(coro, loop)

    def submit_sync(self, fn: Callable[[], R], *, timeout: float | None = None) -> R:
        """从其他线程提交同步函数到事件循环执行并阻塞等待结果。

        fn: 同步函数
        """
        async def _run() -> R:
            return fn()
        return self.submit(_run(), timeout=timeout)
