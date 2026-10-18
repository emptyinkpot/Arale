# -*- coding: utf-8 -*-
"""结构化事件流；runlog绑定同名JSONL文件，每行一条事件。

序号分配、序列化、写入和解绑共用锁。记录墙钟、单调时钟、线程及调用方字段，
每条同步flush；日志I/O会占用实际运行时间。写入失败计数，收尾由runlog报告。
文件独占创建，嵌套绑定使用栈；未绑定时emit直接返回。串口、蓝牙、调试器均可记录。
serial.tx.attempt表示尝试写入；serial.tx表示底层写入及flush完成，不能证明设备已处理。
transaction.complete表示收到匹配并完成解析的应答；Data、DAR与设备功能结论另行保存。"""
from __future__ import annotations

import json
import os
import threading
import time

# 一份事件文件最多写多少条。**超了就停止写入并计数**, 不是无限涨 ——
# 一个失控的轮询循环(每毫秒一条 MI 命令)能把盘写满, 而那种情况下这份文件也没人看。
# 上限本身不是"静默": 撞上它会在收尾被打成 `!!` 行(见 `unbind` 与 `runlog.__exit__`)。
MAX_EVENTS = 200000

# 宿主字段覆盖调用方同名值；clock仅在bind注入时刻函数时提供。
RESERVED = ("kind", "t", "clock", "seq", "monotonic", "thread")

_LOCK = threading.RLock()  # 序号、写入和解绑共用锁。
# **一路事件文件 = 栈上的一层**, 栈顶那层收货(见 `bind`/`unbind`)。
# 为什么是栈而不是"当前那一个": 2026-09-17 自检实踩 —— 起初写的是 `_sess = 最新 bind 的那个`,
# 于是**内层 bind 会把外层那一路直接关掉**。表现极隐蔽: 外层后半程的事件**一条都没写进去**,
# 而 jsonl 文件仍然存在、仍是非空、也不报任何错(我以为在测"中文不被转义", 实际是在测一个
# 早就被关掉的文件 —— 它当然是空的)。这正是本仓反复治理的那类"静默丢东西"。
# 嵌套是真实存在的: 一个脚本里调另一个脚本的 `main()`(带自己的 `runlog.run`)就会发生。
_STACK = []
_bind_error = None      # 绑定失败的原因(str)或 None —— **不静默**: 由收尾报出来


def _sess():
    """栈顶那一路(收货方); 空栈 ⇒ None。"""
    return _STACK[-1] if _STACK else None


class _Session:
    """一路事件文件。`bind()` 造它, `unbind()` 关它。"""

    __slots__ = ("path", "fh", "stamp", "seq", "dropped", "full", "fail", "why", "bag")

    def __init__(self, path, fh, stamp):
        self.path = path
        self.fh = fh
        self.stamp = stamp      # 注入的时刻函数; None = 不记 clock 字段(见模块头 ③)
        self.seq = 0            # 已分配序号；写失败可能留下空号。
        self.dropped = 0        # 因超限/写失败丢掉的条数
        self.full = False       # 撞过 MAX_EVENTS
        self.fail = 0           # 写失败/不可序列化的次数
        self.why = ""           # 最后一次失败的原因(只留第一条, 免得同一个病刷屏)
        self.bag = {}           # 本次跑的贯通存储区; 见 `store()`


