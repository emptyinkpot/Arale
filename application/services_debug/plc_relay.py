# -*- coding: utf-8 -*-
"""plc_relay —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog
from application.debug.observations import is_breakpoint
from swdbg import breakpoint
from meterlib.p698 import encode_frame, encode_request

from meterlib.transport import exchange_bytes

from common import judge

from meterlib.p645 import frame_645, table_address

from application.services_debug.commands import P
from common.judge import rec
from application.services_debug.energy import kwh_num
from application.services_debug.frame_dispatch import DISP_BUF_DUMP, DISP_OAD, DISP_PORT_485
from application.services_debug.spi_link import vars_bytes



# ============ 7-2 载波·管理芯中继透传(485 口注入转发给计量芯的帧) ============
# 7-2 的正身是"载波主站抄读计量芯", 本仓没有载波主站/载波模块(与 7-1 缺蓝牙管道同一类) ——
# 能做的是**管理芯那一半**: 主站发来的帧怎么被中继给计量芯、计量芯的应答怎么被转回去。
# 中继这条路**与口无关**: 判"这帧是给计量芯的"只看帧里地址特征(AF)的 bit4-5, 所以从 485 口
# 注入同一族的帧, 走的是同一段代码(E 列已写"白盒限管理芯帧处理")。载波链路电气那一半不假装测过。
RELAY_PORT_METER = 0           # PT_UARTM = 计量芯口(UserCfg.h:378 的 #define, 不是 enum —— gdb 里查不到这个名字)


RELAY_CMD_645_REPLY = 0x91     # 计量芯应答读数据。0x94/0xE1/0xE4 三档与它共用同一段体(DLT645Link.c:480-483 是 case 标号行, :484 才是体首条语句)


RELAY_AF_LOGIC = 0x10          # AF 的 bit4-5。置上它 ⇒ `g_AddrLog = (pFrame[AF]>>4)&0x03` == 1(DLT698Link.c:100)



# 7-2 七条判据各自的「什么样的固件会让它 FAIL」——**单点**, 脚本按 `crit` 取。
# ⚠ 缺了它, 判据会打出"认领它的证据答不出『什么固件会让它 FAIL』" —— 那是对没做成的制度性
#   抱怨, 读的人会当成固件嫌疑。改这里就得同步改 `plc_relay_roundtrip` 里的同名文字。
PLC_RELAY_FALSIFY = {
    "①": "逻辑地址位判错 ⇒ 这帧被当普通帧自己应答, 断点不命中",
    "②": "落点条件不成立或转发没被调用 ⇒ 断点不命中",
    "③": "搬运长度算错/缓冲没清 ⇒ 字节与发出帧不等",
    "④": "地址判定或功能码分派错了 ⇒ 断点不命中",
    "⑤": "漏了 DLT645Link.c:490 那次 +0x33(或重复加) ⇒ 数据域与收到的线上字节不等",
    "⑥": "回程被丢或走错支(回载波口去了) ⇒ 断点不命中",
    "⑦": "搬的是半条帧或连缓冲残渣一起推 ⇒ Len 与帧声明的长度不等",
}




def plc_relay_criteria():
    """7-2 的**预设判据条目**。

    """
    return {
        "①": "698 中继入口命中并归 485 口: 从 485 口发一帧 698(地址特征的逻辑地址位置 1, 即转发给计量芯的帧), "
              "DLT698Link.c:307 3 s 内命中, 停住读入参 port == 1",
        "②": "698 转发动作发生: 同一帧再发一次停 Communicate.c:1129(Start_Relay_Frame 体首条语句), "
              "命中即说明落点条件成立(计量芯口空闲), 入参 port == 0(PT_UARTM)且 Len == 帧长",
        "③": "698 转发帧文正确: ② 停住时读 g_UARTMBuf 起 Len 字节, 逐字节等于发出的那一帧"
              "(管理芯原样透传, 不动一个字节)",
        "④": "645 透传入口命中并归 485 口: 从 485 口发一帧 645 应答形态(CMD 0x91, 地址=本表地址), "
              "DLT645Link.c:484 3 s 内命中, 停住读入参 port == 1",
        "⑤": "645 透传帧文正确: 同一帧再发一次停 Communicate.c:1129, 读 g_UARTMBuf 起 Len 字节, "
              "逐字节等于收到的那条 645 帧去前导 FE 后的原样(解析时数据域减过 0x33, 转发前 "
              "DLT645Link.c:490 又加回 0x33, 两次相抵 ⇒ 与收到的线上字节同一个形态)",
        "⑥": "回程回到请求来向那口: 再发一帧中继 698 等计量芯的应答回来, Communicate.c:1108 "
              "6 s 内命中(那一句 Start_Relay_Frame(PT_485_M, Len) 只在回 485 那一支里; "
              "回载波口的是 :1120, 另一行)",
        "⑦": "回程推的字节数对得上那条应答帧: ⑥ 同一次停住读 Len 与 g_RS485Buf 起 Len 字节, "
              "按协议从帧里算出来的长度(698 取长度域两个字节加 2; 645 取长度字节加 12)恰等于 Len",
    }




def relay_698_frame(oad):
    """转发给计量芯的 698 帧: 地址特征里逻辑地址位=01。

    `g_AddrLog == 0x01` 时固件在 :305-309 **任何地址检查之前**就把它转走并返回 —— 所以这帧的
    APDU 管理芯一个字都不看, 原样进计量芯口。用读表钟的 APDU 只是随手挑一个不含写的请求。
    """
    return encode_frame(encode_request('read', 3, oad), address=bytes([P.MANAGE_AF | RELAY_AF_LOGIC]) + P.SERVER_TAIL)




def relay_645_frame(cmd=RELAY_CMD_645_REPLY):
    """转发给计量芯的 645 帧: 应答形态(CMD 0x91)、地址写本表地址。

    地址必须是本表地址(ADR_ABS)才进得了 DLT645Link.c:484 那个 if —— 通配地址要走厂内态那条
    或分支(`stAddr==ADR_6AA && Is_EnablePrg()`), 那会多一个不必要的前提。
    """
    return frame_645(cmd, bytes.fromhex("0C 01 00 04"), addr=table_address())




def reply_frame_len(buf):
    """计量芯回来的那条应答,**按协议**应当是多少字节; 认不出帧头返回 None。

    用在回程那一停: `Len` 是固件实际推回 485 的字节数, 这个数是那条帧**自己声明**的长度。
    两者不等 = 推给 485 的少了或多了几个字节(多推的可能是缓冲区残渣)。
    两条帧头长得不一样, 分开认: 645 在 `[7]` 还有个 0x68(68 + 6 地址 + 68), 698 只有开头一个。
    """
    b = bytes(buf or b"")
    if len(b) < 12 or b[0] != 0x68:
        return None
    if b[7] == 0x68:                     # 645: 长度字节在 [9], 全帧 = L+12
        return b[9] + 12
    return (b[1] | (b[2] << 8)) + 2      # 698: 长度域两字节小端, 全帧 = 长度域+2




def send_relay_698(ser, frame, oad, wait=2.0):
    """7-2 的触发动作之一: 把这帧中继 698 发出去并收应答(由 `with_trigger` 放在**后台线程**里跑)。

    单拎成具名函数是为了让 `with_trigger` 的日志能打出触发干了什么(它取 `fn.__name__`)。
    ⚠ 功能名里**不写协议词** —— "[698]" 那一格是帧自己的属性(`frame_types.Frame`), 再写一遍就是
      两条通道说同一件事(`_check_loghead` 判据③)。
    """
    return exchange_bytes(ser, frame, wait=wait, tag='relay_698', what='读表钟 OAD %s(7-2 中继 698 注入帧)' % oad)




def send_relay_645(ser, frame, wait=2.0):
    """7-2 的触发动作之一: 发这帧中继 645(同上, 具名只为日志)。"""
    return exchange_bytes(ser, frame, wait=wait, tag='relay_645', what='读日期时间 DI 0400010C(7-2 中继 645 注入帧)')




def plc_relay_roundtrip(ser, sess=None, bp_698=None, bp_645=None, bp_relay=None, bp_back=None,
                        oad=DISP_OAD, hit_wait=3.0, back_wait=6.0, join_extra=8.0):
    """7-2 判过积木: 『管理芯中继/透传——主站的帧转给计量芯, 计量芯的应答转回去』。

    五帧的顺序就是判据本身:
      · 第 1 帧 698(逻辑地址位置 1) → 停 `Application\\DLT698Link.c:307`: ① 命中 = 这帧被认成
        "转发给计量芯的帧", 在解析层就被转走(不走管理芯自己的应答逻辑); 同一次停住读入参 `port`。
      · 第 2 帧同一条 698 → 停 `Platform\\Communicate.c:1129`(`Start_Relay_Frame` 体首条语句):
        ② 命中 = 转发真的发生了(落点条件"计量芯口空闲"成立, 否则 :1070 那个 if 不成立、根本调不到
        这里), 读入参 `port`/`Len`; ③ 同一次停住读 `g_UARTMBuf` 起 `Len` 字节 —— 帧此时**已经拷进
        计量芯口缓冲**(拷贝就在它上一行的调用方里), 判"转过去的就是这一帧"。
      · 第 3 帧 645(CMD 0x91, 地址=本表地址) → 停 `Application\\DLT645Link.c:484`: ④ 命中 = 这帧
        进了 0x91/0x94/0xE1/0xE4 四档共用的那段体(它是体首条语句, 四个 case 标号行在它上面三行,
        打不上断点); 同一次停住读入参 `port`。
      · 第 4 帧同一条 645 → 停 `:1129`: ⑤ 读 `g_UARTMBuf` 起 `Len` 字节, 判它逐字节等于**收到的那条
        645 帧去前导 FE 后的原样**。为什么是原样而不是"数据域再加一次 0x33": 解析时数据域已经
        减过 0x33(`pFrame` 里是明文), `DLT645Link.c:490` 转发前又加回去 —— 一减一加相抵, 出去的
        与进来的同一个形态。⚠ 拿"线上数据域再 +0x33"当期望是**错的口径**, 那等于要求固件多加一次,
        会把合法的原样透传判成 FAIL(第一轮实跑就踩了这个坑)。
      · 第 5 帧中继 698(与前四帧同一条) → 停 `Platform\\Communicate.c:1108`: 那一句是
        `Start_Relay_Frame(PT_485_M, Len);`, 在 `else if (port == PT_UARTM)` 那一支里、`:1098`
        的 `port_num == PT_485_M && g_ComSta[PT_485_M] == ST_RxWait` 保护下。**命中它就是⑥** ——
        计量芯的应答走到了"回 485"这一支(回载波口的那一句是 :1120, 另一行, 停不到这儿);
        ⑦ 同一次停住读入参 `Len` 与 `g_RS485Buf` 起 `Len` 字节: 缓冲在 `:1100` 刚被
        `Copy_Data` 灌过, 所以头一个字节就该是那条应答帧的头; 拿帧自己声明的长度与 `Len` 比。
    返回 `(recs, why, scope)`; **scope 半途中止时是 `None`**(结构信号, 别让脚本嗅文案)。

    **判据能不能判死固件** —— 本积木里"断点没命中"一律判不通过, 不记"没做成":
      · 先把"没命中"里**台面那一半**摘出去 —— 开跑前发一帧**管理芯自己应答**的 698 读表钟,
        收不到合格应答就 `_abort`(表没跑 / 485 不通 / 管理芯 698 栈不工作 —— 那时一条都判不了,
        整项落未定论)。这一帧不认领任何条目, 它是把后面所有"没命中"从"不知道"变成
        "固件没走那条路"的那把尺子。
      · 前置过了之后的四种"没做成"只剩两种: `sess is None`(没接探针)与触发那一侧自己抛异常
        (帧没发出去)。这两种照样记 `None`; **其余一切没命中记 `False`**。
      · ⑥⑦ 例外但要写明前提: 回程要计量芯真的答了。只有前面已经证到"管理芯把帧转给了计量芯"
        (② 或 ⑤ 命中), 才允许把 ⑥ 的没命中判成 `False`(转出去了却没转回来 = 整表这一路不通);
        前面就断了的时候 ⑥ 记 `None`, 因为那种情形下回程根本没被走到。
    ⚠ 四个锚点都是**照固件源码核过的**, 不许照着台账旧文抄:
      · `:1129` 而不是台账原写的 `Communicate.c:1070` —— :1070 是 `if ((port == PT_485_M)&&
        (g_ComSta[PT_UARTM] == ST_RxWait))` 这行**判定**, 停在那儿读到的是条件里的变量; :1129 是
        转发动作函数体的首条语句, 停在那儿帧**已经在目标口缓冲里**, 能直接判帧文。而且 :1070 的
        条件成不成立由 :1129 命中**蕴含**(不成立就调不到 Start_Relay_Frame), 所以不必两处都停。
      · `DLT698Link.c:307` 只对**中继帧**成立 —— 它的 `g_AddrLog == 0x01` 是普通抄读帧走不到的那一支
        (7-1/7-3 的普通帧停在 :283)。这里是同一行在另一种帧下的用法, 不是重复。
      · `DLT645Link.c:484` 而不是 :480-483 —— 那四行是 `case 0x91/0x94/0xE1/0xE4` 的**标号行**
        (打不上断点), 而 case 之间是 fall-through, 四档共用 :484 起的同一段体。
      · 回程停 `:1108` 而不是 `:1098`(那个 `if` 判定行)或 `:1100`(`Copy_Data` 那一句) ——
        `:1108` 之后缓冲已经灌好, 而端口是**写死在参数里的字面量**, 于是"命中"本身就答了
        "回到的是哪一个口"; `:1098` 停住时还没搬, `:1100` 停住时帧还在源缓冲里没过去。

    `bp_*` 四个都传脚本里那四个模块级字面量(**四种写法之一**, 见 `is_breakpoint`)—— 都是"每来一帧就停"的高频口, 走
    `with_trigger` 的元组形态(它当场挂、命中时趁停住自撤), 不收预先挂好的 bpno。
    """
    for _n, _bp in (("bp_698", bp_698), ("bp_645", bp_645),
                    ("bp_relay", bp_relay), ("bp_back", bp_back)):
        if not is_breakpoint(_bp):
            raise ValueError("%s 不是认可的断点字面量(四种写法见 `is_breakpoint`), 收到 %r" % (_n, _bp))
    recs, why = [], []
    f698 = relay_698_frame(oad)
    f645 = relay_645_frame()
    raw645 = bytes(f645).lstrip(b"\xfe")     # 收帧层丢掉 4 个前导 FE(与 7-3 同一件事)
    # ⑤ 的期望 = **收到的线上字节原样**(去 FE 那一份), 不是"数据域再加一次 0x33"。
    # 依据是固件那两步**互相抵消**: 解析口减一次(`:488-491` 之前已经还原进 `pFrame`), 转发前
    # `DLT645Link.c:490` 又加一次 —— 一减一加回到原样。实测停在 `:484` 时 pFrame 的数据域是
    # `0C 01 00 04`(减过 0x33 的), `:490` 加回去就是收到的 `3F 34 33 37`。
    # ⚠ 拿"线上数据域再 +0x33"当期望是**错的口径**: 那等于要求固件多加一次, 会把合法的原样透传
    #   判成 FAIL(第一轮实跑就踩了)。
    exp645 = raw645

    def add(name, ok, detail, crit=None, obs=judge.DEBUG, falsify=None):
        recs.append(rec(name, ok, detail, crit=crit, obs=obs, falsify=falsify))

    def _abort(reason):
        why.append(reason)
        runlog.emit("text", "   [白盒] %s" % reason, channel='A')
        # ⚠ `falsify` 七条**照样得写**: 缺了它, 判据会打出"认领它的证据答不出『什么固件会让它 FAIL』"
        #   —— 那是对**没做成**的制度性抱怨, 读的人会当成固件嫌疑(`rs485_dispatch_roundtrip` 同律)。
        # ⚠ 每条名里的 `断[X]` **照着 F 列那四个字母写**(A=DLT698Link.c:307 中继入口,
        #   B=DLT645Link.c:484 透传入口, C=Communicate.c:1129 转发动作, D=Communicate.c:1108 回程)
        #   —— 判据名与 F 列说的是同一件事, 别在这儿另编一套字母。
        for _c, _l, _t, _f in (("①", "A", "698 中继入口命中并归 485 口",
                                "逻辑地址位判错 ⇒ 这帧被当普通帧自己应答, 断点不命中"),
                               ("②", "C", "698 转发动作发生",
                                "落点条件不成立或转发没被调用 ⇒ 断点不命中"),
                               ("③", "C", "698 转发帧文正确",
                                "搬运长度算错/缓冲没清 ⇒ 字节与发出帧不等"),
                               ("④", "B", "645 透传入口命中并归 485 口",
                                "地址判定或功能码分派错了 ⇒ 断点不命中"),
                               ("⑤", "C", "645 透传帧文正确",
                                "漏了 DLT645Link.c:490 那次 +0x33(或重复加) ⇒ 数据域与收到的线上字节不等"),
                               ("⑥", "D", "回程回到请求来向那口",
                                "回程被丢或走错支(回载波口去了) ⇒ 断点不命中"),
                               ("⑦", "D", "回程推的字节数对得上那条应答帧",
                                "搬的是半条帧或连缓冲残渣一起推 ⇒ Len 与帧声明的长度不等")):
            add("断[%s] %s %s" % (_l, _c, _t), None,
                "半途中止: " + reason, crit=_c, falsify=_f)
        return recs, why, "ok"

    runlog.emit("text", "\n== 7-2 管理芯中继透传 (485 口注入转发给计量芯的帧) ==", channel='A')
    runlog.emit("text", "   第 1/2/5 帧中继 698 %d 字节: %s" % (len(f698), bytes(f698).hex(" ").upper()), channel='A')
    runlog.emit("text", "   第 3/4 帧中继 645 %d 字节(含 4 个前导 FE): %s"
          % (len(f645), bytes(f645).hex(" ").upper()), channel='A')
    runlog.emit("text", "   645 转给计量芯前应是(去 FE, 与收到的线上字节原样) %d 字节: %s"
          % (len(exp645), exp645.hex(" ").upper()), channel='A')

    # 停住时要读的量。**逐字节列 key 而不是读整数组** —— 与 `frame_dispatch_roundtrip` 同一律:
    # `kwh_num` 吃的就是 `-data-evaluate-expression` 的单值文本, 整数组的文本形态是另一回事。
    # `ukeys` 按**两条帧里更长的那个**取: 698 那条 25 字节、645 那条去 FE 后 16 字节, 一趟读够。
    pkeys698 = tuple("pFrame[%d]" % i for i in range(len(f698)))
    pkeys645 = tuple("pFrame[%d]" % i for i in range(len(raw645)))
    ukeys = tuple("g_UARTMBuf[%d]" % i for i in range(max(len(f698), len(raw645))))
    # 回程那一停读的是**回 485 的目标缓冲**(`g_RS485Buf`), 不是计量芯口那条 —— 地址 `:1100`
    # 就把它从 `g_UARTMBuf` 灌过去了 (`DISP_BUF_DUMP` 与 7-1 读模组缓冲同一个数)。
    bkeys = tuple("g_RS485Buf[%d]" % i for i in range(DISP_BUF_DUMP))

    if sess is None:
        return _abort("本次没有断点会话(没接探针) ⇒ 判①②③④⑤⑥⑦ 没做成")

    # ---- 前置: 链路自证(不认领任何条目, 只为把"没命中"里的台面那一半摘出去) ----
    # 一帧**管理芯自己应答**的 698 读表钟(地址特征 = 管理芯本表, 逻辑地址位 0 ⇒ 不走中继那一支)。
    # 它答得上, 就同时证死三件事: 表在跑、485 通、管理芯 698 栈工作 —— 此后各条中继帧的断点
    # "没命中"就只剩下"固件没走那条路"一种解释, 于是那记 `False`(见本函数 docstring)。
    _ctl = encode_frame(encode_request('read', 3, oad))
    runlog.emit("text", "\n   前置 链路自证帧(管理芯自答, 不判条目) %d 字节: %s"
          % (len(_ctl), _ctl.hex(" ").upper()), channel='A')
    _rx = bytes(exchange_bytes(ser, _ctl, wait=hit_wait, tag='relay_preflight', what='前置链路自证: 管理芯自答的 698 读表钟') or b'')
    # ⚠ 判"答了没有"**先剥前导 0xFE**: 线上那条应答是 `FE FE FE FE 68 …`(4 个前导里 1 个由
    #   `OpenTx_UART4` 直接写、3 个由发送空中断写, 见本文件 `DISP_TX_PRE` 那段)。拿 `startswith(b"\x68")`
    #   判, 答得再好也判成"没成" —— 实测踩过: 表回了 39 字节的合格应答, 整项却被压成未定论。
    if not _rx.lstrip(b"\xfe").startswith(b"\x68"):
        return _abort("前置链路自证没成: 管理芯对自己应答的 698 读表钟帧回的是 %s ⇒ 表没在跑 / "
                      "485 不通 / 管理芯 698 栈不工作 —— 这一轮的中继判据一条都判不了"
                      % (_rx.hex(" ").upper()[:24] or "(一个字都没回)"))

    try:
        # ---- 第 1 帧 698: ① 中继入口 ----
        r1 = sess.with_trigger(bp_698, send_relay_698, ser, f698, oad, timeout=hit_wait,
                               _join=join_extra, _vars=("port", "g_AddrLog") + pkeys698,
                               _pair_name="7-2 第 1 帧 中继 698")
        h1, v1 = r1.get("hit"), r1.get("vars") or {}
        if h1 is None and r1.get("error") is None:
            # 前置已过 ⇒ 不是台面问题 ⇒ 这帧没走中继那一支, 判不通过。
            add("断[A] ① 698 中继入口命中并归 485 口", False,
                "中继 698 帧(地址特征 %02X)发出后 %.1fs 内 %s 没命中 ⇒ 这帧**没被认成"
                "转发给计量芯的帧**(逻辑地址位没取到, 或在更早的地方就被丢掉/自己应答了)"
                % (P.MANAGE_AF | RELAY_AF_LOGIC, hit_wait, breakpoint.text(bp_698)),
                crit="①", falsify="逻辑地址位判错 ⇒ 这帧被当普通帧自己应答, 断点不命中")
        elif h1 is None:
            add("断[A] ① 698 中继入口命中并归 485 口", None,
                "触发那一侧抛了异常, 帧可能没发出去: %s ⇒ 本次没做成" % r1.get("error"),
                crit="①", falsify="逻辑地址位判错 ⇒ 这帧被当普通帧自己应答, 断点不命中")
        else:
            runlog.emit("text", "   [白盒] 断[A] 第 1 帧 停在 %s | port=%s | g_AddrLog=%s"
                  % (h1.where(), v1.get("port"), v1.get("g_AddrLog")), channel='A')
            got1 = vars_bytes(v1, pkeys698)
            runlog.emit("text", "   [白盒] 解析层拿到的 %d 字节 = %s"
                  % (len(f698), got1.hex(" ").upper() if got1 else "(读不全)"), channel='A')
            port1 = kwh_num(v1.get("port"))
            add("断[A] ① 698 中继入口命中并归 485 口", port1 == DISP_PORT_485,
                "%s 在 %.1fs 内命中(停在 %s); 入参 port=%s(期望 %d=PT_485_M); "
                "g_AddrLog=%s(置位就该是 1); 这帧的地址特征 = %02X"
                % (breakpoint.text(bp_698), hit_wait, h1.where(), v1.get("port"), DISP_PORT_485,
                   v1.get("g_AddrLog"), P.MANAGE_AF | RELAY_AF_LOGIC),
                crit="①", falsify="逻辑地址位判错 ⇒ 这帧被当普通帧自己应答, 断点不命中")

        # ---- 第 2 帧 698: ② 转发动作 + ③ 转发帧文 ----
        r2 = sess.with_trigger(bp_relay, send_relay_698, ser, f698, oad, timeout=hit_wait,
                               _join=join_extra, _vars=("port", "Len") + ukeys,
                               _pair_name="7-2 第 2 帧 中继 698(转发落点)")
        h2, v2 = r2.get("hit"), r2.get("vars") or {}
        if h2 is None:
            runlog.emit("text", "   [白盒] 第 2 帧发出后 %.1fs 内没等到 %s 命中" % (hit_wait, breakpoint.text(bp_relay)), channel='A')
            _o2 = None if r2.get("error") else False
            _d2 = ("触发那一侧抛了异常, 帧可能没发出去: %s ⇒ 本次没做成" % r2.get("error")
                   if _o2 is None else
                   "第 2 帧(同一条中继 698)发出后 %.1fs 内 %s 没命中 ⇒ 转发动作**没有被调到**"
                   " —— 要么 ① 那一支根本没往下走, 要么 %s 的落点条件不成立(计量芯口不在空闲态)"
                   % (hit_wait, breakpoint.text(bp_relay), breakpoint.text(bp_698)))
            for _c, _t, _f in (("②", "698 转发动作发生",
                                "落点条件不成立或转发没被调用 ⇒ 断点不命中"),
                               ("③", "698 转发帧文正确",
                                "搬运长度算错/缓冲没清 ⇒ 字节与发出帧不等")):
                add("断[C] %s %s" % (_c, _t), _o2, _d2, crit=_c, falsify=_f)
        else:
            runlog.emit("text", "   [白盒] 断[C] 第 2 帧 停在 %s | port=%s | Len=%s"
                  % (h2.where(), v2.get("port"), v2.get("Len")), channel='A')
            port2, len2 = kwh_num(v2.get("port")), kwh_num(v2.get("Len"))
            add("断[C] ② 698 转发动作发生", port2 == RELAY_PORT_METER and len2 == len(f698),
                "转发动作被调到(落在 %s), 入参 port=%s(期望 %d=PT_UARTM 计量芯口) / Len=%s(期望 %d)"
                % (h2.where(), v2.get("port"), RELAY_PORT_METER, v2.get("Len"), len(f698)),
                crit="②", falsify="落点条件不成立或转发没被调用 ⇒ 断点不命中")

            gotu = vars_bytes(v2, ukeys[:len(f698)]) if len2 == len(f698) else None
            if gotu is None:
                add("断[C] ③ 698 转发帧文正确", None,
                    "计量芯口缓冲这一次没读全(或 Len 不是 %d, 读的区间没对齐) ⇒ 本次没做成" % len(f698),
                    crit="③", falsify="搬运长度算错/缓冲没清 ⇒ 字节与发出帧不等")
            else:
                same3 = (gotu == bytes(f698))
                add("断[C] ③ 698 转发帧文正确", same3,
                    "计量芯口 buff 起 %d 字节 %s; 发出的是 %s; 逐字节%s"
                    % (len(gotu), gotu.hex(" ").upper(), bytes(f698).hex(" ").upper(),
                       "全等" if same3 else "**不等**"),
                    crit="③", falsify="搬运长度算错/缓冲没清 ⇒ 字节与发出帧不等")

        # ---- 第 3 帧 645: ④ 透传入口 ----
        r3 = sess.with_trigger(bp_645, send_relay_645, ser, f645, timeout=hit_wait,
                               _join=join_extra, _vars=("port", "stAddr") + pkeys645,
                               _pair_name="7-2 第 3 帧 中继 645")
        h3, v3 = r3.get("hit"), r3.get("vars") or {}
        if h3 is None and r3.get("error") is None:
            add("断[B] ④ 645 透传入口命中并归 485 口", False,
                "中继 645 帧(CMD 0x%02X, 地址=本表地址)发出后 %.1fs 内 %s 没命中 ⇒ 这帧**没进"
                " 0x91/0x94/0xE1/0xE4 四档共用那段体**(功能码没分派到它, 或地址没判成 ADR_ABS)"
                % (RELAY_CMD_645_REPLY, hit_wait, breakpoint.text(bp_645)),
                crit="④", falsify="地址判定或功能码分派错了 ⇒ 断点不命中")
        elif h3 is None:
            add("断[B] ④ 645 透传入口命中并归 485 口", None,
                "触发那一侧抛了异常, 帧可能没发出去: %s ⇒ 本次没做成" % r3.get("error"),
                crit="④", falsify="地址判定或功能码分派错了 ⇒ 断点不命中")
        else:
            got3 = vars_bytes(v3, pkeys645)
            runlog.emit("text", "   [白盒] 断[B] 第 3 帧 停在 %s | port=%s | stAddr=%s"
                  % (h3.where(), v3.get("port"), v3.get("stAddr")), channel='A')
            runlog.emit("text", "   [白盒] 解析口拿到的 %d 字节 = %s"
                  % (len(raw645), got3.hex(" ").upper() if got3 else "(读不全)"), channel='A')
            port3 = kwh_num(v3.get("port"))
            add("断[B] ④ 645 透传入口命中并归 485 口", port3 == DISP_PORT_485,
                "%s 在 %.1fs 内命中(停在 %s); 入参 port=%s(期望 %d=PT_485_M); "
                "地址判定 stAddr=%s(ADR_ABS 才进这个 if); 解析口拿到 %s"
                % (breakpoint.text(bp_645), hit_wait, h3.where(), v3.get("port"), DISP_PORT_485,
                   v3.get("stAddr"), got3.hex(" ").upper() if got3 else "(读不全)"),
                crit="④", falsify="地址判定或功能码分派错了 ⇒ 断点不命中")

        # ---- 第 4 帧 645: ⑤ 透传帧文正确 ----
        r4 = sess.with_trigger(bp_relay, send_relay_645, ser, f645, timeout=hit_wait,
                               _join=join_extra, _vars=("port", "Len") + ukeys,
                               _pair_name="7-2 第 4 帧 中继 645(转发落点)")
        h4, v4 = r4.get("hit"), r4.get("vars") or {}
        if h4 is None and r4.get("error") is None:
            add("断[C] ⑤ 645 透传帧文正确", False,
                "第 4 帧(同一条中继 645)发出后 %.1fs 内 %s 没命中 ⇒ 转发动作**没有被调到**"
                " —— 要么 ④ 那一支根本没往下走, 要么 %s 的落点条件不成立(计量芯口不在空闲态)"
                % (hit_wait, breakpoint.text(bp_relay), breakpoint.text(bp_645)),
                crit="⑤", falsify="漏了 DLT645Link.c:490 那次 +0x33(或重复加) ⇒ 数据域与收到的线上字节不等")
        elif h4 is None:
            add("断[C] ⑤ 645 透传帧文正确", None,
                "触发那一侧抛了异常, 帧可能没发出去: %s ⇒ 本次没做成" % r4.get("error"),
                crit="⑤", falsify="漏了 DLT645Link.c:490 那次 +0x33(或重复加) ⇒ 数据域与收到的线上字节不等")
        else:
            len4 = kwh_num(v4.get("Len"))
            got4 = vars_bytes(v4, ukeys[:len(exp645)]) if len4 == len(exp645) else None
            if got4 is None:
                add("断[C] ⑤ 645 透传帧文正确", None,
                    "计量芯口缓冲这一次没读全(或 Len=%s 不是 %d[=645 帧去 FE 后的长度], 读的区间"
                    "没对齐) ⇒ 本次没做成" % (v4.get("Len"), len(exp645)),
                    crit="⑤", falsify="漏了 DLT645Link.c:490 那次 +0x33(或重复加) ⇒ 数据域与收到的线上字节不等")
            else:
                same5 = (got4 == exp645)
                add("断[C] ⑤ 645 透传帧文正确", same5,
                    "停在 %s, Len=%s; 计量芯口 buff 起 %d 字节 %s; 期望(收到的线上字节原样) %s; 逐字节%s"
                    % (h4.where(), v4.get("Len"), len(got4), got4.hex(" ").upper(),
                       exp645.hex(" ").upper(), "全等" if same5 else "**不等**"),
                    crit="⑤", falsify="漏了 DLT645Link.c:490 那次 +0x33(或重复加) ⇒ 数据域与收到的线上字节不等")

        # ---- 第 5 帧 中继 698: ⑥⑦ 回程回到请求来向那口 ----
        # ⚠ 这一帧与前四帧是**同一条**: 中继 698 本来就是"主站要发给计量芯"的样子, 计量芯认它就答,
        #   答回来的东西在 `:1096 else if (port == PT_UARTM)` 那一支里被搬回 485。停的那一句
        #   `Start_Relay_Frame(PT_485_M, Len);` 端口是**写死在参数里的字面量**, 所以"命中"本身
        #   就答了"回到的是 485 那一口"(回载波口的是 :1120, 另一行, 停不到这儿)。
        r5 = sess.with_trigger(bp_back, send_relay_698, ser, f698, oad, timeout=back_wait,
                               _join=join_extra, _vars=("port", "Len") + bkeys,
                               _pair_name="7-2 第 5 帧 中继 698(等回程)")
        h5, v5 = r5.get("hit"), r5.get("vars") or {}
        back5 = b""
        try:
            back5 = bytes(r5.get("result") or b"")
        except Exception:
            back5 = b""
        if h5 is None or r5.get("error"):
            # ⑥ 判不判得死, 取决于**回程有没有被走到**: 前面 ② 或 ⑤ 命中 = 管理芯确实把帧转给了
            # 计量芯, 那之后应答没被转回 485 就是整表这一路不通 ⇒ 判不通过。前面就断了(一个转发
            # 落点都没命中)时, 回程根本没被走到, 这一条无从谈起 ⇒ 记"没做成"(本轮的账已由 ②⑤ 认领)。
            _fwd = (h2 is not None) or (h4 is not None)
            _why5 = ("%s 在 %.1fs 内没命中" % (breakpoint.text(bp_back), back_wait)
                     if h5 is None else "命中后读变量出错: %s" % r5.get("error"))
            _tail5 = ("; 485 口这一次收到 %d 字节: %s" % (len(back5), back5.hex(" ").upper())
                      if back5 else "; 485 口这一次没收到任何字节")
            if r5.get("error"):
                _o6 = None
                _d6 = "触发那一侧抛了异常, 帧可能没发出去: %s ⇒ 本次没做成" % r5.get("error")
            elif _fwd:
                _o6 = False
                _d6 = ("%s ⇒ 管理芯已经把帧转给了计量芯(②/⑤ 命中过), 却没有帧走到“回 485”"
                       "那一支%s —— **回程段(计量芯→管理芯→485)没转回来**" % (_why5, _tail5))
            else:
                _o6 = None
                _d6 = ("%s ⇒ 本次一个转发落点都没命中, 回程根本无从走到 ⇒ 本次没做成"
                       "(这一轮的账由 ②⑤ 认领)%s" % (_why5, _tail5))
            add("断[D] ⑥ 回程回到请求来向那口", _o6, _d6,
                crit="⑥", falsify="回程被丢或走错支(回载波口去了) ⇒ 断点不命中")
            add("断[D] ⑦ 回程推的字节数对得上那条应答帧", None,
                "⑥ 没命中 ⇒ 没有 Len 可比 ⇒ 本次没做成",
                crit="⑦", falsify="搬的是半条帧或连缓冲残渣一起推 ⇒ Len 与帧声明的长度不等")
        else:
            runlog.emit("text", "   [白盒] 断[D] 第 5 帧 停在 %s | port=%s | Len=%s"
                  % (h5.where(), v5.get("port"), v5.get("Len")), channel='A')
            add("断[D] ⑥ 回程回到请求来向那口", True,
                "%s 在 %.1fs 内命中(停在 %s): 这一句是 Start_Relay_Frame(PT_485_M, Len), "
                "端口是字面量 ⇒ 这条应答回到的是 485 那一口(请求的来向); "
                "485 口总共收到 %d 字节: %s"
                % (breakpoint.text(bp_back), back_wait, h5.where(), len(back5),
                   back5.hex(" ").upper() if back5 else "(串口这一侧没收到, 但断点先命中了)"),
                crit="⑥", falsify="回程被丢或走错支(回载波口去了) ⇒ 断点不命中")

            len5 = kwh_num(v5.get("Len"))
            got5 = vars_bytes(v5, bkeys[:len5]) if (len5 and len5 <= len(bkeys)) else None
            if got5 is None:
                add("断[D] ⑦ 回程推的字节数对得上那条应答帧", None,
                    "Len=%s 读不出或大于一次能读的 %d 字节 ⇒ 本次没做成"
                    % (v5.get("Len"), len(bkeys)),
                    crit="⑦", falsify="搬的是半条帧或连缓冲残渣一起推 ⇒ Len 与帧声明的长度不等")
            else:
                self5 = reply_frame_len(got5)
                if self5 is None:
                    add("断[D] ⑦ 回程推的字节数对得上那条应答帧", None,
                        "推回 485 的头 %d 字节 %s 认不出帧头(645 要 [7]==0x68, 698 要 [0]==0x68)"
                        " ⇒ 没做成(推的不是可解析的帧)" % (len(got5), got5.hex(" ").upper()),
                        crit="⑦", falsify="搬的是半条帧或连缓冲残渣一起推 ⇒ Len 与帧声明的长度不等")
                else:
                    same7 = (self5 == len5)
                    add("断[D] ⑦ 回程推的字节数对得上那条应答帧", same7,
                        "停在 %s, Len=%s(固件实际推回 485 的字节数); 目标缓冲起 %d 字节 %s; "
                        "这条帧自己声明 %d 字节 ⇒ %s"
                        % (h5.where(), v5.get("Len"), len(got5), got5.hex(" ").upper(), self5,
                           "对得上" if same7 else "**对不上**(推少了=半条帧, 推多了=连缓冲残渣一起推)"),
                        crit="⑦", falsify="搬的是半条帧或连缓冲残渣一起推 ⇒ Len 与帧声明的长度不等")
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
