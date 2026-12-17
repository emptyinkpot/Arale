"""Arale 共用控制核：工作区扫描、电表连接监测、单串口任务调度与实时遥测解析。"""
from __future__ import annotations

import ast
from dataclasses import asdict, dataclass, field
from datetime import datetime
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from ui.blueprints import SheetTracker, apply_capabilities_to_blueprint, build_plan_blueprint

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "src"

ENGINE_META = {
    "meterlib": ("通信协议引擎", "DL/T645-07、DL/T698.45、BLE 与串口传输会话"),
    "swdbg": ("SWD/GDB 调试引擎", "J-Link / CMSIS-DAP 探针读写、硬件断点与 ELF 解析"),
    "common": ("中立基础层", "统一日志 runlog、判据 judge、配置槽与通用工具"),
}
APP_GROUP_ORDER = ("领域能力", "编排服务", "调试封装")
ENGINE_ORDER = ("meterlib", "swdbg", "common")

OAD_LABELS = {
    "0000": "组合有功",
    "0010": "正向有功",
    "0020": "反向有功",
    "0030": "组合无功1",
    "0040": "组合无功2",
    "0050": "一象限无功",
    "0060": "二象限无功",
    "0070": "三象限无功",
    "0080": "四象限无功",
    "0110": "正向基波有功",
    "0120": "反向基波有功",
    "0210": "正向谐波有功",
    "0220": "反向谐波有功",
    "2000": "电压",
    "2001": "电流",
    "2004": "有功功率",
    "2005": "无功功率",
    "2006": "视在功率",
    "2007": "一分钟平均有功功率",
    "2008": "一分钟平均无功功率",
    "200A": "功率因数",
    "200F": "电网频率",
    "2021": "冻结时间",
    "2023": "冻结记录序号",
    "3005": "过流事件",
    "300B": "过载事件",
    "3011": "掉电事件",
    "3012": "编程事件",
    "3013": "电表清零事件",
    "3015": "事件清零事件",
    "3016": "校时事件",
    "301F": "跳闸事件",
    "3020": "合闸事件",
    "302B": "继电器误动事件",
    "3040": "零线电流异常事件",
    "4000": "表钟",
    "4001": "通信地址",
    "4008": "时区切换时间",
    "4009": "时段切换时间",
    "400C": "时区时段数",
    "4011": "公共假日",
    "4012": "周休日特征字",
    "4013": "周休日时段表",
    "4014": "当前年时区表",
    "4015": "备用年时区表",
    "4016": "当前日时段表",
    "4017": "备用日时段表",
    "4018": "当前费率电价",
    "4019": "备用费率电价",
    "401A": "当前阶梯电价",
    "401B": "备用阶梯电价",
    "4031": "模组信息",
    "4112": "组合有功特征字",
    "4113": "组合无功1特征字",
    "4114": "组合无功2特征字",
    "4116": "结算日",
    "4300": "电能表对象",
    "4400": "应用连接",
    "5000": "瞬时冻结",
    "5002": "分钟冻结",
    "5003": "小时冻结",
    "5004": "日冻结",
    "5005": "月结算冻结",
    "5006": "月冻结",
    "5008": "时区切换冻结",
    "5009": "时段切换冻结",
    "500A": "费率切换冻结",
    "500B": "阶梯切换冻结",
    "5011": "阶梯结算冻结",
    "8000": "远程控制",
    "8001": "保电控制",
    "F201": "RS485端口",
    "F209": "载波端口",
    "F20B": "蓝牙端口",
}

OAD_EXACT_LABELS = {
    "43000300": "电表清零动作",
    "43000400": "事件清零动作",
    "80008100": "远程跳闸动作",
    "80008200": "远程合闸动作",
    "F2010200": "RS485端口配置",
    "F2090200": "载波端口列表",
    "F2090400": "载波通信参数",
    "F2098200": "载波波特率协商",
    "F20B0200": "蓝牙模块列表",
    "F20B0400": "蓝牙从机列表",
    "F20B0500": "蓝牙连接信息",
    "F20B0600": "蓝牙工作参数",
    "F20B0700": "蓝牙锁具列表",
    "F20B0100": "蓝牙端口复位",
    "F20B0300": "蓝牙授权启停",
    "F20B8000": "蓝牙检定脉冲",
    "F20B8100": "蓝牙配对密码",
}

DAR_LABELS = {
    0: "成功",
    1: "硬件失效",
    2: "暂时失效",
    3: "拒绝读写",
    4: "对象未定义",
    5: "接口类不符",
    6: "对象不存在",
    7: "类型不匹配",
    8: "越界",
    9: "数据块不可用",
    33: "安全认证错",
    255: "其他错误",
}

UNIT_LABELS = {
    27: "W",
    31: "var",
    32: "VA",
    33: "kWh",
    35: "kvarh",
    36: "A",
    38: "V",
    44: "Hz",
}

_PROBE_SCRIPT = r"""
import json, sys, time
from pathlib import Path
root = Path(sys.argv[1])
model_name = sys.argv[2] if len(sys.argv) > 2 else ''
sys.path[:0] = [str(root), str(root / 'src')]
import project
if model_name:
    try:
        project.use(model_name)
    except Exception:
        pass
from meterlib import transport, session
out = {'ok': False, 'port': None, 'clock': None, 'ports': [], 'detail': '', 'errors': []}
try:
    hits = transport.candidates({})
    out['ports'] = [f"{h['device']}({h['desc']})" for h in hits]
    if not hits:
        out['detail'] = '未检测到串口设备，请检查 USB-485 线与驱动'
    else:
        settings = transport._serial_kw()
        passed = []
        for h in hits:
            dev = h['device']
            ser = None
            try:
                ser = transport._open_port(dev, settings, False)
                ok, why = session._probe_clock(ser)
            except Exception as exc:
                ok, why = False, f'{type(exc).__name__}: {exc}'
            finally:
                if ser is not None:
                    try:
                        ser.close()
                    except Exception:
                        pass
                    time.sleep(0.2)
            if ok:
                passed.append((dev, why))
            else:
                out['errors'].append(f'{dev}: {why}')
        if len(passed) == 1:
            dev, why = passed[0]
            out['ok'] = True
            out['port'] = dev
            out['clock'] = why.replace('应答表钟=', '').strip()
            out['detail'] = f'{dev} 已连通 ({why})'
        elif len(passed) > 1:
            out['detail'] = '多个串口同时应答: ' + ', '.join(d for d, _ in passed)
        else:
            out['detail'] = '串口已发现但表未应答: ' + '; '.join(out['errors'][:2])
except Exception as exc:
    out['detail'] = f'{type(exc).__name__}: {exc}'
print(json.dumps(out, ensure_ascii=False))
"""

_DISCOVERY_SCRIPT = r"""
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
model_name = sys.argv[2] if len(sys.argv) > 2 else ''
port = sys.argv[3] if len(sys.argv) > 3 and sys.argv[3] else None
sys.path[:0] = [str(root), str(root / 'src')]
import project
if model_name:
    try:
        project.use(model_name)
    except Exception:
        pass
from application.meter import Meter
from application.services.discovery import probe_meter_capabilities
out = {'ok': False, 'profile': None, 'error': ''}
try:
    with Meter(port=port, probe=port is None) as meter:
        res = probe_meter_capabilities(meter, timeout=1.6, quiet=True)
        out['ok'] = True
        out['profile'] = res['data']
except Exception as exc:
    out['error'] = f'{type(exc).__name__}: {exc}'
print(json.dumps(out, ensure_ascii=False))
"""

_RUNNER_WRAPPER = r"""
import ctypes, json, os, socket, subprocess, sys, time
try:
    import msvcrt
except ImportError:
    msvcrt = None

cfg = json.loads(sys.argv[1])
title = cfg.get("title") or "Arale Test"
feed_addr = cfg.get("feed_addr") or ""


def send_feed(payload):
    if not feed_addr:
        return
    try:
        host, port_s = feed_addr.rsplit(":", 1)
        with socket.create_connection((host, int(port_s)), timeout=0.5) as s:
            s.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
    except Exception:
        pass


def place_beside_host():
    if os.name != "nt":
        return
    try:
        k32 = ctypes.windll.kernel32
        u32 = ctypes.windll.user32
        k32.SetConsoleTitleW(f"Arale · {title}")
        hwnd = k32.GetConsoleWindow()
        if not hwnd or not u32.IsWindowVisible(hwnd):
            return
        tui = cfg.get("tui_rect")
        wa = cfg.get("wa_rect")
        if not wa or len(wa) != 4:
            return
        wl, wt, wr, wb = wa
        ww, wh = wr - wl, wb - wt
        if tui and len(tui) == 4:
            tl, tt, tr, tb = tui
            slots = [
                (tr, wt, wr - tr, wh),  # 宿主右侧空位
                (wl, wt, tl - wl, wh),  # 宿主左侧空位
                (wl, tb, ww, wb - tb),  # 宿主下方空位
                (wl, wt, ww, tt - wt),  # 宿主上方空位
            ]
            usable = [s for s in slots if s[2] >= 420 and s[3] >= 260]
            if usable:
                x, y, w, h = max(usable, key=lambda s: s[2] * s[3])
                u32.MoveWindow(hwnd, int(x), int(y), int(w), int(h), True)
                return
        w = min(760, max(520, int(ww * 0.44)))  # 无足够空位时贴右下角尽量减少遮挡
        h = min(680, max(380, int(wh * 0.78)))
        u32.MoveWindow(hwnd, int(wr - w), int(wb - h), int(w), int(h), True)
    except Exception:
        pass


place_beside_host()
cmd = cfg["cmd"]
root = cfg["root"]
env = os.environ.copy()
if feed_addr:
    env["ARALE_TUI_FEED"] = feed_addr

print(f"=== Arale 测试黑窗: {title} ===", flush=True)
print(f"命令: {' '.join(cmd)}", flush=True)
print(f"日志落盘: {'开启' if cfg.get('save_log', True) else '关闭 (RUNLOG_NO_FILE=1)'}\n", flush=True)
send_feed({"kind": "runner.start", "title": title, "pid": os.getpid(), "t": round(time.time(), 3)})

t0 = time.monotonic()
try:
    proc = subprocess.run(cmd, cwd=root, env=env)
    rc = proc.returncode
except KeyboardInterrupt:
    rc = 130
except Exception as exc:
    print(f"\n!! 启动失败: {exc}", flush=True)
    send_feed({"kind": "exception", "error": type(exc).__name__, "message": str(exc), "t": round(time.time(), 3)})
    rc = 1
elapsed = round(time.monotonic() - t0, 3)
send_feed({"kind": "runner.exit", "returncode": rc, "elapsed": elapsed, "t": round(time.time(), 3)})

print(f"\n=== 执行结束 | 退出码: {rc} | 耗时: {elapsed:.1f}s ===", flush=True)
print("按任意键关闭此黑窗...", flush=True)
if msvcrt is not None:
    while msvcrt.kbhit():
        msvcrt.getwch()
    msvcrt.getwch()
else:
    try:
        input()
    except (EOFError, KeyboardInterrupt):
        pass
sys.exit(rc)
"""


@dataclass
class ConnStatus:
    state: str = "checking"  # "checking" | "ok" | "fail"
    port: Optional[str] = None
    clock: Optional[str] = None
    ports: List[str] = field(default_factory=list)
    detail: str = "正在检测串口与电表通信..."
    checked_at: str = "-"
    seq: int = 0


@dataclass
class CliOption:
    flag: str
    is_bool: bool = False
    default: Optional[str] = None
    help: str = ""
    choices: List[str] = field(default_factory=list)


@dataclass
class ModuleInfo:
    name: str
    path: Path
    rel_path: str
    category: str
    group: str
    summary: str
    lines: int
    exports: List[str] = field(default_factory=list)
    imports: Set[str] = field(default_factory=set)
    engines: List[str] = field(default_factory=list)
    dependents: List[str] = field(default_factory=list)


@dataclass
class PlanInfo:
    title: str
    name: str
    kind: str  # "tests_com" | "tests" | "scripts"
    model: str
    path: Optional[Path]
    rel_path: str
    cmd: List[str]
    summary: str
    lines: int
    cli_flags: List[str] = field(default_factory=list)
    cli_options: List[CliOption] = field(default_factory=list)
    apps: List[str] = field(default_factory=list)
    engines: List[str] = field(default_factory=list)
    last_log: str = "-"
    log_dir: Optional[Path] = None
    blueprint: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ModelInfo:
    name: str
    project_name: str
    mcu: str
    table_addr: str
    chips: Dict[str, int]
    meta_rel: str
    plans_com: List[PlanInfo] = field(default_factory=list)
    plans_wb: List[PlanInfo] = field(default_factory=list)


@dataclass
class WorkspaceCatalog:
    engines: Dict[str, List[ModuleInfo]]
    apps: List[ModuleInfo]
    models: List[ModelInfo]
    ops_plans: List[PlanInfo]
    scanned_at: str


@dataclass
class FlowStep:
    key: str
    title: str
    status: str = "running"  # "running" | "ok" | "fail"
    detail: str = ""
    started: float = 0.0
    elapsed: Optional[float] = None
    count: int = 1


@dataclass
class DataRow:
    clock: str
    chip: str
    oad: str
    label: str
    value: str
    extra: str
    style: str = "white"
    detail: Optional[Dict[str, Any]] = None


@dataclass
class FrameRow:
    clock: str
    direction: str
    protocol: str
    target: str
    length: str
    hex_str: str
    style: str = "white"
    tx_id: str = ""


@dataclass
class EventRow:
    clock: str
    tag: str
    text: str
    style: str = "white"


@dataclass
class LiveLogItem:
    id: int
    clock: str
    kind: str  # "step" | "tx" | "rx" | "data" | "wait" | "event"
    tag: str
    text: str
    detail: str = ""
    hex_str: str = ""
    protocol: str = ""
    target: str = ""
    level: str = ""  # "" | "ok" | "warn" | "err" | "tx" | "rx" | "wait" | "step"
    wait_id: str = ""
    wait_total: float = 0.0
    wait_rem: float = 0.0
    wait_done: bool = False


def fmt_dar(dar: Any) -> str:
    if dar is None:
        return "-"
    label = DAR_LABELS.get(dar)
    return f"DAR={dar}({label})" if label else f"DAR={dar}"


