#!/usr/bin/env python3
"""Arale 全屏 TUI 控制台：查看引擎、下属业务层与多型号测试方案并一键启动。"""
from __future__ import annotations
import argparse
import ast
from dataclasses import dataclass, field
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shlex
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from rich import box
from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

try:
    import msvcrt
except ImportError:
    msvcrt = None  # type: ignore

ROOT = Path(__file__).resolve().parent
SRC_DIR = ROOT / "src"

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


@dataclass
class ConnStatus:
    state: str = "checking"  # "checking" | "ok" | "fail"
    port: Optional[str] = None
    clock: Optional[str] = None
    ports: List[str] = field(default_factory=list)
    detail: str = "正在检测串口与电表通信..."
    checked_at: str = "-"
    seq: int = 0


def _list_com_devices() -> Tuple[str, ...]:
    try:
        import serial.tools.list_ports
        return tuple(sorted(p.device for p in serial.tools.list_ports.comports()))
    except Exception:
        return ()


def _ensure_pythonpath_env(env: Dict[str, str]) -> Dict[str, str]:
    existing = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
    wanted = [str(ROOT), str(SRC_DIR)]
    merged = [p for p in wanted if p not in existing] + existing
    env["PYTHONPATH"] = os.pathsep.join(merged)
    return env


def _probe_connection_once(model_name: str) -> ConnStatus:
    env = _ensure_pythonpath_env(os.environ.copy())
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


def place_beside_tui():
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
                (tr, wt, wr - tr, wh),  # TUI 右侧空位
                (wl, wt, tl - wl, wh),  # TUI 左侧空位
                (wl, tb, ww, wb - tb),  # TUI 下方空位
                (wl, wt, ww, tt - wt),  # TUI 上方空位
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


place_beside_tui()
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
    "5000": "瞬时冻结",
    "5002": "分钟冻结",
    "5003": "小时冻结",
    "5004": "日冻结",
    "5005": "月结算冻结",
    "5006": "月冻结",
    "8000": "远程控制",
    "F201": "RS485端口",
    "F209": "载波端口",
    "F20B": "蓝牙端口",
}

