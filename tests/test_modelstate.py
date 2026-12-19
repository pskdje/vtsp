"""模型实时状态监听测试。

仅测纯逻辑（轮询发布、事件更新播放/待机/表情状态、模型切换清理）；
事件订阅与 asyncio 任务调度不在此范围，由人工验证。
"""

import asyncio
import unittest
from types import SimpleNamespace

from vtsp.modelstate import ModelStateMonitor, _strip_suffix


class _FakeCtx:
    """假上下文（表情/动画列表可控）。"""

    def __init__(self) -> None:
        self.expressions: list[dict] | None = [
            {"name": "Smile", "file": "Smile.exp3.json", "active": False},
            {"name": "Cry", "file": "Cry.exp.json", "active": True},
        ]
        self.animations: list[dict] | None = [
            {
                "name": "Wave",
                "file": "Wave.motion3.json",
                "type": "TriggerAnimation",
            },
            {
                "name": "IdleA",
                "file": "IdleA.motion.json",
                "type": "ChangeIdleAnimation",
            },
        ]

    async def get_expressions(self):
        """表情列表。"""
        return self.expressions

    async def get_animations(self):
        """动画列表。"""
        return self.animations


class _FakeVts:
    """假 VTS 客户端（plugin 为空，订阅跳过）。"""

    plugin = None


class _FakeStatus:
    """假状态视图。"""

    def __init__(self) -> None:
        self.data: dict = {}

    def update(self, **changes) -> None:
        """合并更新状态字段。"""
        self.data.update(changes)

    def get(self, key: str, default=None):
        """读取状态字段。"""
        return self.data.get(key, default)


class _Event(SimpleNamespace):
    """按字段构造事件数据。"""


def _monitor() -> tuple[ModelStateMonitor, _FakeCtx, _FakeStatus]:
    """构造监听器与假依赖。"""
    ctx = _FakeCtx()
    status = _FakeStatus()
    return ModelStateMonitor(ctx, _FakeVts(), status), ctx, status


class PollTest(unittest.TestCase):
    """轮询发布 live 状态。"""

    def test_poll_publishes_lists(self) -> None:
        """轮询后 live 状态含表情/动画列表与连接标记。"""
        monitor, _, status = _monitor()
        asyncio.run(monitor._poll_once())
        live = status.get("live")
        self.assertTrue(live["connected"])
        self.assertEqual(len(live["expressions"]), 2)
        self.assertEqual(len(live["animations"]), 2)
        self.assertFalse(live["expressions"][0]["active"])
        self.assertEqual(live["animations"][0]["type"], "TriggerAnimation")

    def test_poll_disconnected(self) -> None:
        """未连接（返回 None）时 connected=False 且列表为空。"""
        monitor, ctx, status = _monitor()
        ctx.expressions = None
        ctx.animations = None
        asyncio.run(monitor._poll_once())
        live = status.get("live")
        self.assertFalse(live["connected"])
        self.assertEqual(live["expressions"], [])
        self.assertEqual(live["animations"], [])

    def test_poll_clears_stale_playing(self) -> None:
        """模型切换后播放/待机状态随动画列表清理。"""
        monitor, _, status = _monitor()
        monitor._playing.add("Old")
        monitor._idle = "OldIdle"
        asyncio.run(monitor._poll_once())
        live = status.get("live")
        self.assertEqual(live["playing"], [])
        self.assertIsNone(live["idle"])


class AnimationEventTest(unittest.TestCase):
    """动画事件更新播放状态。"""

    def setUp(self) -> None:
        self.monitor, _, _ = _monitor()

    def test_start_marks_playing(self) -> None:
        """一次性动画 Start 标记播放中。"""
        self.monitor._on_animation_event(
            _Event(
                is_idle_animation=False,
                animation_name="Wave.motion3.json",
                animation_event_type="Start",
            )
        )
        self.assertIn("Wave", self.monitor._playing)

    def test_end_clears_playing(self) -> None:
        """一次性动画 End 清除播放中。"""
        self.monitor._playing.add("Wave")
        self.monitor._on_animation_event(
            _Event(
                is_idle_animation=False,
                animation_name="Wave.motion3.json",
                animation_event_type="End",
            )
        )
        self.assertNotIn("Wave", self.monitor._playing)

    def test_idle_animation_ignored(self) -> None:
        """待机动画的循环事件忽略。"""
        self.monitor._on_animation_event(
            _Event(
                is_idle_animation=True,
                animation_name="IdleA.motion.json",
                animation_event_type="Start",
            )
        )
        self.assertNotIn("IdleA", self.monitor._playing)

    def test_custom_event_ignored(self) -> None:
        """自定义事件不影响播放状态。"""
        self.monitor._on_animation_event(
            _Event(
                is_idle_animation=False,
                animation_name="Wave.motion3.json",
                animation_event_type="Custom",
            )
        )
        self.assertNotIn("Wave", self.monitor._playing)


class HotkeyEventTest(unittest.TestCase):
    """热键事件更新待机动画。"""

    def setUp(self) -> None:
        self.monitor, _, _ = _monitor()

    def test_change_idle_updates(self) -> None:
        """ChangeIdleAnimation 切换更新当前待机动画。"""
        self.monitor._on_hotkey_event(
            _Event(hotkey_action="ChangeIdleAnimation", hotkey_file="IdleA.motion.json")
        )
        self.assertEqual(self.monitor._idle, "IdleA")

    def test_other_action_ignored(self) -> None:
        """非 ChangeIdleAnimation 类型忽略。"""
        self.monitor._on_hotkey_event(
            _Event(hotkey_action="TriggerAnimation", hotkey_file="Wave.motion3.json")
        )
        self.assertIsNone(self.monitor._idle)


class ExpressionEventTest(unittest.TestCase):
    """表情切换事件更新激活状态。"""

    def test_toggled_updates_active(self) -> None:
        """表情切换事件更新列表内对应项。"""
        monitor, _, status = _monitor()
        asyncio.run(monitor._poll_once())
        monitor._on_expression_event(_Event(expression_file="Smile.exp3.json", active=True))
        live = status.get("live")
        self.assertTrue(live["expressions"][0]["active"])

    def test_unknown_expression_ignored(self) -> None:
        """未知表情忽略。"""
        monitor, _, _ = _monitor()
        monitor._on_expression_event(_Event(expression_file="X.exp3.json", active=True))
        self.assertEqual(monitor._expressions, [])


class StripSuffixTest(unittest.TestCase):
    """去动画扩展名。"""

    def test_strip_motion_suffixes(self) -> None:
        """去掉 .motion3.json/.motion.json（不区分大小写）。"""
        suffixes = (".motion3.json", ".motion.json")
        self.assertEqual(_strip_suffix("Wave.motion3.json", suffixes), "Wave")
        self.assertEqual(_strip_suffix("IdleA.MOTION.JSON", suffixes), "IdleA")
        self.assertEqual(_strip_suffix("NoSuffix", suffixes), "NoSuffix")