def oad_label(oad: str) -> str:
    code = str(oad or "").upper()
    if code in OAD_EXACT_LABELS:
        return OAD_EXACT_LABELS[code]
    if len(code) < 4:
        return code or "-"
    oi = code[:4]
    base = OAD_LABELS.get(oi)
    if not base:
        if oi.startswith("30"):
            base = f"事件{oi}"
        elif oi.startswith("50"):
            base = f"冻结{oi}"
        else:
            return code
    if oi.startswith(("00", "01", "02")) and len(code) >= 8:
        attr = code[4:6]
        sfx = {"02": "2位", "04": "4位", "06": "尾数", "08": "6位", "28": "6位"}.get(attr, "")
        return f"{base}({sfx})" if sfx else base
    return base


def _clip_text(text: str, limit: int = 56) -> str:
    clean = str(text).replace("\r", " ").replace("\n", " ").strip()
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def _unwrap_axdr(val: Any) -> Any:
    if isinstance(val, dict) and "hex" in val and len(val) == 1:
        return "0x" + str(val["hex"])
    if isinstance(val, (list, tuple)) and len(val) == 2 and isinstance(val[0], int) and not isinstance(val[0], bool):
        inner = val[1]
        if isinstance(inner, dict) and "hex" in inner and len(inner) == 1:
            return "0x" + str(inner["hex"])
        if isinstance(inner, (list, tuple)) and len(inner) == 2 and isinstance(inner[1], dict) and "hex" in inner[1]:
            return f"bits({inner[0]}) 0x{inner[1]['hex']}"
        if val[0] in (0, 1, 2, 3, 4, 5, 6, 9, 10, 15, 16, 17, 18, 20, 21, 22, 23, 24, 25, 26, 27, 28, 81):  # AXDR 类型标签拆包
            return inner
    return val


def _atom_str(val: Any) -> str:
    v = _unwrap_axdr(val)
    if v is None:
        return "-"
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, (int, float, str)):
        return str(v)
    if isinstance(v, dict):
        if "value" in v:
            u = UNIT_LABELS.get(v.get("unit"), "")
            return f"{v['value']} {u}".strip()
        if "description" in v:
            return str(v["description"])
        if "oad" in v:
            return str(v["oad"])
        parts = [f"{k}={_atom_str(vv)}" for k, vv in list(v.items())[:3] if not isinstance(vv, (list, dict))]
        return " · ".join(parts) if parts else f"{len(v)} 字段"
    if isinstance(v, (list, tuple)):
        if not v:
            return "无"
        if all(isinstance(x, (int, float, str, bool)) or x is None for x in v):
            s = ", ".join(_atom_str(x) for x in v[:4])
            return f"{s}…({len(v)}项)" if len(v) > 4 else s
        return f"共 {len(v)} 项"
    return str(v)


def _is_freeze_assoc_list(val: Any) -> bool:
    if not isinstance(val, list) or not val:
        return False
    e0 = val[0]
    if isinstance(e0, dict) and "oad" in e0 and ("depth" in e0 or "period" in e0):
        return True
    return isinstance(e0, (list, tuple)) and len(e0) == 3 and isinstance(e0[1], str) and len(e0[1]) == 8


def format_oad_value(oad: str, val: Any, limit: int = 56) -> Tuple[str, Optional[Dict[str, Any]]]:
    code = str(oad or "").upper()
    v = _unwrap_axdr(val)

    if (code.startswith("50") and len(code) >= 6 and code[4:6] == "03") or _is_freeze_assoc_list(v):  # 50xx0300 冻结关联对象表
        entries = v if isinstance(v, list) else []
        if not entries:
            return "未配置 (0 项)", {"kind": "freeze_config", "oad": code, "summary": "未配置 (0 项)", "columns": [], "rows": [], "raw": val}
        rows: List[Dict[str, Any]] = []
        periods: List[int] = []
        depths: List[int] = []
        names: List[str] = []
        for idx, item in enumerate(entries, 1):
            if isinstance(item, dict):
                p, o, d = item.get("period", 0), str(item.get("oad") or "-").upper(), item.get("depth", 0)
            elif isinstance(item, (list, tuple)) and len(item) >= 3:
                p, o, d = item[0], str(item[1] or "-").upper(), item[2]
            else:
                continue
            if isinstance(p, int):
                periods.append(p)
            if isinstance(d, int):
                depths.append(d)
            nm = oad_label(o)
            if nm not in names:
                names.append(nm)
            rows.append({"idx": f"#{idx}", "oad": o, "name": nm, "period": str(p), "depth": str(d)})
        max_d = max(depths) if depths else "-"
        p_set = sorted({p for p in periods if p > 0})
        p_txt = f" · 周期{'/'.join(str(x) for x in p_set[:2])}" if p_set else ""
        nm_txt = f" ({'/'.join(names[:2])}{'…' if len(names) > 2 else ''})" if names else ""
        summary = f"已配 {len(rows)} 项{p_txt} · 深 {max_d}{nm_txt}"
        detail = {
            "kind": "freeze_config",
            "oad": code,
            "summary": summary,
            "columns": [
                {"key": "idx", "label": "#", "align": "center", "mono": True},
                {"key": "oad", "label": "关联 OAD", "align": "left", "mono": True},
                {"key": "name", "label": "对象含义", "align": "left"},
                {"key": "period", "label": "周期", "align": "right", "mono": True},
                {"key": "depth", "label": "深度", "align": "right", "mono": True},
            ],
            "rows": rows,
            "raw": val,
        }
        return _clip_text(summary, limit), detail

    if code.startswith("4116") and isinstance(v, list):  # 41160200 结算日
        parts = []
        rows = []
        for idx, it in enumerate(v, 1):
            if isinstance(it, (list, tuple)) and len(it) >= 2:
                d_v, h_v = it[0], it[1]
            elif isinstance(it, dict):
                d_v, h_v = it.get("day", "-"), it.get("hour", "-")
            else:
                continue
            parts.append(f"{d_v}日{int(h_v):02d}时" if isinstance(h_v, int) else f"{d_v}日{h_v}时")
            rows.append({"idx": f"#{idx}", "day": str(d_v), "hour": str(h_v)})
        if parts:
            summary = "每月 " + ", ".join(parts)
            return _clip_text(summary, limit), {
                "kind": "table", "oad": code, "summary": summary,
                "columns": [{"key": "idx", "label": "#", "align": "center", "mono": True}, {"key": "day", "label": "日", "align": "right", "mono": True}, {"key": "hour", "label": "时", "align": "right", "mono": True}],
                "rows": rows, "raw": val,
            }

    if code.startswith(("2000", "2001")) and isinstance(v, list) and v and all(isinstance(x, (int, float)) for x in v):  # 电压/电流分相数组
        unit = "V" if code.startswith("2000") else "A"
        phases = ["A", "B", "C", "N"]
        parts = [f"{phases[i]}={x}{unit}" if i < len(phases) else f"#{i+1}={x}{unit}" for i, x in enumerate(v)]
        summary = " / ".join(parts)
        return _clip_text(summary, limit), {"kind": "kv", "oad": code, "items": [{"k": phases[i] if i < len(phases) else f"#{i+1}", "v": f"{x} {unit}"} for i, x in enumerate(v)], "raw": val}

    if code.startswith(("4014", "4015")) and isinstance(v, list):  # 年时区表
        rows = []
        for idx, it in enumerate(v, 1):
            if isinstance(it, (list, tuple)) and len(it) >= 3:
                rows.append({"idx": f"#{idx}", "date": f"{int(it[0]):02d}-{int(it[1]):02d}", "table": f"日表 {it[2]}"})
        if rows:
            summary = f"{len(rows)} 时区 (" + ", ".join(f"{r['date']}→{r['table']}" for r in rows[:2]) + ("…" if len(rows) > 2 else "") + ")"
            return _clip_text(summary, limit), {
                "kind": "table", "oad": code, "summary": summary,
                "columns": [{"key": "idx", "label": "#", "align": "center", "mono": True}, {"key": "date", "label": "起始月日", "align": "left", "mono": True}, {"key": "table", "label": "日时段表", "align": "left"}],
                "rows": rows, "raw": val,
            }

    if code.startswith(("4016", "4017")) and isinstance(v, list):  # 日时段表
        total_segs = sum(len(tb) for tb in v if isinstance(tb, list)) if any(isinstance(tb, list) for tb in v) else len(v)
        summary = f"共 {len(v)} 表 / {total_segs} 段" if any(isinstance(tb, list) for tb in v) else f"共 {len(v)} 时段"
        return _clip_text(summary, limit), {"kind": "raw_list", "oad": code, "summary": summary, "raw": val}

    if isinstance(v, dict):
        items = [{"k": str(k), "v": _atom_str(vv)} for k, vv in v.items()]
        summary = _atom_str(v)
        return _clip_text(summary, limit), {"kind": "kv", "oad": code, "items": items, "raw": val}

    if isinstance(v, list):
        if not v:
            return "无 (0 项)", None
        if all(isinstance(x, dict) for x in v):
            keys = list(v[0].keys())[:5]
            rows = [{k: _atom_str(it.get(k)) for k in keys} for it in v[:50]]
            preview = _atom_str(v[0])
            summary = f"共 {len(v)} 项 ({preview})" if preview else f"共 {len(v)} 项"
            return _clip_text(summary, limit), {
                "kind": "table", "oad": code, "summary": summary,
                "columns": [{"key": k, "label": k, "align": "left"} for k in keys],
                "rows": rows, "raw": val,
            }
        if all(isinstance(x, (int, float, str, bool)) or x is None for x in v):
            summary = _atom_str(v)
            det = {"kind": "kv", "oad": code, "items": [{"k": f"#{i}", "v": _atom_str(x)} for i, x in enumerate(v[:50], 1)], "raw": val} if len(v) > 3 else None
            return _clip_text(summary, limit), det
        summary = f"共 {len(v)} 项"
        return _clip_text(summary, limit), {"kind": "raw_list", "oad": code, "summary": summary, "raw": val}

    return _clip_text(_atom_str(v), limit), None


def short_val(val: Any, limit: int = 44, oad: str = "") -> str:
    txt, _ = format_oad_value(oad, val, limit=limit)
    return txt


def list_com_devices() -> Tuple[str, ...]:
    try:
        import serial.tools.list_ports
        return tuple(sorted(p.device for p in serial.tools.list_ports.comports()))
    except Exception:
        return ()


def ensure_pythonpath_env(env: Dict[str, str]) -> Dict[str, str]:
    existing = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
    wanted = [str(ROOT), str(SRC_DIR)]
    merged = [p for p in wanted if p not in existing] + existing
    env["PYTHONPATH"] = os.pathsep.join(merged)
    return env


def child_env(save_log: bool, model_name: Optional[str] = None) -> Dict[str, str]:
    env = ensure_pythonpath_env(os.environ.copy())
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if model_name:
        env["ARALE_MODEL"] = model_name
    if save_log:
        env.pop("RUNLOG_NO_FILE", None)
    else:
        env["RUNLOG_NO_FILE"] = "1"
    return env


def probe_connection_once(model_name: str) -> ConnStatus:
    env = ensure_pythonpath_env(os.environ.copy())
    env["RUNLOG_NO_FILE"] = "1"
    now = datetime.now().strftime("%H:%M:%S")
    try:
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", _PROBE_SCRIPT, str(ROOT), model_name],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        if proc.returncode == 0 and lines:
            data = json.loads(lines[-1])
            return ConnStatus(
                state="ok" if data.get("ok") else "fail",
                port=data.get("port"),
                clock=data.get("clock"),
                ports=list(data.get("ports") or []),
                detail=data.get("detail") or ("通信正常" if data.get("ok") else "连接失败"),
                checked_at=now,
            )
        err = (proc.stderr or proc.stdout or f"exit={proc.returncode}").strip().splitlines()
        msg = err[-1] if err else f"探测失败(exit={proc.returncode})"
        return ConnStatus(state="fail", detail=msg[:120], checked_at=now)
    except Exception as exc:
        return ConnStatus(state="fail", detail=f"{type(exc).__name__}: {exc}", checked_at=now)


def get_host_window_geometry() -> Tuple[Optional[List[int]], Optional[List[int]]]:
    if os.name != "nt":
        return None, None
    try:
        import ctypes
        from ctypes import wintypes

        class RECT(ctypes.Structure):
            _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

        k32 = ctypes.windll.kernel32
        u32 = ctypes.windll.user32
        wa = RECT()
        wa_rect = None
        if u32.SystemParametersInfoW(0x0030, 0, ctypes.byref(wa), 0):  # SPI_GETWORKAREA
            wa_rect = [wa.left, wa.top, wa.right, wa.bottom]
        hwnd = k32.GetConsoleWindow()
        if not hwnd or not u32.IsWindowVisible(hwnd):
            hwnd = u32.GetForegroundWindow()
        tui_rect = None
        if hwnd and u32.IsWindowVisible(hwnd):
            rc = RECT()
            if u32.GetWindowRect(hwnd, ctypes.byref(rc)):
                tui_rect = [rc.left, rc.top, rc.right, rc.bottom]
        return tui_rect, wa_rect
    except Exception:
        return None, None


