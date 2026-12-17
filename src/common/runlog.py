# -*- coding: utf-8 -*-
"""统一日志：A/B输出路由、文本格式、JSON/JSONL事件和故障台账。

文件名包含微秒时间和随机标识，独占创建。两个输出流共用写锁，按线程分别缓冲半行，
完整行带墙钟即时落盘；显式flush和退出时提交半行并补换行。耗时使用单调时钟。
日志写入故障在收尾报告。scan、strip_ts读取日志；实测证据要求包含明确的串口探活结果。"""
from __future__ import annotations

import argparse
import datetime
import glob
import inspect
import io
import subprocess
import contextvars
import fnmatch
import json
import os
import re
import socket
import sys
import threading
import time
import traceback
import uuid
from decimal import Decimal


def ensure_utf8_stdout():
    """把 sys.stdout 尽量切成 UTF-8(errors=replace)。幂等、带回退、不抛异常。

    仅对命令行入口有意义: 库被 import 时不要调它(会动宿主进程的 stdout)。
    """
    so = sys.stdout
    try:
        enc = getattr(so, "encoding", "") or ""
        if enc.lower().startswith("utf"):
            return
        if hasattr(so, "reconfigure"):
            so.reconfigure(encoding="utf-8", errors="replace")
            return
        if getattr(so, "buffer", None) is not None:
            sys.stdout = io.TextIOWrapper(so.buffer, encoding="utf-8", errors="replace")
    except Exception:
        pass


VERDICT = {True: "PASS", False: "FAIL", None: "TBD"}


def _head(arrow, proto, peer):
    """`[645] [发→管理芯]` —— 协议格 + 方向格。两格都可缺, 缺了就整格省掉(不留空括号)。"""
    out = []
    if proto:
        out.append("[%s]" % proto)
    if peer:
        out.append("[%s%s%s]" % (arrow, "→" if arrow == "发" else "←", peer))
    else:
        out.append("[%s]" % arrow)
    return " ".join(out)


def proto_of(frame):
    """从**帧**上取协议。取不到就是空串 —— 通用组帧器组的帧、手搓的帧、`None` 都是"没标",
    不是"标错"(区别见 `Frame` 的 docstring)。

    ⚠ 全仓只有这一处读 `proto` 这个属性。哪天载体换了(不再是 `bytes` 子类), 改这里一处。
    """
    return getattr(frame, "proto", "")


def frame_line(arrow, data, proto="", peer="", what=""):
    """一帧的日志行(收/发各一行)。`arrow` 只能是 `"发"` 或 `"收"`。

    `data` 为空(表压根没应)时打 `(无应答)` —— 与事件流那一路的口径一致: 那边记的是 `hex=None`,
      **不是** `"(无应答)"` 这个字符串, 于是读方一句话分得出"表没应"与"应了、内容恰好是这个"。
    `20B` 那个帧长**要留**: 它是"发出去多少字节"与"收回来多少字节"的凭据, 少一样就没法逐字节核帧。
    """
    if arrow not in ("发", "收"):
        raise ValueError("frame_line 的方向只认 '发'/'收', 实为 %r" % (arrow,))
    head = " ".join(filter(None, [_head(arrow, proto, peer), what]))
    tail = ("%dB  %s" % (len(data), bytes(data).hex(" ").upper())) if data else "(无应答)"
    return "%s %s" % (head, tail)


def result_line(head_text, res, ok=True, proto=""):
    """一次操作的判定行。`ok` 三态: True=PASS / False=FAIL / None=TBD。

    老的 `== ` 前缀在**没给协议**时照旧 —— 不是所有判定都跟在一帧后面(有 `frame=None` 的,
      比如"画像未登记 g_CompVal, 无法判前置"), 那些行仍要能一眼认出是"一次操作的结论"。
    """
    if ok not in VERDICT:
        raise ValueError("result_line 的 ok 只认 True/False/None 三态, 实为 %r" % (ok,))
    return "%s%s -> %s   [%s]" % (("[%s] " % proto) if proto else "== ",
                                 head_text, res, VERDICT[ok])


def observation_line(name, *, channel=None, phase=None, address=None, detail='', elapsed=None):
    """采集播报的一行文字；实际Data、DAR和异常由业务调用方提供。"""
    def single(value):
        return str(value).replace('\r', r'\r').replace('\n', r'\n')
    prefix = ' '.join('[' + single(v) + ']' for v in (channel, phase) if v is not None)
    label = single(name) + (f' ({single(address)})' if address is not None else '')
    text = single(detail)
    if len(text) > 240:
        text = text[:240] + '…（完整数据见文件）'
    duration = '' if elapsed is None else f'；耗时{elapsed:.3f}s'
    return f'{prefix} {label}：{text}{duration}'.strip()


DEBUG_GDB = "gdb"
DEBUG_SRV = "srv"            # gdbserver 的原声 stdout(不是 MI 流) —— 两端都是这一条
                             #   (J-Link 端是 JLinkGDBServerCL, CMSIS-DAP 端是 pyocd gdbserver)
DEBUG_SWD = "SWD"            # 探针直读(SWD), 不经 gdb —— **读原语**那一路
DEBUG_PROBE = "探针"          # 「该用哪一支探针」—— 枚举 / 逐个证明 / 选中(2026-09-20 双端起)
DEBUG_SOURCES = (DEBUG_GDB, DEBUG_SRV, DEBUG_SWD, DEBUG_PROBE)


def debug_line(source, text):
    """调试侧留痕的一行: `[调试] [来源] 内容`。

    ⚠ 来源是**格**, 不是自由文本 —— 只认上面词表里的四条, 写别的当场炸。要新开一路,
      先在这里登记, 否则就又长出第五种词头(这正是这条纪律要治的东西)。
    ⚠ `SWD` 与 `探针` 的分工(2026-09-20): **读**归 `SWD`(连上之后读了哪个地址、读回来什么),
      **选**归 `探针`(枚举到几支、哪一支证明成功、最后选中谁)。合成一条会让人分不清
      "探针连上了但读不到"与"探针压根没选出来"。
    ⚠ 来源**留在行内**, 不并进词头: 既有文档(`breakpoint`)反复叫人在日志里搜
      `[srv] ...Target halted`, 那个子串在新字形里**原样还在**, 老的搜法不作废。
    """
    if source not in DEBUG_SOURCES:
        raise ValueError(
            "调试行的来源只认 %r, 实为 %r —— 新开一路先在这里登记" % (DEBUG_SOURCES, source))
    return "[调试] [%s] %s" % (source, text)


MAX_EVENTS = 200000

# 宿主字段覆盖调用方同名值；clock仅在bind注入时刻函数时提供。
RESERVED = ("kind", "t", "clock", "seq", "monotonic", "thread")

_LOCK = threading.RLock()  # 序号、写入和解绑共用锁。
# **一路事件文件 = 栈上的一层**, 栈顶那层收货(见 `_bind_events`/`_unbind_events`)。
# 为什么是栈而不是"当前那一个": 2026-09-17 自检实踩 —— 起初写的是 `_event_session = 最新 _bind_events 的那个`,
# 于是**内层 _bind_events 会把外层那一路直接关掉**。表现极隐蔽: 外层后半程的事件**一条都没写进去**,
# 而 jsonl 文件仍然存在、仍是非空、也不报任何错(我以为在测"中文不被转义", 实际是在测一个
# 早就被关掉的文件 —— 它当然是空的)。这正是本仓反复治理的那类"静默丢东西"。
# 嵌套是真实存在的: 一个脚本里调另一个脚本的 `main()`(带自己的 `runlog.execute`)就会发生。
_STACK = []
_bind_error = None      # 绑定失败的原因(str)或 None —— **不静默**: 由收尾报出来
_TUI_SOCK = None        # 与 start TUI 通信的本地 TCP 连接（懒初始化）
_TUI_DEAD = False       # 直推通道失败后置 True，避免重复阻塞测试脚本


def _tui_compact_step(step_item):
    if not isinstance(step_item, dict):
        return step_item
    keep = ("operation", "address", "chip", "elapsed", "response_choice", "dar", "error", "position", "stamp")
    out = {k: step_item[k] for k in keep if k in step_item}
    if "decoded" in step_item:
        dec = step_item["decoded"]
        if not isinstance(dec, dict) or len(dec) <= 12:
            out["decoded"] = _tui_prune(dec, 2)
    return out


_TUI_DROP_KEYS = frozenset({
    "rx_chunks", "tx_attempts", "tx_frames", "rx_frames", "frames", "request_frames",
    "transaction", "response", "transport_records", "advertisements", "callbacks",
    "observations", "services", "manufacturer_data", "service_data",
})


def _tui_prune(obj, depth=0):
    if depth >= 7:
        return str(obj)[:120]
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in _TUI_DROP_KEYS:
                continue
            out[k] = _tui_prune(v, depth + 1)
        return out
    if isinstance(obj, (list, tuple)):
        return [_tui_prune(x, depth + 1) for x in obj[:60]]
    return obj


def _tui_compact_result(res):
    if not isinstance(res, dict):
        return res
    keep = ("operation", "address", "chip", "elapsed", "response_choice", "dar", "error", "stopped", "reason", "position", "stamp")
    out = {k: res[k] for k in keep if k in res}
    if "data" in res:
        out["data"] = _tui_prune(res["data"], 0)
    if "decoded" in res and "data" not in res:
        dec = res["decoded"]
        if isinstance(dec, dict) and "values" in dec:
            out["decoded"] = _tui_prune(dec, 1)
        elif not isinstance(dec, dict) or len(dec) <= 16:
            out["decoded"] = _tui_prune(dec, 1)
    if isinstance(res.get("steps"), list):
        out["steps"] = [_tui_compact_step(st) for st in res["steps"][:60]]
    return out


