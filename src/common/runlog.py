# -*- coding: utf-8 -*-
"""运行日志：捕获stdout/stderr，并绑定同名JSONL事件文件。

文件名包含微秒时间和随机标识，独占创建。两个输出流共用写锁，按线程分别缓冲半行，
完整行带墙钟即时落盘；显式flush和退出时提交半行并补换行。耗时使用单调时钟。
日志写入故障在收尾报告。scan、strip_ts读取日志；实测证据要求包含明确的串口探活结果。"""
from __future__ import annotations

import datetime
import fnmatch
import os
import re
import sys
import threading
import time
import traceback
import uuid

# 事件流接收本模块注入的时刻格式；events不导入runlog，避免循环依赖。
from common import events
from common import loglabel    # 字形(含调试行词头/来源格)的唯一定义处; 本模块只引用, 不自己拼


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
      · `common/events.py` 写进 jsonl 的 `clock` 字段 = 本串**原样**(那一路由 `runlog.run()`
        在开场时注入, 见 `_RunLog.__enter__` 里的 `EV.bind(..., stamp=stamp)`)。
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


class _LineWriter:
    """stdout、stderr共用的行缓冲与写锁；完整行即时落盘。"""

    def __init__(self, file):
        self.file = file
        self.lock = threading.RLock()
        self.pending = {}  # (线程对象, 输出流id) -> (输出流, 半行文本)。

    def _line(self, console, line):
        stamped = (_stamp() + line) if line.strip("\r\n") else line
        self.file.write(stamped)
        self.file.flush()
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
    # 为什么必须有: 本类被装成 `sys.stdout`, 而 `common.console.ensure_utf8_stdout()` 是**照着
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
    """with runlog.run(name) → context manager: 进入建文件+tee, 退出恢复+写尾."""

    def __init__(self, name, logdir=None):
        self.name = name
        self.logdir = logdir or default_logdir()
        self.path = None
        self.event_path = None        # 第二路(事件流)的落点; 见 __enter__
        self._ev = None               # 事件流句柄(bind 返回的那个); None = 没绑上
        self._real = None
        self._real_err = None
        self._t0 = 0.0
        self._writer = None

    def __enter__(self):
        os.makedirs(self.logdir, exist_ok=True)
        now = datetime.datetime.now()
        while True:
            self.path = os.path.join(self.logdir, "%s_%s_%s.log" % (
                self.name, now.strftime("%Y%m%d_%H%M%S_%f"), uuid.uuid4().hex[:8]))
            if os.path.exists(os.path.splitext(self.path)[0] + ".jsonl"):
                continue
            try:
                self._file = open(self.path, "x", encoding="utf-8", errors="replace")
                break
            except FileExistsError:
                continue
        self._file.write("==== RUN %s @ %s | PID %d ====\n"
                         % (self.name, now.strftime("%Y-%m-%d %H:%M:%S"), os.getpid()))
        self._file.flush()
        # ---- 第二路: 事件流(2026-09-17 加) ----
        # **与 .log 同一个主干名, 只换后缀** —— 于是"这次跑的两路输出"靠**文件名**就配得上,
        # 不需要另写一张对照表(写对照表的那种做法迟早会不同步)。也顺手避开了计划里 `log/<名>.jsonl`
        # 那个写法的问题: 同名的第二次跑会把第一次的**覆盖掉**。
        # `stamp=stamp` 注入本模块的时刻实现 —— 见 `stamp()` 的 ⚠: jsonl 的 `clock` 与 .log 的行首
        # 前缀于是是**同一个字符串**, 查到一个就能在另一个里搜到。
        self.event_path = os.path.splitext(self.path)[0] + ".jsonl"
        self._ev = events.bind(self.event_path, stamp=stamp)
        self._real = sys.stdout
        self._writer = _LineWriter(self._file)
        sys.stdout = _Tee(self._real, self._file, self._writer)
        # ⚠ **stderr 也要接**(2026-09-15 补, 原先只换 stdout)。不接的话有一整类东西
        #   永远进不了日志, 而它们恰恰是"要人看一眼"的那类 —— 实测两处:
        #     · `breakpoint.Session._warn` 在 `quiet` 会话里走 stderr ⇒ **降级不在日志里**(见模块头那段 ⚠);
        #     · 录播带落盘失败(`breakpoint.py` 里 `[gdb] !! 录播带没写成…`)走 stderr ⇒ 也进不去。
        #   接上之后, "屏幕上看得到、日志里查不到"这件事不再存在。
        self._real_err = sys.stderr
        sys.stderr = _Tee(self._real_err, self._file, self._writer)
        self._t0 = time.monotonic()
        return self.path

    def __exit__(self, exc_type, exc, tb):
        sys.stdout = self._real                     # 先恢复屏幕(两个流都恢复, 再写尾巴)
        sys.stderr = self._real_err
        try:
            self._writer.flush()
            if exc is not None:
                self._file.write("!! 异常:\n%s\n" % "".join(traceback.format_exception(exc_type, exc, tb)))
            # ---- 事件流收尾: **丢了东西必须说出来**(2026-09-17) ----
            # 不报的话, "jsonl 里没有这条事件"与"这件事没发生"就分不开 —— 那正是本仓反复治理的
            # 那类静默。"绑不上"也一样要报: 绑不上 ⇒ 整份 jsonl 是空的, 而空文件与"这次真没发生
            # 什么"在数据上长得一模一样。
            # ⚠ **两条都直写 `self._file`**, 不是 `print`: 此刻 stdout / stderr 都已经换回真屏幕了
            #   (上面那两行 restore), 那时 print 出来的东西**进不了日志**。这与 `==== RUN`/`==== END`
            #   两行直写文件是同一个理由。
            # ⚠ `unbind` 只在**真绑上过**时才调: `unbind(None)` 的语义是"关栈顶", 而我们没绑上时
            #   栈顶是**外层那次跑**的那一层(嵌套跑真实存在, 见 events 的 `_STACK`) —— 调了就把
            #   外层的文件关了, 而外层后半程的事件会**静默消失**。
            but_why = events.why_not_bound()
            if self._ev is None:
                message = "!! 事件流未绑定: %s\n" % (but_why or "原因不明")
                self._file.write(message)
                self._real_err.write(message)
            else:
                n_drop, why = events.unbind(self._ev)
                if n_drop:
                    message = "!! 事件流丢了 %d 条: %s\n" % (n_drop, why or "原因不明")
                    self._file.write(message)
                    self._real_err.write(message)
            self._file.write("==== END %s | 耗时 %.1fs%s ====\n"
                             % (self.name, time.monotonic() - self._t0,
                                " | 异常: %s" % type(exc).__name__ if exc else ""))
        finally:
            if self._ev is not None:
                events.unbind(self._ev)
            self._file.close()
        return False                                 # 异常照常向上抛