class LiveRunSession:
    def __init__(
        self,
        plan: PlanInfo,
        cmd: List[str],
        save_log: bool,
        *,
        open_console: bool = True,
        model_name: Optional[str] = None,
        capabilities: Optional[Dict[str, Any]] = None,
        on_change: Optional[Callable[[], None]] = None,
    ):
        self.plan = plan
        self.cmd = cmd
        self.save_log = save_log
        self.open_console = open_console
        self.model_name = model_name or (plan.model if plan.model and plan.model != "全局" else None)
        self._on_change = on_change
        self.state = "running"  # "running" | "ok" | "fail" | "stopped"
        self.returncode: Optional[int] = None
        self.started_at = datetime.now().strftime("%H:%M:%S")
        self.started_mono = time.monotonic()
        self.ended_mono: Optional[float] = None
        self.port: Optional[str] = None
        self.meter_clock: Optional[str] = None
        self.in_factory: Optional[bool] = None
        self.log_path: str = ""
        self.tx_count = 0
        self.rx_count = 0
        self.error_msg = ""
        init_title = "启动黑窗测试" if open_console else "启动测试进程"
        bp = plan.blueprint if plan.blueprint else build_plan_blueprint(plan.name, plan.path)
        self.sheet = SheetTracker(bp, capabilities=capabilities)
        self.steps: List[FlowStep] = []
        for idx, pst in enumerate(self.sheet.planned_steps):
            if idx == 0 and pst["key"] == "init":
                self.steps.append(FlowStep(key="init", title=init_title, status="running", detail=plan.name, started=self.started_mono, count=1))
            else:
                self.steps.append(FlowStep(key=pst["key"], title=pst["title"], status="pending", detail=pst.get("detail") or "", started=0.0, elapsed=None, count=0))
        if not self.steps:
            self.steps.append(FlowStep(key="init", title=init_title, status="running", detail=plan.name, started=self.started_mono, count=1))
        self.data_rows: List[DataRow] = []
        self.frame_rows: List[FrameRow] = []
        self.event_rows: List[EventRow] = []
        self.live_log: List[LiveLogItem] = []  # 动作+报文+解析+倒数统一时间线
        self.output_lines: List[str] = []
        self.seq = 0
        self._live_seq = 0
        self._lock = threading.Lock()
        self._server: Optional[socket.socket] = None
        self._proc: Optional[subprocess.Popen] = None
        self._stop_srv = threading.Event()
        self._frame_by_tid: Dict[str, int] = {}
        self._live_by_tid: Dict[str, int] = {}
        self._wait_idx: Dict[str, int] = {}

    @property
    def is_running(self) -> bool:
        return self.state == "running"

    def elapsed(self) -> float:
        end = self.ended_mono if self.ended_mono is not None else time.monotonic()
        return max(0.0, end - self.started_mono)

    def _notify(self) -> None:
        if self._on_change is not None:
            try:
                self._on_change()
            except Exception:
                pass

    def start(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        srv.settimeout(0.25)
        port = srv.getsockname()[1]
        self._server = srv
        threading.Thread(target=self._accept_loop, daemon=True).start()

        env = child_env(self.save_log, self.model_name)
        env["ARALE_TUI_FEED"] = f"127.0.0.1:{port}"
        if self.open_console:
            tui_rect, wa_rect = get_host_window_geometry()
            cfg = {
                "cmd": self.cmd,
                "root": str(ROOT),
                "title": self.plan.name,
                "feed_addr": f"127.0.0.1:{port}",
                "tui_rect": tui_rect,
                "wa_rect": wa_rect,
                "save_log": self.save_log,
            }
            flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) if os.name == "nt" else 0
            self._proc = subprocess.Popen(
                [sys.executable, "-X", "utf8", "-c", _RUNNER_WRAPPER, json.dumps(cfg, ensure_ascii=False)],
                cwd=str(ROOT),
                env=env,
                creationflags=flags,
            )
        else:
            env["PYTHONUNBUFFERED"] = "1"
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            self._proc = subprocess.Popen(
                self.cmd,
                cwd=str(ROOT),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=flags,
            )
            with self._lock:
                self._step_locked("init", "启动测试进程", f"PID {self._proc.pid}", status="ok", elapsed=0.0)
                self._append_event_locked(self.started_at, "RUN", f"已启动: {' '.join(self.cmd)}", "bold cyan")
                self._append_output_locked(f"=== Arale 内置终端: {self.plan.name} (PID {self._proc.pid}) ===")
                self._append_output_locked(f"命令: {' '.join(self.cmd)}")
                self._append_output_locked(f"日志落盘: {'开启' if self.save_log else '关闭 (RUNLOG_NO_FILE=1)'}")
                self.seq += 1
            self._notify()
            threading.Thread(target=self._read_stdout_loop, daemon=True).start()

    def _read_stdout_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                txt = line.rstrip("\r\n")
                with self._lock:
                    self._append_output_locked(txt)
                    self.seq += 1
                self._notify()
        except Exception:
            pass
        finally:
            try:
                proc.stdout.close()
            except Exception:
                pass
            rc = proc.wait()
            with self._lock:
                if self.state == "running":
                    el = time.monotonic() - self.started_mono
                    self._finish_locked(rc, el)
                    self._append_output_locked(f"=== 执行结束 | 退出码: {rc} | 耗时: {el:.1f}s ===")
                    self._append_event_locked(
                        datetime.now().strftime("%H:%M:%S"),
                        "END",
                        f"退出码 {rc} · 耗时 {el:.1f}s",
                        "bold green" if rc == 0 else "bold red",
                    )
            self._close_server()
            self._notify()

    def _accept_loop(self) -> None:
        srv = self._server
        if srv is None:
            return
        while not self._stop_srv.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._client_loop, args=(conn,), daemon=True).start()

    def _client_loop(self, conn: socket.socket) -> None:
        buf = b""
        try:
            conn.settimeout(0.5)
            while not self._stop_srv.is_set():
                try:
                    chunk = conn.recv(65536)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    if not raw.strip():
                        continue
                    try:
                        evt = json.loads(raw.decode("utf-8", errors="replace"))
                        self._handle_event(evt)
                    except Exception:
                        pass
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _close_server(self) -> None:
        self._stop_srv.set()
        if self._server is not None:
            try:
                self._server.close()
            except Exception:
                pass
            self._server = None

    def poll(self) -> bool:
        changed = False
        with self._lock:
            if self.state == "running" and self._proc is not None:
                rc = self._proc.poll()
                if rc is not None:
                    self._finish_locked(rc, time.monotonic() - self.started_mono)
                    changed = True
        if not self.is_running and self._server is not None:
            self._close_server()
        if changed:
            self._notify()
        return changed

    def stop(self) -> None:
        proc = self._proc
        if proc is not None and proc.poll() is None:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            else:
                proc.terminate()
        with self._lock:
            if self.state == "running":
                self.state = "stopped"
                self.returncode = -1
                self.ended_mono = time.monotonic()
                now = self.ended_mono
                for st in self.steps:
                    if st.status == "running":
                        st.status = "fail"
                        st.elapsed = round(now - st.started, 2) if st.started else 0.0
                    elif st.status == "pending" and st.key != "done":
                        st.status = "skipped"
                done_st = next((s for s in self.steps if s.key == "done"), None)
                if done_st is not None:
                    done_st.title = "用户手动终止"
                    done_st.status = "fail"
                    done_st.detail = "已释放串口"
                    done_st.elapsed = 0.0
                    done_st.count = 1
                else:
                    self.steps.append(FlowStep(key="stopped", title="用户手动终止", status="fail", detail="已释放串口", started=now, elapsed=0.0))
                self._append_event_locked(datetime.now().strftime("%H:%M:%S"), "STOP", "已手动终止测试进程", "bold red")
                self._append_output_locked("!! 已手动终止测试进程并释放串口")
                self.seq += 1
        self._close_server()
        self._notify()

    def _finish_locked(self, rc: int, elapsed: float) -> None:
        if self.state != "running":
            return
        self.returncode = rc
        self.ended_mono = self.started_mono + max(0.0, elapsed)
        ok = rc == 0 and not self.error_msg
        self.state = "ok" if ok else "fail"
        for st in self.steps:
            if st.status == "running":
                st.status = "ok" if ok else "fail"
                st.elapsed = round(self.ended_mono - st.started, 2) if st.started else 0.0
            elif st.status == "pending" and st.key != "done":
                st.status = "skipped"
        done_title = "执行完成" if ok else f"异常结束 (exit={rc})"
        done_detail = f"总耗时 {elapsed:.1f}s · TX {self.tx_count} / RX {self.rx_count}"
        done_st = next((s for s in self.steps if s.key == "done"), None)
        if done_st is not None:
            done_st.title = done_title
            done_st.status = "ok" if ok else "fail"
            done_st.detail = done_detail
            done_st.started = self.ended_mono
            done_st.elapsed = 0.0
            done_st.count = 1
        else:
            self.steps.append(FlowStep(
                key="done",
                title=done_title,
                status="ok" if ok else "fail",
                detail=done_detail,
                started=self.ended_mono,
                elapsed=0.0,
            ))
        self.seq += 1

    def _step_locked(self, key: str, title: str, detail: str = "", status: str = "running", elapsed: Optional[float] = None) -> None:
        now = time.monotonic()
        self.sheet.on_step(title, detail, status, self.seq + 1)
        planned_key = self.sheet.match_planned_key(key, title)
        target_key = planned_key or key

        target_idx: Optional[int] = None
        for idx, st in enumerate(self.steps):
            if st.key == target_key:
                target_idx = idx
                break

        if target_idx is not None:
            cur = self.steps[target_idx]
            for j, st in enumerate(self.steps):
                if j != target_idx and st.status == "running":
                    st.status = "ok"
                    if st.elapsed is None:
                        st.elapsed = round(now - st.started, 2) if st.started else 0.0
            was_pending = cur.status == "pending"
            if was_pending:
                cur.started = now
                cur.count = 1
            elif not (cur.status == "running" and status in ("ok", "fail")):
                cur.count += 1
            if not planned_key:
                cur.title = title
            if detail:
                cur.detail = detail
            cur.status = status
            if elapsed is not None:
                cur.elapsed = elapsed
            elif status in ("ok", "fail"):
                cur.elapsed = round(now - cur.started, 2) if cur.started else 0.0
            return

        for st in self.steps:
            if st.status == "running":
                st.status = "ok"
                if st.elapsed is None:
                    st.elapsed = round(now - st.started, 2) if st.started else 0.0
        new_step = FlowStep(key=key, title=title, status=status, detail=detail, started=now, elapsed=elapsed)
        insert_at = len(self.steps)
        for idx, st in enumerate(self.steps):
            if st.status == "pending" and st.key in ("restore", "exit_factory", "done"):
                insert_at = idx
                break
        self.steps.insert(insert_at, new_step)
        if len(self.steps) > 48:
            self.steps = self.steps[-48:]

    def _append_live_locked(self, item: LiveLogItem, tid: str = "") -> None:
        self.live_log.append(item)
        if len(self.live_log) > 1200:
            drop = len(self.live_log) - 1200
            self.live_log = self.live_log[drop:]
            self._live_by_tid = {k: v - drop for k, v in self._live_by_tid.items() if v >= drop}
            self._wait_idx = {k: v - drop for k, v in self._wait_idx.items() if v >= drop}
        if tid:
            self._live_by_tid[tid] = len(self.live_log) - 1

    def _upsert_wait_locked(self, clk: str, evt: Dict[str, Any]) -> None:
        wid = str(evt.get("wait_id") or "w")
        label = str(evt.get("label") or "等待")
        total = max(0.0, float(evt.get("total") or 0.0))
        rem = max(0.0, float(evt.get("remaining") or 0.0))
        done = bool(evt.get("done", False))
        t_s = f"{int(round(total))}" if abs(total - round(total)) < 0.05 else f"{total:.1f}"
        r_s = f"{int(round(rem))}" if abs(rem - round(rem)) < 0.05 else f"{rem:.1f}"
        text = f"{label} {t_s}s ({'已完成' if done else f'剩余 {r_s}s'})"
        idx = self._wait_idx.get(wid)
        if idx is not None and 0 <= idx < len(self.live_log):
            cur = self.live_log[idx]
            cur.clock = clk
            cur.text = text
            cur.wait_total = total
            cur.wait_rem = rem
            cur.wait_done = done
            cur.level = "ok" if done else "wait"
            return
        self._live_seq += 1
        item = LiveLogItem(
            id=self._live_seq, clock=clk, kind="wait", tag="WAIT", text=text,
            level="ok" if done else "wait", wait_id=wid, wait_total=total, wait_rem=rem, wait_done=done,
        )
        self._append_live_locked(item)
        self._wait_idx[wid] = len(self.live_log) - 1

    def _append_data_locked(self, row: DataRow) -> None:
        self.data_rows.append(row)
        self.sheet.on_data_row(row, self.seq + 1)
        if len(self.data_rows) > 500:
            self.data_rows = self.data_rows[-500:]
        st = row.style or ""
        lvl = "err" if "red" in st else ("warn" if "yellow" in st else "ok")
        self._live_seq += 1
        self._append_live_locked(LiveLogItem(
            id=self._live_seq, clock=row.clock, kind="data", tag="DATA",
            text=f"[{row.chip}] {row.oad} {row.label} → {row.value}",
            detail=row.extra if row.extra != "-" else "", level=lvl, target=row.oad,
        ))

    def _append_frame_locked(self, row: FrameRow) -> None:
        self.frame_rows.append(row)
        if len(self.frame_rows) > 500:
            self.frame_rows = self.frame_rows[-500:]
            self._frame_by_tid.clear()
        if row.tx_id:
            self._frame_by_tid[row.tx_id] = len(self.frame_rows) - 1
        is_tx = row.direction.startswith("发")
        self._live_seq += 1
        self._append_live_locked(LiveLogItem(
            id=self._live_seq, clock=row.clock, kind="tx" if is_tx else "rx",
            tag=row.direction, text=f"{row.protocol} {row.target} ({row.length})",
            detail=row.hex_str, hex_str=row.hex_str, protocol=row.protocol,
            target=row.target, level="tx" if is_tx else "rx",
        ), tid=row.tx_id)

    def _append_event_locked(self, clock: str, tag: str, text: str, style: str = "white") -> None:
        self.event_rows.append(EventRow(clock=clock, tag=tag, text=text, style=style))
        if len(self.event_rows) > 500:
            self.event_rows = self.event_rows[-500:]
        st = style or ""
        lvl = "err" if ("red" in st or tag in ("ERR", "STOP")) else ("warn" if "yellow" in st else ("ok" if ("green" in st or tag == "OK") else ("step" if tag in ("STEP", "RUN") else "")))
        self._live_seq += 1
        self._append_live_locked(LiveLogItem(
            id=self._live_seq, clock=clock, kind="step" if tag == "STEP" else "event",
            tag=tag, text=text, level=lvl,
        ))

    def _append_output_locked(self, line: str) -> None:
        self.output_lines.append(line)
        if len(self.output_lines) > 1500:
            self.output_lines = self.output_lines[-1500:]

    def _fmt_clock(self, raw: Any) -> str:
        s = str(raw or "").strip("[]")
        return s[:8] if len(s) >= 8 else datetime.now().strftime("%H:%M:%S")

    def _handle_event(self, evt: Dict[str, Any]) -> None:
        kind = str(evt.get("kind") or "")
        clk = self._fmt_clock(evt.get("clock"))
        with self._lock:
            if kind == "runner.start":
                self._step_locked("init", "启动黑窗测试", f"PID {evt.get('pid', '-')}", status="ok", elapsed=0.0)
                self._append_event_locked(clk, "RUN", f"黑窗已启动: {self.plan.name}", "bold cyan")
                self._append_output_locked(f"[{clk}] 黑窗已启动 (PID {evt.get('pid', '-')})")
            elif kind == "runner.exit":
                rc = int(evt.get("returncode", 0))
                el = float(evt.get("elapsed", self.elapsed()))
                self._finish_locked(rc, el)
                self._append_event_locked(clk, "END", f"退出码 {rc} · 耗时 {el:.1f}s", "bold green" if rc == 0 else "bold red")
                self._append_output_locked(f"[{clk}] 黑窗结束 | 退出码 {rc} | 耗时 {el:.1f}s")
            elif kind == "run.start":
                self.log_path = str(evt.get("log_path") or "")
                self._append_event_locked(clk, "LOG", f"运行上下文: {evt.get('name')} ({self.log_path})", "dim")
            elif kind == "run.end":
                err = evt.get("error")
                if err:
                    self.error_msg = f"{err}: {evt.get('message') or ''}"
                    self._append_event_locked(clk, "ERR", self.error_msg, "bold red")
            elif kind == "step":
                self._step_locked(
                    f"custom:{evt.get('title')}",
                    str(evt.get("title") or "步骤"),
                    str(evt.get("detail") or ""),
                    status=str(evt.get("status") or "running"),
                )
                st_s = str(evt.get("status") or "running")
                self._append_event_locked(
                    clk, "STEP",
                    f"{evt.get('title')} — {evt.get('detail') or ''}".strip(" —"),
                    "green" if st_s == "ok" else ("bold red" if st_s == "fail" else "bright_cyan"),
                )
            elif kind.startswith("ble."):
                self._handle_ble_locked(clk, kind[4:], evt)
            elif kind == "exception":
                err = f"{evt.get('error', 'Exception')}: {evt.get('message', '')}"
                self.error_msg = err
                if self.steps:
                    self.steps[-1].status = "fail"
                    self.steps[-1].detail = err[:60]
                self._append_event_locked(clk, "ERR", err, "bold red")
                self._append_data_locked(DataRow(clk, "-", "异常", str(evt.get("error") or "Error"), str(evt.get("message") or "")[:54], "-", "bold red"))
            elif kind == "text":
                self._handle_text_locked(clk, str(evt.get("channel") or ""), str(evt.get("message") or ""))
            elif kind == "application.result":
                self._handle_app_result_locked(clk, str(evt.get("name") or ""), evt.get("result") or {})
            elif kind == "application.observation":
                msg = f"{evt.get('name', '').split('.')[-1]}({evt.get('address') or '-'}) {evt.get('detail') or ''}"
                self._append_event_locked(clk, "OBS", msg[:110], "white")
            elif kind == "wait":
                self._upsert_wait_locked(clk, evt)
            elif kind in ("serial.tx", "serial.rx", "serial.rx.frame"):
                self._handle_frame_locked(clk, kind, evt)
            elif kind == "transaction.complete":
                tid = str(evt.get("transaction_id") or "")
                el = evt.get("elapsed")
                if tid and el is not None:
                    ms_s = f"{float(el)*1000:.0f}ms"
                    if tid in self._frame_by_tid:
                        idx = self._frame_by_tid[tid]
                        if 0 <= idx < len(self.frame_rows):
                            self.frame_rows[idx].length = f"{self.frame_rows[idx].length} {ms_s}"
                    if tid in self._live_by_tid:
                        lidx = self._live_by_tid[tid]
                        if 0 <= lidx < len(self.live_log) and ms_s not in self.live_log[lidx].text:
                            self.live_log[lidx].text = f"{self.live_log[lidx].text} · {ms_s}"
            self.seq += 1
        self._notify()

    def _handle_text_locked(self, clk: str, channel: str, msg: str) -> None:
        text = msg.strip()
        if not text:
            return
        if self.open_console and channel == "B":  # 黑窗模式下也把 B 通道输出同步进原始输出页
            self._append_output_locked(f"[{clk}] {text}")
        if "[串口探测]" in text or "[串口选择]" in text or "[串口]" in text:
            m_port = re.search(r"(COM\d+)", text)
            if m_port:
                self.port = m_port.group(1)
            m_clk = re.search(r"表钟=([0-9\-: ]+)", text)
            if m_clk:
                self.meter_clock = m_clk.group(1).strip()
            ok_hit = ("匹配" in text and "未匹配" not in text) or "已自动选择" in text
            fail_hit = "未匹配" in text or "失败" in text
            self._step_locked(
                "serial",
                "串口探活与连接",
                f"{self.port or '-'} {('表钟 ' + self.meter_clock) if self.meter_clock else text[:40]}".strip(),
                status="ok" if ok_hit else ("fail" if fail_hit else "running"),
            )
            self._append_event_locked(clk, "COM", text[:110], "green" if ok_hit else ("red" if fail_hit else "cyan"))
            return
        if channel == "B":
            if text.startswith("详细日志："):
                self.log_path = text.split("：", 1)[1].strip()
                self._append_event_locked(clk, "LOG", text[:110], "dim")
                return
            self._append_event_locked(clk, "INFO", text[:120], "bright_white")
            if "拨钟" in text:
                self._step_locked("clock", "表钟调整与等待", text[:52], status="running")
            elif "恢复回读" in text:
                m_oad = re.search(r"'oad':\s*'([0-9A-Fa-f]{8})'", text)
                detail = f"已恢复 {m_oad.group(1)} ({oad_label(m_oad.group(1))})" if m_oad else "已回读确认"
                self._step_locked("restore", "恢复电表原态", detail, status="ok")
            elif ("异常" in text or "超时" in text or "失败" in text) and not text.startswith(("[阶段", "[7-1 ")):
                self._append_data_locked(DataRow(clk, "-", "提示", "运行告警", text[:56], "-", "bold yellow"))
        elif text.startswith(("!!", "[调试]")):
            self._append_event_locked(clk, "DBG", text[:110], "yellow" if text.startswith("[调试]") else "bold red")

    def _handle_ble_locked(self, clk: str, sub: str, evt: Dict[str, Any]) -> None:
        obs = evt.get("observation") if isinstance(evt.get("observation"), dict) else {}
        port = str(evt.get("port") or obs.get("address") or "BLE")
        if sub == "tx":
            hx = str(obs.get("hex") or "")
            self.tx_count += 1
            self._append_frame_locked(FrameRow(clk, "发→BLE", "BLE", port[-8:], f"{len(hx)//2}B", hx, "bright_cyan"))
        elif sub == "notify":
            hx = str(obs.get("hex") or "")
            self.rx_count += 1
            self._append_frame_locked(FrameRow(clk, "收←BLE", "BLE", port[-8:], f"{len(hx)//2}B", hx, "bright_green"))
        elif sub == "connect_completed":
            el = obs.get("elapsed")
            mtu = obs.get("mtu")
            el_s = f"{float(el):.1f}s" if isinstance(el, (int, float)) else "-"
            self._append_event_locked(clk, "BLE", f"已连接 {port} (MTU={mtu}, {el_s})", "bold green")
        elif sub == "connect_failed":
            err = str(obs.get("error") or "连接失败")
            self._append_event_locked(clk, "BLE", f"连接失败 {port}: {err[:90]}", "bold red")
        elif sub == "disconnected":
            self._append_event_locked(clk, "BLE", f"已断开 {port} ({obs.get('local_request') or '远端断开'})", "dim")

    def _handle_frame_locked(self, clk: str, kind: str, evt: Dict[str, Any]) -> None:
        proto = str(evt.get("protocol") or "-").upper()
        peer = str(evt.get("peer") or "")
        n = evt.get("n", 0)
        hx = str(evt.get("hex") or "")
        objs = evt.get("objects")
        target = ",".join(objs[:2]) + (f"+{len(objs)-2}" if isinstance(objs, list) and len(objs) > 2 else "") if isinstance(objs, list) and objs else str(evt.get("operation") or "-")
        tid = str(evt.get("transaction_id") or "")
        if kind == "serial.tx":
            self.tx_count += 1
            self._append_frame_locked(FrameRow(clk, f"发→{peer}" if peer else "发", proto, target, f"{n}B", hx, "bright_cyan", tid))
        else:
            self.rx_count += 1
            waited = evt.get("waited")
            ln = f"{n}B {float(waited)*1000:.0f}ms" if waited is not None else f"{n}B"
            self._append_frame_locked(FrameRow(clk, f"收←{peer}" if peer else "收", proto, target, ln, hx, "bright_green", tid))

    def _handle_app_result_locked(self, clk: str, name: str, res: Dict[str, Any]) -> None:
        if not isinstance(res, dict):
            return
        short_name = name.split(".")[-1] if name else "op"
        op = str(res.get("operation") or short_name)
        chip = str(res.get("chip") or "")
        el = res.get("elapsed")
        el_s = f"{float(el):.2f}s" if isinstance(el, (int, float)) else "-"
        dar = res.get("dar")
        err = res.get("error")

        if short_name == "enter_factory" or op == "enter_factory":
            ok = res.get("decoded") is True and not err
            self.in_factory = True if ok else self.in_factory
            self._step_locked("enter_factory", "进入厂内模式", "已确认进入" if ok else f"失败({err or dar})", "ok" if ok else "fail", el)
            self._append_data_locked(DataRow(clk, chip or "管理芯", "645-1F", "进入厂内模式", "成功" if ok else "失败", el_s, "bold green" if ok else "bold red"))
            return

        if short_name == "exit_factory" or op == "exit_factory":
            ok = res.get("decoded") is True and not err
            if ok:
                self.in_factory = False
            self._step_locked("exit_factory", "退出厂内模式", "已安全退出" if ok else f"失败({err or dar})", "ok" if ok else "fail", el)
            self._append_data_locked(DataRow(clk, chip or "管理芯", "645-1F", "退出厂内模式", "成功" if ok else "失败", el_s, "green" if ok else "bold red"))
            return

        data = res.get("data")
        steps_list = res.get("steps") if isinstance(res.get("steps"), list) else []
        sum_el = round(sum(float(st.get("elapsed") or 0.0) for st in steps_list if isinstance(st, dict)), 2) if steps_list else None
        if name.startswith("application.services.bluetooth.") and isinstance(data, dict):
            self._handle_ble_service_result_locked(clk, short_name, data)
            return

        if name.startswith("application.services.") and self._handle_domain_service_result_locked(clk, name, short_name, res, data, steps_list, sum_el):
            return

        if isinstance(data, dict):
            if isinstance(data.get("items"), dict) and data["items"]:
                items = data["items"]
                st_chip = chip or (steps_list[0].get("chip", "管理芯") if steps_list else "管理芯")
                self._step_locked(f"read_vals:{st_chip}", f"读取工程量数据 ({st_chip})", f"共 {len(items)} 项", "ok", sum_el)
                for oad, info in items.items():
                    if not isinstance(info, dict):
                        continue
                    unit = UNIT_LABELS.get(info.get("unit"), "")
                    val_str = f"{info.get('value', '-')}" + (f" {unit}" if unit else "")
                    raw_v = info.get("raw")
                    sc = info.get("scale")
                    extra = f"raw={raw_v[1] if isinstance(raw_v, list) and len(raw_v) == 2 else raw_v}" + (f" (1e{sc})" if sc is not None else "")
                    self._append_data_locked(DataRow(clk, st_chip, str(oad), oad_label(str(oad)), val_str, extra, "bright_white"))
                return

            if isinstance(data.get("records"), list) and "subclass" in data:
                self._emit_freeze_records_locked(clk, chip or (steps_list[0].get("chip", "管理芯") if steps_list else "管理芯"), data, sum_el)
                return

            if "clocks" in data and "parameters" in data:
                n_p = len(data.get("parameters") or [])
                n_c = len(data.get("clocks") or {})
                self._step_locked("snapshot", "保存电表原态", f"表钟 {n_c} / 参数 {n_p} 项", "ok", sum_el)
                for c_chip, c_val in (data.get("clocks") or {}).items():
                    if isinstance(c_val, str):
                        self.meter_clock = c_val
                    self._append_data_locked(DataRow(clk, str(c_chip), "40000200", "原态表钟", short_val(c_val), "原态快照", "cyan"))
                for p in (data.get("parameters") or [])[:12]:
                    if isinstance(p, dict):
                        p_oad = str(p.get("oad") or "-")
                        p_val, p_det = format_oad_value(p_oad, p.get("value"))
                        self._append_data_locked(DataRow(clk, str(p.get("chip") or "管理芯"), p_oad, oad_label(p_oad), p_val, "原态快照", "cyan", p_det))
                return

            if short_name == "read_raw_values" and data:
                st_chip = chip or (steps_list[0].get("chip", "管理芯") if steps_list else "管理芯")
                self._step_locked(f"read_vals:{st_chip}", f"读取电表数据 ({st_chip})", f"原始 {len(data)} 项", "ok", sum_el)
                for oad, val in list(data.items())[:15]:
                    v_str, v_det = format_oad_value(str(oad), val)
                    self._append_data_locked(DataRow(clk, st_chip, str(oad), oad_label(str(oad)), v_str, "原始值", "white", v_det))
                return

            if short_name in ("read_event_snapshot", "read_event_snapshots"):
                snaps = data.values() if short_name == "read_event_snapshots" else [data]
                for item in snaps:
                    if not isinstance(item, dict) or "oi" not in item:
                        continue
                    oi = str(item.get("oi") or "-")
                    cnt = (item.get("count") or {}).get("decoded") if isinstance(item.get("count"), dict) else None
                    recs = (item.get("records") or {}).get("decoded") if isinstance(item.get("records"), dict) else None
                    n_rec = len(recs) if isinstance(recs, list) else 0
                    self._append_data_locked(DataRow(clk, chip or "管理芯", f"{oi}0200", oad_label(oi), f"次数={cnt if cnt is not None else '-'} · 记录={n_rec}条", f"{sum_el:.2f}s" if sum_el is not None else "-", "bright_cyan"))
                return

            if short_name in ("read_energy_comparison",):
                rows = data.get("rows") if isinstance(data.get("rows"), list) else []
                for row in rows[:20]:
                    if isinstance(row, dict):
                        oi = str(row.get("oi") or "-")
                        self._append_data_locked(DataRow(clk, "双芯", oi, oad_label(oi), f"管={row.get('manage')} / 计={row.get('meter')}", f"差={row.get('difference')}", "bright_green" if row.get("difference") in (0, "0", None) else "bold yellow"))
                if rows:
                    return

        if isinstance(data, list) and short_name in ("read_energy_digits", "read_slots"):
            st_chip = chip or (steps_list[0].get("chip", "管理芯") if steps_list else "管理芯")
            for row in data[:20]:
                if isinstance(row, dict):
                    oi = str(row.get("oi") or row.get("oad") or "-")
                    slot = row.get("slot")
                    val = row.get("energy_6_composed") if "energy_6_composed" in row else row.get("value")
                    self._append_data_locked(DataRow(clk, st_chip, oi, f"{oad_label(oi)}{f' 槽{slot}' if slot is not None else ''}", short_val(val), f"差={row.get('difference')}" if row.get("difference") is not None else "-", "bright_white"))
            if data:
                return

        addr = str(res.get("address") or "-")
        if op == "write":
            ok = dar in (0, None) and not err
            self._step_locked(f"write:{addr[:4]}", f"写入参数 {addr}", f"DAR={dar if dar is not None else 'OK'}", "ok" if ok else "fail", el)
            self._append_data_locked(DataRow(clk, chip or "管理芯", addr, f"写 {oad_label(addr)}", fmt_dar(dar) if dar is not None else "OK", el_s, "green" if ok else "bold red"))
        elif op == "action":
            ok = dar in (0, None) and not err
            self._step_locked(f"action:{addr[:4]}", f"执行动作 {addr}", f"DAR={dar if dar is not None else 'OK'}", "ok" if ok else "fail", el)
            self._append_data_locked(DataRow(clk, chip or "管理芯", addr, f"动作 {oad_label(addr)}", fmt_dar(dar) if dar is not None else "OK", el_s, "bright_yellow" if ok else "bold red"))
        elif op == "read" and addr == "40000200":
            val = short_val(res.get("decoded"))
            self.meter_clock = val
            self._step_locked("read_clock", f"读取表钟 ({chip or '管理芯'})", val, "ok", el)
            self._append_data_locked(DataRow(clk, chip or "管理芯", addr, "表钟", val, el_s, "bright_white"))
        elif op == "read" and addr != "-":
            ok = not err and dar in (None, 0)
            if dar not in (None, 0):
                val_s, det = fmt_dar(dar), None
            elif err:
                val_s, det = _clip_text(err, 56), None
            else:
                val_s, det = format_oad_value(addr, res.get("decoded"))
            self._step_locked(f"read:{addr[:4]}", f"读取对象 {addr}", oad_label(addr), "ok" if ok else "fail", el)
            self._append_data_locked(DataRow(clk, chip or "管理芯", addr, oad_label(addr), val_s, el_s, "white" if ok else "bold red", det))
        elif isinstance(data, list) and "restore" in name:
            self._step_locked("restore", "恢复电表原态", f"已恢复 {len(data)} 项", "ok")
        elif steps_list:
            self._emit_steps_fallback_locked(clk, steps_list)

    def _emit_freeze_records_locked(self, clk: str, st_chip: str, data: Dict[str, Any], sum_el: Optional[float]) -> None:
        recs = data.get("records") or []
        rec_oad = str(data.get("record_oad") or f"50{int(data.get('subclass', 0)):02X}0200")
        self._step_locked(f"freeze_all:{st_chip}", f"采集全量冻结数据 ({st_chip})", f"{rec_oad} · {len(recs)} 条", "ok", sum_el)
        for rec in recs:
            if not isinstance(rec, dict):
                continue
            vals = rec.get("values") or {}
            pairs = []
            det_rows = []
            for k, v in vals.items():
                if isinstance(v, dict):
                    u = UNIT_LABELS.get(v.get("unit"), "")
                    vv = f"{v.get('value', '-')} {u}".strip() if "value" in v else _atom_str(v)
                    rv = str(v.get("raw", "-"))
                else:
                    vv, rv = _atom_str(v), "-"
                det_rows.append({"oad": str(k), "name": oad_label(str(k)), "value": vv, "raw": rv})
                if len(pairs) < 3:
                    pairs.append(f"{oad_label(str(k))}={vv}")
            more = f" +{len(vals)-3}项" if len(vals) > 3 else ""
            if rec.get("empty") is True:
                val_txt, st = "(无记录)", "dim"
            else:
                val_txt, st = (" · ".join(pairs) + more) or f"共 {len(vals)} 项", "bright_green"
            detail = {
                "kind": "freeze_record",
                "oad": rec_oad,
                "meta": [
                    {"k": "记录 OAD", "v": rec_oad},
                    {"k": "冻结序号", "v": str(rec.get("sequence", "-"))},
                    {"k": "冻结时标", "v": str(rec.get("stamp", "-"))},
                    {"k": "通道/项数", "v": f"ch={rec.get('channel', 0)} · {len(vals)} 项"},
                ],
                "columns": [
                    {"key": "oad", "label": "关联 OAD", "align": "left", "mono": True},
                    {"key": "name", "label": "对象名称", "align": "left"},
                    {"key": "value", "label": "冻结值", "align": "right", "mono": True},
                ],
                "rows": det_rows,
                "raw": rec,
            }
            self._append_data_locked(DataRow(
                clk, st_chip, f"{rec_oad}#{rec.get('sequence', '-')}",
                f"时标 {rec.get('stamp', '-')}",
                val_txt,
                f"ch={rec.get('channel', 0)}",
                st,
                detail,
            ))

    def _emit_steps_fallback_locked(self, clk: str, steps_list: List[Any], limit: int = 20) -> None:
        for st in steps_list[:limit]:
            if not isinstance(st, dict) or not st.get("address"):
                continue
            s_oad = str(st.get("address"))
            s_dar = st.get("dar")
            s_err = st.get("error")
            det = None
            if s_dar not in (None, 0):
                val_s = fmt_dar(s_dar)
            elif s_err:
                val_s = _clip_text(s_err, 56)
            elif "decoded" in st:
                val_s, det = format_oad_value(s_oad, st.get("decoded"))
            else:
                val_s = str(st.get("response_choice") or "OK")
            st_style = "bold red" if (s_err or s_dar not in (None, 0)) else "white"
            st_el = f"{float(st['elapsed']):.2f}s" if isinstance(st.get("elapsed"), (int, float)) else "-"
            self._append_data_locked(DataRow(clk, str(st.get("chip") or "管理芯"), s_oad, oad_label(s_oad), val_s, st_el, st_style, det))

    def _handle_domain_service_result_locked(
        self,
        clk: str,
        name: str,
        short_name: str,
        res: Dict[str, Any],
        data: Any,
        steps_list: List[Any],
        sum_el: Optional[float],
    ) -> bool:
        stopped = bool(res.get("stopped"))
        reason = str(res.get("reason") or "")
        el_s = f"{sum_el:.2f}s" if sum_el is not None else "-"
        if short_name == "cross_time" and isinstance(data, dict):
            clocks_d = data.get("clocks") or {}
            clk_txt = " / ".join(f"{k}={v}" for k, v in clocks_d.items()) if clocks_d else (reason or "-")
            for v in clocks_d.values():
                if isinstance(v, str) and len(v) >= 19:
                    self.meter_clock = v
            self._append_data_locked(DataRow(clk, "双芯", "40000200", f"跨点 {data.get('boundary', '-')}", short_val(clk_txt, 54), el_s, "bold red" if stopped else "bright_green"))
            return True
        if short_name == "collect_clock_change" and isinstance(data, dict):
            for tag, key in (("校时前", "before"), ("校时后", "after")):
                blk = data.get(key)
                if isinstance(blk, dict):
                    txt = " / ".join(f"{c}={v.get('decoded') if isinstance(v, dict) else v}" for c, v in blk.items())
                    self._append_data_locked(DataRow(clk, "双芯", "40000200", f"{tag}表钟", short_val(txt, 54), el_s, "cyan" if tag == "校时前" else "bright_green"))
            return True
        if short_name == "collect_clear_evidence" and isinstance(data, dict):
            for key, label in (("energy", "清零后电量"), ("events", "清零后事件"), ("freezes", "清零后冻结")):
                blk = data.get(key)
                if isinstance(blk, dict):
                    self._append_data_locked(DataRow(clk, "管理芯", key, label, f"共 {len(blk)} 项", el_s, "bright_cyan"))
            return True
        if short_name == "read_neutral_current_evidence" and isinstance(data, dict):
            cur = data.get("current")
            if isinstance(cur, dict):
                c_val, c_det = format_oad_value("20010200", cur.get("decoded") if "decoded" in cur else cur)
                self._append_data_locked(DataRow(clk, "管理芯", "20010200", "电流监测", c_val, el_s, "bright_white", c_det))
            ev = data.get("event")
            if isinstance(ev, dict):
                cnt = (ev.get("count") or {}).get("decoded") if isinstance(ev.get("count"), dict) else None
                self._append_data_locked(DataRow(clk, "管理芯", "30400200", "零线电流异常事件", f"次数={cnt if cnt is not None else '-'}", el_s, "bright_yellow", {"kind": "kv", "oad": "30400200", "items": [{"k": "累计次数", "v": str(cnt)}], "raw": ev}))
            return True
        if short_name in ("activate_day_tables", "activate_zone_table") and isinstance(data, dict):
            w = data.get("write") if isinstance(data.get("write"), dict) else {}
            oad = str(w.get("address") or ("40090200" if short_name == "activate_day_tables" else "40080200"))
            label = "激活备用日时段表" if short_name == "activate_day_tables" else "激活备用年时区表"
            self._append_data_locked(DataRow(clk, "管理芯", oad, label, reason if stopped else "切套并回读完成", el_s, "bold red" if stopped else "bold green"))
            return True
        if short_name == "snapshot_rate_config" and isinstance(data, dict):
            dc = len(data.get("day_current") or {})
            db = len(data.get("day_backup") or {})
            zc = len(data.get("zone_current") or {})
            self._append_data_locked(DataRow(clk, "管理芯", "4016/4014", "费率配置快照", f"日表 {dc}/{db} · 时区 {zc}", el_s, "bold red" if stopped else "cyan"))
            return True
        if short_name == "restore_rate_config" and isinstance(data, list):
            ok_n = sum(1 for r in data if isinstance(r, dict) and not r.get("error") and not r.get("skipped"))
            self._append_data_locked(DataRow(clk, "管理芯", "费率恢复", "恢复费率配置", reason if stopped else f"完成 {ok_n}/{len(data)} 项", el_s, "bold red" if stopped else "green"))
            return True
        if short_name == "restore_state" and isinstance(data, list):
            self._append_data_locked(DataRow(clk, "双芯", "原态恢复", "恢复电表原态", reason if stopped else f"已恢复 {len(data)} 项", el_s, "bold red" if stopped else "green"))
            return True
        if short_name == "collect_freezes" and isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue
                sub = item.get("subclass", 0)
                rec_oad = f"50{int(sub):02X}0200"
                err = item.get("error")
                col = item.get("collection") or {}
                col_data = col.get("data") if isinstance(col.get("data"), dict) else {}
                st_ok = not err and not col.get("stopped")
                stamp = str(col_data.get("stamp") or "").strip()
                recs = col_data.get("records") if isinstance(col_data.get("records"), list) else []
                if not stamp and recs and isinstance(recs[0], dict):
                    stamp = str(recs[0].get("stamp") or "").strip()
                if isinstance(err, dict):
                    val = str(err.get("message") or err)
                elif col.get("stopped"):
                    val = str(col.get("reason") or "已中止")
                else:
                    vals = col_data.get("values") if isinstance(col_data.get("values"), dict) else (recs[0].get("values") if recs and isinstance(recs[0], dict) and isinstance(recs[0].get("values"), dict) else {})
                    if vals:
                        pairs = [f"{oad_label(str(k))}={_atom_str(v)}" for k, v in list(vals.items())[:3]]
                        val = " · ".join(pairs) + (f" +{len(vals)-3}项" if len(vals) > 3 else "")
                    elif recs:
                        val = f"已采 {len(recs)} 条冻结记录"
                    else:
                        val = "冻结采集完成"
                lbl = f"时标 {stamp}" if stamp else f"冻结 {item.get('name', '-')}"
                det = {"kind": "freeze_record", "oad": rec_oad, "meta": [{"k": "冻结类型", "v": str(item.get("name") or rec_oad)}, {"k": "冻结时标", "v": stamp or "-"}], "raw": item}
                self._append_data_locked(DataRow(clk, "管理芯", rec_oad, lbl, _clip_text(val, 60), el_s, "bright_green" if st_ok else "bold red", det))
            return True
        if short_name == "read_freeze_all_data" and isinstance(data, dict) and isinstance(data.get("records"), list):
            st_chip = (steps_list[0].get("chip", "管理芯") if steps_list and isinstance(steps_list[0], dict) else "管理芯")
            self._emit_freeze_records_locked(clk, st_chip, data, sum_el)
            return True
        return False

    def _handle_ble_service_result_locked(self, clk: str, short_name: str, data: Dict[str, Any]) -> None:
        if short_name == "read_bluetooth_state":
            labels = {
                "modules": ("F20B0200", "蓝牙模块列表"),
                "slaves": ("F20B0400", "蓝牙从机列表"),
                "connections": ("F20B0500", "蓝牙连接信息"),
                "parameters": ("F20B0600", "蓝牙工作参数"),
                "locks": ("F20B0700", "蓝牙锁具列表"),
                "communication_address": ("40010200", "电表通信地址"),
                "clock": ("40000200", "控制串口表钟"),
            }
            for k, (oad, cn) in labels.items():
                item = data.get(k)
                if not isinstance(item, dict):
                    continue
                el = item.get("elapsed")
                el_s = f"{float(el):.2f}s" if isinstance(el, (int, float)) else "-"
                if item.get("response_choice") == "Data":
                    dec = item.get("decoded")
                    val, det = format_oad_value(oad, dec)
                    if k == "modules" and isinstance(dec, list) and dec and isinstance(dec[0], dict):
                        info0 = dec[0].get("info") if isinstance(dec[0].get("info"), dict) else {}
                        val = f"共{len(dec)}个 ({info0.get('description') or '-'})"
                        if item.get("diagnostics"):
                            val += " [2字段兼容]"
                    self._append_data_locked(DataRow(clk, "管理芯", oad, cn, val, el_s, "bright_green", det))
                else:
                    self._append_data_locked(DataRow(clk, "管理芯", oad, cn, fmt_dar(item.get("dar")), el_s, "bold yellow"))
        elif short_name == "configure_bluetooth":
            writes = data.get("writes") or {}
            comp = data.get("comparison") or {}
            oad_map = {"slaves": "F20B0400", "parameters": "F20B0600", "locks": "F20B0700"}
            for k, w in writes.items():
                if not isinstance(w, dict):
                    continue
                eq = comp.get(k)
                val = "写入且回读一致" if eq is True else fmt_dar(w.get("dar"))
                self._append_data_locked(DataRow(clk, "管理芯", oad_map.get(k, k), f"配置 {oad_label(oad_map.get(k, k))}", val, "回读比对", "bold green" if eq is True else "bold yellow"))
        elif short_name == "collect_bluetooth_communication":
            scan = data.get("scan") or []
            tgt = str(data.get("target") or "-")
            hit = next((d for d in scan if isinstance(d, dict) and str(d.get("address", "")).lower() == tgt.lower()), None)
            if hit:
                self._append_data_locked(DataRow(clk, "BLE", tgt[-8:], "蓝牙广播扫描", f"命中 {hit.get('name') or '-'} (RSSI={hit.get('rssi')}dBm)", f"共扫{len(scan)}台", "bold bright_green"))
            else:
                self._append_data_locked(DataRow(clk, "BLE", tgt[-8:], "蓝牙广播扫描", f"未命中目标 (共扫{len(scan)}台)", "-", "bold red"))
            for ph, ph_cn in (("first_connection", "BLE首次通信"), ("reconnection", "BLE重连通信"), ("idle", "BLE空闲观察")):
                pv = data.get(ph)
                if not isinstance(pv, dict):
                    continue
                pd = pv.get("data") or {}
                connected = pd.get("connected")
                mtu = (pd.get("state") or {}).get("mtu") if isinstance(pd.get("state"), dict) else None
                if pv.get("stopped"):
                    self._append_data_locked(DataRow(clk, "BLE", ph[:10], ph_cn, str(pv.get("reason") or "中断")[:46], f"{'已连' if connected else '未连'} MTU={mtu or '-'}", "bold red"))
                else:
                    extra = f"观察{pd['idle']['observed_seconds']}s 断开={pd['idle']['disconnected']}" if isinstance(pd.get("idle"), dict) else f"读{len(pd.get('reads') or [])}项 MTU={mtu or '-'}"
                    clk_r = pd.get("clock_read") if isinstance(pd.get("clock_read"), dict) else {}
                    val = f"表钟={short_val(clk_r.get('decoded'))}" if clk_r.get("decoded") else "链路正常"
                    self._append_data_locked(DataRow(clk, "BLE", ph[:10], ph_cn, val, extra, "bold bright_green"))
                for r in (pd.get("reads") or [])[:15]:
                    op = r.get("operation") if isinstance(r, dict) else None
                    if isinstance(op, dict) and op.get("response_choice") == "Data":
                        r_oad = str(r.get("oad") or op.get("address") or "-")
                        self._append_data_locked(DataRow(clk, "BLE", r_oad, f"R{r.get('round', '')} {oad_label(r_oad)}", short_val(op.get("decoded")), f"{float(op.get('elapsed') or 0):.2f}s", "bright_white"))
        elif short_name == "collect_bluetooth_switch":
            for ph, cn in (("disable", "关闭蓝牙验证"), ("enable", "开启蓝牙验证")):
                pv = data.get(ph)
                if not isinstance(pv, dict):
                    continue
                cmd = pv.get("command") or {}
                conn = pv.get("connection") or {}
                ok = (cmd.get("dar") in (0, None)) and not conn.get("stopped")
                val = f"{fmt_dar(cmd.get('dar'))} · 广播可见={pv.get('visible')}"
                self._append_data_locked(DataRow(clk, "管理芯", "F20B0300", cn, val, str(conn.get("reason") or "OK")[:18], "bold green" if ok else "bold yellow"))
        elif short_name == "collect_bluetooth_pulse":
            cmd = data.get("command") or {}
            ex = data.get("exit") or {}
            ok = cmd.get("dar") in (0, None) and ex.get("dar") in (0, None)
            self._append_data_locked(DataRow(clk, "管理芯", "F20B8000", "蓝牙检定脉冲", f"启动{fmt_dar(cmd.get('dar'))} / 退出{fmt_dar(ex.get('dar'))}", f"保持{data.get('observed_seconds', '-')}s", "bold green" if ok else "bold yellow"))
        elif short_name == "restore_bluetooth_config":
            skipped = data.get("skipped") or {}
            comp = data.get("comparison") or {}
            for k in set(list(skipped.keys()) + list(comp.keys())):
                if k in skipped:
                    self._append_data_locked(DataRow(clk, "管理芯", k, "恢复蓝牙配置", f"跳过: {skipped[k]}", "-", "yellow"))
                else:
                    self._append_data_locked(DataRow(clk, "管理芯", k, "恢复蓝牙配置", "恢复一致" if comp.get(k) else "未确认", "-", "green" if comp.get(k) else "yellow"))

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            done_n = sum(1 for s in self.steps if s.status in ("ok", "fail"))
            return {
                "plan_rel": self.plan.rel_path,
                "plan_name": self.plan.name,
                "plan_title": self.plan.title,
                "save_log": self.save_log,
                "open_console": self.open_console,
                "state": self.state,
                "returncode": self.returncode,
                "started_at": self.started_at,
                "elapsed": round(self.elapsed(), 2),
                "port": self.port,
                "meter_clock": self.meter_clock,
                "in_factory": self.in_factory,
                "log_path": self.log_path,
                "tx_count": self.tx_count,
                "rx_count": self.rx_count,
                "error_msg": self.error_msg,
                "steps": list(self.steps),
                "step_done": done_n,
                "step_total": len(self.steps),
                "tables": self.sheet.tables_dict(),
                "data_rows": list(self.data_rows),
                "frame_rows": list(self.frame_rows),
                "event_rows": list(self.event_rows),
                "live_log": list(self.live_log),
                "output_lines": list(self.output_lines),
                "seq": self.seq,
            }

    def to_dict(self) -> Dict[str, Any]:
        snap = self.snapshot()
        snap["steps"] = [asdict(s) for s in snap["steps"]]
        snap["data_rows"] = [asdict(r) for r in snap["data_rows"]]
        snap["frame_rows"] = [asdict(f) for f in snap["frame_rows"]]
        snap["event_rows"] = [asdict(e) for e in snap["event_rows"]]
        snap["live_log"] = [asdict(x) for x in snap["live_log"]]
        return snap