def _tui_feed_send(kind, channel=None, fields=None):
    global _TUI_SOCK, _TUI_DEAD
    if _TUI_DEAD:
        return
    addr = os.environ.get("ARALE_TUI_FEED", "").strip()
    if not addr:
        return
    data = fields or {}
    if kind in ("serial.tx.attempt", "transaction.begin", "transaction.request"):
        return
    if kind == "serial.rx" and data.get("unit") == "chunk":
        return
    if kind == "text" and channel == "A":
        msg = str(data.get("message", ""))
        if msg.startswith("服务证据："):
            return
    payload = {"kind": kind, "channel": channel, "clock": stamp(), "t": round(time.time(), 3)}
    if kind == "application.result":
        payload["name"] = data.get("name")
        payload["result"] = _tui_compact_result(data.get("result"))
    elif kind == "application.observation":
        for k in ("name", "address", "detail", "elapsed", "phase"):
            if k in data:
                payload[k] = data[k]
    elif kind in ("serial.tx", "serial.rx", "serial.rx.frame"):
        for k in ("protocol", "peer", "operation", "n", "hex", "waited", "objects", "service", "port", "transaction_id"):
            if k in data:
                payload[k] = data[k]
    elif kind == "transaction.complete":
        for k in ("protocol", "peer", "objects", "elapsed", "error", "stage", "transaction_id", "service"):
            if k in data:
                payload[k] = data[k]
    elif kind.startswith("ble."):
        for k in ("port", "stage", "generation"):
            if k in data:
                payload[k] = data[k]
        obs = data.get("observation")
        if isinstance(obs, dict):
            payload["observation"] = {k: obs[k] for k in ("event", "elapsed", "mtu", "hex", "size", "error", "address", "local_request") if k in obs}
    else:
        for k, v in data.items():
            if k != "display":
                payload[k] = v
    try:
        raw = (json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=_json_default) + "\n").encode("utf-8")
        if _TUI_SOCK is None:
            host, port_s = addr.rsplit(":", 1)
            sock = socket.create_connection((host, int(port_s)), timeout=0.3)
            sock.settimeout(0.3)
            _TUI_SOCK = sock
        _TUI_SOCK.sendall(raw)
    except Exception:
        _TUI_DEAD = True
        if _TUI_SOCK is not None:
            try:
                _TUI_SOCK.close()
            except Exception:
                pass
            _TUI_SOCK = None


_ORIG_SLEEP = time.sleep
_IN_WAIT = threading.local()
_WAIT_SEQ = 0
_WAIT_LOCK = threading.Lock()


def step(title, detail="", *, status="running", channel="B"):
    return emit("step", channel=channel, title=str(title), detail=str(detail), status=str(status))


def sheet(table, row_id, cells, *, status="ok", detail=None, create=False, preserve_status=False, subtitle=None, channel="B"):
    payload = {
        "table": str(table),
        "row_id": str(row_id),
        "cells": dict(cells or {}),
        "status": str(status),
        "create": bool(create),
        "preserve_status": bool(preserve_status),
    }
    if detail is not None:
        payload["detail"] = _tui_prune(detail, 0)
    if subtitle is not None:
        payload["subtitle"] = str(subtitle)
    return emit("sheet", channel=channel, **payload)


def wait(seconds, label="等待", *, interval=1.0):
    """可观测倒计时等待：向 GUI/TUI 原地推送每秒剩余倒数。"""
    total = float(seconds or 0.0)
    if total <= 0:
        return
    if not os.environ.get("ARALE_TUI_FEED", "").strip():
        _ORIG_SLEEP(total)
        return
    global _WAIT_SEQ
    with _WAIT_LOCK:
        _WAIT_SEQ += 1
        wid = f"w{_WAIT_SEQ}"
    deadline = time.monotonic() + total
    prev_flag = getattr(_IN_WAIT, "active", False)
    _IN_WAIT.active = True
    try:
        _tui_feed_send("wait", "B", {"wait_id": wid, "label": str(label), "total": round(total, 1), "remaining": round(total, 1), "done": False})
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            _ORIG_SLEEP(min(interval, rem))
            rem = max(0.0, deadline - time.monotonic())
            _tui_feed_send("wait", "B", {"wait_id": wid, "label": str(label), "total": round(total, 1), "remaining": round(rem, 1), "done": rem <= 0.05})
        _tui_feed_send("wait", "B", {"wait_id": wid, "label": str(label), "total": round(total, 1), "remaining": 0.0, "done": True})
    finally:
        _IN_WAIT.active = prev_flag


def _gui_sleep_proxy(secs):
    if secs >= 2.0 and not getattr(_IN_WAIT, "active", False) and os.environ.get("ARALE_TUI_FEED", "").strip():
        wait(secs, "等待")
        return
    _ORIG_SLEEP(secs)


if os.environ.get("ARALE_TUI_FEED", "").strip() and time.sleep is _ORIG_SLEEP:
    time.sleep = _gui_sleep_proxy  # GUI 运行下自动为 >=2s 的 sleep 提供实时倒数


def _event_session():
    """栈顶那一路(收货方); 空栈 ⇒ None。"""
    return _STACK[-1] if _STACK else None


class _EventSession:
    """一路事件文件。`_bind_events()` 造它, `_unbind_events()` 关它。"""

    __slots__ = ("path", "fh", "stamp", "seq", "dropped", "full", "fail", "why", "bag", "json_path", "records")

    def __init__(self, path, fh, stamp, json_path=None):
        self.json_path = json_path
        self.records = []
        self.path = path
        self.fh = fh
        self.stamp = stamp      # 注入的时刻函数；None 表示不记 clock 字段。
        self.seq = 0            # 已分配序号；写失败可能留下空号。
        self.dropped = 0        # 因超限/写失败丢掉的条数
        self.full = False       # 撞过 MAX_EVENTS
        self.fail = 0           # 写失败/不可序列化的次数
        self.why = ""           # 最后一次失败的原因(只留第一条, 免得同一个病刷屏)
        self.bag = {}           # 本次跑的贯通存储区; 见 `store()`


def enabled():
    """当前是否接入运行日志或独立事件记录。"""
    return bool(_RUNS or _STACK)


# ---------------- 配对号: 回答"**这一帧 ↔ 这一停读到了什么**" ----------------
# 一次触发窗口里**同时**发生两类事: 后台线程在发**串口帧**, 主线程在等**断点停**。复盘要回答的
# 恰恰是"停住那一刻读到的值, 对应的是哪一帧" —— 而这两件事分属两个包(串口在 meterlib,
# 触发窗口在 swdbg), 且 **swdbg 不许 import meterlib**(边界铁律)。所以配对号不能靠调用方
# 传参穿过去, 只能由本模块提供一个**环境值**: 谁发事件, 谁自动带上当前那一段的号。
#
# ⚠ 三条不许改的:
#   ① **必须是全局的, 不是 `threading.local()`**: 触发流程**故意**把串口动作放在后台线程上
#      (`with_trigger` 的理由是"放主线程会死锁"), 线程局部的话后台那半程一条都盖不上章 ——
#      而"哪一帧"恰恰就在那半程里。
#   ② **号是整数, 名字单独记一条**: 同一个脚本会把同一段跑好几遍(5-2 就是), 拿名字当号
#      分不开"哪一次"; 而光有号又读不出人话, 故 `pair.begin` 一条给号↔名对照。
#      窗口可**嵌套**(外层"哪段/干什么", 内层是机制), 故那条对照还带 `parent` 父号 ——
#      事件盖的是最内层的号, 只留名字的话最有人话的那句会被埋掉。
#   ③ **调用方显式传了 `pair=` 就按它算**(`setdefault`), 环境值只是默认 —— 见 `_write_event`。
_PAIR = []              # 栈: [(号, 名字)]; 可嵌套, 退出还原上一层
_PAIR_N = 0             # 已发过多少个配对号(一轮内单调)


class _Pairing:
    """`pairing()` 的返回物。**不直接用**, 见 `pairing()`。"""

    __slots__ = ("name", "no")

    def __init__(self, name):
        self.name = name
        self.no = None

    def __enter__(self):
        global _PAIR_N
        _PAIR_N += 1
        self.no = _PAIR_N
        # ⚠ **先取父号, 再压栈** —— 反过来取到的就是自己, 于是每条 `pair.begin` 都自称是自己的爹。
        parent = _PAIR[-1][0] if _PAIR else None
        _PAIR.append((self.no, self.name))
        # 号 → 名字的那一条对照。**先发它、再发这一段里别的事件** —— 次序就是"先有这一段"。
        # ⚠ `parent` 不是装饰: 窗口是**套着**开的(`inject_hit` 套 `with_inject`, 外层那个的名字
        #   带着"哪段/干什么"的人话, 内层那个只有机制名)。事件盖的是**最内层**的号, 于是
        #   光看名字, 最有信息量的那句反而丢了(2026-09-18 在 5-2 的真跑日志上量到: 外层窗口
        #   只有 2 条、内层 302 条 —— 信息量多的名字几乎没人用)。带上父号, 读的一侧顺着链往上
        #   就能把名字接全; 不必让任何调用方知道自己在不在别人的窗口里。
        emit("pair.begin", pair=self.no, name=self.name, parent=parent, channel='A')
        return self

    def __exit__(self, *exc):
        # ⚠ 只弹自己那一层: 里面若还开过别的配对, 它自己已收干净(栈式, 与 `_bind_events`/`_unbind_events` 同律)。
        if _PAIR and _PAIR[-1][0] == self.no:
            _PAIR.pop()
        else:                                   # 有人乱序退栈 —— 按号找出来摘掉, 不留脏层
            for i in range(len(_PAIR) - 1, -1, -1):
                if _PAIR[i][0] == self.no:
                    del _PAIR[i]
                    break
        return False


