# -*- coding: utf-8 -*-
"""
meterlib/p645.py —— DL/T645-07 协议: 组帧 / 校验 / 解码 / 标准号

**一个协议一个文件。** 本文件里只有 645 —— 它的帧怎么组、怎么校、怎么解、标准 DI 与指令码,
以及 AA80 直读这个入口。

AA80 为什么在这里(而不是独立成第三个协议文件)
--------------------------------------------
看一眼 `read_aa80_645` 的组帧就知道: 它走的就是 645 的 `C=0x11` 读, DI 尾三字节固定 `AA 80 04`,
负载 = 4B 区内偏移(LE) + 1B 长度。它不是另一个协议, 是 645 的一个**寻址入口**(厂商留的远程
调试通道)。它自带的只有"绝对地址 → (区号, 区内偏移)"这条折算, 那是 AA80 的语义, 一并收在这里。

不在这里的东西(有意, 不是漏)
----------------------------
  · 串口怎么开、怎么收发             -> `meterlib/transport.py`(传输层, 与协议无关)
  · "这个口后面是不是本表"           -> `meterlib/session.py`(注册读钟探活，transport调用)
  · 读回怎么判过 / 用例怎么拼 / 记录怎么落库 -> `application/services_debug/commands.py`(语义层与用例层)
  · 冻结/事件记录的对象号与记录 OAD  -> `meterlib/p698.py`(那些是 698 的对象模型)

运行(在 帧收发基础/src 下, 与其他 `python -m` 同规矩):
    python -m meterlib.p645          # 离线自检(不开串口)
"""
from meterlib import frame as frame_types
import sys


from common import profile, runlog


def table_address():
    return profile.get('TABLE_ADDR')