def enabled():
    """现在 `emit()` 会不会真被记下来。热点路径上用它免掉白拼 payload。"""
    return bool(_STACK)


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
#   ③ **调用方显式传了 `pair=` 就按它算**(`setdefault`), 环境值只是默认 —— 见 `emit`。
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
        emit("pair.begin", pair=self.no, name=self.name, parent=parent)
        return self

    def __exit__(self, *exc):
        # ⚠ 只弹自己那一层: 里面若还开过别的配对, 它自己已收干净(栈式, 与 `bind`/`unbind` 同律)。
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

        with EV.pairing("断[C] TaskRate.c:85"):
            ...    # 期间 serial.tx/rx、halt、bp.hit、inject 全带 `pair=7`

    开在**触发窗口**里(由 `breakpoint` 自己开, 不劳测试脚本) —— 窗口的边界正是"这一帧为的
    是哪一停"这句话的边界。名字写**人认得出的那一件**(断点位置 + 干什么), 因为它是给
    读日志的人用的; 机器只认那个号。
    """
    return _Pairing(name)


def current_pairing():
    """当前配对号(int) —— 没在配对里 ⇒ None。"""
    return _PAIR[-1][0] if _PAIR else None


def emit(kind, **fields):
    """同步写入一条事件并flush；写入故障计数，未绑定时直接返回。"""
    with _LOCK:
        s = _sess()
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
            _note_fail(s, "字段不可序列化: %s" % exc)
            return
        # 序号在尝试写入前占用；flush失败后同一行可能已经存在，后续不得复用它的号。
        s.seq += 1
        if s.seq >= MAX_EVENTS:
            s.full = True
        try:
            s.fh.write(line)
            s.fh.flush()                    # 每条都冲 —— 见模块头 ① 的那笔账
        except Exception as exc:
            _note_fail(s, "写失败: %s" % exc)
            return


def _note_fail(s, why):
    """记一次写失败。**同一个病只留第一条原因** —— 刷屏会把真问题淹掉(本仓治过的那类)。"""
    s.fail += 1
    s.dropped += 1
    if not s.why:
        s.why = why


def bind(path, stamp=None):
    """独占新建事件文件 `path` → 句柄，压入栈顶；文件已存在或开不成时返回None并记录原因。

    `stamp` 是注入的时刻函数(→ `"[HH:MM:SS.mmm]"`), 由宿主给 —— 实际调用方是
    `runlog.run()`, 注入 `common.runlog.stamp`(见模块头 ③)。不给 ⇒ 这一路不记 `clock`。

    ⚠ **不关已有的那一路** —— 新开的一层只是压在上面(栈的语义, 见 `_STACK` 那段)。
    内层退出(或忘了解绑)之后, 外层那一路照旧收货。**别改回"关掉上一个"**: 那会让嵌套时
    外层后半程的事件静默消失, 而文件还在、也不报错。
    """
    global _bind_error
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        # 与 .log 同一套: utf-8 + errors=replace。**不要**加 `newline=""` —— 那在 Windows 上
        # 会写出裸 `\n`, 而本仓的读侧一律 `splitlines()`, 两种都读得动, 没必要特意。
        fh = open(path, "x", encoding="utf-8", errors="replace")
    except Exception as exc:
        _bind_error = "打不开 %s: %s" % (path, exc)
        return None
    s = _Session(path, fh, stamp)
    with _LOCK:
        _STACK.append(s)
        _bind_error = None
    return s


def unbind(token=None):
    """关掉 `token` 指的那一路 → `(丢了几条, 为什么)`; 0 与 None 表示这一路干净。

    `token` 是 `bind` 返回的句柄: **只关那一层**, 不管它是不是栈顶 —— 找不着(已关过 /
    是别人的句柄)⇒ 什么都不做, 返回 `(0, None)`。给 `None` = 关栈顶(收尾兜底用, 见
    `runlog.__exit__`: 那时只认"最上面这一层是我的")。
    """
    with _LOCK:
        if token is None:
            s = _sess()
            if s is None:
                return 0, None
            _STACK.pop()
            return _close(s)
        for i in range(len(_STACK) - 1, -1, -1):
            if _STACK[i] is token:
                del _STACK[i]
                return _close(token)
    return 0, None


def depth():
    """现在压着几层("有没有忘了解绑"的查法)。"""
    return len(_STACK)


def store():
    """栈顶那一路的**贯通存储区** —— 一块普通 `dict`, 活到这一路 `unbind` 为止; 没绑定 ⇒ `None`。

    它是给"**采集期间随手记下、收尾才汇总**"的那种数据准备的: 记的人与读的人隔了几百行,
    中间又不该借账本(`Judge.records`)传 —— 借了的话, 那些留痕会被 `judge.decide` 照单收进
    结论(它只看 `ok is False`, 不看 `crit`), 于是"一条留痕"能决定整轮成败。

    ⚠ **本模块不看里面装什么**: 不设键、不定形、不读、不判 —— 它就是一只能跨整段脚本的箱子。
      谁往里放判定语义, 谁就把"轻量留痕"又变成了第二套判据; 那正是 `Judge` 该干的活。
    """
    s = _sess()
    return None if s is None else s.bag


def _close(s):
    """关一路并回报 `(丢了几条, 为什么)`。"""
    try:
        s.fh.close()
    except Exception as exc:
        s.dropped += 1
        if not s.why:
            s.why = "关闭失败: %s" % exc
    if s.full and not s.why:
        s.why = "撞上上限 %d 条, 后面的没写" % MAX_EVENTS
    return s.dropped, (s.why or None)


def why_not_bound():
    """上一次 `bind` 为什么没绑上(`None` = 绑上了 / 还没绑过)。

    为什么要有这个出口: 绑不上意味着**整份 jsonl 是空的**, 那与"这次跑真的什么都没发生"
    在文件层面长得一模一样 —— 不报出来就是一个静默的空证据。由 `runlog.__exit__` 收尾打 `!!`。
    """
    return _bind_error


if __name__ == "__main__":
    print(__doc__)
    raise SystemExit(0)