OAD_EXACT_LABELS = {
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


def _fmt_dar(dar: Any) -> str:
    if dar is None:
        return "-"
    label = DAR_LABELS.get(dar)
    return f"DAR={dar}({label})" if label else f"DAR={dar}"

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


def _oad_label(oad: str) -> str:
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


def _short_val(val: Any, limit: int = 44) -> str:
    if isinstance(val, dict) and "hex" in val and len(val) == 1:
        text = "0x" + str(val["hex"])
    elif isinstance(val, (list, tuple)) and len(val) == 2 and isinstance(val[0], int):
        inner = val[1]
        if isinstance(inner, dict) and "hex" in inner and len(inner) == 1:
            text = str(inner["hex"])
        elif isinstance(inner, (list, tuple)) and len(inner) == 2 and isinstance(inner[1], dict) and "hex" in inner[1]:
            text = f"bits({inner[0]}) 0x{inner[1]['hex']}"
        else:
            text = str(inner)
    else:
        text = str(val)
    text = text.replace("\r", " ").replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _get_tui_window_geometry() -> Tuple[Optional[List[int]], Optional[List[int]]]:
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


class LiveRunSession:
    def __init__(self, plan: PlanInfo, cmd: List[str], save_log: bool):
        self.plan = plan
        self.cmd = cmd
        self.save_log = save_log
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
        self.steps: List[FlowStep] = [
            FlowStep(key="init", title="启动黑窗测试", status="running", detail=plan.name, started=self.started_mono)
        ]
        self.data_rows: List[DataRow] = []
        self.frame_rows: List[FrameRow] = []
        self.event_rows: List[EventRow] = []
        self.seq = 0
        self._lock = threading.Lock()
        self._server: Optional[socket.socket] = None
        self._proc: Optional[subprocess.Popen] = None
        self._stop_srv = threading.Event()
        self._frame_by_tid: Dict[str, int] = {}

    @property
    def is_running(self) -> bool:
        return self.state == "running"

    def elapsed(self) -> float:
        end = self.ended_mono if self.ended_mono is not None else time.monotonic()
        return max(0.0, end - self.started_mono)

    def start(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        srv.settimeout(0.25)
        port = srv.getsockname()[1]
        self._server = srv
        threading.Thread(target=self._accept_loop, daemon=True).start()

        tui_rect, wa_rect = _get_tui_window_geometry()
        cfg = {
            "cmd": self.cmd,
            "root": str(ROOT),
            "title": self.plan.name,
            "feed_addr": f"127.0.0.1:{port}",
            "tui_rect": tui_rect,
            "wa_rect": wa_rect,
            "save_log": self.save_log,
        }
        env = _child_env(self.save_log)
        env["ARALE_TUI_FEED"] = f"127.0.0.1:{port}"
        flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) if os.name == "nt" else 0
        self._proc = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-c", _RUNNER_WRAPPER, json.dumps(cfg, ensure_ascii=False)],
            cwd=str(ROOT),
            env=env,
            creationflags=flags,
        )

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
        return changed

    def stop(self) -> None:
        proc = self._proc
        if proc is not None and proc.poll() is None:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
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
                        st.elapsed = round(now - st.started, 2)
                self.steps.append(FlowStep(key="stopped", title="用户手动终止", status="fail", detail="已释放串口", started=now, elapsed=0.0))
                self._append_event_locked(datetime.now().strftime("%H:%M:%S"), "STOP", "已由 TUI 手动终止黑窗测试进程", "bold red")
                self.seq += 1
        self._close_server()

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
                st.elapsed = round(self.ended_mono - st.started, 2)
        self.steps.append(FlowStep(
            key="done",
            title="执行完成" if ok else f"异常结束 (exit={rc})",
            status="ok" if ok else "fail",
            detail=f"总耗时 {elapsed:.1f}s · TX {self.tx_count} / RX {self.rx_count}",
            started=self.ended_mono,
            elapsed=0.0,
        ))
        self.seq += 1

    def _step_locked(self, key: str, title: str, detail: str = "", status: str = "running", elapsed: Optional[float] = None) -> None:
        now = time.monotonic()
        if self.steps and self.steps[-1].key == key:
            cur = self.steps[-1]
            cur.title = title
            if detail:
                cur.detail = detail
            if not (cur.status == "running" and status in ("ok", "fail")):
                cur.count += 1
            cur.status = status
            cur.elapsed = elapsed if elapsed is not None else round(now - cur.started, 2)
            return
        for st in self.steps:
            if st.status == "running":
                st.status = "ok"
                if st.elapsed is None:
                    st.elapsed = round(now - st.started, 2)
        self.steps.append(FlowStep(
            key=key,
            title=title,
            status=status,
            detail=detail,
            started=now,
            elapsed=elapsed,
        ))
        if len(self.steps) > 40:
            self.steps = self.steps[-40:]

    def _append_data_locked(self, row: DataRow) -> None:
        self.data_rows.append(row)
        if len(self.data_rows) > 400:
            self.data_rows = self.data_rows[-400:]

    def _append_frame_locked(self, row: FrameRow) -> None:
        self.frame_rows.append(row)
        if len(self.frame_rows) > 400:
            self.frame_rows = self.frame_rows[-400:]
            self._frame_by_tid.clear()
        if row.tx_id:
            self._frame_by_tid[row.tx_id] = len(self.frame_rows) - 1

    def _append_event_locked(self, clock: str, tag: str, text: str, style: str = "white") -> None:
        self.event_rows.append(EventRow(clock=clock, tag=tag, text=text, style=style))
        if len(self.event_rows) > 400:
            self.event_rows = self.event_rows[-400:]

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
            elif kind == "runner.exit":
                rc = int(evt.get("returncode", 0))
                el = float(evt.get("elapsed", self.elapsed()))
                self._finish_locked(rc, el)
                self._append_event_locked(clk, "END", f"退出码 {rc} · 耗时 {el:.1f}s", "bold green" if rc == 0 else "bold red")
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
                self._append_event_locked(clk, "STEP", f"{evt.get('title')} — {evt.get('detail') or ''}".strip(" —"),
                                          "green" if st_s == "ok" else ("bold red" if st_s == "fail" else "bright_cyan"))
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
            elif kind in ("serial.tx", "serial.rx", "serial.rx.frame"):
                self._handle_frame_locked(clk, kind, evt)
            elif kind == "transaction.complete":
                tid = str(evt.get("transaction_id") or "")
                el = evt.get("elapsed")
                if tid and tid in self._frame_by_tid and el is not None:
                    idx = self._frame_by_tid[tid]
                    if 0 <= idx < len(self.frame_rows):
                        self.frame_rows[idx].length = f"{self.frame_rows[idx].length} {float(el)*1000:.0f}ms"
            self.seq += 1

    def _handle_text_locked(self, clk: str, channel: str, msg: str) -> None:
        text = msg.strip()
        if not text:
            return
        if "[串口探测]" in text or "[串口选择]" in text or "[串口]" in text:
            m_port = re.search(r"(COM\d+)", text)
            if m_port:
                self.port = m_port.group(1)
            m_clk = re.search(r"表钟=([0-9\-: ]+)", text)
            if m_clk:
                self.meter_clock = m_clk.group(1).strip()
            ok_hit = "匹配" in text and "未匹配" not in text or "已自动选择" in text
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
                detail = f"已恢复 {m_oad.group(1)} ({_oad_label(m_oad.group(1))})" if m_oad else "已回读确认"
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

        if isinstance(data, dict):
            # 1) read_values: data = {"items": {oad: {value, scale, unit, raw}}}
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
                    self._append_data_locked(DataRow(clk, st_chip, str(oad), _oad_label(str(oad)), val_str, extra, "bright_white"))
                return

            # 2) read_freeze_all_data: data = {"subclass": ..., "records": [...]}
            if isinstance(data.get("records"), list) and "subclass" in data:
                recs = data["records"]
                st_chip = chip or (steps_list[0].get("chip", "管理芯") if steps_list else "管理芯")
                self._step_locked(f"freeze_all:{st_chip}", f"采集全量冻结数据 ({st_chip})", f"{len(recs)} 条记录", "ok", sum_el)
                for rec in recs:
                    if not isinstance(rec, dict):
                        continue
                    vals = rec.get("values") or {}
                    pairs = []
                    for k, v in list(vals.items())[:4]:
                        vv = v.get("value") if isinstance(v, dict) else v
                        pairs.append(f"{_oad_label(k)}={vv}")
                    more = f" +{len(vals)-4}项" if len(vals) > 4 else ""
                    self._append_data_locked(DataRow(
                        clk, st_chip, f"冻结#{rec.get('sequence', '-')}",
                        f"时标 {rec.get('stamp', '-')}",
                        " ".join(pairs) + more,
                        f"ch={rec.get('channel', 0)}",
                        "bright_green",
                    ))
                return

            # 3) snapshot_state
            if "clocks" in data and "parameters" in data:
                n_p = len(data.get("parameters") or [])
                n_c = len(data.get("clocks") or {})
                self._step_locked("snapshot", "保存电表原态", f"表钟 {n_c} / 参数 {n_p} 项", "ok", sum_el)
                for p in (data.get("parameters") or [])[:10]:
                    if isinstance(p, dict):
                        self._append_data_locked(DataRow(clk, str(p.get("chip") or "管理芯"), str(p.get("oad") or "-"), _oad_label(str(p.get("oad") or "")), _short_val(p.get("value")), "原态快照", "cyan"))
                return

            # 4) read_raw_values: {oad: [tag, val]} 合并进同组读取节点，避免流程图过碎
            if short_name == "read_raw_values" and data:
                st_chip = chip or (steps_list[0].get("chip", "管理芯") if steps_list else "管理芯")
                self._step_locked(f"read_vals:{st_chip}", f"读取电表数据 ({st_chip})", f"原始 {len(data)} 项", "ok", sum_el)
                return

        # 5) 单步操作: read / write / action / set_clock / read_clock
        addr = str(res.get("address") or "-")
        if op == "write":
            ok = dar in (0, None) and not err
            self._step_locked(f"write:{addr[:4]}", f"写入参数 {addr}", f"DAR={dar if dar is not None else 'OK'}", "ok" if ok else "fail", el)
            self._append_data_locked(DataRow(clk, chip or "管理芯", addr, f"写 {_oad_label(addr)}", f"DAR={dar}" if dar is not None else "OK", el_s, "green" if ok else "bold red"))
        elif op == "action":
            ok = dar in (0, None) and not err
            self._step_locked(f"action:{addr[:4]}", f"执行动作 {addr}", f"DAR={dar if dar is not None else 'OK'}", "ok" if ok else "fail", el)
            self._append_data_locked(DataRow(clk, chip or "管理芯", addr, f"动作 {_oad_label(addr)}", f"DAR={dar}" if dar is not None else "OK", el_s, "bright_yellow" if ok else "bold red"))
        elif op == "read" and addr == "40000200":
            val = _short_val(res.get("decoded"))
            self.meter_clock = val
            self._step_locked("read_clock", f"读取表钟 ({chip or '管理芯'})", val, "ok", el)
        elif op == "read" and addr != "-":
            self._step_locked(f"read:{addr[:4]}", f"读取对象 {addr}", _oad_label(addr), "ok" if not err else "fail", el)
            self._append_data_locked(DataRow(clk, chip or "管理芯", addr, _oad_label(addr), _short_val(res.get("decoded")), el_s, "white" if not err else "bold red"))
        elif isinstance(data, list) and "restore" in name:
            self._step_locked("restore", "恢复电表原态", f"已恢复 {len(data)} 项", "ok")
        elif steps_list:  # 通用兜底：未特化的组合业务自动展开子步骤到数据表
            for st in steps_list[:20]:
                if not isinstance(st, dict) or not st.get("address"):
                    continue
                s_oad = str(st.get("address"))
                s_dar = st.get("dar")
                s_err = st.get("error")
                val_s = _fmt_dar(s_dar) if s_dar not in (None, 0) else (_short_val(st.get("decoded")) if "decoded" in st else str(st.get("response_choice") or "OK"))
                if s_err:
                    val_s = _short_val(s_err)
                st_style = "bold red" if (s_err or s_dar not in (None, 0)) else "white"
                st_el = f"{float(st['elapsed']):.2f}s" if isinstance(st.get("elapsed"), (int, float)) else "-"
                self._append_data_locked(DataRow(clk, str(st.get("chip") or "管理芯"), s_oad, _oad_label(s_oad), val_s, st_el, st_style))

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
                    if k == "modules" and isinstance(dec, list) and dec and isinstance(dec[0], dict):
                        info0 = dec[0].get("info") if isinstance(dec[0].get("info"), dict) else {}
                        val = f"共{len(dec)}个 ({info0.get('description') or '-'})"
                        if item.get("diagnostics"):
                            val += " [2字段兼容]"
                    else:
                        val = _short_val(dec)
                    self._append_data_locked(DataRow(clk, "管理芯", oad, cn, val, el_s, "bright_green"))
                else:
                    self._append_data_locked(DataRow(clk, "管理芯", oad, cn, _fmt_dar(item.get("dar")), el_s, "bold yellow"))
        elif short_name == "configure_bluetooth":
            writes = data.get("writes") or {}
            comp = data.get("comparison") or {}
            oad_map = {"slaves": "F20B0400", "parameters": "F20B0600", "locks": "F20B0700"}
            for k, w in writes.items():
                if not isinstance(w, dict):
                    continue
                eq = comp.get(k)
                val = "写入且回读一致" if eq is True else _fmt_dar(w.get("dar"))
                self._append_data_locked(DataRow(clk, "管理芯", oad_map.get(k, k), f"配置 {_oad_label(oad_map.get(k, k))}", val, "回读比对", "bold green" if eq is True else "bold yellow"))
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
                    val = f"表钟={_short_val(clk_r.get('decoded'))}" if clk_r.get("decoded") else "链路正常"
                    self._append_data_locked(DataRow(clk, "BLE", ph[:10], ph_cn, val, extra, "bold bright_green"))
                for r in (pd.get("reads") or [])[:15]:
                    op = r.get("operation") if isinstance(r, dict) else None
                    if isinstance(op, dict) and op.get("response_choice") == "Data":
                        r_oad = str(r.get("oad") or op.get("address") or "-")
                        self._append_data_locked(DataRow(clk, "BLE", r_oad, f"R{r.get('round', '')} {_oad_label(r_oad)}", _short_val(op.get("decoded")), f"{float(op.get('elapsed') or 0):.2f}s", "bright_white"))
        elif short_name == "collect_bluetooth_switch":
            for ph, cn in (("disable", "关闭蓝牙验证"), ("enable", "开启蓝牙验证")):
                pv = data.get(ph)
                if not isinstance(pv, dict):
                    continue
                cmd = pv.get("command") or {}
                conn = pv.get("connection") or {}
                ok = (cmd.get("dar") in (0, None)) and not conn.get("stopped")
                val = f"{_fmt_dar(cmd.get('dar'))} · 广播可见={pv.get('visible')}"
                self._append_data_locked(DataRow(clk, "管理芯", "F20B0300", cn, val, str(conn.get("reason") or "OK")[:18], "bold green" if ok else "bold yellow"))
        elif short_name == "collect_bluetooth_pulse":
            cmd = data.get("command") or {}
            ex = data.get("exit") or {}
            ok = cmd.get("dar") in (0, None) and ex.get("dar") in (0, None)
            self._append_data_locked(DataRow(clk, "管理芯", "F20B8000", "蓝牙检定脉冲", f"启动{_fmt_dar(cmd.get('dar'))} / 退出{_fmt_dar(ex.get('dar'))}", f"保持{data.get('observed_seconds', '-')}s", "bold green" if ok else "bold yellow"))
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
            return {
                "state": self.state,
                "returncode": self.returncode,
                "started_at": self.started_at,
                "elapsed": self.elapsed(),
                "port": self.port,
                "meter_clock": self.meter_clock,
                "in_factory": self.in_factory,
                "log_path": self.log_path,
                "tx_count": self.tx_count,
                "rx_count": self.rx_count,
                "error_msg": self.error_msg,
                "steps": list(self.steps),
                "data_rows": list(self.data_rows),
                "frame_rows": list(self.frame_rows),
                "event_rows": list(self.event_rows),
                "seq": self.seq,
            }

