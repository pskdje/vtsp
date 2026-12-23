"""命令行入口：argparse 解析、配置装配、启动/停止插件核心。

优先级：默认 < config < CLI。
"""

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any, Callable

from . import __version__, ui
from .config import DEFAULT_CONFIG_PATH, Config, McpConfig, VtsConfig
from .core import PluginCore
from .logging_util import get_logger, setup
from .terminal import is_terminal

_LOG_LEVELS: tuple[str, ...] = ("debug", "info", "warning", "error")
"""控制台日志等级可选项。"""


def build_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="vtsp",
        description=(
            "VTube Studio 插件（coovts + zeromcp）：控制 Live2D 模型行动，"
            "提供 --mcp-port 时在同一进程内启动 MCP 服务端供 AI 控制。"
        ),
    )
    parser.add_argument(
        "-vh", "--vts-host", default=None, help="VTS WebSocket 主机（默认 localhost）"
    )
    parser.add_argument(
        "-vp", "--vts-port", type=int, default=None,
        help="VTS WebSocket 端口（默认 8001）",
    )
    parser.add_argument(
        "-mp", "--mcp-port", type=int, default=None,
        help="MCP 服务端监听端口（提供才启动）",
    )
    parser.add_argument(
        "-mh", "--mcp-host", default=None, help="MCP 监听地址（默认 127.0.0.1）"
    )
    parser.add_argument(
        "-c", "--config", default=None, help="配置文件路径（默认工作目录 config.json）"
    )
    parser.add_argument(
        "-a", "--actions", nargs="+", action="extend", default=None, metavar="FILE",
        help="启动时加载的静态编排数据文件（可多次）",
    )
    parser.add_argument(
        "-s", "--script", nargs="+", action="extend", default=None, metavar="FILE",
        help="注册的行动编排脚本文件（可多次）",
    )
    parser.add_argument(
        "-p", "--plugin", nargs="+", action="extend", default=None, metavar="PATH",
        help="启动时加载的插件路径（可多次）",
    )
    parser.add_argument(
        "--ui", choices=ui.names(), default=None,
        help="界面类型（默认 log）",
    )
    parser.add_argument(
        "-l", "--log", nargs="?", const="vtsp.log", default=None, metavar="PATH",
        help="写日志文件；PATH 缺省为工作目录 vtsp.log",
    )
    parser.add_argument(
        "-ll", "--ui-log-level", choices=_LOG_LEVELS, default=None,
        help="UI 中日志显示等级（默认 info）",
    )
    parser.add_argument(
        "-rs", "--resend-interval", type=float, default=None,
        help="参数重发周期秒数（默认 0.1，满足 VTS ≥1Hz 要求）",
    )
    parser.add_argument(
        "-fs", "--force-subprocess", action="store_true",
        help=".py 脚本/插件强制走子进程形式",
    )
    parser.add_argument(
        "--deny-request-shutdown", action="store_true",
        help="禁止上下文请求退出",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """程序入口：解析参数、装配配置、运行事件循环。"""
    logger = get_logger()
    parser = build_parser()
    args = parser.parse_args(argv)
    config_path = Path(args.config) if args.config else DEFAULT_CONFIG_PATH
    config_created = not config_path.exists()
    try:
        base = Config.load(config_path)
    except ValueError as exc:
        logger.exception("配置加载失败")
        print(f"配置加载失败: {exc}", file=sys.stderr)
        return 2
    # CLI 覆盖（优先级：默认 < config < CLI；CLI 值只属运行视图，不入持久层）
    updates: dict[str, object] = {}
    if args.vts_host is not None or args.vts_port is not None:
        vts = VtsConfig(host=base.vts.host, port=base.vts.port)
        if args.vts_host is not None:
            vts.host = args.vts_host
        if args.vts_port is not None:
            vts.port = args.vts_port
        updates["vts"] = vts
    if args.mcp_port is not None or args.mcp_host is not None:
        mcp = McpConfig(host=base.mcp.host, port=base.mcp.port)
        if args.mcp_port is not None:
            mcp.port = args.mcp_port
        if args.mcp_host is not None:
            mcp.host = args.mcp_host
        updates["mcp"] = mcp
    if args.actions is not None:
        updates["actions"] = list(args.actions)
    if args.script is not None:
        updates["scripts"] = list(args.script)
    if args.plugin is not None:
        updates["plugins"] = list(args.plugin)
    if args.ui is not None:
        updates["ui"] = args.ui
    if args.ui_log_level is not None:
        updates["ui_log_level"] = args.ui_log_level
    if args.resend_interval is not None:
        updates["resend_interval"] = args.resend_interval
    if args.force_subprocess:
        updates["force_subprocess"] = True
    if args.deny_request_shutdown:
        updates["allow_request_shutdown"] = False
    if args.log is not None:
        updates["log"] = args.log
    cfg = base.overlay(updates)
    # 日志装配
    try:
        gui_mode = cfg.ui == "gui" and is_terminal(sys.stdout)
        setup(cfg.ui_log_level, cfg.log or None, console=not gui_mode)
    except ValueError as exc:
        print(f"日志等级无效: {exc}", file=sys.stderr)
        return 2
    if config_created:
        logger.info("配置文件不存在，已创建默认配置: %s", config_path)
    logger.info("vtsp %s 启动", __version__)
    logger.info("配置文件: %s", config_path)
    logger.debug(
        "配置: vts=%s:%s mcp=%s:%s ui=%s 日志等级=%s 日志文件=%s",
        cfg.vts.host,
        cfg.vts.port,
        cfg.mcp.host,
        cfg.mcp.port,
        cfg.ui,
        cfg.ui_log_level,
        cfg.log or "无",
    )
    core = PluginCore(cfg, config_path=config_path, ui_factory=_ui_factory(cfg))
    try:
        return asyncio.run(_run(core))
    except KeyboardInterrupt:
        # asyncio.run 已取消主任务，_run 的 finally 已执行清理
        return 0


async def _run(core: PluginCore) -> int:
    """事件循环内运行核心（启动、常驻、清理）。"""
    try:
        await core.start()
    except asyncio.CancelledError:
        get_logger().info("收到中断，正在退出…")
    except Exception as exc:
        get_logger().exception("启动失败: %s", exc)
        return 1
    finally:
        try:
            await core.stop()
        except Exception as exc:
            get_logger().exception("退出清理失败: %s", exc)
    get_logger().info("已退出")
    return 0


def _ui_factory(cfg: Config) -> Callable[[PluginCore], Any | None]:
    """按配置构建 UI 工厂（统一经 vtsp.ui.create_ui 创建）。"""

    def factory(core: PluginCore) -> Any | None:
        return ui.create_ui(cfg.ui, core)

    return factory
