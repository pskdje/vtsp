"""VTS 客户端订阅句柄测试。

仅测订阅句柄的 dispose 语义（多订阅方共享同一事件互不干扰）与
事件分发；不连接 VTS（coovts Plugin 构造后不 run）。
"""

import asyncio
import json
import unittest

from coovts.plugin import Plugin
from coovts.types.event import ModelAnimationEventData

from vtsp.vtsclient import VTSClient


def _client() -> VTSClient:
    """构造不连接的 VTS 客户端。"""
    client = VTSClient(
        host="127.0.0.1",
        port=1,
        token="",
        plugin_name="t",
        plugin_developer="t",
    )
    client.plugin = Plugin(
        plugin_name="t",
        plugin_developer="t",
        endpoint="ws://127.0.0.1:1",
    )
    return client


def _animation_frame(event_type: str, name: str) -> str:
    """构造 ModelAnimationEvent 推送帧 JSON。"""
    data = {
        "animationEventType": event_type,
        "animationEventTime": 0.0,
        "animationEventData": "",
        "animationName": name,
        "animationLength": 1.0,
        "isIdleAnimation": False,
        "modelName": "M",
        "isLive2DItem": False,
    }
    return json.dumps(
        {
            "apiName": "VTubeStudioPublicAPI",
            "apiVersion": "1.0",
            "timestamp": 1700000000000,
            "requestID": None,
            "messageType": "ModelAnimationEvent",
            "data": data,
        }
    )


class SubscribeDisposeTest(unittest.TestCase):
    """订阅句柄 dispose 只释放本处理器。"""

    def test_dispose_plugin_keeps_core_handler(self) -> None:
        """插件卸载（dispose 其句柄）不影响核心同事件订阅。"""
        client = _client()
        plugin = client.plugin
        got: list[str] = []
        sub_core = client.subscribe_event(
            ModelAnimationEventData, lambda data: got.append("core")
        )
        sub_plugin = client.subscribe_event(
            "ModelAnimationEvent", lambda data: got.append("plugin")
        )
        asyncio.run(sub_plugin.dispose())
        registration = plugin.subscriptions.get("ModelAnimationEvent")
        self.assertIsNotNone(registration)
        self.assertEqual(len(registration.handlers), 1)

        async def _dispatch() -> None:
            plugin._handle_raw(_animation_frame("Start", "Wave.motion3.json"))
            await asyncio.sleep(0.05)

        asyncio.run(_dispatch())
        self.assertEqual(got, ["core"])
        asyncio.run(sub_core.dispose())
        self.assertIsNone(plugin.subscriptions.get("ModelAnimationEvent"))

    def test_dispose_last_unsubscribes(self) -> None:
        """最后一个订阅方 dispose 后事件注册删除。"""
        client = _client()
        plugin = client.plugin
        sub = client.subscribe_event(ModelAnimationEventData, lambda data: None)
        asyncio.run(sub.dispose())
        self.assertIsNone(plugin.subscriptions.get("ModelAnimationEvent"))

    def test_double_dispose_safe(self) -> None:
        """重复 dispose 不抛异常。"""
        client = _client()
        sub = client.subscribe_event(ModelAnimationEventData, lambda data: None)
        asyncio.run(sub.dispose())
        asyncio.run(sub.dispose())

    def test_handle_event_same_semantics(self) -> None:
        """handle_event 句柄同样只移除本处理器。"""
        client = _client()
        plugin = client.plugin
        sub_plugin = client.handle_event(
            "ModelAnimationEvent", lambda data: None
        )
        sub_core = client.handle_event(
            ModelAnimationEventData, lambda data: None
        )
        asyncio.run(sub_plugin.dispose())
        registration = plugin.subscriptions.get("ModelAnimationEvent")
        self.assertIsNotNone(registration)
        self.assertEqual(len(registration.handlers), 1)
        asyncio.run(sub_core.dispose())
        self.assertIsNone(plugin.subscriptions.get("ModelAnimationEvent"))