def _first_doc_line(doc: Optional[str]) -> str:
    if not doc:
        return ""
    for line in doc.splitlines():
        text = line.strip().strip("-= ")
        if text:
            return text[:80]
    return ""


def _format_sig(node: ast.FunctionDef) -> str:
    args = [a.arg for a in node.args.posonlyargs + node.args.args]
    if node.args.vararg:
        args.append("*" + node.args.vararg.arg)
    for a in node.args.kwonlyargs:
        args.append(a.arg)
    if node.args.kwarg:
        args.append("**" + node.args.kwarg.arg)
    joined = ", ".join(args[:5]) + (", ..." if len(args) > 5 else "")
    return f"{node.name}({joined})"


def _ast_const_str(node: Optional[ast.AST]) -> Optional[str]:
    if node is None:
        return None
    if isinstance(node, ast.Constant):
        return None if node.value is None else str(node.value)
    try:
        return ast.unparse(node)
    except Exception:
        return None


def _parse_python_file(path: Path) -> Tuple[str, int, List[str], Set[str], List[str], List[CliOption]]:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    lines = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return "", lines, [], set(), [], []
    summary = _first_doc_line(ast.get_docstring(tree))
    exports: List[str] = []
    imports: Set[str] = set()
    flags: List[str] = []
    options: List[CliOption] = []
    seen_opt: Set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            exports.append(f"class {node.name}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            exports.append(_format_sig(node))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod:
                imports.add(mod)
                for alias in node.names:
                    if alias.name != "*":
                        imports.add(f"{mod}.{alias.name}")
        elif isinstance(node, ast.Call):
            fn = node.func
            fn_name = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
            if fn_name == "add_argument":
                arg_flags = [
                    arg.value for arg in node.args
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.startswith("-")
                ]
                flags.extend(arg_flags)
                if arg_flags:
                    primary = next((f for f in arg_flags if f.startswith("--")), arg_flags[0])
                    if primary not in seen_opt:
                        seen_opt.add(primary)
                        kw = {k.arg: k.value for k in node.keywords if k.arg}
                        act = _ast_const_str(kw.get("action")) or ""
                        is_bool = act in ("store_true", "store_false")
                        default_s = _ast_const_str(kw.get("default"))
                        help_s = _ast_const_str(kw.get("help")) or ""
                        choices: List[str] = []
                        ch_node = kw.get("choices")
                        if isinstance(ch_node, (ast.Tuple, ast.List)):
                            for elt in ch_node.elts:
                                cs = _ast_const_str(elt)
                                if cs is not None:
                                    choices.append(cs)
                        options.append(CliOption(flag=primary, is_bool=is_bool, default=default_s, help=help_s, choices=choices))
            elif fn_name == "guard_argv":
                for kw in node.keywords:
                    if kw.arg == "allow" and isinstance(kw.value, (ast.Tuple, ast.List)):
                        for elt in kw.value.elts:
                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                                flags.append(elt.value)
                                if elt.value not in seen_opt:
                                    seen_opt.add(elt.value)
                                    options.append(CliOption(flag=elt.value, is_bool=True))
    return summary, lines, exports, imports, list(dict.fromkeys(flags)), options


def _extract_direct_engines(imports: Set[str]) -> Set[str]:
    found: Set[str] = set()
    for imp in imports:
        head = imp.split(".", 1)[0]
        if head in ENGINE_META:
            found.add(head)
    return found


def _extract_app_refs(imports: Set[str], known_apps: Set[str]) -> List[str]:
    found: List[str] = []
    for imp in sorted(imports):
        if imp in known_apps:
            found.append(imp)
        elif imp.startswith("application."):
            parts = imp.split(".")
            for n in (3, 2):
                cand = ".".join(parts[:n])
                if cand in known_apps:
                    found.append(cand)
                    break
    return list(dict.fromkeys(found))


def _plan_log_tokens(stem: str) -> Tuple[str, str]:
    key = stem.lstrip("_")
    if key.startswith("test_"):
        key = key[5:]
    tokens = [t for t in key.split("_") if t]
    prefix = "_".join(tokens[:2]) if len(tokens) >= 2 else key
    return key.lower(), prefix.lower()


def _latest_log_time(log_dir: Path, stem: str) -> str:
    if not log_dir.is_dir():
        return "-"
    key, prefix = _plan_log_tokens(stem)
    best_mtime = 0.0
    try:
        with os.scandir(log_dir) as it:
            for entry in it:
                name = entry.name.lower()
                if not name.endswith(".log"):
                    continue
                if prefix and (prefix in name or key in name):
                    st = entry.stat()
                    if st.st_mtime > best_mtime:
                        best_mtime = st.st_mtime
    except OSError:
        return "-"
    return datetime.fromtimestamp(best_mtime).strftime("%m-%d %H:%M") if best_mtime > 0 else "-"


def list_plan_logs(plan: PlanInfo, limit: int = 30) -> List[Dict[str, Any]]:
    log_dir = plan.log_dir
    if log_dir is None or not log_dir.is_dir() or plan.path is None:
        return []
    key, prefix = _plan_log_tokens(plan.path.stem)
    items: List[Tuple[float, Dict[str, Any]]] = []
    try:
        with os.scandir(log_dir) as it:
            for entry in it:
                if not entry.is_file():
                    continue
                lname = entry.name.lower()
                if not lname.endswith((".log", ".json", ".html")):
                    continue
                if prefix and not (prefix in lname or key in lname):
                    continue
                st = entry.stat()
                rel = Path(entry.path).resolve().relative_to(ROOT).as_posix()
                items.append((st.st_mtime, {
                    "name": entry.name,
                    "rel_path": rel,
                    "ext": Path(entry.name).suffix.lower(),
                    "size": st.st_size,
                    "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                }))
    except OSError:
        return []
    items.sort(key=lambda x: x[0], reverse=True)
    return [row for _, row in items[:limit]]


def _human_title(stem: str, summary: str, folder: Path) -> str:
    if summary:
        return summary
    parts = stem.lstrip("_").split("_")
    if len(parts) >= 3 and parts[0] == "test" and parts[1].isdigit() and parts[2].isdigit():
        note_path = folder / f"{parts[1]}-{parts[2]}说明.txt"
        if note_path.is_file():
            first = note_path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
            if first:
                return first[0].strip()
        return f"{parts[1]}-{parts[2]} {' '.join(parts[3:])}".strip()
    return stem


def scan_workspace() -> WorkspaceCatalog:
    engines: Dict[str, List[ModuleInfo]] = {k: [] for k in ENGINE_ORDER}
    for eng in ENGINE_ORDER:
        eng_dir = ROOT / "src" / eng
        if not eng_dir.is_dir():
            continue
        for p in sorted(eng_dir.glob("*.py")):
            if p.name == "__init__.py":
                continue
            summary, lines, exports, imports, _, _ = _parse_python_file(p)
            engines[eng].append(ModuleInfo(
                name=f"{eng}.{p.stem}",
                path=p,
                rel_path=p.relative_to(ROOT).as_posix(),
                category="engine",
                group=eng,
                summary=summary or ENGINE_META[eng][0],
                lines=lines,
                exports=exports,
                imports=imports,
                engines=[eng],
            ))

    apps: List[ModuleInfo] = []
    app_dir = ROOT / "application"
    if app_dir.is_dir():
        for p in sorted(app_dir.rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            rel = p.relative_to(app_dir)
            if rel.as_posix() in ("__init__.py", "services/__init__.py", "debug/__init__.py"):
                continue
            if rel.as_posix() == "meter/__init__.py":
                mod_name, group = "application.meter", "领域能力"
            elif rel.parts[0] == "services":
                mod_name, group = f"application.services.{p.stem}", "编排服务"
            elif rel.parts[0] == "debug" or p.name == "execution.py":
                mod_name = "application.execution" if p.name == "execution.py" else f"application.debug.{p.stem}"
                group = "调试封装"
            else:
                mod_name, group = f"application.{p.stem}", "领域能力"
            summary, lines, exports, imports, _, _ = _parse_python_file(p)
            apps.append(ModuleInfo(
                name=mod_name,
                path=p,
                rel_path=p.relative_to(ROOT).as_posix(),
                category="app",
                group=group,
                summary=summary or mod_name,
                lines=lines,
                exports=exports,
                imports=imports,
            ))

    app_map = {a.name: a for a in apps}
    known_apps = set(app_map)
    direct_eng = {a.name: _extract_direct_engines(a.imports) for a in apps}
    app_deps = {a.name: set(_extract_app_refs(a.imports, known_apps)) - {a.name} for a in apps}

    def resolve_engines(name: str, seen: Set[str]) -> Set[str]:
        if name in seen:
            return set()
        seen.add(name)
        res = set(direct_eng.get(name, set()))
        for dep in app_deps.get(name, set()):
            res |= resolve_engines(dep, seen)
        return res

    for app in apps:
        resolved = resolve_engines(app.name, set())
        app.engines = [e for e in ENGINE_ORDER if e in resolved]
    apps.sort(key=lambda a: (APP_GROUP_ORDER.index(a.group), a.name))

    models: List[ModelInfo] = []
    project_dir = ROOT / "project"
    if project_dir.is_dir():
        for sub in sorted(p for p in project_dir.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))):
            metas = sorted(sub.glob("*.meta.json"))
            if not metas:
                continue
            meta_path = metas[0]
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
            except Exception:
                meta = {}
            env = meta.get("environment", {})
            tbl = meta.get("table", {})
            chips = dict(tbl.get("chips") or {})
            if not chips:
                if "af_manage" in tbl:
                    chips["管理芯"] = tbl["af_manage"]
                if "af_meter" in tbl:
                    chips["计量芯"] = tbl["af_meter"]
            model = ModelInfo(
                name=sub.name,
                project_name=env.get("PROJECT", sub.name),
                mcu=env.get("MCU", "-"),
                table_addr=tbl.get("addr_645", "-"),
                chips=chips,
                meta_rel=meta_path.relative_to(ROOT).as_posix(),
            )
            for kind, dirname, log_dir in (
                ("tests_com", "tests_com", sub / "tests_com" / "log"),
                ("tests", "tests", ROOT / "log"),
            ):
                tdir = sub / dirname
                if not tdir.is_dir():
                    continue
                for p in sorted(tdir.glob("*.py")):
                    if p.name == "__init__.py":
                        continue
                    summary, lines, _, imports, flags, options = _parse_python_file(p)
                    used_apps = _extract_app_refs(imports, known_apps)
                    used_engs = _extract_direct_engines(imports)
                    for aname in used_apps:
                        used_engs.update(app_map[aname].engines)
                    plan = PlanInfo(
                        title=_human_title(p.stem, summary, tdir),
                        name=p.name,
                        kind=kind,
                        model=sub.name,
                        path=p,
                        rel_path=p.relative_to(ROOT).as_posix(),
                        cmd=[sys.executable, str(p)],
                        summary=summary or _human_title(p.stem, summary, tdir),
                        lines=lines,
                        cli_flags=flags,
                        cli_options=options,
                        apps=used_apps,
                        engines=[e for e in ENGINE_ORDER if e in used_engs],
                        last_log=_latest_log_time(log_dir, p.stem),
                        log_dir=log_dir,
                        blueprint=build_plan_blueprint(p.name, p),
                    )
                    if kind == "tests_com":
                        model.plans_com.append(plan)
                    else:
                        model.plans_wb.append(plan)
                    for aname in used_apps:
                        if plan.rel_path not in app_map[aname].dependents:
                            app_map[aname].dependents.append(plan.rel_path)
            models.append(model)

    ops_plans: List[PlanInfo] = []
    scripts_dir = ROOT / "scripts"
    if scripts_dir.is_dir():
        for p in sorted(scripts_dir.glob("*.py")):
            summary, lines, _, imports, flags, options = _parse_python_file(p)
            used_apps = _extract_app_refs(imports, known_apps)
            used_engs = _extract_direct_engines(imports)
            for aname in used_apps:
                used_engs.update(app_map[aname].engines)
            ops_plans.append(PlanInfo(
                title=summary or p.stem,
                name=p.name,
                kind="scripts",
                model="全局",
                path=p,
                rel_path=p.relative_to(ROOT).as_posix(),
                cmd=[sys.executable, str(p)],
                summary=summary or p.stem,
                lines=lines,
                cli_flags=flags,
                cli_options=options,
                apps=used_apps,
                engines=[e for e in ENGINE_ORDER if e in used_engs],
                log_dir=ROOT / "log",
                blueprint=build_plan_blueprint(p.name, p),
            ))
    env_mod = ROOT / "application" / "debug" / "environment.py"
    if env_mod.is_file():
        ops_plans.append(PlanInfo(
            title="本机白盒调试环境与工具链核对",
            name="application.debug.environment",
            kind="scripts",
            model="全局",
            path=env_mod,
            rel_path="application/debug/environment.py",
            cmd=[sys.executable, "-m", "application.debug.environment"],
            summary="核对本机 GDB、J-Link、依赖包与 launch.json 一致性",
            lines=env_mod.read_text(encoding="utf-8-sig", errors="replace").count("\n") + 1,
            apps=["application.debug.environment"],
            engines=["common"],
            blueprint=build_plan_blueprint("application.debug.environment", env_mod),
        ))

    for eng, mods in engines.items():
        for m in mods:
            short = m.name.split(".", 1)[1]
            for a in apps:
                if m.name in a.imports or (eng in a.imports and any(imp.endswith("." + short) for imp in a.imports)):
                    m.dependents.append(a.name)

    return WorkspaceCatalog(
        engines=engines,
        apps=apps,
        models=models,
        ops_plans=ops_plans,
        scanned_at=datetime.now().strftime("%H:%M:%S"),
    )


def catalog_to_dict(catalog: WorkspaceCatalog, capabilities: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    def mod_d(m: ModuleInfo) -> Dict[str, Any]:
        return {
            "name": m.name,
            "rel_path": m.rel_path,
            "category": m.category,
            "group": m.group,
            "summary": m.summary,
            "lines": m.lines,
            "exports": list(m.exports),
            "engines": list(m.engines),
            "dependents": list(m.dependents),
        }

    def plan_d(p: PlanInfo) -> Dict[str, Any]:
        return {
            "title": p.title,
            "name": p.name,
            "kind": p.kind,
            "model": p.model,
            "rel_path": p.rel_path,
            "cmd_preview": "python " + (f"-m {p.name}" if "-m" in p.cmd else p.rel_path),
            "summary": p.summary,
            "lines": p.lines,
            "cli_flags": list(p.cli_flags),
            "cli_options": [asdict(o) for o in p.cli_options],
            "apps": list(p.apps),
            "engines": list(p.engines),
            "last_log": p.last_log,
            "blueprint": apply_capabilities_to_blueprint(p.blueprint, capabilities) if p.blueprint else {},
        }

    return {
        "scanned_at": catalog.scanned_at,
        "engine_meta": {k: {"label": v[0], "desc": v[1]} for k, v in ENGINE_META.items()},
        "engine_order": list(ENGINE_ORDER),
        "engines": {k: [mod_d(m) for m in v] for k, v in catalog.engines.items()},
        "apps": [mod_d(a) for a in catalog.apps],
        "models": [
            {
                "name": m.name,
                "project_name": m.project_name,
                "mcu": m.mcu,
                "table_addr": m.table_addr,
                "chips": {ck: f"0x{cv:02X}" for ck, cv in m.chips.items()},
                "meta_rel": m.meta_rel,
                "plans_com": [plan_d(p) for p in m.plans_com],
                "plans_wb": [plan_d(p) for p in m.plans_wb],
            }
            for m in catalog.models
        ],
        "ops_plans": [plan_d(p) for p in catalog.ops_plans],
    }


class AraleController:
    """线程安全控制台状态机，供 GUI 服务驱动并广播变更。"""

    def __init__(self, save_log: bool = True):
        self.save_log = save_log
        self.catalog = scan_workspace()
        self.active_model = self.catalog.models[0].name if self.catalog.models else ""
        self.conn = ConnStatus()
        self.capabilities: Optional[Dict[str, Any]] = None
        self.cap_state: str = "idle"  # "idle" | "probing" | "ok" | "fail"
        self.cap_detail: str = ""
        self.active_run: Optional[LiveRunSession] = None
        self.sessions: Dict[str, LiveRunSession] = {}
        self.last_runs: Dict[str, Dict[str, Any]] = {}
        self.verdicts: List[Dict[str, Any]] = []  # 本次会话整表结论总表
        self.batch_state: Optional[Dict[str, Any]] = None  # 批跑/循环队列状态
        self._batch_cancel = threading.Event()
        self._batch_thread: Optional[threading.Thread] = None
        self._verdict_seq = 0
        self.version = 0
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._conn_thread: Optional[threading.Thread] = None
        self._cap_thread: Optional[threading.Thread] = None
        self._cap_proc: Optional[subprocess.Popen] = None
        self._stop_evt = threading.Event()
        self._last_ports = list_com_devices()
        threading.Thread(target=self._monitor_loop, daemon=True).start()
        self.trigger_conn_check()

    def _bump(self) -> None:
        with self._cond:
            self.version += 1
            self._cond.notify_all()

    def wait_for_change(self, since_version: int, timeout: float = 1.0) -> int:
        with self._cond:
            if self.version == since_version:
                self._cond.wait(timeout=timeout)
            return self.version

    def shutdown(self) -> None:
        self._stop_evt.set()
        self._bump()

    def has_active_run(self) -> bool:
        with self._lock:
            return (self.active_run is not None and self.active_run.is_running) or bool(self.batch_state and self.batch_state.get("running"))

    def _is_proc_running_locked(self) -> bool:
        return self.active_run is not None and self.active_run.is_running

    def _record_verdict_locked(self, sess: LiveRunSession, loop_no: int = 1) -> Dict[str, Any]:
        sd = sess.to_dict()
        tables = sd.get("tables") or []
        app_rows = sum(int(t.get("applicable_rows", len(t.get("rows") or []))) for t in tables)
        filled_rows = sum(int(t.get("filled_rows", 0)) for t in tables)
        fail_rows = sum(1 for t in tables for r in (t.get("rows") or []) if r.get("status") == "fail")
        warn_rows = sum(1 for t in tables for r in (t.get("rows") or []) if r.get("status") == "warn")
        rc = sd.get("returncode") if sd.get("returncode") is not None else -1
        state = str(sd.get("state") or "fail")
        if state == "stopped":
            verdict = "已终止"
        elif state == "ok" and rc == 0 and fail_rows == 0 and not sd.get("error_msg"):
            verdict = "合格"
        else:
            verdict = "不合格"
        self._verdict_seq += 1
        rec = {
            "id": self._verdict_seq,
            "rel_path": sess.plan.rel_path,
            "name": sess.plan.name,
            "title": sess.plan.title,
            "loop_no": loop_no,
            "state": state,
            "rc": rc,
            "elapsed": round(float(sd.get("elapsed") or 0.0), 1),
            "step_done": int(sd.get("step_done") or 0),
            "step_total": int(sd.get("step_total") or 0),
            "filled_rows": filled_rows,
            "applicable_rows": app_rows,
            "fail_rows": fail_rows,
            "warn_rows": warn_rows,
            "tx_count": int(sd.get("tx_count") or 0),
            "rx_count": int(sd.get("rx_count") or 0),
            "verdict": verdict,
            "error_msg": str(sd.get("error_msg") or ""),
            "ts": datetime.now().strftime("%H:%M:%S"),
            "log_path": str(sd.get("log_path") or ""),
        }
        self.verdicts.insert(0, rec)
        if len(self.verdicts) > 200:
            self.verdicts = self.verdicts[:200]
        return rec

    def clear_verdicts(self) -> None:
        with self._lock:
            self.verdicts.clear()
            self._bump()

    def find_plan(self, rel_path: str) -> Optional[PlanInfo]:
        with self._lock:
            for m in self.catalog.models:
                for p in m.plans_com + m.plans_wb:
                    if p.rel_path == rel_path:
                        return p
            for p in self.catalog.ops_plans:
                if p.rel_path == rel_path:
                    return p
        return None

    def set_model(self, model_name: str) -> bool:
        with self._lock:
            if any(m.name == model_name for m in self.catalog.models):
                self.active_model = model_name
                self.capabilities = None
                self.cap_state = "idle"
                self.cap_detail = ""
                self._bump()
                if not self.has_active_run():
                    self.cancel_cap_probe()
                    self.trigger_conn_check()
                return True
        return False

    def set_save_log(self, enabled: bool) -> None:
        with self._lock:
            self.save_log = bool(enabled)
            self._bump()

    def rescan(self) -> None:
        cat = scan_workspace()
        with self._lock:
            self.catalog = cat
            if not any(m.name == self.active_model for m in cat.models):
                self.active_model = cat.models[0].name if cat.models else ""
            self._bump()
        if not self.has_active_run():
            self.trigger_conn_check()

    def cancel_cap_probe(self) -> None:
        with self._lock:
            proc = self._cap_proc
            t = self._cap_thread
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if t is not None and t.is_alive():
            t.join(timeout=2.0)

    def trigger_cap_probe(self, port: Optional[str] = None) -> bool:
        with self._lock:
            if self.has_active_run():
                return False
            use_port = port or self.conn.port
            if not use_port:
                return False
            if self._cap_thread is not None and self._cap_thread.is_alive():
                return True
            m_name = self.active_model
            self.cap_state = "probing"
            self.cap_detail = f"正在后台只读探明 {use_port} 实表能力..."
            self._bump()

        def worker() -> None:
            env = ensure_pythonpath_env(os.environ.copy())
            env["RUNLOG_NO_FILE"] = "1"
            proc: Optional[subprocess.Popen] = None
            try:
                proc = subprocess.Popen(
                    [sys.executable, "-X", "utf8", "-c", _DISCOVERY_SCRIPT, str(ROOT), m_name, use_port],
                    cwd=str(ROOT),
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                )
                with self._lock:
                    self._cap_proc = proc
                stdout, stderr = proc.communicate(timeout=35)
                lines = [ln.strip() for ln in (stdout or "").splitlines() if ln.strip()]
                if proc.returncode == 0 and lines:
                    res = json.loads(lines[-1])
                    if res.get("ok") and isinstance(res.get("profile"), dict):
                        prof = res["profile"]
                        frz_ok = sum(1 for f in (prof.get("freezes") or {}).values() if f.get("supported") and f.get("count", 0) > 0)
                        ev_ok = sum(1 for e in (prof.get("events") or {}).values() if e.get("supported"))
                        with self._lock:
                            if not self.has_active_run() and self.conn.state == "ok":
                                self.capabilities = prof
                                self.cap_state = "ok"
                                self.cap_detail = f"冻结 {frz_ok}/{len(prof.get('freezes') or {})} · 事件 {ev_ok}/{len(prof.get('events') or {})} ({prof.get('elapsed', 0)}s)"
                                self._bump()
                        return
                    err_msg = res.get("error") or "能力探明返回异常"
                else:
                    err_msg = ((stderr or "").strip().splitlines() or [f"exit={proc.returncode}"])[-1]
                with self._lock:
                    if not self.has_active_run():
                        self.cap_state = "fail"
                        self.cap_detail = err_msg[:100]
                        self._bump()
            except Exception as exc:
                if proc is not None and proc.poll() is None:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                with self._lock:
                    if not self.has_active_run():
                        self.cap_state = "fail"
                        self.cap_detail = f"{type(exc).__name__}: {exc}"[:100]
                        self._bump()
            finally:
                with self._lock:
                    if self._cap_proc is proc:
                        self._cap_proc = None

        t = threading.Thread(target=worker, daemon=True)
        self._cap_thread = t
        t.start()
        return True

    def trigger_conn_check(self, *, silent: bool = False) -> bool:
        with self._lock:
            if self.has_active_run():
                return False
            if self._conn_thread is not None and self._conn_thread.is_alive():
                return True
            m_name = self.active_model
            if not silent:
                self.conn = ConnStatus(
                    state="checking",
                    ports=list(self.conn.ports),
                    detail="正在检测串口与电表应答...",
                    checked_at=self.conn.checked_at,
                    seq=self.conn.seq + 1,
                )
                self._bump()

        def worker() -> None:
            if not silent:
                self.cancel_cap_probe()
            res = probe_connection_once(m_name)
            should_discover = False
            with self._lock:
                if self.has_active_run():
                    return
                res.seq = self.conn.seq + 1
                prev_state = self.conn.state
                self.conn = res
                if res.state == "ok" and res.port:
                    if prev_state != "ok" or not self.capabilities:
                        self.capabilities = None
                        self.cap_state = "probing"
                        self.cap_detail = f"已连通 {res.port}，即将探明实表能力..."
                        should_discover = not self.has_active_run()
                else:
                    self.capabilities = None
                    self.cap_state = "idle"
                    self.cap_detail = ""
                self._bump()
            if should_discover:
                self.trigger_cap_probe(res.port)

        t = threading.Thread(target=worker, daemon=True)
        self._conn_thread = t
        t.start()
        return True

    def wait_conn_check(self) -> None:
        t = self._conn_thread
        if t is not None and t.is_alive():
            t.join(timeout=8.0)

    def start_plan(
        self,
        rel_path: str,
        *,
        extra_args: Optional[List[str]] = None,
        save_log: Optional[bool] = None,
        open_console: bool = False,
        _from_batch: bool = False,
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        with self._lock:
            busy = self._is_proc_running_locked() if _from_batch else self.has_active_run()
            if busy:
                return False, "当前已有测试占用串口，请先等待或终止当前测试", None
            plan = self.find_plan(rel_path)
            if plan is None:
                return False, f"未找到测试方案: {rel_path}", None
            use_log = self.save_log if save_log is None else bool(save_log)
        self.cancel_cap_probe()
        self.wait_conn_check()
        with self._lock:
            busy = self._is_proc_running_locked() if _from_batch else self.has_active_run()
            if busy:
                return False, "当前已有测试占用串口，请先等待或终止当前测试", None
            cmd = plan.cmd + list(extra_args or [])
            sess = LiveRunSession(
                plan,
                cmd,
                use_log,
                open_console=open_console,
                model_name=self.active_model or None,
                capabilities=self.capabilities,
                on_change=self._bump,
            )
            sess.start()
            self.active_run = sess
            self.sessions[plan.rel_path] = sess
            self._bump()
            return True, f"已启动 {plan.name}", sess.to_dict()

    def start_batch(
        self,
        items: List[Dict[str, Any]],
        *,
        loops: int = 1,
        interval_sec: float = 2.0,
        stop_on_fail: bool = False,
        save_log: Optional[bool] = None,
        open_console: bool = False,
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        loops = max(1, min(999, int(loops or 1)))
        interval_sec = max(0.0, min(600.0, float(interval_sec or 0.0)))
        expanded: List[Dict[str, Any]] = []
        with self._lock:
            if self.has_active_run():
                return False, "当前已有测试占用串口，请先等待或终止当前测试", None
            for lp in range(1, loops + 1):
                for it in items:
                    rel = str(it.get("rel_path") or "")
                    plan = self.find_plan(rel)
                    if plan is None:
                        continue
                    expanded.append({
                        "rel_path": plan.rel_path,
                        "name": plan.name,
                        "title": plan.title,
                        "args": list(it.get("args") or []),
                        "loop_no": lp,
                        "state": "pending",
                        "verdict": "",
                        "elapsed": 0.0,
                    })
            if not expanded:
                return False, "未选择有效的测试方案", None
            mode = "loop" if len(items) == 1 and loops > 1 else "batch"
            self._batch_cancel.clear()
            self.batch_state = {
                "running": True,
                "mode": mode,
                "loops": loops,
                "interval_sec": interval_sec,
                "stop_on_fail": bool(stop_on_fail),
                "total": len(expanded),
                "done": 0,
                "passed": 0,
                "failed": 0,
                "current_idx": 0,
                "current_rel": expanded[0]["rel_path"],
                "current_loop": 1,
                "waiting_sec": 0.0,
                "started_at": datetime.now().strftime("%H:%M:%S"),
                "items": expanded,
            }
            self._bump()

        def runner() -> None:
            try:
                for idx, entry in enumerate(expanded):
                    if self._batch_cancel.is_set() or self._stop_evt.is_set():
                        break
                    with self._lock:
                        if self.batch_state is not None:
                            self.batch_state["current_idx"] = idx
                            self.batch_state["current_rel"] = entry["rel_path"]
                            self.batch_state["current_loop"] = entry["loop_no"]
                            self.batch_state["waiting_sec"] = 0.0
                            entry["state"] = "running"
                            self._bump()
                    ok, _, _ = self.start_plan(
                        entry["rel_path"],
                        extra_args=entry["args"],
                        save_log=save_log,
                        open_console=open_console,
                        _from_batch=True,
                    )
                    if not ok:
                        with self._lock:
                            entry["state"] = "fail"
                            entry["verdict"] = "启动失败"
                            if self.batch_state is not None:
                                self.batch_state["done"] += 1
                                self.batch_state["failed"] += 1
                            self._bump()
                        if stop_on_fail:
                            break
                        continue
                    with self._lock:
                        cur_sess = self.active_run
                    while cur_sess is not None and not self._stop_evt.is_set():
                        cur_sess.poll()
                        if not cur_sess.is_running:
                            break
                        if self._batch_cancel.is_set():
                            cur_sess.stop()
                            break
                        time.sleep(0.2)
                    rec = None
                    if cur_sess is not None:
                        rc = cur_sess.returncode if cur_sess.returncode is not None else -1
                        el = round(cur_sess.elapsed(), 2)
                        with self._lock:
                            self.last_runs[cur_sess.plan.rel_path] = {
                                "rc": rc, "elapsed": el,
                                "ts": datetime.now().strftime("%H:%M"),
                                "state": cur_sess.state,
                            }
                            rec = self._record_verdict_locked(cur_sess, loop_no=entry["loop_no"])
                            if self.active_run is cur_sess:
                                self.active_run = None
                            entry["state"] = "ok" if rec["verdict"] == "合格" else ("stopped" if rec["verdict"] == "已终止" else "fail")
                            entry["verdict"] = rec["verdict"]
                            entry["elapsed"] = rec["elapsed"]
                            if self.batch_state is not None:
                                self.batch_state["done"] += 1
                                if rec["verdict"] == "合格":
                                    self.batch_state["passed"] += 1
                                else:
                                    self.batch_state["failed"] += 1
                            self._bump()
                    if self._batch_cancel.is_set() or (stop_on_fail and rec and rec["verdict"] != "合格"):
                        break
                    if idx < len(expanded) - 1 and interval_sec > 0:
                        end_wait = time.monotonic() + interval_sec
                        while time.monotonic() < end_wait and not self._batch_cancel.is_set() and not self._stop_evt.is_set():
                            rem = max(0.0, round(end_wait - time.monotonic(), 1))
                            with self._lock:
                                if self.batch_state is not None:
                                    self.batch_state["waiting_sec"] = rem
                                    self._bump()
                            time.sleep(0.25)
            finally:
                with self._lock:
                    if self.batch_state is not None:
                        self.batch_state["running"] = False
                        self.batch_state["waiting_sec"] = 0.0
                        for e in self.batch_state["items"]:
                            if e["state"] == "pending":
                                e["state"] = "skipped"
                    self._bump()
                self.catalog = scan_workspace()
                self.trigger_conn_check()

        t = threading.Thread(target=runner, daemon=True)
        self._batch_thread = t
        t.start()
        msg = f"已启动循环压测 ({loops} 轮)" if len(items) == 1 and loops > 1 else f"已启动批跑队列 ({len(expanded)} 项)"
        return True, msg, self.batch_state

    def stop_active(self) -> Tuple[bool, str]:
        self._batch_cancel.set()
        with self._lock:
            sess = self.active_run
            batch_running = bool(self.batch_state and self.batch_state.get("running"))
            if (sess is None or not sess.is_running) and not batch_running:
                return False, "当前没有运行中的测试任务"
        if sess is not None and sess.is_running:
            sess.stop()
            with self._lock:
                self.last_runs[sess.plan.rel_path] = {
                    "rc": -1,
                    "elapsed": round(sess.elapsed(), 2),
                    "ts": datetime.now().strftime("%H:%M"),
                    "state": "stopped",
                }
                if not batch_running:
                    self._record_verdict_locked(sess, loop_no=1)
                self.active_run = None
                self._bump()
        else:
            with self._lock:
                if self.batch_state is not None:
                    self.batch_state["running"] = False
                self._bump()
        self.trigger_conn_check()
        return True, "已紧急终止测试并释放串口"

    def _monitor_loop(self) -> None:
        last_port_poll = time.monotonic()
        last_retry_probe = time.monotonic()
        while not self._stop_evt.is_set():
            finished: Optional[LiveRunSession] = None
            with self._lock:
                batch_on = bool(self.batch_state and self.batch_state.get("running"))
                sess = None if batch_on else self.active_run
            if sess is not None:
                sess.poll()
                if not sess.is_running:
                    finished = sess
            if finished is not None:
                rc = finished.returncode if finished.returncode is not None else -1
                el = round(finished.elapsed(), 2)
                with self._lock:
                    self.last_runs[finished.plan.rel_path] = {
                        "rc": rc,
                        "elapsed": el,
                        "ts": datetime.now().strftime("%H:%M"),
                        "state": finished.state,
                    }
                    self._record_verdict_locked(finished, loop_no=1)
                    if self.active_run is finished:
                        self.active_run = None
                self.catalog = scan_workspace()
                self._last_ports = list_com_devices()
                last_port_poll = time.monotonic()
                last_retry_probe = last_port_poll
                self.trigger_conn_check()
                self._bump()
            else:
                now = time.monotonic()
                if not self.has_active_run() and now - last_port_poll >= 2.0:
                    last_port_poll = now
                    cur_ports = list_com_devices()
                    if cur_ports != self._last_ports:
                        self._last_ports = cur_ports
                        last_retry_probe = now
                        self.trigger_conn_check(silent=False)
                    elif self.conn.state == "fail" and cur_ports and now - last_retry_probe >= 5.0:
                        last_retry_probe = now
                        self.trigger_conn_check(silent=True)  # 485常插时自动轮询上电/接表
            time.sleep(0.25)

    def state_dict(self) -> Dict[str, Any]:
        with self._lock:
            active_summary = None
            if self.active_run is not None:
                active_summary = {
                    "plan_rel": self.active_run.plan.rel_path,
                    "plan_name": self.active_run.plan.name,
                    "state": self.active_run.state,
                    "elapsed": round(self.active_run.elapsed(), 1),
                    "tx_count": self.active_run.tx_count,
                    "rx_count": self.active_run.rx_count,
                    "open_console": self.active_run.open_console,
                    "in_factory": self.active_run.in_factory,
                    "meter_clock": self.active_run.meter_clock,
                }
            return {
                "version": self.version,
                "save_log": self.save_log,
                "active_model": self.active_model,
                "conn": asdict(self.conn),
                "cap_state": self.cap_state,
                "cap_detail": self.cap_detail,
                "capabilities": self.capabilities,
                "active_run": active_summary,
                "batch": dict(self.batch_state) if self.batch_state else None,
                "verdicts": list(self.verdicts),
                "last_runs": dict(self.last_runs),
                "session_keys": list(self.sessions.keys()),
                "catalog": catalog_to_dict(self.catalog, self.capabilities),
            }

    def session_dict(self, rel_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
        with self._lock:
            if rel_path:
                sess = self.sessions.get(rel_path)
            else:
                sess = self.active_run
            return sess.to_dict() if sess is not None else None