ENGINE_META = {
    "meterlib": ("通信协议引擎", "DL/T645-07、DL/T698.45、BLE 与串口传输会话"),
    "swdbg": ("SWD/GDB 调试引擎", "J-Link / CMSIS-DAP 探针读写、硬件断点与 ELF 解析"),
    "common": ("中立基础层", "统一日志 runlog、判据 judge、配置槽与通用工具"),
}

APP_GROUP_ORDER = ("领域能力", "编排服务", "调试封装")
ENGINE_ORDER = ("meterlib", "swdbg", "common")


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
    apps: List[str] = field(default_factory=list)
    engines: List[str] = field(default_factory=list)
    last_log: str = "-"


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


def _parse_python_file(path: Path) -> Tuple[str, int, List[str], Set[str], List[str]]:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    lines = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return "", lines, [], set(), []
    summary = _first_doc_line(ast.get_docstring(tree))
    exports: List[str] = []
    imports: Set[str] = set()
    flags: List[str] = []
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
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.startswith("-"):
                        flags.append(arg.value)
            elif fn_name == "guard_argv":
                for kw in node.keywords:
                    if kw.arg == "allow" and isinstance(kw.value, (ast.Tuple, ast.List)):
                        for elt in kw.value.elts:
                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                                flags.append(elt.value)
    unique_flags = list(dict.fromkeys(flags))
    return summary, lines, exports, imports, unique_flags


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


def _latest_log_time(log_dir: Path, stem: str) -> str:
    if not log_dir.is_dir():
        return "-"
    key = stem.lstrip("_")
    if key.startswith("test_"):
        key = key[5:]
    tokens = [t for t in key.split("_") if t]
    prefix = "_".join(tokens[:2]) if len(tokens) >= 2 else key
    best_mtime = 0.0
    try:
        with os.scandir(log_dir) as it:
            for entry in it:
                name = entry.name.lower()
                if not name.endswith(".log"):
                    continue
                if prefix and (prefix.lower() in name or key.lower() in name):
                    st = entry.stat()
                    if st.st_mtime > best_mtime:
                        best_mtime = st.st_mtime
    except OSError:
        return "-"
    if best_mtime <= 0:
        return "-"
    return datetime.fromtimestamp(best_mtime).strftime("%m-%d %H:%M")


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
            summary, lines, exports, imports, _ = _parse_python_file(p)
            mod_name = f"{eng}.{p.stem}"
            engines[eng].append(ModuleInfo(
                name=mod_name,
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
            summary, lines, exports, imports, _ = _parse_python_file(p)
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
                    summary, lines, _, imports, flags = _parse_python_file(p)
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
                        apps=used_apps,
                        engines=[e for e in ENGINE_ORDER if e in used_engs],
                        last_log=_latest_log_time(log_dir, p.stem),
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
            summary, lines, _, imports, flags = _parse_python_file(p)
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
                apps=used_apps,
                engines=[e for e in ENGINE_ORDER if e in used_engs],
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
        ))

    for eng, mods in engines.items():
        for m in mods:
            short = m.name.split(".", 1)[1]
            for a in apps:
                if m.name in a.imports or eng in a.imports and any(imp.endswith("." + short) for imp in a.imports):
                    m.dependents.append(a.name)

    return WorkspaceCatalog(
        engines=engines,
        apps=apps,
        models=models,
        ops_plans=ops_plans,
        scanned_at=datetime.now().strftime("%H:%M:%S"),
    )


