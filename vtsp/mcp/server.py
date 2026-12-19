"""MCP 服务端桥接。

基于 zeromcp McpServer（仅 http 传输，streamable HTTP /mcp 与 SSE /sse），
工具处理函数运行于 HTTP 守护线程，经 Controller 向主线程事件循环提交操作；
资源经 importlib.resources 读取包内文件。
"""

from concurrent.futures import Future
from typing import Annotated, Any

from zeromcp import McpServer, McpToolError

from .. import __version__
from ..context import Context
from ..controller import Controller
from ..logging_util import get_logger
from ..models import ActionData, ParamTarget, coerce_target
from ..resources import read_json
from ..status import StatusView
from ..vtsclient import VTSClient

_RESOURCE_PARAMETERS: str = "parameters.json"
"""参数用途释义资源文件名。"""

_RESOURCE_ACTIONS_SCHEMA: str = "actions.schema.json"
"""行动编排编写指导资源文件名。"""

_MCP_NAME: str = "vtsp"
"""MCP 服务端名。"""

_MCP_INSTRUCTIONS: str = (
    "VTube Studio 插件控制服务\n\n"
    "读取/设置 Live2D 追踪参数、获取/使用表情与动画、执行行动（已加载行动/脚本或临时轨道编排）、"
    "恢复参数与查询状态。参数用途释义见资源 vts://parameters，行动编排格式见资源 vts://actions_schema。"
)
"""MCP initialize 返回的使用说明。"""