def pairing(name):
    """上下文: **这一段里发的所有事件盖同一个配对号**。用法 ——

        with runlog.pairing("断[C] TaskRate.c:85"):
            ...    # 期间 serial.tx/rx、halt、bp.hit、inject 全带 `pair=7`

    开在**触发窗口**里(由 `breakpoint` 自己开, 不劳测试脚本) —— 窗口的边界正是"这一帧为的
    是哪一停"这句话的边界。名字写**人认得出的那一件**(断点位置 + 干什么), 因为它是给
    读日志的人用的; 机器只认那个号。
    """
    return _Pairing(name)


def _write_event(kind, **fields):
    """同步写入一条事件并flush；写入故障计数，未绑定时直接返回。"""
    with _LOCK:
        s = _event_session()
        if s is None:
            return
        if s.full:
            s.dropped += 1
            return
        try:
            d = dict(fields)
            if _PAIR:
                d.setdefault("pair", _PAIR[-1][0])
            d.update(kind=kind, t=round(time.time(), 3), seq=s.seq + 1,
                     monotonic=time.monotonic(), thread=threading.current_thread().name)
            if s.stamp is not None:
                d["clock"] = s.stamp()
            else:
                d.pop("clock", None)
            line = json.dumps(d, ensure_ascii=False, separators=(",", ":")) + "\n"
        except Exception as exc:
            _event_failure(s, "字段不可序列化: %s" % exc)
            return
        # 序号在尝试写入前占用；flush失败后同一行可能已经存在，后续不得复用它的号。
        s.seq += 1
        if s.seq >= MAX_EVENTS:
            s.full = True
        try:
            if s.json_path is not None:
                s.records.append(json.loads(line))
            if s.fh is not None:
                s.fh.write(line)
                s.fh.flush()                    # 每条事件即时落盘。
        except Exception as exc:
            _event_failure(s, "写失败: %s" % exc)
            return


def _event_failure(s, why):
    """记一次写失败。**同一个病只留第一条原因** —— 刷屏会把真问题淹掉(本仓治过的那类)。"""
    s.fail += 1
    s.dropped += 1
    if not s.why:
        s.why = why


def _bind_events(path, stamp=None, *, json_path=None):
    """独占新建事件文件 `path` → 句柄，压入栈顶；文件已存在或开不成时返回None并记录原因。

    `stamp` 是注入的时刻函数(→ `"[HH:MM:SS.mmm]"`), 由宿主给 —— 实际调用方是
    `runlog.execute()` 注入 `stamp`。不给则这一路不记 `clock`。

    ⚠ **不关已有的那一路** —— 新开的一层只是压在上面(栈的语义, 见 `_STACK` 那段)。
    内层退出(或忘了解绑)之后, 外层那一路照旧收货。**别改回"关掉上一个"**: 那会让嵌套时
    外层后半程的事件静默消失, 而文件还在、也不报错。
    """
    global _bind_error
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path or json_path)), exist_ok=True)
        # 与 .log 同一套: utf-8 + errors=replace。**不要**加 `newline=""` —— 那在 Windows 上
        # 会写出裸 `\n`, 而本仓的读侧一律 `splitlines()`, 两种都读得动, 没必要特意。
        fh = open(path, "x", encoding="utf-8", errors="replace") if path is not None else None
    except Exception as exc:
        _bind_error = "打不开 %s: %s" % (path, exc)
        return None
    s = _EventSession(path, fh, stamp, json_path=json_path)
    with _LOCK:
        _STACK.append(s)
        _bind_error = None
    return s


def _unbind_events(token=None):
    """关掉 `token` 指的那一路 → `(丢了几条, 为什么)`; 0 与 None 表示这一路干净。

    `token` 是 `_bind_events` 返回的句柄: **只关那一层**, 不管它是不是栈顶 —— 找不着(已关过 /
    是别人的句柄)⇒ 什么都不做, 返回 `(0, None)`。给 `None` = 关栈顶(收尾兜底用, 见
    `_RunLog.__exit__`: 那时只认"最上面这一层是我的")。
    """
    with _LOCK:
        if token is None:
            s = _event_session()
            if s is None:
                return 0, None
            _STACK.pop()
            return _close_events(s)
        for i in range(len(_STACK) - 1, -1, -1):
            if _STACK[i] is token:
                del _STACK[i]
                return _close_events(token)
    return 0, None


def store():
    """栈顶那一路的**贯通存储区** —— 一块普通 `dict`, 活到这一路 `_unbind_events` 为止; 没绑定 ⇒ `None`。

    它是给"**采集期间随手记下、收尾才汇总**"的那种数据准备的: 记的人与读的人隔了几百行,
    中间又不该借账本(`Judge.records`)传 —— 借了的话, 那些留痕会被 `judge.decide` 照单收进
    结论(它只看 `ok is False`, 不看 `crit`), 于是"一条留痕"能决定整轮成败。

    ⚠ **本模块不看里面装什么**: 不设键、不定形、不读、不判 —— 它就是一只能跨整段脚本的箱子。
      谁往里放判定语义, 谁就把"轻量留痕"又变成了第二套判据; 那正是 `Judge` 该干的活。
    """
    s = _event_session()
    return None if s is None else s.bag


def _close_events(s):
    """关一路并回报 `(丢了几条, 为什么)`。"""
    try:
        if s.json_path is not None:
            _write_json(s.records, s.json_path)
        if s.fh is not None:
            s.fh.close()
    except Exception as exc:
        s.dropped += 1
        if not s.why:
            s.why = "关闭失败: %s" % exc
    if s.full and not s.why:
        s.why = "撞上上限 %d 条, 后面的没写" % MAX_EVENTS
    return s.dropped, (s.why or None)


def _why_events_unbound():
    """上一次 `_bind_events` 为什么没绑上(`None` = 绑上了 / 还没绑过)。

    为什么要有这个出口: 绑不上意味着**整份 jsonl 是空的**, 那与"这次跑真的什么都没发生"
    在文件层面长得一模一样 —— 不报出来就是一个静默的空证据。由 `_RunLog.__exit__` 收尾打 `!!`。
    """
    return _bind_error


_ACTIVE_RUN = contextvars.ContextVar("common_runlog_active", default=None)
_RUNS = []  # 与事件栈一致，后台收发线程也使用本次运行的路由。
DEFAULT_CHANNELS = {
    "A": {"console": False, "text_log": True},
    "B": {"console": True, "text_log": False},
}


def _base_dir():
    """仓根 = 含 src/ 的那一级(= 帧收发基础). 不依赖调用方 cwd.

    ⚠ 2026-09-10 迁 src/ 时这里踩过一次: 原实现是"本模块上两级", 迁库前成立(帧收发基础/meterlib/),
    迁后变成 src/(src/meterlib/) → 日志就分叉到 src/log/ 去了, 与历史日志所在的 帧收发基础/log/ 分裂。
    改为向上找含 src/ 的目录, 与全仓其余脚本的路径引导同一判据 ——
    这条判据正是 meterlib/ → common/ 搬迁**不用再改这里**的原因(同深度, 同样爬到 帧收发基础/)。"""
    p = os.path.dirname(os.path.abspath(__file__))
    while not os.path.isdir(os.path.join(p, "src")) and os.path.dirname(p) != p:
        p = os.path.dirname(p)
    return p


def _log_files_disabled():
    return str(os.environ.get("RUNLOG_NO_FILE", "")).strip().lower() in ("1", "true", "yes", "on")


def default_logdir():
    """日志夹 —— `log/<名>_<时刻>.log` 与同名的 `.jsonl` 都落这里。

    ⚠ **全仓唯一定义处**: 写日志的、扫日志的、读台账的一律经这里取, 不许各自再写一遍
    `os.path.join(_base_dir(), "log")`。那种写法 2026-09-20 之前散在三处(写/扫/命令行默认),
    谁改一处另外两处不响, 而表现是"日志分叉到了另一个夹子"、没有东西会红。
    """
    return os.path.join(_base_dir(), "log")


# ===================== 行级墙钟前缀(2026-09-17 加) =====================
#
# **为什么要有**: `log/` 下 172 份历史日志**一行时间都没有** —— 只有文件头的
# `==== RUN <名> @ <时间>` 与文件尾的"耗时 Ns"。于是"调试器几点停的""某一帧等应答等了多久"
# 这类问题在日志里**不可回答**(2026-09-17 复盘 `5_2_overload` 那次失败时实踩: 满篇 `RX(0)`,
# 却说不清它是几点开始的)。
#
# ⚠ **这是日志格式的改动, 不是"多打一行"**: 全仓凡"按行首读日志正文"的代码都会**静默失效**
#   (实测 `scripts/_backfill.py` 有 6 处; 它会因此把每一份新日志都当成"读不到真串口凭据"**拒收**)。
#   所以**读方一律走本模块的 `strip_ts()`**, 不许各自写正则 —— 与"指纹判定与报告 §0 必须由同一份
#   代码算"是同一条纪律: 写出来的格式与读回来的格式, 由**同一个名字**保证一致。
#
# **只加进日志文件, 控制台不加**: 屏幕上的排版是给人当场看的(缩进/对齐是排过的), 加前缀会挤掉它。
# 要连控制台一起加: 把 `STAMP_CONSOLE` 改成 True。
STAMP_CONSOLE = False
# 毫秒 —— 调试链一次往返常在毫秒量级, 到秒不够用。
TS_PREFIX = re.compile(r"^\[(\d{2}:\d{2}:\d{2}\.\d{3})\] ")


