"""演示行动编排脚本（模块形式）。

经中间层 ScriptContext 有限访问上下文：取快照、设参数、归还、
获取表情/动画列表。
"""


async def run(ctx):
    """运行脚本。

    ctx: 脚本中间层（有限访问上下文）
    """
    snapshot = await ctx.get_snapshot_parameters(["MouthSmile"])
    ok = await ctx.set_parameters(
        [{"name": "MouthSmile", "value": 0.5, "weight": 1.0}]
    )
    if ok:
        await ctx.return_parameters(["MouthSmile"])
    animations = await ctx.get_animations()
    expressions = await ctx.get_expressions()
    ctx.log(f"动画 {len(animations or [])} 个，表情 {len(expressions or [])} 个")
    return {
        "snapshot": snapshot,
        "set": ok,
        "animations": animations,
        "expressions": expressions,
    }