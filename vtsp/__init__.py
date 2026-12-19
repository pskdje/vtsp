"""VTube Studio 插件包（coovts + zeromcp）。

控制 Live2D 模型行动；提供 --mcp-port 时在同一进程内启动 MCP 服务端。
"""

__version__: str = "0.1.0"
"""包版本号。"""

from .cli import main
from .config import Config
from .core import PluginCore

__all__: list[str] = ["__version__", "Config", "PluginCore", "main"]
"""公开导出列表。"""