def stamp(t=None):
    """一个时刻的**内容**: `[HH:MM:SS.mmm]`(**不带**尾随空格)。

    ⚠ 时刻的**字面量只在这里出现一次** —— 两个用处共用它:
      · 日志行首前缀 = 本串 + 一个空格(见 `_stamp`);
      · 内部事件后端写进 jsonl 的 `clock` 字段 = 本串**原样**(那一路由 `runlog.execute()`
        在开场时注入, 见 `_RunLog.__enter__` 里的 `_bind_events(..., stamp=stamp)`)。
    于是两个文件里是**同一个字符串**: 在 jsonl 里看到 `18:30:42.090`, 去 `.log` 里搜同一串能对上。
    分开各写一份 `%02d:%02d:%02d` 的话, 两边会**各改各的**而没有任何东西会红 ——
    这正是本仓"报告 §0 的指纹与探测前核对的指纹必须是同一份代码算的"那条纪律的同一形状。
    """
    t = t or datetime.datetime.now()
    return "[%02d:%02d:%02d.%03d]" % (t.hour, t.minute, t.second, t.microsecond // 1000)


def _stamp(t=None):
    """一个时刻的前缀串(带尾随空格)。**同一次 write 里的多行共用它** —— 不为同一句话的每行各取一次钟。"""
    return stamp(t) + " "


def strip_ts(line):
    """剥掉行首的墙钟前缀 → `(时刻字符串 或 None, 剩下的原文)`。

    读日志的地方**一律**经这里, 不要各自写正则 —— 理由见上面那段 ⚠。
    2026-09-17 之前跑的日志没有前缀 ⇒ 返回 `(None, 原样)`, 新旧日志用同一套读法都读得出来。
    ⚠ 它对**物理行**用(前缀在最行首), 剥完剩下的缩进还在 ⇒ 调用方该 `.strip()` 就自己 strip。
    """
    m = TS_PREFIX.match(line)
    if m is None:
        return None, line
    return m.group(1), line[m.end():]


def _render(*values, sep=" ", end="\n", flush=True, stream=None):
    target = sys.stderr if stream == "stderr" else stream
    print(*values, sep=sep, end=end, flush=flush,
          file=target if target is not None else sys.stdout)


def _render_display(display, *, stream=None):
    kind = display.get("kind")
    if kind == "text":
        _render(display.get("message", ""), end=display.get("end", "\n"),
                flush=display.get("flush", True), stream=stream)
    elif kind == "frame":
        _render(frame_line(
            display["direction"], display["frame"],
            proto=display.get("protocol", ""), peer=display.get("peer", ""),
            what=display.get("what", "")), stream=stream)
    elif kind == "observation":
        _render(observation_line(
            display.get("name", "读取"), channel=display.get("channel"),
            phase=display.get("phase"), address=display.get("address"),
            detail=display.get("detail", ""), elapsed=display.get("elapsed")), stream=stream)
    elif kind == "debug":
        message = display["message"]
        if display.get("indent_lines"):
            message = message.replace("\n", "\n   " + debug_line(display["source"], "   "))
        _render("   " + debug_line(display["source"], message), stream=stream)
    elif kind == "operation":
        _render(result_line(display["name"], display["detail"],
                display.get("ok", True), proto=display.get("protocol", "")), stream=stream)
    else:
        raise ValueError("未知日志展示类型: %s" % kind)


def emit(kind, *values, channel, **fields):
    """统一记录并发送日志；调用处必须明确指定 channel='A' 或 'B'。

    A 默认只进文本日志，B 默认只进控制台；两类均进日志 JSON 和 JSONL。
    execute(channels=...) 决定各类文字的去向，event_json/event_jsonl 控制结构化文件。
    text 接受 message 或文字位置参数，以及 sep/end/flush/stream。
    result 接受 data，立即更新完整结果JSON；path 默认使用 execute 的 result_path。
    report 接受 text，立即写入文本报告；path 默认使用 execute 的 report_path。
    两类文件写入返回绝对路径，结构化日志记录该路径。
    """
    display = fields.pop("display", None)
    stream = fields.pop("stream", None)
    if kind == "text":
        fields["message"] = fields.pop("sep", " ").join(
            str(value) for value in (values or (fields.get("message", ""),)))
        display = dict(kind="text", message=fields["message"],
                       end=fields.pop("end", "\n"), flush=fields.pop("flush", True))
    elif kind == "debug":
        display = dict(kind="debug", source=fields["source"], message=fields["message"],
                       indent_lines=fields.pop("indent_lines", False))
    elif kind == "operation":
        quiet = fields.pop("quiet", False)
        frame = fields.pop("frame", None)
        fields["protocol"] = proto_of(frame)
        display = None if quiet else dict(kind="operation", **fields)
    rendered = None
    if display is not None:
        buffer = io.StringIO()
        _render_display(display, stream=buffer)
        rendered = buffer.getvalue()
    with _LOCK:
        target = None
        if kind == "result":
            data = fields.pop("data")
            path = fields.pop("path", None)
            active = _ACTIVE_RUN.get()
            if _log_files_disabled() or (active is not None and active.no_file):
                target = "(未落盘)"
            else:
                if path is None and active is not None:
                    path = active.result_path
                if not path:
                    raise ValueError("结果JSON需要path或在execute中启用result_json")
                target = _write_json(data, path, default=fields.pop("default", None))
            fields["path"] = target
        elif kind == "report":
            text = fields.pop("text")
            path = fields.pop("path", None)
            active = _ACTIVE_RUN.get()
            if _log_files_disabled() or (active is not None and active.no_file):
                target = "(未落盘)"
            else:
                if path is None and active is not None:
                    path = active.report_path
                target = _write_text(text, path, encoding=fields.get("encoding", "utf-8"))
            fields["path"] = target
        _write_event(kind, channel=channel, **fields,
                     **({"rendered": rendered} if rendered is not None else {}))
        _tui_feed_send(kind, channel=channel, fields=fields)
        if rendered is not None:
            active = _RUNS[-1] if _RUNS else None
            if active is not None:
                active._output(channel, rendered, stream=stream,
                               flush=display.get("flush", True))
            else:
                # 无运行上下文时维持命令行工具的直接输出。
                _render(rendered, end="", stream=stream)
        return target



class _LineWriter:
    """stdout、stderr共用的行缓冲与写锁；完整行即时落盘。"""

    def __init__(self, file, *, echo=True, on_line=None):
        self.file = file
        self.echo = echo
        self.on_line = on_line
        self.lock = threading.RLock()
        self.pending = {}  # (线程对象, 输出流id) -> (输出流, 半行文本)。

    def _line(self, console, line):
        if self.on_line is not None:
            self.on_line(console, line)
            return
        stamped = (_stamp() + line) if line.strip("\r\n") else line
        self.file.write(stamped)
        self.file.flush()
        if self.echo:
            console.write(stamped if STAMP_CONSOLE else line)
            console.flush()

    def write(self, console, text, *, stream=None):
        if not isinstance(text, str):
            raise TypeError("日志write只接受字符串")
        key = (threading.current_thread(), id(console) if stream is None else stream)
        with self.lock:
            rest = self.pending.pop(key, (console, ""))[1] + text
            lines = rest.split("\n")
            for line in lines[:-1]:
                self._line(console, line + "\n")
            if lines[-1]:
                self.pending[key] = (console, lines[-1])
        return len(text)

    def flush(self, console=None, *, stream=None):
        # 显式flush和运行收尾提交半行，并补换行，避免后续线程接在它后面。
        with self.lock:
            for key, (target, text) in list(self.pending.items()):
                selected = key[1] == stream if stream is not None else console is None or target is console
                if selected:
                    self._line(target, text + "\n")
                    del self.pending[key]
            self.file.flush()
            if console is not None:
                console.flush()


class _Tee:
    """行输出代理；两个标准流共用同一个_LineWriter。"""

    def __init__(self, console, file, writer=None):
        self.console, self.file = console, file
        self._writer = writer if writer is not None else _LineWriter(file)

    def write(self, s):
        return self._writer.write(self.console, s, stream=id(self))

    def flush(self):
        self._writer.flush(self.console, stream=id(self))

    # ---- 流的形态转发给 console(2026-09-18) ----
    # 为什么必须有: 本类被装成 `sys.stdout`, 而 `ensure_utf8_stdout()` 是**照着
    # `sys.stdout` 的形态**决定怎么切 UTF-8 的 —— 它认三种: 已经utf-8 / 有 `reconfigure` / 有 `buffer`。
    # 本类原先三样都不露, 于是那个函数**静默什么都不做**(它的契约就是"失败不抛"), 底下真流
    # 还是 Windows 中文台的 cp936 → 一打出 `↔` 这类字符就 `UnicodeEncodeError` 把报表打断。
    # 转发这几个属性, 是"既然当 stdout 用, 就得答得上 stdout 该答的话"。
    # ⚠ 只转发**形态**, 不转发 write/flush —— 那两路是本类自己的语义。
    @property
    def encoding(self):
        return getattr(self.console, "encoding", "utf-8")

    @property
    def errors(self):
        return getattr(self.console, "errors", "replace")

    @property
    def buffer(self):
        return getattr(self.console, "buffer", None)

    def reconfigure(self, **kw):
        return self.console.reconfigure(**kw)

    def isatty(self):
        return bool(getattr(self.console, "isatty", lambda: False)())

    def fileno(self):
        return self.console.fileno()

    def writable(self):
        return True


class _RunLog:
    """日志上下文：进入时建文件并接管输出，退出时恢复输出并写尾。"""

    def __init__(self, name, logdir=None, *, channels=None,
                 event_json=True, event_jsonl=True, result_json=False, result_path=None,
                 report_path=None):
        self.name = name
        self.no_file = _log_files_disabled()
        self.logdir = logdir or default_logdir()
        self.channels = {name: dict(route) for name, route in DEFAULT_CHANNELS.items()}
        for name, route in (channels or {}).items():
            self.channels[name].update(route)
        if self.no_file:
            for route in self.channels.values():
                route["text_log"] = False
        self.text_log_enabled = False if self.no_file else any(route["text_log"] for route in self.channels.values())
        self.event_json_enabled = False if self.no_file else bool(event_json)
        self.event_jsonl_enabled = False if self.no_file else bool(event_jsonl)
        self.report_path = report_path
        self.result_path = os.fspath(result_path) if result_path is not None else None
        if result_json and self.result_path is None:
            self.result_path = ""
        if self.result_path is not None and self.result_path != "":
            self.result_path = os.path.abspath(self.result_path)
        self.path = None
        self.event_path = None
        self.event_json_path = None
        self._ev = None
        self._real = None
        self._real_err = None
        self._t0 = 0.0
        self._writer = None
        self._writers = {}
        self._active_token = None

    def _output(self, channel, text, *, stream=None, flush=True):
        target = self._console_err if stream == "stderr" else (stream or self._console)
        # 传入原有标准流代理时直接取其控制台，避免重复记录。
        while isinstance(target, _Tee):
            target = target.console
        self._writers[channel].write(target, text)
        if flush:
            self._writers[channel].flush(target)

    def _capture(self, console, line):
        emit("text", message=line[:-1], channel="A",
             stream="stderr" if console is self._console_err else None)

    def __fspath__(self):
        if self.path is None:
            raise TypeError("runlog路径在上下文进入后可用")
        return self.path

    def __str__(self):
        return os.fspath(self)

    def __format__(self, spec):
        return format(str(self), spec)

    def __enter__(self):
        if self.no_file:
            self._file = None
            self.path = "(未落盘)"
            self.event_path = None
            self.event_json_path = None
            self.result_path = None
        else:
            os.makedirs(self.logdir, exist_ok=True)
            now = datetime.datetime.now()
            while True:
                stem = os.path.join(self.logdir, "%s_%s_%s" % (
                    self.name, now.strftime("%Y%m%d_%H%M%S_%f"), uuid.uuid4().hex[:8]))
                self.path = stem + ".log"
                if any(os.path.exists(stem + suffix) for suffix, enabled in (
                        (".log", self.text_log_enabled), (".jsonl", self.event_jsonl_enabled),
                        (".log.json", self.event_json_enabled)) if enabled):
                    continue
                try:
                    self._file = (open(self.path, "x", encoding="utf-8", errors="replace")
                                  if self.text_log_enabled else None)
                    break
                except FileExistsError:
                    continue
            if self._file is not None:
                self._file.write("==== RUN %s @ %s | PID %d ====\n"
                                 % (self.name, now.strftime("%Y-%m-%d %H:%M:%S"), os.getpid()))
                self._file.flush()
            self.event_path = os.path.splitext(self.path)[0] + ".jsonl"
            self.event_json_path = os.path.splitext(self.path)[0] + ".log.json"
            if self.event_json_enabled or self.event_jsonl_enabled:
                self._ev = _bind_events(
                    self.event_path if self.event_jsonl_enabled else None, stamp=stamp,
                    json_path=self.event_json_path if self.event_json_enabled else None)
            if self.result_path == "":
                self.result_path = os.path.splitext(self.path)[0] + ".json"
        self._active_token = _ACTIVE_RUN.set(self)
        ensure_utf8_stdout()
        self._real, self._real_err = sys.stdout, sys.stderr
        self._console, self._console_err = self._real, self._real_err
        while isinstance(self._console, _Tee):
            self._console = self._console.console
        while isinstance(self._console_err, _Tee):
            self._console_err = self._console_err.console
        for name, route in self.channels.items():
            self._writers[name] = _LineWriter(
                self._file if route["text_log"] else _NullWriter(None), echo=route["console"])
            self._writers[name].lock = _LOCK
        self._writer = _LineWriter(_NullWriter(None), on_line=self._capture)
        _RUNS.append(self)
        sys.stdout = _Tee(self._console, None, self._writer)
        sys.stderr = _Tee(self._console_err, None, self._writer)
        self._t0 = time.monotonic()
        _tui_feed_send("run.start", channel="B", fields={"name": self.name, "log_path": self.path, "no_file": self.no_file})
        return self.path

    def __exit__(self, exc_type, exc, tb):
        sys.stdout = self._real                     # 先恢复屏幕(两个流都恢复, 再写尾巴)
        sys.stderr = self._real_err
        try:
            if self._writer is not None:
                self._writer.flush()
            if exc is not None:
                emit("exception", channel="A", error=type(exc).__name__,
                     message=str(exc), display=dict(kind="text", message="!! 异常:\n" +
                         "".join(traceback.format_exception(exc_type, exc, tb))))
            for writer in self._writers.values():
                writer.flush()
            # ---- 事件流收尾: **丢了东西必须说出来**(2026-09-17) ----
            # 不报的话, "jsonl 里没有这条事件"与"这件事没发生"就分不开 —— 那正是本仓反复治理的
            # 那类静默。"绑不上"也一样要报: 绑不上 ⇒ 整份 jsonl 是空的, 而空文件与"这次真没发生
            # 什么"在数据上长得一模一样。
            # ⚠ **两条都直写 `self._file`**, 不是 `print`: 此刻 stdout / stderr 都已经换回真屏幕了
            #   (上面那两行 restore), 那时 print 出来的东西**进不了日志**。这与 `==== RUN`/`==== END`
            #   两行直写文件是同一个理由。
            # ⚠ `unbind` 只在**真绑上过**时才调: `unbind(None)` 的语义是"关栈顶", 而我们没绑上时
            #   栈顶是**外层那次跑**的那一层(嵌套跑真实存在, 见本模块的 `_STACK`) —— 调了就把
            #   外层的文件关了, 而外层后半程的事件会**静默消失**。
            but_why = _why_events_unbound()
            if (self.event_jsonl_enabled or self.event_json_enabled) and self._ev is None:
                message = "!! 事件流未绑定: %s\n" % (but_why or "原因不明")
                if self._file is not None:
                    self._file.write(message)
                self._real_err.write(message)
            else:
                n_drop, why = _unbind_events(self._ev) if self._ev is not None else (0, None)
                if n_drop:
                    message = "!! 事件流丢了 %d 条: %s\n" % (n_drop, why or "原因不明")
                    if self._file is not None:
                        self._file.write(message)
                    self._real_err.write(message)
            if self._file is not None:
                self._file.write("==== END %s | 耗时 %.1fs%s ====\n"
                                 % (self.name, time.monotonic() - self._t0,
                                    " | 异常: %s" % type(exc).__name__ if exc else ""))
            _tui_feed_send("run.end", channel="B", fields={
                "name": self.name,
                "elapsed": round(time.monotonic() - self._t0, 3),
                "error": type(exc).__name__ if exc else None,
                "message": str(exc) if exc else None,
            })
        finally:
            if self._ev is not None:
                _unbind_events(self._ev)
            if self in _RUNS:
                _RUNS.remove(self)
            if self._active_token is not None:
                _ACTIVE_RUN.reset(self._active_token)
            if self._file is not None:
                self._file.close()
        return False                                 # 异常照常向上抛


class _NullWriter:
    def __init__(self, console):
        self.console = console

    def write(self, text):
        return len(text)

    def flush(self):
        return None


def _json_default(value):
    if isinstance(value, bytes):
        return {"hex": value.hex().upper()}
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, BaseException):
        return {"error": type(value).__name__, "message": str(value)}
    raise TypeError("无法写入JSON的类型: %s" % type(value).__name__)


