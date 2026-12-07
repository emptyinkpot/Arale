# -*- coding: utf-8 -*-
"""通用配置槽：表项目配置（profile）与本机调试配置（machspec）。"""
import importlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

__all__ = ["Slot", "resolve_in", "load_profile_json", "profile", "machspec"]


def resolve_in(pdir, rel):
    if not rel:
        return None
    s = str(rel)
    if os.path.isabs(s):
        return os.path.normpath(s)
    return os.path.normpath(os.path.join(pdir, s))


def load_profile_json(path):
    """从表项目 meta.json 加载表配置，支持双芯（af_manage/af_meter）及自定义 chips 映射。"""
    path = Path(path).resolve()
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    table = data["table"]
    address = bytes.fromhex(table["addr_645"])
    tail = bytes.fromhex(table["server_tail_hex"])
    if len(address) != 6 or len(tail) != 7:
        raise ValueError("表号应为6字节，698地址尾部应为7字节")
    chip_af = {}
    raw_chips = table.get("chips")
    if isinstance(raw_chips, dict) and raw_chips:
        for name, value in raw_chips.items():
            if type(value) is not int or not 0 <= value <= 255:
                raise ValueError(f"芯片 {name} AF地址应为0..255整数")
            chip_af[name] = value
    manage = table.get("af_manage")
    meter = table.get("af_meter")
    for value in (v for v in (manage, meter) if v is not None):
        if type(value) is not int or not 0 <= value <= 255:
            raise ValueError("芯片AF地址应为0..255整数")
    if manage is not None:
        chip_af.setdefault("管理芯", manage)
    if meter is not None:
        chip_af.setdefault("计量芯", meter)
    if not chip_af:
        raise ValueError("table 至少需配置 af_manage 或 chips")
    dual = data.get("dualchip", {})
    if manage is not None and dual.get("manage_af", manage) != manage:
        raise ValueError("table与dualchip管理芯AF地址不一致")
    if meter is not None and dual.get("meter_af", meter) != meter:
        raise ValueError("table与dualchip计量芯AF地址不一致")
    default_chip = table.get("default_chip") or ("管理芯" if "管理芯" in chip_af else next(iter(chip_af)))
    fields = dict(data.get("environment", {}))
    if "IWDT_SERV" in fields:
        fields["IWDT_SERV"] = tuple(fields["IWDT_SERV"])
    if "VAR_INFO" in fields:
        fields["VAR_INFO"] = {key: tuple(value) for key, value in fields["VAR_INFO"].items()}
    fields.update(
        TABLE_ADDR=address,
        SERVER_TAIL=tail,
        MANAGE_AF=manage if manage is not None else chip_af.get(default_chip),
        METER_AF=meter,
        CHIP_AF=chip_af,
        DEFAULT_CHIP=default_chip,
        SERIAL_RESPONSE_GAP=data.get("serial", {}).get("response_gap", 0.0),
        __file__=str(path),
        __name__=path.stem,
    )
    return SimpleNamespace(**fields)


class Slot:
    """运行期配置槽：通过字符串默认值惰性加载，避免引擎反向依赖项目配置。"""

    def __init__(self, default_source, label="配置", howto=None):
        self.obj = None
        self.tried = False
        self.last_error = None
        self.default_source = default_source
        self.label = label
        self.howto = howto or "请先调用 configure(...) 装配配置"

    def configure(self, mod):
        self.obj = mod
        self.tried = True
        self.last_error = None

    def clear(self):
        self.obj = None
        self.tried = False
        self.last_error = None

    def set_default_source(self, source):
        self.default_source = source

    def bootstrap(self, source=None):
        if self.obj is not None or self.tried:
            return self.obj
        self.tried = True
        src = self.default_source if source is None else source
        if not src:
            return None
        pkg, attr = src
        try:
            self.obj = getattr(importlib.import_module(pkg), attr)
            self.last_error = None
        except Exception as exc:
            self.obj = None
            self.last_error = f"{type(exc).__name__}: {exc}"
        return self.obj

    def current(self):
        if self.obj is None:
            self.bootstrap()
        if self.obj is None:
            extra = f"（自举错误: {self.last_error}）" if self.last_error else ""
            raise RuntimeError(f"{self.label}未装配：{self.howto}{extra}")
        return self.obj

    def Proxy(self):
        return _Proxy(self)

    def resolve(self, name, default=None):
        rel = self.get(name, None)
        if not rel:
            return default
        f = getattr(self.obj, "__file__", None)
        pdir = os.path.dirname(os.path.abspath(f)) if f else os.getcwd()
        return resolve_in(pdir, rel)

    def has(self, name):
        self.bootstrap()
        return self.obj is not None and hasattr(self.obj, name)

    def get(self, name, default=None):
        self.bootstrap()
        if self.obj is None:
            return default
        return getattr(self.obj, name, default)

    def need(self, *names):
        p = self.current()
        missing = [n for n in names if not hasattr(p, n)]
        if missing:
            raise RuntimeError(f"{self.label} {getattr(p, '__name__', p)!r} 缺少必备属性: {', '.join(missing)}")
        return tuple(getattr(p, n) for n in names)

    def require(self, *names):
        self.bootstrap()
        p = self.current()
        bad = [n for n in names if getattr(p, n, None) is None]
        if bad:
            raise RuntimeError(f"{self.label} {getattr(p, '__name__', p)!r} 未配好以下项: {', '.join(bad)}")
        return tuple(getattr(p, n) for n in names)


class _Proxy:
    __slots__ = ("_slot",)

    def __init__(self, slot):
        self._slot = slot

    def __getattr__(self, name):
        if name.startswith("__") and name.endswith("__"):
            if self._slot.obj is None:
                raise AttributeError(name)
            return getattr(self._slot.obj, name)
        return getattr(self._slot.current(), name)

    def __repr__(self):
        name = getattr(self._slot.obj, "__name__", None) if self._slot.obj is not None else "(未装配)"
        return f"<config.Proxy -> {name}>"


class _ProfileSlot(Slot):
    load_json = staticmethod(load_profile_json)


class _MachSpecSlot(Slot):
    def ready(self, **vals):
        bad = [k for k, v in vals.items() if v is None]
        if bad:
            self.require(*bad)
        return vals


profile = _ProfileSlot(
    ("project", "CURRENT"),
    label="表项目配置",
    howto="请先导入 project 或调用 common.profile.configure(project.CURRENT)",
)
machspec = _MachSpecSlot(
    ("application.debug.config", "CONFIG"),
    label="白盒调试配置",
    howto="请检查 project/debug_host.json 或环境变量 MENGXI_DEBUG_CONFIG",
)
