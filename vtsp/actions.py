"""行动编排：行动存储与行动执行器。

ActionStore 管理静态行动数据（多文件按 action.id 合并，后加载覆盖）；
ActionRunner 执行行动（关键帧线性插值、生成器采样、循环、结束行为）
并按 ≥1Hz 频率向 VTS 重发受控参数。
"""

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from coovts.types.api import ParameterValue

from .generators import GeneratorRegistry
from .logging_util import get_logger
from .models import (
    ActionData,
    ActionsFile,
    AfterCall,
    GeneratorSpec,
    ParamTarget,
    TransitionSpec,
    coerce_target,
)
from .status import StatusView
from .transitions import TransitionRegistry
from .vtsclient import VTSClient

type AfterCaller = Callable[[AfterCall], Awaitable[None]]
"""行动结束后的后续调用器（调用其他行动/表情/动画）。"""


class _PreparedTrack:
    """已解析的轨道（生成器已采样为固定值）。

    param: 参数名

    weight: 轨道权重

    end: 轨道结束行为（覆盖行动级）

    keys: 关键帧列表 [(t, value, weight, easing)]，easing 为 (类型名, 参数) 或 None=直发

    last_t: 最后关键帧时间
    """

    def __init__(
        self,
        param: str,
        weight: float,
        end: str | None,
        keys: list[tuple[float, float, float, tuple[str, dict[str, Any]] | None]],
    ) -> None:
        self.param: str = param
        self.weight: float = weight
        self.end: str | None = end
        self.keys: list[tuple[float, float, float, tuple[str, dict[str, Any]] | None]] = keys
        self.last_t: float = keys[-1][0] if keys else 0.0


class _PreparedAction:
    """已解析的行动（时长、循环、结束行为、后续调用已确定）。"""

    def __init__(self, action: ActionData, tracks: list[_PreparedTrack]) -> None:
        self.id: str = action.id
        self.end: str = action.end
        self.loop: bool | int = action.loop
        self.duration: float = (
            action.duration
            if action.duration is not None
            else max((t.last_t for t in tracks), default=0.0)
        )
        self.tracks: list[_PreparedTrack] = tracks
        self.after: list[AfterCall] | None = action.after


class _Transition:
    """手动参数过渡条目。

    param: 参数名

    start_value: 起点值（手动集当前值）

    start_weight: 起点权重

    target_value: 目标值

    target_weight: 目标权重

    start_t: 过渡起始时刻（time.monotonic）

    duration: 过渡时长（秒）

    easing: (类型名, 参数)
    """

    def __init__(
        self,
        param: str,
        start_value: float,
        start_weight: float,
        target_value: float,
        target_weight: float,
        start_t: float,
        duration: float,
        easing: tuple[str, dict[str, Any]],
    ) -> None:
        self.param: str = param
        self.start_value: float = start_value
        self.start_weight: float = start_weight
        self.target_value: float = target_value
        self.target_weight: float = target_weight
        self.start_t: float = start_t
        self.duration: float = duration
        self.easing: tuple[str, dict[str, Any]] = easing


class ActionStore:
    """行动存储：多文件按 action.id 合并，后加载覆盖。"""

    def __init__(self) -> None:
        self._actions: dict[str, ActionData] = {}

    def load_file(self, path: str | Path) -> list[str]:
        """从 JSON 文件加载行动，返回加载的 action id 列表。

        path: 行动编排数据文件路径
        """
        p = Path(path)
        get_logger().debug("读取行动文件: %s", p)
        try:
            text = p.read_text(encoding="utf-8")
        except OSError as exc:
            raise ValueError(f"行动文件读取失败: {p}") from exc
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"行动文件解析失败: {p}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"行动文件格式错误（应为对象）: {p}")
        return self.load_data(data, source=str(p))

    def load_data(self, data: dict[str, Any], *, source: str = "<内存>") -> list[str]:
        """从字典加载行动数据，返回加载的 action id 列表。

        data: 行动编排数据

        source: 来源描述（用于日志）
        """
        try:
            file = ActionsFile.model_validate(data)
        except Exception as exc:
            raise ValueError(f"行动数据结构无效（{source}）: {exc}") from exc
        ids: list[str] = []
        for action in file.actions:
            if action.id in self._actions:
                get_logger().warning(
                    "行动 id 冲突，后加载覆盖: %s（%s）", action.id, source
                )
            self._actions[action.id] = action
            ids.append(action.id)
        get_logger().info("行动数据加载完成（%s）: %s", source, ids)
        return ids

    def unload(self, action_id: str) -> bool:
        """卸载单个行动。"""
        if self._actions.pop(action_id, None) is not None:
            get_logger().info("行动卸载: %s", action_id)
            return True
        return False

    def clear(self) -> None:
        """卸载全部行动。"""
        self._actions.clear()

    def list(self) -> list[str]:
        """已加载行动 id 列表。"""
        return sorted(self._actions)

    def get(self, action_id: str) -> ActionData | None:
        """按 id 获取行动。"""
        return self._actions.get(action_id)


