"""配置文件模型与读写。

config.json 默认位于进程工作目录，文件不存在则新建默认配置；
可用 -c 指定其他路径。优先级：默认 < config < CLI。
"""

import copy
import json
from dataclasses import dataclass, field
from pathlib import Path

from .logging_util import get_logger

DEFAULT_CONFIG_PATH: Path = Path.cwd() / "config.json"
"""默认配置文件路径（进程工作目录）。"""


@dataclass
class VtsConfig:
    """VTS WebSocket 连接配置。"""

    host: str = "localhost"
    port: int = 8001


@dataclass
class McpConfig:
    """MCP 服务端监听配置。"""

    host: str = "127.0.0.1"
    port: int = 0


@dataclass
class Config:
    """程序配置。"""

    token: str = ""
    plugin: dict[str, str] = field(
        default_factory=lambda: {"name": "vtsp", "developer": "DeepSeek"}
    )
    vts: VtsConfig = field(default_factory=VtsConfig)
    mcp: McpConfig = field(default_factory=McpConfig)
    actions: list[str] = field(default_factory=list)
    scripts: list[str] = field(default_factory=list)
    plugins: list[str] = field(default_factory=list)
    interpreters: dict[str, str] = field(
        default_factory=lambda: {".js": "node", ".lua": "lua"}
    )
    log: str = ""
    resend_interval: float = 0.1
    ui: str = "log"
    ui_log_level: str = "info"
    force_subprocess: bool = False
    allow_request_shutdown: bool = True

    _persist: "Config | None" = field(default=None, init=False, repr=False, compare=False)
    """持久基线（运行视图指向的持久层；自身为 None）。"""

    def overlay(self, updates: dict[str, object]) -> Config:
        """返回运行视图：浅拷贝自身并将 updates 键覆盖到副本，持久基线指向自身。"""
        view = copy.copy(self)
        view._persist = self
        for key, value in updates.items():
            setattr(view, key, value)
        return view

    def persist(self) -> Config:
        """返回持久层对象（_persist 为空时返回自身）。"""
        return self._persist or self

    def to_dict(self) -> dict[str, object]:
        """转换为字典。"""
        return {
            "token": self.token,
            "plugin": dict(self.plugin),
            "vts": {"host": self.vts.host, "port": self.vts.port},
            "mcp": {"host": self.mcp.host, "port": self.mcp.port},
            "actions": list(self.actions),
            "scripts": list(self.scripts),
            "plugins": list(self.plugins),
            "interpreters": dict(self.interpreters),
            "log": self.log,
            "resend_interval": self.resend_interval,
            "ui": self.ui,
            "ui_log_level": self.ui_log_level,
            "force_subprocess": self.force_subprocess,
            "allow_request_shutdown": self.allow_request_shutdown,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> Config:
        """从字典构建配置（未知键忽略，缺省键用默认值）。"""
        cfg = cls()
        if isinstance(data.get("token"), str):
            cfg.token = data["token"]
        if isinstance(data.get("plugin"), dict):
            cfg.plugin = {
                str(k): str(v) for k, v in data["plugin"].items() if isinstance(v, str)
            }
        if isinstance(data.get("vts"), dict):
            vts = data["vts"]
            if isinstance(vts.get("host"), str):
                cfg.vts.host = vts["host"]
            if isinstance(vts.get("port"), int) and not isinstance(vts["port"], bool):
                cfg.vts.port = vts["port"]
        if isinstance(data.get("mcp"), dict):
            mcp = data["mcp"]
            if isinstance(mcp.get("host"), str):
                cfg.mcp.host = mcp["host"]
            if isinstance(mcp.get("port"), int) and not isinstance(mcp["port"], bool):
                cfg.mcp.port = mcp["port"]
        if isinstance(data.get("actions"), list):
            cfg.actions = [str(x) for x in data["actions"] if isinstance(x, str)]
        if isinstance(data.get("scripts"), list):
            cfg.scripts = [str(x) for x in data["scripts"] if isinstance(x, str)]
        if isinstance(data.get("plugins"), list):
            cfg.plugins = [str(x) for x in data["plugins"] if isinstance(x, str)]
        if isinstance(data.get("interpreters"), dict):
            cfg.interpreters = {
                str(k): str(v)
                for k, v in data["interpreters"].items()
                if isinstance(k, str) and isinstance(v, str)
            }
        if isinstance(data.get("resend_interval"), (int, float)) and not isinstance(
            data["resend_interval"], bool
        ):
            cfg.resend_interval = float(data["resend_interval"])
        if isinstance(data.get("ui"), str):
            cfg.ui = data["ui"]
        if isinstance(data.get("ui_log_level"), str):
            cfg.ui_log_level = data["ui_log_level"]
        if isinstance(data.get("log"), str):
            cfg.log = data["log"]
        if isinstance(data.get("force_subprocess"), bool):
            cfg.force_subprocess = data["force_subprocess"]
        if isinstance(data.get("allow_request_shutdown"), bool):
            cfg.allow_request_shutdown = data["allow_request_shutdown"]
        return cfg

    @classmethod
    def load(cls, path: str | Path) -> Config:
        """从文件加载配置；文件不存在则新建默认配置。"""
        p = Path(path)
        get_logger().debug("读取配置文件: %s", p)
        if not p.exists():
            cfg = cls()
            cfg.save(p)
            return cfg
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"配置文件解析失败: {p}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"配置文件格式错误: {p}")
        return cls.from_dict(data)

    def save(self, path: str | Path) -> None:
        """保存配置到文件。"""
        p = Path(path)
        get_logger().debug("写入配置文件: %s", p)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent="\t"),
            encoding="utf-8",
        )
