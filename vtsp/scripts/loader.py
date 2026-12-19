"""脚本 Python 模块形式加载。

进程内以 importlib 加载脚本模块，调用其 run(ctx)，用完后卸载模块。
"""

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any


class ScriptLoader:
    """Python 模块形式脚本加载器。"""

    def __init__(self) -> None:
        self._loaded: dict[str, Any] = {}

    def load(self, path: str | Path) -> tuple[str, Any]:
        """加载脚本模块，返回 (模块名, 模块对象)。

        path: 脚本文件路径
        """
        p = Path(path).resolve()
        name = "_vtsp_script_" + re.sub(r"[^A-Za-z0-9_]", "_", str(p))
        spec = importlib.util.spec_from_file_location(name, p)
        if spec is None or spec.loader is None:
            raise ImportError(f"无法加载脚本: {p}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        self._loaded[name] = module
        return name, module

    def unload(self, name: str) -> None:
        """卸载脚本模块。"""
        self._loaded.pop(name, None)
        sys.modules.pop(name, None)
