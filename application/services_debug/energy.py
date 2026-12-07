# -*- coding: utf-8 -*-
"""energy —— 应用层。判据/取数/渲染在这儿; 协议编解码在meterlib.p698，事务收发在application.meter。"""
from common import runlog
from application.debug.observations import report_trigger


# 本模块使用的混测布局、样例、等待参数；从旧工程画像迁入，数值保留。
CURKWH_NENY = 10

CURKWH_SLOT = 10

CURKWH_STRIDE = 13

ENE_FRAME_OFF = 110

ENE_FRAME_STEP = 9

ENE_FRAME_LEAD = 1

CURKWH_ENY_NAMES = ("正有功", "反有功", "Q1无功", "Q2无功", "Q3无功",
                    "Q4无功", "正基波", "反基波", "正谐波", "反谐波")

CURKWH_ENY_698 = (1, 2, 3, 4, 5, 6, 7, 8, 9, 12)

CURKWH_BP_ANCHOR = ("kWhData.c", 448)

CURKWH_VAR = "g_CurkWh"

CURKWH_OAD_ROW = {
    "00100400": 0,   # 正向有功
    "00200400": 1,   # 反向有功
    "00500400": 2,   # 第一象限无功
    "00600400": 3,   # 第二象限无功
    "00700400": 4,   # 第三象限无功
    "00800400": 5,   # 第四象限无功
    "01100400": 6,   # 正向基波有功
    "01200400": 7,   # 反向基波有功
    "02100400": 8,   # 正向谐波有功
    "02200400": 9,   # 反向谐波有功
}

WB_STR1 = "'Run_TaskVessel'::STR1_Index"

WB_FRAME0 = "*(unsigned char*)&g_SPIMBuff['Run_TaskVessel'::STR1_Index]"

WB_FRAME0_OK = 0x68

KWH_WIRE_BYTES = 5

KWH_VAL_MASK5 = (1 << (8 * KWH_WIRE_BYTES)) - 1

KWH_DOT_DIV = {0: 1000000, 1: 100000, 2: 10000, 3: 1000, 4: 100}

_KWH_CONV_HI = (8, 4, "HEX", 0)

_KWH_CONV_HI_S = (8, 4, "HEX", 1)

KWH_OAD_698CONV = {                                 # 逐 OAD 显式列(同 CURKWH_OAD_ROW 的规矩)
    "00100400": _KWH_CONV_HI,   # 正向有功
    "00200400": _KWH_CONV_HI,   # 反向有功
    "00300400": _KWH_CONV_HI_S, # 组合无功 1 —— 记录读回那一列走 :5838 `sign = TAB_EnySign[OAD>>20]`
                                #   = TAB_EnySign[3] = 1(:3284 的 `{1,0,0,1,…}`) ⇒ 有符号
    "00400400": _KWH_CONV_HI_S, # 组合无功 2 —— 同上, TAB_EnySign[4] = 1
    "00500400": _KWH_CONV_HI,   # 第一象限无功
    "00600400": _KWH_CONV_HI,   # 第二象限无功
    "00700400": _KWH_CONV_HI,   # 第三象限无功
    "00800400": _KWH_CONV_HI,   # 第四象限无功
    "01100400": _KWH_CONV_HI,   # 正向基波有功
    "01200400": _KWH_CONV_HI,   # 反向基波有功
    "02100400": _KWH_CONV_HI,   # 正向谐波有功
    "02200400": _KWH_CONV_HI,   # 反向谐波有功
    # ---- 分冻结记录表第 1 行那 12 个**单项**电能量(`xx100401`)：只出现在记录里, 按记录那一支登记 ----
    # ⚠ 上面那一族按 **GET 读**那一支取 sign(`:6964`/`:7014` 用 `pOAD[1]>>4`), 这一族按**记录读回**
    #   那一支取 sign(`:5838` 用 `OAD>>20`)；两支下标算法不同, 同一个 OI 可以不同号 ⇒ 逐条登记, 不合并。
    #   两族的 dot 都是 4: 记录那支 `j = ((OAD>>8)&0x0F)==0x02 ? 4 : 8`(:5814), `dot = j/2`(:5838)。
    # ⚠ 这一族的 sign 取"**该 OAD 的物理量是什么符号**", 不抄固件 `TAB_EnySign` 的当下取值 —— 拿固件
    #   自己的尺子当期望, 固件把尺子拿错(见下)时读回值反而"对得上", 判据就永远绿。
    #   符号的依据不在固件源码里, 在线路上: 组合无功 1/2 那两列的对象位实测是 `0x14`(D_Long64 有符号),
    #   其余十条是 `0x15`(D_Long64Un 无符号), 类别见 `DLT698App.c:143-144` —— 与 `xx04 00` 那一族同号。
    #   ⚠ 早先一律取无符号是过头了: 那样固件把组合无功那两列的符号性翻掉也照样过(尺子上少刻一道)。
    # ⚠ `02100401` / `02200401` 与上面十条**一样登记**(不摘掉、不"不比")：`TAB_EnySign` 只有 13 项
    #   (实测 .out 符号为 `[13]`), 这两条的 `OAD>>20` = 33 / 34 越界, 固件读到邻居常量表 TAB_RevByte
    #   的头两字节(0x08 / 0x04, 都 ≥2)⇒ `Convert_EnyData` 见 `sign>=2` **空转返回**(kWhData.c:222),
    #   记录里那两列留着未初始化的槽内容。这正是判据⑪要判掉的那一支, 期望值照 4 位小数、各自该有的
    #   符号给(这两条本身是无符号, 见上)。
    "00100401": _KWH_CONV_HI,   # 正向有功(记录·单项)
    "00200401": _KWH_CONV_HI,   # 反向有功(记录·单项)
    "00300401": _KWH_CONV_HI_S, # 组合无功 1(记录·单项) —— 有符号: 线路对象位 0x14
    "00400401": _KWH_CONV_HI_S, # 组合无功 2(记录·单项) —— 同上, 线路对象位 0x14
    "00500401": _KWH_CONV_HI,   # 第一象限无功(记录·单项)
    "00600401": _KWH_CONV_HI,   # 第二象限无功(记录·单项)
    "00700401": _KWH_CONV_HI,   # 第三象限无功(记录·单项)
    "00800401": _KWH_CONV_HI,   # 第四象限无功(记录·单项)
    "01100401": _KWH_CONV_HI,   # 正向基波有功(记录·单项) —— `OAD>>20` = 17 也已越出 `TAB_EnySign[13]`
    "01200401": _KWH_CONV_HI,   # 反向基波有功(记录·单项) —— 同上, `OAD>>20` = 18
    "02100401": _KWH_CONV_HI,   # 正向谐波有功(记录·单项) —— `OAD>>20` = 33 越界, 见上
    "02200401": _KWH_CONV_HI,   # 反向谐波有功(记录·单项) —— `OAD>>20` = 34 越界, 见上
}

from meterlib.p698 import encode_request

from meterlib import p698
from application.meter import Meter

from common import judge
from application.services_debug import watch
from common.judge import rec



# ============================ 1-2『电能数据 · 与计量芯保持一致』(2026-09-11) ============================
# 触发链: 计量芯帧 → Communicate.c:1039 Save_Caculator_Data
#   → kWhData.c:368 Save_CurEnergyData(g_CurkWh 落值 + Fetch_CRC) / :444 Update_Rate_Energy(费率分摊)
#   → 698 抄电能 → kWhData.c:127 Read_CurkWh(:187 Get_CurkWh 取数) 回读。
# 判过原文: 『698 读回值 = 计量芯来值 = 费率分摊和; 多帧稳定一致』。
#
# ---- 布局事实(编译产物 + 源码双证) ----
#   · `g_CurkWh[1*10*(1+C_RateNum)][8+2]` (kWhData.c:16), `.out` 符号 `size=1300`
#     ⇒ 10*(1+C_RateNum)*10 = 1300 ⇒ **1+C_RateNum = 13**(与 UserCfg.h:287 `#ifndef VER_20Edit`
#     的二分一致: VER_20Edit 已定义 ⇒ C_RateNum=12)。行序 = 正有功/反有功/四象限无功/正反基波/正反谐波。
#   · 每项 10B = 8B 电能(小端) + 2B CRC; CRC = Common.c:475 `Fetch_CRC(p,8)` = (Σ&0xFF)^0x55, (异或)^0xAA。
#   · 计量帧内电能字段自偏移 110 起、每电类步长 9(kWhData.c:374/:381/…); X_Buff = g_SPIMBuff + STR1_Index。
#   · 698 侧: OAD `00<eny<<4> 04 00` 的 eny 经 `TAB_EnyChg`(kWhData.c:21)映射到 g_CurkWh 行
#     (`Read_CurkWh` 内 `eny = TAB_EnyChg[eny]`); 故 `00100400`(eny=1)↔g_CurkWh 行 0(正有功)。
#
# ---- 台面事实(2026-09-11 只读探针实测, 每条当场坐实; 不是从源码推的) ----
#   · 空载: g_Curr/g_PowP = 0; 10 个「总」项里只有**反谐波总 = 150**, 其余 = 0。
#   · 10 个「总」项的 2B CRC **全部配对** ⇒ Save_CurEnergyData 每帧都跑到, 搬运链活着。
#   · 费率项(rateNo 1..12)的 CRC **几乎全坏** ⇒ 从未被合法写过 ⇒ 它们是 `__no_init`(:16)的随机 RAM。
#
# ⇒ 判据④『费率分摊和 == 总』在这台表上答 **False**, 根因是**代码级不对称**(静态可核, 与负载无关):
#     · `Get_CurkWh`(kWhData.c:79)     读费率项前先 `Check_CRC`, 坏则回落 EEPROM, 再不行给 0;
#     · `Update_Rate_Energy`(kWhData.c:456) 读费率项是**裸 `Copy_Data`** —— 把 `__no_init` 的随机值
#       直接 `+= Δ`, 再写回并 `Fetch_CRC` ⇒ **给垃圾盖上"合法"章**; 此后 `Get_CurkWh` 照单全收,
#       698 主站会读到天文数字的费率电量。触发条件 = 某电类总项第一次由 0 变非零且当时费率号 != 0。


























