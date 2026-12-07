# -*- coding: utf-8 -*-
"""frame_dispatch —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog
from application.debug.observations import is_breakpoint
from swdbg import breakpoint
from meterlib.p698 import decode_frame, encode_frame, encode_request, extract_frame

from meterlib.transport import exchange_bytes

from common import judge


from common.judge import rec
from application.services_debug.energy import kwh_num
from application.services_debug.spi_link import vars_bytes



# ============ 7-1 管理芯帧进出与派发(485 口/蓝牙口各注入一次 698 帧 + 停解析口取证) ============
DISP_OAD = "40000200"      # 读表钟。选它不选别的: 读钟**不受 698 安全判定(Chk_SafeMode)管** ——


#                            读记录/读冻结在厂外态会一律 DAR=20 打回(按设备应答记录)
DISP_PORT_485 = 1          # PT_485_M(枚举见 Config/MengXi/UserCfg.h:378)。本机的 CP210x 是 USB-485 桥


DISP_PORT_BLE = 4          # PT_BLE_M —— 蓝牙模组那条口(TaskBluet.c 全程用它调 Analyse_698Prot)


DISP_PROTO_698 = 1         # g_ProtSt 取值: 0=645帧, 1=698帧(Communicate.c:115 的声明注释)


DISP_PORT_NAME = {DISP_PORT_485: "PT_485_M", DISP_PORT_BLE: "PT_BLE_M"}




def _disp_port_name(port):
    """口号 → 人认得出的名字。**认不出就照原样报号**, 不猜(PORT_ENUM 里还有别的口)。"""
    return "%s=%s" % (DISP_PORT_NAME[port], port) if port in DISP_PORT_NAME else str(port)




# ⑤ 判过用的那条等式: g_ComLen == u16Len + 3。那个 3 是**计入 g_ComLen 的中断前导数**
# (= `C_PreNum`-1); 线上另有第 4 个前导 0xFE 由 `OpenTx_UART4`(CpuCfg.c:1047)直接写、不进 g_ComLen。
# 依据(源码逐字节): 发送空中断 `IRQHandler_IR`(Communicate.c:725-738)每中断写 1 字节 ——
# `g_PreNum < C_PreNum` 写 0xFE、否则写 `g_BLEMBuff[g_ComAdr++ % 256]`(:538 自增在前, :736 才取),
# 而 `:438` 已把 `g_PreNum` 清 0、`:439` 把 `g_ComAdr` 清 0 ⇒ 前 3 个中断写 FE, 第 4 个起从
# 缓冲区下标 0 逐字节写。所以线上 = 4 个 FE + 缓冲区那一整包(本帧 59 字节), 共 u16Len+4 字节。
DISP_TX_PRE = 3



DISP_BUF_DUMP = 64         # 停住时从 g_BLEMBuff 起逐字节读几个(本帧那条应答 59 字节, 留出余量)



# 模组外壳(19 字节头)里的地址域与保留域 —— 头布局见 `Application\TaskBluet.c` 的 `Blue_frameheadType`:
# `sta0(1) | u16len(2) | type(1) | comm(4) | addr(6, 偏移 8..13) | reserve(4, 偏移 14..17) | sta1(1)`。
# ⑧ 比的就是偏移 8..13 那 6 个字节; 地址对照试验(不认领判据那一条)改这 6 个字节之外,
# 还要用保留域第 1 个字节(`g_BLEMBuff[14]`)把校验和补平 —— 校验和是整头加数据的 8 位和
# (`Blue_645_checksum`), 地址一动校验和就跟着变, 模组据此丢帧。
DISP_ADDR_OFF = 8


DISP_ADDR_BYTES = 6


DISP_BUF_ADDR = tuple("g_BLEMBuff[%d]" % i
                      for i in range(DISP_ADDR_OFF, DISP_ADDR_OFF + DISP_ADDR_BYTES))


DISP_BUF_RESERVE = "g_BLEMBuff[14]"




def disp_inject_allow():
    """7-1 的注入白名单 —— **必须在会话构造时点名**(白名单精确匹配符号名, 事后补不了)。

    收两组: 地址对照试验要改的"回程目的地地址"那 6 个字节加补校验和用的保留域 1 个字节,
    以及各口共用的"推多长"`g_ComLen[PT_BLE_M]`。别的量一律不许从这个脚本写。
    """
    return DISP_BUF_ADDR + (DISP_BUF_RESERVE, "g_ComLen[%d]" % DISP_PORT_BLE)




# 7-1 九条判据各自的「什么样的固件会让它 FAIL」——**单点**, 脚本按 `crit` 取。
# ⚠ 缺了它, 判据会打出"认领它的证据答不出『什么固件会让它 FAIL』" —— 那是对没做成的制度性
#   抱怨, 读的人会当成固件嫌疑。改这里就得同步改三个 roundtrip 里的同名文字。
# ⚠ ①~④ 在 485 段与蓝牙去程段**各判一次**(判据名靠 `tag` 分得开), 两段取的是同一条 ——
#   这不是重复: 两段走的是两条口, 各有各的"没进解析链"。
DISP_FALSIFY = {
    "①": "帧没进 698 解析链 ⇒ 断点不命中; 被 645 分支截走也走不到 :283",
    "②": "端口索引串了 ⇒ port 不是发帧那条口",
    "③": "缓冲错位/截断 ⇒ 字节与发出帧不等",
    "④": "被 645 分支截走 ⇒ g_ProtSt[port] 读回 0",
    "⑤": "发送状态机按别的字节数推 ⇒ g_ComLen[port] 与 u16Len+%d 不等" % DISP_TX_PRE,
    "⑥": "发送中断没把这一包送完 ⇒ 放行后回读到 g_ComLen[%d] > 0" % DISP_PORT_BLE,
    "⑦": "固件把这一包组错了(长度域/校验和/对象号) ⇒ 校验不通过, 或回的不是被请求的 %s"
          % DISP_OAD,
    "⑧": "固件把回程地址写成常量 ⇒ 与模组用的那个地址不等",
    "⑨": "固件把回程地址写成常量 ⇒ 模组丢帧 ⇒ 主机侧一个字节也收不到",
}




def frame_dispatch_criteria():
    """7-1 的**预设判据条目**。

    """
    return {
        "①": "帧到即停: 从 485 口或蓝牙口发一帧 698 读表钟(单播本表地址), DLT698Link.c:283 "
              "Analyse_698Prot 首条可执行语句 3 s 内命中",
        "②": "端口归属: ① 停住时读当前帧入参 port, == 发帧走的那条口(485 口跑=1/PT_485_M; "
              "蓝牙口跑=4/PT_BLE_M)",
        "③": "取数正确: ① 停住时读入参 pFrame 起 len(frame) 个字节, 逐字节等于脚本发出的那一帧",
        "④": "派发认对协议: 放行让这帧跑完, 再发同一条帧仍停 断[B], 读 g_ProtSt[port] "
              "== 1(1=698帧, 0=645帧)",
        "⑤": "回程推得不多不少: 蓝牙口那条应答在发送状态机里读 u16Len / g_ComLen[port] / "
              "g_ComAdr[port], 判过 = g_ComAdr[port]==0(从缓冲区偏移 0 起送)且 "
              "g_ComLen[port]==u16Len+3(线上 = 4 个前导 0xFE + 缓冲区那一整包: 1 个前导由 "
              "OpenTx_UART4 直接写、不进 g_ComLen, 3 个由发送空中断写、计入 g_ComLen)",
        "⑥": "管理芯把这一包推完了: 停 断[C] 那一停放行、主机侧等满 wait 秒之后回读 g_ComLen[port], "
              "判过 = 0；:426 刚把它置成 u16Len+3, 而递减它的地方只有发送空中断里的 "
              "INT_TxByte(Communicate.c:540), 回读 0 ⇒ 那一整包已逐字节写进 UART4 发送寄存器; "
              "停在 >0 ⇒ 这一包没被送完",
        "⑦": "回程那一包是合法 698 应答: 停 断[C] 那一停读到的 g_BLEMBuff 里那一整包, 按 698 规则"
              "逐字节校验通过(长度域 L / HCS / FCS / 帧尾 16), 且它的 APDU 是对被请求对象 "
              "40000200 的 GetResponse(85) —— ⑤ 只管推的字节数与起点, 判不出这一包内容对不对",
        "⑧": "回程目的地地址对: 停 断[B] 读模组发给管理芯那一帧的地址域(g_BLEMBuff[8..13]), 停 断[C] "
              "读回程那一帧同一个域, 判过 = 两者逐字节相等(应答要按模组用的那个地址抄回去, "
              "模组只认目的地是它的帧)",
        "⑨": "主机侧收到那条应答: 断[C] 那一停放行之后, 主机侧(蓝牙这条链路的收方向)收到 ≥1 字节 "
              "—— ⑧ 判的是回程地址写对没有, 这一条判的是它真走到了主机; 地址写错时模组丢掉它, "
              "主机侧一个字节也收不到",
    }




def send_clock_698(ser, frame, oad, wait=2.0):
    """7-1 的触发动作: 把这帧发出去并收应答(由 `with_trigger` 放在**后台线程**里跑)。

    单拎成具名函数是为了让 `with_trigger` 的日志能打出触发干了什么(它取 `fn.__name__`)。
    ⚠ 功能名里**不写协议词** —— "[698]" 那一格是帧自己的属性(`frame_types.Frame`), 再写一遍就是两条
      通道说同一件事(`_check_loghead` 判据③)。
    """
    return exchange_bytes(ser, frame, wait=wait, tag='disp_698', what='读表钟 OAD %s(7-1 帧进出/派发 注入帧)' % oad)




def frame_dispatch_roundtrip(ser, sess=None, bp_parse=None, oad=DISP_OAD, port=DISP_PORT_485,
                             tag="", relay=True, hit_wait=3.0, join_extra=8.0):
    """7-1 判过积木: 『管理芯侧帧进出 + 消息派发』(发一帧 698, 停解析口取证)。

    为什么这样切(每一步对应规格 ①~④ 的哪一条):
      · ① —— 停 `Application\\DLT698Link.c:283`(`Analyse_698Prot` **首条可执行语句**):
        帧到即停。**不是**签名行(打不上), **也不是** `:307` —— 那句 `CMD_Relay_Caculator_And_Master`
        只在 `g_AddrLog == 0x01` 保护下跑, 普通抄读帧根本不走它(照抄那个锚点会做出一个永不命中的断点)。
      · ② —— 停住时读当前帧的入参 `port`: 这帧归哪条口。
      · ③ —— 停住时读入参 `pFrame` 起 `len(frame)` 个字节: 解析口拿到的就是这一帧。
      · ④ —— 放行后**重发一帧**, 在第二次停住时读 `g_ProtSt[port]`: 停住这一刻本帧还没判完, 那个值
        是**上一帧**跑完时固件写下的 ⇒ 它答的正是"第 1 帧被当成什么派发的"。**先在第 1 帧停住时读一次
        基线** —— 否则"它本来就是 1"会被当成判过(这个洞 `spi_link_roundtrip` 的 ④ 也踩过)。

    ⚠ `relay=False` 时**不做 ④**, 只出 ①②③。④ 读的 `g_ProtSt[port]==1` 是 **485 口那条路**的派发
      标记 —— 它由 `Communicate.c:357` 写。**蓝牙口不走那一句**: 蓝牙帧由 `Blue_645_analysedata`
      剥壳(`:329`), 那条路在 `:338` 把 `g_ProtSt[port]` 写成 **0**。拿 ④ 去判蓝牙口, 判出来的是
      "这条通路不写那个标记", 不是"固件派发错了"。蓝牙口"有没有被当 698 认"由 `ble_reply_roundtrip`
      的 ⑤ 答(认不出 698 就走不到发送状态机)。

    `ser` 是**发帧走的那条通路**: 串口对象或 `meterlib.ble.BleLink` 都行(`BleLink` 与
    `transport.RawCom` 同形, `send_frame` 一行都不用改) —— `port` 说的是它在管理芯里落哪条口,
    两者必须对上, 否则 ② 判的就是错的。
    `tag` 非空时接在每条判据名后面(同一子项要跑两遍时用它分开, 如 `"(蓝牙支)"`)。
    返回 `(recs, why, scope)`; **scope 半途中止时是 `None`**(结构信号, 别让脚本嗅文案)。

    `sess` 传 `ctx.g`(没会话就是 `None`, 那时 ①②③④ 记"没做成"); `bp_parse` 传脚本里那个模块级
    字面量 **(文件, 行号)** —— 走 `with_trigger` 的元组形态(它当场挂、命中时趁停住自撤), 不收
    预先挂好的 bpno: `:283` 是"每来一帧就停"的高频口, 跨次复用的 bpno 会把中间没人管的帧全撞哑。
    """
    if not is_breakpoint(bp_parse):
        raise ValueError("bp_parse 要断点写法 (文件, 行号) / ('call'|'prev', 函数, 被调, n) / ('func', 函数名), 收到 %r" % (bp_parse,))
    recs, why = [], []
    frame = encode_frame(encode_request('read', 3, oad))

    def add(name, ok, detail, crit=None, obs=judge.DEBUG, falsify=None):
        recs.append(rec(name, ok, detail, crit=crit, obs=obs, falsify=falsify))

    def nm(code, what):
        """判据名: 同一子项跑两遍(485 口 / 蓝牙口)时靠 `tag` 分得开。"""
        return "断[B] %s %s%s" % (code, what, tag)

    def _abort(reason):
        why.append(reason)
        runlog.emit("text", "   [白盒] %s" % reason, channel='A')
        # ⚠ `falsify` 四条**照样得写**: 缺了它, 判据会打出"认领它的证据答不出『什么固件会让它 FAIL』"
        #   —— 那是对**没做成**的制度性抱怨, 读的人会当成固件嫌疑(`spi_link_roundtrip` 同律)。
        for _c, _t, _f in (("①", "帧到即停", "帧没进 698 解析链 ⇒ 断点不命中"),
                           ("②", "端口归属", "端口索引串了 ⇒ port 不是发帧那条口"),
                           ("③", "取数正确", "收帧缓冲错位/截断 ⇒ 字节与发出帧不等"),
                           ("④", "派发认对协议", "被 645 分支截走 ⇒ g_ProtSt[port] 读回 0")):
            add(nm(_c, _t), None, "半途中止: " + reason, crit=_c, falsify=_f)
        return recs, why, "ok"

    runlog.emit("text", "\n== 7-1 管理芯帧进出与派发 (注入 698 读表钟 / 停 DLT698Link.c:283%s) ==" % tag, channel='A')
    runlog.emit("text", "   发帧走 %s 口, 注入帧 %d 字节: %s"
          % (_disp_port_name(port), len(frame), bytes(frame).hex(" ").upper()), channel='A')

    # 停住时要读的量。**逐字节列 key 而不是读整数组** —— 与 `spi_link_roundtrip` 同一律:
    # `kwh_num` 吃的就是 `-data-evaluate-expression` 的单值文本, 整数组的文本形态是另一回事。
    pkeys = tuple("pFrame[%d]" % i for i in range(len(frame)))
    keys1 = ("port", "len", "g_ComAdr[port]", "g_ProtSt[port]") + pkeys
    port_exp = port                # 停住时读回的那个 `port` 与它比(别拿它当容器名, 见下)

    if sess is None:
        return _abort("本次没有断点会话(没接 J-Link) ⇒ 判①②③④ 没做成")

    try:
        # ---- 第 1 帧: ① 帧到即停 + ② 端口归属 + ③ 取数正确 ----
        r1 = sess.with_trigger(bp_parse, send_clock_698, ser, frame, oad, timeout=hit_wait,
                               _join=join_extra, _vars=keys1,
                               _pair_name="7-1 第 1 帧 698 读表钟")
        h1, v1 = r1.get("hit"), r1.get("vars") or {}
        if r1.get("error") is not None:
            runlog.emit("text", "   !! 触发那一侧抛了异常(帧可能没发出去): %s" % r1.get("error"), channel='A')
        if h1 is None:
            return _abort("第 1 帧发出后 %.1fs 内没等到 %s 命中" % (hit_wait, breakpoint.text(bp_parse)))
        runlog.emit("text", "   [白盒] 断[B] 第 1 帧 停在 %s | port=%s | len=%s | g_ComAdr[port]=%s | "
              "g_ProtSt[port] 基线=%s"
              % (h1.where(), v1.get("port"), v1.get("len"),
                 v1.get("g_ComAdr[port]"), v1.get("g_ProtSt[port]")), channel='A')
        got = vars_bytes(v1, pkeys)
        runlog.emit("text", "   [白盒] 解析口拿到的 %d 字节 = %s"
              % (len(frame), got.hex(" ").upper() if got else "(读不全)"), channel='A')
        got_port = kwh_num(v1.get("port"))
        base = kwh_num(v1.get("g_ProtSt[port]"))

        # ---- ① 帧到即停 ----
        add(nm("①", "帧到即停"), True,
            "%s 在 %.1fs 内命中(停在 %s); 注入帧 %d 字节 %s"
            % (breakpoint.text(bp_parse), hit_wait, h1.where(), len(frame),
               bytes(frame).hex(" ").upper()),
            crit="①", falsify="帧没进 698 解析链 ⇒ 断点不命中; 被 645 分支截走也走不到 :283")

        # ---- ② 端口归属 ----
        if got_port is None:
            add(nm("②", "端口归属"), None, "入参 port 这一次没读到 ⇒ 本次没做成",
                crit="②", falsify="端口索引串了 ⇒ port 不是发帧那条口")
        else:
            ok2 = (got_port == port_exp)
            add(nm("②", "端口归属"), ok2,
                "port=%d; 发帧走的填的是 %s ⇒ %s"
                % (got_port, _disp_port_name(port_exp),
                   "对上" if ok2 else "**对不上** —— 这帧不是从那条口进来的"),
                crit="②", falsify="端口索引串了 ⇒ port 不是发帧那条口")

        # ---- ③ 取数正确 ----
        if got_port != port_exp:
            add(nm("③", "取数正确"), None, "② 没判过(这帧不归发帧那条口) ⇒ 本次不据此判固件",
                crit="③", falsify="缓冲错位/截断 ⇒ 字节与发出帧不等")
        elif got is None:
            add(nm("③", "取数正确"), None,
                "入参 pFrame 这一次没读全(断点停在 pFrame 的空洞区间?) ⇒ 本次没做成",
                crit="③", falsify="缓冲错位/截断 ⇒ 字节与发出帧不等")
        else:
            same = (got == bytes(frame))
            add(nm("③", "取数正确"), same,
                "解析口拿到的 %d 字节 %s; 发出的是 %s; 逐字节%s; g_ComAdr[port]=%s / len=%s"
                % (len(got), got.hex(" ").upper(), bytes(frame).hex(" ").upper(),
                   "全等" if same else "**不等**", v1.get("g_ComAdr[port]"), v1.get("len")),
                crit="③", falsify="缓冲错位/截断 ⇒ 字节与发出帧不等")

        # ---- ④ 派发认对协议(第 2 帧; 读的是第 1 帧跑完时写下的值) ----
        # ⚠ 蓝牙口不做这一条(见函数头): 那条路把 g_ProtSt 写成 0, 是写法不是派发结果。
        if not relay:
            return recs, why, "ok"
        r2 = sess.with_trigger(bp_parse, send_clock_698, ser, frame, oad, timeout=hit_wait,
                               _join=join_extra, _vars=("g_ProtSt[port]", "port"),
                               _pair_name="7-1 第 2 帧 698 读表钟%s" % tag)
        h2, v2 = r2.get("hit"), r2.get("vars") or {}
        if h2 is None:
            add(nm("④", "派发认对协议"), None,
                "第 2 帧发出后 %.1fs 内没等到 %s 命中 ⇒ 本次没做成(第 1 帧的派发结果无从读起)"
                % (hit_wait, breakpoint.text(bp_parse)),
                crit="④", falsify="被 645 分支截走 ⇒ g_ProtSt[port] 读回 0")
        else:
            proto = kwh_num(v2.get("g_ProtSt[port]"))
            add(nm("④", "派发认对协议"), proto == DISP_PROTO_698,
                "第 2 次停住时 g_ProtSt[%s]=%s(装的是第 1 帧跑完时固件写下的派发结果; "
                "第 1 次停住时基线=%s); 1=698帧 0=645帧 ⇒ %s"
                % (v2.get("port"), v2.get("g_ProtSt[port]"), base,
                   "固件把它当 698 派发了" if proto == DISP_PROTO_698
                   else "**读回 %s** —— 没被认作 698" % (proto,)),
                crit="④", falsify="被 645 分支截走 ⇒ g_ProtSt[port] 读回 0")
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




def disp_reply_frame_ok(buf, ul, oad):
    """停住时读到的那一整包 → (ok, 说明): 里面那条 698 应答帧是不是合法、回的对不对。

    为什么要它: ⑤ 判的是"推的字节数与起点", 判不出这一包**内容** —— 固件把长度域或校验和算错、
    回了别的对象, ⑤⑥ 照样全绿。这一条把"推出去的是不是一条合法应答"钉住。

    怎么挑那条 698 帧: 缓冲区前面是模组外壳(`68 | u16len | … | 68`), 698 帧在后头。逐个 `68`
    按帧自己的长度域 L 切出 `L+2` 字节再校验(`validate_698` 要求整段长度恰好 == L+2, 而缓冲区里
    这一包**后面还有残留字节** —— 实测读 64 字节时最后 5 个是上一包的旧值, 直接拿整段去校会
    一律判"长度不符"), 取第一个通过的 —— **不依赖外壳字段的语义**(那是模组的事, 不是本子项要判的)。
    """
    pkt = bytes(buf[:ul]) if ul else bytes(buf)
    for j in range(len(pkt)):
        if pkt[j] != 0x68 or j + 4 > len(pkt):
            continue
        n = (pkt[j + 1] | (pkt[j + 2] << 8)) + 2          # 698 的 L 是不含首尾各 1 字节的长度
        if n < 17 or j + n > len(pkt):
            continue
        try:
            decode_frame(pkt[j:j + n])
            ok, msg = True, 'HCS/FCS正确'
        except ValueError as exc:
            ok, msg = False, str(exc)
        if not ok:
            continue
        apdu = decode_frame(extract_frame(bytearray(pkt[j:j + n])))['apdu']
        if len(apdu) < 7 or apdu[0] != 0x85:
            return False, ("缓冲区偏移 %d 起那一段 698 帧格式合法(%s), 但它不是 GetResponse: "
                           "APDU 头 = %s" % (j, msg, apdu[:8].hex(" ").upper() if apdu else "(切不出来)"))
        got = apdu[3:7].hex().upper()
        if got != oad.upper():
            return False, ("缓冲区偏移 %d 起那一段 698 帧格式合法, 但回的对象是 %s, "
                           "不是被请求的 %s" % (j, got, oad.upper()))
        return True, ("缓冲区偏移 %d 起那一段 = 合法 698 GetResponse(长度域/HCS/FCS/帧尾 全过), "
                      "回的对象 %s 与请求一致" % (j, got))
    return False, ("那一包里找不到一条能过 698 校验的帧(起 %d 字节: %s) ⇒ 组出来的不是合法 698 帧"
                   % (min(len(pkt), 32), pkt[:32].hex(" ").upper()))




def ble_peer_addr(sess, ser, frame, oad, bp_parse, tries, wait, hit_wait, join_extra):
    """停 断[B] 读**模组发给管理芯**那一帧的地址域(外壳偏移 8..13); 没取到返回 `None`。

    ⑧ 的对照物在模组那一侧 —— 回程那一帧里的地址对不对, 只有跟"模组用的是哪个"比才答得出。
    多来几次是为了把链路连起来(`BleLink` 空闲会掉线), 也是为了让停在别的口上的那几次重来。
    """
    bkeys = tuple("g_BLEMBuff[%d]" % i for i in range(DISP_BUF_DUMP))
    for k in range(max(1, int(tries))):
        r = sess.with_trigger(bp_parse, send_clock_698, ser, frame, oad, timeout=hit_wait,
                              _join=join_extra, _vars=("port",) + bkeys, wait=wait,
                              _pair_name="7-1 蓝牙去程 读模组发来的地址域")
        v, h = r.get("vars") or {}, r.get("hit")
        if h is None:
            runlog.emit("text", "   取地址第 %d 次: %.1fs 内没等到 %s 命中"
                  % (k + 1, hit_wait, breakpoint.text(bp_parse)), channel='A')
            continue
        if kwh_num(v.get("port")) != DISP_PORT_BLE:
            runlog.emit("text", "   取地址第 %d 次: 停在 %s, 不是 %s"
                  % (k + 1, h.where(), _disp_port_name(DISP_PORT_BLE)), channel='A')
            continue
        b0 = vars_bytes(v, bkeys)
        if b0 is None or len(b0) < DISP_ADDR_OFF + DISP_ADDR_BYTES:
            runlog.emit("text", "   取地址第 %d 次: g_BLEMBuff 没读出来" % (k + 1), channel='A')
            continue
        addr = bytes(b0[DISP_ADDR_OFF:DISP_ADDR_OFF + DISP_ADDR_BYTES])
        runlog.emit("text", "   [白盒] 模组发给管理芯那一帧的地址域 = %s(停在 %s)"
              % (addr.hex(" ").upper(), h.where()), channel='A')
        return addr
    runlog.emit("text", "   [白盒] 没取到模组用的那个地址 ⇒ ⑧ 本次没做成", channel='A')
    return None




def ble_reply_roundtrip(ser, sess=None, bp_send=None, bp_parse=None, oad=DISP_OAD, tries=4,
                        wait=10.0, hit_wait=3.0, join_extra=12.0):
    """7-1 蓝牙那一半的**回程**: 管理芯要把应答推给模组, 推的字节对不对 / 主机收不收得到。

    为什么与 `frame_dispatch_roundtrip` 分开: 去程与回程在固件里是两处代码 ——
    去程由 `Blue_645_analysedata` 剥掉模组外壳后送进 698 解析器(`TaskBluet.c:300`),
    回程由 `Communicate.c` 的发送状态机把组好的应答推给模组。**去程通不等于回程通**,
    判的也不是同一条, 所以不塞进同一个函数。

    · ⑤ —— 停 `Application\\Communicate.c:442`(`ComFun[port].OpenTx(C_PreCode);` = 开始推给模组),
      停住时读 `u16Len`(固件刚组好的那一整包多少字节) / `g_ComLen[port]`(中断里要推多少字节) /
      `g_ComAdr[port]`(从缓冲区第几个字节起取; `STR1`=0 ⇒ 从头送)。
      判过 = 从偏移 0 起送 且 `g_ComLen[port] == u16Len + 3`(那个 3 = 计入 g_ComLen 的中断前导数,
      线上另有第 4 个前导由 `OpenTx_UART4` 直接写、不进 g_ComLen —— 依据见 `DISP_TX_PRE` 那段)。
      ⚠ 这两个数只答得出"推的字节数对不对" —— 字节由中断那一段按 `g_ComLen` 计数从缓冲区逐个取
        (不是一次 memcpy), 所以它们答不出"这一包推给模组之后会怎么样"。那一包的目的地写成了谁,
        由 ⑧ 判; 主机侧到底收不收得到, 由 ⑨ 判。
      ⚠ 锚点为什么是 `:442` 而**不是** `:426`(`g_ComLen[port] = u16Len+3;`): 断点停在那一行**还没执行**
        它, 读到的 `g_ComLen[port]` 是上一次发送留下的值(实测读到 0)。要读"推多长"就得停在赋值**之后**。
      ⚠ `:442` 是**所有口**共用的那一句(不像 `:426` 只在蓝牙支里), 所以命中之后要按 `port` 认一认;
        不是蓝牙口就再发一帧重等, 最多 `tries` 次。
      ⚠ 能停在这里本身也是一条事实: 这条帧被判过"需要应答"才会进发送状态机 —— 那正是蓝牙口
        "有没有被当 698 认"的回答(它不走 `g_ProtSt[port]=1` 那一句, 见 `frame_dispatch_roundtrip` 的 `relay=`)。
    · ⑥ —— 把应答**放行之后**再回读一次 `g_ComLen[port]`: 判过 = 0(那一整包已逐字节写进 UART4
      发送寄存器)。`:426` 刚把它置成 `u16Len+3`, 而递减它的地方**只有**发送空中断里的
      `INT_TxByte`(`Communicate.c:540`) ⇒ 回读到 0 = 中断链把 `u16Len` 字节全推完了(管理芯这一半
      没有毛病); 停在 > 0 = 这一包没被送完。
    · ⑦ —— ⑤ 那一次读到的 `g_BLEMBuff` 里那一整包, 按 698 规则逐字节校验(`p698.validate_698`:
      长度域 L / HCS / FCS / 帧尾 16), 再切出 APDU 认服务与对象: 判过 = 校验通过且是**对被请求
      OAD(`40000200`)的 GetResponse(85)**。它补的是 ⑤ 判不出的事 —— 字节数对不代表内容对:
      固件把帧组错(校验和、长度域、回错对象), ⑤⑥ 照样全绿。挑帧只看 `68` 起那一段能不能过校验,
      **不解释模组外壳**(外壳字段是模组的事)。
    · ⑧ —— 停 断[B] 读**模组发给管理芯**那一帧的地址域(`g_BLEMBuff[8..13]`), 与停 断[C] 读到的
      **回程**那一帧同一个域逐字节比: 判过 = 相等。回程那一帧的外壳地址是固件写死的
      (`Application\\TaskBluet.c:303-304` 把 `MacAddr` 填成 `01 00 00 00 00 00`), 不是模组用的那个
      地址 —— 模组据此认不出这条应答是给它的。⑤⑥⑦ 全绿也照样发生: 那三条判的都是管理芯自己这一侧
      (推的字节数 / 推完没有 / 这一包内容), 判不出它的目的地写成了谁。
    · ⑨ —— 断[C] 那一停放行之后, 主机侧收到 ≥1 字节。它是 ⑧ 那条地址在链路那一段的后果:
      地址写错 ⇒ 模组丢帧 ⇒ 主机侧一个字节也收不到。反证(把地址改对主机就收得到)由
      `ble_reply_addr_control` 的受控注入给出 —— 那一条动的是 RAM 不是固件, 所以只记日志、
      **不认领判据**。
      ⚠ 读法: `read_vars` 要求**停住态**(核跑着时 gdb 拒答), 所以 ⑥ 自己叫停一次、读完立刻放行;
        停的是"这一包早就推完"之后的稳态 —— `wait` 秒远大于 63 字节在 115200 上的发送时间。
      ⚠ `g_ComAdr[port]` 一并记进明细当佐证, **但它不作判据**: 收帧(模组发给管理芯)也推着它走,
        它离开 0 不等于"从缓冲区中间起送"(那一件事由 ⑤ 在发送前那一刻判)。

    返回 `(recs, why, scope)`; **scope 半途中止时是 `None`**(结构信号, 别让脚本嗅文案)。

    `bp_send` 与 `bp_parse` 同一形状(模块级字面量 `(文件, 行号)`) —— 走 `with_trigger` 的
    元组形态当场挂、命中时趁停住自撤。
    """
    if not is_breakpoint(bp_send):
        raise ValueError("bp_send 要断点写法 (文件, 行号) / ('call'|'prev', 函数, 被调, n) / ('func', 函数名), 收到 %r" % (bp_send,))
    if bp_parse is not None and not is_breakpoint(bp_parse):
        raise ValueError("bp_parse 要断点写法 (文件, 行号) / ('call'|'prev', 函数, 被调, n) / ('func', 函数名), 收到 %r" % (bp_parse,))
    recs, why = [], []
    frame = encode_frame(encode_request('read', 3, oad))

    def add(name, ok, detail, crit=None, obs=judge.DEBUG, falsify=None):
        recs.append(rec(name, ok, detail, crit=crit, obs=obs, falsify=falsify))

    def _abort(reason):
        why.append(reason)
        runlog.emit("text", "   [白盒] %s" % reason, channel='A')
        for _c, _t, _f, _o, _w in (
                ("⑤", "回程推得不多不少",
                 "发送状态机按别的长度推 ⇒ g_ComLen[port] 与 u16Len+%d 不等" % DISP_TX_PRE,
                 judge.DEBUG, "断[B]"),
                ("⑥", "管理芯把这一包推完了",
                 "发送中断没把这一包送完 ⇒ 放行后回读到 g_ComLen[%d] > 0" % DISP_PORT_BLE,
                 judge.DEBUG, "断[C]"),
                ("⑦", "回程那一包是合法 698 应答",
                 "固件把这一包组错了(长度域/校验和/对象号) ⇒ 校验不通过, "
                 "或回的不是被请求的 %s" % oad, judge.DEBUG, "断[C]"),
                ("⑧", "回程目的地地址对",
                 "固件把回程地址写成常量 ⇒ 与模组用的那个地址不等", judge.DEBUG, "断[C]"),
                ("⑨", "主机侧收到那条应答",
                 "固件把回程地址写成常量 ⇒ 模组丢帧 ⇒ 主机侧一个字节也收不到",
                 judge.SERIAL, "串口")):
            add("%s %s %s" % (_w, _c, _t), None, "半途中止: " + reason, crit=_c, obs=_o,
                falsify=_f)
        return recs, why, "ok"

    runlog.emit("text", "\n== 7-1 蓝牙回程 (停 Communicate.c:442 看推给模组的长度 + 主机侧轮询) ==", channel='A')
    runlog.emit("text", "   注入帧 %d 字节: %s" % (len(frame), bytes(frame).hex(" ").upper()), channel='A')

    # 停住时要读的量。缓冲区那一段**必须走 `_vars` 逐字节读**(读发生在核停着的那一刻):
    # 2026-09-21 实踩 —— 原先在 `with_trigger` 返回后用 `sess._read_mem` 读, 那时核已经被放行了,
    # gdb 回 `Cannot execute this command while the target is running`, 缓冲区一个字节都没读到。
    bkeys = tuple("g_BLEMBuff[%d]" % i for i in range(DISP_BUF_DUMP))
    keys = ("port", "u16Len", "g_ComLen[port]", "g_ComAdr[port]") + bkeys
    if sess is None:
        return _abort("本次没有断点会话(没接 J-Link) ⇒ ⑤⑥⑦⑧⑨ 没做成")

    try:
        # ---- 先取"模组用的是哪个地址"(⑧ 的对照物; 见 `ble_peer_addr`) ----
        peer_addr = (ble_peer_addr(sess, ser, frame, oad, bp_parse, tries, wait, hit_wait,
                                    join_extra) if bp_parse is not None else None)

        hit_v, rx, tries_done = None, b"", 0
        for k in range(max(1, int(tries))):
            tries_done = k + 1
            r = sess.with_trigger(bp_send, send_clock_698, ser, frame, oad, timeout=hit_wait,
                                  _join=join_extra, _vars=keys, wait=wait,
                                  _pair_name="7-1 蓝牙回程 应答推给模组")
            if r.get("error") is not None:
                runlog.emit("text", "   !! 触发那一侧抛了异常(帧可能没发出去): %s" % r.get("error"), channel='A')
            rx += r.get("result") or b""
            h, v = r.get("hit"), r.get("vars") or {}
            if h is None:
                runlog.emit("text", "   第 %d 次: %.1fs 内没等到 %s 命中"
                      % (k + 1, hit_wait, breakpoint.text(bp_send)), channel='A')
                continue
            p = kwh_num(v.get("port"))
            runlog.emit("text", "   第 %d 次: 停在 %s | port=%s | u16Len=%s | g_ComLen[port]=%s | g_ComAdr[port]=%s"
                  % (k + 1, h.where(), v.get("port"), v.get("u16Len"),
                     v.get("g_ComLen[port]"), v.get("g_ComAdr[port]")), channel='A')
            if p == DISP_PORT_BLE:
                # ⚠ 停在蓝牙口还不算数 —— `:442` 是**所有口共用**的那一句, 蓝牙口上还会推别的帧
                #   (实测撞上过一次 `u16Len=22` 的连接类帧, 缓冲区里根本没有那条 698 应答)。
                #   判据读的是"刚组好的那条应答", 所以优先取缓冲区里确实躺着它的那一停;
                #   一次都没撞上时**仍用最后一次** —— 否则"固件把这一包组坏了"会被记成"没做成",
                #   ⑦ 就永远判不出 FAIL(把 FAIL 降级成"没做成"是最坏的一种改法)。
                _got, _ul = vars_bytes(v, bkeys), kwh_num(v.get("u16Len"))
                if hit_v is None:
                    hit_v = v
                if _got is not None and disp_reply_frame_ok(_got, _ul, oad)[0]:
                    hit_v = v
                    break
                runlog.emit("text", "   第 %d 次: 停在蓝牙口, 但缓冲区里不是刚组好的那条 698 应答 ⇒ 再发一帧重等"
                      % (k + 1), channel='A')
                continue
            runlog.emit("text", "   第 %d 次: 停的不是 %s, 再发一帧重等"
                  % (k + 1, _disp_port_name(DISP_PORT_BLE)), channel='A')
        # ---- ⑤ 回程推得不多不少(断点那一半) ----
        if hit_v is None:
            add("断[B] ⑤ 回程推得不多不少", None,
                "%d 次触发里没有一次停在 %s 的蓝牙口上 ⇒ 本次没做成(没等到的原因不止一种: "
                "这帧没让管理芯产生应答 / 应答没走到发送状态机 / 停到的都是别的口)"
                % (tries_done, breakpoint.text(bp_send)),
                crit="⑤", falsify="发送状态机按别的长度推 ⇒ g_ComLen[port] 与 u16Len 不等")
            add("断[C] ⑦ 回程那一包是合法 698 应答", None,
                "⑤ 那一次没停在蓝牙口 ⇒ 没有可校验的那一包, 本次没做成",
                crit="⑦", falsify="固件把这一包组错了(长度域/校验和/对象号) ⇒ 校验不通过, "
                                  "或回的不是被请求的 %s" % oad)
            add("断[C] ⑧ 回程目的地地址对", None,
                "⑤ 那一次没停在蓝牙口 ⇒ 没有可读的那一停, 本次没做成", crit="⑧",
                falsify="固件把回程地址写成常量 ⇒ 与模组用的那个地址不等")
        else:
            ul, ln, ad = (kwh_num(hit_v.get("u16Len")), kwh_num(hit_v.get("g_ComLen[port]")),
                          kwh_num(hit_v.get("g_ComAdr[port]")))
            # 缓冲区这一段是**佐证**: 读到了就照实记, 读不到不影响判据本身。
            got_buf = vars_bytes(hit_v, bkeys)
            tail = ("; g_BLEMBuff 起 %d 字节 = %s" % (len(got_buf), got_buf.hex(" ").upper())
                    if got_buf else "; g_BLEMBuff 这一次没读出来")
            want = (ul + DISP_TX_PRE) if ul is not None else None
            ok5 = (ad == 0 and want is not None and ln == want)
            add("断[B] ⑤ 回程推得不多不少", ok5,
                "停 %s 蓝牙口那一停: u16Len=%s(固件组好的那一整包多长) / g_ComLen[port]=%s"
                "(中断里要推的字节数) / g_ComAdr[port]=%s(从缓冲区第几个字节起取, STR1=0 即从头)%s ⇒ %s"
                % (breakpoint.text(bp_send), hit_v.get("u16Len"), hit_v.get("g_ComLen[port]"),
                   hit_v.get("g_ComAdr[port]"), tail,
                   "从缓冲区偏移 0 起送、字节数 = 整包 + %d 个中断前导"
                   "(线上 = 4 个前导 0xFE + 那一整包, 共 %s 字节)" % (DISP_TX_PRE, want) if ok5
                   else "**字节数与设计不符**: 实际 %s, 应为 整包 + %d = %s"
                        % (ln, DISP_TX_PRE, want)),
                crit="⑤",
                falsify="发送状态机按别的字节数推 ⇒ g_ComLen[port] 与 u16Len+%d 不等" % DISP_TX_PRE)

            # ---- ⑦ 这一包的内容对不对(⑤ 只管长度与起点; 见 `disp_reply_frame_ok`) ----
            if not got_buf:
                ok7, why7 = None, "g_BLEMBuff 这一次没读出来 ⇒ 没有可校验的那一包, 本次没做成"
            else:
                ok7, why7 = disp_reply_frame_ok(got_buf, ul, oad)
            add("断[C] ⑦ 回程那一包是合法 698 应答", ok7, why7, crit="⑦",
                falsify="固件把这一包组错了(长度域/校验和/对象号) ⇒ 校验不通过, 或回的不是被请求的 %s"
                        % oad)

            # ---- ⑧ 回程那一帧的目的地地址(外壳偏移 8..13)对不对 ----
            rep_addr = (bytes(got_buf[DISP_ADDR_OFF:DISP_ADDR_OFF + DISP_ADDR_BYTES])
                        if got_buf is not None
                        and len(got_buf) >= DISP_ADDR_OFF + DISP_ADDR_BYTES else None)
            _f8 = "固件把回程地址写成常量 ⇒ 与模组用的那个地址不等"
            if peer_addr is None:
                add("断[C] ⑧ 回程目的地地址对", None,
                    "没取到模组用的那个地址(去程那一停没成) ⇒ 没有对照物, 本次没做成",
                    crit="⑧", falsify=_f8)
            elif rep_addr is None:
                add("断[C] ⑧ 回程目的地地址对", None,
                    "回程那一帧的外壳地址域(g_BLEMBuff 偏移 %d 起)这一次没读出来 ⇒ 本次没做成"
                    % DISP_ADDR_OFF, crit="⑧", falsify=_f8)
            else:
                same8 = (rep_addr == peer_addr)
                add("断[C] ⑧ 回程目的地地址对", same8,
                    "模组发给管理芯那一帧的地址域 = %s; 回程那一帧(g_BLEMBuff 偏移 %d 起)= %s ⇒ %s"
                    % (peer_addr.hex(" ").upper(), DISP_ADDR_OFF, rep_addr.hex(" ").upper(),
                       "一致, 模组认得出这条应答是给它的" if same8 else
                       "**不一致** —— 该把模组用的那个地址抄回去, 实际写的是别的"
                       "(`Application\\TaskBluet.c:303-304` 的透传回程把地址填成了常量)"),
                    crit="⑧", falsify=_f8)

        # ---- ⑨ 主机侧收到那条应答(串口观测: 看的是对外行为) ----
        runlog.emit("text", "   [台面] 主机侧 %d 次触发各等 %s 秒共收到 %d 字节"
              % (tries_done, wait, len(rx)), channel='A')
        add("串口 ⑨ 主机侧收到那条应答", len(rx) > 0,
            "%d 次触发各等 %s 秒, 主机侧共收到 %d 字节: %s ⇒ %s"
            % (tries_done, wait, len(rx), rx.hex(" ").upper() if rx else "(一个字节都没有)",
               "应答走到了主机" if rx else
               "**一个字节都没有** —— 回程那一帧的目的地不是模组用的那个地址时, 模组丢掉它"
               "(地址对照试验见 `ble_reply_addr_control`: 把地址改成模组用的那个, 主机侧就收得到)"),
            crit="⑨", obs=judge.SERIAL,
            falsify="固件把回程地址写成常量 ⇒ 模组丢帧 ⇒ 主机侧一个字节也收不到")

        # ---- ⑥ 管理芯把这一包推完了没有(发送之后回读; 见本函数 docstring 那一条) ----
        ok6, why6 = None, ""
        cl_expr = "g_ComLen[%d]" % DISP_PORT_BLE
        ad_expr = "g_ComAdr[%d]" % DISP_PORT_BLE
        if hit_v is None:
            why6 = "⑤ 那一次没停在蓝牙口 ⇒ 没有可绑定的那一次发送, 本次没做成"
        else:
            try:
                sess.ensure_stopped()                 # 核跑着时读不了表达式(见 docstring 的 ⚠)
                try:
                    post = sess.read_vars((cl_expr, ad_expr))
                finally:
                    sess.ensure_running()
                cl, ad = kwh_num(post.get(cl_expr)), kwh_num(post.get(ad_expr))
                ok6 = (cl == 0)
                why6 = ("发送放行、主机侧等满 %s 秒之后回读: %s=%s(推完了应是 0) / %s=%s(佐证, 不作判据)"
                        % (wait, cl_expr, cl, ad_expr, ad))
                why6 += (" ⇒ 管理芯把这一包逐字节推给了模组" if ok6 else
                         " ⇒ **这一包没被送完**(发送中断链在 :442 之后停住了)")
            except Exception as e:                    # noqa: BLE001 —— 读不成就是"没做成", 不判 FAIL
                ok6 = None
                why6 = "回读没做成(停/读那一步抛了): %s" % str(e).strip().splitlines()[0]
        add("断[C] ⑥ 管理芯把这一包推完了", ok6, why6, crit="⑥",
            falsify="发送中断没把这一包送完 ⇒ 放行后回读到 %s > 0" % cl_expr)
        return recs, why, "ok"
    finally:
        # 同 `frame_dispatch_roundtrip`: 撤断点只能在停住态, 兜底"命中了但后面某步抛了"的残局。
        try:
            if sess.breakpoints():
                sess.ensure_stopped()
                sess.clear_breaks()
        finally:
            sess.ensure_running()




def ble_reply_addr_control(ser, sess=None, bp_parse=None, bp_send=None, oad=DISP_OAD,
                           tries=3, wait=8.0, hit_wait=3.0, join_extra=12.0):
    """7-1 的**受控对照**: 『主机收不到, 是不是因为回程那一帧的目的地地址写错了』。

    **它不认领判据**(动的是 RAM 不是固件, 答不出"什么固件会让它 FAIL"): 它答的是 ⑨ 那条 FAIL
    该记在谁头上 ——
      · 把地址改成模组用的那个之后主机收到字节 ⇒ 模组与空口这一段是好的, 病就在固件写死的地址;
      · 改了还是收不到 ⇒ 病不止地址那一条。
    三次停:① 停 断[B] 取模组用的地址(`ble_peer_addr`); ② 停 断[C] 读回程原文(这一停同时是
    "不改时主机收多少"的对照); ③ 停 断[C] 把地址写成①取到的那个, 再用保留域第 1 个字节
    (`g_BLEMBuff[14]`)把校验和补平 —— 校验和是整头加数据的 8 位和(`Blue_645_checksum`),
    地址一动它就变, 模组据此丢帧; 放行后看主机收不收得到。

    ⚠ ② 与 ③ 必须停在**同一条**回程帧上(补偿量是照 ② 读到的那几个字节算的): `:442` 所有口
      共用, 蓝牙口上还会推别的帧, 撞错帧就会把补偿量算错、模组丢帧、主机收 0 字节 —— 一次
      假阴性。所以每一停都先认帧(`u16Len` 截断后内嵌一条合法 698 应答), 不认就重发一帧重等,
      重试 `tries` 次都认不出就记"这一条没做成"。

    做法上走 `sess.with_inject`(它管"停 → 写 → 放行"的时机; 注入只在停住态成立, 不能塞进
    `with_trigger`)。⚠ 注入的是 `g_BLEMBuff` 那 7 个字节, 白名单必须在会话构造时点名
      (`disp_inject_allow()`), 收尾由 breakpoint 自动写回原值。
    返回 `(recs, why, scope)`; **scope 半途中止时是 `None`**(结构信号, 别让脚本嗅文案)。
    """
    for _n, _bp in (("bp_parse", bp_parse), ("bp_send", bp_send)):
        if not is_breakpoint(_bp):
            raise ValueError("%s 不是认可的断点字面量(四种写法见 `is_breakpoint`), 收到 %r" % (_n, _bp))
    recs, why = [], []
    frame = encode_frame(encode_request('read', 3, oad))
    bkeys = tuple("g_BLEMBuff[%d]" % i for i in range(DISP_BUF_DUMP))
    keys = ("port", "u16Len", "g_ComLen[port]") + bkeys

    def add(name, ok, detail, crit=None, obs=judge.DEBUG, falsify=None):
        recs.append(rec(name, ok, detail, crit=crit, obs=obs, falsify=falsify))

    def _abort(reason):
        why.append(reason)
        runlog.emit("text", "   [白盒] %s" % reason, channel='A')
        add("串口 回程地址对照试验(台面, 不认领判据)", None, "半途中止: " + reason)
        return recs, why, "ok"

    def _one(assigns):
        """停 bp_send 一次: 可选注入, 放行后把主机侧收到的字节交回来。"""
        res = sess.with_inject(bp_send, assigns, at_vars=keys,
                               trigger=send_clock_698, trigger_args=(ser, frame, oad, wait),
                               timeout=hit_wait, join=join_extra)
        if res.get("trigger_error") is not None:
            runlog.emit("text", "   !! 触发那一侧抛了异常(帧可能没发出去): %s" % res.get("trigger_error"), channel='A')
        av = res.get("at_vals") or {}
        return av, vars_bytes(av, bkeys), res.get("result") or b""

    runlog.emit("text", "\n== 7-1 蓝牙回程地址对照试验 (停 Communicate.c:442 改回程地址再放行 + 主机侧轮询) ==", channel='A')
    if sess is None:
        return _abort("本次没有断点会话(没接 J-Link) ⇒ 这一条没做成")

    try:
        peer = ble_peer_addr(sess, ser, frame, oad, bp_parse, tries, wait, hit_wait, join_extra)
        if peer is None:
            return _abort("① 没取到模组用的那个地址 ⇒ 没有可对的东西, 这一条没做成")

        # ⚠ ② 与 ③ 必须是**同一条**回程帧: `:442` 是所有口共用的一句, 蓝牙口上还会推别的帧
        #   (实测 ② 撞上过一条 `u16Len=22` 的帧, 于是补偿量是照那条帧算的 —— 写进真应答里
        #   校验和就错了, 模组丢帧, 主机收到 0 字节, 整场对照试验变成一次假阴性)。
        #   所以停下来之后先认帧(`u16Len` 截断 + 内嵌 698 校验), 不认就再发一帧重等。
        got_plain = got_fixed = None
        for k in range(max(1, int(tries))):
            av0, buf0, rx0 = _one([])
            cur = None
            if buf0 is None or not disp_reply_frame_ok(buf0, kwh_num(av0.get("u16Len")), oad)[0]:
                runlog.emit("text", "   第 %d 次: ② 那一停不是刚组好的那条 698 应答(port=%s, u16Len=%s) ⇒ 重来"
                      % (k + 1, av0.get("port"), av0.get("u16Len")), channel='A')
                continue
            cur, res0 = (buf0[DISP_ADDR_OFF:DISP_ADDR_OFF + DISP_ADDR_BYTES], buf0[14])
            delta = sum(peer) - sum(cur)
            assigns = ([(DISP_BUF_ADDR[i], peer[i]) for i in range(DISP_ADDR_BYTES)]
                       + [(DISP_BUF_RESERVE, (res0 - delta) & 0xFF)])
            runlog.emit("text", "   ① 模组用的地址 = %s; ② 回程原文的地址 = %s(保留域 %02X) ⇒ 主机收到 %d 字节"
                  % (peer.hex(" ").upper(), cur.hex(" ").upper(), res0, len(rx0)), channel='A')
            runlog.emit("text", "   ③ 把地址改成 %s(用保留域补 %d 保持校验和不变)再放行"
                  % (peer.hex(" ").upper(), (res0 - delta) & 0xFF), channel='A')

            av1, buf1, rx1 = _one(assigns)
            if buf1 is None or not disp_reply_frame_ok(buf1, kwh_num(av1.get("u16Len")), oad)[0]:
                runlog.emit("text", "   第 %d 次: ③ 注入那一停不是那条 698 应答(port=%s, u16Len=%s) ⇒ 重来"
                      % (k + 1, av1.get("port"), av1.get("u16Len")), channel='A')
                continue
            got_plain, got_fixed = rx0, rx1
            break
        if got_fixed is None:
            return _abort("②③ 几次都没停在「刚组好的那条 698 应答」上 ⇒ 这一条没做成")
        runlog.emit("text", "   ③ 停在 %s | 主机收到 %d 字节 %s"
              % (breakpoint.text(bp_send), len(got_fixed), got_fixed.hex(" ").upper() if got_fixed else ""), channel='A')
        add("串口 回程地址对照试验(台面, 不认领判据)", None,
            "同一台表、同一条链路, 只改回程那一帧的目的地地址: 原文 %s ⇒ 主机收到 %d 字节; "
            "改成模组用的那个 %s ⇒ 主机收到 %d 字节 —— %s"
            % (cur.hex(" ").upper(), len(got_plain), peer.hex(" ").upper(), len(got_fixed),
               "模组与空口这一段是好的, 主机收到与否只取决于那个地址写成了谁 "
               "(⇒ ⑨ 那条 FAIL 记在固件写死的地址上)" if got_fixed else
               "**改了地址主机还是收不到** ⇒ 病不止地址那一条(模组侧还有别的原因)"),
            crit=None, obs=judge.SERIAL)
        return recs, why, "ok"
    finally:
        # 同 `ble_reply_roundtrip`: 撤断点只能在停住态。
        try:
            if sess.breakpoints():
                sess.ensure_stopped()
                sess.clear_breaks()
        finally:
            sess.ensure_running()