def _write_json(data, path, *, default=None):
    target = os.path.abspath(os.fspath(path))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    temporary = target + ".tmp"
    with open(temporary, "w", encoding="utf-8") as output:
        json.dump(data, output, ensure_ascii=False, indent=2,
                  default=default or _json_default)
    os.replace(temporary, target)
    return target


def execute(name, main=None, logdir=None, *, channels=None,
            event_json=True, event_jsonl=True, result_json=False, result_path=None,
            report_path=None):
    """统一配置一次运行的日志，main(context) 执行原有测试流程。

    channels={'A': {'console': False, 'text_log': True},
              'B': {'console': True, 'text_log': False}} 为默认路由。
    event_json/event_jsonl 控制两类日志的 .log.json/.jsonl，默认均生成。
    result_json 控制独立的测试结果 .json；不传 main 时可用于 with。
    result_path/report_path 设置 emit('result'/'report') 的默认文件路径。
    """
    context = _RunLog(name, logdir=logdir, channels=channels,
                      event_json=event_json, event_jsonl=event_jsonl,
                      result_json=result_json, result_path=result_path, report_path=report_path)
    if main is None:
        return context
    with context:
        result = main(context)
        if result_json and result is not None:
            emit("result", data=result, channel="B")
        return result


def _write_text(text, path, *, encoding="utf-8"):
    """emit 内部使用的文本报告写入。"""
    target = os.path.abspath(os.fspath(path))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "w", encoding=encoding) as output:
        output.write(text)
    return target




def keep_breakpoint(rec):
    """保存本轮断点原始记录并返回它；未绑定时打印提示。"""
    bag = store()
    if bag is None:
        emit('text', "   !! 断点留痕没处可放(本次跑那一层没绑上) ⇒ 这一条只在上面那行日志里", channel='A')
        return rec
    bag.setdefault("bp", []).append(rec)  # 原始留痕只进运行存储区。
    return rec


def kept_breakpoints():
    """返回本轮断点原始记录的列表副本；未绑定时返回空列表。"""
    return list((store() or {}).get("bp") or [])


