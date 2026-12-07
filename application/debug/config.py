# -*- coding: utf-8 -*-
"""本机白盒调试配置加载器（从外部 JSON 读取，不含硬编码本机路径）。"""
import json
import os
from pathlib import Path
import sys

_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_PATH = _ROOT / "project" / "debug_host.json"
_TUPLE_KEYS = ("DAP_VIDPID",)


def _load_host_config():
    raw_path = os.environ.get("MENGXI_DEBUG_CONFIG")
    cfg_path = Path(raw_path).expanduser().resolve() if raw_path else _DEFAULT_PATH
    if not cfg_path.is_file():
        return {}
    data = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    for key in _TUPLE_KEYS:
        if isinstance(data.get(key), list):
            data[key] = tuple(data[key])
    return data


globals().update(_load_host_config())
CONFIG = sys.modules[__name__]
