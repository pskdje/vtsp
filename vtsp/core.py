"""插件核心：生命周期装配根。

按顺序装配：内置插件 → 静态行动 → 行动编排脚本 → 其余插件 → VTSClient → MCP → UI，随后常驻等待退出请求；终止逆序。
"""

import asyncio
from pathlib import Path
from typing import Any, Callable

from .actions import ActionRunner, ActionStore
from .config import DEFAULT_CONFIG_PATH, Config
from .context import DefaultContext
from .controller import Controller
from .generators import GeneratorRegistry
from .logging_util import get_logger
from .mcp.server import McpServerBridge
from .modelstate import ModelStateMonitor
from .plugins import OwnedContext, PluginBase, PluginManager, RandomGenPlugin, TransitionsPlugin
from .scripts import ScriptManager
from .models import AfterCall
from .status import StatusView
from .transitions import TransitionRegistry
from .vtsclient import VTSClient

_BUILTIN_PLUGINS: tuple[type[PluginBase], ...] = (RandomGenPlugin, TransitionsPlugin)
"""内置插件类清单（启动最先加载、终止最后卸载；新增内置插件在此追加）。"""


class PluginCore:
    """插件核心：装配全部组件并管理生命周期。

    config: 程序配置

    config_path: 配置文件路径（认证 token 回写用）

    ui_factory: UI 工厂，装配完成后调用并传入本核心，返回 UI 或 None
    """

    def __init__(
        self,
        config: Config,
        *,
        config_path: str | Path | None = None,
        ui_factory: Callable[[PluginCore], Any | None] | None = None,
    ) -> None:
        self.config = config
        self.config_path: Path = (
            Path(config_path) if config_path else DEFAULT_CONFIG_PATH
        )
        self.status = StatusView()
        self.controller = Controller()
        self.generators = GeneratorRegistry()
        self.transitions = TransitionRegistry()
        self.store = ActionStore()
        self.ctx: DefaultContext | None = None
        self.vts: VTSClient | None = None
        self.runner: ActionRunner | None = None
        self.scripts: ScriptManager | None = None
        self.plugins: PluginManager | None = None
        self.mcp: McpServerBridge | None = None
        self.model_state: ModelStateMonitor | None = None
        self.ui: Any | None = None
        self._ui_factory = ui_factory
        self._builtin: list[tuple[PluginBase, OwnedContext]] = []
        self._shutdown: asyncio.Event | None = None

    async def start(self) -> None:
        """按生命周期顺序装配并启动全部组件（常驻直至请求退出）。"""
        cfg = self.config
        self._shutdown = asyncio.Event()
        self.controller.bind(asyncio.get_running_loop())
        get_logger().info("插件核心启动")
        get_logger().debug(
            "配置: vts=%s:%s token=%s mcp=%s:%s 行动=%s 脚本=%s 插件=%s",
            cfg.vts.host,
            cfg.vts.port,
            "已设置" if cfg.token else "未设置",
            cfg.mcp.host,
            cfg.mcp.port,
            len(cfg.actions),
            len(cfg.scripts),
            len(cfg.plugins),
        )
        vts = VTSClient(
            host=cfg.vts.host,
            port=cfg.vts.port,
            token=cfg.token,
            plugin_name=cfg.plugin.get("name", "vtsp"),
            plugin_developer=cfg.plugin.get("developer", ""),
            status=self.status,
        )
        vts.set_token_sink(self._save_token)
        self.vts = vts
        self.runner = ActionRunner(
            vts,
            self.generators,
            transitions=self.transitions,
            resend_interval=cfg.resend_interval,
            status=self.status,
            after_caller=self._run_after,
        )
        self.scripts = ScriptManager(
            None,
            interpreters=cfg.interpreters,
            force_subprocess=cfg.force_subprocess,
        )
        self.ctx = DefaultContext(
            vts,
            self.runner,
            self.store,
            self.scripts,
            self.generators,
            self.transitions,
            self.status,
            allow_request_shutdown=cfg.allow_request_shutdown,
            shutdown=self.request_shutdown,
        )
        self.scripts.bind(self.ctx)
        self.plugins = PluginManager(
            self.ctx,
            interpreters=cfg.interpreters,
            force_subprocess=cfg.force_subprocess,
            status=self.status,
        )
        self.ctx.bind_plugins(self.plugins)
        # 内置插件：最先加载
        for cls in _BUILTIN_PLUGINS:
            plugin = cls()
            owned = OwnedContext(self.ctx, owner=plugin.name)
            await plugin.load(owned)
            self._builtin.append((plugin, owned))
            get_logger().info("内置插件已加载: %s", plugin.name)
        # 静态行动
        for path in cfg.actions:
            try:
                self.store.load_file(path)
            except ValueError as exc:
                get_logger().error("行动数据加载失败: %s (%s)", path, exc)
        # 行动编排脚本
        for path in cfg.scripts:
            try:
                await self.scripts.register(path)
            except Exception as exc:
                get_logger().error("脚本注册失败: %s (%s)", path, exc)
        self._publish_lists()
        # VTS
        await vts.start()
        # 模型实时状态监听
        self.model_state = ModelStateMonitor(self.ctx, vts, self.status)
        await self.model_state.start()
        # 其余插件
        for path in cfg.plugins:
            try:
                await self.plugins.load(path)
            except Exception as exc:
                get_logger().error("插件加载失败: %s (%s)", path, exc)
        # MCP
        if cfg.mcp.port > 0:
            self.mcp = McpServerBridge(self.controller, self.ctx, self.status, vts)
            self.mcp.start(cfg.mcp.host, cfg.mcp.port)
        # UI
        if self._ui_factory is not None:
            ui = self._ui_factory(self)
            if ui is not None:
                self.ui = ui
                ui.start()
        get_logger().info("插件核心装配完成")
        await self._shutdown.wait()
        get_logger().info("收到退出请求")

    async def stop(self) -> None:
        """逆序停止全部组件（任何一步失败均记录并继续）。"""
        # UI
        if self.ui is not None:
            try:
                self.ui.stop()
            except Exception as exc:
                get_logger().error("UI 停止失败: %s", exc)
            self.ui = None
        # MCP
        if self.mcp is not None:
            try:
                self.mcp.stop()
            except Exception as exc:
                get_logger().error("MCP 停止失败: %s", exc)
            self.mcp = None
        # 模型实时状态监听
        if self.model_state is not None:
            try:
                await self.model_state.stop()
            except Exception as exc:
                get_logger().error("模型状态监听停止失败: %s", exc)
            self.model_state = None
        # 归还全部受控参数
        if self.runner is not None:
            try:
                await self.runner.restore_all()
            except Exception as exc:
                get_logger().error("归还参数失败: %s", exc)
        # VTS
        if self.vts is not None:
            try:
                await self.vts.stop()
            except Exception as exc:
                get_logger().error("VTS 停止失败: %s", exc)
            self.vts = None
        # 其余插件
        if self.plugins is not None:
            try:
                await self.plugins.unload_all()
            except Exception as exc:
                get_logger().error("插件卸载失败: %s", exc)
        # 内置插件：最后卸载
        for plugin, owned in reversed(self._builtin):
            try:
                await plugin.unload()
            except Exception as exc:
                get_logger().error("内置插件卸载失败: %s (%s)", plugin.name, exc)
            for _event_name, disposable in owned.subscriptions:
                try:
                    await disposable.dispose()
                    get_logger().info("内置插件事件监听已清除: %s", plugin.name)
                except Exception as exc:
                    get_logger().error(
                        "内置插件事件监听清除失败: %s (%s)", plugin.name, exc
                    )
            for key in owned.keys:
                if self.ctx.unregister_extension(key):
                    get_logger().info("内置插件扩展已清除: %s", key)
        self._builtin.clear()
        # 脚本/子进程停止
        if self.scripts is not None:
            try:
                await self.scripts.stop_all()
            except Exception as exc:
                get_logger().error("脚本停止失败: %s", exc)
        # 静态编排卸载
        self.store.clear()
        # 执行器停止（取消重发任务）
        if self.runner is not None:
            try:
                await self.runner.stop()
            except Exception as exc:
                get_logger().error("执行器停止失败: %s", exc)
            self.runner = None
        self.controller.stop()
        get_logger().info("插件核心已停止")

    def request_shutdown(self) -> None:
        """请求退出（供 UI 按键等经控制器提交）。"""
        if self._shutdown is not None:
            self._shutdown.set()

    def _publish_lists(self) -> None:
        """发布已加载行动与脚本列表到状态视图。"""
        self.status.update(
            loaded_actions=self.store.list(),
            scripts=self.scripts.list() if self.scripts is not None else [],
        )

    async def _run_after(self, call: AfterCall) -> None:
        """行动结束后的后续调用：按目标类型分派到行动/表情/动画。"""
        if self.ctx is None:
            raise RuntimeError("上下文未就绪，无法执行行动结束后的调用")
        if call.action is not None:
            await self.ctx.run_action(action_id=call.action)
        elif call.expression is not None:
            await self.ctx.use_expression(call.expression)
        elif call.animation is not None:
            await self.ctx.use_animation(call.animation)

    def _save_token(self, token: str) -> None:
        """回写认证 token 到配置文件（明文，不回显日志）。"""
        persist = self.config.persist()
        persist.token = token
        try:
            persist.save(self.config_path)
        except OSError as exc:
            get_logger().exception("认证 token 回写失败: %s", exc)
            return
        get_logger().info("认证 token 已写入配置: %s", self.config_path)