# ============================ 读侧(2026-09-11 加) ============================
# ⚠ 行首墙钟前缀的**格式**不在这一组里 —— 它由上面那段(`TS_PREFIX` / `strip_ts`)定, 因为写侧
#   `_Tee` 也要用它; 本组只管"头部/尾部/标记"这些**每行内容**的字面量。
# 头部/尾部/标记的**字面量只在这里出现一次** —— 写侧 `_RunLog.__enter__/__exit__` 用同一组常量,
# 于是"写出来的格式"与"读回来的格式"由**同一个名字**保证一致, 不会各改各的(那是本仓
# "指纹判定与报告 §0 必须由同一份代码算"那条纪律的同一形状)。
TAG_RUN = "==== RUN "
TAG_END = "==== END "
MARK_ALERT = "!!"                 # 本仓"出了事/没做成/要人看一眼"的统一前缀
# ⚠ 下面两条的**字形**由 `debug_line` 出(2026-09-18 并: 原先这里手写 `"[gdb] !!"`,
#   而 `breakpoint._warn` 又手写了一遍 `"[gdb] !! "` —— 来源写死成 gdb, 且同一件事两个落笔处)。
MARK_DEGRADED = debug_line(DEBUG_GDB, "!! ")   # breakpoint.Session._warn 的**降级**出口前缀
MARK_NOTE = debug_line(DEBUG_GDB, "注 ")       # 同上函数的**提醒**出口(做成了 ⇒ 不算降级)
MARK_LEDGER_DEGRADED = "[降级]"   # common/judge.py 汇总里的降级行(账本侧对同一件事的复述)
MARK_SATISFIED = "[满足]"
MARK_FAILED = "[失败]"
MARK_UNPROVEN = "[未证]"
MARK_TOTAL = "── 总: "
MARK_NO_TOTAL = "── 本次不构成总结论"


def proof_level(serial):
    """返回带设备探活证据的凭据等级；证据不足返回 None。"""
    return "强" if real_run_of(serial) is True else None


def quarantine(path, why=""):
    """把一份**没拿到实测凭据**的记录挪出 `log/` 根 → `log/未实测/`(与同名 `.jsonl` 一起挪)。

    为什么要挪而不是删: `log/<名>_<时刻>.log` 这个名字空间**只装表应答过的跑次** ——
    名字本身就是判据, 那样"这份记录是不是实测"不必靠读内容、也不必靠谁记得。挪走之后再往里写
    一份"为什么没算实测"的一行, 让这份记录还能当诊断材料用, 但它不在实测的名字空间里了。

    返回挪过去之后的 `.log` 路径(挪不动就返回原路径, 并**如实说明**, 不静默)。
    """
    src = os.path.abspath(path)
    d = os.path.dirname(src)
    dest = os.path.join(d, "未实测")
    try:
        os.makedirs(dest, exist_ok=True)
        moved = src
        for ext in (".log", ".jsonl"):
            base = os.path.splitext(src)[0] + ext
            if os.path.exists(base):
                tgt = os.path.join(dest, os.path.basename(base))
                os.replace(base, tgt)
                if ext == ".log":
                    moved = tgt
        with open(moved, "a", encoding="utf-8", errors="replace") as fh:
            fh.write("!! 这一份不是实测记录(已挪出 `log/` 根): %s\n" % (why or "没读到实测凭据"))
        return moved
    except Exception as exc:                      # 挪不动也不许装成挪动了
        return "%s(没挪成: %s)" % (src, exc)


def real_run_of(serial):
    """有成功探活证据返回 True；明确探活失败返回 False；缺凭据返回 None。"""
    if serial is None:
        return None
    if "| 探活: " not in serial:
        return None
    return "真串口" in serial and "探活: 应了" in serial


def scan(path):
    """读取一份运行日志中的事实；只读文件，不产生测试判定。

    返回 dict:
      path/name/n_lines/bytes
      complete     : 有 `==== END` 吗(= 收尾那段代码跑到了)
      crashed      : 有 `!! 异常:` 块 或 END 上带 `| 异常: ` 吗(**与 complete 是两回事**)
      exception    : 异常类型名(str) 或 None
      duration_s   : END 上的**耗时**秒(float) 或 None
      alerts       : [{"line_no": int, "text": str, "ts": str|None}] —— 全部含 `!!` 的行
      degradations : 上面的子集, 只留 `MARK_DEGRADED`(`[调试] [gdb] !! `)开头的(= 本轮调试会话降级)
                     `ts` = 该行的墙钟 `HH:MM:SS.mmm`; 2026-09-17 之前跑的日志没有前缀 ⇒ None
                     (**不补默认值** —— 抠不到就是"这份日志没记过时刻")
      status       : "通过"/"失败"/"未定论"/"不构成总结论" 或 None(**抠不到就是 None, 不补默认**)
      counts       : {"满足": n, "失败": n, "未证": n}
      exit_code    : 日志里自报的退出码(int) 或 None
      serial       : `application.execution._serial_note` 那行的原文(真串口报口名; 替身自报"不是一次实测记录") 或 None
      real_run     : 由 serial 中的实际探活证据得出的 True、False 或 None。
    """
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        lines = fh.read().splitlines()

    out = {"path": os.path.abspath(path), "name": None, "n_lines": len(lines),
           "bytes": os.path.getsize(path),
           "complete": False, "crashed": False, "exception": None, "duration_s": None,
           "alerts": [], "degradations": [],
           "status": None, "counts": {MARK_SATISFIED[1:-1]: 0, MARK_FAILED[1:-1]: 0,
                                      MARK_UNPROVEN[1:-1]: 0},
           "exit_code": None,
           "serial": None, "real_run": None}

    for i, ln in enumerate(lines, 1):
        # 先剥行首的墙钟前缀(2026-09-17 起日志正文带它), 再 strip 缩进 —— **次序不能反**:
        # 前缀在整个物理行的最行首, 而正文行本身是缩进过的(`   [满足] …`);
        # 先 strip 会把缩进与前缀一起处理得看不出先后, 容易写成一个"有时候对"的判据。
        ts, _rest = strip_ts(ln)
        s = _rest.strip()
        if s.startswith(TAG_RUN):
            # `==== RUN <name> @ <时间> | PID <n> ====`
            rest = s[len(TAG_RUN):]
            out["name"] = rest.split(" @ ", 1)[0].strip() or None
        elif s.startswith(TAG_END):
            out["complete"] = True
            # 耗时是 END 行上的固定字段(`==== END <name> | 耗时 X.Xs[ | 异常: T] ====`)。
            # 抠不到留 None —— 它由写侧保证格式, 这里替它补 0 就是把"没读到"变成"很快"。
            _m = re.search(r"耗时\s+([0-9.]+)s", s)
            if _m:
                out["duration_s"] = float(_m.group(1))
            if "| 异常: " in s:
                out["crashed"] = True
                out["exception"] = s.rsplit("| 异常: ", 1)[1].strip().rstrip("=").strip() or None
        if s.startswith("串口: "):
            out["serial"] = s[len("串口: "):].strip()
        out["real_run"] = real_run_of(out["serial"])
        if MARK_ALERT in ln:
            rec = {"line_no": i, "text": s, "ts": ts}
            out["alerts"].append(rec)
            if s.startswith(MARK_DEGRADED):
                out["degradations"].append(rec)
        # 账本侧的降级行(`judge.render` 打的 `[降级] …`) —— 与上面那档**同一件事的第二个出处**。
        # 为什么要收两处: `[gdb] !!` 是**会话当场**喊的, `[降级]` 是**收尾算账时**复述的;
        # 同一轮里两条都该在。只认一处的话, 一旦哪天 `_warn` 改了前缀、或会话没喊而账本喊了,
        # 盘点就会**静默漏掉一整类降级**(本模块存在的全部理由就是防这个)。
        # ⚠ `[降级]` 那几行**不含** `!!`(它们是账本行, 不是告警), 所以这里在 `if` **外面**判。
        if s.startswith(MARK_LEDGER_DEGRADED):
            out["degradations"].append({"line_no": i, "text": s, "ts": ts})
            out["alerts"].append({"line_no": i, "text": s, "ts": ts})
        if s.startswith("!! 异常"):            # __exit__ 补的错误尾(异常类型下一行才给)
            out["crashed"] = True
        if out["exception"] is None and s.startswith("!! 异常") and i < len(lines):
            _t = re.match(r"^([A-Za-z_][A-Za-z0-9_.]*):", lines[i].strip())
            if _t:
                out["exception"] = _t.group(1)
        for mk in (MARK_SATISFIED, MARK_FAILED, MARK_UNPROVEN):
            if s.startswith(mk):
                out["counts"][mk[1:-1]] += 1
        if MARK_NO_TOTAL in s:
            out["status"] = "不构成总结论"
        elif MARK_TOTAL in s:
            # `── 总: 失败(判据: 满足 6/8; …)` —— 取冒号后到第一个 `(` 之前那个词
            out["status"] = s.split(MARK_TOTAL, 1)[1].split("(", 1)[0].strip() or None
        _e = re.search(r"退出码[:：]\s*([0-9]+)", s)
        if _e:
            out["exit_code"] = int(_e.group(1))
    return out


def scan_dir(logdir=None, pattern="*.log"):
    """扫一整个日志夹 → [scan(…), …], 按文件名排序(文件名带时间戳 ⇒ 顺序即时间序)。"""
    logdir = logdir or default_logdir()
    return [scan(os.path.join(logdir, fn))
            for fn in sorted(f for f in os.listdir(logdir) if fnmatch.fnmatch(f, pattern))]


