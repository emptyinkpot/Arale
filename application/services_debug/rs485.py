# -*- coding: utf-8 -*-
"""rs485 —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from meterlib import frame as frame_types
from application.debug.observations import is_breakpoint
from application.debug.observations import report_trigger
from swdbg import breakpoint
from meterlib.p698 import encode_frame, encode_request

from meterlib.transport import exchange_bytes

from common import judge, runlog

from meterlib.p645 import read_time645_dt

from common.judge import rec
from application.services_debug.energy import kwh_num
from application.services_debug.frame_dispatch import DISP_OAD, DISP_PORT_485, DISP_PROTO_698
from application.services_debug.spi_link import vars_bytes



# ============ 7-3 RS485 帧进出与派发(485 口注入 645/698/乱帧) ============
# 7-1 只发过 698 那一支(它的 ④ 是"放行后重发一帧, 读 g_ProtSt 看被当成什么派的"), 645 支与乱帧
# 这一套白盒从来没碰过 —— 7-3 判的就是这两半。`DISP_PORT_485` / `DISP_PROTO_698` / `DISP_OAD`
# 是同一件事的两处用法, 沿用 7-1 那份, 不另起一份。
DISP_PROTO_645 = 0         # g_ProtSt 取值: 0=645帧, 1=698帧(Communicate.c:115 的声明注释)



# 六条判据各自的『什么样的固件会让它 FAIL』—— 键与 `rs485_dispatch_criteria` 一一对应。
# 成表是为了让脚本递证据时按 `crit` 取, 不必把同一句在每条分支上重抄一遍。
RS485_FALSIFY = {
    "①": "这帧没被 645 支认下(地址/格式/CS 被判错) ⇒ 断点不命中",
    "②": "收帧缓冲错位/截断/粘帧 ⇒ 字节与发出帧不等",
    "③": "被 698 解析抢走 ⇒ g_ProtSt[port] 读回 1",
    "④": "端口索引串了或缓冲错位 ⇒ port/pFrame 对不上",
    "⑤": "CS 校验失守 ⇒ 乱帧被 645 支认下, :338 命中",
    "⑥": "乱帧被误派发 ⇒ g_ProtSt[port] 被改写成 0",
}




def rs485_dispatch_criteria():
    """7-3 的**预设判据条目**。

    """
    return {
        "①": "645 帧认下: 从 485 口发一帧 645 读日期时间(单播本表地址), Communicate.c:338 "
              "3 s 内命中(那一句只有 645 支认下这帧才走得到)",
        "②": "645 帧取数正确: 在 645 解析入口(Communicate.c:332, Analyse_645Prot 调用行)停住时读 "
              "g_RS485Buf 起 len(frame) 个字节, 逐字节等于脚本发出的那一帧; "
              "且 g_ComAdr[port] 恰等于帧长(4 个前导 FE 不进缓冲)",
        "③": "派发认对协议(645 支): 紧接着发一帧 698 读表钟, 停 DLT698Link.c:283 读 g_ProtSt[port] "
              "== 0(装的是上一帧 645 跑完时固件写下的值)",
        "④": "698 帧原样进出与端口归属: ③ 同一次停住读入参 port == 1(PT_485_M)与 pFrame 起 "
              "len(frame) 个字节, 逐字节等于这一帧",
        "⑤": "乱帧被 645 支挡住: 从 485 口发一帧 CS 改坏的 645 帧, Communicate.c:338 3 s 内不命中",
        "⑥": "乱帧不改派发状态: ⑤ 之后发一帧 698 停 DLT698Link.c:283, 读 g_ProtSt[port] 仍 == 1"
              "(若乱帧被误派发成 645 会读回 0)",
    }




def send_rs485_645(ser, frame, wait=2.0):
    """7-3 的触发动作之一: 把这帧 645 发出去并收应答(由 `with_trigger` 放在**后台线程**里跑)。

    单拎成具名函数是为了让 `with_trigger` 的日志能打出触发干了什么(它取 `fn.__name__`)。
    ⚠ 功能名里**不写协议词** —— "[645]" 那一格是帧自己的属性(`frame_types.Frame`), 再写一遍就是
      两条通道说同一件事(`_check_loghead` 判据③)。
    """
    return exchange_bytes(ser, frame, wait=wait, tag='rs485_645', what='读日期时间 DI 0400010C(7-3 645 支注入帧)')




def send_rs485_698(ser, frame, oad, wait=2.0):
    """7-3 的触发动作之一: 把这帧 698 发出去并收应答(同上, 具名只为日志)。"""
    return exchange_bytes(ser, frame, wait=wait, tag='rs485_698', what='读表钟 OAD %s(7-3 698 支注入帧)' % oad)




def send_rs485_junk(ser, frame, wait=2.0):
    """7-3 的触发动作之一: 发那一帧 CS 被改坏的 645 帧(同上, 具名只为日志)。

    `wait` 也是**留给固件重同步的时间**: 这帧会被判 `ST_ProtErr`, `Communicate.c:371` 那一段
    要腾出手来找下一个 0x68 重新对齐, 期间通道不在"收帧等待"态。发完就撤, 下一帧会被那截残帧
    粘住 —— 这里多等一会儿, 让那套重同步跑完。
    """
    return exchange_bytes(ser, frame, wait=wait, tag='rs485_junk', what='CS 故意改坏的 645 帧(7-3 乱帧容错注入帧)')




def corrupt_cs(frame):
    """把一帧 645 的**校验和字节**改坏, 返回可发的那一帧 —— 645 的帧格式不合法, 但帧头/长度/尾 16H 都在。

    CS 的位置: 尾 `16H` 前面那一个字节。改它比改数据域更能把固件逼到 `ST_ProtErr` 那条路 ——
    数据域动一个字节仍是合法帧(会被当成另一条报文), 而 CS 对不上是**格式**不合法。
    作为 645 的帧结构知识住这儿; 要的是"一帧乱帧", 不是"某一处调用点的临时写法"。
    """
    body = bytearray(bytes(frame).lstrip(b"\xfe"))   # 收帧层从第一个 0x68 起才收, 前导 FE 不算帧体
    body[-2] ^= 0xFF
    return frame_types.Frame(bytes(body), frame_types.PROTO_645)




def rs485_dispatch_roundtrip(ser, sess=None, bp_698=None, bp_645=None, bp_645_rx=None,
                             oad=DISP_OAD, hit_wait=3.0, join_extra=8.0, junk_wait=2.0):
    """7-3 判过积木: 『485 口帧进出、协议派发与乱帧容错』。

    四帧的顺序就是判据本身(每一步读的是**上一帧**留在固件里的状态):
      · 第 1 帧 645 读日期时间(发两次, 见下) → 停 `Platform\\Communicate.c:338`
        (`g_ProtSt[port] = 0`): ① 这一句在 `if (sta645 == ST_NeedAck)` 里, 走得到 = 645 支认下了它;
        ② 另发一次, 停在 `Communicate.c:332`(`Analyse_645Prot` 的调用行)读 `g_RS485Buf`
        起 len(frame) 个字节与自己发出的帧对照。
      ⚠ ② 的读点**不能**放在 ① 那个 `:338` 停点上 —— 实测(7-3 首跑): `Analyse_645Prot` 把应答
        **原地写回同一个缓冲**(`pBuff = g_RS485Buf`, Communicate.c:318; `:622` 的发送口也从它取),
        走到 `:338` 时缓冲里装的已经是**应答**: 那一跑读回的是
        `… 68 91 0B 3F 34 33 37 39 76 …`(应答的 DI 与数据域, 减 0x33 解出 08:43:06 与同刻 698
        表钟的 08:43:07 对得上), 与发出的请求永远不等。那是读点错, 不是固件错 —— 拿它判固件,
        任何正确固件都不满足。`:332` 是调用行, 停在它上面时请求还没被覆盖, 判据原意(收帧缓冲
        错位/截断/粘帧)才成立。所以这一帧**发两次**, 两次都是只读抄读帧。
      · 第 2 帧 698 读表钟 → 停 `Application\\DLT698Link.c:283`(`Analyse_698Prot` 首条可执行语句):
        ③ 停住这一刻本帧还没判完, `g_ProtSt[port]` 装的还是第 1 帧跑完时写下的值 ⇒ 它答的正是
          "第 1 帧被当成什么派发的", 期望 0(645); ④ 同一次停住读入参 `port` 与 `pFrame`。
      · 第 3 帧 CS 改坏的 645 帧: ⑤ 期望 `:338` **不**命中(挡住); ⑥ 它跑完后 `g_ProtSt[port]`
        仍是第 2 帧留下的 1(没被误派发)—— 用第 4 帧的停住把它读出来。
      · 第 4 帧 698 读表钟 → 停 `:283`, 读 `g_ProtSt[port]` == 1。

    ⚠ 四个锚点都是**照固件源码核过的**, 不许照着台账旧文抄:
      · `:338` 而不是 `:334`(那句 `if (sta645 == ST_NeedAck)`)或 `DLT645Link.c:221`
        (`Analyse_645Prot` 首条可执行语句)—— 后两处**每一帧都过**(645 是先试的那一支, 698 帧
        也从 `:332` 走一遍), 停在那儿分不出"这帧是 645 还是 698"。
      · `:332` 而不是 `:334` —— 优化后 `:334` 解析成 `bl Analyse_645Prot` **之后**那一条
        (0x1f4e8), 停在它上面时应答已经写回缓冲, 与 `:338` 是同一个下场。
      · `:283` 而不是台账原写的 `DLT698Link.c:307` —— `:307` 那句 `CMD_Relay_Caculator_And_Master`
        只在 `g_AddrLog == 0x01` 保护下跑, 普通抄读帧根本不走它(永不命中的断点)。
      · 645 支那一半**没有**第二个"帧到即停"口可用: 一个被 645 支拒掉的帧(`ST_ProtErr`)会继续
        往下走到 `:352` 的 698 解析 —— 所以"乱帧进了 698 解析链"本身不说明任何事, 别拿 `:283`
        的命中与否去判乱帧(⑤ 判的是 `:338`, 见上)。
    返回 `(recs, why, scope)`; **scope 半途中止时是 `None`**(结构信号, 别让脚本嗅文案)。

    `bp_698` / `bp_645` 都传脚本里那两个模块级字面量(**四种写法之一**, 见 `is_breakpoint`)—— 两处都是"每来一帧就停"
    的高频口, 走 `with_trigger` 的元组形态(它当场挂、命中时趁停住自撤), 不收预先挂好的 bpno。
    """
    for _n, _bp in (("bp_698", bp_698), ("bp_645", bp_645), ("bp_645_rx", bp_645_rx)):
        if not is_breakpoint(_bp):
            raise ValueError("%s 不是认可的断点字面量(四种写法见 `is_breakpoint`), 收到 %r" % (_n, _bp))
    recs, why = [], []
    f645 = read_time645_dt()
    raw645 = bytes(f645).lstrip(b"\xfe")     # 收帧层在第一个 0x68 才开始往缓冲里存, 前导 FE 被丢
    f698 = encode_frame(encode_request('read', 3, oad))
    fjunk = corrupt_cs(f645)

    def add(name, ok, detail, crit=None, obs=judge.DEBUG, falsify=None):
        recs.append(rec(name, ok, detail, crit=crit, obs=obs, falsify=falsify))

    def _abort(reason, skip=()):
        """半途中止: 还没记过的条目一律记 `ok=None`(没做成)。

        `skip` = 已经出过读数的条目(如 ② 在 `:332` 那一窗已记) —— 半途中止不许覆盖一条已经
        拿到的读数: 那是拿"没做成"盖住"做成了", 与拿"没做成"盖住"失败"一样是伪造账。
        """
        why.append(reason)
        runlog.emit("text", "   [白盒] %s" % reason, channel='A')
        # ⚠ `falsify` 六条**照样得写**: 缺了它, 判据会打出"认领它的证据答不出『什么固件会让它 FAIL』"
        #   —— 那是对**没做成**的制度性抱怨, 读的人会当成固件嫌疑(`frame_dispatch_roundtrip` 同律)。
        for _c, _t, _f in (("①", "645 帧认下", "这帧没被 645 支认下(地址/格式/CS 被判错) ⇒ 断点不命中"),
                           ("②", "645 帧取数正确", "收帧缓冲错位/截断/粘帧 ⇒ 字节与发出帧不等"),
                           ("③", "派发认对协议(645 支)", "被 698 解析抢走 ⇒ g_ProtSt[port] 读回 1"),
                           ("④", "698 帧原样进出与端口归属", "端口索引串了或缓冲错位 ⇒ port/pFrame 对不上"),
                           ("⑤", "乱帧被 645 支挡住", "CS 校验失守 ⇒ 乱帧被 645 支认下, :338 命中"),
                           ("⑥", "乱帧不改派发状态", "乱帧被误派发 ⇒ g_ProtSt[port] 被改写成 0")):
            if _c in skip:
                continue
            add("断[B/C] %s %s" % (_c, _t), None, "半途中止: " + reason, crit=_c, falsify=_f)
        return recs, why, "ok"

    runlog.emit("text", "\n== 7-3 RS485 帧进出与派发 (485 口注入 645/698/乱帧) ==", channel='A')
    runlog.emit("text", "   第 1 帧 645 %d 字节(含 4 个前导 FE): %s" % (len(f645), bytes(f645).hex(" ").upper()), channel='A')
    runlog.emit("text", "   第 2/4 帧 698 %d 字节: %s" % (len(f698), bytes(f698).hex(" ").upper()), channel='A')
    runlog.emit("text", "   第 3 帧乱帧(CS 改坏) %d 字节: %s" % (len(fjunk), bytes(fjunk).hex(" ").upper()), channel='A')

    # 停住时要读的量。**逐字节列 key 而不是读整数组** —— 与 `frame_dispatch_roundtrip` 同一律:
    # `kwh_num` 吃的就是 `-data-evaluate-expression` 的单值文本, 整数组的文本形态是另一回事。
    keys645 = tuple("g_RS485Buf[%d]" % i for i in range(len(raw645)))
    keys698 = tuple("pFrame[%d]" % i for i in range(len(f698)))

    if sess is None:
        return _abort("本次没有断点会话(没接探针) ⇒ 判①②③④⑤⑥ 没做成")

    try:
        # ---- 第 1 帧 645(第一次发): ② 收帧缓冲取数正确 ----
        # ⚠ 这一窗的停点是**解析入口**(`Analyse_645Prot` 的调用行), 不是 ① 那个 `:338` ——
        #   `:338` 上缓冲里已经是被原地写回的应答(理由见本函数 docstring 的 ⚠)。
        r0 = sess.with_trigger(bp_645_rx, send_rs485_645, ser, f645, timeout=hit_wait,
                               _join=join_extra,
                               _vars=("port", "g_ComAdr[port]") + keys645,
                               _pair_name="7-3 第 1 帧 645 收帧缓冲(解析入口)")
        h0, v0 = r0.get("hit"), r0.get("vars") or {}
        if r0.get("error") is not None:
            runlog.emit("text", "   !! 触发那一侧抛了异常(帧可能没发出去): %s" % r0.get("error"), channel='A')
        if h0 is None:
            add("断[C] ② 645 帧取数正确", None,
                "645 帧发出后 %.1fs 内没等到 %s 命中 ⇒ 本次没做成(收帧缓冲无从读起)"
                % (hit_wait, breakpoint.text(bp_645_rx)),
                crit="②", falsify="收帧缓冲错位/截断/粘帧 ⇒ 字节与发出帧不等")
        else:
            runlog.emit("text", "   [白盒] 断[D] 收帧停在 %s | port=%s | g_ComAdr[port]=%s"
                  % (h0.where(), v0.get("port"), v0.get("g_ComAdr[port]")), channel='A')
            got645 = vars_bytes(v0, keys645)
            runlog.emit("text", "   [白盒] 645 收帧缓冲起 %d 字节 = %s"
                  % (len(raw645), got645.hex(" ").upper() if got645 else "(读不全)"), channel='A')
            if kwh_num(v0.get("port")) != DISP_PORT_485:
                add("断[C] ② 645 帧取数正确", None,
                    "停住的那一帧不归 485 口(port=%s) ⇒ 本次不据此判固件" % (v0.get("port"),),
                    crit="②", falsify="收帧缓冲错位/截断/粘帧 ⇒ 字节与发出帧不等")
            elif got645 is None:
                add("断[C] ② 645 帧取数正确", None,
                    "g_RS485Buf 这一次没读全 ⇒ 本次没做成",
                    crit="②", falsify="收帧缓冲错位/截断/粘帧 ⇒ 字节与发出帧不等")
            else:
                same2 = (got645 == raw645)
                add("断[C] ② 645 帧取数正确", same2,
                    "收帧缓冲 %d 字节 %s; 发出的是(去 FE) %s; 逐字节%s; g_ComAdr[port]=%s(帧长 %d); "
                    "读点 %s(解析入口, 应答还没写回缓冲)"
                    % (len(got645), got645.hex(" ").upper(), raw645.hex(" ").upper(),
                       "全等" if same2 else "**不等**", v0.get("g_ComAdr[port]"), len(raw645),
                       h0.where()),
                    crit="②", falsify="收帧缓冲错位/截断/粘帧 ⇒ 字节与发出帧不等")

        # ---- 第 1 帧 645(再发一次): ① 认下 ----
        r1 = sess.with_trigger(bp_645, send_rs485_645, ser, f645, timeout=hit_wait,
                               _join=join_extra, _vars=("port",),
                               _pair_name="7-3 第 1 帧 645 读日期时间")
        h1, v1 = r1.get("hit"), r1.get("vars") or {}
        if r1.get("error") is not None:
            runlog.emit("text", "   !! 触发那一侧抛了异常(帧可能没发出去): %s" % r1.get("error"), channel='A')
        if h1 is None:
            return _abort("645 帧发出后 %.1fs 内没等到 %s 命中"
                          % (hit_wait, breakpoint.text(bp_645)), skip=("②",))
        runlog.emit("text", "   [白盒] 断[C] 第 1 帧 停在 %s | port=%s" % (h1.where(), v1.get("port")), channel='A')

        # ---- ① 645 帧认下 ----
        add("断[C] ① 645 帧认下", True,
            "%s 在 %.1fs 内命中(停在 %s); 注入帧 %d 字节(去 FE 后 %d 字节)"
            % (breakpoint.text(bp_645), hit_wait, h1.where(), len(f645), len(raw645)),
            crit="①", falsify="这帧没被 645 支认下(地址/格式/CS 被判错) ⇒ 断点不命中")

        # ---- 第 2 帧 698: ③ 派发认对协议(读的是第 1 帧跑完时写下的值) + ④ 原样进出 ----
        r2 = sess.with_trigger(bp_698, send_rs485_698, ser, f698, oad, timeout=hit_wait,
                               _join=join_extra,
                               _vars=("port", "len", "g_ProtSt[port]") + keys698,
                               _pair_name="7-3 第 2 帧 698 读表钟")
        h2, v2 = r2.get("hit"), r2.get("vars") or {}
        if r2.get("error") is not None:
            runlog.emit("text", "   !! 触发那一侧抛了异常(帧可能没发出去): %s" % r2.get("error"), channel='A')
        if h2 is None:
            runlog.emit("text", "   [白盒] 第 2 帧发出后 %.1fs 内没等到 %s 命中"
                  % (hit_wait, breakpoint.text(bp_698)), channel='A')
            for _c, _t, _f in (("③", "派发认对协议(645 支)",
                                "被 698 解析抢走 ⇒ g_ProtSt[port] 读回 1"),
                               ("④", "698 帧原样进出与端口归属",
                                "端口索引串了或缓冲错位 ⇒ port/pFrame 对不上")):
                add("断[B] %s %s" % (_c, _t), None,
                    "第 2 帧 698 发出后没等到 %s 命中 ⇒ 本次没做成(第 1 帧的派发结果无从读起)"
                    % (breakpoint.text(bp_698)), crit=_c, falsify=_f)
        else:
            runlog.emit("text", "   [白盒] 断[B] 第 2 帧 停在 %s | port=%s | len=%s | g_ProtSt[port]=%s"
                  % (h2.where(), v2.get("port"), v2.get("len"), v2.get("g_ProtSt[port]")), channel='A')
            proto2 = kwh_num(v2.get("g_ProtSt[port]"))
            add("断[B] ③ 派发认对协议(645 支)", proto2 == DISP_PROTO_645,
                "第 2 次停住时 g_ProtSt[%s]=%s(装的是第 1 帧 645 跑完时固件写下的派发结果); "
                "0=645帧 1=698帧 ⇒ %s"
                % (v2.get("port"), v2.get("g_ProtSt[port]"),
                   "固件把它当 645 派发了" if proto2 == DISP_PROTO_645
                   else "**读回 %s** —— 没被认作 645" % (proto2,)),
                crit="③", falsify="被 698 解析抢走 ⇒ g_ProtSt[port] 读回 1")

            got698 = vars_bytes(v2, keys698)
            len2 = kwh_num(v2.get("len"))
            if got698 is None:
                add("断[B] ④ 698 帧原样进出与端口归属", None,
                    "入参 pFrame 这一次没读全 ⇒ 本次没做成",
                    crit="④", falsify="端口索引串了或缓冲错位 ⇒ port/pFrame 对不上")
            else:
                ok4 = (kwh_num(v2.get("port")) == DISP_PORT_485
                       and got698 == bytes(f698) and len2 == len(f698))
                add("断[B] ④ 698 帧原样进出与端口归属", ok4,
                    "port=%s(期望 %d) | len=%s(期望 %d) | 解析口拿到的 %d 字节 %s, 逐字节%s"
                    % (v2.get("port"), DISP_PORT_485, v2.get("len"), len(f698), len(got698),
                       got698.hex(" ").upper(),
                       "全等" if got698 == bytes(f698) else "**不等**"),
                    crit="④", falsify="端口索引串了或缓冲错位 ⇒ port/pFrame 对不上")

        # ---- 第 3 帧 乱帧: ⑤ :338 不命中 ----
        r3 = sess.with_trigger(bp_645, send_rs485_junk, ser, fjunk, junk_wait, timeout=hit_wait,
                               _join=join_extra, _vars=("port",),
                               _pair_name="7-3 第 3 帧 乱帧(CS 改坏)")
        h3 = r3.get("hit")
        report_trigger("7-3 第 3 帧 乱帧 → %s" % (breakpoint.text(bp_645)), r3, hit_expected=False)
        if r3.get("error") is not None and h3 is None:
            # 触发线程自己抛了(如串口写失败) —— 那这帧**根本没发出去**, 不命中就不是固件挡住的
            add("断[C] ⑤ 乱帧被 645 支挡住", None,
                "乱帧那一侧触发报错(%s), 这帧可能没发出去 ⇒ 本次没做成" % (r3.get("error"),),
                crit="⑤", falsify="CS 校验失守 ⇒ 乱帧被 645 支认下, :338 命中")
        else:
            add("断[C] ⑤ 乱帧被 645 支挡住", h3 is None,
                "%s 在 %.1fs 内%s; 乱帧 = 第 1 帧的同一条 645 帧, 只把 CS(倒数第二字节)改成 %s"
                % (breakpoint.text(bp_645), hit_wait, "未命中" if h3 is None else "**命中了**",
                   "%02X" % bytes(fjunk)[-2]),
                crit="⑤", falsify="CS 校验失守 ⇒ 乱帧被 645 支认下, :338 命中")

        # ---- 第 4 帧 698: ⑥ 乱帧没改派发状态(读的是第 2 帧留下的值) ----
        r4 = sess.with_trigger(bp_698, send_rs485_698, ser, f698, oad, timeout=hit_wait,
                               _join=join_extra, _vars=("port", "g_ProtSt[port]"),
                               _pair_name="7-3 第 4 帧 698 读表钟(乱帧之后的见证帧)")
        h4, v4 = r4.get("hit"), r4.get("vars") or {}
        if h4 is None:
            add("断[B] ⑥ 乱帧不改派发状态", None,
                "第 4 帧 698 发出后 %.1fs 内没等到 %s 命中 ⇒ 本次没做成(乱帧是否改写了派发状态"
                "无从读起; 固件在乱帧之后要重同步一次, 也可能就是那一下没接上)"
                % (hit_wait, breakpoint.text(bp_698)),
                crit="⑥", falsify="乱帧被误派发 ⇒ g_ProtSt[port] 被改写成 0")
        else:
            proto4 = kwh_num(v4.get("g_ProtSt[port]"))
            add("断[B] ⑥ 乱帧不改派发状态", proto4 == DISP_PROTO_698,
                "第 4 次停住时 g_ProtSt[%s]=%s(装的是第 2 帧 698 跑完时写下的 1; 乱帧若被误派发"
                "成 645 就会在这儿读回 0) ⇒ %s"
                % (v4.get("port"), v4.get("g_ProtSt[port]"),
                   "乱帧没改它" if proto4 == DISP_PROTO_698
                   else "**乱帧把它改成了 %s**" % (proto4,)),
                crit="⑥", falsify="乱帧被误派发 ⇒ g_ProtSt[port] 被改写成 0")
        return recs, why, "ok"
    finally:
        # 撤断点只能在停住态(见 `breakpoint.clear_breaks` 的 ⚠: 核一跑起来 MI 命令就石沉大海)。
        # `with_trigger` 收 (文件,行号) 时命中路径会趁停住自撤、没命中时自己补撤; 这里兜底
        # "已命中但后面某步抛了"那种残局 —— 留着断点它自己会把核撂停, 其后每条串口帧整帧无应答。
        try:
            if sess.breakpoints():
                sess.ensure_stopped()
                sess.clear_breaks()
        finally:
            sess.ensure_running()