class ActionRunner:
    """行动执行器。

    vts: VTS 客户端

    generators: 生成器注册表

    transitions: 参数过渡器注册表

    resend_interval: 重发周期（秒），满足 VTS ≥1Hz 要求

    status: 状态视图（可选，向 GUI/MCP 等发布状态）
    """

    def __init__(
        self,
        vts: VTSClient,
        generators: GeneratorRegistry,
        transitions: TransitionRegistry,
        resend_interval: float = 0.1,
        status: StatusView | None = None,
        *,
        after_caller: AfterCaller | None = None,
    ) -> None:
        self._vts = vts
        self._generators = generators
        self._transitions = transitions
        self._interval = resend_interval
        self._status = status
        self._after_caller = after_caller
        self._manual: dict[str, ParamTarget] = {}
        self._action: _PreparedAction | None = None
        self._script_action: str | None = None
        """正在运行的编排脚本 id（仅参与状态合成，不参与参数控制）。"""
        self._held: dict[str, tuple[float, float]] = {}
        self._pending: dict[str, _Transition] = {}
        self._action_start: float = 0.0
        self._tick_task: asyncio.Task | None = None
        self._snapshot: dict[str, float] = {}
        self._snapshot_at: float | None = None
        self._last_values: dict[str, float] = {}

    async def start_action(self, action: ActionData | dict) -> None:
        """开始执行行动（替换当前行动）。

        action: 行动数据对象或字典
        """
        data = (
            action
            if isinstance(action, ActionData)
            else ActionData.model_validate(action)
        )
        prepared = self._prepare(data)
        self._action = None
        self._held.clear()
        self._pending.clear()
        self._action = prepared
        self._action_start = time.monotonic()
        self._ensure_tick()
        get_logger().info(
            "行动开始: %s (时长 %.2fs, 循环 %s)",
            prepared.id,
            prepared.duration,
            prepared.loop,
        )
        self._publish()

    async def stop_action(self) -> None:
        """停止当前行动（停止重发，由 VTS 自行恢复）。"""
        if self._action is not None:
            action_id = self._action.id
            self._action = None
            self._held.clear()
            self._pending.clear()
            self._last_values.clear()
            get_logger().info("行动停止: %s", action_id)
            self._publish()

    async def set_manual(self, items: list[ParamTarget | dict[str, Any]]) -> None:
        """设置手动受控参数（进入重发集合）。

        items: 参数目标列表（对象或字典）
        """
        names: list[str] = []
        for item in items:
            target = coerce_target(item)
            self._pending.pop(target.name, None)
            self._manual[target.name] = target
            names.append(target.name)
        self._ensure_tick()
        get_logger().info("手动设置参数: %s", sorted(names))
        self._publish()

    async def transition_manual(
        self,
        entries: list[tuple[ParamTarget, float, tuple[str, dict[str, Any]]]],
    ) -> None:
        """登记手动参数过渡（起点=手动集当前值；参数未受控抛异常，不登记任何过渡）。

        entries: 已解析条目 [(目标, 时长, easing)]，easing 已由调用方预验证
        """
        for target, duration, easing in entries:
            if target.name not in self._manual:
                raise ValueError(f"参数未受控，无法过渡: {target.name}")
        start_t = time.monotonic()
        for target, duration, easing in entries:
            current = self._manual[target.name]
            self._pending[target.name] = _Transition(
                target.name,
                current.value,
                current.weight,
                target.value,
                target.weight,
                start_t,
                duration,
                easing,
            )
        self._ensure_tick()
        get_logger().debug(
            "手动参数过渡: %s", [target.name for target, _d, _e in entries]
        )
        self._publish()

    def mark_script(self, script_id: str) -> None:
        """置脚本运行标记并发布状态（仅状态合成，不参与参数控制）。

        script_id: 正在运行的脚本 id
        """
        self._script_action = script_id
        self._publish()

    def clear_script(self) -> None:
        """清除脚本运行标记并发布状态。"""
        if self._script_action is None:
            return
        self._script_action = None
        self._publish()

    async def release(self, names: list[str]) -> list[str]:
        """归还参数：停止控制，返回已归还的参数名。"""
        restored: list[str] = []
        for name in names:
            if self._manual.pop(name, None) is None:
                continue
            restored.append(name)
            self._pending.pop(name, None)
            self._last_values.pop(name, None)
        if restored:
            get_logger().info("归还参数: %s", restored)
            self._publish()
        return restored

    async def restore_all(self) -> list[str]:
        """恢复全部受控参数：停止控制并清空，返回当前受控的参数名。"""
        controlled = set(self._manual)
        controlled |= set(self._held)
        if self._action is not None:
            controlled |= {t.param for t in self._action.tracks}
        restored = sorted(controlled)
        self._manual.clear()
        self._held.clear()
        self._pending.clear()
        self._action = None
        self._last_values.clear()
        get_logger().info("已恢复全部受控参数: %s", restored)
        self._publish()
        return restored

    def set_snapshot(self, values: dict[str, float]) -> None:
        """更新实时参数快照（上下文获取实时参数后写入），并记录更新时刻。"""
        self._snapshot = dict(values)
        self._snapshot_at = time.monotonic()

    def snapshot(self) -> dict[str, float]:
        """当前快照副本。"""
        return dict(self._snapshot)

    def snapshot_fresh(self, ttl: float) -> bool:
        """快照是否新鲜（存在且距上次更新不超过 ttl 秒）。"""
        if not self._snapshot or self._snapshot_at is None:
            return False
        return time.monotonic() - self._snapshot_at <= ttl

    def status(self) -> dict[str, Any]:
        """当前状态摘要（供 GUI/MCP 读取）。"""
        action: dict[str, Any] | None = None
        if self._action is not None:
            now = time.monotonic() - self._action_start
            action = {
                "type": "action",
                "id": self._action.id,
                "duration": self._action.duration,
                "remaining": max(0.0, self._action.duration - self._action_phase(now)),
                "loop": self._action.loop,
            }
        elif self._script_action is not None:
            action = {"type": "script", "id": self._script_action}
        controlled = set(self._manual)
        controlled |= set(self._held)
        if self._action is not None:
            controlled |= {t.param for t in self._action.tracks}
        state = "idle"
        if self._action is not None or self._script_action is not None:
            state = "running"
        elif self._held:
            state = "holding"
        return {
            "state": state,
            "action": action,
            "controlled_params": sorted(controlled),
            "manual_params": sorted(self._manual),
        }

    def values(self) -> dict[str, float]:
        """当前受控参数值快照（保持集 → 行动轨道 → 手动集优先，含过渡插值）。"""
        values: dict[str, float] = {}
        for name, (value, _weight) in self._held.items():
            values[name] = value
        values.update(self._last_values)
        for name, target in self._manual.items():
            pending = self._pending.get(name)
            if pending is not None:
                value, _weight = self._transition_value(pending)
                values[name] = value
            else:
                values[name] = target.value
        return values

    async def stop(self) -> None:
        """停止执行器：取消重发任务并清空受控状态。"""
        task = self._tick_task
        self._tick_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._manual.clear()
        self._held.clear()
        self._pending.clear()
        self._action = None
        self._script_action = None
        self._last_values.clear()

    def _ensure_tick(self) -> None:
        """确保重发任务在运行。"""
        if self._tick_task is None or self._tick_task.done():
            self._tick_task = asyncio.create_task(self._tick())

    async def _tick(self) -> None:
        """重发循环：每 resend_interval 向 VTS 发送受控参数。"""
        while True:
            try:
                await asyncio.sleep(self._interval)
                await self._step()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                get_logger().error("参数重发失败: %s", exc)

    async def _step(self) -> None:
        """合成一次注入：手动集优先，其次行动轨道，最后保持集。"""
        params: dict[str, float] = {}
        weights: dict[str, float] = {}
        for name, (value, weight) in self._held.items():
            params[name] = value
            weights[name] = weight
        if self._action is not None:
            now = time.monotonic() - self._action_start
            for track in self._action.tracks:
                value, weight = self._track_value(track, self._action_phase(now))
                params[track.param] = value
                weights[track.param] = weight
                self._last_values[track.param] = value
            after = self._check_action_end(now)
            self._publish()
            if after:
                await self._run_after(after)
        for name, target in self._manual.items():
            pending = self._pending.get(name)
            if pending is not None:
                value, weight = self._transition_value(pending)
            else:
                value, weight = target.value, target.weight
            params[name] = value
            weights[name] = weight
            self._last_values[name] = value
        if params and self._vts.connected:
            items = [
                ParameterValue(id=name, value=params[name], weight=weights[name])
                for name in params
            ]
            await self._vts.inject_parameters(items)

    def _track_value(self, track: _PreparedTrack, now: float) -> tuple[float, float]:
        """计算轨道当前值：t 之前取首关键帧；段内按 easing 过渡（缺省直发目标值）；之后取末值。"""
        keys = track.keys
        if now <= keys[0][0]:
            return keys[0][1], keys[0][2]
        for (t0, v0, w0, e0), (t1, v1, w1, _e1) in zip(keys, keys[1:]):
            if now < t1:
                if t1 > t0:
                    ratio = (now - t0) / (t1 - t0)
                else:
                    ratio = 0.0
                return self._segment_value(v0, v1, w0, w1, e0, ratio)
        return keys[-1][1], keys[-1][2]

    def _transition_value(self, pending: _Transition) -> tuple[float, float]:
        """计算过渡条目当前值：窗口结束返回目标值并更新手动集、移除条目。"""
        ratio = (time.monotonic() - pending.start_t) / pending.duration
        if ratio >= 1.0:
            self._manual[pending.param] = ParamTarget(
                name=pending.param,
                value=pending.target_value,
                weight=pending.target_weight,
            )
            self._pending.pop(pending.param, None)
            get_logger().debug("手动参数过渡完成: %s", pending.param)
            return pending.target_value, pending.target_weight
        if ratio < 0.0:
            ratio = 0.0
        return self._segment_value(
            pending.start_value,
            pending.target_value,
            pending.start_weight,
            pending.target_weight,
            pending.easing,
            ratio,
        )

    def _segment_value(
        self,
        v0: float,
        v1: float,
        w0: float,
        w1: float,
        easing: tuple[str, dict[str, Any]] | None,
        ratio: float,
    ) -> tuple[float, float]:
        """段内两点插值：easing None=直发返回 (v0, w0)；否则按曲线整形后插值（权重线性）。"""
        if easing is None:
            return v0, w0
        try:
            eased = self._transitions.apply(easing[0], ratio, easing[1])
        except Exception:
            eased = ratio
        return v0 + (v1 - v0) * eased, w0 + (w1 - w0) * ratio

    def _action_phase(self, now: float) -> float:
        """循环行动的当前相位：非循环原样，循环按时长取模（边界取末帧）。"""
        loop = self._action.loop
        if loop is True or (isinstance(loop, int) and not isinstance(loop, bool)):
            phase = now % self._action.duration
            if phase == 0.0 and now > 0.0:
                return self._action.duration
            return phase
        return now

    def _check_action_end(self, now: float) -> list[AfterCall] | None:
        """行动结束处理：循环续播取模，或按 end 结束（release 释放 / hold 保持）。

        返回行动结束后待执行的后续调用列表（无则 None）。
        """
        action = self._action
        if action is None or now < action.duration:
            return None
        loop = action.loop
        if loop is True:
            return None
        if isinstance(loop, int) and not isinstance(loop, bool):
            passes = int(now / action.duration)
            if passes < loop:
                return None
            get_logger().info("行动完成（循环 %d 次）: %s", loop, action.id)
        else:
            get_logger().info("行动完成: %s", action.id)
        if action.end == "hold":
            for track in action.tracks:
                value = self._last_values.get(track.param, 0.0)
                self._held[track.param] = (value, track.weight)
        else:
            self._last_values.clear()
        self._action = None
        return action.after

    async def _run_after(self, calls: list[AfterCall]) -> None:
        """依次执行行动结束后的后续调用（目标未匹配/调用失败告警跳过）。

        calls: 后续调用列表
        """
        for call in calls:
            target = call.action or call.expression or call.animation
            if self._after_caller is None:
                get_logger().warning(
                    "行动结束后的调用未配置执行器，跳过: %s", target
                )
                continue
            try:
                await self._after_caller(call)
                get_logger().info("行动结束后的调用已执行: %s", target)
            except Exception as exc:
                get_logger().warning(
                    "行动结束后的调用失败: %s (%s)", target, exc
                )

    def _prepare(self, action: ActionData) -> _PreparedAction:
        """解析行动：生成器采样一次、校验并跳过非法轨道。"""
        tracks: list[_PreparedTrack] = []
        seen: set[str] = set()
        for track in action.tracks:
            if track.param in seen:
                get_logger().warning(
                    "行动 %s 轨道参数重复，跳过: %s", action.id, track.param
                )
                continue
            seen.add(track.param)
            default_easing = self._resolve_easing(
                action.id,
                track.param,
                track.easing if track.easing is not None else action.easing,
            )
            keys: list[tuple[float, float, float, tuple[str, dict[str, Any]] | None]] = []
            prev_t: float | None = None
            for key in track.keys:
                if prev_t is not None and key.t < prev_t:
                    get_logger().warning(
                        "行动 %s 轨道 %s 关键帧 t 不递增，跳过轨道",
                        action.id,
                        track.param,
                    )
                    keys = []
                    break
                prev_t = key.t
                value = self._resolve_value(action.id, track.param, key.value)
                weight = key.weight if key.weight is not None else track.weight
                easing = (
                    self._resolve_easing(action.id, track.param, key.easing)
                    if key.easing is not None
                    else default_easing
                )
                keys.append((key.t, value, weight, easing))
            if keys:
                tracks.append(_PreparedTrack(track.param, track.weight, track.end, keys))
            else:
                get_logger().warning(
                    "行动 %s 轨道 %s 无有效关键帧，跳过", action.id, track.param
                )
        if not tracks:
            raise ValueError(f"行动 {action.id} 无有效轨道")
        return _PreparedAction(action, tracks)

    def _resolve_value(self, action_id: str, param: str, value: float | GeneratorSpec) -> float:
        """解析关键帧值：生成器采样一次，固定值原样返回。"""
        if isinstance(value, GeneratorSpec):
            try:
                config = value.model_dump(exclude={"generator"})
                return self._generators.sample(value.generator, config)
            except ValueError as exc:
                get_logger().warning(
                    "行动 %s 轨道 %s 生成器采样失败: %s", action_id, param, exc
                )
                return 0.0
        return float(value)

    def _resolve_easing(
        self,
        action_id: str,
        param: str,
        easing: str | TransitionSpec | None,
    ) -> tuple[str, dict[str, Any]] | None:
        """解析关键帧过渡器：None=直发目标值；未知/参数无效告警回退 linear。

        action_id: 行动 id（日志用）

        param: 参数名（日志用）

        easing: 关键帧过渡器（字符串简写/对象/None）
        """
        if easing is None:
            return None
        if isinstance(easing, str):
            name, config = easing, {}
        else:
            name, config = easing.type, easing.model_dump(exclude={"type"})
        if name not in self._transitions.names():
            get_logger().warning(
                "行动 %s 轨道 %s 未知过渡器，回退 linear: %s", action_id, param, name
            )
            return ("linear", {})
        try:
            self._transitions.apply(name, 0.5, config)
        except Exception as exc:
            get_logger().warning(
                "行动 %s 轨道 %s 过渡器参数无效，回退 linear: %s (%s)",
                action_id,
                param,
                name,
                exc,
            )
            return ("linear", {})
        return (name, config)

    def _publish(self) -> None:
        """发布状态到状态视图。"""
        if self._status is not None:
            st = self.status()
            self._status.update(
                runner_state=st["state"],
                action=st["action"],
                controlled_params=st["controlled_params"],
            )