class McpServerBridge:
    """MCP 服务端桥接。"""

    def __init__(
        self,
        controller: Controller,
        ctx: Context,
        status: StatusView,
        vts: VTSClient,
    ) -> None:
        """初始化

        controller: 线程→事件循环安全桥

        ctx: 上下文环境

        status: 状态视图

        vts: VTS 客户端
        """
        self._controller = controller
        self._ctx = ctx
        self._status = status
        self._vts = vts
        self._server = McpServer(
            name=_MCP_NAME,
            version=__version__,
            instructions=_MCP_INSTRUCTIONS,
        )
        self._server.tool(self.list_parameters)
        self._server.tool(self.set_parameters)
        self._server.tool(self.get_expressions)
        self._server.tool(self.use_expression)
        self._server.tool(self.get_animations)
        self._server.tool(self.use_animation)
        self._server.tool(self.run_action)
        self._server.tool(self.restore_parameters)
        self._server.tool(self.get_status)
        self._server.resource("vts://parameters")(_read_parameters_resource)
        self._server.resource("vts://actions_schema")(_read_actions_schema_resource)

    def start(self, host: str, port: int) -> None:
        """启动 HTTP 服务（绑定失败抛异常）。

        host: 监听地址

        port: 监听端口
        """
        get_logger().info("MCP 服务端启动: http://%s:%d/mcp", host, port)
        self._server.serve(host, port, background=True)
        get_logger().info(
            "MCP 服务端就绪: http://%s:%d/mcp (SSE: /sse)", host, port
        )

    def stop(self) -> None:
        """停止 HTTP 服务。"""
        get_logger().info("MCP 服务端停止")
        self._server.stop()

    def list_parameters(
        self,
        category: Annotated[
            str | None, "default/custom（VTS 原生分类），缺省不过滤"
        ] = None,
        names: Annotated[
            list[str] | None, "按参数名过滤，仅返回列出的参数；缺省返回全部"
        ] = None,
    ) -> dict[str, Any]:
        """列出 VTS 追踪参数及取值范围

        参数用途释义见 vts://parameters 资源。

        返回值：参数列表及模型加载信息（model_loaded/model_name/model_id）。"""
        if category is not None and category not in ("default", "custom"):
            raise McpToolError(
                f"category 只能是 default/custom，得到: {category}"
            )
        name_set: set[str] | None = set(names) if names is not None else None

        async def _read() -> dict[str, Any]:
            if not self._vts.connected:
                raise McpToolError("未连接 VTS")
            resp = await self._vts.get_input_parameters()
            items = []
            if category in (None, "default"):
                items.extend(resp.default_parameters)
            if category in (None, "custom"):
                items.extend(resp.custom_parameters)
            parameters = [
                {
                    "name": p.name,
                    "added_by": p.added_by,
                    "value": p.value,
                    "min": p.min,
                    "max": p.max,
                    "default_value": p.default_value,
                }
                for p in items
                if name_set is None or p.name in name_set
            ]
            get_logger().info(f"MCP 服务端列出参数: category={category}, names={name_set}")
            return {
                "parameters": parameters,
                "model_loaded": resp.model_loaded,
                "model_name": resp.model_name,
                "model_id": resp.model_id,
            }

        try:
            return self._controller.submit(_read())
        except McpToolError:
            raise
        except Exception as exc:
            get_logger().error("MCP 服务端列出参数失败: %s", exc)
            raise McpToolError(f"list_parameters 失败: {exc}") from exc

    def set_parameters(
        self,
        items: Annotated[
            list[dict[str, Any]],
            "元素 {name, value, weight?}\n\n"
            "name 参数名，value 目标值（±1,000,000），weight 权重（0–1，缺省 1.0）",
        ],
    ) -> dict[str, Any]:
        """设置参数

        设置参数值并受控保持：插件持续向 VTS 重发这些参数，直至调用 restore_parameters 归还。

        返回值信息：无效项收集于 errors，不中断其余项；成功项列于 applied。"""
        valid: list[ParamTarget] = []
        errors: list[str] = []
        applied: list[str] = []
        for index, item in enumerate(items):
            try:
                target = coerce_target(item)
            except Exception as exc:
                errors.append(f"第 {index} 项无效: {exc}")
                continue
            valid.append(target)
            applied.append(target.name)
        if valid:
            try:
                self._controller.submit(self._ctx.set_parameters(valid))
            except Exception as exc:
                get_logger().error("MCP 服务端设置参数失败: %s", exc)
                raise McpToolError(f"set_parameters 失败: {exc}") from exc
            get_logger().info(f"MCP 服务端设置参数: {applied}")
        return {"applied": applied, "errors": errors}

    def get_expressions(self) -> dict[str, Any]:
        """获取模型可用表情列表

        返回条目含 name（表情名）、file（原文件名）、active（是否激活）。"""
        async def _read() -> dict[str, Any]:
            items = await self._ctx.get_expressions()
            if items is None:
                raise McpToolError("未连接 VTS")
            get_logger().info("MCP 服务端获取表情列表")
            return {"expressions": items}

        try:
            return self._controller.submit(_read())
        except McpToolError:
            raise
        except Exception as exc:
            get_logger().error("MCP 服务端获取表情列表失败: %s", exc)
            raise McpToolError(f"get_expressions 失败: {exc}") from exc

    def use_expression(
        self,
        name: Annotated[str, "表情名"],
        active: Annotated[bool, "True=激活，False=停用"] = True,
    ) -> dict[str, Any]:
        """使用指定的表情

        激活或停用指定表情，由 active 控制。"""
        try:
            ok = self._controller.submit(
                self._ctx.use_expression(name, active=active)
            )
        except McpToolError:
            raise
        except ValueError as exc:
            raise McpToolError(str(exc)) from exc
        except Exception as exc:
            get_logger().error("MCP 服务端使用表情失败: %s", exc)
            raise McpToolError(f"use_expression 失败: {exc}") from exc
        get_logger().info(f"MCP 服务端使表情 {name} {active}")
        return {"ok": ok, "name": name}

    def get_animations(self) -> dict[str, Any]:
        """获取模型可用动画列表

        返回条目含 name（动画名）、file（原文件名）、type（热键类型）。"""
        async def _read() -> dict[str, Any]:
            items = await self._ctx.get_animations()
            if items is None:
                raise McpToolError("未连接 VTS")
            get_logger().info("MCP 服务端获取动画列表")
            return {"animations": items}

        try:
            return self._controller.submit(_read())
        except McpToolError:
            raise
        except Exception as exc:
            get_logger().error("MCP 服务端获取动画列表失败: %s", exc)
            raise McpToolError(f"get_animations 失败: {exc}") from exc

    def use_animation(
        self,
        name: Annotated[str, "动画名"],
    ) -> dict[str, Any]:
        """使用指定的动画

        按名称匹配动画热键并触发播放。"""
        try:
            ok = self._controller.submit(self._ctx.use_animation(name))
        except McpToolError:
            raise
        except ValueError as exc:
            raise McpToolError(str(exc)) from exc
        except Exception as exc:
            get_logger().error("MCP 服务端使用动画失败: %s", exc)
            raise McpToolError(f"use_animation 失败: {exc}") from exc
        get_logger().info(f"MCP 服务端使用动画 {name}")
        return {"ok": ok, "name": name}

    def run_action(
        self,
        action_id: Annotated[
            str, "已加载行动/脚本的 id；提供 tracks 时作为临时编排标识名（不得与已有行动/脚本同名）"
        ],
        tracks: Annotated[
            list[dict[str, Any]] | None,
            "临时轨道编排（vts://actions_schema#/definitions/track），仅轨道部分；轨道/关键帧支持 easing 过渡。\n\n"
            "从当前参数值过渡到目标值：\n"
            "相邻关键帧间按前一帧的 easing 过渡，时长=两帧 t 之差。\n"
            "先在目标帧（值为目标值）之前放置起点帧，value 取当前参数值（可用 list_parameters 获取），使两帧 t 之差等于过渡时长，easing 置于起点帧。",
        ] = None,
    ) -> dict[str, Any]:
        """执行行动

        按 action_id 执行已加载的行动或脚本；提供 tracks 时执行临时编排。接受后立即返回，执行在后台进行。"""
        if tracks is not None:
            if (
                self._ctx.actions.get(action_id) is not None
                or self._ctx.scripts.has(action_id)
            ):
                raise McpToolError(
                    f"临时编排的 action_id 与已有行动/脚本同名: {action_id}"
                )
            target = "__temp__" + action_id
            try:
                ActionData(id=target, tracks=tracks)
            except Exception as exc:
                raise McpToolError(f"tracks 无效: {exc}") from exc
        else:
            target = action_id
            if (
                self._ctx.actions.get(action_id) is None
                and not self._ctx.scripts.has(action_id)
            ):
                raise McpToolError(f"未找到行动或脚本: {action_id}")
            if self._ctx.scripts.has(action_id):
                running = self._ctx.running_script
                if running is not None:
                    raise McpToolError(f"脚本已在运行: {running}")
        future = self._controller.submit_nowait(
            self._ctx.run_action(action_id=action_id, tracks=tracks)
        )
        future.add_done_callback(_log_action_done)
        get_logger().info(f"MCP 服务端执行行动 {target}")
        return {"accepted": True, "action_id": target}

    def restore_parameters(self) -> dict[str, Any]:
        """恢复全部受控参数

        插件停止全部受控参数的重发控制，参数值由 VTS 自行恢复。"""
        try:
            restored = self._controller.submit(self._ctx.restore_all())
        except Exception as exc:
            get_logger().error("MCP 服务端恢复全部受控参数失败: %s", exc)
            raise McpToolError(f"restore_parameters 失败: {exc}") from exc
        get_logger().info(f"MCP 服务端恢复全部受控参数，被恢复的参数: {restored}")
        return {"restored": restored}

    def get_status(self) -> dict[str, Any]:
        """查询当前状态

        返回 VTS 连接状态、进行中的行动（无则为 null）、插件受控参数列表、已加载行动与脚本列表、插件数。"""
        status = self._status.snapshot()
        get_logger().info("MCP 服务端查询当前状态")
        return {
            "vts": status.get("vts", {"state": "STOPPED", "connected": False}),
            "action": status.get("action"),
            "controlled_params": status.get("controlled_params", []),
            "loaded_actions": status.get("loaded_actions", []),
            "scripts": status.get("scripts", []),
            "plugins": status.get("plugins", 0),
        }


def _log_action_done(future: Future[dict[str, Any]]) -> None:
    """记录后台行动执行完成或失败。"""
    try:
        result = future.result()
    except Exception as exc:
        get_logger().error("MCP 服务端后台执行行动失败: %s", exc)
    else:
        get_logger().debug("MCP 服务端后台执行行动成功: %s", result)


def _read_parameters_resource() -> dict[str, Any]:
    """读取 vts://parameters 资源（参数用途释义）。"""
    data = read_json(_RESOURCE_PARAMETERS)
    if data is None:
        raise RuntimeError("资源 parameters.json 缺失或损坏")
    return data


def _read_actions_schema_resource() -> dict[str, Any]:
    """读取 vts://actions_schema 资源（行动编排编写指导）。"""
    data = read_json(_RESOURCE_ACTIONS_SCHEMA)
    if data is None:
        raise RuntimeError("资源 actions.schema.json 缺失或损坏")
    return data