def kwh_crc2(b8):
    """`Fetch_CRC(pData, 8)`(Common.c:475)的 Python 等价 → 2B. 8 个零字节 ⇒ 55 AA."""
    sm = 0
    xr = 0
    for x in bytes(b8):
        sm = (sm + x) & 0xFF
        xr ^= x
    return bytes((sm ^ 0x55, xr ^ 0xAA))




def kwh_slot_ok(slot):
    """10 字节的项(8B 电能小端 + 2B CRC)的 CRC 是否配对 → True/False/None(形态不规)。"""
    if slot is None or len(slot) != CURKWH_SLOT:
        return None
    return bytes(slot[8:10]) == kwh_crc2(slot[0:8])




def kwh_slot_val(slot):
    """10 字节的项的电能值 = 小端 8B 无符号整数, **原始计数**(不是 kWh)。

    标度是 1e-6 kWh(微千瓦时): 固件 `Convert_EnyData` 按该 OAD 的 `dot`(报文保留几位小数)除
    `10^(6-dot)` —— dot=4 ⇒ 除 100, 正好把 6 位小数砍成报文要的 4 位。实测对拍坐实:
    格子 459550482753 与 698 报文 4595504827 是同一个电量(459550.482753 kWh), 只差这 100 倍。
    2026-09-18 更正: 旧 docstring 写的是"标度 4 位小数 ⇒ 值/10000", **是错的** —— 那样 45955048
    kWh 与 698 报文对不上。参见 `KWH_DOT_DIV` 上方那段推导。"""
    return int.from_bytes(bytes(slot[0:8]), "little")




def kwh_slot_units(slot):
    """该格原始计数折成 kWh(浮点, 仅供人读; 判据一律比整数, 不比浮点)。"""
    return kwh_slot_val(slot) / 1000000.0




# ---- 来路/去路的**字节序与定标**(2026-09-11 双证: 源码 + 同项读数对拍, 别照抄推断) ----
#   · **来路(计量芯帧, g_SPIMBuff)**: 一类电量 = `1B 类型码(0x14 long64 / 0x15 long64-un) + 8B **大端**`,
#     值**原封不动**等于 g_CurkWh 存的 u64(反谐波 150 == 150, 逐字节只差字节序)。698 线上本就是
#     MSB-first, 故这不是"帧"的怪癖, 是 698 编码本相。
#   · **去路(698 读回)**: `Read_CurkWh` 只填**低 5 字节**(`pBuff[0..4]` 拼 u64), 再
#     `Convert_EnyData(p, num=8, dot=len/2=4, HEX, sign)` —— `case 4: u64 /= 100`, 最后 `Copy_Data(p,&u64,8)`
#     仍按本机小端写出、由 698 层按大端上线。⇒ **去路是有损的**: 截到低 5 字节(>1.0995e12 溢出)且 //100。
#     实测对拍: rate0 `150` → 线上 `1`;  rate2 `0xE5729B808C=985470304396` → 线上 `9854703043` ✓ 两例全中。
#     (`TP_SoftVer == TP_Release` 时还会再 `/= C_IMP`; 本台实测**没有**这一步 —— 150→1 只除了 100。)











def kwh_bswap64(x):
    """u64 大端↔小端互换(来路帧是大端, g_CurkWh 是本机小端)。None 透传。"""
    if x is None:
        return None
    return int.from_bytes((x & ((1 << 64) - 1)).to_bytes(8, "little"), "big")




def kwh_conv_sign(oad):
    """该 OAD 该带符号还是不带(`KWH_OAD_698CONV` 那一条的 sign 字段); 没登记 ⇒ None。

    记录行里那一列的对象位**该**是哪个由它定: 有符号 `0x14`(D_Long64) / 无符号 `0x15`(D_Long64Un),
    两个都 8 字节(`DLT698App.c:143-144`)。判据只收"两者之一"就放行的话, 固件把某列的符号性翻个个儿
    时值照样读得回, 这一路不进分母(CLAUDE.md 第 30 条)。
    """
    p = KWH_OAD_698CONV.get(oad)
    if p is None:
        return None
    _num, _dot, _code, sign = p
    return sign