def _census(rows):
    """盘点汇总 → (整体计数 dict, 逐条异常行 list)。给人看的那几行也在这里定死。"""
    n = len(rows)
    bad = [r for r in rows if not r["complete"]]
    cr = [r for r in rows if r["crashed"]]
    dg = [r for r in rows if r["degradations"]]
    tot = {"日志数": n, "未写完(无 END)": len(bad), "跑崩(有异常)": len(cr),
           "带调试会话降级": len(dg), "带任何 !! 告警": sum(1 for r in rows if r["alerts"])}
    return tot, bad, cr, dg


def _scan_cli(target):
    """`python -m common.runlog [日志夹或单份日志]` → 盘点(只读, 不产判据)。"""
    ensure_utf8_stdout()
    if os.path.isdir(target):
        rows = scan_dir(target)
    else:
        rows = [scan(target)]
    tot, bad, cr, dg = _census(rows)
    emit('text', "== 运行日志盘点: %s ==" % target, channel='A')
    for k, v in tot.items():
        emit('text', "   %-18s %d" % (k, v), channel='A')
    # ⚠ 未写完 / 跑崩的**逐条点名**(它们正是"看上去像证据、其实半截"的那一类);
    #   降级只报涉及份数 —— 它在本仓常态存在, 逐条列会淹掉真问题。
    for label, sel in (("未写完(无 END)", bad), ("跑崩(有异常)", cr)):
        for r in sel:
            emit('text', "   [%s] %s  (%.0f B%s)" % (
                label, os.path.basename(r["path"]), r["bytes"],
                "" if r["exception"] is None else " | 异常: %s" % r["exception"]), channel='A')
    if tot["带调试会话降级"]:
        emit('text', "   注: %d 份带 `[gdb] !!` 调试会话降级(喂狗钩子没装上等) —— 见 breakpoint.Session._warn"
              % tot["带调试会话降级"], channel='A')
    return 0 if not bad and not cr else 1


CODES = {
    "PROBE-ENUM":    "探针枚举本身跑不了(JLinkARM.dll / 驱动层)",
    "PROBE-ABSENT":  "枚举得到, 但一支探针都没有",
    "PROBE-NODE":    "设备节点在, 而 Windows 报它有问题",
    "PROBE-LINK":    "探针枚举得到, 但连不上目标/读不到那颗核",
    "PROBE-SELECT":  "选不出该用哪一支探针",
    "GDB-SESSION":   "调试会话开不了",
    "GDB-COMMAND":   "MI 命令失败或超时",
    "SERIAL-PORT":   "串口选不出/打不开",
    "BENCH-MISSING": "台面缺件(降级)",
}

# 故障落在哪一路。与 `judge.degradation` 的"缺了什么"是两回事: 那条说台面, 这条说**坏了什么**。
SUBSYSTEMS = ("probe", "serial", "gdb", "target", "bench")

# 异常类名 → 码。**按名字映射, 不 import 那些类** —— `common/` 是零依赖中立层, 而 `swdbg.*`
# 是它的下游; 反过来 import 会把依赖方向拧反(日志层同样不依赖协议和调试器)。
# 名字对不上(改了类名 / 是内建异常) ⇒ **不猜**, 记成未分类 —— 猜错一个码, 台账就会把两件
# 不同的事并成一栏, 而那正是这份台账存在的理由的反面。
_EXC_CODE = {
    "JLinkError": "PROBE-ENUM",
    "PnPError": "PROBE-NODE",
    "CmsisDapError": "PROBE-LINK",
    "JLinkProbeError": "PROBE-LINK",
    "ProbeError": "PROBE-LINK",
    "ProbeSelectError": "PROBE-SELECT",
    "GdbError": "GDB-SESSION",
    "PortselError": "SERIAL-PORT",
}

_BRIEF_MAX = 120


def _caller():
    """报这条故障的调用点 `文件:行号` —— **自动抓**, 不许调用方手填。

    手填的位置会写错、会在改动之后变成谎话, 而"谁报的"恰恰是复盘时要问的第一句。跳过本模块
    与本模块内部帧, 取第一个真实调用点。
    """
    f = inspect.currentframe()
    if f is not None:
        f = f.f_back
    while f is not None:
        mod = f.f_globals.get("__name__", "")
        if mod != __name__ and not mod.startswith(__name__ + "."):
            return "%s:%d" % (os.path.basename(f.f_code.co_filename), f.f_lineno)
        f = f.f_back
    return None


def _raised_at(exc):
    """异常**最后抛出的那一帧** `文件:行号`(顺着 traceback 走到头)。取不到 ⇒ None。"""
    tb = getattr(exc, "__traceback__", None)
    last = None
    while tb is not None:
        last = tb
        tb = tb.tb_next
    if last is None:
        return None
    return "%s:%d" % (os.path.basename(last.tb_frame.f_code.co_filename), last.tb_lineno)


def _brief(code, text):
    """给屏上看的**一行**短句(原话已经完整落进 jsonl 了)。没有原文 ⇒ 只给码。"""
    body = (text or "").strip().splitlines()
    head = body[0][:_BRIEF_MAX] if body else ""
    return "[%s] %s" % (code or "未分类", head)


def record(code=None, subsystem=None, exc=None, text=None, tried=None,
           snapshot=None, next_step=None, where=None):
    """记一条故障 → 返回**给屏上看的短句**(完整原话已落进 jsonl)。**永不抛异常。**

    `code`      故障码(取 `CODES` 的键); 不传 ⇒ 按 `exc` 的类名推(推不出 ⇒ 未分类)
    `subsystem` 哪一路(见 `SUBSYSTEMS`)
    `exc`       那个异常对象 —— **原话从这里取, 逐字**, 连同最后抛出的那一帧
    `text`      没有异常对象时给的原文(或要补一句现场话)
    `tried`     当场试过什么、结果如何。**这是止扯皮的那一栏**: 下次同一个症状再来, 先读它,
                不必把"是不是线的问题/要不要重新枚举"重新论证一遍
    `snapshot`  现场快照 dict(探针端+SN / 设备到达时间 / VTref / CPUID / 核 DHCSR…)
    `next_step` 下一步该跑的那条命令
    `where`     谁报的 `文件:行号`; 不传 ⇒ `_caller()` 自动抓

    通过 `emit` 同步写入故障事件；未绑定事件文件时向 stderr 报告。
    """
    try:
        if code is None and exc is not None:
            code = _EXC_CODE.get(type(exc).__name__)
        fields = {"code": code,
                  "subsystem": subsystem,
                  "where": where or _caller(),
                  "exc_type": None if exc is None else type(exc).__name__}
        if exc is not None:
            # 规矩 ①: 整串, 不 strip 掉行、不截断。多行在 JSON 里会被转义成 \n, 一条仍是一行。
            fields["text"] = "%s: %s" % (type(exc).__name__, exc)
            at = _raised_at(exc)
            if at:
                fields["raised_at"] = at
        elif text is not None:
            fields["text"] = str(text)
        if tried:
            fields["tried"] = ([str(t) for t in tried]
                               if isinstance(tried, (list, tuple)) else [str(tried)])
        if snapshot:
            fields["snapshot"] = dict(snapshot)
        if next_step:
            fields["next_step"] = str(next_step)
        emit("fault", **fields, channel='A')
        if _event_session() is None and not _log_files_disabled():  # 规矩 ③
            emit("text", message="!! 故障(未入账: 没有事件文件) %s" % _brief(code, fields.get("text")),
                        stream="stderr", channel='A')
        return _brief(code, fields.get("text"))
    except Exception:                    # 记故障这件事本身不许把正在跑的测试搞崩(同 emit ②)
        return None


def bench(**fields):
    """记一条**链路体检** → `kind="bench"`。**每次实跑的头尾各一条**, 答的是"那一刻通不通"。

    没有这一条, 「刚才还通」就只能靠嘴说 —— 2026-09-20 白盒从 11:35:37 还能跑到 11:42:46
    全线连不上, 中间没有人碰过硬件, 而当时没有任何一条记录能作证。
    字段随现场给(探针端+SN / 设备到达时间 / CPUID / VTref / 核 DHCSR / 串口), 不设死 schema:
    不同入口当时手上有的事实不一样, 硬凑齐会逼着人写假值。
    """
    emit("bench", **fields, channel='A')


def diag(argv, rc, out=None, launched=True):
    """记一条**临时诊断动作** → `kind="diag"`: 命令、有没有跑起来、退出码、完整输出。

    收的是"为了查故障临时敲的那一下"(裸 pylink / JLink.exe 脚本 / pnputil)。它们原先落在仓外,
    没时刻、没编号, 事后翻不回来 —— 而"当时到底试过什么"正是复盘时最容易被各说各话的一段。

    ⚠ `rc` **必填, 不给默认值**: 命令跑完了, 退出码是手上就有的事实。给它一个 `None` 默认值,
      会造出一个看着像"起不来"的坑 —— 那是两件不同的事(一个说表没应答, 一个说命令名打错了),
      在台账里长得一模一样。所以: `launched=True` 必须给 `rc`; 命令压根没启动才是
      `launched=False`, 那时**没有** rc 这个字段, 不拿 `rc=None` 冒充一个退出码。
    """
    fields = {"argv": [str(a) for a in argv], "launched": bool(launched)}
    if rc is not None:
        fields["rc"] = int(rc)
    if out is not None:
        fields["out"] = str(out)
    emit("diag", **fields, channel='A')


