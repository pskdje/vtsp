"""演示插件：注册示例扩展并订阅动画事件（兼容模块与子进程两种形式）。"""

from vtsp.plugins import PluginBase


class DemoPlugin(PluginBase):
    """演示插件：注册示例扩展并订阅动画事件。"""

    name: str = "demo_plugin"
    version: str = "0.1.0"
    description: str = "演示插件：注册示例扩展并订阅动画事件"

    async def load(self, ctx) -> None:
        """注册示例扩展并订阅 ModelAnimationEvent 事件。

        ctx: 完整上下文环境
        """
        ctx.register_extension("demo_plugin:hello", {"hello": "demo_plugin"})

        async def _on_animation(data) -> None:
            """动画事件处理器（经打印信息输出，两种形式通用）。"""
            ctx.log(
                "动画事件: %s %s"
                % (
                    data.get("animationEventType"),
                    data.get("animationName"),
                )
            )

        ctx.subscribe_event("ModelAnimationEvent", _on_animation)

    async def unload(self) -> None:
        """清理（扩展键与事件监听由 PluginManager 统一清除）。"""
        return None