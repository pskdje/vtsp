"""行动编排脚本管理。

统一脚本的 Python 模块与子进程两种形式：.py 且非强制 → 模块形式（进程内）；
否则 → 子进程形式。脚本 id = 文件名（无扩展名）；与静态行动 id 冲突时
保留静态并告警。需要时加载、用完即卸载。脚本经后台任务运行，可停止。
"""

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..logging_util import get_logger
from ..subprocess.manager import SubprocessManager
from ..subprocess.protocol import MODE_SCRIPT, RpcRegistry, register_context_methods
from .loader import ScriptLoader
from ..context import Context

_STOP_TIMEOUT: float = 5.0
"""脚本停止等待超时（秒）：取消任务后等待其结束的最长时间。"""

class ScriptInfo:
    """脚本信息。

    id: 脚本 id（文件名无扩展名）

    path: 文件路径

    form: module（模块形式）或 subprocess（子进程形式）
    """

    def __init__(self, id: str, path: str, form: str) -> None:
        self.id: str = id
        self.path: str = path
        self.form: str = form


class ScriptManager:
    """脚本管理器。

    ctx: 上下文环境（供中间层转发）

    interpreters: 扩展名→解释器映射

    force_subprocess: 强制 .py 也走子进程形式

    subprocess: 子进程管理器（可注入，默认新建）
    """

    def __init__(
        self,
        ctx: Context,
        *,
        interpreters: dict[str, str] | None = None,
        force_subprocess: bool = False,
        subprocess: SubprocessManager | None = None,
    ) -> None:
        self._ctx = ctx
        self._force = force_subprocess
        self._loader = ScriptLoader()
        self._subprocess = subprocess or SubprocessManager(interpreters)
        self._scripts: dict[str, ScriptInfo] = {}
        self._proc_ids: dict[str, str] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        """运行中的脚本任务表（模块/子进程形式统一登记）。"""
        self._on_done: Callable[[str], None] | None = None
        """脚本完成回调（由上下文环境装配时注入）。"""

    def set_done_callback(self, cb: Callable[[str], None]) -> None:
        """注入脚本完成回调。

        cb: 脚本运行结束后调用，参数为脚本 id
        """
        self._on_done = cb

    def bind(self, ctx: Context) -> None:
        """绑定上下文环境（若构造时未就绪，装配完成后补齐）。

        ctx: 上下文环境
        """
        self._ctx = ctx

    async def register(self, path: str | Path) -> str:
        """注册脚本，返回脚本 id（需要时加载、用完即卸载）。

        path: 脚本文件路径
        """
        p = Path(path).resolve()
        script_id = p.stem
        if self._ctx.actions.get(script_id) is not None:
            get_logger().warning(
                "脚本 id 与静态行动冲突，保留静态并忽略脚本: %s", script_id
            )
            return script_id
        self._scripts[script_id] = ScriptInfo(script_id, str(p), "module")
        get_logger().info("脚本注册: %s (%s)", script_id, p)
        return script_id

    async def unregister(self, script_id: str) -> None:
        """注销脚本（运行中先停止）。"""
        if script_id in self._tasks:
            await self.stop(script_id)
        info = self._scripts.pop(script_id, None)
        if info is None:
            return
        get_logger().info("脚本注销: %s", script_id)

    async def start(self, script_id: str) -> dict[str, Any]:
        """后台启动脚本（登记任务后立即返回），返回运行状态。

        script_id: 已注册的脚本 id
        """
        info = self._scripts.get(script_id)
        if info is None:
            raise ValueError(f"脚本未注册: {script_id}")
        if script_id in self._tasks or script_id in self._proc_ids:
            raise ValueError(f"脚本已在运行: {script_id}")
        task = asyncio.create_task(self._run_tracked(info))
        self._tasks[script_id] = task
        task.add_done_callback(lambda _t, sid=script_id: self._finish(sid))
        get_logger().info("脚本后台启动: %s", script_id)
        return {"status": "running", "action_id": script_id}

    async def _run_tracked(self, info: ScriptInfo) -> dict[str, Any]:
        """按脚本形式运行（后台任务体；异常记日志不向外抛）。"""
        try:
            if Path(info.path).suffix.lower() == ".py" and not self._force:
                return await self._run_module(info)
            return await self._run_subprocess(info)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            get_logger().exception("脚本运行失败: %s (%s)", info.id, exc)
            await self._ctx.restore_all()
            return {"ok": False, "error": str(exc)}

    def _finish(self, script_id: str) -> None:
        """脚本任务结束清理并通知完成回调。"""
        self._tasks.pop(script_id, None)
        self._proc_ids.pop(script_id, None)
        if self._on_done is not None:
            self._on_done(script_id)

    async def stop(self, script_id: str) -> bool:
        """停止运行中的脚本，返回是否存在运行。

        模块形式取消任务并等待其结束（超时告警不阻塞）；子进程形式终止子进程。

        script_id: 已注册的脚本 id
        """
        task = self._tasks.get(script_id)
        if task is None:
            return False
        proc_id = self._proc_ids.pop(script_id, None)
        if proc_id is not None:
            await self._subprocess.terminate(proc_id)
        if not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(task, _STOP_TIMEOUT)
            except asyncio.CancelledError:
                pass
            except asyncio.TimeoutError:
                get_logger().warning("脚本停止超时: %s", script_id)
        get_logger().info("脚本停止: %s", script_id)
        return True

    def running(self) -> str | None:
        """当前正在运行的脚本 id（脚本互斥，最多一个；无则 None）。"""
        for script_id in self._tasks:
            return script_id
        return None

    async def _run_module(self, info: ScriptInfo) -> dict[str, Any]:
        """模块形式运行（进程内，经受限中间层）。"""
        name, module = self._loader.load(info.path)
        try:
            run_fn = getattr(module, "run", None)
            if not callable(run_fn):
                raise ValueError(f"脚本模块需定义 run(ctx): {info.path}")
            result = await run_fn(ScriptContext(self._ctx, script_id=info.id))
            return {"ok": True, "result": result}
        finally:
            self._loader.unload(name)

    async def _run_subprocess(self, info: ScriptInfo) -> dict[str, Any]:
        """子进程形式运行（模式握手 → call("run") → 终止）。"""
        registry = RpcRegistry()
        register_context_methods(registry, self._ctx, mode=MODE_SCRIPT)
        proc_id = await self._subprocess.spawn(
            info.path, MODE_SCRIPT, registry=registry
        )
        self._proc_ids[info.id] = proc_id
        try:
            return await self._subprocess.call(proc_id, "run")
        finally:
            self._proc_ids.pop(info.id, None)
            await self._subprocess.terminate(proc_id)

    async def stop_all(self) -> None:
        """停止全部脚本运行并清空注册。"""
        for script_id in list(self._tasks):
            await self.stop(script_id)
        self._scripts.clear()

    def list(self) -> list[str]:
        """已注册脚本 id 列表。"""
        return sorted(self._scripts)

    def get(self, script_id: str) -> ScriptInfo | None:
        """按 id 获取脚本信息。"""
        return self._scripts.get(script_id)

    def has(self, script_id: str) -> bool:
        """脚本是否已注册。"""
        return script_id in self._scripts


