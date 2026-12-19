"""数据模型测试。"""

import json
import unittest
from pathlib import Path

from vtsp.models import (
    ActionData,
    ActionsFile,
    AfterCall,
    KeyFrame,
    ParamTarget,
    Track,
    TransitionSpec,
    coerce_target,
)


class ModelsTest(unittest.TestCase):
    """行动编排与参数目标模型校验。"""

    def test_keyframe_value_bounds(self) -> None:
        """参数值越界（±1000000）拒绝。"""
        with self.assertRaises(Exception):
            KeyFrame(t=0, value=2_000_000)
        with self.assertRaises(Exception):
            KeyFrame(t=0, value=-2_000_000)

    def test_keyframe_t_non_negative(self) -> None:
        """关键帧 t 不能为负。"""
        with self.assertRaises(Exception):
            KeyFrame(t=-1, value=0)

    def test_track_end_validator(self) -> None:
        """轨道结束行为取值受限。"""
        with self.assertRaises(Exception):
            Track(param="p", keys=[], end="bogus")

    def test_track_weight_bounds(self) -> None:
        """轨道权重越界拒绝。"""
        with self.assertRaises(Exception):
            Track(param="p", weight=1.5, keys=[])

    def test_action_defaults(self) -> None:
        """行动缺省字段。"""
        action = ActionData(
            id="a1",
            tracks=[{"param": "FaceAngleZ", "keys": [{"t": 0, "value": 10}]}],
        )
        self.assertEqual(action.end, "release")
        self.assertFalse(action.loop)
        self.assertIsNone(action.duration)

    def test_action_end_validator(self) -> None:
        """行动结束行为取值受限。"""
        with self.assertRaises(Exception):
            ActionData(id="a1", end="x", tracks=[])

    def test_action_loop_positive(self) -> None:
        """循环正整数必须 >= 1。"""
        with self.assertRaises(Exception):
            ActionData(id="a1", loop=0, tracks=[])

    def test_action_duration_gt_zero(self) -> None:
        """行动时长必须大于 0。"""
        with self.assertRaises(Exception):
            ActionData(id="a1", duration=0, tracks=[])

    def test_actions_file_version(self) -> None:
        """数据结构版本仅支持 1。"""
        ActionsFile(version=1, actions=[])
        with self.assertRaises(Exception):
            ActionsFile(version=2, actions=[])

    def test_keyframe_easing_default_none(self) -> None:
        """关键帧 easing 缺省为 None（直发目标值）。"""
        self.assertIsNone(KeyFrame(t=0, value=0).easing)

    def test_keyframe_easing_str(self) -> None:
        """easing 接受无参数内置过渡简写。"""
        key = KeyFrame(t=0, value=0, easing="ease_in")
        self.assertEqual(key.easing, "ease_in")

    def test_keyframe_easing_spec(self) -> None:
        """easing 接受带参过渡器对象（extra 参数保留）。"""
        key = KeyFrame(
            t=0, value=0, easing={"type": "bezier", "points": [[0.42, 0], [1, 1]]}
        )
        self.assertIsInstance(key.easing, TransitionSpec)
        self.assertEqual(key.easing.type, "bezier")
        self.assertEqual(key.easing.points, [[0.42, 0], [1, 1]])

    def test_track_easing_default_none(self) -> None:
        """轨道 easing 缺省为 None（继承行动级或直发）。"""
        self.assertIsNone(Track(param="p", keys=[]).easing)

    def test_action_easing_default_none(self) -> None:
        """行动 easing 缺省为 None（直发目标值）。"""
        action = ActionData(
            id="a1", tracks=[{"param": "p", "keys": [{"t": 0, "value": 0}]}]
        )
        self.assertIsNone(action.easing)

    def test_track_action_easing_spec(self) -> None:
        """轨道/行动 easing 接受过渡器对象（extra 参数保留）。"""
        track = Track(param="p", easing={"type": "ease_in", "power": [3.0]}, keys=[])
        self.assertIsInstance(track.easing, TransitionSpec)
        self.assertEqual(track.easing.power, [3.0])
        action = ActionData(
            id="a1",
            easing={"type": "bezier", "points": [[0.42, 0], [1, 1]]},
            tracks=[],
        )
        self.assertIsInstance(action.easing, TransitionSpec)

    def test_coerce_target(self) -> None:
        """字典/模型统一为 ParamTarget。"""
        target = coerce_target({"name": "p", "value": 1})
        self.assertIsInstance(target, ParamTarget)
        self.assertEqual(target.name, "p")
        self.assertEqual(target.weight, 1.0)
        same = coerce_target(target)
        self.assertIs(same, target)

    def test_param_target_name_non_empty(self) -> None:
        """ParamTarget.name 拒绝空字符串。"""
        with self.assertRaises(Exception):
            ParamTarget(name="", value=1.0)

    def test_after_call_exactly_one(self) -> None:
        """after 调用三字段恰选一项。"""
        AfterCall(action="a")
        AfterCall(expression="e")
        AfterCall(animation="an")
        with self.assertRaises(Exception):
            AfterCall()
        with self.assertRaises(Exception):
            AfterCall(action="a", expression="e")

    def test_action_after_field(self) -> None:
        """行动 after 字段解析。"""
        action = ActionData(
            id="a1",
            tracks=[{"param": "p", "keys": [{"t": 0, "value": 0}]}],
            after=[{"action": "a2"}, {"expression": "EyesCry"}],
        )
        self.assertEqual(len(action.after), 2)
        self.assertEqual(action.after[0].action, "a2")
        self.assertEqual(action.after[1].expression, "EyesCry")
        with self.assertRaises(Exception):
            coerce_target({"name": "p", "value": 9_999_999})


class SchemaFileTest(unittest.TestCase):
    """actions.schema.json 包内定义结构校验（easing/transition 共享定义）。"""

    def _schema(self) -> dict:
        root = Path(__file__).resolve().parents[1]
        return json.loads(
            (root / "vtsp" / "resources" / "actions.schema.json").read_text(
                encoding="utf-8"
            )
        )

    def test_easing_one_of(self) -> None:
        """easing 共享定义为 oneOf（字符串简写 + transition 引用）。"""
        easing = self._schema()["definitions"]["easing"]
        self.assertEqual(
            easing["oneOf"][0]["enum"],
            ["linear", "ease_in", "ease_out", "ease_in_out", "sine"],
        )
        self.assertEqual(easing["oneOf"][1]["$ref"], "#/definitions/transition")

    def test_transition_definition(self) -> None:
        """transition 定义含 type 与 power 根属性及六个内置分支。"""
        transition = self._schema()["definitions"]["transition"]
        self.assertEqual(transition["required"], ["type"])
        self.assertEqual(set(transition["properties"]), {"type", "power"})
        names = [
            branch["if"]["properties"]["type"]["const"]
            for branch in transition["allOf"]
        ]
        self.assertEqual(
            names, ["linear", "ease_in", "ease_out", "ease_in_out", "sine", "bezier"]
        )

    def test_level_easing_refs(self) -> None:
        """行动/轨道/关键帧 easing 均引用共享定义。"""
        schema = self._schema()
        for level in ("action", "track", "key"):
            self.assertEqual(
                schema["definitions"][level]["properties"]["easing"],
                {"$ref": "#/definitions/easing"},
            )

    def test_bezier_requires_points(self) -> None:
        """bezier 分支必选 points。"""
        transition = self._schema()["definitions"]["transition"]
        bezier = transition["allOf"][-1]
        self.assertIn("points", bezier["then"]["required"])


if __name__ == "__main__":
    unittest.main()