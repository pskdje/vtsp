"""数据模型：行动编排、参数目标、生成器引用。

结构与 actions.schema.json 对齐；仅校验可静态确定的约束，
轨道执行校验在 actions 模块进行。
"""

from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Value = Annotated[float, Field(ge=-1_000_000, le=1_000_000)]
"""参数值范围（±1000000）。"""


class GeneratorSpec(BaseModel):
    """值生成器引用。

    generator: 生成器类型名

    各生成器自身参数（min/max/mode/mean/std 等）作为附加字段，
    由注册的生成器实现自行校验维护。
    """

    generator: str
    model_config = ConfigDict(extra="allow")


class TransitionSpec(BaseModel):
    """参数过渡器引用。

    type: 过渡器类型名

    各过渡器自身参数（power/points 等）作为附加字段，
    由注册的过渡器实现自行校验维护。
    """

    type: str
    model_config = ConfigDict(extra="allow")


class KeyFrame(BaseModel):
    """关键帧。

    t: 相对行动开始的秒数，从 0 起

    value: 固定目标值或生成器对象

    weight: 关键帧权重，随插值，缺省继承轨道

    easing: 过渡缓动；None=继承轨道/行动级，均缺省时到对应时间节点后直接发送目标值；
            字符串=无参数内置过渡简写；对象=带参数的过渡器
    """

    t: Annotated[float, Field(ge=0)]
    value: Value | GeneratorSpec
    weight: Annotated[float | None, Field(ge=0, le=1)] = None
    easing: str | TransitionSpec | None = None


class Track(BaseModel):
    """参数轨道。

    param: 追踪参数名

    weight: 轨道权重（与面部追踪混合比例），缺省 1.0

    end: 覆盖行动级结束行为，仅作用于本轨道

    easing: 轨道级缺省过渡缓动，None=继承行动级或直发

    keys: 关键帧列表
    """

    param: str
    weight: Annotated[float, Field(ge=0, le=1)] = 1.0
    end: str | None = None
    easing: str | TransitionSpec | None = None
    keys: list[KeyFrame]

    @field_validator("end")
    @classmethod
    def _end_valid(cls, v: str | None) -> str | None:
        """校验轨道结束行为取值。"""
        if v is not None and v not in ("release", "hold"):
            raise ValueError(f"未知结束行为: {v}")
        return v


class AfterCall(BaseModel):
    """行动结束后调用目标（action/expression/animation 三字段恰选一项）。

    action: 其他行动 id

    expression: 表情名（去扩展名）

    animation: 动画名（去扩展名）
    """

    action: str | None = None
    expression: str | None = None
    animation: str | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> "AfterCall":
        """校验三字段恰选一项。"""
        picked = [
            name
            for name in ("action", "expression", "animation")
            if getattr(self, name) is not None
        ]
        if len(picked) != 1:
            raise ValueError(
                f"after 调用须在 action/expression/animation 中恰选一项，得到: {picked}"
            )
        return self


class ActionData(BaseModel):
    """行动编排数据。

    id: 行动标识（多文件合并键）

    name: 行动显示名

    description: 行动说明

    end: 结束行为，release=释放参数（停止重发），hold=保持最后值

    loop: false=不循环，true=无限循环，正整数=循环次数

    duration: 行动时长，缺省为各轨道最后关键帧 t 的最大值

    tracks: 参数轨道列表

    after: 行动结束后依次调用其他行动/表情/动画

    easing: 行动级缺省过渡缓动，None=直发目标值
    """

    id: str
    name: str | None = None
    description: str | None = None
    end: str = "release"
    loop: bool | int = False
    duration: Annotated[float | None, Field(gt=0)] = None
    tracks: list[Track]
    after: list[AfterCall] | None = None
    easing: str | TransitionSpec | None = None

    @field_validator("end")
    @classmethod
    def _end_valid(cls, v: str) -> str:
        """校验行动结束行为取值。"""
        if v not in ("release", "hold"):
            raise ValueError(f"未知结束行为: {v}")
        return v

    @field_validator("loop")
    @classmethod
    def _loop_valid(cls, v: bool | int) -> bool | int:
        """校验循环次数为正整数。"""
        if isinstance(v, int) and not isinstance(v, bool) and v < 1:
            raise ValueError("loop 正整数必须 >= 1")
        return v


class ParamTarget(BaseModel):
    """参数目标（手动设置）。

    name: 参数名

    value: 目标值

    weight: 权重，缺省 1.0
    """

    name: Annotated[str, Field(min_length=1)]
    value: Value
    weight: Annotated[float, Field(ge=0, le=1)] = 1.0


class ActionsFile(BaseModel):
    """行动编排数据文件。

    version: 数据结构版本，当前仅支持 1

    actions: 行动列表
    """

    version: int
    actions: list[ActionData]

    @field_validator("version")
    @classmethod
    def _version_valid(cls, v: int) -> int:
        """校验数据结构版本。"""
        if v != 1:
            raise ValueError(f"不支持的数据结构版本: {v}")
        return v


def coerce_target(item: dict[str, Any] | ParamTarget) -> ParamTarget:
    """把字典或模型统一为 ParamTarget。"""
    if isinstance(item, ParamTarget):
        return item
    return ParamTarget.model_validate(item)