def kwh_to_698val(v, oad):
    """g_CurkWh 存的 u64 经 `oad` 这条去路**该**给出的值; `oad` 没登记 ⇒ None(**拒算**)。

    2026-09-18 改: 旧写法 `(v & MASK5) // 100` 把"40 位 + 除 100 + HEX + 无符号"当成所有电类所有
    OAD 的同一把尺子。实际这四样**逐调用点定**(DLT698App.c 里有 `dot=len/2`, 也有 `dot=6` —— 后者
    落 switch 的 `default`, 一次都不除)。故改成按 OAD 查表, **查不到就拒算**, 不许拿 `//100` 顶上去:
    宁可让判据记"未证", 也不许把一个凭默认值算出来的数当成证据。
    换算顺序与固件一致(`Convert_EnyData`, kWhData.c:227-246): 先从 5 字节拼出 u64, 再按 `dot` 除,
    最后按 `num` 字节写出(高 3 字节恒 0)。None 透传。"""
    if v is None:
        return None
    p = KWH_OAD_698CONV.get(oad)
    if p is None:
        return None
    _num, dot, code, sign = p
    if code != "HEX" or sign > 1:
        # 本表只登记 HEX; 符号那两档都实现(固件 `Convert_EnyData` 的 `sign>=2` 是**空转**返回,
        # 故 sign 只有 0/1 两档可算 —— 登记成 0/1 之外的, 是表登记错了, 拒算)
        return None
    u = v & KWH_VAL_MASK5
    div = KWH_DOT_DIV.get(dot, 1)
    if sign == 1 and (u & (1 << (8 * KWH_WIRE_BYTES - 1))):   # 40 位的最高位是符号位
        s = u - (1 << (8 * KWH_WIRE_BYTES))                   # s64 = u64 - 0x10000000000 (kWhData.c:250)
        return -((-s) // div)                                 # C 的 `/` 向零截断, Python 的 `//` 向下取整
    return u // div




def kwh_rows(blob, neny=CURKWH_NENY, stride=CURKWH_STRIDE):
    """g_CurkWh 原始字节 → {(eny, rate): 10 字节的项}; 越出 blob 的项不出现(不补零, 免造假证据)。"""
    out = {}
    for eny in range(neny):
        for rate in range(stride):
            i = (eny * stride + rate) * CURKWH_SLOT
            if i + CURKWH_SLOT <= len(blob):
                out[(eny, rate)] = bytes(blob[i:i + CURKWH_SLOT])
    return out




def kwh_store_plan(chunk=120):
    """`g_CurkWh` 整块怎么读(**纯规划, 不碰串口**): `(绝对地址, 总长, 每片长)` 或 None(画像里没这个变量)。

    ⚠ AA80 单次负载 ≤128B, 1300B 要分 11 次(约 5~6s) ⇒ 读回的是**逐次拼接的非原子快照**;
    费率项/总项在空载台面上不变, 故可用, 但**断点观测那一份才是原子口径**, 判①以断点观测为准。
    读由脚本自己做(`watch.read_mem_aa80` 逐片), 解码走 `kwh_rows`。"""
    a = watch._pvar_addr(CURKWH_VAR)
    if not a:
        return None
    return (a[0], a[1], chunk)




def energy_col_parse(raw):
    """统一解码电能数组，保留各项类型、整数值和元素之后的字节。"""
    b = bytes(raw or b"")
    if not b or b[0] != 1:
        return None
    item, end = p698.decode_data(b)
    if any(tag not in (0x14, 0x15) for tag, value in item[1]):
        return None
    return {"count": len(item[1]), "slots": item[1], "tail": b[end:]}




def energy_ele_raw(ud):
    """普通GET应答中的电能数组；取数位置由APDU解码器确定。"""
    response = p698.decode_response(ud)
    if response['service_code'] != 0x85 or response['kind'] != 1:
        raise p698.ProtocolError('电能整列要求普通GET应答')
    item = next(iter(response['values'].values()))
    if isinstance(item, Exception):
        raise item
    return p698.encode_data(*item) if item[0] == 1 else None




def kwh_wb_vars(rcs=None):
    """断点观测停 `CURKWH_BP_ANCHOR`(:448)时要读的 gdb 表达式(逐项标量, 不整条读数组——
    gdb 对 char 数组按字符串打印, 又难解又不稳; 与 3-2 的 `swTime[0..4]` 同一律)。
      · `'Run_TaskVessel'::STR1_Index` —— 静态局部量, 帧在 g_SPIMBuff 中的起点(:987/:1022)。
      · 帧侧: `g_SPIMBuff[STR1_Index + ENE_FRAME_OFF + ENE_FRAME_STEP*电类号 + ENE_FRAME_LEAD]`
        —— 帧头(STR1_Index)后 ENE_FRAME_OFF = 110 字节起是第一类, 每类占 ENE_FRAME_STEP = 9 字节
        (1 字节类型码 + 8 字节数值), 十类起点 110/119/128/…/191 逐个差 9(kWhData.c:374/:381/…);
        ENE_FRAME_LEAD = 1 是跳过 698 的类型码字节。数值 8B。
      · 存侧: `g_CurkWh[CURKWH_STRIDE*电类号][0]` 值 + `g_CurkWh[CURKWH_STRIDE*电类号][8]` 的 2B CRC
        —— CURKWH_STRIDE = 1+C_RateNum = 13, 是每类电量占的**项数**(1 个「总」+ 12 个费率项),
        所以第 n 类的「总」在第 13*n 项。注意这两处**不是同一个单位**: 帧侧数的是字节, 存侧数的是项。
    ⚠ 表达式里**只有 STR1_Index 是变量**, 其余全是常量 —— 这是故意的: 项地址换算所需的四个常量(帧内起点 ENE_FRAME_OFF=110 / 帧内类步长 ENE_FRAME_STEP=9
      / 存侧项步长 CURKWH_STRIDE=13 / 电类数 CURKWH_NENY=10)集中在库里一处
      集中在库里一处, 脚本只给"要哪几个电类"。"""
    rcs = range(CURKWH_NENY) if rcs is None else rcs
    out = [WB_STR1, WB_FRAME0]
    out += ["*(unsigned long long*)&g_SPIMBuff['Run_TaskVessel'::STR1_Index+%d+%d*%d+%d]"
            % (ENE_FRAME_OFF, ENE_FRAME_STEP, k, ENE_FRAME_LEAD) for k in rcs]
    out += ["*(unsigned long long*)&g_CurkWh[%d*%d][0]" % (CURKWH_STRIDE, k) for k in rcs]
    out += ["*(unsigned short*)&g_CurkWh[%d*%d][8]" % (CURKWH_STRIDE, k) for k in rcs]
    return tuple(out)




# 断点观测表达式表里**头两条的位置是承重的**(`kwh_wb_exprs` 与取值的下标都按它俩排), 故立成常量。









def kwh_num(text):
    """gdb `-data-evaluate-expression` 的文本 → int; 读不到("optimized out"/None/非数字) → None。

    ⚠ **必须吃掉 gdb 的注释尾巴**(2026-09-11 实踩): 它打印的是 `3 '\\003'`、`104 'h'`、`150`,
      枚举/Bool 则是 `TRUE (170)` —— 直接 `int(t)` 在**第一种形态上必炸**(本项首跑就因此把
      "命中且读到了值"误判成"见证字节读不到", 判①记了未证)。故取第一个空白分隔的 token;
      它若不成整数(如 `TRUE`), 再退到括号里那个(`(170)`)。"""
    if text is None:
        return None
    t = str(text).strip()
    if not t:
        return None
    cands = [t.split()[0]]
    if "(" in t:
        cands.append(t.split("(")[-1].rstrip(")"))
    for c in cands:
        try:
            return int(c, 0)
        except ValueError:
            continue
    return None




def energy_mirror_criteria():
    """1-2 的**预设判据条目**。
    原文『698 读回值 = 计量芯来值 = 费率分摊和; 多帧稳定一致』拆成 11 条钥匙。③④ 各拆 a/b
    —— 不拆就会拿固件**明确判定不可用**的字节去换算/求和, 再把「前提不成立」记成
    「等式不成立」(假 FAIL), 或者反过来把「固件按设计回落」记成「取项错」。
    ⑥/⑦ 是后来加的**对照两半**: ④ 量"这一趟开跑时"的那份快照, ⑥ 量"清完零又正常跑"的,
    ⑦ 量"同一张表断电 ≥5s 再上电后"的; 三处同一把尺子, 差别只在做什么动作。"""
    return {
        "①": "计量芯来值 → g_CurkWh 逐字节无损(10 电类, 帧内每类 9 字节 与 g_CurkWh 每 13 项取一个的『总』项 同值)",
        "②": "写值同时写 CRC: 10 个「总」项的 2B CRC 全部与 Fetch_CRC(值) 配对",
        # ⚠ 这四条**逐字抄 md**: 改 md 就得同步改这儿。
        "③a": "698 读回值 == g_CurkWh 存值经该 OAD 去路换算(只比 CRC 配对的项)",
        "③b": "CRC 不配对的项被拦下(回读既不等于该项字节的换算值, 各校不过的项回读值又彼此相同)",
        "④a": "费率分摊的前提: 总项与**运行期费率数**个费率项(rate 1..费率数)的 2B CRC **全部配对**(有一个项配不上, 那一侧就没有可信值; 编译期容量 12, rate 5..12 是没人写的死区, 不计入)",
        "④b": "费率分摊和 == 总(总项非零的电类, 其运行期费率数个费率项 Σ 等于总项; **仅当 ④a 成立时这一条才有分辨力**)",
        "⑤": "多帧读回稳定一致(同一 OAD 连读 n 轮逐字节相同)",
        # ⑥/⑦ 是**同一件事的对照两半**(2026-09-23 加): 一次跑里前一半量"清零后正常跑", 后一半量
        # "同一张表断电 ≥5s 再上电后"。两半用同一把尺子(④ 那份算式), 差别只在掉电这一个动作上。
        # ⚠ 逐字抄 md: 改 md 就得同步改这儿。
        "⑥a": "645 电表清零后正常跑, 10 个电类的费率项(rate 1..运行期费率数)的 2B CRC 全部配对(干净态下分摊确实把每一项写了进去)",
        "⑥b": "645 电表清零后正常跑, 费率分摊和 == 总(与 ④b 同一把尺子, 量的是清零后的那一份快照)",
        "⑦a": "同一跑次断电 ≥5s 再上电后, 费率项 2B CRC 仍全部配对(上电时费率项被复位或从 EEPROM 恢复, 不是随机 RAM)",
        "⑦b": "同一跑次断电 ≥5s 再上电后, 费率分摊和 == 总 仍成立",
    }




# ---- 1-2 的六步: 一步一个积木, 脚本正文一行一步(顺序即步骤, 见 project/tests/_test_1_2_energy_mirror.py) ----
# 每一步的判据口径、台面预期与"为什么这么切"写在上面 1-2 段头; 下面每个函数只说自己那一步做什么。
# 读动词(首参 ser)返回数据, 判据动词返回证据记录 —— 与 4-6 段同一形状(见 4-6 段的薄清单样板)。


def _rec_bag():
    """各步共用的记账袋: `recs`(证据记录) / `why`(半途中止的原因) / `add`(记一条证据)。

    `add` 的形参与 `common.judge.rec` 一致(含 `trig`: 这一条是不是**注入**造出来的状态)。"""
    recs, why = [], []

    def add(name, ok, detail, crit=None, obs=judge.SERIAL, falsify=None, trig=None):
        recs.append(rec(name, ok, detail, crit=crit, obs=obs, falsify=falsify, trig=trig))

    return recs, why, add




def _rec_close(recs, why):
    """一步的收尾: 半途中止的原因打屏(原先由 `ctx.hold` 代打的那几行), 再把证据记录交给脚本。"""
    for w in why:
        runlog.emit("text", "      · %s" % w, channel='A')
    return recs




def unproven_records(entries, why, falsify=None):
    """半途中止时把**没做成**的条目一次记全 —— 每条 `ok=None`(没做成绝不当 FAIL)。

    与 `_rec_bag` / `_rec_close` 同住 —— 它不认表也不认子项, 哪个子项的脚本要半途中止都能用
    (10-1 保电 / 12-1 保电解除 / 12-2 液晶拉闸)。

    `entries` 由脚本给(纯数据): 每条 `(认领号, 判据文字, 观测种类)` —— 与正常路径上那几条
    **同名同号同观测**; 中止那一趟少记一条、或把某条记到别的观测名下, 这一趟的分母就跟着变样。
    `falsify` 给一个字符串(所有条目共用)或一张 `{认领号: 字符串}` 表。
    """
    recs, w2, add = _rec_bag()
    for crit, text, obs in entries:
        add("%s %s" % (crit, text), None, why, crit=crit, obs=obs,
            falsify=(falsify.get(crit) if isinstance(falsify, dict) else falsify)
            or "不做这一次时无从判 —— 本记录不作为固件证据")
    w2.append(why)
    return _rec_close(recs, w2)




def energy_mirror_intro():
    """第一步 · 开场: 本项在比什么 / g_CurkWh 长什么样 / 两边单位与进位制的差别 —— 只打印, 不判。"""
    runlog.emit("text", "\n== 1-2 电能数据 · 与计量芯保持一致 ==", channel='A')

    def say_block():
        """开场把"在比什么 / 表长什么样 / 单位与进位制"讲清楚 —— 这份 log 要能直接拿去讲。"""
        runlog.emit("text", """
【本项在比什么】
  计量芯把电能数据用串口帧送给管理芯, 管理芯原样存进 RAM 里的 g_CurkWh 这张表; 电表再用
  698 规约把表里的数报给主站。本项做三件事, 都是只读:
      ① 计量芯送来的数与存进去的数 是不是同一个(要停核才看得到送来的那一侧)
      ② 表里存的那一格 是不是"完整写过的"(看给它配的 2 字节校验码对不对)
      ③ 698 报出去的数 与 表里存的数 对不对得上(外加: 连读几轮稳不稳)

【g_CurkWh 这张表长什么样】
  10 个电类 x 13 列, 每格 10 字节:
      前 8 字节 —— 电量计数值, **小端**(低位字节在前)
      后 2 字节 —— 校验码; 算不对说明这一格没被完整写过, 固件自己就不认它
  列的含义: 第 0 列 = 总电量; 第 1..12 列 = 费率 1..12 各自分摊到的电量。
  本台表只配了 4 个费率(实测 698 整列只报 1+4 = 5 项) ⇒ 第 5..12 列没有程序会去写,
  是死区, 不参与比对。

【单位与进位制(两边不一样, 别直接摆在一起比)】
  · 表里存的: **原始计数**, 小端; 1 个单位 = 0.000001 kWh。整数, 十进制打印。
  · 698 报的: 8 字节 **大端**, 前面还有 1 字节类型标记; 1 个单位 = 0.0001 kWh。整数, 十进制打印。
  · 两者的换算由固件 Convert_EnyData(kWhData.c:215)按该 OAD 的 dot 值做 ——
      dot 就是报文里保留几位小数: dot=0 除 1000000 / 1 除 100000 / 2 除 10000 /
      3 除 1000 / 4 除 100(:230-238)。"除 100"配"保留 4 位小数", 正好把表里的 6 位小数
      砍成报文要的 4 位 ⇒ 表里 1 个单位是 698 报文中 100 个单位。
  · 本项读的 10 个 OAD 全是 dot=4 ⇒ 一律除 100。另: 固件算完只取低 5 字节(40 位),
      高 3 字节是残留、不参与 —— 所以表里那 8 字节常看着像天文数字, 那是高位垃圾, 不是电量。
  · 本台编译开关 TP_SoftVer = TP_Debug(UserCfg.h:13), 故 kWhData.c:246 那段
      `#if (TP_SoftVer == TP_Release) u64 /= C_IMP` **没有编进去**, 换算里没有脉冲常数这一项。
  · 比对一律在**整数**上做, 不折浮点; 下面为了人读才额外标 kWh 近似值。""", channel='A')

    say_block()





def energy_mirror_multiframe(ser, oads=("00000400", "00100400"), n_rounds=3, wait=3.0):
    """第二步 · ⑤ 读回: 每个 OAD 连读 `n_rounds` 轮整列(698 普通 GET) → `{oad: [每轮整列字节|None]}`。

    只读不比 —— 判定在 `energy_mirror_stable`。"""
    # ---------- ⑤ 多帧稳定(串口观测) ----------
    cols = {}
    for oad in oads:
        cols[oad] = []
        for _r in range(n_rounds):
            ud = Meter.attach(ser).exchange(encode_request('read', 0, oad), chip='管理芯', timeout=wait)['apdu']
            raw = energy_ele_raw(ud) if ud else None
            cols[oad].append(bytes(raw) if raw else None)
    return cols




def energy_mirror_stable(cols, oads=("00000400", "00100400"), n_rounds=3):
    """第三步 · ⑤ 判定: 同一 OAD 各轮整列逐字节相同 → 每个 OAD 一条证据。"""
    recs, why, add = _rec_bag()
    for oad in oads:
        rounds = cols[oad]
        miss = sum(1 for x in rounds if x is None)
        if miss:
            add("⑤ %s 多帧读回稳定(n=%d)" % (oad, n_rounds), None,
                "%d/%d 轮没读到整列元素" % (miss, n_rounds),
                crit="⑤", falsify="帧间内容抖动 ⇒ 各轮字节不等")
            continue
        same = all(x == rounds[0] for x in rounds)
        p = energy_col_parse(rounds[0])
        e = CURKWH_OAD_ROW.get(oad)
        runlog.emit("text", "   698 报回 %s(%s) 的整列 —— 共 %s 项, 每项 9 字节 = 1 字节类型标记 + 8 字节大端整数:"
              % (oad, CURKWH_ENY_NAMES[e] if e is not None else "组合有功(表里无对应行)",
                 p["count"] if p else "?"), channel='A')
        if p:
            for r, (lead, v) in enumerate(p["slots"]):
                runlog.emit("text", "      第 %d 项 %-9s 类型 0x%02X | %s  ->  整数 %-12d  (报文单位 = 0.0001 kWh, 即 %.4f kWh)"
                      % (r + 1, "(总电量)" if r == 0 else "(费率 %d)" % r, lead,
                         v.to_bytes(8, "big", signed=lead == 0x14).hex(" ").upper(), v, v / 10000.0), channel='A')
            if p["tail"]:
                runlog.emit("text", "      尾部 %s(数组声明之外的余量)" % p["tail"].hex(" ").upper(), channel='A')
        else:
            runlog.emit("text", "      (不是 `01 <项数>` 数组形态, 原文 %s)" % rounds[0].hex(" ").upper(), channel='A')
        add("⑤ %s 多帧读回稳定(n=%d)" % (oad, n_rounds), same,
            "%d 轮字节%s相同, 首轮 %s" % (n_rounds, "" if same else "不", rounds[0].hex(" ").upper()),
            crit="⑤", falsify="帧间内容抖动 ⇒ 各轮字节不等")

    return _rec_close(recs, why)




def energy_mirror_store_decode(blob):
    """第四步 · 存储侧底账的**纯解码**(不碰串口): 脚本读回的 `g_CurkWh` 原始字节 → `{(电类, 费率): 10B 格}`。

    读不成(`blob is None`)返回 `None` —— ②③④ 三步据此各自记「未做成」, 不拿空数据凑结论。"""
    slots = kwh_rows(blob) if blob else None
    if slots is None:
        runlog.emit("text", "   [白盒] AA80 直读 g_CurkWh 失败 ⇒ ②③④ 无存储侧证据", channel='A')
        return None
    tot = dict((e, slots.get((e, 0))) for e in range(CURKWH_NENY))
    runlog.emit("text", "   [白盒] 直接从管理芯 RAM 读 g_CurkWh 的 10 个「总」格(第 0 列) —— 逐次读回拼接, 不是原子快照:", channel='A')
    runlog.emit("text", "          列格式: 原始计数(小端 8B) 校验码(2B) 检查 | 折合 kWh", channel='A')
    for e in range(CURKWH_NENY):
        s = tot[e]
        ok = kwh_slot_ok(s)
        runlog.emit("text", "            %-5s 计数 %-22s 校验 %-5s %-4s | %.6f kWh"
              % (CURKWH_ENY_NAMES[e], kwh_slot_val(s) if s else "(缺)",
                 s[8:10].hex(" ").upper() if s else "--",
                 {True: "对", False: "不对", None: "?"}[ok],
                 kwh_slot_units(s) if s else 0.0), channel='A')

    return slots




def energy_mirror_crc(slots):
    """第五步 · ② 判定: 10 个「总」格的 2B 校验码与值是否配对(校验码只在写值之后写) → 一条证据。"""
    recs, why, add = _rec_bag()
    if slots is None:
        add("② 10 个总项 CRC 与值自洽", None,
            "AA80 直读整块 g_CurkWh 失败 ⇒ 无存储侧证据(不拿空数据凑结论)",
            crit="②", falsify="写值不写 CRC ⇒ 该项缓存恒无效、Get_CurkWh 回退 EEPROM")
        return _rec_close(recs, why)
    tot = dict((e, slots.get((e, 0))) for e in range(CURKWH_NENY))
    # ---------- ② 总项 CRC 自洽 ----------
    oks = [kwh_slot_ok(tot[e]) for e in range(CURKWH_NENY)]
    bad = [CURKWH_ENY_NAMES[e] for e in range(CURKWH_NENY) if oks[e] is not True]
    add("② 10 个总项 CRC 与值自洽", all(x is True for x in oks),
        "全部配对" if not bad else "不配对/形态不规: %s" % ",".join(bad),
        crit="②", falsify="写值不写 CRC ⇒ 该项缓存恒无效、Get_CurkWh 回退 EEPROM")

    return _rec_close(recs, why)




# 费率项范围定不下来时那句原因 —— ④/⑥/⑦ 三处共用一句, 不各写一份。
KWH_ALLOC_RANGE_WHY = "本次线上整列项数读不到(或各 OAD 报的费率数不一致) ⇒ 费率项范围定不下来"




def kwh_alloc_scan(slots, cols, oads):
    """费率分摊扫描 —— 在**一份存值快照**上算一遍「前提」与「等式」, 算式只这一处。

    ④(本次存值)、⑥(清零后正常跑)、⑦(断电重启后)量的是同一件事, 只是取的快照不同, 故共用这一份。
    费率项范围为什么是"本次线上整列项数减一", 见 `energy_mirror_alloc` 里那段注释。

    返回**具名字段**字典(调用方按名字取, 不按下标): `live_n`(运行期费率数; -1 = 各 OAD 报的不一致,
    None = 读不到) · `lines`(逐电类明细, 给人读) · `ok_crc`(前提: 总项与 rate 1..live_n 的 2B CRC 全配对)
    · `ok_sum`(等式: Σ费率 == 总) · `nchk`(总非零、因而参与判定的电类数)
    · `n_prem`(前提成立、因而等式有分辨力的电类数)。
    """
    tot = dict((e, slots.get((e, 0))) for e in range(CURKWH_NENY))
    live_n = None
    for oad in oads:
        _p = energy_col_parse(cols[oad][0]) if cols[oad][0] else None
        if not _p or _p["count"] < 2:
            continue
        _c = _p["count"] - 1
        live_n = _c if live_n in (None, _c) else -1      # -1 = 各 OAD 报的费率数不一致
    dead_zone = [r for r in range(max(live_n, 1) + 1, CURKWH_STRIDE)] if (live_n or 0) > 0 else []

    lines = []
    ok_crc = True
    ok_sum = True
    nchk = 0
    n_prem = 0                                  # 前提成立、因而等式有分辨力的电类数
    if live_n is not None and live_n > 0:
        for e in range(CURKWH_NENY):
            s = tot[e]
            if s is None or kwh_slot_val(s) == 0:
                continue                # 空载电类: 总分摊恒等式无分辨力, 不计入(避免 0==0 假通过)
            nchk += 1
            rates = [slots.get((e, r)) for r in range(1, live_n + 1)]
            bad_rate = [r for r in range(1, live_n + 1) if kwh_slot_ok(rates[r - 1]) is not True]
            tot_bad = kwh_slot_ok(s) is not True
            premise = (not tot_bad) and (not bad_rate)
            ok_crc = ok_crc and premise
            raw = [kwh_slot_val(x) for x in rates if x is not None]
            if premise:
                n_prem += 1
                ok_sum = ok_sum and (sum(raw) == kwh_slot_val(s))
                lines.append("%s: 总 %d  费率 1..%d 各列之和 %d  (原始计数, 1 单位 = 0.000001 kWh)"
                             % (CURKWH_ENY_NAMES[e], kwh_slot_val(s), live_n, sum(raw)))
            else:
                lines.append("%s: 总 %d; 费率 1..%d 各列计数 %s; 校验码不对的列 %s%s  (总列是 0.000001 kWh 为单位)"
                             % (CURKWH_ENY_NAMES[e], kwh_slot_val(s), live_n, raw, bad_rate or "无",
                                "; 总列校验码也不对" if tot_bad else ""))
        if dead_zone:
            lines.append("第 %s 列是死区(本台只有 %d 个费率, 第 %d 列往后固件按设计不写, 不计入): %s"
                         % ("/".join(str(x) for x in dead_zone), live_n, live_n + 1,
                            [kwh_slot_val(slots[(e, r)]) if (e, r) in slots else None
                             for e in range(CURKWH_NENY) for r in dead_zone][:8] + ["…"]))
    return {"live_n": live_n, "lines": lines, "ok_crc": ok_crc, "ok_sum": ok_sum,
            "nchk": nchk, "n_prem": n_prem}




def energy_mirror_alloc(slots, cols, oads=("00000400", "00100400")):
    """第六步 · ④a/④b 判定: 费率分摊 —— 前提(总项与 rate 1..运行期费率数 的 CRC 全配对)与等式(Σ费率 == 总)。

    范围取自本次线上整列项数减一(第 5..12 列是固件按设计不写的死区); 推导见下面 ④ 那一段。

    前提不成立时 ④b 记未证 —— 不拿无效字节凑一个和出来。"""
    recs, why, add = _rec_bag()
    if slots is None:
        add("④a 费率项 CRC 全部配对(费率分摊的前提)", None,
            "AA80 直读整块 g_CurkWh 失败 ⇒ 无存储侧证据", crit="④a",
            falsify="费率项从未被合法写过 ⇒ 该项缓存恒无效、Get_CurkWh 回退 EEPROM")
        add("④b 费率分摊和 == 总", None,
            "④a 未证 ⇒ 等式也无分辨力", crit="④b",
            falsify="费率项读污染/漏加 ⇒ 和不等于总")
        return _rec_close(recs, why)
    # ---------- ④a 前提 / ④b 等式: 费率分摊 ----------
    # **2026-09-18 拆的**, 原先是挤在一条里: `good = (not bad_rate) and (ssum == total_size)`。
    # 那样写有两处毛病, 都是**测试侧**的:
    #   (a) `bad_rate` 非空时后半截被短路掉, 却仍然拿**已知无效**的字节去求和, 再拿这个和去和一个
    #       有效值比 —— 实测两边差 17 个数量级。那个 Σ **不构成"总"的任何一侧**, 这种比较不成立。
    #   (b) 「前提不成立」与「等式不成立」被记成同一个『不满足』, 读的人分不出该去查哪一处。
    # ⇒ 前提(④a)与等式(④b)分开两条; ④a 不成立时 ④b 记 None(未证), **不拿无效数据凑一个数出来**。
    #   逐项原始值照旧打印 —— 那是人判断所需的材料, 只是不再拿它做算术。
    # **范围 = 运行期费率数, 不是编译期 C_RateNum** —— 2026-09-18 逐条对源码定的:
    #   · `g_CurkWh` 的**行步长**是编译期 `1+C_RateNum = 13`(kWhData.c:16);
    #   · 但 `Update_Rate_Energy`(:448) 只写 `Get_RateNo()` 当前费率**那一列**, 而 `Get_RateNo`
    #     的取值经 `Calculate_RateNo`(TaskRate.c:276) 被 `g_RatePara[nRateNum]` 夹在 1..费率数 内;
    #   · 698 整列读也只给 `1+Get_RatePara(3)` 个项(DLT698App.c:6957 / :7007, `VER_20Edit` 分支)
    #     —— 本台实测 5 项 ⇒ 运行期费率数 = 4。
    #   ⇒ **rate 5..12 是这台表上谁都不写的死区**, 项里是 `__no_init` 残留。把死区也算进"费率项",
    #     等于要求固件去写它按设计不写的项 —— 那是拿测试量错固件。故范围取自本次线上整列读回的
    #     项数减一; 各 OAD 报的必须一致; 读不到就记**未证**, **不许拿 12 顶上去**。
    #     死区的逐项原值照旧打印(那是材料), 只是不进等式。
    _scan = kwh_alloc_scan(slots, cols, oads)
    live_n, lines = _scan["live_n"], _scan["lines"]
    ok4a, ok4b = _scan["ok_crc"], _scan["ok_sum"]
    nchk, n_prem = _scan["nchk"], _scan["n_prem"]

    if live_n is None or live_n < 0:
        runlog.emit("text", "   ④ 明细: %s" % KWH_ALLOC_RANGE_WHY, channel='A')
        add("④a 费率项 CRC 全部配对(费率分摊的前提)", None,
            KWH_ALLOC_RANGE_WHY + " ⇒ **不拿 12 顶上去**", crit="④a",
            falsify="费率项从未被合法写过 ⇒ 该项缓存恒无效、Get_CurkWh 回退 EEPROM")
        add("④b 费率分摊和 == 总", None,
            "④a 未证 ⇒ 等式也无分辨力", crit="④b",
            falsify="费率项读污染/漏加 ⇒ 和不等于总")
    elif nchk == 0:
        add("④a 费率项 CRC 全部配对(费率分摊的前提)", None,
            "10 个总项全为 0 ⇒ 本台面这条无分辨力(0==0 不算证据); 运行期费率数 = %d" % live_n,
            crit="④a", falsify="费率项从未被合法写过 ⇒ 该项缓存恒无效、Get_CurkWh 回退 EEPROM")
        add("④b 费率分摊和 == 总", None,
            "本台面 ④a 无分辨力 ⇒ 等式也无分辨力", crit="④b",
            falsify="费率项读污染/漏加 ⇒ 和不等于总")
    else:
        runlog.emit("text", "   ④ 明细 —— 费率分摊: 每个电类的「总」列 是否等于 费率 1..%d 各列之和" % live_n, channel='A')
        runlog.emit("text", "      两侧都是原始计数(1 单位 = 0.000001 kWh), 同一把尺子; 各列要先能过校验码才拿来相加", channel='A')
        for _l in lines:
            runlog.emit("text", "        " + _l, channel='A')
        add("④a 费率项 CRC 全部配对(费率分摊的前提)", ok4a,
            ("总项与 rate 1..%d(= 运行期费率数)的 2B CRC 全部配对" % live_n)
            + ("" if ok4a else " —— 明细: " + " | ".join(lines)),
            crit="④a", falsify="费率项从未被合法写过 ⇒ 该项缓存恒无效、Get_CurkWh 回退 EEPROM")
        if n_prem == 0:
            add("④b 费率分摊和 == 总", None,
                "④a 不满足 ⇒ rate 1..%d 里没有可信值, 求和式两侧不可比(不拿无效字节凑一个和出来)"
                % live_n, crit="④b", falsify="费率项读污染/漏加 ⇒ 和不等于总")
        else:
            add("④b 费率分摊和 == 总", ok4b,
                "前提成立的电类 %d 个: %s" % (n_prem, " | ".join(lines)),
                crit="④b", falsify="费率项读污染/漏加 ⇒ 和不等于总")

    return _rec_close(recs, why)




def energy_mirror_compare(slots, cols, oads=("00000400", "00100400")):
    """第七步 · ③a/③b 判定: 698 整列逐项 vs 存值 —— CRC 配对的项比数值, 不配对的项看有没有被拦下。"""
    recs, why, add = _rec_bag()
    if slots is None:
        add("③a 698 读回值 == g_CurkWh 存值经该 OAD 去路换算(只比 CRC 配对的项)", None,
            "AA80 直读整块 g_CurkWh 失败 ⇒ 无存储侧证据", crit="③a",
            falsify="回读路径取错项/错电类/定标不符 ⇒ 与换算后的存值不等")
        add("③b CRC 不配对的项被拦下(回读既不等于该项字节的换算值, 各校不过的项回读值又彼此相同)", None,
            "AA80 直读整块 g_CurkWh 失败 ⇒ 无存储侧证据", crit="③b",
            falsify="校不过的项字节被原样放行 ⇒ 回读等于该项字节的换算值")
        return _rec_close(recs, why)
    # ---------- ③a/③b 698 读回 vs 存储 ----------
    # 拆 a/b 的理由与 ④ 同源(2026-09-18 改): 项有两种命, 不该用同一把尺子量 ——
    #   · CRC **配对** ⇒ 固件 `Get_CurkWh` 认它 ⇒ 该比的是"回读 == 该 OAD 去路换算(存值)"。
    #   · CRC **不配对** ⇒ 固件在 `Check_CRC` 那一步就不认它, 走 EEPROM/0 回落。这时拿项里那串字节
    #     去换算再跟回读比, 等于**把一个固件明确判定不可用的数当成期望值** —— 固件回落得越对, 反而
    #     越判"不满足"。旧写法就是这么报的假 FAIL(2026-09-18 那次:n 不等全落在 CRC 校不过的项上)。
    #     校不过的项该比的是**固件有没有把它拦下**: 回读值既不能等于该项字节的换算值(没放行), 且各校不过的项
    #     回读值应彼此相同(回落口径给的是一个值, 不是逐项各异的)。两条合起来才有分辨力。
    # 组合列(eny=0)在 g_CurkWh 里没有对应行(固件按组合方式现算), 故只对 g_CurkWh 有行的电类逐项比。
    n_ok3a, n_bad3a, det3a = 0, 0, []
    n_ok3b, n_bad3b, det3b = 0, 0, []
    bad3b_vals = []                              # CRC 校不过的项各自的 698 回读值
    n_nocv = 0                                   # 落在换算登记表外的 OAD ⇒ 拒算, 记未证
    runlog.emit("text", "   ③ 逐项对拍 —— 表里存的数 与 698 报出去的数", channel='A')
    runlog.emit("text", "      存侧的数先按该 OAD 的 dot 换算(本项 10 个 OAD 全是 dot=4 ⇒ 除 100), 再与 698 报回的整数比。", channel='A')
    runlog.emit("text", "      比之前先看存侧的校验码: 对不上就说明这一格没被完整写过, 固件自己不认它 —— 那种格", channel='A')
    runlog.emit("text", "      不参与比, 只看它有没有被固件拦下来(回读既不该等于它的换算值, 各坏格回读也不该各报各的)。", channel='A')
    n = 0                                        # 对拍序号, 跨 OAD 连续编, 方便按号点数
    for oad in oads:
        e = CURKWH_OAD_ROW.get(oad)              # 显式表, 不用 byte1>>4 推(谐波族会撞车, 见常量说明)
        if e is None:
            runlog.emit("text", "      %s: 这是组合电量, 表里没有对应行(固件按组合方式现算), 不参与对拍" % oad, channel='A')
            continue                             # 组合类等无 g_CurkWh 行的 OAD: 无可对拍对象
        p = energy_col_parse(cols[oad][0]) if cols[oad][0] else None
        if not p:
            runlog.emit("text", "      %s: 这次没读到整列, 不参与对拍" % oad, channel='A')
            continue
        for r, (_lead, val) in enumerate(p["slots"]):
            s = slots.get((e, r))
            if s is None:
                continue
            exp = kwh_to_698val(kwh_slot_val(s), oad)
            if exp is None:
                n_nocv += 1
                runlog.emit("text", "      %s 第 %d 项: 该 OAD 没登记换算参数 ⇒ 拒算, 不猜" % (oad, r + 1), channel='A')
                continue
            n += 1
            raw = kwh_slot_val(s)
            ok = kwh_slot_ok(s)
            head = "%s · 第 %d 项(%s)" % (CURKWH_ENY_NAMES[e], r + 1,
                                        "总电量" if r == 0 else "费率 %d" % r)
            if ok is True:
                if val == exp:
                    n_ok3a += 1
                else:
                    n_bad3a += 1
                    if len(det3a) < 6:
                        det3a.append("%s 第 %d 项: 698 报 %d, 存侧换算后应是 %d(存侧计数 %d)"
                                     % (CURKWH_ENY_NAMES[e], r + 1, val, exp, raw))
                runlog.emit("text", "      [%d] %s" % (n, head), channel='A')
                runlog.emit("text", "          存侧: 表里第 %d 行第 %d 列, 10 字节 %s | %s"
                      % (e, r, s[0:8].hex(" ").upper(), s[8:10].hex(" ").upper()), channel='A')
                runlog.emit("text", "                按小端读成整数     = %d   (原始计数; 高 3 字节固件不参与, 看着大也别当电量)"
                      % raw, channel='A')
                runlog.emit("text", "                固件只取低 5 字节   = %d   = %.6f kWh   (原始计数 1 单位 = 0.000001 kWh)"
                      % (raw & KWH_VAL_MASK5, (raw & KWH_VAL_MASK5) / 1000000.0), channel='A')
                runlog.emit("text", "                该 OAD dot=4, 除 100 = %d   <- 这才是 698 该报的数" % exp, channel='A')
                runlog.emit("text", "                校验码: 手算 %s, 格子里 %s  ⇒ 对得上, 这一格是完整写过的"
                      % (kwh_crc2(s[0:8]).hex(" ").upper(), s[8:10].hex(" ").upper()), channel='A')
                runlog.emit("text", "          读侧: 698 第 %d 项 9 字节 %s | %s   (1 字节类型标记 + 8 字节大端)"
                      % (r + 1, "%02X" % _lead, val.to_bytes(8, "big", signed=_lead == 0x14).hex(" ").upper()), channel='A')
                runlog.emit("text", "                按大端读成整数     = %d   (报文的数, 1 单位 = 0.0001 kWh = %.4f kWh)"
                      % (val, val / 10000.0), channel='A')
                runlog.emit("text", "          比:   %d  %s  %d   ⇒ %s"
                      % (exp, "==" if val == exp else "!=", val, "相等" if val == exp else "不相等"), channel='A')
            else:
                bad3b_vals.append(val)
                if val != exp:
                    n_ok3b += 1
                else:
                    n_bad3b += 1
                    if len(det3b) < 6:
                        det3b.append("%s 第 %d 项: 698 报 %d, 存侧计数 %d(校验码坏, 却原样放出去了)"
                                     % (CURKWH_ENY_NAMES[e], r + 1, val, raw))
                runlog.emit("text", "      [%d] %s" % (n, head), channel='A')
                runlog.emit("text", "          存侧: 10 字节 %s | %s —— 校验码手算应是 %s, 对不上"
                      % (s[0:8].hex(" ").upper(), s[8:10].hex(" ").upper(),
                         kwh_crc2(s[0:8]).hex(" ").upper()), channel='A')
                runlog.emit("text", "                ⇒ 这一格固件不认(回落成 0 或 EEPROM 里的值), 不拿它的计数 %d 当期望值"
                      % raw, channel='A')
                runlog.emit("text", "          读侧: 698 第 %d 项 = %d" % (r + 1, val), channel='A')
                runlog.emit("text", "          看有没有被拦下: 回读 %d  %s  该格计数换算后本应是 %d  ⇒ %s"
                      % (val, "!=" if val != exp else "==", exp,
                         "拦下了(没把它放出去)" if val != exp else "没拦住(原样放出去了)"), channel='A')
    if n_ok3a + n_bad3a == 0:
        add("③a 698 读回值 == g_CurkWh 存值经该 OAD 去路换算(只比 CRC 配对的项)", None,
            "本次没有 CRC 配对的项可对拍(或 %d 个项落在换算登记表外) ⇒ 无分辨力" % n_nocv,
            crit="③a", falsify="回读路径取错项/错电类/定标不符 ⇒ 与换算后的存值不等")
    else:
        add("③a 698 读回值 == g_CurkWh 存值经该 OAD 去路换算(只比 CRC 配对的项)",
            n_bad3a == 0,
            "对拍 %d 项, 等 %d 不等 %d%s" % (
                n_ok3a + n_bad3a, n_ok3a, n_bad3a,
                "" if n_bad3a == 0 else "; 不等: " + "; ".join(det3a)),
            crit="③a", falsify="回读路径取错项/错电类/定标不符 ⇒ 与换算后的存值不等")
    _fb_same = len(set(bad3b_vals)) <= 1         # 回落口径给一个值 ⇒ 各校不过的项回读应彼此相同
    if not bad3b_vals:
        add("③b CRC 不配对的项被拦下(回读既不等于该项字节的换算值, 各校不过的项回读值又彼此相同)", None,
            "本次没有 CRC 不配对的项 ⇒ 这一条没有分辨力", crit="③b",
            falsify="校不过的项字节被原样放行 ⇒ 回读等于该项字节的换算值")
    else:
        add("③b CRC 不配对的项被拦下(回读既不等于该项字节的换算值, 各校不过的项回读值又彼此相同)",
            n_bad3b == 0 and _fb_same,
            "CRC 校不过的项 %d 个, 拦下 %d 个, 回读值集合 %s%s" % (
                len(bad3b_vals), n_ok3b, sorted(set(bad3b_vals)),
                "" if n_bad3b == 0 else "; 放行: " + "; ".join(det3b)),
            crit="③b", falsify="校不过的项字节被原样放行 ⇒ 回读等于该项字节的换算值")

    return _rec_close(recs, why)




def energy_mirror_fore(ser, trig=None, bp=None, wb_vars=None):
    """第八步 · ① 判定(**只有断点观测给得出**): 停 `kWhData.c:448`(`Update_Rate_Energy` 入口)一次,
    同时读**来值**(缓冲里那帧每类 8 字节)与**存值**(g_CurkWh 每 13 项取一的「总」), 逐电类比。

    AA80 读到的只是**存值**, 拿它当"来值"是假证据 —— 没会话时这条记 `ok=None`(没做成)。"""
    recs, why, add = _rec_bag()
    # ---------- ① 来值 → 存值(断点观测) ----------
    if bp is None:
        add("① 计量芯来值 → g_CurkWh 逐字节无损", None,
            "本次无断点会话 ⇒ 拿不到**来值**(AA80 读到的只是存值; 停核那次才有帧侧)",
            crit="①", obs=judge.DEBUG, falsify="换算/截断/错位 ⇒ 帧内字节与存储字节不等")
        return _rec_close(recs, why)

    exprs = tuple(wb_vars) if wb_vars else kwh_wb_vars()
    # 触发放后台线程(要等串口/等命中), 主线程等断点 —— 见 swdbg.breakpoint.with_trigger 的死锁说明。
    # 这一次**没有可发的触发帧**(断[B] 随计量帧到点自然命中) ⇒ `fn` 只是占位, 命中靠等。
    r = trig(bp, lambda: None, timeout=90.0, _vars=exprs)
    hit, vals = report_trigger("断[B] kWhData.c:448 Update_Rate_Energy 入口", r)
    if hit is None or not vals:
        why.append("断[B] 未命中或读不到量 ⇒ 判①无证据%s" % (
            "(触发线程仍在跑)" if r.get("trigger_alive") else ""))
        add("① 计量芯来值 → g_CurkWh 逐字节无损", None, why[-1],
            crit="①", obs=judge.DEBUG, falsify="换算/截断/错位 ⇒ 帧内字节与存储字节不等")
        return _rec_close(recs, why)
    str1 = kwh_num(vals.get(WB_STR1))
    f0 = kwh_num(vals.get(WB_FRAME0))
    # 帧侧 8B 是 698 线上的**大端**; gdb 按本机小端把它读成 u64 ⇒ 这里换回来再比,
    # 于是"来值"与"存值"是**同一个整数**(不是同一个字节序)。反谐波 150 就是靠这一手对上的。
    frame = {}
    for k in range(CURKWH_NENY):
        frame[k] = kwh_bswap64(kwh_num(vals.get(exprs[2 + k])))
    stored = {}
    for k in range(CURKWH_NENY):
        stored[k] = kwh_num(vals.get(exprs[2 + CURKWH_NENY + k]))
    if str1 is None or f0 != WB_FRAME0_OK:
        why.append("断[B] 命中但见证字节不对(g_SPIMBuff[STR1_Index]=%s, 期望 0x%02X; STR1_Index=%s) "
                   "⇒ 缓冲里没有有效 698 帧, 拿到的『来值』不可信" % (f0, WB_FRAME0_OK, str1))
        add("① 计量芯来值 → g_CurkWh 逐字节无损", None, why[-1],
            crit="①", obs=judge.DEBUG, falsify="换算/截断/错位 ⇒ 帧内字节与存储字节不等")
        return _rec_close(recs, why)
    runlog.emit("text", "   断[B] 停在 %s (STR1_Index=%d, 帧首字节=0x%02X, 断点号=%s)" % (
        hit.where(), str1, f0, hit.bkptno), channel='A')
    runlog.emit("text", "      这一停同时看到两侧: 计量芯刚送来的帧里那 8 字节(大端) 与 表里存的那 8 字节(小端)。", channel='A')
    runlog.emit("text", "      下面是同 10 个电类挨个比 —— 字节序已各自换回同一整数, 比的是数, 不是字节排列。", channel='A')
    for k in range(CURKWH_NENY):
        mark = "同" if frame[k] == stored[k] else "不同  <== 看这里"
        runlog.emit("text", "        %-5s  帧内(帧头后 %d 字节起, 第 %d 类) = %-22d  "
              "表里(g_CurkWh 第 %d 组) = %-22d  %s"
              % (CURKWH_ENY_NAMES[k], ENE_FRAME_OFF, k, frame[k], k, stored[k], mark), channel='A')
    diff = [k for k in range(CURKWH_NENY) if frame[k] != stored[k]]
    # 分辨力: 非零的项才是真证据(0==0 任何偏移都成立, 不算) —— 本台面上常只有 1 个非零电类,
    # 如实写出来, 免得把"10 处全同"读成 10 份独立证据。
    nz = [CURKWH_ENY_NAMES[k] for k in range(CURKWH_NENY) if frame[k]]
    add("① 计量芯来值 → g_CurkWh 逐字节无损", not diff,
        "10 电类帧内(每类 9 字节: 帧头后 %d 字节起算, 再 +%d 跳过类型码; 大端→本机, "
        "STR1_Index=%d)与存侧 g_CurkWh 每 %d 项取一的『总』同值%s; 其中非零(有分辨力)的电类: %s" % (
            ENE_FRAME_OFF, ENE_FRAME_LEAD, str1, CURKWH_STRIDE,
            "全同" if not diff else "不同: " + str(
                [(CURKWH_ENY_NAMES[k], frame[k], stored[k]) for k in diff][:6]),
            ",".join(nz) if nz else "无(全 0 ⇒ 本条本次只有弱分辨力)"),
        crit="①", obs=judge.DEBUG, falsify="换算/截断/错位 ⇒ 帧内字节与存储字节不等")
    return _rec_close(recs, why)




def _kwh_diff(x, y):
    """两张 g_CurkWh 快照逐格比 → `(变了的格数, 变了的总列行名, 举例文字)`。

    `x`/`y` 是 `{(电类, 列): 10B}`; 缺格按 `None` 比。"""
    def cell(s):
        """一格打成"值字节 | 校验字节"的样子(给人读); 缺格写"(缺)"。"""
        return "%s | %s" % (s[0:8].hex(" ").upper(), s[8:10].hex(" ").upper()) if s else "(缺)"

    chg, tot_chg, ex = 0, [], []
    for e in range(CURKWH_NENY):
        for r in range(CURKWH_STRIDE):
            a, b = x.get((e, r)), y.get((e, r))
            if a == b:
                continue
            chg += 1
            if r == 0:
                tot_chg.append(CURKWH_ENY_NAMES[e])
            if len(ex) < 4:
                ex.append("%s 第 %d 列 %s → %s" % (CURKWH_ENY_NAMES[e], r, cell(a), cell(b)))
    return chg, tot_chg, ex




def energy_mirror_cleared_evidence(pre, imm, a_slots, cols, oads=("00000400", "00100400")):
    """第九步 · ⑥a/⑥b 判定: **645 电表清零后正常跑**(A 半) —— 分摊在干净态上成不成立。

    与 ④ 同一把尺子(同一份 `kwh_alloc_scan`), 换的只是快照: ④ 量"现在", 这里量"清完零、又跑过几轮之后"。
    两半(A/B)成对 —— **A 满足而 B(`energy_mirror_restart_evidence`)不满足 = 掉电这一个动作就是因**。

    `pre` / `imm` 是**旁证**(`crit=None`, 只进日志): 清前那一份、以及清完**当场**那一份。后者不作判据
    —— 它落在"清零刚写完"与"计量帧第一次覆盖"之间, 是个赛跑窗口, 拿它判会时红时绿。
    """
    recs, why, add = _rec_bag()
    _FALS = "分摊路径在干净态就不成立(费率项没被写进去 / 总项没被计量芯覆盖)"
    _NO = "AA80 直读整块 g_CurkWh 失败 ⇒ 无存储侧证据(不拿空数据凑结论)"
    if a_slots is None or pre is None or imm is None:
        add("⑥a 清零后正常跑: 费率项 CRC 全部配对", None, _NO, crit="⑥a", falsify=_FALS)
        add("⑥b 清零后正常跑: 费率分摊和 == 总", None, "⑥a 未证 ⇒ 等式也无分辨力", crit="⑥b", falsify=_FALS)
        return _rec_close(recs, why)

    n1, _t1, ex1 = _kwh_diff(pre, imm)
    n2, _t2, ex2 = _kwh_diff(imm, a_slots)
    _nz = sum(1 for e in range(CURKWH_NENY) for r in range(CURKWH_STRIDE)
              if kwh_slot_val(imm.get((e, r))) not in (None, 0))
    add("旁证 · 清零前后 g_CurkWh 逐格对照(不作判据)", None,
        "清前 → 清完当场: 130 格里 %d 格变了%s; 清完当场还有值的格 = %d 个; "
        "清完当场 → 跑过几轮: %d 格变了(总列变了的电类: %s)%s"
        % (n1, "" if not ex1 else "(如 " + "; ".join(ex1) + ")", _nz, n2,
           ",".join(_t2) if _t2 else "无", "" if not ex2 else "(如 " + "; ".join(ex2) + ")"),
        crit=None)

    _s = kwh_alloc_scan(a_slots, cols, oads)
    live_n = _s["live_n"]
    runlog.emit("text", "   ⑥ 明细 —— 清零后正常跑(A 半): 与 ④ 同一把尺子(费率项可不可信 / Σ费率 是否等于 总)", channel='A')
    for _l in _s["lines"]:
        runlog.emit("text", "        " + _l, channel='A')
    if live_n is None or live_n < 0:
        add("⑥a 清零后正常跑: 费率项 CRC 全部配对", None,
            KWH_ALLOC_RANGE_WHY + " ⇒ **不拿 12 顶上去**", crit="⑥a", falsify=_FALS)
        add("⑥b 清零后正常跑: 费率分摊和 == 总", None, "⑥a 未证 ⇒ 等式也无分辨力",
            crit="⑥b", falsify=_FALS)
    elif _s["nchk"] == 0:
        add("⑥a 清零后正常跑: 费率项 CRC 全部配对", None,
            "清零后 10 个总项又全为 0 ⇒ 本台面这条无分辨力(0==0 不算证据)", crit="⑥a", falsify=_FALS)
        add("⑥b 清零后正常跑: 费率分摊和 == 总", None, "本台面 ⑥a 无分辨力 ⇒ 等式也无分辨力",
            crit="⑥b", falsify=_FALS)
    else:
        add("⑥a 清零后正常跑: 费率项 CRC 全部配对", _s["ok_crc"],
            "总项与 rate 1..%d(= 运行期费率数)的 2B CRC %s" % (
                live_n, "全部配对" if _s["ok_crc"] else "有配对不上的 —— 明细: " + " | ".join(_s["lines"])),
            crit="⑥a", falsify=_FALS)
        if _s["n_prem"] == 0:
            add("⑥b 清零后正常跑: 费率分摊和 == 总", None,
                "⑥a 不满足 ⇒ rate 1..%d 里没有可信值, 求和式两侧不可比" % live_n, crit="⑥b", falsify=_FALS)
        else:
            add("⑥b 清零后正常跑: 费率分摊和 == 总", _s["ok_sum"],
                "前提成立的电类 %d 个: %s" % (_s["n_prem"], " | ".join(_s["lines"])),
                crit="⑥b", falsify=_FALS)

    return _rec_close(recs, why)




def energy_mirror_restart_evidence(a_slots, b_slots, cols, oads=("00000400", "00100400")):
    """第十步 · ⑦a/⑦b 判定: **同一跑次断电 ≥5s 再上电后**(B 半) —— 同一把尺子, 换 B 态快照。

    额外把 A/B 两态**逐格对照**打进证据(旁证): 变了的那些格就是"上电时既没被复位、也没从 EEPROM
    恢复"的格。`b_slots is None` = 没等到表回来(或没读成) ⇒ 两条记未证, 不冒充"重启过"。
    """
    recs, why, add = _rec_bag()
    _FALS = "上电时费率项既不被复位也不从 EEPROM 恢复 ⇒ 拿到 __no_init 的随机值, 分摊再把它 += Δ 后盖章"
    if b_slots is None or cols is None:
        _w = "断电后 B 态没有存储侧证据(没等到『表消失又回来』, 或那一读失败)"
        add("⑦a 断电重启后: 费率项 CRC 全部配对", None, _w, crit="⑦a", falsify=_FALS)
        add("⑦b 断电重启后: 费率分摊和 == 总", None, "⑦a 未证 ⇒ 等式也无分辨力", crit="⑦b", falsify=_FALS)
        return _rec_close(recs, why)

    if a_slots is None:
        add("旁证 · 断电前后 g_CurkWh 逐格对照(不作判据)", None,
            "A 半没读成 ⇒ 无对照基线", crit=None)
    else:
        n, t, ex = _kwh_diff(a_slots, b_slots)
        add("旁证 · 断电前后 g_CurkWh 逐格对照(不作判据)", None,
            "A → B: 130 格里 %d 格变了(其中总列变了的电类: %s)%s"
            % (n, ",".join(t) if t else "无", "(如 " + "; ".join(ex) + ")" if ex else ""),
            crit=None)

    _s = kwh_alloc_scan(b_slots, cols, oads)
    live_n = _s["live_n"]
    runlog.emit("text", "   ⑦ 明细 —— 断电重启后(B 半): 与 ④/⑥ 同一把尺子", channel='A')
    for _l in _s["lines"]:
        runlog.emit("text", "        " + _l, channel='A')
    if live_n is None or live_n < 0:
        add("⑦a 断电重启后: 费率项 CRC 全部配对", None,
            KWH_ALLOC_RANGE_WHY + " ⇒ **不拿 12 顶上去**", crit="⑦a", falsify=_FALS)
        add("⑦b 断电重启后: 费率分摊和 == 总", None, "⑦a 未证 ⇒ 等式也无分辨力",
            crit="⑦b", falsify=_FALS)
    elif _s["nchk"] == 0:
        add("⑦a 断电重启后: 费率项 CRC 全部配对", None,
            "重启后 10 个总项全为 0 ⇒ 本台面这条无分辨力(0==0 不算证据)", crit="⑦a", falsify=_FALS)
        add("⑦b 断电重启后: 费率分摊和 == 总", None, "本台面 ⑦a 无分辨力 ⇒ 等式也无分辨力",
            crit="⑦b", falsify=_FALS)
    else:
        add("⑦a 断电重启后: 费率项 CRC 全部配对", _s["ok_crc"],
            "总项与 rate 1..%d(= 运行期费率数)的 2B CRC %s" % (
                live_n, "全部配对" if _s["ok_crc"] else "有配对不上的 —— 明细: " + " | ".join(_s["lines"])),
            crit="⑦a", falsify=_FALS)
        if _s["n_prem"] == 0:
            add("⑦b 断电重启后: 费率分摊和 == 总", None,
                "⑦a 不满足 ⇒ rate 1..%d 里没有可信值, 求和式两侧不可比" % live_n, crit="⑦b", falsify=_FALS)
        else:
            add("⑦b 断电重启后: 费率分摊和 == 总", _s["ok_sum"],
                "前提成立的电类 %d 个: %s" % (_s["n_prem"], " | ".join(_s["lines"])),
                crit="⑦b", falsify=_FALS)

    return _rec_close(recs, why)