class ScriptContext:
    """脚本中间层（有限访问上下文）。

    get_snapshot_parameters: 获取快照参数

    set_parameters: 设置参数

    transition_parameters: 指定时长过渡到目标值

    return_parameters: 归还参数

    get_expressions: 获取表情列表

    use_expression: 调用表情

    get_animations: 获取动画列表

    use_animation: 调用动画

    log: 打印信息（DEBUG 级别）

    generators: 只读生成器访问
    """

    def __init__(self, ctx: Context, *, script_id: str | None = None) -> None:
        self._ctx = ctx
        self._script_id = script_id
        self.generators = _GeneratorsProxy(ctx)

    async def get_snapshot_parameters(
        self, names: list[str] | None = None
    ) -> dict[str, float] | None:
        """获取快照参数。

        names: 参数名过滤列表，缺省返回全部
        """
        return await self._ctx.get_snapshot_parameters(names)

    async def set_parameters(self, items: list[dict[str, Any]]) -> bool:
        """设置参数，返回是否成功。

        items: 参数目标列表（对象或字典）
        """
        return await self._ctx.set_parameters(items)

    async def transition_parameters(
        self, items: list[dict[str, Any]]
    ) -> None:
        """指定时长从当前受控值过渡到目标值（未受控/参数非法抛 ValueError）。

        items: 每项 {name, value, weight?, duration, easing?}
        """
        await self._ctx.transition_parameters(items)

    async def return_parameters(self, names: list[str]) -> None:
        """归还参数。

        names: 要归还的参数名列表
        """
        await self._ctx.return_parameters(names)

    async def get_expressions(self) -> list[dict[str, Any]] | None:
        """获取表情列表（name 去扩展名）。"""
        return await self._ctx.get_expressions()

    async def use_expression(self, name: str, *, active: bool = True) -> bool:
        """调用表情（激活/停用）。

        name: 表情名（去扩展名）

        active: True=激活，False=停用
        """
        return await self._ctx.use_expression(name, active=active)

    async def get_animations(self) -> list[dict[str, Any]] | None:
        """获取动画列表（name 去扩展名）。"""
        return await self._ctx.get_animations()

    async def use_animation(self, name: str) -> bool:
        """调用动画（经热键触发）。

        name: 动画名（去扩展名）
        """
        return await self._ctx.use_animation(name)

    def log(self, message: str) -> None:
        """打印信息。"""
        if self._script_id:
            get_logger().debug("[脚本 %s] %s", self._script_id, message)
        else:
            get_logger().debug("%s", message)


class _GeneratorsProxy:
    """只读生成器代理。"""

    def __init__(self, ctx: Context) -> None:
        self._ctx = ctx

    async def names(self) -> list[str]:
        """生成器名列表。"""
        return self._ctx.generators.names()

    async def sample(self, name: str, config: dict[str, Any] | None = None) -> float:
        """采样生成器。"""
        return self._ctx.generators.sample(name, config or {})
