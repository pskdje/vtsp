"""控制器测试。"""

import asyncio
import threading
import unittest

from vtsp.controller import Controller


class _LoopThread:
    """后台事件循环运行器。"""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, daemon=True)

    def __enter__(self) -> asyncio.AbstractEventLoop:
        self._thread.start()
        return self.loop

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join()
        self.loop.close()


class ControllerTest(unittest.TestCase):
    """Controller.submit_nowait 行为。"""

    def test_submit_nowait_does_not_wait(self) -> None:
        """提交后立即返回未完成的 Future。"""
        with _LoopThread() as loop:
            controller = Controller(loop)
            future = controller.submit_nowait(asyncio.sleep(0.2))
            self.assertFalse(future.done())
            self.assertIsNone(future.result(5))

    def test_submit_nowait_result(self) -> None:
        """协程结果经 Future 获取。"""
        with _LoopThread() as loop:
            controller = Controller(loop)

            async def _value() -> int:
                await asyncio.sleep(0)
                return 42

            future = controller.submit_nowait(_value())
            self.assertEqual(future.result(5), 42)

    def test_submit_nowait_exception(self) -> None:
        """协程异常经 Future 观察。"""
        with _LoopThread() as loop:
            controller = Controller(loop)

            async def _fail() -> None:
                await asyncio.sleep(0)
                raise ValueError("boom")

            future = controller.submit_nowait(_fail())
            exc = future.exception(5)
            self.assertIsInstance(exc, ValueError)
            self.assertEqual(str(exc), "boom")

    def test_submit_nowait_no_loop(self) -> None:
        """事件循环未就绪抛 RuntimeError。"""
        with self.assertRaises(RuntimeError):
            Controller().submit_nowait(asyncio.sleep(0))

    def test_submit_nowait_stopped(self) -> None:
        """控制器已停止抛 RuntimeError。"""
        with _LoopThread() as loop:
            controller = Controller(loop)
            controller.stop()
            with self.assertRaises(RuntimeError):
                controller.submit_nowait(asyncio.sleep(0))


if __name__ == "__main__":
    unittest.main()