def read_faults(logdir=None, run=None):
    """扫 `log/*.jsonl` 取出所有 `kind="fault"` → `([记录…], [读不动的…])`。

    `run` = 只看某一跑次(文件主干名, 如 `4_6_aa80_20260920_151830`); 不传 = 全扫。
    每条记录会被补一个 `run` 键(它是哪个跑次的)。
    ⚠ 读不动的行**不静默跳**: 归到第二个返回值里报出来 —— "读不出来"与"那里没有故障"必须
      分得开, 否则一份残缺的台账看起来和一份干净的台账一模一样。
    """
    d = logdir or default_logdir()
    files = sorted(glob.glob(os.path.join(d, (run + ".jsonl") if run else "*.jsonl")))
    out, bad = [], []
    for p in files:
        rid = os.path.splitext(os.path.basename(p))[0]
        try:
            fh = open(p, encoding="utf-8", errors="replace")
        except Exception as exc:
            bad.append("%s: 打不开(%s)" % (rid, exc))
            continue
        with fh:
            for i, line in enumerate(fh, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    bad.append("%s 第 %d 行不是 JSON" % (rid, i))
                    continue
                if rec.get("kind") == "fault":
                    rec["run"] = rid
                    out.append(rec)
    return out, bad


def _one_line(rec):
    """一条故障压成台账里的一行摘要(原话只取头一行, 全文仍在它自己的 jsonl 里)。"""
    text = (rec.get("text") or "").strip().splitlines()
    return "%s @ %s  %s" % (rec.get("clock") or "—", rec.get("where") or "—",
                            text[0] if text else "(没有原文)")


def ledger(logdir=None, path=None):
    """把所有跑次的 `kind="fault"` 汇总成 `log/故障台账.log` → `(落点, 条数, 读不动的)`。

    ⚠ **生成物, 每次整份重写**, 不是追加 —— 追加会把同一个故障按跑次重复计一遍, 而台账要回答的
      恰恰是"这个病见过几回"。原始记录永远在各自的 `<跑次>.jsonl` 里, 一行都不动(那一层天然
      是 append-only: 一个跑次一个文件)。文件头写明这一条, 免得有人手改它。
    """
    from common import judge
    d = logdir or default_logdir()
    recs, bad = read_faults(logdir=d)
    by_code = {}
    for r in recs:
        by_code.setdefault(r.get("code"), []).append(r)

    lines = []
    lines.append("==== 故障台账 ====")
    lines.append("本文件是**生成物**: python -m common.runlog --ledger 每次整份重写, 别手改。")
    lines.append("原始记录在各跑次的 log/<跑次>.jsonl 里(kind=\"fault\"), 一行都没动过。")
    lines.append("故障 %d 条, 涉及跑次 %d 个, 分类 %d 种%s"
                 % (len(recs), len(set(r.get("run") for r in recs)), len(by_code),
                    ("; 读不动的 %d 条(见文末)" % len(bad)) if bad else ""))
    lines.append("")
    # 见过的排前面(按条数), 没见过的码不占位置 —— 空栏会让人以为"这类没发生过"
    for code in sorted(by_code, key=lambda c: (-len(by_code[c]), str(c))):
        group = by_code[code]
        runs = sorted(set(r.get("run") for r in group))
        lines.append("-- %s  %d 条" % (code or "未分类", len(group)))
        # ⚠ 两种"码表里查不到"要分开说, 它们处置相反:
        #   code is None  = **按规矩没编码**(异常类名不在 `_EXC_CODE` 里), 补码表即可;
        #   有码却查不到  = 调用点自己拼的字符串, 那才是必须收回 CODES 的错。
        #   混成一句话的话, 前者会被当成后者挨一顿骂, 而它本来是对的。
        if code is None:
            lines.append("   码表: 未分类 —— 异常类名不在码表里, 不是调用点拼的码; "
                         "要么补进 `_EXC_CODE`, 要么这一笔本来就盖不出码")
        else:
            lines.append("   码表: %s" % CODES.get(
                code, "**码表里没有这个码** —— 调用点自己拼的, 该收回 CODES"))
        lines.append("   跑次: %s" % (", ".join(runs) if runs else "—"))
        subs = sorted(set(r.get("subsystem") for r in group if r.get("subsystem")))
        if subs:
            lines.append("   哪一路: %s" % ", ".join(subs))
        for r in group[-3:]:
            lines.append("   · %s" % _one_line(r))
            if r.get("next_step"):
                lines.append("     下一步: %s" % r["next_step"])
        if len(group) > 3:
            lines.append("   (只列最近 3 条; 全在这几个跑次的 jsonl 里)")
        lines.append("")

    if bad:
        lines.append("-- 读不动的(台账残缺, 不等于那里没有故障)")
        for b in bad:
            lines.append("   · %s" % b)
        lines.append("")

    lines.append("判据口径与各跑次结论无关: 本台账只记**坏了什么**, 跑次过不过看 `kind=\"verdict\"`。")
    lines.append("三态词表: %s / %s / %s" % (judge.STATUS_PASS, judge.STATUS_FAIL, judge.STATUS_TBD))

    p = path or os.path.join(d, "故障台账.log")
    with open(p, "w", encoding="utf-8", errors="replace") as fh:
        fh.write("\n".join(lines) + "\n")
    return p, len(recs), bad


def _print_faults(recs, title):
    emit("text", "== %s ==" % title, channel='A')
    if not recs:
        emit("text", "   (一条都没有)", channel='A')
        return 0
    for r in recs:
        emit("text", "[%s] %s  %s" % (r.get("code") or "未分类", r.get("run") or "—",
                               r.get("clock") or "—"), channel='A')
        emit("text", "   报自: %s%s" % (r.get("where") or "—",
                                 ("  抛自: %s" % r["raised_at"]) if r.get("raised_at") else ""), channel='A')
        for line in (r.get("text") or "(没有原文)").splitlines():
            emit("text", "   原话: %s" % line, channel='A')
        for t in (r.get("tried") or []):
            emit("text", "   已试: %s" % t, channel='A')
        if r.get("snapshot"):
            emit("text", "   现场: %s" % json.dumps(r["snapshot"], ensure_ascii=False), channel='A')
        if r.get("next_step"):
            emit("text", "   下一步: %s" % r["next_step"], channel='A')
        emit("text", "", channel='A')
    return 0


def _resolve_exe(tok):
    """把命令的第一个词换成**真起得来**的路径。

    为什么非要有这一步: Windows 的 `subprocess` 拿**相对路径 + 正斜杠**会直接
    `FileNotFoundError`(2026-09-20 实测: `.venv/Scripts/python.exe` 起不来, 同一串换成绝对路径
    就起来了), 而本仓的命令多数是在 Git Bash 里手敲的 —— 那种写法正是"相对路径 + 正斜杠"。
    不修的话 `--run` 报的是"系统找不到指定的文件", 那个错看着像"命令不存在", 会把人支去查
    命令名或 PATH, 而问题在路径的写法上。
    """
    if ("/" in tok or os.sep in tok):
        p = os.path.abspath(tok)
        if os.path.exists(p):
            return p
    return tok


def _run(argv):
    """跑一条临时诊断命令, 落成一条 `diag` 事件(连同这条命令自己的 .log / .jsonl)。

    ⚠ **不给它套超时**: 本仓的硬件命令可能握着 J-Link, 而"超时就杀掉"正是把探针撂坏的已知
      成因(见 CLAUDE.md 调试链那条铁律)。要限时就传工具**自己**的超时参数。
    """
    argv = [_resolve_exe(argv[0])] + list(argv[1:])
    name = "diag_%s" % (os.path.splitext(os.path.basename(argv[0]))[0] or "cmd")
    with execute(name) as log_path:
        emit("text", "$ %s" % " ".join(argv), channel='A')
        try:
            p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            out = (p.stdout or b"").decode("utf-8", "replace")
            rc = p.returncode
        except Exception as exc:
            out, rc = "跑不起来: %s: %s" % (type(exc).__name__, exc), None
        emit("text", out, end="", channel='A')
        if out and not out.endswith("\n"):   # 免得"LOG 已存"粘在被诊断命令的最后一行后面
            emit("text", channel='A')
        diag(argv, rc=rc, out=out, launched=rc is not None)
        emit("text", "LOG 已存: %s" % log_path, channel='A')
        return 0 if rc == 0 else 2


def _main(argv=None):
    ensure_utf8_stdout()
    ap = argparse.ArgumentParser(
        prog="python -m common.runlog",
        description="运行日志盘点、故障台账和诊断记录")
    ap.add_argument("target", nargs="?", help="要盘点的日志目录或单份日志")
    ap.add_argument("--ledger", action="store_true", help="重扫所有 jsonl, 生成 log/故障台账.log")
    ap.add_argument("--show", metavar="跑次", help="某跑次的故障(文件主干名)")
    ap.add_argument("--tail", type=int, metavar="N", help="最近 N 条(跨跑次)")
    ap.add_argument("--codes", action="store_true", help="打码表")
    ap.add_argument("--run", nargs=argparse.REMAINDER, metavar="命令",
                    help="跑一条临时诊断命令并把它入账")
    a = ap.parse_args(argv)

    if a.codes:
        for c in sorted(CODES):
            emit("text", "%-14s %s" % (c, CODES[c]), channel='B')
        return 0
    if a.ledger:
        p, n, bad = ledger()
        emit("text", "故障台账已生成: %s  (%d 条%s)" % (p, n, (", 读不动的 %d 条" % len(bad)) if bad else ""), channel='B')
        return 0
    if a.show:
        recs, bad = read_faults(run=a.show)
        _print_faults(recs, "跑次 %s 的故障" % a.show)
        for b in bad:
            emit("text", "⚠ 读不动的: %s" % b, channel='B')
        return 0
    if a.tail is not None:
        recs, _ = read_faults()
        _print_faults(recs[-a.tail:], "最近 %d 条故障" % a.tail)
        return 0
    if a.run is not None:
        if not a.run:                    # `--run` 后面空着 → REMAINDER 给的是 []
            ap.error("--run 后面要跟命令")
        return _run(a.run)
    return _scan_cli(a.target or default_logdir())


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
