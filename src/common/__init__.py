# -*- coding: utf-8 -*-
"""common 中立层：零协议、零画像的共用基础模块。"""
import importlib

_LAZY = {
    "snap_diff": "snapdiff",
    "guard_argv": "cli",
    "profile": "profile",      # 模块本身
    "machspec": "machspec",    # 本机调试配置槽
    "cardslot": "cardslot",    # Slot 机制
    "jsonc": "jsonc",          # 带注释 JSON 读取
    "runlog": "runlog",        # 统一日志
    "winpnp": "winpnp",        # Windows 设备树查询
}


def __getattr__(name):
    """PEP 562 惰性再导出: `from common import profile` / `common.machspec` 都可,
    且不触发 runpy 的 "found in sys.modules" 警告(照 swdbg/__init__.py 的样)。

    ⚠ 回退规则: `_LAZY` 的 value 是**模块名**, 默认要取该模块里**同名**的属性。
    但 `"profile": "profile"` 这种"名字就是模块名"的条目在模块里没有同名属性 —— 这时给**模块本身**。
    """
    mod = _LAZY.get(name)
    if mod is None:
        raise AttributeError("module 'common' has no attribute %r" % name)
    m = importlib.import_module("common.%s" % mod)
    value = getattr(m, name, None)
    if value is None:
        if mod != name:
            raise AttributeError("common.%s has no attribute %r (_LAZY 写错了?)" % (mod, name))
        value = m
    globals()[name] = value
    return value