def run(name, logdir=None):
    """便捷工厂 → 上下文管理器."""
    return _RunLog(name, logdir=logdir)


def store():
    """本次跑的**贯通存储区**(一块普通 `dict`; 见 `events.store` 的 ⚠)。没在跑 ⇒ `None`。

    脚本在段里往它放"要留到收尾才汇总"的原始数据, 收尾那一段再读出来打 —— 于是这类数据
    **不必借账本传**(借了就会被判定照单收走, 见 `events.store` 那段 ⚠)。
    """
    return events.store()


def keep_breakpoint(rec):
    """保存本轮断点原始记录并返回它；未绑定时打印提示。"""
    bag = store()
    if bag is None:
        print("   !! 断点留痕没处可放(本次跑那一层没绑上) ⇒ 这一条只在上面那行日志里")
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
# ⚠ 下面两条的**字形**由 `loglabel.debug_line` 出(2026-09-18 并: 原先这里手写 `"[gdb] !!"`,
#   而 `breakpoint._warn` 又手写了一遍 `"[gdb] !! "` —— 来源写死成 gdb, 且同一件事两个落笔处)。
MARK_DEGRADED = loglabel.debug_line(loglabel.DEBUG_GDB, "!! ")   # breakpoint.Session._warn 的**降级**出口前缀
MARK_NOTE = loglabel.debug_line(loglabel.DEBUG_GDB, "注 ")       # 同上函数的**提醒**出口(做成了 ⇒ 不算降级)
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
    """读**一份**运行日志 → 事实。纯函数(只读文件, 不产判据; 见模块头「读侧」那段)。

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


def _main(argv):
    """`python -m common.runlog [日志夹或单份日志]` → 盘点(只读, 不产判据)。"""
    from common.console import ensure_utf8_stdout
    ensure_utf8_stdout()
    target = argv[0] if argv else default_logdir()
    if os.path.isdir(target):
        rows = scan_dir(target)
    else:
        rows = [scan(target)]
    tot, bad, cr, dg = _census(rows)
    print("== 运行日志盘点: %s ==" % target)
    for k, v in tot.items():
        print("   %-18s %d" % (k, v))
    # ⚠ 未写完 / 跑崩的**逐条点名**(它们正是"看上去像证据、其实半截"的那一类);
    #   降级只报涉及份数 —— 它在本仓常态存在, 逐条列会淹掉真问题。
    for label, sel in (("未写完(无 END)", bad), ("跑崩(有异常)", cr)):
        for r in sel:
            print("   [%s] %s  (%.0f B%s)" % (
                label, os.path.basename(r["path"]), r["bytes"],
                "" if r["exception"] is None else " | 异常: %s" % r["exception"]))
    if tot["带调试会话降级"]:
        print("   注: %d 份带 `[gdb] !!` 调试会话降级(喂狗钩子没装上等) —— 见 breakpoint.Session._warn"
              % tot["带调试会话降级"])
    return 0 if not bad and not cr else 1


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
