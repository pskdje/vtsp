"""子进程运行形式：脚本与插件共享的线协议与进程管理。

子进程主要服务于非 Python 语言；Python 模块/脚本默认进程内运行，
--force-subprocess 可强制走子进程形式。
"""

from .manager import SubprocessManager, SubprocessManager as SubprocessManager

__all__: list[str] = ["SubprocessManager"]
"""公开导出列表。"""
