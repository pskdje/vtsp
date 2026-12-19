"""行动编排脚本：更强大的编排方案，经中间层有限访问上下文环境。"""

from .manager import ScriptContext, ScriptInfo, ScriptManager, ScriptManager as ScriptManager

__all__: list[str] = ["ScriptManager", "ScriptContext", "ScriptInfo"]
"""公开导出列表。"""