class StartApp:
    def __init__(self, catalog: WorkspaceCatalog, save_log: bool = True):
        self.catalog = catalog
        self.view = "plans"  # "engines" | "apps" | "plans"
        self.save_log = save_log  # 默认产生日志，按 l 切换
        self.conn = ConnStatus()
        self._conn_lock = threading.Lock()
        self._conn_thread: Optional[threading.Thread] = None
        self.engine_rows: List[Tuple[str, Optional[ModuleInfo]]] = []
        self.engine_idx = 0
        self.app_filter_idx = 0
        self.app_filters = ["全部", "meterlib", "swdbg", "common"]
        self.app_idx = 0
        self.model_idx = 0
        self.plan_tab_idx = 0
        self.plan_tabs = [("tests_com", "黑盒主力"), ("tests", "白盒参考"), ("scripts", "实机运维")]
        self.plan_idx = 0
        self.plan_filter = ""
        self.status = "就绪 · 方向键选择，Enter 新开黑窗运行并在右侧实时监控"
        self.status_style = "bright_yellow"
        self.last_runs: Dict[str, Tuple[int, float, str]] = {}
        self.active_run: Optional[LiveRunSession] = None
        self.sessions: Dict[str, LiveRunSession] = {}
        self.right_mode = "monitor"  # "monitor" | "detail"
        self.data_views = [("data", "结构化数据"), ("frames", "原始帧流"), ("events", "事件日志")]
        self.data_view_idx = 0
        self.data_scroll = 0  # 0=自动跟随最新，>0=向上回翻行数
        self._rebuild_engine_rows()

    def set_status(self, msg: str, style: str = "bright_yellow") -> None:
        self.status = msg
        self.status_style = style

    def has_active_run(self) -> bool:
        return self.active_run is not None and self.active_run.is_running

    def start_plan(self, plan: PlanInfo, extra_args: Optional[List[str]] = None) -> bool:
        if self.has_active_run():
            self.set_status("当前已有测试占用串口，请先等待或按 x 终止", "bold red")
            return False
        self.wait_conn_check()  # 确保后台探活释放串口后再启动黑窗测试
        cmd = plan.cmd + list(extra_args or [])
        sess = LiveRunSession(plan, cmd, self.save_log)
        sess.start()
        self.active_run = sess
        self.sessions[plan.rel_path] = sess
        self.right_mode = "monitor"
        self.data_scroll = 0
        self.set_status(f"已另开黑窗运行: {plan.name}（右侧实时监控，按 x 终止）", "bold bright_green")
        return True

    def stop_active_run(self) -> bool:
        if not self.has_active_run() or self.active_run is None:
            self.set_status("当前没有运行中的测试任务", "dim")
            return False
        plan = self.active_run.plan
        self.active_run.stop()
        self.last_runs[plan.rel_path] = (-1, self.active_run.elapsed(), datetime.now().strftime("%H:%M"))
        self.active_run = None
        self.trigger_conn_check()
        self.set_status(f"已终止 {plan.name} 并释放串口", "bold red")
        return True

    def poll_active_run(self) -> bool:
        sess = self.active_run
        if sess is None:
            return False
        sess.poll()
        if not sess.is_running:
            rc = sess.returncode if sess.returncode is not None else -1
            el = sess.elapsed()
            self.last_runs[sess.plan.rel_path] = (rc, el, datetime.now().strftime("%H:%M"))
            self.active_run = None
            self.catalog = scan_workspace()
            self._rebuild_engine_rows()
            self.trigger_conn_check()
            self.set_status(
                f"{sess.plan.name} 运行结束: 退出码 {rc} ({el:.1f}s)",
                "bold green" if rc == 0 else "bold red",
            )
            return True
        return False

    def jump_to_active_run(self) -> bool:
        sess = self.active_run
        if sess is None:
            return False
        self.view = "plans"
        self.plan_filter = ""
        for idx, (k, _) in enumerate(self.plan_tabs):
            if k == sess.plan.kind:
                self.plan_tab_idx = idx
                break
        plans = self.visible_plans()
        for idx, p in enumerate(plans):
            if p.rel_path == sess.plan.rel_path:
                self.plan_idx = idx
                self.right_mode = "monitor"
                self.set_status(f"已定位运行中方案: {p.name}", "bright_cyan")
                return True
        return False

    def trigger_conn_check(self) -> None:
        if self.has_active_run():
            return
        if self._conn_thread is not None and self._conn_thread.is_alive():
            return
        model = self.current_model()
        m_name = model.name if model else ""
        with self._conn_lock:
            seq = self.conn.seq + 1
            self.conn = ConnStatus(
                state="checking",
                ports=list(self.conn.ports),
                detail="正在检测串口与电表应答...",
                checked_at=self.conn.checked_at,
                seq=seq,
            )

        def worker() -> None:
            res = _probe_connection_once(m_name)
            with self._conn_lock:
                res.seq = self.conn.seq + 1
                self.conn = res

        t = threading.Thread(target=worker, daemon=True)
        self._conn_thread = t
        t.start()

    def wait_conn_check(self) -> None:
        t = self._conn_thread
        if t is not None and t.is_alive():
            t.join(timeout=8.0)

    def conn_snapshot(self) -> ConnStatus:
        with self._conn_lock:
            return self.conn

    def _rebuild_engine_rows(self) -> None:
        rows: List[Tuple[str, Optional[ModuleInfo]]] = []
        for eng in ENGINE_ORDER:
            rows.append((eng, None))
            for mod in self.catalog.engines.get(eng, []):
                rows.append((eng, mod))
        self.engine_rows = rows
        if self.engine_idx >= len(rows):
            self.engine_idx = max(0, len(rows) - 1)

    def current_model(self) -> Optional[ModelInfo]:
        if not self.catalog.models:
            return None
        return self.catalog.models[self.model_idx % len(self.catalog.models)]

    def visible_apps(self) -> List[ModuleInfo]:
        flt = self.app_filters[self.app_filter_idx]
        if flt == "全部":
            return self.catalog.apps
        return [a for a in self.catalog.apps if flt in a.engines]

    def visible_plans(self) -> List[PlanInfo]:
        kind = self.plan_tabs[self.plan_tab_idx][0]
        if kind == "scripts":
            items = self.catalog.ops_plans
        else:
            model = self.current_model()
            if model is None:
                items = []
            else:
                items = model.plans_com if kind == "tests_com" else model.plans_wb
        if self.plan_filter:
            kw = self.plan_filter.lower()
            items = [p for p in items if kw in p.name.lower() or kw in p.title.lower() or kw in p.summary.lower()]
        return items

    def _clamp_indices(self) -> None:
        self.engine_idx = max(0, min(self.engine_idx, max(0, len(self.engine_rows) - 1)))
        apps = self.visible_apps()
        self.app_idx = max(0, min(self.app_idx, max(0, len(apps) - 1)))
        plans = self.visible_plans()
        self.plan_idx = max(0, min(self.plan_idx, max(0, len(plans) - 1)))

    def move(self, delta: int) -> None:
        if self.view == "engines" and self.engine_rows:
            self.engine_idx = (self.engine_idx + delta) % len(self.engine_rows)
        elif self.view == "apps":
            items = self.visible_apps()
            if items:
                self.app_idx = (self.app_idx + delta) % len(items)
        elif self.view == "plans":
            items = self.visible_plans()
            if items:
                self.plan_idx = (self.plan_idx + delta) % len(items)

    def _window(self, total: int, cursor: int, max_rows: int) -> Tuple[int, int]:
        if total <= max_rows:
            return 0, total
        half = max_rows // 2
        start = max(0, cursor - half)
        end = start + max_rows
        if end > total:
            end = total
            start = max(0, end - max_rows)
        return start, end

    def _render_header(self) -> Panel:
        model = self.current_model()
        m_txt = f"{model.name} ({model.table_addr})" if model else "未检测到型号"
        tabs = Text()
        for key, vid, label in (("1", "engines", "引擎"), ("2", "apps", "业务层"), ("3", "plans", "测试方案")):
            if self.view == vid:
                tabs.append(f" [{key}] {label} ", style="bold black on bright_cyan")
            else:
                tabs.append(f" [{key}] {label} ", style="dim white")
            tabs.append(" ")
        left = Text("⚡ Arale · start 控制台   ", style="bold bright_cyan")
        left.append("型号: ", style="dim")
        left.append(m_txt, style="bold bright_green")
        if self.has_active_run() and self.active_run is not None:
            left.append("   ▶ 运行中: ", style="bold bright_yellow")
            left.append(f"{self.active_run.plan.name} ({self.active_run.elapsed():.1f}s)", style="bold yellow")
        else:
            conn = self.conn_snapshot()
            left.append("   电表: ", style="dim")
            if conn.state == "ok":
                left.append(f"● {conn.port} 已连通", style="bold bright_green")
            elif conn.state == "checking":
                left.append("◌ 检测中...", style="bold bright_yellow")
            else:
                left.append("✖ 未连通", style="bold bright_red")
        left.append("   日志: ", style="dim")
        left.append("产生" if self.save_log else "不产生", style="bold bright_green" if self.save_log else "bold bright_yellow")
        grid = Table.grid(expand=True)
        grid.add_column(ratio=1)
        grid.add_column(justify="right")
        grid.add_row(left, tabs)
        return Panel(grid, box=box.ROUNDED, border_style="cyan", padding=(0, 1))

    def _render_footer(self) -> Panel:
        hints = Text()
        if self.view == "engines":
            hints.append("1/2/3", style="bold cyan")
            hints.append(" 切页 · ", style="dim")
            hints.append("↑/↓ j/k", style="bold cyan")
            hints.append(" 选择 · ", style="dim")
            hints.append("Enter", style="bold green")
            hints.append(" 看下属业务 · ", style="dim")
            hints.append("r", style="bold cyan")
            hints.append(" 重扫 · ", style="dim")
            hints.append("q", style="bold red")
            hints.append(" 退出", style="dim")
        elif self.view == "apps":
            hints.append("1/2/3", style="bold cyan")
            hints.append(" 切页 · ", style="dim")
            hints.append("↑/↓ j/k", style="bold cyan")
            hints.append(" 选择 · ", style="dim")
            hints.append("e", style="bold yellow")
            hints.append(" 按引擎过滤 · ", style="dim")
            hints.append("r", style="bold cyan")
            hints.append(" 重扫 · ", style="dim")
            hints.append("q", style="bold red")
            hints.append(" 退出", style="dim")
        else:
            hints.append("Enter", style="bold green")
            hints.append(" 黑窗运行 · ", style="dim")
            hints.append("a", style="bold green")
            hints.append(" 带参 · ", style="dim")
            hints.append("x", style="bold red")
            hints.append(" 终止 · ", style="dim")
            hints.append("d", style="bold cyan")
            hints.append(" 数据/帧流/事件 · ", style="dim")
            hints.append("v", style="bold cyan")
            hints.append(" 看板/详情 · ", style="dim")
            hints.append("[/]", style="bold cyan")
            hints.append(" 翻页 · ", style="dim")
            hints.append("t/m/f", style="bold yellow")
            hints.append(" 切换/筛选 · ", style="dim")
            hints.append("l", style="bold yellow")
            hints.append(f" 日志:{'开' if self.save_log else '关'} · ", style="dim")
            hints.append("c", style="bold cyan")
            hints.append(" 测连接 · ", style="dim")
            hints.append("q", style="bold red")
            hints.append(" 退出", style="dim")
        grid = Table.grid(expand=True)
        grid.add_column(ratio=1)
        grid.add_column(justify="right")
        grid.add_row(hints, Text(self.status, style=self.status_style))
        return Panel(grid, box=box.ROUNDED, border_style="bright_black", padding=(0, 1))

    def _render_engines(self, height: int) -> Tuple[Panel, Panel]:
        max_rows = max(6, height - 6)
        start, end = self._window(len(self.engine_rows), self.engine_idx, max_rows)
        table = Table(box=None, expand=True, show_header=True, header_style="bold dim", pad_edge=False)
        table.add_column("", width=2)
        table.add_column("引擎 / 模块", ratio=1, no_wrap=True)
        table.add_column("行数", justify="right", width=6)
        for idx in range(start, end):
            eng, mod = self.engine_rows[idx]
            selected = idx == self.engine_idx
            mark = "▶" if selected else " "
            if mod is None:
                mods = self.catalog.engines.get(eng, [])
                total_lines = sum(m.lines for m in mods)
                label = f"[{eng}] {ENGINE_META[eng][0]} ({len(mods)})"
                style = "bold black on bright_cyan" if selected else "bold bright_cyan"
                table.add_row(mark, label, str(total_lines), style=style)
            else:
                style = "bold black on cyan" if selected else "white"
                table.add_row(mark, f"  └─ {mod.name.split('.', 1)[1]}.py", str(mod.lines), style=style)
        left = Panel(
            table,
            title=f"底层引擎 (src/) · {self.engine_idx + 1}/{len(self.engine_rows)}",
            box=box.ROUNDED,
            border_style="cyan",
        )

        eng, mod = self.engine_rows[self.engine_idx]
        eng_apps = [a for a in self.catalog.apps if eng in a.engines]
        if mod is None:
            mods = self.catalog.engines.get(eng, [])
            body = Group(
                Text(f"引擎包: src/{eng}/", style="bold bright_cyan"),
                Text(f"定位: {ENGINE_META[eng][0]} — {ENGINE_META[eng][1]}", style="white"),
                Text(f"规模: {len(mods)} 个模块 · {sum(m.lines for m in mods)} 行代码", style="green"),
                Text(""),
                Text(f"支撑的业务层模块 ({len(eng_apps)} 个，按 Enter 跳转筛选):", style="bold yellow"),
                *[Text(f"  • [{a.group}] {a.name}  —  {a.summary[:36]}", style="white") for a in eng_apps[:16]],
                *( [Text(f"  … 其余 {len(eng_apps) - 16} 个模块", style="dim")] if len(eng_apps) > 16 else [] ),
            )
        else:
            body = Group(
                Text(f"模块: {mod.name}", style="bold bright_cyan"),
                Text(f"文件: {mod.rel_path} ({mod.lines} 行)", style="dim"),
                Text(f"说明: {mod.summary}", style="white"),
                Text(""),
                Text(f"公开接口 ({len(mod.exports)}):", style="bold green"),
                *( [Text(f"  • {e}", style="bright_white") for e in mod.exports[:14]] or [Text("  (无公开函数/类)", style="dim")] ),
                *( [Text(f"  … 其余 {len(mod.exports) - 14} 项", style="dim")] if len(mod.exports) > 14 else [] ),
                Text(""),
                Text(f"所属引擎下属业务 ({len(eng_apps)} 个，按 Enter 跳转):", style="bold yellow"),
                Text("  " + (", ".join(a.name.replace("application.", "") for a in eng_apps[:10]) or "无"), style="white"),
            )
        right = Panel(body, title="引擎与下属业务详情", box=box.ROUNDED, border_style="bright_blue")
        return left, right

    def _render_apps(self, height: int) -> Tuple[Panel, Panel]:
        items = self.visible_apps()
        flt = self.app_filters[self.app_filter_idx]
        max_rows = max(6, height - 6)
        start, end = self._window(len(items), self.app_idx, max_rows)
        table = Table(box=None, expand=True, show_header=True, header_style="bold dim", pad_edge=False)
        table.add_column("", width=2)
        table.add_column("分组", width=9)
        table.add_column("业务模块", ratio=1, no_wrap=True)
        table.add_column("底层引擎", width=16, no_wrap=True)
        for idx in range(start, end):
            app = items[idx]
            selected = idx == self.app_idx
            style = "bold black on bright_cyan" if selected else "white"
            short = app.name.replace("application.", "")
            eng_txt = ",".join(app.engines) or "-"
            table.add_row("▶" if selected else " ", app.group, short, eng_txt, style=style)
        left = Panel(
            table,
            title=f"通用业务层 (application/) · 引擎过滤: [{flt}] · {len(items)} 项",
            box=box.ROUNDED,
            border_style="cyan",
        )
        if not items:
            right = Panel(Text("当前过滤条件下无业务模块。", style="dim"), title="业务详情", box=box.ROUNDED)
            return left, right
        app = items[self.app_idx]
        body = Group(
            Text(f"模块: {app.name}", style="bold bright_cyan"),
            Text(f"分组: {app.group}  |  文件: {app.rel_path} ({app.lines} 行)", style="dim"),
            Text(f"依赖引擎: {', '.join(app.engines) or '无'}", style="bold yellow"),
            Text(f"说明: {app.summary}", style="white"),
            Text(""),
            Text(f"公开能力 ({len(app.exports)}):", style="bold green"),
            *( [Text(f"  • {e}", style="bright_white") for e in app.exports[:14]] or [Text("  (无公开函数/类)", style="dim")] ),
            *( [Text(f"  … 其余 {len(app.exports) - 14} 项", style="dim")] if len(app.exports) > 14 else [] ),
            Text(""),
            Text(f"调用本模块的测试方案 ({len(app.dependents)} 个):", style="bold magenta"),
            *( [Text(f"  • {p}", style="white") for p in app.dependents[:6]] or [Text("  (暂无直接调用)", style="dim")] ),
            *( [Text(f"  … 其余 {len(app.dependents) - 6} 个方案", style="dim")] if len(app.dependents) > 6 else [] ),
        )
        right = Panel(body, title="业务能力与调用详情", box=box.ROUNDED, border_style="bright_blue")
        return left, right

    def _render_plan_monitor(self, plan: PlanInfo, sess: LiveRunSession, height: int) -> Layout:
        snap = sess.snapshot()
        state = snap["state"]
        badge_map = {
            "running": ("● 运行中", "bold bright_yellow", "yellow"),
            "ok": ("✔ 已完成", "bold bright_green", "green"),
            "fail": (f"✖ 异常(E{snap['returncode']})", "bold bright_red", "red"),
            "stopped": ("■ 已终止", "bold red", "red"),
        }
        badge_txt, badge_style, border_style = badge_map.get(state, ("● 状态", "white", "cyan"))

        meta = Text()
        meta.append(f"{plan.name}  ", style="bold bright_white")
        meta.append(f"{badge_txt} {snap['elapsed']:.1f}s", style=badge_style)
        meta.append(f"  |  串口: {snap['port'] or '-'}", style="cyan")
        if snap["meter_clock"]:
            meta.append(f"  |  表钟: {snap['meter_clock']}", style="bright_white")
        if snap["in_factory"] is not None:
            meta.append("  |  厂内: ", style="dim")
            meta.append("是" if snap["in_factory"] else "否", style="bold yellow" if snap["in_factory"] else "green")
        meta.append(f"  |  帧: TX {snap['tx_count']} / RX {snap['rx_count']}", style="bright_cyan")

        sub = Text()
        sub.append(f"启动 {snap['started_at']}  ·  ", style="dim")
        sub.append(f"日志: {snap['log_path'] or ('开启' if sess.save_log else '不落盘')}", style="dim")
        if snap["error_msg"]:
            sub.append(f"  ·  错误: {snap['error_msg'][:60]}", style="bold red")
        summary_panel = Panel(Group(meta, sub), title="实时运行监控（v 切详情 / x 终止 / d 切数据视图）", box=box.ROUNDED, border_style=border_style, padding=(0, 1))

        body_h = max(12, height - 10)
        flow_h = max(7, min(14, int(body_h * 0.42)))
        data_h = max(6, body_h - flow_h)

        steps: List[FlowStep] = snap["steps"]
        avail = max(3, flow_h - 2)  # Panel 上下边框占 2 行
        if state == "running":
            avail = max(2, avail - 2)  # 预留末尾“等待中”2 行
        max_steps = max(2, (avail + 1) // 2)
        if len(steps) > max_steps:
            max_steps = max(2, (avail - 1 + 1) // 2)  # 预留顶部“已折叠”1 行，保证末步完整可见
        vis_steps = steps[-max_steps:]
        flow_lines: List[Text] = []
        if len(steps) > len(vis_steps):
            flow_lines.append(Text(f"  ⋮ 已折叠前 {len(steps) - len(vis_steps)} 步", style="dim"))
        for idx, st in enumerate(vis_steps):
            icon, icon_style = {
                "ok": ("✔", "bold bright_green"),
                "running": ("▶", "bold bright_yellow"),
                "fail": ("✖", "bold bright_red"),
            }.get(st.status, ("○", "dim"))
            ln = Text()
            ln.append(f" {icon} ", style=icon_style)
            ln.append(st.title, style="bold bright_white" if st.status == "running" else ("bold red" if st.status == "fail" else "white"))
            if st.count > 1:
                ln.append(f" ×{st.count}", style="dim cyan")
            if st.detail:
                ln.append(f"  —  {st.detail[:52]}", style="bright_yellow" if st.status == "running" else ("red" if st.status == "fail" else "dim"))
            if st.elapsed is not None:
                ln.append(f"  ({st.elapsed:.2f}s)", style="dim")
            flow_lines.append(ln)
            if idx < len(vis_steps) - 1:
                flow_lines.append(Text(" │", style="dim cyan"))
        if state == "running":
            flow_lines.append(Text(" │", style="dim"))
            flow_lines.append(Text(" ○ 后续步骤 / 收尾等待中...", style="dim"))
        flow_panel = Panel(Group(*flow_lines), title=f"步骤流程图 ({len(steps)} 步)", box=box.ROUNDED, border_style="cyan", padding=(0, 1))

        view_key, _ = self.data_views[self.data_view_idx]
        dtab = Text()
        for idx, (_, label) in enumerate(self.data_views):
            if idx == self.data_view_idx:
                dtab.append(f" {label} ", style="bold black on bright_cyan")
            else:
                dtab.append(f" {label} ", style="dim")
            dtab.append(" ")
        max_rows = max(4, data_h - 5)

        if view_key == "data":
            rows = snap["data_rows"]
            total = len(rows)
            scroll = min(self.data_scroll, max(0, total - max_rows))
            end = total - scroll
            start = max(0, end - max_rows)
            tbl = Table(box=None, expand=True, show_header=True, header_style="bold dim", pad_edge=False)
            tbl.add_column("时刻", width=8, no_wrap=True)
            tbl.add_column("芯片", width=6, no_wrap=True)
            tbl.add_column("OAD/项", width=10, no_wrap=True)
            tbl.add_column("含义", width=14, no_wrap=True)
            tbl.add_column("数值 / 结果", ratio=1, no_wrap=True)
            tbl.add_column("原始 / 耗时", width=18, justify="right", no_wrap=True)
            for r in rows[start:end]:
                tbl.add_row(r.clock, r.chip, r.oad, r.label, r.value, r.extra, style=r.style)
            content = Group(dtab, tbl if rows else Text("等待业务数据返回...", style="dim"))
        elif view_key == "frames":
            rows = snap["frame_rows"]
            total = len(rows)
            scroll = min(self.data_scroll, max(0, total - max_rows))
            end = total - scroll
            start = max(0, end - max_rows)
            tbl = Table(box=None, expand=True, show_header=True, header_style="bold dim", pad_edge=False)
            tbl.add_column("时刻", width=8, no_wrap=True)
            tbl.add_column("方向", width=8, no_wrap=True)
            tbl.add_column("协议", width=4, no_wrap=True)
            tbl.add_column("对象", width=12, no_wrap=True)
            tbl.add_column("长度/耗时", width=12, justify="right", no_wrap=True)
            tbl.add_column("HEX 帧摘要", ratio=1, no_wrap=True)
            for r in rows[start:end]:
                tbl.add_row(r.clock, r.direction, r.protocol, r.target, r.length, r.hex_str[:46], style=r.style)
            content = Group(dtab, tbl if rows else Text("等待串口帧收发...", style="dim"))
        else:
            rows = snap["event_rows"]
            total = len(rows)
            scroll = min(self.data_scroll, max(0, total - max_rows))
            end = total - scroll
            start = max(0, end - max_rows)
            lines = []
            for r in rows[start:end]:
                ln = Text()
                ln.append(f"{r.clock} ", style="dim")
                ln.append(f"[{r.tag:<4}] ", style="bold cyan")
                ln.append(r.text, style=r.style)
                lines.append(ln)
            content = Group(dtab, *(lines or [Text("等待运行事件...", style="dim")]))

        scroll_tag = f"自动跟随 · 共 {total} 条" if scroll == 0 else f"已上翻 -{scroll} 行（按 0 回底部）· 共 {total} 条"
        data_panel = Panel(content, title=f"数据产出 ({scroll_tag})", box=box.ROUNDED, border_style="bright_blue", padding=(0, 1))

        right_layout = Layout(name="right_monitor")
        right_layout.split_column(
            Layout(summary_panel, size=4),
            Layout(flow_panel, size=flow_h),
            Layout(data_panel, ratio=1),
        )
        return right_layout

    def _render_plans(self, height: int) -> Tuple[Panel, Any]:
        items = self.visible_plans()
        tab_kind, tab_label = self.plan_tabs[self.plan_tab_idx]
        max_rows = max(6, height - 8)
        start, end = self._window(len(items), self.plan_idx, max_rows)

        tab_bar = Text()
        for idx, (_, label) in enumerate(self.plan_tabs):
            if idx == self.plan_tab_idx:
                tab_bar.append(f" {label} ", style="bold black on bright_green")
            else:
                tab_bar.append(f" {label} ", style="dim")
            tab_bar.append(" ")
        if self.plan_filter:
            tab_bar.append(f"  筛选: '{self.plan_filter}'", style="bold yellow")

        table = Table(box=None, expand=True, show_header=True, header_style="bold dim", pad_edge=False)
        table.add_column("", width=2)
        table.add_column("方案脚本", ratio=1, no_wrap=True)
        table.add_column("状态/记录", justify="right", width=11)
        active_rel = self.active_run.plan.rel_path if self.has_active_run() and self.active_run else None
        for idx in range(start, end):
            plan = items[idx]
            selected = idx == self.plan_idx
            is_act = plan.rel_path == active_rel
            style = "bold black on bright_green" if selected else ("bold bright_yellow" if is_act else "white")
            last = plan.last_log
            if is_act and self.active_run is not None:
                last = f"● {self.active_run.elapsed():.0f}s"
            elif plan.rel_path in self.last_runs:
                rc, _, ts = self.last_runs[plan.rel_path]
                last = f"{'OK' if rc == 0 else f'E{rc}'} {ts}"
            mark = "▶" if selected else ("●" if is_act else " ")
            table.add_row(mark, plan.name, last, style=style)

        model = self.current_model()
        m_name = model.name if model else "-"
        title = f"测试方案 [{m_name} · {tab_label}] ({len(items)} 项)"
        left = Panel(Group(tab_bar, Text(""), table), title=title, box=box.ROUNDED, border_style="green")

        if not items:
            right = Panel(Text("当前分组/筛选下暂无测试方案。", style="dim"), title="方案详情", box=box.ROUNDED)
            return left, right

        plan = items[self.plan_idx]
        sess = self.sessions.get(plan.rel_path)
        if sess is not None and self.right_mode == "monitor":
            return left, self._render_plan_monitor(plan, sess, height)

        run_info = Text("本次会话尚未运行", style="dim")
        if plan.rel_path in self.last_runs:
            rc, elapsed, ts = self.last_runs[plan.rel_path]
            color = "bold green" if rc == 0 else "bold red"
            run_info = Text(f"最近运行 @ {ts} · 退出码 {rc} · 耗时 {elapsed:.1f}s（按 v 查看流程与数据）", style=color)

        chip_str = ", ".join(f"{k}=0x{v:02X}" for k, v in model.chips.items()) if model else "-"
        cmd_preview = "python " + (f"-m {plan.name}" if "-m" in plan.cmd else plan.rel_path)
        conn = self.conn_snapshot()
        if self.has_active_run() and self.active_run is not None:
            conn_line = Text(
                f"串口占用中: {self.active_run.plan.name} ({self.active_run.elapsed():.1f}s) · 按 g 跳回实时看板 / 按 x 终止",
                style="bold bright_yellow",
            )
        elif conn.state == "ok":
            conn_line = Text(f"电表连接: 正常 ({conn.port} | 表钟 {conn.clock or '-'} | 检测 {conn.checked_at}，按 c 重测)", style="bold green")
        elif conn.state == "checking":
            conn_line = Text("电表连接: 正在自动检测串口与管理芯表钟应答...", style="bright_yellow")
        else:
            ports_hint = (" | 串口: " + ", ".join(conn.ports[:2])) if conn.ports else ""
            conn_line = Text(f"电表连接: 异常 — {conn.detail}{ports_hint} (按 c 重测)", style="bold red")
        log_mode = Text(
            "日志落盘: 开启（默认产生 .log / .json / .jsonl，按 l 关闭）"
            if self.save_log
            else "日志落盘: 关闭（RUNLOG_NO_FILE=1，仅终端输出不写日志文件，按 l 开启）",
            style="green" if self.save_log else "bright_yellow",
        )
        body = Group(
            Text(plan.title, style="bold bright_green"),
            Text(f"路径: {plan.rel_path} ({plan.lines} 行)", style="dim"),
            Text(f"命令: {cmd_preview}", style="bright_cyan"),
            conn_line,
            log_mode,
            run_info,
            Text(""),
            Text("当前表项目信息:", style="bold yellow"),
            Text(f"  型号: {model.name if model else '-'} | {model.project_name if model else '-'}", style="white"),
            Text(f"  芯片: {model.mcu if model else '-'} | 表号: {model.table_addr if model else '-'} | AF: {chip_str}", style="white"),
            Text(""),
            Text(f"可选命令行参数 ({len(plan.cli_flags)}):", style="bold cyan"),
            Text("  " + (" ".join(plan.cli_flags) if plan.cli_flags else "(默认无须额外参数)"), style="bright_white"),
            Text(""),
            Text(f"依赖业务层 ({len(plan.apps)}):", style="bold magenta"),
            Text("  " + (", ".join(a.replace("application.", "") for a in plan.apps[:10]) or "(直接调用引擎/白盒)"), style="white"),
            Text(f"涉及引擎: {', '.join(plan.engines) or '-'}", style="dim"),
        )
        right = Panel(body, title="选中测试方案详情（Enter 另开黑窗运行 / a 带参运行）", box=box.ROUNDED, border_style="bright_blue")
        return left, right

    def render(self, console: Console) -> Layout:
        self._clamp_indices()
        height = max(20, console.size.height)
        layout = Layout()
        layout.split_column(
            Layout(self._render_header(), name="header", size=3),
            Layout(name="body", ratio=1),
            Layout(self._render_footer(), name="footer", size=3),
        )
        if self.view == "engines":
            left, right = self._render_engines(height)
            layout["body"].split_row(Layout(left, ratio=45), Layout(right, ratio=55))
        elif self.view == "apps":
            left, right = self._render_apps(height)
            layout["body"].split_row(Layout(left, ratio=45), Layout(right, ratio=55))
        else:
            left, right = self._render_plans(height)
            right_node = right if isinstance(right, Layout) else Layout(right)
            right_node.ratio = 62
            layout["body"].split_row(Layout(left, ratio=38), right_node)
        return layout


def _read_key() -> Optional[str]:
    if msvcrt is None or not msvcrt.kbhit():
        return None
    ch = msvcrt.getwch()
    if ch in ("\x00", "\xe0"):
        code = msvcrt.getwch()
        return {"H": "UP", "P": "DOWN", "I": "PGUP", "Q": "PGDN", "G": "HOME", "O": "END"}.get(code)
    return ch


def _child_env(save_log: bool) -> Dict[str, str]:
    env = _ensure_pythonpath_env(os.environ.copy())
    if save_log:
        env.pop("RUNLOG_NO_FILE", None)
    else:
        env["RUNLOG_NO_FILE"] = "1"
    return env


def _ask_extra_args(console: Console, plan: PlanInfo) -> Optional[List[str]]:
    console.clear()
    console.print(Panel(f"[bold bright_green]{plan.title}[/]\n[dim]{plan.rel_path}[/]", title="带参另开黑窗运行", border_style="green"))
    if plan.cli_flags:
        console.print(f"[cyan]可用参数参考：[/]{' '.join(plan.cli_flags)}")
    try:
        raw = input("追加命令行参数（直接回车 = 不追加，输入 :cancel 取消）：").strip()
    except (EOFError, KeyboardInterrupt):
        return None
    if raw == ":cancel":
        return None
    return shlex.split(raw, posix=False) if raw else []


def _print_once(console: Console, catalog: WorkspaceCatalog) -> int:
    eng_table = Table(title="底层引擎 (src/)", box=box.ROUNDED)
    eng_table.add_column("引擎", style="bold cyan")
    eng_table.add_column("模块数", justify="right")
    eng_table.add_column("总行数", justify="right")
    eng_table.add_column("说明")
    for eng in ENGINE_ORDER:
        mods = catalog.engines.get(eng, [])
        eng_table.add_row(eng, str(len(mods)), str(sum(m.lines for m in mods)), ENGINE_META[eng][1])
    console.print(eng_table)

    app_table = Table(title=f"通用业务层 (application/ · {len(catalog.apps)} 项)", box=box.ROUNDED)
    app_table.add_column("分组", style="yellow")
    app_table.add_column("模块", style="cyan")
    app_table.add_column("依赖引擎", style="green")
    app_table.add_column("说明")
    for a in catalog.apps:
        app_table.add_row(a.group, a.name, ",".join(a.engines) or "-", a.summary[:50])
    console.print(app_table)

    for m in catalog.models:
        console.print(f"[bold green]型号 {m.name}[/] ({m.project_name} | 表号 {m.table_addr}): "
                      f"黑盒 {len(m.plans_com)} 项 / 白盒 {len(m.plans_wb)} 项 / 实机运维 {len(catalog.ops_plans)} 项")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Arale 全屏 TUI 控制台 (start)")
    parser.add_argument("--once", action="store_true", help="单次打印引擎、业务层与方案总览后退出")
    parser.add_argument("--no-log", action="store_true", help="启动时默认关闭测试方案日志落盘（默认开启）")
    args = parser.parse_args(argv)

    console = Console()
    catalog = scan_workspace()
    if args.once:
        return _print_once(console, catalog)

    app = StartApp(catalog, save_log=not args.no_log)
    last_ports = _list_com_devices()  # 记录当前串口列表，用于无入侵热插拔检测
    last_port_poll = time.monotonic()
    app.trigger_conn_check()
    pending_action: Optional[Tuple[str, Optional[PlanInfo]]] = None

    while True:
        last_size = console.size
        last_conn_seq = app.conn_snapshot().seq
        last_run_seq = app.active_run.seq if app.active_run else -1
        last_tick = time.monotonic()
        with Live(app.render(console), console=console, screen=True, auto_refresh=False, transient=True) as live:
            while True:
                need_redraw = False
                key = _read_key()
                while key is not None:
                    low = key.lower() if len(key) == 1 else key
                    if low in ("q", "\x03"):
                        return 0
                    elif low == "1":
                        app.view, need_redraw = "engines", True
                        app.set_status("视图: 底层引擎")
                    elif low == "2":
                        app.view, need_redraw = "apps", True
                        app.set_status("视图: 通用业务层")
                    elif low == "3":
                        app.view, need_redraw = "plans", True
                        app.set_status("视图: 测试方案")
                    elif low in ("UP", "k"):
                        app.move(-1)
                        app.data_scroll = 0
                        need_redraw = True
                    elif low in ("DOWN", "j"):
                        app.move(1)
                        app.data_scroll = 0
                        need_redraw = True
                    elif low == "PGUP":
                        app.move(-8)
                        app.data_scroll = 0
                        need_redraw = True
                    elif low == "PGDN":
                        app.move(8)
                        app.data_scroll = 0
                        need_redraw = True
                    elif low == "r":
                        app.catalog = scan_workspace()
                        app._rebuild_engine_rows()
                        if not app.has_active_run():
                            app.trigger_conn_check()
                        app.set_status(f"已重新扫描 ({app.catalog.scanned_at})")
                        need_redraw = True
                    elif low == "c":
                        if app.has_active_run():
                            app.set_status("当前已有测试占用串口，请先等待或按 x 终止", "bold red")
                        else:
                            app.trigger_conn_check()
                            app.set_status("正在重新检测电表连接...")
                        need_redraw = True
                    elif low == "l":
                        app.save_log = not app.save_log
                        app.set_status("已开启日志落盘（默认）" if app.save_log else "已关闭日志落盘（仅终端显示）")
                        need_redraw = True
                    elif low == "x":
                        app.stop_active_run()
                        need_redraw = True
                    elif low == "g":
                        if app.jump_to_active_run():
                            need_redraw = True
                    elif low == "v" and app.view == "plans":
                        app.right_mode = "detail" if app.right_mode == "monitor" else "monitor"
                        app.set_status("右侧视图: 实时运行看板" if app.right_mode == "monitor" else "右侧视图: 方案静态详情")
                        need_redraw = True
                    elif low == "d" and app.view == "plans":
                        app.data_view_idx = (app.data_view_idx + 1) % len(app.data_views)
                        app.data_scroll = 0
                        app.right_mode = "monitor"
                        app.set_status(f"数据视图: {app.data_views[app.data_view_idx][1]}", "bright_cyan")
                        need_redraw = True
                    elif low == "[" and app.view == "plans":
                        app.data_scroll += 6
                        need_redraw = True
                    elif low == "]" and app.view == "plans":
                        app.data_scroll = max(0, app.data_scroll - 6)
                        need_redraw = True
                    elif low == "0" and app.view == "plans":
                        app.data_scroll = 0
                        need_redraw = True
                    elif low == "e" and app.view == "apps":
                        app.app_filter_idx = (app.app_filter_idx + 1) % len(app.app_filters)
                        app.app_idx = 0
                        app.set_status(f"业务过滤: {app.app_filters[app.app_filter_idx]}")
                        need_redraw = True
                    elif low == "t" and app.view == "plans":
                        app.plan_tab_idx = (app.plan_tab_idx + 1) % len(app.plan_tabs)
                        app.plan_idx = 0
                        app.data_scroll = 0
                        app.set_status(f"方案分组: {app.plan_tabs[app.plan_tab_idx][1]}")
                        need_redraw = True
                    elif low == "m" and app.view == "plans" and app.catalog.models:
                        app.model_idx = (app.model_idx + 1) % len(app.catalog.models)
                        app.plan_idx = 0
                        cur = app.current_model()
                        if not app.has_active_run():
                            app.trigger_conn_check()
                        app.set_status(f"切换型号: {cur.name if cur else '-'}")
                        need_redraw = True
                    elif low == "f" and app.view == "plans":
                        pending_action = ("filter", None)
                        break
                    elif low == "\x1b" and app.view == "plans" and app.plan_filter:
                        app.plan_filter = ""
                        app.plan_idx = 0
                        app.set_status("已清空筛选")
                        need_redraw = True
                    elif low in ("\r", "\n"):
                        if app.view == "engines" and app.engine_rows:
                            eng, _ = app.engine_rows[app.engine_idx]
                            app.view = "apps"
                            app.app_filter_idx = app.app_filters.index(eng) if eng in app.app_filters else 0
                            app.app_idx = 0
                            app.set_status(f"已定位 [{eng}] 下属业务层")
                            need_redraw = True
                        elif app.view == "plans":
                            plans = app.visible_plans()
                            if plans:
                                app.start_plan(plans[app.plan_idx])
                                need_redraw = True
                    elif low == "a" and app.view == "plans":
                        plans = app.visible_plans()
                        if plans:
                            if app.has_active_run():
                                app.set_status("当前已有测试占用串口，请先等待或按 x 终止", "bold red")
                                need_redraw = True
                            else:
                                pending_action = ("run_args", plans[app.plan_idx])
                                break
                    key = _read_key()

                if pending_action is not None:
                    break
                if app.poll_active_run():
                    need_redraw = True
                now_m = time.monotonic()
                if not app.has_active_run() and now_m - last_port_poll >= 2.0:  # 运行中暂停热插拔探测，避免抢占串口
                    last_port_poll = now_m
                    cur_ports = _list_com_devices()
                    if cur_ports != last_ports:
                        last_ports = cur_ports
                        app.trigger_conn_check()
                        app.set_status("检测到串口热插拔变动，正在自动重测连接...")
                        need_redraw = True
                cur_run_seq = app.active_run.seq if app.active_run else -1
                if cur_run_seq != last_run_seq:
                    last_run_seq = cur_run_seq
                    need_redraw = True
                elif app.has_active_run() and now_m - last_tick >= 0.5:  # 运行中每 0.5s 刷新耗时计时
                    last_tick = now_m
                    need_redraw = True
                cur_seq = app.conn_snapshot().seq
                if cur_seq != last_conn_seq:
                    last_conn_seq = cur_seq
                    need_redraw = True
                if console.size != last_size:
                    last_size = console.size
                    need_redraw = True
                if need_redraw:
                    live.update(app.render(console), refresh=True)
                time.sleep(0.05)

        if pending_action is None:
            return 0
        action, target = pending_action
        pending_action = None
        if action == "filter":
            console.clear()
            try:
                kw = input("输入筛选关键字（留空清除筛选）：").strip()
            except (EOFError, KeyboardInterrupt):
                kw = app.plan_filter
            app.plan_filter = kw
            app.plan_idx = 0
            app.set_status(f"筛选: '{kw}'" if kw else "已清空筛选")
        elif action == "run_args" and target is not None:
            extra = _ask_extra_args(console, target)
            if extra is not None:
                app.start_plan(target, extra_args=extra)
            else:
                app.set_status("已取消带参启动")


if __name__ == "__main__":
    raise SystemExit(main())