def bcd8(value):
    """把0..99编码为一个压缩BCD字节。"""
    if type(value) is not int or not 0 <= value <= 99:
        raise ValueError('BCD值应为0..99整数')
    return ((value // 10) << 4) | (value % 10)


def unbcd8(value):
    """解码一个压缩BCD字节；任一半字节大于9时拒绝。"""
    if type(value) is not int or not 0 <= value <= 0xFF:
        raise ValueError('BCD字节应为0..255整数')
    high, low = value >> 4, value & 0x0F
    if high > 9 or low > 9:
        raise ValueError('无效BCD字节0x%02X' % value)
    return high * 10 + low




BROADCAST_ADDR = b"\x99" * 6      # 645 广播地址(协议标准, 通用)


# ============================ 组帧 ============================
def frame_645(cmd, data, addr=None, preamble=True, proto=frame_types.PROTO_645):
    """
    645 帧: [FE*4] 68 + 地址(6) + 68 + 控制码 + 长度L + 数据域 + CS + 16
      * 数据域线上编码 = 值 +0x33/字节 (收帧先 -0x33)
      * CS = 全帧(含两个68,不含末尾16)逐字节累加和取低字节   [本表实测, 见经验总结]
    例(进入厂内): cmd=0x1F data=0F 55 FF addr=AA*6

    ⚠ 返回的是 `frame_types.Frame` —— 它**就是** `bytes`, 只是把"这一帧是哪个协议"钉在字节上
      (发帧/判定两行都从它取, 所以两处不可能标成两个协议)。默认 `645`; **AA80 那一族**走
      645 封装但要单列一格, 由 `read_aa80_645` 传 `proto=PROTO_AA80` —— 那是全仓唯一一处例外,
      因为"读的是私有 RAM 区"与"读一块普通 DI"在日志里必须一眼分得出。
    """
    addr = addr if addr else b"\xAA" * 6
    enc = bytes((b + 0x33) & 0xFF for b in data)                    # +0x33 编码
    body = b"\x68" + addr + b"\x68" + bytes([cmd, len(enc)]) + enc
    cs = (sum(body) & 0xFF)
    fr = body + bytes([cs]) + b"\x16"
    return frame_types.Frame((b"\xFE\xFE\xFE\xFE" + fr) if preamble else fr, proto)


def read_di(di, *, addr=None):
    """组 DL/T645-07 通用 DI 读请求；di 是标准四字节 DI 的整数表示。"""
    if type(di) is not int or not 0 <= di <= 0xFFFFFFFF:
        raise ValueError('DI应为0..0xFFFFFFFF整数')
    return frame_645(0x11, di.to_bytes(4, 'little'), addr=addr or table_address())


def write_di(di, value, *, addr=None):
    """组 DL/T645-07 通用 DI 写请求；value 是 DI 后的数据域明文。"""
    if type(di) is not int or not 0 <= di <= 0xFFFFFFFF:
        raise ValueError('DI应为0..0xFFFFFFFF整数')
    if not isinstance(value, (bytes, bytearray, memoryview)):
        raise TypeError('DI写入值应为bytes-like')
    return frame_645(0x14, di.to_bytes(4, 'little') + bytes(value), addr=addr or table_address())


def decode_di_read(rx, di, *, want_addr=None):
    """解码通用DI读应答，验证0x91命令及DI回显，返回(值, 说明)。"""
    if type(di) is not int or not 0 <= di <= 0xFFFFFFFF:
        raise ValueError('DI应为0..0xFFFFFFFF整数')
    command, body, reason = decode_645_reply(rx, want_addr=want_addr)
    expected = di.to_bytes(4, 'little')
    if command != 0x91:
        return None, reason or ('读应答命令应为0x91，实际为%s' %
                                ('无应答' if command is None else '0x%02X' % command))
    if len(body) < 4 or body[:4] != expected:
        return None, '读应答DI回显不匹配'
    return body[4:], ''


def validate_645(b, allow_fe=True):
    """校验一帧 645-07 帧(容忍前置 FE×4). 返回 (ok, msg). 校验 双68/长度/CS累加低字节/尾16.
    界与序照固件 DLT645Link.c:225-239(Analyse_645Prot): L 上限 244, 先判"收齐"再报格式错。"""
    b = bytes(b)
    while allow_fe and b[:1] == b"\xfe":
        b = b[1:]
    if len(b) < 12 or b[0] != 0x68 or b[7] != 0x68:
        return False, "非 645 帧(缺68头/第二68/过短)"
    L = b[9]
    if L > 244:                                                    # 固件 DLT645Link.c:225 同界(256-12)
        return False, "长度字节 L=%d 越界(数据域最长 244)" % L
    if len(b) < L + 12:                                            # 固件 :229 的 ST_NotOver: 表没发完, 不是坏帧
        return False, "帧未收齐(L=%d 需 %dB, 实收 %d)" % (L, L + 12, len(b))
    if len(b) != L + 12:
        return False, "长度 L=%d 与实际 %d 不符" % (L, len(b))
    if b[-1] != 0x16:
        return False, "缺帧尾 16"
    if (sum(b[0:10 + L]) & 0xFF) != b[10 + L]:
        return False, "CS 校验不符"
    return True, "645 帧校验通过"


def check_645_addr(a, want=None):
    """地址是不是本表. 逐字节照固件 DLT645Link.c:92(Check_ComAddr): 本表 / 6×99 / 6×AA / 逐字节 AA 通配。
    固件发应答时 `Get_MeterAddr` 把地址域改写成表自己的号(:572), 所以应答地址恒等于本表号 ⇒ 可判。
    `want=None` 取画像本表号; 画像没加载(table_address() is None)时无从判 ⇒ 放行(不拿"不知道"当"错")。"""
    a = bytes(a)
    if len(a) != 6:
        return False, "地址 %s 非 6 字节" % a.hex(" ").upper()
    if want is None:
        want = table_address()
    if want is None:
        return True, ""
    want = bytes(want)
    for i in range(6):
        if a[i] != 0x99 and a[i] != 0xAA and a[i] != want[i]:
            return False, "应答地址 %s 非本表 %s" % (a.hex(" ").upper(), want.hex(" ").upper())
    return True, ""


# ============================ 读帧(标准 DI) ============================
# 时钟/电能/温度这几条是"本表可直接读回"的标准量, 语义名固定、DI 固定, 故收在协议层。
def read_time645_dt():
    """645 读 日期时间 DI 0400010C -> 应答7B BCD [秒分时周日月年]."""
    return frame_645(0x11, bytes.fromhex("0C 01 00 04"), addr=table_address())


def read_time645_date():
    """645 读 日期及星期 DI 04000101 -> [周日月年]."""
    return frame_645(0x11, bytes.fromhex("01 01 00 04"), addr=table_address())


def read_time645_time():
    """645 读 时间 DI 04000102 -> [秒分时]."""
    return frame_645(0x11, bytes.fromhex("02 01 00 04"), addr=table_address())


def read_elect645_total():
    """645 读 组合有功总电能 DI 00000000 (管理芯镜像值 == 计量芯 Watch)."""
    return frame_645(0x11, bytes.fromhex("00 00 00 00"), addr=table_address())


def read_temp645_e0():
    """645 0xE0 厂商读温度(子码 E0800007, 本地实现, s16 LE)."""
    return frame_645(0x11, bytes.fromhex("07 00 80 E0"), addr=table_address())


# ============================ AA80 直读入口(645 的一个寻址模式, 不是第三个协议) ============================
# 区基址/偏移常量(与 FM33A0XXEV.h 821-823 / CpuCfg.c 一致)
SRAM_BASE = 0x20000000
PERIPH_BASE = 0x40000000
INFO_BASE = 0x00080000
SRAM_TOP = 0x20040000      # FM33A0610 SRAM 上限(估; 超出会 base 判失败进而按 flash raw 处理)
AA80_MAX_LEN = 128


def abs_to_aa80(addr):
    """绝对地址 -> (region, offset)。按地址所在区间自动归区(只认本机能直读的三段 + flash raw)。"""
    if INFO_BASE <= addr < SRAM_BASE:                      # INFO 0x00080000 段
        return 4, addr - INFO_BASE
    if SRAM_BASE <= addr < SRAM_TOP:                       # 内部 RAM
        return 1, addr - SRAM_BASE
    if PERIPH_BASE <= addr:                                # APB
        return 2, addr - PERIPH_BASE
    return 0, addr                                         # flash 基址0 = raw


def read_aa80_645(region, addr, length, table_addr=None):
    """AA80 直读管理芯本地内存(真实外部直读入口, 非0xE0): CMD 0x11 LEN09.
    DI=[区号DI0,0xAA,0x80,0x04]; 负载=4B地址LE + 1B长度(≤128).
    ⚠ 地址=【区内偏移】非绝对: 固件 CpuCfg.c Read_*Data 按区加基址再读(RAM 0x20000000/APB 0x40000000/
    INFO 0x00080000; flash 基址0=绝对; EEPROM/外部flash/ESAM 用原始地址). 传绝对 RAM 地址会越界读挂死→整帧静默
    (2026-09-09 实测根因). .out 符号=绝对, 用前减基址. 区号: 0内部FLASH 1内部RAM 2APB 3外部EEPROM
    4INFO 5外部FLASH 6ESAM. 应答=4B地址回显+N字节原样. 见 对表操作总纲 并入「经验总结.md」§14."""
    if not (0 <= region <= 6):
        raise ValueError("AA80 区号 0..6, 实为 %r" % region)
    length = max(1, min(AA80_MAX_LEN, int(length)))
    pl = bytes([region, 0xAA, 0x80, 0x04]) + int(addr).to_bytes(4, "little") + bytes([length])
    # 全仓唯一一处 645 封装但要单列协议格的: 读私有 RAM/FLASH 区, 见 frame_645 的 docstring
    return frame_645(0x11, pl, addr=(table_addr or table_address()), proto=frame_types.PROTO_AA80)


# ============================ 应答解码 ============================
def decode_645_reply(rx, want_addr=None):
    """645 应答 → (命令字节, 数据域明文, 说明). 0x94=写成功 0x91=读 0xD4=错(下一字节=错误码).
    例: 0x14 写成功答 68 11 11 11 11 11 11 68 94 00 CA 16(CS=CA) → 返回 (0x94, b'', '').

    **整帧先过硬校验再 -0x33 解码**(固件 DLT645Link.c:234/263 就是这个次序: 先 Check_645Frame, 过了才
    减 0x33)。逐个 `68` 按帧自己的 L 切出 `L+12` 字节校验、取第一条整帧合法的 —— 收帧缓冲前面可能压着
    上一帧的残尾或噪声, 只认 `find(0x68)` 那一条会把**根本没校验过**的字节当应答解出值来(读回的日期
    就那么"假成功"过)。校验不过时不返回半截值, 返回 `None` + 卡在哪一关, 由调用方报"无有效应答"。"""
    rx = bytes(rx or b"")
    why = "无 645 应答帧"
    for i in range(len(rx)):
        if rx[i] != 0x68 or len(rx) < i + 11 or rx[i + 7] != 0x68:
            continue
        cand = rx[i:i + rx[i + 9] + 12]
        vok, vmsg = validate_645(cand, allow_fe=False)
        if not vok:
            why = vmsg
            continue
        aok, amsg = check_645_addr(cand[1:7], want_addr)
        if not aok:
            why = amsg
            continue
        cmd = cand[8]
        seg = bytes((x - 0x33) & 0xFF for x in cand[10:10 + cand[9]])
        if cmd == 0xD4:
            return cmd, seg, ("ER_OTHER(0x01)" if seg and seg[0] == 0x01 else "err=0x%02X" % (seg[0] if seg else 0))
        return cmd, seg, ""
    return None, b"", why


# ============================ 645 标准数据标识 / 指令码 ============================
# 出处: 原 meterlib/obj698.py 的 645 段(那是"698 + 645 混装"的常量库, 2026-09-18 按协议分家时归到这里)。
BILLDAY_DI_HEX  = "04000B01"     # 第1结算日 DI(0x11 读 / 0x14 写)
BILLDAY_READ_DI = bytes.fromhex("01 0B 00 04")   # 0x11 读第1结算日的数据域(与 overlay 同字节)
CLEAR_645_ALL   = 0x1A           # 645 电表清零(0x03 编程态)
CLEAR_645_EV    = 0x1B           # 645 事件清零


# ============================ 离线自检(不开串口) ============================
def selftest():
    """只验"字节长什么样": 组帧、校验、AA80 折算、解码。不碰串口、不需要画像(645 的组帧与表无关)。"""
    ok = True

    def chk(label, cond, extra=""):
        runlog.emit("text", "%-42s %s%s" % (label, "OK" if cond else "FAIL", ("  " + extra) if extra else ""), channel='A')
        return bool(cond)

    # 1) 645 厂内帧应重建出已验证请求
    f = frame_645(0x1F, bytes.fromhex("0F 55 FF"))
    want = bytes.fromhex("FE FE FE FE 68 AA AA AA AA AA AA 68 1F 03 42 88 32 EA 16")
    ok &= chk("645 厂内帧逐字节", f == want, f.hex(" ") if f != want else "")

    # 2) 帧校验器应能通过已核实帧
    vok, vmsg = validate_645(frame_645(0x1F, bytes.fromhex("0F 55 FF")))
    ok &= chk("validate_645 通过已核实帧", vok, vmsg)

    # 3) 改一个字节应校验不过(否则"校验通过"是句空话)
    bad = bytearray(frame_645(0x1F, bytes.fromhex("0F 55 FF")))
    bad[13] ^= 0x01
    nok, _ = validate_645(bytes(bad))
    ok &= chk("validate_645 篡改一字节即不过", not nok)

    # 4) 绝对地址 → (区, 偏移) 折算(RAM 偏移必须 = 绝对 - 0x20000000)
    for a, want_rc in [(0x200089E4, (1, 0x89E4)), (0x200090B0, (1, 0x90B0)),
                       (0x00080000, (4, 0)), (0x40000000, (2, 0)), (0x0000A000, (0, 0xA000))]:
        got = abs_to_aa80(a)
        ok &= chk("abs_to_aa80 0x%08X" % a, got == want_rc,
                  "区%d 偏移0x%06X" % got if got == want_rc else "得到 %s, 应为 %s" % (got, want_rc))

    # 5) AA80 组帧(区1 RAM 偏移 0x9000): 是 645 帧, 且数据域里带了区号与长度
    fr = read_aa80_645(1, 0x9000, 8)
    ok &= chk("read_aa80_645 组帧(区1)", isinstance(fr, bytes) and fr.startswith(b"\xfe") and len(fr) > 20,
              "%dB" % len(fr))

    # 6) 解码: 读应答 0x91 要能取回明文; 错应答 0xD4 要能报出错误码
    #    两条都是 2026-09-30 那轮 4-6 跑出来的**实录帧**(log/4_6_aa80_20260930_141125.log:7341/7350),
    #    不是手搓的 —— 原先这两条 fixture 的 CS 是错的(照 0x94 成功帧改命令字节没重算 CS: 0x91 那条
    #    低 3 是 0xCA→0xC7), 因为没人拿 validate 校过它们, 一直没暴露。
    ans = bytes.fromhex("68 11 11 11 11 11 11 68 91 06 34 3E 33 37 33 39 15 16")
    cmd, seg, why = decode_645_reply(ans)
    ok &= chk("decode_645_reply 读应答 0x91", cmd == 0x91 and seg == bytes.fromhex("01 0B 00 04 00 06"), why)
    di = 0x04000B01
    rd = read_di(di)
    ok &= chk("read_di DI线上低字节优先", validate_645(rd)[0] and
              decode_645_reply(rd)[1] == bytes.fromhex("01 0B 00 04"))
    wr = write_di(di, bytes.fromhex("00 05"))
    ok &= chk("write_di保留DI和值", validate_645(wr)[0] and
              decode_645_reply(wr)[1] == bytes.fromhex("01 0B 00 04 00 05"))
    read_value, read_error = decode_di_read(ans, di)
    ok &= chk("decode_di_read匹配DI回显", read_value == bytes.fromhex("00 06") and not read_error)
    mismatch_value, mismatch_error = decode_di_read(ans, 0x04000B02)
    ok &= chk("decode_di_read拒绝错误DI回显", mismatch_value is None and 'DI回显' in mismatch_error)
    err = bytes.fromhex("68 11 11 11 11 11 11 68 D4 01 34 3F 16")
    cmd2, seg2, why = decode_645_reply(err)
    ok &= chk("decode_645_reply 错应答 0xD4", cmd2 == 0xD4 and seg2 == b"\x01", why)

    # 7) 解码前必须过硬校验: 篡改一字节 / 少收半截 / 不是本表地址 —— 一律不许解出值来
    ans_bad = bytearray(ans)
    ans_bad[12] ^= 0x01
    c3, _, w3 = decode_645_reply(bytes(ans_bad))
    ok &= chk("篡改一字节不得解出值", c3 is None and "CS" in w3, w3)
    c4, _, w4 = decode_645_reply(ans[:12])
    ok &= chk("半截帧不得解出值", c4 is None and "未收齐" in w4, w4)
    ok &= chk("非本表地址不得解出值",
              decode_645_reply(ans, want_addr=b"\x22" * 6)[0] is None and check_645_addr(ans[1:7])[0],
              check_645_addr(ans[1:7], b"\x22" * 6)[1])

    # 8) 收帧缓冲前面压着噪声/上一帧残尾时, 要跳过它解出后面那条真帧(原先只认第一个 68)
    c5, seg5, w5 = decode_645_reply(b"\xfe\x68\x00\xff" + ans)
    ok &= chk("跳过噪声取后面那条真帧", c5 == 0x91 and seg5 == seg, w5)

    runlog.emit("text", "SELFTEST p645:", "ALL PASS" if ok else "HAS FAILURE", channel='B')
    return ok


def main(argv=None):
    from common.runlog import ensure_utf8_stdout
    ensure_utf8_stdout()
    runlog.emit("text", "== meterlib.p645 离线自检(不开串口) ==", channel='B')
    ok = selftest()
    return 0 if ok else 1


# 对象/指令定义迁入；来源为原工程画像引用的固件表，不代表实表逐项通过。
SV_DI_VER = "04CC0000"

SV_DI_FAC = "E1000000"

CLR_EV_DIS_ALL = 0xFFFFFFFF

CLR_EV_DIS_SAVED = 0x43000500

CLR_EV_DIS_PART = 0x033000FF

RELAY_CMD_R = {0x1A: "拉闸", 0x1B: "允许合闸", 0x1C: "直接合闸", 0x1D: "预跳闸1", 0x1E: "预跳闸2",
               0x3A: "保电", 0x3B: "保电解除", 0x2A: "报警", 0x2B: "报警解除"}

KP_CMD_OFF = 0x1A

KP_CMD_INDIR = 0x1B

KP_CMD_ON = 0x1C

KP_CMD_OFF1 = 0x1D

KP_CMD_OFF2 = 0x1E

KP_CMD_KEEP = 0x3A

KP_CMD_KEEPOFF = 0x3B

KP_STA3_DI = "04000503"


if __name__ == "__main__":
    sys.exit(main())
