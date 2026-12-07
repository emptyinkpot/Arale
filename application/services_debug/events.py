# -*- coding: utf-8 -*-
"""events —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog
from common.gdbvalue import gb1
from common.gdbvalue import gdb_bytes
from common.gdbvalue import gdb_ints
from common.gdbvalue import gdb_sym
from swdbg import breakpoint
from application import operations as app_ops, meter as app_clocks
from application import objects as _objects698


# 本模块使用的混测布局、样例、等待参数；从旧工程画像迁入，数值保留。
TAB_MASK = (0x0200, 0x0400, 0x0800, 0x0E00)

EVT_C_EVEFLT = 3

EVT_C_EVDLY = 4

EVT_TMR_JUMP = 56

EVT_HOLD_TICKS = 80

EVT_HOLD_BUDGET = 1500.0

EVT_HOLD_WATCH = 0.5

EVT_LAND_TICKS = 3

EVT_REC_NUM_OVERLOAD = 10

EVT_REC_NUM_REVPOWER = 0

EVT_MEAS_LOOP_BASE = 21

OVL_EV_IDX = EVT_MEAS_LOOP_BASE

OVL_MASK_A = 0x0200

OVL_INJ_ON = (("g_PowP[0]", "g_EventSet.OverLoadPlower + 1"),
              ("g_SFlag", "g_SFlag & ~0x%04X" % OVL_MASK_A))

OVL_INJ_OFF = (("g_PowP[0]", "0"),)

OVL_INJ_ON_FAST = OVL_INJ_ON + (("g_EventSta[%d]" % OVL_EV_IDX, "FALSE"),
                                ("g_EventTmr[%d]" % OVL_EV_IDX, str(EVT_TMR_JUMP)),)

OVL_INJ_OFF_FAST = OVL_INJ_OFF + (("g_EventSta[%d]" % OVL_EV_IDX, "TRUE"),
                                  ("g_EventTmr[%d]" % OVL_EV_IDX, str(EVT_TMR_JUMP)),)

OVL_INJ_HEAL = (("g_EventSta[%d]" % OVL_EV_IDX, "TRUE"),
                ("g_EventTmr[%d]" % OVL_EV_IDX, str(EVT_TMR_JUMP)))

RVP_EV_IDX = 24

RVP_MASK_T = TAB_MASK[3]

RVP_QUAD_T = 0x01 << 3

RVP_POW_T = 3

RVP_INJ_ON = (("g_PowP[%d]" % RVP_POW_T, "g_EventSet.RevPowerPlower + 1"),
              ("g_SFlag", "g_SFlag & ~0x%04X" % RVP_MASK_T),
              ("g_PowQuad", "g_PowQuad | 0x%02X" % RVP_QUAD_T))

RVP_INJ_NOQUAD = (("g_PowP[%d]" % RVP_POW_T, "g_EventSet.RevPowerPlower + 1"),
                  ("g_SFlag", "g_SFlag & ~0x%04X" % RVP_MASK_T),
                  ("g_PowQuad", "g_PowQuad & ~0x%02X" % RVP_QUAD_T))

RVP_INJ_OFF = (("g_PowP[%d]" % RVP_POW_T, "0"),)

RVP_INJ_ON_FAST = RVP_INJ_ON + (("g_EventTmr[%d]" % RVP_EV_IDX, str(EVT_TMR_JUMP)),)

RVP_INJ_ON_NOQUAD_FAST = RVP_INJ_NOQUAD + (("g_EventTmr[%d]" % RVP_EV_IDX, str(EVT_TMR_JUMP)),)

RVP_INJ_OFF_FAST = RVP_INJ_OFF + (("g_EventTmr[%d]" % RVP_EV_IDX, str(EVT_TMR_JUMP)),)

RVP_INJ_HEAL = (("g_EventSta[%d]" % RVP_EV_IDX, "TRUE"),
                ("g_EventTmr[%d]" % RVP_EV_IDX, str(EVT_TMR_JUMP)))

OVL_SPEC = {
    "code": 8,
    "name": "过载",
    "idx": OVL_EV_IDX,
    "idx_txt": "A 相过载(21)",
    # `:2021` 停在调用点时读到的 `i` 是循环计数器 ⇒ 判据比的是 `loop_base + i`, 不是 `i` 本身
    "loop_base": EVT_MEAS_LOOP_BASE,
    "dly_field": "g_EventSet.OverLoadDelay",
    # `:1883 if (limit != 0)` 那一判定用的参数 —— 读回 0 说明该支整段不启用(见驱动的 `_branch_off`)
    "limit_field": "g_EventSet.OverLoadPlower",
    "inj_on": OVL_INJ_ON, "inj_off": OVL_INJ_OFF,
    "inj_on_fast": OVL_INJ_ON_FAST, "inj_off_fast": OVL_INJ_OFF_FAST,
    "inj_heal": OVL_INJ_HEAL,
    "on_txt": "g_PowP[0]=OverLoadPlower+1 且清掉 g_SFlag 的 A 相位",
    "off_txt": "g_PowP[0]=0",
    "snapshot": True,
    "rec_quota": EVT_REC_NUM_OVERLOAD,
    "rec_quota_txt": "NUM_OverLoad(RecdData.h:153)",
    "neg_legs": (
        {"crit": "⑥", "txt": "稳态(PowP 恒 0、相启动判定常闭)", "inj": None, "win": "sample_gap",
         "falsify": "稳态下 `g_EventSta[idx] == state[i]` 本应恒成立(:2004 每拍把去抖计时清零、"
                    "永不累到 delay), 故调用点整个窗口一次都不该被走到 —— 走到就说明 `state[i]` "
                    "被 :1993-1996 那段移位寄存器锁在 TRUE 上(`:1985` 只要 `state[i]==TRUE` 就置位, "
                    "`:1993` 只要低三位满就置 `state[i]=TRUE`, 两者自锁, 一旦满就再不衰减)"},
    ),
}

RVP_SPEC = {
    "code": 7,
    "name": "功率反向",
    "idx": RVP_EV_IDX,
    "idx_txt": "总有功功率反向(24)",
    "loop_base": EVT_MEAS_LOOP_BASE,     # 同上 —— 24 在这一趟里对应 `i=3`
    "dly_field": "g_EventSet.RevPowerDelay",
    "limit_field": "g_EventSet.RevPowerPlower",
    "inj_on": RVP_INJ_ON, "inj_off": RVP_INJ_OFF,
    "inj_on_fast": RVP_INJ_ON_FAST, "inj_off_fast": RVP_INJ_OFF_FAST,
    "inj_heal": RVP_INJ_HEAL,
    "on_txt": "g_PowP[3]=RevPowerPlower+1 且清掉 g_SFlag 的总相位判定、置 g_PowQuad 的 bit3",
    "off_txt": "g_PowP[3]=0",
    # 9-2 的 ④ 就是**它独有**的那条: 判定是 `(g_PowP[3] > limit) && (g_PowQuad & 0x08)`,
    # 前半满足、后半不满足 ⇒ 一行都不该落。与 ①(两半都满足 ⇒ 落)合起来才钉得住那个 `&&`。
    "snapshot": False,
    # ⚠ **本台这一格是 0** ⇒ `Recd_OverLoad` 存不进也读不出(见 `EVT_REC_NUM_REVPOWER` 那段)。
    #   判据 ①②③ 与 ④ 里"落不落库"那一半因此**本台证不了** —— 不是固件判据算错, 是这个口没容量。
    "rec_quota": EVT_REC_NUM_REVPOWER,
    "rec_quota_txt": "NUM_RevPower(RecdData.h:154)",
    "neg_legs": (
        {"crit": "⑥", "txt": "稳态(PowP 恒 0、两个判定都闭)", "inj": None, "win": "sample_gap",
         "falsify": "判据不成立也走到调用点 ⇒ 去抖/移位那段逻辑不对(如 :2004 不复位 Tmr) "
                    "⇒ 每个 delay 秒会乱落一条"},
        {"crit": "④", "txt": "过门槛**但** g_PowQuad 的 bit3 为 0(反向标志位不成立)",
         "inj": RVP_INJ_ON_NOQUAD_FAST, "win": "jump_timeout",
         "falsify": "固件把 `&& (g_PowQuad & (0x01<<3))` 那一半漏掉(或写成 `||`)"
                    "⇒ 只凭功率过门槛就落库"},
    ),
}

from application.meter import Meter

import time

from common import judge
from application.services_debug.commands import _rec_none_reason, clock_add, rcsd
from common.judge import rec
from application.services_debug.event_rows import (
    EVENT_RECORD_COLUMNS, event_row3, lp_in_window, read_event_ud, resolve_event_baseline, rows_by_seq
)



# ==================== 5-2『事件记录·过载』判据与证据(2026-09-17 建) ====================

#   发生/恢复两笔 + 去抖秒数 + 时标 + 电量快照正确。
#
# ---- 判据链(源码 Application\TaskMetering.c; 行号逐条核过 `info line`, 命中地址一并记下) ----
#   :591-607 秒心跳 Run_TaskMetering(MSG_SecStep) → 依次 Cmp_CompFlag / **Chk_OverLoad** / Chk_LostPower …
#   :1869 Chk_OverLoad()
#   :1877-1880 state[0..8] 每拍先清零
#   :1882 limit = g_EventSet.OverLoadPlower   ← **注入停靠点 @0x24822**(功率触发下限)
#   :1883 if (limit != 0)                     功能启用判定(本台 ≠ 0)
#   :1887 if ((g_SFlag & TAB_Mask[i]) != TAB_Mask[i])     **相启动判定**
#   :1889 if (g_PowP[i] > limit)              state[0+i] = TRUE(A/B/C 相过载)
#   :1898-1944 反向有功那一路: 另需 (g_PowQuad & (0x01<<i)), 本台 g_PowQuad 恒 0 ⇒ 关着
#   :1948-1968 逆相序那一路: 另需 g_Volt/g_Curr 与计量芯片标志 ⇒ 与本项无关
#   :1984-2000 三拍移位寄存器 g_EventFlg(掩码 C_EveFltMask = 0x07): 全 0⇒FALSE / 全 1⇒TRUE / 混合⇒翻转
#   :2004-2006 与 g_EventSta 一致 ⇒ g_EventTmr = 0(去抖计时复位)
#   :2010 delay = *((INT8U*)&g_EventSet + TAB_RecdId[EV_OverLoadA+i].dly)
#   :2011-2018 delay -= C_EveFlt(3); 若 < C_EveDly(4) 则抬到 4
#   :2019-2023 ++g_EventTmr >= delay ⇒ Recd_OverLoad(idx) @0x24a9e(调用点) → g_EventSta = state → Tmr = 0
#   :3610-3627 Recd_OverLoad 入口: 先读出上一条记录, 过**有头无尾守卫**
#   :3629-3647 「记录开始」支(sta == FALSE): :3631 时刻@buff[0] / :3632 电量@buff[6..85] /
#              :3634 Write_RecdData(id, &buff[0], 0, 86, 0)  @0x25f4a —— **发生写库位置**
#   :3649-3666 「记录结束」支(sta == TRUE):  :3651 时刻@buff[86..91] / :3652 电量@buff[92..] /
#              :3653 Write_RecdData(id, &buff[86], 86, 86, g_EventSec[idx]) @0x25fea —— **恢复写库位置**
#   ⇒ **恢复不新开一行**, 是把上一行的结束时刻补上。故"两笔" = 序号推进 1 + 旧行的结束时刻
#     从「未结束」变成注入那一刻。
#
# ---- 本台事实(2026-09-17 离线核: 源码 + `info line`/`info scope`/`ptype /o`; 无一处靠猜) ----
#   · `g_EventSet.OverLoadPlower`(TP_Eve 偏移 45)≠ 0 ⇒ 过载功能**已在参数区启用**;
#     `g_EventSet.OverLoadDelay` 在偏移 **49**, 与 `TAB_RecdId[21].dly`(源码 :116 那一行的 49)一致
#     —— 这是 `:2010` 那个"按偏移取延时"的确指(`ptype /o TP_Eve` 逐字段核过: 45=OverLoadPlower,
#     49=OverLoadDelay, 结构体 140 字节)。
#   · `g_SFlag` = `0x0E00`(只由 `Init_TaskMetering:407` 上电写一次), 而 `TAB_Mask` = {0x0200, 0x0400,
#     0x0800, 0x0E00}(:1023) ⇒ `(g_SFlag & TAB_Mask[i]) == TAB_Mask[i]` 对 i=0/1/2 **恒成立**
#     ⇒ `!=` 恒假 ⇒ **A/B/C 相过载分支被固件自己这道判定关着**(state[0..2] 恒 FALSE)。
#     ⇒ 只注入 `g_PowP[0]` 不会有任何反应 —— 必须**同时**把 `g_SFlag` 的 A 相那一位(0x0200)清掉。
#     这不是"固件没实现": 判定的上游是计量芯片状态标志。本版 `g_SFlag` 的运行期写者本来有一个
#     (`Clr_CompFlag:1484`), 而 **`Clr_CompFlag` 在本版镜像里是死代码** —— 全树只有它的声明
#     (`:352`)与定义(`:1463`), **一个调用点都没有**。
#   · `g_PowP[]` 同理: 运行期只有 `Init_TaskMetering:456` 与 `Clr_CompFlag:1495` 两个写者,
#     后者是死代码 ⇒ 本台镜像里 `g_PowP` 恒 0、`g_PowP[0] > limit` **永不成立**。
#     ⇒ 「过载」在帧通道下**一次都不会自然发生** —— 这就是"非用注入不可"的结构性理由
#     (与 5-3 的抬压、4-7 的跨结算边界同类: 不是"证不了", 是**触发通道缺一条**)。
#   · 注入**改的是 RAM**, 而这两个量都没有活着的运行期写者 ⇒ 写进去就**持续**到 `close()` 写回。
#   · `g_EventSta[21..29]` 上电全 `0x00`, 秒心跳第一拍由 `Cmp_CompFlag:1403-1408` 归一成 FALSE
#     (0x00 既不是 TRUE=170 也不是 FALSE=85, 正好落进那个 if) ⇒ 判定体从干净的起点开始。
#   · `b_EngyData` 是 `g_EngyData` 的"本周期已填"标志(`Get_RecdData:4218`) ⇒ 稳态下它已被填过,
#     `:4228 Copy_Data(pBuff, g_EngyData, 80)` 拷的是**冻结的那一份**(判据④对拍的前提)。
#
# ---- ⚠ 为什么**不去注入 `g_EventSet`**(哪怕它能把去抖秒数压短) ----
#   `g_EventSet` 受 **CRC 每秒复检**: 秒心跳第一件事 `Cmp_CompFlag:1364`
#   `if (TRUE != Check_CRC((INT8U*)&g_EventSet, LEN_EventSet))` → 不通过就
#   `:1366 Read_ParaData(ID_EventSet, …)` 把参数区**整个读回来覆盖**, 再 `:1398 Fetch_CRC` 重算。
#   `LEN_EventSet = 138`(ParaData.h:284, = 结构体 140 − 2; `Fetch_CRC` 把两字节校验码写在末尾,
#   Common.c:485-487), 而 `OverLoadDelay` 在偏移 49 < 138 ⇒ 对它注入**活不过一秒**, 下一拍的复检
#   就把参数区读回来盖掉 —— 而那一刻去抖还远没累加到。⇒ 本项**一个字节的参数区都不碰**。
#
# ---- 去抖那一段怎么在一分钟内跑完, 又不失真 ----
#   `delay = clamp(g_EventSet.OverLoadDelay − C_EveFlt(3), ≥ C_EveDly(4))`, 本台 = clamp(60−3, ≥4) = 57s。
#   · **第一段(发生)走自然累加**: 只注入判据侧两样, 让固件自己一拍一拍数到 57 ⇒ 判据⑤ 读的
#     `delay` 是固件当场算的, 而且"去抖 57 秒"这件事**真发生了**(注入到命中的墙钟一并记进证据)。
#   · 后面三段为省时间, 在**同一个停点**额外把 `g_EventTmr[21]` 写高: `:2019` 那一拍 `++` 后即达标
#     ⇒ 一趟就落库。⚠ 这一路**只缩短了等待**: `delay` 的计算没被动过, 停在 `:2021` 读回来的
#     仍是固件按参数区现算的值。`g_EventTmr` 不是参数区、不受 CRC 管, 也没有别的复检会盖它
#     (`:2004-2006` 只在 `g_EventSta == state` 时清零 —— 那一趟两者正相反, 所以不清)。
#   · 写多高都行(`:2019` 判的是 `++Tmr >= delay`"够不够", 不是"等不等"): 取 `EVT_TMR_JUMP`。
#
# ---- 有头无尾守卫是**顺序承重**的(:3611-3627) ----
#   读出的上一条记录: 开始时刻月日有效 && 结束时刻月日无效(0x00/0xFF) ⇒ **该行未结束**, 此时只许
#   `sta == TRUE`(写"恢复"把尾巴补上); 否则只许 `sta == FALSE`(写"发生"开新行)。
#   ⇒ 四段必须 发生 → 恢复 → 发生 → 恢复 交替。**末段停在「恢复」**, 于是跑完记录是完整的、
#     `g_EventSta[21] = FALSE`, 下一次跑仍是干净的起点。
#   ⚠ 这不是顺手: 若停在"发生"之后(中断/异常也会造成), 该行有头无尾, 而上电后
#     `g_EventSta[21] = FALSE` ⇒ 守卫那两支**都进不去** —— 过载记录从此写不进去, 只剩
#     "事件清零"一条路(那条本仓明令不碰)。故基线那一步**专门查这个形态**并如实记一条参考记录,
#     有会话时先把它补完(写 `g_EventSta[21]=1` 让守卫放行"恢复"那一支)。
#
# ---- 触发通道: 本项**只有注入**(CLAUDE.md「触发也有两个通道」) ----
#   停 `:1882` 一次写三样: `g_PowP[0] = OverLoadPlower + 1`(判据成立) /
#   `g_SFlag = g_SFlag & ~0x0200`(把相启动判定打开) / 必要时 `g_EventTmr[21]`(缩短等待)。
#   「恢复」= 同一停点写 `g_PowP[0] = 0`(相启动判定那一位不必再动 —— 它没有活着的运行期写者)。
#   判定体随后**自己**走完移位 + 计时 + 写库: 除了进厂内与读记录, 一个帧都不发。
#
# ---- ⚠ 固件里查到的一处越界写(源码级; 与本项判据无关, 但白盒那一段就停在它旁边) ----
#   `INT8U buff[LEN_OverLoad]`(:3604) 而 `LEN_OverLoad = 55 + aLEN_OverLoad(40) = 95`
#   (RecdData.h:280 / :220)—— 但 `Get_RecdData` **不分 typ、恒定拷 80 字节**:
#   `:4228 Copy_Data(pBuff, g_EngyData, 80)`。于是
#     · 「记录开始」支 `:3632 Get_RecdData(&buff[6], 0)` 写 buff[6..85]    —— 刚好装得下;
#     · 「记录结束」支 `:3652 Get_RecdData(&buff[92], 0)` 写 buff[92..171] —— **越界 77 字节**。
#   ⇒ 本项在 `:3653` 那一停只读 `buff[86..91]`(结束时刻, 是正文), 不去读那截被写坏的区。
#   另: `:4222-4225` 用 `g_EngyData[i*20+n]` 而局部量 `i` **从未赋值**(声明在 :4213)—— 判据④
#   拿 `g_EngyData` 与 `buff[6..85]` 对拍, 这一条对拍**两处都盖上这个影子**(所以它证的是
#   "快照取自那一份", 不是"那一份的值对不对")。
# ---------------------------------------------------------------------------
# 测量类事件(过载 0x08 / 功率反向 0x07)的**共用件** —— 两者同一个断点:
#   `Chk_OverLoad`(TaskMetering.c:1869-2027) 一趟算完 **9 个索引**(过载 A/B/C + 反向 总/A/B/C
#   + 电压逆相序 + 电流逆相序), 落到同一个 `Recd_OverLoad` 写库(:3610-3656)。
#   所以"怎么触发 / 怎么读回 / 怎么算去抖"只有一份, 差别全在下面两张 `*_SPEC` 表里。
# ---------------------------------------------------------------------------
















EVENT_CODE_OVERLOAD = _objects698.EVENT_CODE_OVERLOAD






OVERLOAD_RECORD_COLUMNS = _objects698.OVERLOAD_RECORD_COLUMNS












EVENT_CODE_REVERSE_POWER = _objects698.EVENT_CODE_REVERSE_POWER










REVERSE_POWER_RECORD_COLUMNS = _objects698.REVERSE_POWER_RECORD_COLUMNS



















def ovl_inject_allow():
    """本子项要注入的表达式名字 —— 脚本构造会话时喂 `inject_allow=`(库**不替脚本开会话**)。

    由 `OVL_INJ_*` 五张表单点导出(去重、保序)。白名单**精确匹配符号名**、事后补不了,
    所以这里多写一个名字的代价是"写不进去", 少写一个的代价是"调用期当场抛"。
    """
    return _evt_inject_allow(OVL_INJ_ON, OVL_INJ_OFF, OVL_INJ_ON_FAST,
                             OVL_INJ_OFF_FAST, OVL_INJ_HEAL)




def rvp_inject_allow():
    """9-2 功率反向要注入的表达式名字(同 `ovl_inject_allow` 的规矩: 少一个 = 调用期当场抛)。"""
    return _evt_inject_allow(RVP_INJ_ON, RVP_INJ_NOQUAD, RVP_INJ_OFF, RVP_INJ_ON_FAST,
                             RVP_INJ_ON_NOQUAD_FAST, RVP_INJ_OFF_FAST, RVP_INJ_HEAL)




def _evt_inject_allow(*tables):
    """若干注入表 → 去重保序的表达式名元组(单点: 上面两个具名白名单口都走它)。"""
    out = []
    for _t in tables:
        for _e, _v in _t:
            if _e not in out:
                out.append(_e)
    return tuple(out)




# ===========================================================================
# 两个测量类事件子项的 **spec 表** —— `_meas_event_roundtrip` 的全部差异都在这里
# ===========================================================================
# `neg_legs` 的一条是 dict: `crit` / `txt` / `inj`(注入表或 None) / `win` / `falsify`;
# `win` 写的是**驱动入参的符号名**(`sample_gap` / `jump_timeout`), 由驱动现查现取 ——
# 写死秒数的话, 调用方传了别的值而表里还是老数, 两者会不一致(静默)。
# `inj` 非 None 的那几段依赖"该支在本台启用": 支被 `limit != 0` 关掉时, 注入造不出触发条件,
# `inject_miss` 会**如期**报"没走到" —— 那是**假通过**(它证的是"没触发就不落库", 不是固件对)。
# 故驱动先做一次 **pre-flight**(停 `bp_judge` 读参数区门槛), 门槛读回 0 就把这几段整体记 `None`
# ("本台证不了"), 见下面的 `_branch_off`。







def _neg_claims(spec):
    """`spec["neg_legs"]` 声称认领的判据号 —— 表驱动段的认领方只有这里。

    为什么需要这个口子: 否定期望段是**表驱动**的(驱动里 `crit=_nl["crit"]`), 认领号不在调用点
    写死, 靠抠源码字面量认领号的办法看不见它 ⇒ 那几条会被误当成"没人认领"。
    ⚠ 这样取出来的号**验不了出处**, 故调用方各带两条断言:
      号都在预设条目里 / 每段都写得出 falsify。**不写那两条就别调这个口子。**
    """
    return tuple(l["crit"] for l in spec["neg_legs"])




def ovl_neg_claims():
    """5-2 表驱动的否定期望段认领的号(見 `_neg_claims`)。"""
    return _neg_claims(OVL_SPEC)




def rvp_neg_claims():
    """9-2 表驱动的否定期望段认领的号(見 `_neg_claims`)。"""
    return _neg_claims(RVP_SPEC)




def overload_criteria():
    """5-2 / 9-3 的**预设条目**。测试前定死。

    **9-3(附录E 复验)与本项同条目** —— 9-3 的判据栏原文就是「判据同 5-2」, 且规格 G 列
    明写「与 5-2 过载同一个断点」。故 `_test_9_3_overload.py` 直接调本函数、**不另抄一份**:
    抄一份的话, 两处条目一旦分叉, 两个脚本**单看都绿**而"附录 E 复验的是不是同一批条目"没人回答得了。
    ⚠ 首行那两个编号是**认领声明**: 5-2 与 9-3 都对账到本函数 ⇒ 两个都得写在首行里,
    改首行时别把它们删掉。

    拆分说明(每条都答得出 falsify, 见 `overload_roundtrip` 内各 add 的 falsify):
      · ① / ② 拆开 —— 「发生」与「恢复」是**两条独立的写库路径**(:3634 与 :3653)。合成一条的话,
        一个"只会记发生、恢复那半根本不通"的固件照样记"满足"。
      · ③ 时标单列 —— "落没落库"与"落进去的时刻对不对"是两件事: 固件若把 Get_MeterTime 写到
        错偏移, 前两条照样绿。
      · ④a / ④b 拆开 —— 规格写的是"电量快照正确", 那是两个问: ④a 问"拷的是不是那一份数据"
        (`buff[6..85] == g_EngyData`), ④b 问"那份数据等不等于当时真实电能"。④b 拿 g_EngyData
        当期望值是**同源**, 固件把那笔账本身算错照样绿 ⇒ 声明本台不可证(要记录列解码器),
        **不是**把它从账上抹掉。
      · ⑤ 去抖秒数 —— 规格单列的一条, 也是本项唯一能把 `:2011-2018` 那两句算式钉住的地方。
      · ⑥ 稳态不误记 —— 判据不成立时 :2004-2006 必须把 Tmr 复位成 0; 否则计时一路累上去,
        每个 delay 秒乱落一条(而 ① 照样绿)。
      · ⑦ / ⑧ 拆开 —— 规范 5-2 第 1 条要的是两件事:「总次数、总时间」与「最近 10 次」。
        ⑦ 是近次那半(封顶在容量上、最早的被顶掉), 串口读回条数就判得了;
        ⑧ 是总量那半, 而总次数只写在索引区、698 读回不带它 ⇒ 本条声明本台不可证
        (理由与要证须做什么写在条目里), **不是**把它从账上抹掉。
    """
    _cap = OVL_SPEC["rec_quota"]        # 该口的记录区容量 = NUM_OverLoad(RecdData.h:153)
    return {
        "①": "判据成立且去抖满时落『发生』一笔: 走 Recd_OverLoad 的「记录开始」支(:3634 写库位置被执行); "
              "串口侧该口序号推进 1, 且新行的结束时刻为空",
        "②": "判据翻假且去抖满时落『恢复』一笔: 走「记录结束」支(:3653 写库位置被执行), "
              "把结束时刻补进**上一行**(序号不推进 —— 恢复不新开一行)",
        "③": "两笔的时标 == 当时表钟(发生时刻在行首 buff[0..5], 结束时刻在 buff[86..91])",
        "④a": "『发生』一笔的电量快照**取自固件那份电量数据**: 写库那一刻 buff[6..85] 与 "
               "g_EngyData 逐字节相同(指令路径: 固件把那份数据拷进记录正文, 不是拷别处的东西)",
        "④b": {"text": "电量快照的值 == 当时真实电能(规范『电量快照正确』那半)",
               "unprovable": "buff[6..85] 与 g_EngyData 比只证了『拷的是那一份』—— 两边同源, "
                             "固件把 g_EngyData 本身算错照样绿。要证须把记录正文那 80 字节按列 OAD "
                             "解回六种电能, 与同一刻 698 读回的六种电能比 ⇒ 要先有一个记录列解码器"
                             "(本仓还没有)"},
        "⑤": "去抖秒数 = clamp(g_EventSet.OverLoadDelay − C_EveFlt(3), 不低于 C_EveDly(4)): "
              "在 :2021 读回的 `delay` 与按停点处现读的 OverLoadDelay 现算的值相同 —— "
              "**下钳位那一支(OverLoadDelay ≤ 7)在本台证不了**(要改参数区; 参数区受 Cmp_CompFlag "
              "的 CRC 每秒复检 ⇒ 注入活不过一秒, 走 645 写参又会动表参数)",
        "⑥": "稳态不误记: 判据不成立时去抖计时被复位(:2004-2006), 记录一条都不新增",
        "⑦": "最近 %d 次过载记录封顶在容量上: 连造 %d 回(每回都停到调用点, 证明固件判定该记一笔)"
              "后记录区条数停在 %d, 且第 1 条(最早那条)被顶掉 —— 其序号不再是连造前那一个"
              "(规范 5-2 第 1 条)" % (_cap, _cap + 1, _cap),
        "⑧": {"text": "过载总次数按次累加且不封顶: 连造 %s 回后索引区首址那 3 字节的总次数加满 %s"
                      "(规范 5-2 第 1 条)"
                      % (_cap + 1, _cap + 1),
              "unprovable": "总次数只写在记录口的索引区(EEPROM), 而 698 记录读回只带条数"
                            "(`ReadRecordNum`)不带总次数 ⇒ 唯一的观测途径是 `Write_RecdData` 里"
                            "写回索引区那一停; 本固件过载口的记录尾段结构性写不进去(`:3653` 的 "
                            "off+len=172 越过 `TAB_Recd[ID_OverLoadA].len=95`, 撞上 "
                            "Platform/RecdData.c 的越界守卫), 于是那条写库路径一次都走不到 "
                            "⇒ 本台读不到。要证须先修那条长度(见判据 ① 的注)"},
    }




def revpower_criteria():
    """9-2『事件记录·功率反向』的**预设条目**。

    与 5-2 的条目**同形不同内容**: 两条事件共用 `Chk_OverLoad` 与 `Recd_OverLoad`, 故 ①②③⑤⑥
    说的其实是同一段代码; 真正属于 9-2 的只有 **④** —— 它独有的那半部门。
      · ④ 反向标志位 —— 反向支的判定是 `(g_PowP[3] > limit) && (g_PowQuad & 0x01<<3)`(:1927/:1937)。
        9-2 的 ④ 走的是"前半满足、后半不满足 ⇒ 一行都不该落", 与 ①(两半都满足 ⇒ 落一笔)合起来
        才钉得住那个 `&&` —— 单看 ① 的话, 一个把 `&&` 写成 `||` 的固件照样绿。
        ⚠ `g_PowQuad` 的 bit3 是"总有功功率反向"这一位(`:262` 那 8 位按 A/B/C/总 排, 总在 bit3)。
      · 索引是 **24(EV_RevPowerT, 总)** 而不是 25/26/27(A/B/C): `VER_20Edit` 在
        `Config/MengXi/UserCfg.h:15` **是打开的**(本工程唯一一份 `UserCfg.h`, 该目录在 .ewp 的
        包含路径上) ⇒ `DLT698App.c:2951+` `TAB_RecordObj[]` 里那两个 OI `0x30070B0A` 条目取
        **`#else` 那一支**(field5=4) ⇒ 落库的事件号是 `EV_RevPowerT=24`。读回也是这个 OI。
    """
    return {
        "①": "判据成立且去抖满时落『发生』一笔: 走 Recd_OverLoad 的「记录开始」支(:3634 写库位置被执行), "
              "且写的是 `EV_RevPowerT`(索引 24, 总); 串口侧该口序号推进 1, 新行结束时刻为空",
        "②": "判据翻假且去抖满时落『恢复』一笔: 走「记录结束」支(:3653 写库位置被执行), "
              "把结束时刻补进**上一行**(序号不推进 —— 恢复不新开一行)",
        "③": "两笔的时标 == 当时表钟(发生时刻在行首 buff[0..5], 结束时刻在 buff[86..91])",
        "④": "反向标志位是判定的一半: `g_PowP[3]` 过门槛**但** `g_PowQuad` 的 bit3 为 0 时, "
              "一行都不落(反向支的判定是 `&&`, 不是 `||`)—— 与『过门槛**且**反向位为 1 就落发生』"
              "那一条合起来才钉得住那个 `&&`",
        "⑤": "去抖秒数 = clamp(g_EventSet.RevPowerDelay − C_EveFlt(3), 不低于 C_EveDly(4)): "
              "在 :2021 读回的 `delay` 与按停点处现读的 RevPowerDelay 现算的值相同 —— "
              "**下钳位那一支(RevPowerDelay ≤ 7)在本台证不了**(要改参数区; 参数区受 Cmp_CompFlag "
              "的 CRC 每秒复检 ⇒ 注入活不过一秒, 走 645 写参又会动表参数)",
        "⑥": "稳态不误记: 判据不成立时去抖计时被复位(:2004-2006), 记录一条都不新增",
    }




def read_overload_rows(ser, positions=(1, 2, 3), code=EVENT_CODE_OVERLOAD, name="过载",
                       chip=None, wait=3.0, quiet=False):
    """读**测量类事件记录**第 1/2/3 条(1=最新) → `{pos: row|None}`; 每行自打印摘要(quiet 关掉)。

    列选 = 序号 + 发生时刻 + 结束时刻(`EVENT_RECORD_COLUMNS`)。过载/功率反向的记录布局相同(发生时刻
    @buff[0..5], 结束时刻 @buff[86..91]), 且**三个列 OAD 与 5-3 完全一样**(同一张事件记录表项)——
    两条事件共用同一个写库函数 `Recd_OverLoad`, 差别只在 `code`(⇒ 记录 OI 0x3008 / 0x3007)。
    所以 `read_event_ud`/`event_row3`/`rcsd` 直接复用, 只是编码与列选组合换了。
    ⚠ 函数名留着 `overload`(5-2 先建) —— 改名的收益抵不上改调用点的风险。
    """
    out = {}
    for p in positions:
        ud = read_event_ud(ser, code, pos=p, rcsd=rcsd(*EVENT_RECORD_COLUMNS), chip=chip, wait=wait)
        row = event_row3(ud) if ud else None
        out[p] = row
        if not quiet:
            # ⚠ 四种"读不出"必须分清(5-3 实踩的同一处): DAR 打回 / **记录区为空** / 解不出行 / 静默。
            #   混成一句会把**固件状态错**说成"表里没记录", 也会把"基线本来就没有记录"说成"读不回来"。
            if row is None:
                runlog.emit("text", "   [读回] %s pos%d: %s" % (name, p, _rec_none_reason(ud, name)), channel='A')
            else:
                runlog.emit("text", "   [读回] %s pos%d: 序号=%s 发生=%s 结束=%s"
                      % (name, p, row["seq"], row["t_start"] or "-", row["t_end"] or "(未结束)"), channel='A')
    return out




def _ovl_dly_expect(text):
    """参数区读回来的**该事件**的去抖参数文本(`OverLoadDelay` / `RevPowerDelay` 都行) → 固件**应当**
    算出的 `delay`; 读不到 → None。

    就是 `TaskMetering.c:2011-2018` 那两句: 先减 `C_EveFlt`, 再钳到不低于 `C_EveDly`。
    那两行在**一个 9 索引共用的循环**里, 取哪个参数由 `TAB_RecdId[i].dly` 定 ⇒ 算式只有这一份,
    两条事件(过载/反向)共用本函数。
    ⚠ 纯函数, 离线可自检(见 `_overload_checks`)。判据⑤ 的期望值由它算, **不许在调用处内联** ——
      否则"算式写错了"与"固件不按算式走"在账本里长得一样。
    """
    v = gdb_ints(text)
    if not v:
        return None
    d = v[0] - EVT_C_EVEFLT
    return d if d >= EVT_C_EVDLY else EVT_C_EVDLY




def _meas_event_roundtrip(ser, spec, wb=None, wb_waived=False, wait=3.0, sample_gap=40.0,
                          nat_timeout=150.0, jump_timeout=60.0,
                          bp_judge=None, bp_call=None, bp_wrs=None, bp_wre=None, bp_guard=None,
                          judge_vars=(), call_vars=(), wrs_vars=(), wre_vars=(), guard_vars=()):
    """**测量类事件**(过载 / 功率反向)全流程 + 判据(库内单点, 脚本不留)。

    两个子项只有这一份实现 —— 它们**同一个断点**: `Chk_OverLoad`(:1869-2027) 一趟算完 9 个索引,
    落到同一个 `Recd_OverLoad`(:3610-3656) 写库; 差别全在 `spec` 里(见 `OVL_SPEC` / `RVP_SPEC`)。
    抄第二份的下场在 5-11 已写下过: 一处改了另一处没改, 而两个脚本**单看都绿**。

      `spec` 的键(全部必给):
        `code`/`name`      事件编码与中文名(`read_overload_rows`)
        `idx`/`idx_txt`    事件索引(`EV_OverLoadA+i` 里的 `i`)与它的说法
        `dly_field`        去抖参数在 `g_EventSet` 里的字段名(判据⑤ 现算用)
        `inj_*`            七张注入表(ON / NOQUAD / OFF / 各自的 FAST / HEAL)
        `on_txt`/`off_txt` 注入表的一句话说法(进 label)
        `neg_legs`         否定期望段表(每条是 dict: `crit`/`txt`/`inj`/`win`/`falsify`)
        `snapshot`         True ⇒ 发生·跳时那一段兼取判据④(电量快照); False ⇒ 不取

    流程(顺序承重 —— 有头无尾守卫 :3611-3627 要求 发生 → 恢复 → 发生 → 恢复):
      基线读 → 基线体检(有头无尾则补完) → **pre-flight**(读参数区门槛, 定该支启不启用)
      → 各否定期望段(⑥ / ④这类) → ①⑤ 发生·自然去抖 → ② 恢复·跳时 → ①④ 发生·跳时
      → 末段 恢复 ⇒ 跑完记录完整、`g_EventSta[idx] = FALSE`。

    **四个断点与四组变量由脚本递进来**(库里**不留第二份**)—— 这是承重约定, 不是风格:
    `scripts/_check_anchors.py` 只扫**脚本**里的 `BP_*`/`VARS_*`, 断点写进库里那条路它看不见
    (5-3 的 `LP_BP_*` 就是这么留下的盲区: 判定全绿, 而"停在哪一行"没人核过)。

      `bp_judge`  **注入停靠点**(每个子项不同):
                  过载 `:1882` `limit = g_EventSet.OverLoadPlower;` @0x24822;
                  反向 `:1898` `limit = g_EventSet.RevPowerPlower;` @0x2486c ——
                  取 `:1898` 的理由: 那时**过载支(:1882-1894)已经算完** `state[0..2]`,
                  于是注入造出的状态只会落进反向支, 9-2 与 5-2 互不串味。
                  该停 `limit`/`delay`/`sFlag` **无位置区间**、`i` 是空洞 ⇒ `judge_vars` 只收全局量。
      `bp_call`   `:2021` Recd_OverLoad 调用点 @0x24a9e(`i`/`delay` 在位置区间内)✓
                  ⚠ 这一处在 `for (i=0;i<9;i++)` 里, **9 个事件共用** ⇒ 命中时 **必须核对 `i`**
                    (`call_vars` 里带上 `i`), 否则会把隔壁索引的一次执行当成自己的证据。
      `bp_wrs`    `:3634` 「记录开始」写库位置 @0x25f4a(`idx`/`id`/`buff`/`g_EngyData` 可读)✓
      `bp_wre`    `:3653` 「记录结束」写库位置 @0x25fea(`idx`/`id`/`buff` 可读)✓
      `bp_guard`  `:3611` **守卫行** @0x25edc(`Read_RecdData` 已返回、守卫还没算)——
                  唯一能读到 `sta` 与 `buff[3]/[4]/[89]/[90]` 的地方 ⇒ `guard_vars` 收这六个。
                  ⚠ **`sta` 只有在这里活着**: 它在 `0x25f3a` 就死了 ⇒ **不许**放进
                    `wrs_vars`/`wre_vars`(读回来是"读不到", 而那看起来像"固件没给值")。
                  ⚠ 这里是**补完段的判据所在地**: 守卫走哪一支、落哪个写库口, 完全由这六个量决定
                    ⇒ 读到它们就不必再赌 `:3634`/`:3653` 谁命中。
                  ⚠ 补完段还会**自己往 `guard_vars` 后面接一个** `TAB_Recd[TAB_RecdId[idx].id].len`
                    (`_rlex`): 守卫放行 `sta=TRUE` 后那一支要写 `off=86,len=86`, 而 `Write_RecdData`
                    开头(`Platform/RecdData.c:566`)就是 `off + len > TAB_Recd[id].len ⇒ return FALSE`
                    —— 两个操作数在手, 那一笔**进不进得去记录区是算得出来的**, 于是"守卫放行了、
                    串口却说没写"能落到确切的因上, 而不是一句"串口读回没变"。过载块实测 95
                    ⇒ `172 > 95` ⇒ 拒。**这段的 `None` 与 `False` 是两回事**: 长度读不到 ⇒ `None`。
                  ⚠ 但**过载这一支写不进去是两处拦着**, 报的时候两处都要报: 除了上面那道越界守卫,
                    还有走在前头的 `:3652 Get_RecdData(&buff[92], 0)` —— 里头
                    `Copy_Data(pBuff, g_EngyData, 80)` 要写 `buff[92..171]`, 而记录块只有 95 字节
                    ⇒ 越界 77 字节, 正压在 `push` 存下的 `{r4,r5,r6,lr}` 上(`_probe_wre_gap.py` 记了
                    这段离线核对)。**实测 `:3653` 这个写库口一次都没被执行过**, 对得上的正是这一处;
                    只报越界守卫会让人以为"把守卫那道放宽就好", 而放宽了照样到不了那一步。
      ⚠ 规格 F 列的 `:3602`/`:3604`/`:3649`/`:1869` 四行 `info line` 说 **contains no code**,
        **不能作断点** —— 抄下来 gdb 照样停得住、变量照样"读得出", 读回来却是别处的现场。

    **触发通道**: 本类子项**只有注入**(段头: `g_PowP` 恒 0、相启动判定常闭, 帧通道造不出触发条件)。
      ⚠ 且这**一次注入不够**: 被注入的 `g_PowP[0]` **每周期被固件自己的数据通路刷回原值** ——
      停核现场抓到的是 `RevCopy_Data(pDest=g_PowP, pSour=g_SPIMBuff+77, 4)`(`Platform/Common.c:310`,
      走**指针形参** ⇒ 按变量名 grep 全固件只搜到"两处初始化写 0", 于是"注进去的值 2 秒内变 0"
      一度被读成"有人在清它")。真来路是计量芯经 SPI 推来的 698 帧
      (`SpiReadDMA → Save_variable_Data → Spread_StructArray(SET698) → RevCopy_Data`);本台面
      **无负载** ⇒ 计量芯恒推 0 ⇒ 单次注入只让判据条件在**那一拍**成立。而去抖要
      `C_EveFlt=3` 拍锁存 + `clamp(去抖参数−3, ≥4)` 拍计时(5-2 实测 57 拍, 探针逐拍重注 58 拍
      才把 `g_EventSta[21]` 由 FALSE 翻 TRUE)⇒ **单次注入永远攒不满**, 表象却是"没命中判据断点"。
      故 ①⑤ 走 `hold`(见 `breakpoint.inject_hold`): 在 `bp_judge` 上**逐拍重注**, 把那条件按住过整个窗口。

    **白盒动作**(库不 import swdbg, 会话由脚本持有, 这里只收回调):
      `wb = {"inj": partial(GD.inject_hit, g), "neq": partial(GD.expect_no_hit, g),
             "hit": partial(GD.wait_hit, g), "hold": partial(GD.inject_hold, g)}`
      · `hit` 只在 **pre-flight** 用(等一个自然到达的 `bp_judge` 读门槛)。给不出就别给 ——
        此时该支启不启用无从得知, "本台证不了"那一层会退化成不写(照实少写, 不猜)。
      · 各否定期望段: `inj`(带注入) 或 `neq`(不带注入), 断点在 `bp_call` —— 该指令路径**不该**被走到
      · 发生·自然: **逐拍重注**(`hold`)按住判据条件跨过整段去抖, 等 `:2021`(读 `i`/`delay`) —— ① ⑤
      · 补完·基线残行: **逐拍重注**后先停 `bp_guard`(守卫行)读它**真正的输入**
        (`buff[3]/[4]/[89]/[90]` + `sta` + 记录块长) ⇒ 按那四个字节算出守卫要走哪一支、要哪个 `sta`;
        注的 `sta` 若与它要的不符(**它当场 return, 本次不写库**), 换它要的那个再跑一趟,
        等对应的写库口; 最后由**串口**判落没落 —— 走「记录结束」支时还要拿 `off+len=86+86` 与
        那一刻读回的记录块长对一下(见上 `bp_guard` 那条): 进不去就是**固件缺陷**, 与"没补"是两回事
        (**两处拦着, 两处都报**: 越界守卫 + 前头那句 `Get_RecdData(&buff[92], 0)` 的越界写)  —— 基线
      · 恢复·跳时: **逐拍重注** OFF + `g_EventSta[idx]=TRUE` + Tmr, 等 `:3653`               —— ②
      · 发生·跳时: **逐拍重注** ON + `g_EventSta[idx]=FALSE` + Tmr, 等 `:3634`(读 buff)      —— ① (④)
      · 恢复·跳时: 同上再接一趟, 于是跑完记录完整、`g_EventSta[idx] = FALSE`                 —— ②
      ⚠ 上面三条**等写库口**的白盒段, 没命中一律记 `None`(本次没证成): 注入按不按得住、守卫放不放行
        都在固件之外 ⇒ 一次没命中说明不了固件动没动。它们只提供**加强**证据, 判据的账由串口那几条认领。
      ⚠ 这四段**都必须逐拍重注**(经 `land`)、且注入表里**必须带上 `g_EventSta[idx]`**:
        它们注的 `g_EventTmr[idx]=56` 死在 `:2004 if (g_EventSta[idx] == state[i]) g_EventTmr[idx] = 0;`
        上 —— 那一句在**同一趟里**紧跟注入点(`:1882` 在前), 先写、后清, **该等式成立就是稳态**:
        重注多少次都一样。修正只可能来自把 `g_EventSta[idx]` 钉到 `state[i]` 的反面(理由见
        `OVL_INJ_*_FAST` 的段头)。`hold` 给不出时回退到 `inj` 并当场说明它证不了什么(见 `land`)。

    **记录行怎么变**(串口侧的形状): 恢复**不新开一行**, 是把上一行的结束时刻补上(:3653 只写尾段,
    带累计秒 `g_EventSec[idx]`); 发生才新开一行(:3634 写全行, 结束时刻为空)。
    故"两笔" = **序号推进 1 + 旧行的结束时刻从 (未结束) 变成注入那一刻**。

    **厂内态是前置**(与 5-3 同一处): `CMD_GetRequestRecord` 照样过 `Chk_SafeMode`, 不在厂内态时
    事件记录 OI 全落 `DAR_MatchAuth` ⇒ **每条读回都被 20 打回**, 而现象是"帧完全合法、应答照回、
    负载里是 `00 14`", 与"表里没记录"长得一样。故本函数**自己进厂内**且**不退** —— 退厂内是
    `_restore_all.py` 第 [5a] 步的事, 必须排在拨钟/合闸/复核之后。

    **本函数不碰参数区、不发表钟帧、不改表钟**; 跑完表留下**两到四条**该事件记录(那是要证的产物),
    台面停在厂内态, 收尾由 `scripts/_restore_all.py` 收拾。**不碰** `clear_meter` / `clear_event`。

    返回 `(recs, details, scope)` —— 与 3-1/3-2/5-3/4-7 同形: **`scope is None` = 半途中止**
    (结构信号, 别让脚本去嗅文案)。**本函数不总结论** —— 判定只有 `common/judge.py` 一处。
    """
    _name, _idx = spec["name"], spec["idx"]
    _txt = spec.get("idx_txt") or ("索引 %d" % _idx)
    runlog.emit("text", "\n===== %s事件: 稳态对照 → 自然去抖发生 → 恢复 → 跳时发生/恢复 → 698 读回 =====" % _name, channel='A')
    # ---- 记录区容量: 先摆出来。这一段是"落库那条路通不通"的**前提**, 排在所有段之前 ----
    # 容量 0 = 这个口被屏蔽: 存不进也读不出, 但帧侧照样报得出这个 OI(所以读回是"空区"不是报错)。
    # 不先说清的话, 后面那一串"没命中写库口 / 读回为空"会被读成固件不落库 —— 那是**归错人**。
    _rq = spec.get("rec_quota")
    if _rq is not None:
        _rq_txt = spec.get("rec_quota_txt") or "容量宏"
        if _rq == 0:
            runlog.emit("text", "   !! 本台『%s』的**记录区容量 = 0**(%s) ⇒ 这条事件在本固件上**一条都落不了库**:" % (_name, _rq_txt), channel='A')
            runlog.emit("text", "      `Read_RecdData`(RecdData.c:448-455)第一段就 `return FALSE` **且一个字节都不写 pBuff**;", channel='A')
            runlog.emit("text", "      `Write_RecdData` 同样出不去 ⇒ 后面『写库口没命中 / 698 读回为空』是**这个原因**, ", channel='A')
            runlog.emit("text", "      不是固件把判据算错了。⚠ 连带一处在 :3610:`Recd_OverLoad` 不查 Read_RecdData 的返回值, ", channel='A')
            runlog.emit("text", "      :3611 的守卫拿**未初始化的 buff**(95 字节局部数组)判『有头无尾』⇒ 何时早退看栈上残留。", channel='A')
            runlog.emit("text", "      判据里**判据那一半**(功率过门槛/去抖/调用点)照样证得了; 『落一定落着库』那半边要先把", channel='A')
            runlog.emit("text", "      %s 改成非 0 再编一版固件。" % _rq_txt, channel='A')
        else:
            runlog.emit("text", "   记录区容量: %s = %d 条 ⇒ 落库那条路**有位置可落**(不等于能落对 —— 那是下面各段的事)"
                  % (_rq_txt, _rq), channel='A')
    recs = []

    def reads(ser_, positions=(1, 2, 3), **kw):
        """本事件记录读回(`code`/`name` 由 spec 定, 调用处不再重复写一遍)。"""
        return read_overload_rows(ser_, positions, code=spec["code"], name=_name, **kw)

    # 进厂内: **读记录同样受 Chk_SafeMode 管**(见 docstring) —— 缺了这一步整种观测读空。
    app_ops.decoded(Meter.attach(ser).enter_factory())

    def add(label, ok, why, crit=None, falsify=None, obs=judge.SERIAL):
        """`ok` 三态: True 达成 / False 观察到不对 / **None 没做成**(没命中、没读到)。"""
        recs.append(rec(label, ok, why, crit=crit, obs=obs, falsify=falsify))
        runlog.emit("text", "   [%s] %s —— %s" % ({True: "PASS", False: "FAIL", None: "TBD"}[ok], label, why), channel='A')

    # 断点观测接线: 没有会话时两次注入全不做(注入没有可降级的黑盒替身), 但**要说全**。
    wb = wb or {}
    inj, neq, hit = wb.get("inj"), wb.get("neq"), wb.get("hit")
    hold = wb.get("hold")                    # 逐拍重注(见段头「触发通道」); 给不出就回退到 `inj`
    have_wb = inj is not None and neq is not None

    def land(at, assigns, watch, watch_vars_, label):
        """**只需落地一拍**的那几段的注入: 逐拍重注 `EVT_LAND_TICKS` 拍, 等到 `watch` 就收工。

        重注的用处是把**每周期被数据通路刷回**的注入按住(见段头「触发通道」)。但**光靠重注不够**:
        这四段注的是 `g_EventTmr[idx]=56`, 而 `:2004 if (g_EventSta[idx] == state[i]) g_EventTmr[idx] = 0;`
        在同一趟里紧跟其后(注入点 `:1882` 在前, `:2004` 在后) —— 先写、后清。该等式若成立,
        **每一拍都成立**(那是稳态, 不是"恰好"), 重注多少次都留不下痕迹, 表象只剩"等写库口超时",
        读起来像固件不落库。故这四段的注入表里**必须把 `g_EventSta[idx]` 一并钉到 `state[i]` 的
        反面**(`OVL_INJ_*_FAST` / `OVL_INJ_HEAL` 的段头), 这里只负责"多按几拍"这一半。
        `hold` 给不出(用户没接会话而只给了 `inj`)时回退到单次注入并当场说明它证不了什么。
        """
        if hold is not None:
            return hold(at, assigns, EVT_LAND_TICKS, at_vars=judge_vars, watch=watch,
                        watch_vars=watch_vars_, watch_timeout=EVT_HOLD_WATCH,
                        budget=max(jump_timeout, EVT_HOLD_BUDGET), label=label)
        runlog.emit("text", "      !! 本次没给 `hold`(逐拍重注)⇒ 这四段回退到单次注入; 而单次注入的 "
              "`g_EventTmr[idx]` 会被 `:2004` 在同一趟里原样清掉 ⇒ 到不了写库口时**分不清**"
              "是固件没走那条路, 还是这一次注入刚好被清掉 —— 那不是固件没落库的证据。", channel='A')
        return inj(at, assigns, watch=watch, watch_vars=watch_vars_, at_vars=judge_vars,
                   timeout=jump_timeout, label=label)
    if not have_wb and not wb_waived:
        runlog.emit("text", "   !! 本次无调试会话 → 断点观测(白盒)整体**未做**; 本次范围 = 仅黑盒"
              "(对外行为可判, 内部指令路径 / 去抖秒数 / 电量快照未取证 —— 见 CLAUDE.md「凭什么算「真实测试」·两种观测」)", channel='A')
    elif not have_wb:
        runlog.emit("text", "   -- 本次**用户指定**只做黑盒(串口观测) ⇒ 断点观测(白盒)按指定不做(J 列须记明本次范围)", channel='A')

    # ---- 基线 ----
    # ⚠ **空记录区是合规的起点, 不是故障** —— 一块从没发生过过载的台面本来就一条都没有。
    #   旧写法把 `最新一条 is None` 一律当成"基线无对照, 中止", 于是这种台面**一帧都还没发就停**,
    #   而打印读起来像表有问题。现在按 `resolve_event_baseline` 三态分: 空区 ⇒ seq0=0 照跑。
    t0 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
    # ⚠ 走本函数自己的 `reads()` —— 它把 `code=spec["code"]` / `name=_name` 带齐。
    #   2026-09-18 实测栽过: 这一行原先写的是 `read_overload_rows(ser, (1, 2, 3), wait=wait)`,
    #   于是 `code` 取了默认值 **0x08(过载)** ⇒ **9-2 把过载的记录区当成了功率反向的基线**:
    #   日志里打出「功率反向 最新一条 序号=0 发生=2026-09-17 17:56:25 结束=(未结束)」,
    #   而那一条其实是**过载**的; 下一行的「有头无尾」体检据此发了一趟 heal, 注的是
    #   `g_EventSta[24]`(= 功率反向)去补一条 **9-2 自己区域里并不存在**的残行 ——
    #   守卫自然不放行, 那一趟白等 60s。总格那条路(`reads`)是对的, 只有基线这一处漏了。
    rows0 = reads(ser, wait=wait)
    seq0, _bwhy = resolve_event_baseline(ser, rows0, spec["code"], _name,
                                         chip=None, wait=wait) if t0 else (None, "表钟读不出")
    if not t0 or _bwhy is not None:
        why = "%s(表钟=%s)" % (_bwhy or "基线无对照", t0)
        runlog.emit("text", "   !! %s" % why, channel='A')
        return [rec("基线读取 ⇒ 中止", None, why, obs=judge.SERIAL)], [why], None
    _b0 = rows0.get(1)
    if _b0 is None:
        runlog.emit("text", "   基线: 表钟=%s | %s记录区**为空**(0 条)⇒ 这是干净起点, 第 1 条将由本次「发生」写下"
              " (seq0=0, 真记录序号从 1 起)" % (t0, _name), channel='A')
    else:
        runlog.emit("text", "   基线: 表钟=%s | %s 最新一条 序号=%s 发生=%s 结束=%s"
              % (t0, _name, seq0, _b0["t_start"] or "-", _b0["t_end"] or "(未结束)"), channel='A')

    # ---- 基线体检: 「有头无尾」的遗留行(见段头) ----
    # ⚠ 只在"开始时刻有值而结束时刻为空"时才算 —— 空记录区两者都是 None(而且那一行本身就不存在),
    #   那是**正常**的空, 别把它也读成"有头无尾"(那会把一个干净的起点说成"上次跑中断了")。
    if _b0 is not None and _b0["t_start"] is not None and _b0["t_end"] is None:
        _healed, _hl, _h_ok = False, "无会话或用户指定只做黑盒, 本次没补", None
        _h_why = _hl
        if have_wb and bp_guard is None:
            # 没递守卫行锚点 ⇒ 这一段**无从判**: 上面那句黑盒的"有头无尾"不是守卫看见的那一行,
            # 拿它当断言就是把台面的账记到固件头上。如实记"没做成"并点名缺的是哪个锚点。
            _h_ok = None
            _h_why = ("脚本没递 `bp_guard`(守卫行 `TaskMetering.c:3611` 锚点)⇒ 读不到守卫真正的输入, "
                      "这一段判不了 —— 守卫走哪一支由它自己读到的那四个字节决定, 与黑盒读回的那一行"
                      "未必是同一行")
            runlog.emit("text", "   !! %s" % _h_why, channel='A')
            _healed = False
        elif have_wb:
            # ⚠ 顺序承重: **先停在守卫行读到它真正的输入, 再判该注哪个 sta、该落哪个写库口**。
            #   为什么不能拿上面那句黑盒的"基线有头无尾"直接当守卫的输入: 守卫看见的是
            #   `Read_RecdData(id,&buff[0],1,0,92)` 交给它的那一行, 而 `RecdData.c:510`
            #   `if (lst > num) Set_Data(pBuff,0x00,len);` 在**该 id 还没产生过记录**时把 buff
            #   整个清成 0x00 —— 那时守卫看见的是"无头无尾", 只放行 `sta=FALSE` 的「记录开始」支;
            #   而黑盒读回"有头无尾"只说明**那个位置上**有一行, 两者未必是同一行。
            #   把两者当成一行 ⇒ 断言"守卫必须放行"⇒ 没放行就记 FAIL ⇒ 把台面的账记到固件头上
            #   (§24: 判固件之前先分清是固件还是脚本)。读到输入之后, 走哪一支、落哪个写库口
            #   就是**算得出来的**(`:3611-3627` 只看这四个字节与 `sta`), 不必再赌写库口断点。
            # 同一次停里把**这条记录块的长度**也读出来(`TAB_Recd[TAB_RecdId[idx].id].len`)——
            # 它和写库口那句的 `off+len` 一起决定那一笔**能不能写进去**(`Write_RecdData` 自己的
            # 越界守卫, `Platform/RecdData.c:566`)。不读它, "守卫放行了、串口却说没写"就只能记成
            # 未证 —— 而它其实是**算得出来的**。
            _rlex = "TAB_Recd[TAB_RecdId[%d].id].len" % _idx
            _rg = land(bp_judge, spec["inj_heal"], bp_guard, tuple(guard_vars) + (_rlex,),
                       "断[A] 补完读数: 停 %s 逐拍重注 g_EventSta[%d]=TRUE + Tmr, 停在**守卫行** "
                       "%s 读它真正的输入(buff[3]/[4]/[89]/[90] + sta/id + 记录块长)"
                       % (breakpoint.text(bp_judge), _idx, breakpoint.text(bp_guard)))
            _hl = "ok=%s | %s" % ((_rg or {}).get("ok"), (_rg or {}).get("detail") or "-")
            runlog.emit("text", "      断[A] 补完读数那一趟: %s" % _hl, channel='A')
            _gv = (_rg or {}).get("vars") or {}
            runlog.emit("text", "      守卫行读到: %s" % _gv, channel='A')
            _gd, _gm = gb1(_gv.get("buff[3]")), gb1(_gv.get("buff[4]"))
            _gd2, _gm2 = gb1(_gv.get("buff[89]")), gb1(_gv.get("buff[90]"))
            _gsta = gdb_sym(_gv.get("sta"))
            _rlen = gb1(_gv.get(_rlex))      # 记录块长(见 `_rlex` 那两行); 读不到是 None, 不当 0
            # 守卫那两个字节组的判法照抄原文(`:3611-3614`): 头有值(非 0x00/0xFF) 且 尾为空(0x00/0xFF)。
            # ⚠ 四个字节**读不到时不能当 0** —— 0x00 在原文里是**有意义的值**("空"), 当 0 会让
            #   "有头无尾"凭空成立。读不到 ⇒ `_known=None` ⇒ 这一段记"本次没做成"。
            _known = all(_x is not None for _x in (_gd, _gm, _gd2, _gm2))
            _gopen = bool(_known and ((_gd not in (0, 0xFF)) or (_gm not in (0, 0xFF)))
                          and (_gd2 in (0, 0xFF)) and (_gm2 in (0, 0xFF)))
            _gneed = "TRUE" if _gopen else "FALSE"
            _gsite, _gsv = (bp_wre, wre_vars) if _gopen else (bp_wrs, wrs_vars)
            # ⚠ 只有**读到了名字**才判"注错了 sta"; 读不到(被优化掉/这一停没有它的位置)不算 ——
            #   否则会白跑一趟补注, 而打印出来的理由是编的。
            if (_rg or {}).get("ok") is True and _known and _gsta in ("TRUE", "FALSE") \
                    and _gsta != _gneed:
                # 这一趟注的 `sta` 不是守卫要的那个 ⇒ 它在 `:3616`/`:3623` 当场 return ⇒ 本次不写库。
                # **这不是"固件不落库"**: 换守卫要的那个再跑一趟(所需的 `state[i]` 也已按下面对齐)。
                runlog.emit("text", "      守卫行: sta=%s, 而 buff 四字节(buff[3]=%s buff[4]=%s buff[89]=%s "
                      "buff[90]=%s)判出『有头无尾』=%s ⇒ 这一支要的是 sta=%s —— 上一趟被守卫当场"
                      "打回, 改注 %s 再跑一趟" % (_gsta, _gd, _gm, _gd2, _gm2, _gopen, _gneed, _gneed), channel='A')
                # 注 sta=TRUE 走「记录结束」(:3653)时要 `state[i]=FALSE`(否则 `:2004` 每拍把计时清零);
                # 注 sta=FALSE 走「记录开始」(:3634)时要 `state[i]=TRUE` —— 两张表(`inj_heal` /
                # `inj_on_fast`)各自把这一半也钉好了, 这里只按守卫要的 sta 选表。
                _rg = land(bp_judge, spec["inj_heal"] if _gopen else spec["inj_on_fast"],
                           _gsite, _gsv,
                           "断[A] 补完落库: 注守卫要的 sta=%s ⇒ 等写库口 %s"
                           % (_gneed, breakpoint.text(_gsite)))
                runlog.emit("text", "      断[A] 补完落库那一趟: ok=%s | %s"
                      % ((_rg or {}).get("ok"), (_rg or {}).get("detail") or "-"), channel='A')
            _r2 = reads(ser, wait=wait, quiet=True)
            if _r2.get(1) is not None:
                rows0 = _r2
                seq0 = _r2[1]["seq"]
            _closed = bool(rows0.get(1) and rows0[1].get("t_end"))
            if _gopen and not _closed:
                # 守卫说要写尾段、串口却说这一行还没结束 —— 两条通道打架时**先让写盘与读回各走完
                # 一轮再判**, 不拿"刚写完那一刻的读回"当终值。
                time.sleep(wait)
                _r3 = reads(ser, wait=wait, quiet=True)
                if _r3.get(1) is not None:
                    rows0 = _r3
                    seq0 = _r3[1]["seq"]
                _closed = bool(rows0.get(1) and rows0[1].get("t_end"))
            _gwhy = ("守卫行 %s 读到 buff[3]=%s buff[4]=%s buff[89]=%s buff[90]=%s ⇒ 『有头无尾』=%s, "
                     "该支要 sta=%s, 当时 `sta=%s`" % (breakpoint.text(bp_guard), _gd, _gm, _gd2, _gm2,
                                                       _gopen, _gneed, _gsta))
            # 三态归因: 按**守卫自己看见的输入**算它该不该写、该写哪一支, 再拿串口读回对。固件的账只
            # 在"守卫该放行、写库口也走到了, 而串口读回说没落"时才算 —— 且那时才是两条通道打架。
            if not _known or (_rg or {}).get("ok") is not True:
                _h_ok = None
                _h_why = "这一次没读到守卫的输入 —— %s" % ((_rg or {}).get("detail") or "没停到守卫行")
            elif _gopen:
                # 守卫放行了 `sta=TRUE` ⇒ 走「记录结束」支 ⇒ 紧接着那一句是
                # `:3653 Write_RecdData(id, &buff[86], off=86, len=86, g_EventSec[idx])`。
                # **这一笔落不落得下去, 是算得出来的**: `Write_RecdData` 开头第一道守卫
                # (`Platform/RecdData.c:566`) 就是 `off + len > TAB_Recd[id].len ⇒ return FALSE`,
                # 而它两个操作数这会儿都在手里(记录块长见 `_rlex`)。别再让这一段止步于
                # "串口读回没变" —— 那读起来像"固件不落库", 说不出是哪一步拦的。
                _woff, _wlen = 86, 86
                if _rlen is None:
                    _h_ok = None
                    _h_why = ("%s ⇒ 落「记录结束」支, 但记录块长(`%s`)这一次没读到 ⇒ 那一笔过不过得了 "
                              "`Write_RecdData` 的越界守卫算不出来 —— 本次不据此判固件; 串口读回结束=%s"
                              % (_gwhy, _rlex, rows0[1]["t_end"] or "(未结束)"))
                elif _woff + _wlen > _rlen:
                    _h_ok = False
                    # ⚠ 这一支写不进去**有两处拦着, 两处都已落实**(别只报一处: 只报①会让人以为把②修了
                    #   就好, 只报②会让人以为①没发生 —— 而实测是 `:3653` 这个写库口**一次都没被执行过**,
                    #   正是①该负责的那一段):
                    #   ① `:3652 Get_RecdData(&buff[92], 0)` 里头 `Copy_Data(pBuff, g_EngyData, 80)`
                    #      要写 `buff[92..171]`, 而这条记录块只有 `_rlen` 字节 ⇒ 越界, 正压到 `push`
                    #      存下的 `{r4,r5,r6,lr}` 上(`_probe_wre_gap.py` 记了这段离线核对)。
                    #   ② 就算走到了 `:3653`, `off+len=86+86=172 > _rlen` ⇒ `Write_RecdData` 拒绝。
                    _h_why = ("%s ⇒ 落「记录结束」支。这一支写不进去, 本固件上**两处**拦着: "
                              "① 它先做 `:3652 Get_RecdData(&buff[92], 0)` —— 里头是 "
                              "`Copy_Data(pBuff, g_EngyData, 80)`, 要写 `buff[92..171]`, 而 `buff` 连同"
                              "这条记录块只有 %d 字节 ⇒ 越界 %d 字节, 正压在 `push` 存下的 "
                              "`{r4,r5,r6,lr}` 上; ② 就算走到 `:3653 Write_RecdData(id, &buff[%d], "
                              "off=%d, len=%d, g_EventSec[idx])`, 也是 `off+len=%d > %d` ⇒ 在 "
                              "`Platform/RecdData.c:566` 的越界守卫上 `return FALSE`。两处都在源码与镜像上"
                              "落实(见本函数 docstring 的 `bp_guard` 那条) ⇒ 这一笔**写不进记录区**是"
                              "**固件缺陷**, 不是本次没补; 串口读回结束=%s"
                              % (_gwhy, _rlen, 171 - (_rlen - 1), _woff, _woff, _wlen,
                                 _woff + _wlen, _rlen, rows0[1]["t_end"] or "(未结束)"))
                else:
                    _h_ok = bool(_closed)
                    _h_why = ("%s ⇒ 落「记录结束」支, 期望旧行的结束时刻由空变有值; 记录块长=%d, "
                              "`off+len=%d` 过得了越界守卫 ⇒ 这一笔该写得进去; 串口读回结束=%s"
                              % (_gwhy, _rlen, _woff + _wlen, rows0[1]["t_end"] or "(未结束)"))
            else:
                # 守卫看见的不是"有头无尾" ⇒ 这一段的**前提**(黑盒基线说有头无尾、故该补完)在
                # 守卫那一侧不成立。要么两者不是同一行(`Read_RecdData` 的 `lst` 与黑盒读的不是一条),
                # 要么 `RecdData.c:510` 把 buff 清成了 0x00。**都不许据此判固件** —— 记本次没做成,
                # 并把守卫的四个字节原样留下, 让下一趟拿它对齐"守卫读的是哪一行"。
                _h_ok = None
                _h_why = ("%s ⇒ 守卫**不认为**上一行有头无尾, 于是它只放行「记录开始」支; 而黑盒读回的"
                          "是『有头无尾』⇒ **两条通道看见的不是同一行**(或 `RecdData.c:510` 的 "
                          "`lst > num` 把 buff 清成了 0x00)。本次不据此判固件。" % _gwhy)
            _healed = bool(_h_ok)
        add("参考: 基线最新一条%s记录**有头无尾**(上一次跑中断留下) —— %s"
            % (_name, "已补完" if _healed else "本次没补"), _h_ok,
            "%s; 序号=%s 发生=%s 结束=%s" % (_h_why, seq0, rows0[1]["t_start"] or "-",
                                            rows0[1]["t_end"] or "(未结束)"))

    # ---- pre-flight: 先弄清"该支在本台启不启用", 再让否定期望段跑 ----
    # 为什么必须排在否定期望段**之前**: 依靠注入造出触发条件的那几段(9-2 的 ④),
    # 在该支被 `:1923 if (limit != 0)` 关掉时会"注入照写、调用点照旧走不到" ⇒ `inject_miss`
    # 报 `ok=True` —— 可它证的是"没触发就不落库"(任何能跑的固件都成立), **不是固件对**。
    # 先把门槛读出来, 那几段才能据实记 `None`(本台证不了) 而不是假通过。
    # 读法用 `wait_hit`: 停 `bp_judge` 时 `limit` 已被 :1882/:1898 填过, `:1882` 那句在
    # ~1 Hz 的秒心跳里执行一次, 等几秒必到; 读不到就老实返回 None(下面据 None 判 `_branch_off`)。
    pre = None
    if have_wb and hit is not None:
        pre = hit(bp_judge, 6.0, vars=judge_vars,
                  label="断[A] pre-flight: 停 %s 读 %s(判该支在本台启不启用)"
                        % (breakpoint.text(bp_judge), spec.get("limit_field") or "参数区门槛"),
                  crit=None)
        if pre is not None:
            runlog.emit("text", "      pre-flight 停 %s: ok=%s | %s"
                  % (breakpoint.text(bp_judge), pre.get("ok"), pre.get("detail")), channel='A')
            runlog.emit("text", "      停时读到: %s" % (pre.get("vars") or {}), channel='A')

    # 门槛读回 0 ⇒ `:1923 if (limit != 0)` 常假, 该支整段被跳过。**不是固件错, 是本台证不了**
    # (要证须先写参数区, 而参数区受 Cmp_CompFlag 的 CRC 每秒复检; 走 645 写参又会动表参数)。
    _lv = gdb_ints(((pre or {}).get("vars") or {}).get(spec.get("limit_field")) or "") \
        if spec.get("limit_field") else []
    _branch_off = bool(_lv) and _lv[0] == 0
    if _lv:
        runlog.emit("text", "      参数区 %s 读回 %s ⇒ 该支%s"
              % (spec["limit_field"], _lv[0], "**在本台不启用**" if _branch_off else "在本台启用"), channel='A')

    # 各否定期望段的窗口秒数: 现查**驱动入参**, 不写第二份。
    # ⚠ `sample_gap`(稳态那一条)**必须 ≥ 该事件的去抖秒数** —— 由 pre-flight 现读的参数现算。
    #   理由: 稳态下去抖计时照样在累加(`:2019`), `g_EventSta[idx]` 与 `state[i]` 一旦不相等,
    #   累到 `delay` 就会走 `Recd_OverLoad` 调用点; 故"调用点不该被走到"只在**窗口跨过一整个
    #   `delay`** 时才证得了。窗口短于 `delay` 时它必然"没命中", 而那**不是**固件对的证据 ——
    #   2026-09-20 实测: 40s 窗口对着 57s 的去抖, 记了一条 `:2004` 明明没在复位的 PASS。
    _dly_gap = _ovl_dly_expect(((pre or {}).get("vars") or {}).get(spec.get("dly_field"))) \
        if spec.get("dly_field") else None
    _WIN = {"sample_gap": max(sample_gap, _dly_gap + 15.0) if _dly_gap else sample_gap,
            "jump_timeout": jump_timeout, "nat_timeout": nat_timeout}

    # ---- 各否定期望段: 判据不成立的这段时间里, bp_call 一次都不该被走到 ----
    # 单张段表驱动(spec["neg_legs"]): 5-2 只有"稳态"一条; 9-2 另有"反向标志位为 0 时过门槛"一条。
    # ⚠ 每段都配一次串口复核(序号不推进) —— 两条通道都要看, 别只留白盒那半。
    for _nl in spec["neg_legs"]:
        _n_crit, _n_txt, _n_inj = _nl["crit"], _nl["txt"], _nl["inj"]
        _n_fal = _nl["falsify"]
        _n_secs = _WIN[_nl["win"]]           # 未知窗口名 ⇒ KeyError, 当场炸(静默取默认值是不行的)
        # 该段靠注入造触发条件、而该支在本台不启用 ⇒ 这一趟证不了任何事(见 pre-flight 那段)。
        _n_skip = _n_inj is not None and _branch_off
        _n_rec = None
        if _n_skip:
            _n_why = ("**本台证不了**: %s 读回 0 ⇒ `:1923 if (limit != 0)` 常假、该支整段被跳过 "
                      "⇒ 注入造不出触发条件, 这一趟只会得到『没触发所以没落库』—— 那不是固件对的证据。"
                      "要证须先写参数区" % spec["limit_field"])
            runlog.emit("text", "      !! 否定期望段(%s) 本次不做: %s" % (_n_txt, _n_why), channel='A')
        elif have_wb:
            if _n_inj is None:
                _n_rec = neq(bp_call, _n_secs, vars=("i", "delay"),
                             label="断[A] 否定期望: %s: %.0fs 内 %s(Recd_OverLoad 调用点)"
                                   "**不该**被走到" % (_n_txt, _n_secs, breakpoint.text(bp_call)),
                             crit=_n_crit, falsify=_n_fal)
            else:
                _n_rec = inj(bp_judge, _n_inj, watch=bp_call, watch_vars=("i", "delay"),
                             at_vars=judge_vars, timeout=_n_secs,
                             label="断[A] 否定期望: %s: 停 %s 注入后等 %.0fs, %s"
                                   "**不该**被走到"
                                   % (_n_txt, breakpoint.text(bp_judge), _n_secs,
                                      breakpoint.text(bp_call)),
                             crit=_n_crit, falsify=_n_fal)
        else:
            time.sleep(_n_secs)
        rows_n = reads(ser, wait=wait, quiet=True)
        _seq_n = (rows_n.get(1) or {}).get("seq")
        if _n_skip:
            add("断[A] 否定期望 —— %s ⇒ Recd_OverLoad 调用点未被走到" % _n_txt, None, _n_why,
                crit=_n_crit, obs=judge.DEBUG,
                falsify="不做这一次时无从判 —— 本记录不作为固件证据")
        elif _n_rec is not None:
            runlog.emit("text", "      断[A] 否定那一趟(%s): ok=%s | %s"
                  % (_n_txt, _n_rec.get("ok"), _n_rec.get("detail")), channel='A')
            for _ln in (_n_rec.get("injects") or []):
                runlog.emit("text", "      注入账: %s" % _ln, channel='A')
            add("断[A] 否定期望 —— %s ⇒ Recd_OverLoad 调用点未被走到" % _n_txt,
                _n_rec.get("ok"), _n_rec.get("detail") or "没做成 —— 未证",
                crit=_n_crit, obs=judge.DEBUG, falsify=_n_fal)
        else:
            add("断[A] 否定期望 —— %s" % _n_txt, None,
                "没有调试会话(或用户指定只做黑盒)⇒ 白盒这一次没做成",
                crit=_n_crit, obs=judge.DEBUG,
                falsify="不做这一次时无从判 —— 本记录不作为固件证据")
        add("串口 否定期望 —— %s ⇒ %s记录未新增" % (_n_txt, _name),
            (None if _n_skip else (_seq_n == seq0))
            if _seq_n is not None else None,
            "序号 %s → %s%s" % (seq0, _seq_n, "" if _seq_n is not None else "(本轮读不回 ⇒ 没做成)"),
            crit=_n_crit, falsify=_n_fal)

    # ---- ① ⑤ 发生·自然去抖: 停 bp_judge 只注判据那几样, 等 :2021 读 i/delay ----
    t_nat0 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True)) or t0
    _t_inj = time.time()
    r_nat = None
    if have_wb and not _branch_off:
        _lab_nat = ("断[A] %s ⇒ 自然去抖满后等 %s(Recd_OverLoad 调用点, 读 i/delay)"
                    % (spec["on_txt"], breakpoint.text(bp_call)))
        _fal_nat = ("判据成立后不去抖落库(移位/计时那两段不通)⇒ 注入后走不到 %s"
                    % (breakpoint.text(bp_call)))
        if hold is not None:
            # ⚠ 这一支**必须逐拍重注**: 判据条件每周期被数据通路刷回(见段头「触发通道」),
            #   单次注入只成立一拍, 而去抖要几十拍 —— 回退到 `inj` 的那条路在本台面攒不满。
            r_nat = hold(bp_judge, spec["inj_on"], EVT_HOLD_TICKS,
                         at_vars=judge_vars, watch=bp_call, watch_vars=call_vars,
                         watch_timeout=EVT_HOLD_WATCH,
                         budget=max(nat_timeout, EVT_HOLD_BUDGET),
                         label=_lab_nat)
            if r_nat is not None:
                r_nat["crit"], r_nat["falsify"], r_nat["name"] = "①", _fal_nat, _lab_nat
        else:
            runlog.emit("text", "      !! 本次没给 `hold`(逐拍重注)⇒ 回退到单次注入 —— 而本支的判据条件每周期被"
                  "数据通路刷回原值, 单次注入攒不满去抖, 这一趟只会得到『没走到判据断点』。"
                  "那不是固件没落库的证据。", channel='A')
            r_nat = inj(bp_judge, spec["inj_on"], watch=bp_call, watch_vars=call_vars,
                        at_vars=judge_vars, timeout=nat_timeout, label=_lab_nat,
                        crit="①", falsify=_fal_nat)
            # ⚠ **没走进判据断点这一半, 不许记成 FAIL** —— 2026-09-18 立的规矩, 起因是 9-2 / 9-3
            #   两个脚本漏给了 `wb["hold"]`, 那两趟正是走这条路: 上面那行警告已经写明"那不是固件
            #   没落库的证据", 可下面仍按 `crit="①"` 记了 FAIL, 于是账本里躺着一条**归错人**的结论
            #   (5-2 那一趟有 `hold`、① 同样是 FAIL, 两条看着一模一样, 没人分得出来)。
            #   口径与 judge 模块头一致: **证不了 ≠ 证不过** ⇒ 这里改成"没做成"(ok=None)。
            #   反向不对称是**有意**的: 单次注入**走到了**断点 —— 那是硬证(条件成立过、去抖满、降到了
            #   调用点), 照样算 ① 满足; 只有"没走到"才不可归因。
            if r_nat is not None and r_nat.get("ok") is False:
                r_nat["ok"] = None
                r_nat["detail"] = ("单次注入只成立一拍、攒不满去抖 ⇒ 没走到判据断点; 本趟没给 `hold`"
                                   " ⇒ 库按『没做成』记账(**不是固件没落库的证据**) · 原记录: %s"
                                   % (r_nat.get("detail") or ""))
    _t_trip = time.time()
    t_nat1 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
    # ⚠ `inject_hit` 交回来的是 **judge 记录**(`common/judge.rec`), 键只有
    #   `name/ok/detail/crit/obs/falsify/trig` —— **没有 `hit`**。判"命中没有"只认 `ok` 三态。
    _delay_txt = ((r_nat or {}).get("vars") or {}).get("delay")
    _i_txt = ((r_nat or {}).get("vars") or {}).get("i")
    _i_nums = gdb_ints(_i_txt)
    # ⚠ 停在**调用点**读到的是 `i` —— 那是**循环计数器**(0..8), **不是事件号**: `:2021` 调的是
    #   `Recd_OverLoad(EV_OverLoadA+i)`。事件的真相 = `EV_OverLoadA + i`。
    #   **2026-09-18 实测栽过**: 这一处早先写成 `gdb_ints(_i_txt) == [_idx]`(拿循环计数器直接比
    #   事件号), 于是 5-2 / 9-2 / 9-3 三个子项**各记一条归错人的 FAIL** —— 日志里读回的 `i=0`(过载)
    #   与 `i=3`(反向 24−21) 全是对的, 错的是判据。库内凡"在调用点读 i"的地方都得加这个基址。
    _i_at = [spec["loop_base"] + n for n in _i_nums] if _i_nums else []
    _dlyf_txt = ((r_nat or {}).get("at_vals") or {}).get(spec["dly_field"])
    _dly_hope = _ovl_dly_expect(_dlyf_txt)
    _dly_got = gdb_ints(_delay_txt)
    # 参数为 0 ⇒ `:1923 if (limit != 0)` 那一判定常闭, 该支整个不启用 —— 这不是"固件错", 是**本台证不了**
    # (要证须先写参数区, 而参数区受 Cmp_CompFlag 的 CRC 每秒复检、走 645 写参又会动表参数)。
    # `_branch_off` 已由 pre-flight 定过; 这里只兜底 —— pre-flight 没跑(调用方没给 `hit`,
    # 或本次没会话)时, 从"发生那一停"的对照值里补看一眼, 好让 `details` 里的"本台证不了"照实写。
    # ⚠ 兜底只补 `details`, **补不了否定期望段** —— 那几段在 pre-flight 之前就跑了。
    if not _lv and spec.get("limit_field"):
        _lv = gdb_ints(((r_nat or {}).get("at_vals") or {}).get(spec["limit_field"]) or "")
        _branch_off = bool(_lv) and _lv[0] == 0
    if r_nat is not None:
        runlog.emit("text", "      断[A] 发生那一趟: ok=%s | %s" % (r_nat.get("ok"), r_nat.get("detail")), channel='A')
        runlog.emit("text", "      停时读到: %s" % (r_nat.get("vars") or {}), channel='A')
        _ins = r_nat.get("injects") or []
        # 逐拍重注有**几十条**注入账 —— 全打会把这一趟的证据淹掉, 全吞又丢了证据。取头尾各几条
        # + 总数: 「条件被每一拍重按一遍」这件事由头尾 + 条数就能看清(条数本身就是"按了几拍")。
        _show = _ins if len(_ins) <= 12 else \
            _ins[:4] + ["…(逐拍重注: 中间 %d 条省略)" % (len(_ins) - 6)] + _ins[-2:]
        for _ln in _show:
            runlog.emit("text", "      注入账: %s" % _ln, channel='A')
        _vl = r_nat.get("vals_log") or []
        if len(_vl) > 1:
            runlog.emit("text", "      逐拍读数(共 %d 拍): 第 1 拍 %s | 末拍 %s"
                  % (len(_vl), _vl[0], _vl[-1]), channel='A')
        runlog.emit("text", "      注入前那一停读到: %s" % (r_nat.get("at_vals") or {}), channel='A')
        add("断[A] 判据成立 + 去抖满 ⇒ 执行到 Recd_OverLoad 调用点(:2021), 且本次命中的正是 %s" % _txt,
            (r_nat.get("ok") if r_nat.get("ok") is not True
             else (_i_at == [_idx] if _i_at else None)),
            "%s; 循环计数器 i=%s ⇒ 事件号 EV_OverLoadA+i = %s(应为 %d —— 该调用点在 "
            "for(i=0;i<9;i++) 里, 9 个事件共用)"
            % (r_nat.get("detail") or "没命中 —— 未证", _i_txt,
               ("[%s]" % ", ".join(str(x) for x in _i_at)) if _i_at else "读不到", _idx),
            crit="①", obs=judge.DEBUG,
            falsify="判据成立也不落库(去抖不满 / 移位那一段不通)⇒ 不会停在 %s" % breakpoint.text(bp_call))
        # ⑤ 的期望值由 `_ovl_dly_expect` 按**停点处现读**的参数现算 —— 不是写死一个数。
        # ⚠ `delay` 是 `Chk_OverLoad` 的**局部量**, 编译器在 `:2021` 那一停上不保证留得下位置
        #   (2026-09-20 实跑读回来是空的) ⇒ 只认那一个变量的话, 这一条会一直挂在"没做成"。
        #   故补一条**同量的另一路测量**: 发生那一趟注的是判据条件、**没有**注 `g_EventTmr`,
        #   计时是固件自己从 0 累上去的(稳态下 `g_EventSta==state` ⇒ `:2004` 每拍清零, 故起点是 0);
        #   停到调用点的那一拍正是 `++g_EventTmr >= delay` 第一次成立的那一拍 ⇒ **命中拍数 = delay**。
        #   两条证据各自独立(一条读变量、一条数拍), 有一即可判, 两条都在就互相印证。
        _dly_ticks = (r_nat or {}).get("at_hit")
        if _dly_got and _dly_hope is not None:
            _dly_ok = _dly_got[0] == _dly_hope
        elif _dly_ticks and _dly_hope is not None and r_nat.get("ok") is True:
            _dly_ok = _dly_ticks == _dly_hope
        else:
            _dly_ok = None
        add("断[A] 去抖秒数 = clamp(%s − %d, ≥ %d): 读回 delay=%s / 停到调用点的拍数=%s, "
            "按停点处 %s=%s 现算应为 %s"
            % (spec["dly_field"], EVT_C_EVEFLT, EVT_C_EVDLY, _dly_got or "读不到",
               _dly_ticks if _dly_ticks else "读不到", spec["dly_field"], _dlyf_txt, _dly_hope),
            _dly_ok,
            "delay=%s; 本趟没注 Tmr ⇒ 拍数即去抖拍数(墙钟 注入→命中 = %.1fs)"
            % (_delay_txt, _t_trip - _t_inj),
            crit="⑤", obs=judge.DEBUG,
            falsify="固件不减 C_EveFlt / 不按 TAB_RecdId[idx].dly 取参 / 不钳 C_EveDly "
                    "⇒ 读回的 delay(或命中拍数)与现算值不同")
    else:
        _why_no = ("没有调试会话(或用户指定只做黑盒)⇒ 注入观测这一次没做成"
                   "(注入没有可降级的黑盒替身)")
        if _branch_off:
            _why_no = ("**该支在本台不启用**: %s 读回 0 ⇒ `:1923 if (limit != 0)` 常假, "
                       "该支整段被跳过 ⇒ 注入造不出 `state[%d]`。这不是固件错, 是**本台证不了** —— "
                       "要证须先写参数区(受 Cmp_CompFlag 的 CRC 每秒复检; 走 645 写参会动表参数)"
                       % (spec["limit_field"], _idx))
        add("断[A] 判据成立 ⇒ 执行到 Recd_OverLoad 调用点", None, _why_no,
            crit="①", obs=judge.DEBUG,
            falsify="不做这一次时无从判 —— 本记录不作为固件证据")
        add("断[A] 去抖秒数 = clamp(%s − %d, ≥ %d)" % (spec["dly_field"], EVT_C_EVEFLT, EVT_C_EVDLY),
            None, _why_no, crit="⑤", obs=judge.DEBUG,
            falsify="不做这一次时无从判 —— 本记录不作为固件证据")

    # ---- ① ③ 串口: 序号推进 + 新行未结束 + 时标落在窗口 ----
    t_after = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
    rows2 = reads(ser, wait=wait)
    by2 = rows_by_seq(rows2)
    new_seqs = sorted(s for s in by2 if s > seq0)
    seq_new = new_seqs[-1] if new_seqs else None
    add("串口 %s序号推进(新落「发生」行)且新行未结束" % _name,
        None if not by2 else (bool(new_seqs) and by2[seq_new]["t_end"] is None),
        "序号 %s → %s(新行 %s; 新行结束时刻=%s)"
        % (seq0, (rows2.get(1) or {}).get("seq"), new_seqs or "无",
           (by2[seq_new]["t_end"] if seq_new else "-") or "(未结束)"),
        crit="①",
        falsify="固件不在去抖满后落『发生』⇒ 序号不推进 / 新行结束时刻不为空")
    add("串口 新「发生」行的发生时刻落在本次窗口(=当时表钟)",
        lp_in_window(by2[seq_new]["t_start"] if seq_new else None,
                      t_nat0, clock_add(t_after or t_nat0, 15)),
        "发生时刻=%s; 窗口=[%s, %s+15s]" % (by2[seq_new]["t_start"] if seq_new else None,
                                            t_nat0, t_after or t_nat0),
        crit="③",
        falsify="时标取的不是当时表钟(Get_MeterTime 写错偏移 / 用了旧时间)⇒ 落窗外")

    # ---- ② 恢复·跳时: 停 bp_judge 注 OFF + Tmr, 等 :3653(「记录结束」支写库位置) ----
    t_inj2 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True)) or t_after or t0
    r_end = None
    if have_wb:
        r_end = land(bp_judge, spec["inj_off_fast"], bp_wre, wre_vars,
                     "断[A] 注入 %s(判据翻假)并把 g_EventSta[%d] 钉在 TRUE(否则 :2004 每拍把计时清零)"
                     "⇒ 等「记录结束」写库位置 %s"
                     % (spec["off_txt"], _idx, breakpoint.text(bp_wre)))
    t_inj2b = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
    if r_end is not None:
        runlog.emit("text", "      断[A] 恢复那一趟: ok=%s | %s" % (r_end.get("ok"), r_end.get("detail")), channel='A')
        runlog.emit("text", "      停时读到: %s" % (r_end.get("vars") or {}), channel='A')
        for _ln in (r_end.get("injects") or []):
            runlog.emit("text", "      注入账: %s" % _ln, channel='A')
        runlog.emit("text", "      注入前那一停读到: %s" % (r_end.get("at_vals") or {}), channel='A')
        _eidx = (r_end.get("vars") or {}).get("idx")
        # ⚠ **没命中 = 这一次没证成, 不是固件没动**: 注入按不按得住、守卫放不放行, 都在固件之外。
        #   此前这里没命中记 FAIL 并写"固件仍未动" —— 那是拿台面的账记固件(§24)。写库口这一路
        #   **只有命中**时才谈得上"固件走到了哪一支"; 没命中记 `None`, 本判据的账由串口那两条认领。
        add("断[A] 判据翻假 ⇒ 落到「记录结束」写库位置(:3653), 且写的 idx 正是 %s" % _txt,
            (None if r_end.get("ok") is not True
             else (gdb_ints(_eidx) == [_idx] if gdb_ints(_eidx) else None)),
            "%s; %s; idx=%s id=%s(应为 %d)"
            % (r_end.get("detail") or "没命中 —— 未证",
               "写库口没命中 ⇒ 本次没证成(按不按得住、放不放行都在固件之外), 不据此判固件"
               if r_end.get("ok") is not True else "写库口命中",
               _eidx, (r_end.get("vars") or {}).get("id"), _idx),
            crit="②", obs=judge.DEBUG,
            falsify="固件不走『记录结束』支, 或写的是别的事件号(idx≠%d)⇒ 不会停到 %s / idx 不匹配"
                    % (_idx, breakpoint.text(bp_wre)))
    else:
        add("断[A] 判据翻假 ⇒ 恢复写库", None,
            "没有调试会话(或用户指定只做黑盒)⇒ 白盒这一次没做成", crit="②", obs=judge.DEBUG,
            falsify="不做这一次时无从判 —— 本记录不作为固件证据")

    # ---- ② ③ 串口: 上一行的结束时刻被补上, 序号不推进 ----
    rows3 = reads(ser, wait=wait)
    by3 = rows_by_seq(rows3)
    _row_new = by3.get(seq_new) if seq_new is not None else None
    _t_end_new = (_row_new or {}).get("t_end")
    _win3 = (t_inj2, clock_add(t_inj2b or t_inj2, 12))
    add("串口 『发生』行(序号=%s)的结束时刻被补上 = 落了「恢复」一笔(未新开行)" % seq_new,
        None if _row_new is None else (_t_end_new is not None and lp_in_window(_t_end_new, *_win3)),
        "结束时刻=%s; 注入窗口=[%s, %s+12s]" % (_t_end_new or "(未结束)", _win3[0], t_inj2b or t_inj2),
        crit="②",
        falsify="固件不把结束时刻补进上一行(或另开一行)⇒ 该行结束时刻仍为空 / 序号多推进一次")
    # ⚠ 这一条**只在『发生』那一行确实落了**的时候才成立:`seq_new is None` / 那一行读不回时,
    #   "最大序号没变"是**空判**(什么都没落当然没变)。2026-09-20 实跑里它就是这么记了一条 PASS ——
    #   而那一趟一个字节都没落库。空判的 PASS 比 FAIL 更难查, 故没有立足点时记 `None`。
    add("串口 序号在「恢复」后不推进(恢复不新开一行)",
        None if (_row_new is None or not by3) else (max(by3) == seq_new),
        "最大序号 %s(恢复后应与发生后同为 %s)%s"
        % (max(by3) if by3 else "-", seq_new,
           "" if _row_new is not None else " —— 『发生』那一行没落/读不回 ⇒ 本判据无立足点"),
        crit="②",
        falsify="恢复也新开一行 ⇒ 最大序号再推进一格")
    add("串口 新「发生」行的结束时刻落在本次窗口(=当时表钟)",
        lp_in_window(_t_end_new, *_win3),
        "结束时刻=%s; 窗口=[%s, %s+12s]" % (_t_end_new or "(未结束)", _win3[0], t_inj2b or t_inj2),
        crit="③",
        falsify="结束时刻取的不是当时表钟(Get_MeterTime 写错偏移)⇒ 落窗外")

    # ---- ① (④) 发生·跳时: 停 bp_judge 注 ON + Tmr, 等 :3634 ----
    r_start = None
    if have_wb:
        r_start = land(bp_judge, spec["inj_on_fast"], bp_wrs, wrs_vars,
                       "断[A] 再注入 %s(判据复真)并把 g_EventSta[%d] 钉在 FALSE(否则 :2004 每拍把计时清零)"
                       "⇒ 等「记录开始」写库位置 %s%s"
                       % (spec["on_txt"], _idx, breakpoint.text(bp_wrs),
                          "(读 buff/g_EngyData)" if spec.get("snapshot") else ""))
    if r_start is not None:
        runlog.emit("text", "      断[A] 二次发生那一趟: ok=%s | %s" % (r_start.get("ok"), r_start.get("detail")), channel='A')
        _sv = r_start.get("vars") or {}
        runlog.emit("text", "      停时读到: idx=%s id=%s" % (_sv.get("idx"), _sv.get("id")), channel='A')
        for _ln in (r_start.get("injects") or []):
            runlog.emit("text", "      注入账: %s" % _ln, channel='A')
        runlog.emit("text", "      注入前那一停读到: %s" % (r_start.get("at_vals") or {}), channel='A')
        # ⚠ 同 ② 那条: 没命中 ⇒ `None`(本次没证成), 不记 "固件仍未动"。
        add("断[A] 判据复真 ⇒ 落到「记录开始」写库位置(:3634), 且写的 idx 正是 %s" % _txt,
            (None if r_start.get("ok") is not True
             else (gdb_ints(_sv.get("idx")) == [_idx] if gdb_ints(_sv.get("idx")) else None)),
            "%s; %s; idx=%s id=%s(应为 %d)"
            % (r_start.get("detail") or "没命中 —— 未证",
               "写库口没命中 ⇒ 本次没证成(按不按得住、放不放行都在固件之外), 不据此判固件"
               if r_start.get("ok") is not True else "写库口命中",
               _sv.get("idx"), _sv.get("id"), _idx),
            crit="①", obs=judge.DEBUG,
            falsify="固件不走『记录开始』支, 或写的是别的事件号 ⇒ 不会停到 %s / idx 不匹配"
                    % breakpoint.text(bp_wrs))
        if spec.get("snapshot"):
            # ④ 电量快照: 写库那一刻 buff[6..85] 应当**逐字节等于**固件那份 g_EngyData。
            #   ⚠ 两个量都是 `INT8U[]`, gdb 按**字符串字面量**印(不是 `{1,2,3}`)⇒ 必须用 `gdb_bytes`,
            #     拿 `gdb_ints` 抠会静默读出差一截的序列(见 `gdb_bytes` 的说明)。
            _bb = gdb_bytes(_sv.get("buff"))
            _be = gdb_bytes(_sv.get("g_EngyData"))
            _snap = _bb[6:86] if len(_bb) >= 86 else []
            _allzero = bool(_be) and not any(_be)
            add("断[A] ④a 「发生」一笔的电量快照取自 g_EngyData(写库那一刻 buff[6..85] 与之逐字节相同)",
                (_snap == _be) if (_snap and _be) else None,
                "buff[6..85] 长 %d / g_EngyData 长 %d; 两者%s; g_EngyData %s"
                % (len(_snap), len(_be), "逐字节相同" if (_snap and _snap == _be) else "不同或读不出",
                   "**全 0**(⇒ 本台『快照非空壳』那一半证不了)" if _allzero else "非全 0"),
                crit="④a", obs=judge.DEBUG,
                falsify="固件不把 g_EngyData 拷进记录正文(或拷到别的偏移)⇒ 那一段与它不同")
    else:
        add("断[A] 判据复真 ⇒ 发生写库", None,
            "没有调试会话(或用户指定只做黑盒)⇒ 白盒这一次没做成", crit="①", obs=judge.DEBUG,
            falsify="不做这一次时无从判 —— 本记录不作为固件证据")
        if spec.get("snapshot"):
            add("断[A] ④a 电量快照取自 g_EngyData", None,
                "没有调试会话(或用户指定只做黑盒)⇒ 白盒这一次没做成", crit="④a", obs=judge.DEBUG,
                falsify="不做这一次时无从判 —— 本记录不作为固件证据")

    # ---- ② 末段: 再落一次「恢复」, 让跑完的记录是完整的、g_EventSta[idx] = FALSE ----
    r_end2 = None
    if have_wb:
        r_end2 = land(bp_judge, spec["inj_off_fast"], bp_wre, wre_vars,
                      "断[A] 末段: 注入 %s 并把 g_EventSta[%d] 钉在 TRUE ⇒ 等「记录结束」写库位置 %s"
                      "(跑完记录完整、状态复位)"
                      % (spec["off_txt"], _idx, breakpoint.text(bp_wre)))
    t_last = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
    rows4 = reads(ser, wait=wait)
    by4 = rows_by_seq(rows4)
    if r_end2 is not None:
        runlog.emit("text", "      断[A] 末段恢复: ok=%s | %s" % (r_end2.get("ok"), r_end2.get("detail")), channel='A')
        # ⚠ 同 ② 那条: 没命中 ⇒ `None`。
        add("断[A] 末段恢复落到「记录结束」写库位置(:3653)",
            r_end2.get("ok") if r_end2.get("ok") is True else None,
            "%s; %s" % (r_end2.get("detail") or "没命中 —— 未证",
                        "写库口没命中 ⇒ 本次没证成, 不据此判固件" if r_end2.get("ok") is not True
                        else "写库口命中, 且写的 idx 是 %s" % (r_end2.get("vars") or {}).get("idx")),
            crit="②", obs=judge.DEBUG,
            falsify="固件不走『记录结束』支 ⇒ 不会停在 %s" % breakpoint.text(bp_wre))
    else:
        add("断[A] 末段恢复写库", None,
            "没有调试会话(或用户指定只做黑盒)⇒ 白盒这一次没做成", crit="②", obs=judge.DEBUG,
            falsify="不做这一次时无从判 —— 本记录不作为固件证据")

    # ---- crit=None 的参考记录(答不出 falsify, 不进判据计数, 只进日志) ----
    _o2 = by4.get(max(by4)) if by4 else None
    add("参考: 跑完最新一条%s记录的形状(末段停在「恢复」⇒ 应当是有头有尾)" % _name,
        None, "序号=%s 发生=%s 结束=%s" % ((_o2 or {}).get("seq"), (_o2 or {}).get("t_start") or "-",
                                          (_o2 or {}).get("t_end") or "(未结束)"))
    add("参考: 表钟在本次窗口内正常走时(记录时标可与之对拍)",
        None, "起=%s 末=%s" % (t0, t_last))
    if spec.get("snapshot"):
        add("参考(源码级, 与判据无关): Recd_OverLoad 的「记录结束」支有越界写 —— "
            "`INT8U buff[95]`(:3604; RecdData.h:280 = 55+40) 而 :3652 `Get_RecdData(&buff[92], 0)` "
            "按 :4228 `Copy_Data(pBuff, g_EngyData, 80)` 写 buff[92..171](越界 77 字节); "
            "另 :4222-4225 用了从未赋值的局部量 `i`", None,
            "证据 = 本项白盒那一段停 :3653 时读到的 buff 长度与 :4228 那次 Copy_Data 的常量; "
            "本项不修改、不据此下任何结论")

    if not have_wb:
        scope = "仅黑盒(用户指定)" if wb_waived else "仅黑盒(无调试会话)"
    else:
        scope = "黑盒+白盒"
    n_fail = sum(1 for r in recs if r["ok"] is False)
    n_tbd = sum(1 for r in recs if r["ok"] is None)
    runlog.emit("text", "===== %s事件: %d 条证据(FAIL=%d 没做成=%d)  [本次范围: %s] ====="
          % (_name, len(recs), n_fail, n_tbd, scope), channel='A')
    details = ["%s: %s" % (r["name"], r["detail"]) for r in recs]
    if not have_wb:
        details.append("未做: 断点观测(白盒) —— %s; 要证『发生/结束两条写库路径 / 去抖秒数%s』"
                       "需接 J-Link 重跑"
                       % ("用户本次指定只做黑盒" if wb_waived else "本次无调试会话",
                          " / 电量快照取自 g_EngyData" if spec.get("snapshot") else ""))
    if spec.get("snapshot"):
        details.append("未证: 电量快照『值等于当时真实电能』那一半 —— 要记录列解码器"
                       "(把 80 字节电量正文按列 OAD 解回六个电能): 本项只证它取自 g_EngyData")
    details.append("未证: 去抖秒数的**下钳位**那一支(%s ≤ %d ⇒ delay 被抬到 %d) —— "
                   "要改参数区; 参数区受 Cmp_CompFlag 的 CRC 每秒复检, 注入活不过一秒, 走 645 写参"
                   "又会动表参数 ⇒ 本台不建这一支"
                   % (spec["dly_field"], EVT_C_EVEFLT + EVT_C_EVDLY, EVT_C_EVDLY))
    if _branch_off:
        details.append("未证: **%s 整支**在本台不启用(%s 读回 0 ⇒ `:1923 if (limit != 0)` 常假) —— "
                       "不是固件错, 是台面参数为默认值; 要证须先写参数区" % (_name, spec["limit_field"]))
    if _rq == 0:
        details.append("未证(且**在本台证不了**): 『%s 的记录一定落着库』那一半 —— 本固件这一口的"
                       "**记录区容量 = 0**(%s), `Read_RecdData`(RecdData.c:448-455)直接 FALSE 且不写 pBuff、"
                       "`Write_RecdData` 同样出不去 ⇒ 一条都存不下; 而帧侧照样登着这个 OI, 读回是一段"
                       "**空区应答**而不是报错(别把『空』读成『固件不落库』)。判据算得对不对那半边不受影响"
                       "(判据行、去抖、调用点都照证)。要证这一半须先把 %s 改成非 0 重编固件。"
                       % (_name, spec.get("rec_quota_txt") or _rq, spec.get("rec_quota_txt") or "该容量宏"))
    return recs, details, scope




class EvtRun:
    """测量类事件(过载 / 功率反向)的**分段驱动**: 一个实例跑一趟, 每段一个方法。

    与 `_meas_event_roundtrip` 是**同一趟流程的两份写法** —— 那份一次调用跑完, 这份让脚本把顺序
    逐行写出来。每段的代码与那份逐字相同; 流程、四个断点各是什么、为什么逐拍重注、
    守卫行那一段的坑, 全部写在 `_meas_event_roundtrip` 的 docstring 里, 这里不重复。
    ⚠ **改一处必须同时改另一处** —— 两条路各给一份结论, 分叉了不会有人报。

    ⚠ 断点与变量元组由**脚本**递进构造函数, 库里不留第二份 —— 这是承重约定, 理由见
      `_meas_event_roundtrip` docstring 的「四个断点与四组变量由脚本递进来」那一段。

    段顺序(脚本里逐行调用; 顺序承重 —— 有头无尾守卫 :3611-3627 要求 发生 → 恢复 → 发生 → 恢复):
      `baseline` → `heal` → `preflight` → `neg_legs` → `happen_natural` → `ser_after_happen`
      → `recover_jump` → `ser_after_recover` → `happen_jump` → `recover_last` → `finish`

    `baseline()` 返回 False = 半途中止(表钟读不出 / 基线无对照): 那一趟的结论已经进了 `recs`,
    脚本**不要再往下走**, 直接把自己那段交给 `ctx.hold(...)`。
    """

    def __init__(self, ser, spec, wb=None, wb_waived=False, wait=3.0, sample_gap=40.0,
                 nat_timeout=150.0, jump_timeout=60.0,
                 bp_judge=None, bp_call=None, bp_wrs=None, bp_wre=None, bp_guard=None,
                 judge_vars=(), call_vars=(), wrs_vars=(), wre_vars=(), guard_vars=()):
        self.ser, self.spec, self.wait = ser, spec, wait
        self.sample_gap, self.nat_timeout, self.jump_timeout = sample_gap, nat_timeout, jump_timeout
        self.wb_waived = wb_waived
        self.bp_judge, self.bp_call = bp_judge, bp_call
        self.bp_wrs, self.bp_wre, self.bp_guard = bp_wrs, bp_wre, bp_guard
        self.judge_vars, self.call_vars = judge_vars, call_vars
        self.wrs_vars, self.wre_vars, self.guard_vars = wrs_vars, wre_vars, guard_vars

        self._name, self._idx = spec["name"], spec["idx"]
        self._txt = spec.get("idx_txt") or ("索引 %d" % self._idx)
        runlog.emit("text", "\n===== %s事件: 稳态对照 → 自然去抖发生 → 恢复 → 跳时发生/恢复 → 698 读回 ====="
              % self._name, channel='A')
        # ---- 记录区容量: 先摆出来。这一段是"落库那条路通不通"的**前提**, 排在所有段之前 ----
        # 容量 0 = 这个口被屏蔽: 存不进也读不出, 但帧侧照样报得出这个 OI(所以读回是"空区"不是报错)。
        # 不先说清的话, 后面那一串"没命中写库口 / 读回为空"会被读成固件不落库 —— 那是**归错人**。
        self._rq = spec.get("rec_quota")
        if self._rq is not None:
            _rq_txt = spec.get("rec_quota_txt") or "容量宏"
            if self._rq == 0:
                runlog.emit("text", "   !! 本台『%s』的**记录区容量 = 0**(%s) ⇒ 这条事件在本固件上**一条都落不了库**:" % (self._name, _rq_txt), channel='A')
                runlog.emit("text", "      `Read_RecdData`(RecdData.c:448-455)第一段就 `return FALSE` **且一个字节都不写 pBuff**;", channel='A')
                runlog.emit("text", "      `Write_RecdData` 同样出不去 ⇒ 后面『写库口没命中 / 698 读回为空』是**这个原因**, ", channel='A')
                runlog.emit("text", "      不是固件把判据算错了。⚠ 连带一处在 :3610:`Recd_OverLoad` 不查 Read_RecdData 的返回值, ", channel='A')
                runlog.emit("text", "      :3611 的守卫拿**未初始化的 buff**(95 字节局部数组)判『有头无尾』⇒ 何时早退看栈上残留。", channel='A')
                runlog.emit("text", "      判据里**判据那一半**(功率过门槛/去抖/调用点)照样证得了; 『落一定落着库』那半边要先把", channel='A')
                runlog.emit("text", "      %s 改成非 0 再编一版固件。" % _rq_txt, channel='A')
            else:
                runlog.emit("text", "   记录区容量: %s = %d 条 ⇒ 落库那条路**有位置可落**(不等于能落对 —— 那是下面各段的事)"
                      % (_rq_txt, self._rq), channel='A')
        self.recs = []

        # 进厂内: **读记录同样受 Chk_SafeMode 管**(见 `_meas_event_roundtrip` docstring) ——
        # 缺了这一步整种观测读空。
        app_ops.decoded(Meter.attach(ser).enter_factory())

        # 断点观测接线: 没有会话时两次注入全不做(注入没有可降级的黑盒替身), 但**要说全**。
        wb = wb or {}
        self.inj, self.neq, self.hit = wb.get("inj"), wb.get("neq"), wb.get("hit")
        self.hold = wb.get("hold")               # 逐拍重注(见段头「触发通道」); 给不出就回退到 `inj`
        self.have_wb = self.inj is not None and self.neq is not None
        if not self.have_wb and not wb_waived:
            runlog.emit("text", "   !! 本次无调试会话 → 断点观测(白盒)整体**未做**; 本次范围 = 仅黑盒"
                  "(对外行为可判, 内部指令路径 / 去抖秒数 / 电量快照未取证 —— 见 CLAUDE.md「凭什么算「真实测试」·两种观测」)", channel='A')
        elif not self.have_wb:
            runlog.emit("text", "   -- 本次**用户指定**只做黑盒(串口观测) ⇒ 断点观测(白盒)按指定不做(J 列须记明本次范围)", channel='A')

        # 逐段留在实例上的中间量(段与段之间靠它们接续; 都是"这一段测到的事实", 不是配置)
        self.t0 = self.seq0 = self.rows0 = self._b0 = None
        self._lv, self._branch_off, self._WIN = None, False, None
        self.seq_new, self.by2 = None, {}
        self.t_nat0 = self._t_inj = self.r_nat = self._t_trip = self.t_nat1 = None
        self.t_inj2 = self.r_end = self.t_inj2b = None
        self._row_new = self._t_end_new = self._win3 = None
        self.r_start = self.r_end2 = self.t_last = None
        self.by4 = {}

    # ---- 两个小口子: 读回与记账(原 `_meas_event_roundtrip` 里的 `reads` / `add`) ----
    def _reads(self, positions=(1, 2, 3), **kw):
        """本事件记录读回(`code`/`name` 由 spec 定, 调用处不再重复写一遍)。"""
        return read_overload_rows(self.ser, positions, code=self.spec["code"],
                                  name=self._name, **kw)

    def _add(self, label, ok, why, crit=None, falsify=None, obs=judge.SERIAL):
        """`ok` 三态: True 达成 / False 观察到不对 / **None 没做成**(没命中、没读到)。"""
        self.recs.append(rec(label, ok, why, crit=crit, obs=obs, falsify=falsify))
        runlog.emit("text", "   [%s] %s —— %s" % ({True: "PASS", False: "FAIL", None: "TBD"}[ok], label, why), channel='A')

    def _land(self, at, assigns, watch, watch_vars_, label):
        """**只需落地一拍**的那几段的注入: 逐拍重注 `EVT_LAND_TICKS` 拍, 等到 `watch` 就收工。

        逐拍重注的用处、以及"这四段注的 `g_EventTmr[idx]=56` 会被 `:2004` 在同一趟里清掉"这条坑,
        见 `_meas_event_roundtrip` docstring 的「白盒动作」那一段(段里也标了 ⚠)。
        """
        if self.hold is not None:
            return self.hold(at, assigns, EVT_LAND_TICKS, at_vars=self.judge_vars, watch=watch,
                             watch_vars=watch_vars_, watch_timeout=EVT_HOLD_WATCH,
                             budget=max(self.jump_timeout, EVT_HOLD_BUDGET), label=label)
        runlog.emit("text", "      !! 本次没给 `hold`(逐拍重注)⇒ 这四段回退到单次注入; 而单次注入的 "
              "`g_EventTmr[idx]` 会被 `:2004` 在同一趟里原样清掉 ⇒ 到不了写库口时**分不清**"
              "是固件没走那条路, 还是这一次注入刚好被清掉 —— 那不是固件没落库的证据。", channel='A')
        return self.inj(at, assigns, watch=watch, watch_vars=watch_vars_, at_vars=self.judge_vars,
                        timeout=self.jump_timeout, label=label)

    # ------------------------------------------------------------------
    # 段 1: 基线读(空记录区是合规起点, 不是故障)
    # ------------------------------------------------------------------
    def baseline(self):
        """读表钟 + 本事件最新一条 ⇒ `False` = 表钟读不出 / 基线无对照, 半途中止。"""
        # ⚠ **空记录区是合规的起点, 不是故障** —— 一块从没发生过过载的台面本来就一条都没有。
        #   旧写法把 `最新一条 is None` 一律当成"基线无对照, 中止", 于是这种台面**一帧都还没发就停**,
        #   而打印读起来像表有问题。现在按 `resolve_event_baseline` 三态分: 空区 ⇒ seq0=0 照跑。
        ser, wait = self.ser, self.wait
        self.t0 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
        # ⚠ 走本实例的 `_reads()` —— 它把 `code=spec["code"]` / `name=_name` 带齐。
        #   2026-09-18 实测栽过: 这一行原先写的是 `read_overload_rows(ser, (1, 2, 3), wait=wait)`,
        #   于是 `code` 取了默认值 **0x08(过载)** ⇒ **9-2 把过载的记录区当成了功率反向的基线**:
        #   日志里打出「功率反向 最新一条 序号=0 发生=2026-09-17 17:56:25 结束=(未结束)」,
        #   而那一条其实是**过载**的; 下一行的「有头无尾」体检据此发了一趟 heal, 注的是
        #   `g_EventSta[24]`(= 功率反向)去补一条 **9-2 自己区域里并不存在**的残行 ——
        #   守卫自然不放行, 那一趟白等 60s。总格那条路(`_reads`)是对的, 只有基线这一处漏了。
        self.rows0 = self._reads(wait=wait)
        self.seq0, _bwhy = resolve_event_baseline(ser, self.rows0, self.spec["code"], self._name,
                                                  chip=None, wait=wait) \
            if self.t0 else (None, "表钟读不出")
        if not self.t0 or _bwhy is not None:
            why = "%s(表钟=%s)" % (_bwhy or "基线无对照", self.t0)
            runlog.emit("text", "   !! %s" % why, channel='A')
            self.recs.append(rec("基线读取 ⇒ 中止", None, why, obs=judge.SERIAL))
            self.details = [why]
            self.scope = None
            return False
        self._b0 = self.rows0.get(1)
        if self._b0 is None:
            runlog.emit("text", "   基线: 表钟=%s | %s记录区**为空**(0 条)⇒ 这是干净起点, 第 1 条将由本次「发生」写下"
                  " (seq0=0, 真记录序号从 1 起)" % (self.t0, self._name), channel='A')
        else:
            runlog.emit("text", "   基线: 表钟=%s | %s 最新一条 序号=%s 发生=%s 结束=%s"
                  % (self.t0, self._name, self.seq0, self._b0["t_start"] or "-",
                     self._b0["t_end"] or "(未结束)"), channel='A')
        return True

    # ------------------------------------------------------------------
    # 段 2: 基线体检 —— 「有头无尾」的遗留行(没递 bp_guard 就记"本次没做成")
    # ------------------------------------------------------------------
    def heal(self):
        """基线那一行若「有头无尾」则补完它。判法与两处拦着的报法见 `_meas_event_roundtrip`。"""
        ser, wait, spec = self.ser, self.wait, self.spec
        _b0, guard_vars = self._b0, self.guard_vars
        # ⚠ 只在"开始时刻有值而结束时刻为空"时才算 —— 空记录区两者都是 None(而且那一行本身就不存在),
        #   那是**正常**的空, 别把它也读成"有头无尾"(那会把一个干净的起点说成"上次跑中断了")。
        if _b0 is None or _b0["t_start"] is None or _b0["t_end"] is not None:
            return
        _healed, _hl, _h_ok = False, "无会话或用户指定只做黑盒, 本次没补", None
        _h_why = _hl
        if self.have_wb and self.bp_guard is None:
            # 没递守卫行锚点 ⇒ 这一段**无从判**: 上面那句黑盒的"有头无尾"不是守卫看见的那一行,
            # 拿它当断言就是把台面的账记到固件头上。如实记"没做成"并点名缺的是哪个锚点。
            _h_ok = None
            _h_why = ("脚本没递 `bp_guard`(守卫行 `TaskMetering.c:3611` 锚点)⇒ 读不到守卫真正的输入, "
                      "这一段判不了 —— 守卫走哪一支由它自己读到的那四个字节决定, 与黑盒读回的那一行"
                      "未必是同一行")
            runlog.emit("text", "   !! %s" % _h_why, channel='A')
            _healed = False
        elif self.have_wb:
            _healed, _h_ok, _h_why = self._heal_with_wb()
        self._add("参考: 基线最新一条%s记录**有头无尾**(上一次跑中断留下) —— %s"
                  % (self._name, "已补完" if _healed else "本次没补"), _h_ok,
                  "%s; 序号=%s 发生=%s 结束=%s"
                  % (_h_why, self.seq0, self.rows0[1]["t_start"] or "-",
                     self.rows0[1]["t_end"] or "(未结束)"))

    def _heal_with_wb(self):
        """`heal()` 有会话那一半: 先停在守卫行读它真正的输入, 再判该注哪个 sta、该落哪个写库口。

        ⚠ 顺序承重, 理由(为什么不能拿黑盒那句"有头无尾"直接当守卫的输入, 以及那笔写不进去
          **两处**拦着)全在 `_meas_event_roundtrip` 的 docstring 与它那一段的注释里。
        返回 `(healed, ok, why)`。
        """
        ser, wait, spec = self.ser, self.wait, self.spec
        guard_vars = self.guard_vars
        _rlex = "TAB_Recd[TAB_RecdId[%d].id].len" % self._idx
        _rg = self._land(self.bp_judge, spec["inj_heal"], self.bp_guard,
                         tuple(guard_vars) + (_rlex,),
                         "断[A] 补完读数: 停 %s 逐拍重注 g_EventSta[%d]=TRUE + Tmr, 停在**守卫行** "
                         "%s 读它真正的输入(buff[3]/[4]/[89]/[90] + sta/id + 记录块长)"
                         % (breakpoint.text(self.bp_judge), self._idx, breakpoint.text(self.bp_guard)))
        _hl = "ok=%s | %s" % ((_rg or {}).get("ok"), (_rg or {}).get("detail") or "-")
        runlog.emit("text", "      断[A] 补完读数那一趟: %s" % _hl, channel='A')
        _gv = (_rg or {}).get("vars") or {}
        runlog.emit("text", "      守卫行读到: %s" % _gv, channel='A')
        _gd, _gm = gb1(_gv.get("buff[3]")), gb1(_gv.get("buff[4]"))
        _gd2, _gm2 = gb1(_gv.get("buff[89]")), gb1(_gv.get("buff[90]"))
        _gsta = gdb_sym(_gv.get("sta"))
        _rlen = gb1(_gv.get(_rlex))      # 记录块长; 读不到是 None, 不当 0
        # 守卫那两个字节组的判法照抄原文(`:3611-3614`): 头有值(非 0x00/0xFF) 且 尾为空(0x00/0xFF)。
        # ⚠ 四个字节**读不到时不能当 0** —— 0x00 在原文里是**有意义的值**("空"), 当 0 会让
        #   "有头无尾"凭空成立。读不到 ⇒ `_known=None` ⇒ 这一段记"本次没做成"。
        _known = all(_x is not None for _x in (_gd, _gm, _gd2, _gm2))
        _gopen = bool(_known and ((_gd not in (0, 0xFF)) or (_gm not in (0, 0xFF)))
                      and (_gd2 in (0, 0xFF)) and (_gm2 in (0, 0xFF)))
        _gneed = "TRUE" if _gopen else "FALSE"
        _gsite, _gsv = (self.bp_wre, self.wre_vars) if _gopen else (self.bp_wrs, self.wrs_vars)
        # ⚠ 只有**读到了名字**才判"注错了 sta"; 读不到(被优化掉/这一停没有它的位置)不算 ——
        #   否则会白跑一趟补注, 而打印出来的理由是编的。
        if (_rg or {}).get("ok") is True and _known and _gsta in ("TRUE", "FALSE") \
                and _gsta != _gneed:
            # 这一趟注的 `sta` 不是守卫要的那个 ⇒ 它在 `:3616`/`:3623` 当场 return ⇒ 本次不写库。
            # **这不是"固件不落库"**: 换守卫要的那个再跑一趟。
            runlog.emit("text", "      守卫行: sta=%s, 而 buff 四字节(buff[3]=%s buff[4]=%s buff[89]=%s "
                  "buff[90]=%s)判出『有头无尾』=%s ⇒ 这一支要的是 sta=%s —— 上一趟被守卫当场"
                  "打回, 改注 %s 再跑一趟" % (_gsta, _gd, _gm, _gd2, _gm2, _gopen, _gneed, _gneed), channel='A')
            # 注 sta=TRUE 走「记录结束」(:3653)时要 `state[i]=FALSE`(否则 `:2004` 每拍把计时清零);
            # 注 sta=FALSE 走「记录开始」(:3634)时要 `state[i]=TRUE` —— 两张表各自把这一半也钉好了,
            # 这里只按守卫要的 sta 选表。
            _rg = self._land(self.bp_judge,
                             spec["inj_heal"] if _gopen else spec["inj_on_fast"], _gsite, _gsv,
                             "断[A] 补完落库: 注守卫要的 sta=%s ⇒ 等写库口 %s"
                             % (_gneed, breakpoint.text(_gsite)))
            runlog.emit("text", "      断[A] 补完落库那一趟: ok=%s | %s"
                  % ((_rg or {}).get("ok"), (_rg or {}).get("detail") or "-"), channel='A')
        _r2 = self._reads(wait=wait, quiet=True)
        if _r2.get(1) is not None:
            self.rows0 = _r2
            self.seq0 = _r2[1]["seq"]
        _closed = bool(self.rows0.get(1) and self.rows0[1].get("t_end"))
        if _gopen and not _closed:
            # 守卫说要写尾段、串口却说这一行还没结束 —— 两条通道打架时**先让写盘与读回各走完
            # 一轮再判**, 不拿"刚写完那一刻的读回"当终值。
            time.sleep(wait)
            _r3 = self._reads(wait=wait, quiet=True)
            if _r3.get(1) is not None:
                self.rows0 = _r3
                self.seq0 = _r3[1]["seq"]
            _closed = bool(self.rows0.get(1) and self.rows0[1].get("t_end"))
        _gwhy = ("守卫行 %s 读到 buff[3]=%s buff[4]=%s buff[89]=%s buff[90]=%s ⇒ 『有头无尾』=%s, "
                 "该支要 sta=%s, 当时 `sta=%s`" % (breakpoint.text(self.bp_guard), _gd, _gm, _gd2, _gm2,
                                                   _gopen, _gneed, _gsta))
        # 三态归因: 按**守卫自己看见的输入**算它该不该写、该写哪一支, 再拿串口读回对。固件的账只
        # 在"守卫该放行、写库口也走到了, 而串口读回说没落"时才算 —— 且那时才是两条通道打架。
        if not _known or (_rg or {}).get("ok") is not True:
            return False, None, "这一次没读到守卫的输入 —— %s" % ((_rg or {}).get("detail") or "没停到守卫行")
        if not _gopen:
            # 守卫看见的不是"有头无尾" ⇒ 这一段的**前提**(黑盒基线说有头无尾、故该补完)在
            # 守卫那一侧不成立。**都不许据此判固件** —— 记本次没做成, 并把守卫的四个字节原样留下。
            return False, None, (
                "%s ⇒ 守卫**不认为**上一行有头无尾, 于是它只放行「记录开始」支; 而黑盒读回的"
                "是『有头无尾』⇒ **两条通道看见的不是同一行**(或 `RecdData.c:510` 的 "
                "`lst > num` 把 buff 清成了 0x00)。本次不据此判固件。" % _gwhy)
        # 守卫放行了 `sta=TRUE` ⇒ 走「记录结束」支 ⇒ 紧接着那一句是
        # `:3653 Write_RecdData(id, &buff[86], off=86, len=86, g_EventSec[idx])`。
        # **这一笔落不落得下去, 是算得出来的**: `Write_RecdData` 开头第一道守卫
        # (`Platform/RecdData.c:566`) 就是 `off + len > TAB_Recd[id].len ⇒ return FALSE`,
        # 而它两个操作数这会儿都在手里(记录块长见 `_rlex`)。别再让这一段止步于
        # "串口读回没变" —— 那读起来像"固件不落库", 说不出是哪一步拦的。
        _woff, _wlen = 86, 86
        if _rlen is None:
            return False, None, (
                "%s ⇒ 落「记录结束」支, 但记录块长(`%s`)这一次没读到 ⇒ 那一笔过不过得了 "
                "`Write_RecdData` 的越界守卫算不出来 —— 本次不据此判固件; 串口读回结束=%s"
                % (_gwhy, _rlex, self.rows0[1]["t_end"] or "(未结束)"))
        if _woff + _wlen > _rlen:
            # ⚠ 这一支写不进去**有两处拦着, 两处都已落实**(别只报一处: 只报①会让人以为把②修了
            #   就好, 只报②会让人以为①没发生 —— 而实测是 `:3653` 这个写库口**一次都没被执行过**,
            #   正是①该负责的那一段):
            #   ① `:3652 Get_RecdData(&buff[92], 0)` 里头 `Copy_Data(pBuff, g_EngyData, 80)`
            #      要写 `buff[92..171]`, 而这条记录块只有 `_rlen` 字节 ⇒ 越界, 正压到 `push`
            #      存下的 `{r4,r5,r6,lr}` 上。
            #   ② 就算走到了 `:3653`, `off+len=86+86=172 > _rlen` ⇒ `Write_RecdData` 拒绝。
            return False, False, (
                "%s ⇒ 落「记录结束」支。这一支写不进去, 本固件上**两处**拦着: "
                "① 它先做 `:3652 Get_RecdData(&buff[92], 0)` —— 里头是 "
                "`Copy_Data(pBuff, g_EngyData, 80)`, 要写 `buff[92..171]`, 而 `buff` 连同"
                "这条记录块只有 %d 字节 ⇒ 越界 %d 字节, 正压在 `push` 存下的 "
                "`{r4,r5,r6,lr}` 上; ② 就算走到 `:3653 Write_RecdData(id, &buff[%d], "
                "off=%d, len=%d, g_EventSec[idx])`, 也是 `off+len=%d > %d` ⇒ 在 "
                "`Platform/RecdData.c:566` 的越界守卫上 `return FALSE`。两处都在源码与镜像上"
                "落实 ⇒ 这一笔**写不进记录区**是**固件缺陷**, 不是本次没补; 串口读回结束=%s"
                % (_gwhy, _rlen, 171 - (_rlen - 1), _woff, _woff, _wlen,
                   _woff + _wlen, _rlen, self.rows0[1]["t_end"] or "(未结束)"))
        return bool(_closed), bool(_closed), (
            "%s ⇒ 落「记录结束」支, 期望旧行的结束时刻由空变有值; 记录块长=%d, "
            "`off+len=%d` 过得了越界守卫 ⇒ 这一笔该写得进去; 串口读回结束=%s"
            % (_gwhy, _rlen, _woff + _wlen, self.rows0[1]["t_end"] or "(未结束)"))

    # ------------------------------------------------------------------
    # 段 3: pre-flight —— 先弄清"该支在本台启不启用", 再让否定期望段跑
    # ------------------------------------------------------------------
    def preflight(self):
        """停 `bp_judge` 读参数区门槛, 再按**驱动入参**现算各段窗口秒数。

        为什么必须排在否定期望段**之前**、以及窗口为什么必须 ≥ 该事件的去抖秒数:
        见 `_meas_event_roundtrip` 里 `pre-flight` 与 `_WIN` 那两段注释。
        """
        spec = self.spec
        self._lv, _pre = None, None
        if self.have_wb and self.hit is not None:
            _pre = self.hit(self.bp_judge, 6.0, vars=self.judge_vars,
                            label="断[A] pre-flight: 停 %s 读 %s(判该支在本台启不启用)"
                                  % (breakpoint.text(self.bp_judge), spec.get("limit_field") or "参数区门槛"),
                            crit=None)
            if _pre is not None:
                runlog.emit("text", "      pre-flight 停 %s: ok=%s | %s"
                      % (breakpoint.text(self.bp_judge), _pre.get("ok"), _pre.get("detail")), channel='A')
                runlog.emit("text", "      停时读到: %s" % (_pre.get("vars") or {}), channel='A')
        # 门槛读回 0 ⇒ `:1923 if (limit != 0)` 常假, 该支整段被跳过。**不是固件错, 是本台证不了**
        # (要证须先写参数区, 而参数区受 Cmp_CompFlag 的 CRC 每秒复检; 走 645 写参又会动表参数)。
        self._lv = gdb_ints(((_pre or {}).get("vars") or {}).get(spec.get("limit_field")) or "") \
            if spec.get("limit_field") else []
        self._branch_off = bool(self._lv) and self._lv[0] == 0
        if self._lv:
            runlog.emit("text", "      参数区 %s 读回 %s ⇒ 该支%s"
                  % (spec["limit_field"], self._lv[0],
                     "**在本台不启用**" if self._branch_off else "在本台启用"), channel='A')
        self.pre = _pre
        self._pre_vars = (_pre or {}).get("vars") or {}
        # 各否定期望段的窗口秒数: 现查**驱动入参**, 不写第二份。
        # ⚠ 2026-09-20 实测: 40s 窗口对着 57s 的去抖, 记了一条 `:2004` 明明没在复位的 PASS。
        _dly_gap = _ovl_dly_expect(self._pre_vars.get(spec.get("dly_field"))) \
            if spec.get("dly_field") else None
        self._WIN = {"sample_gap": max(self.sample_gap, _dly_gap + 15.0) if _dly_gap else self.sample_gap,
                     "jump_timeout": self.jump_timeout, "nat_timeout": self.nat_timeout}

    # ------------------------------------------------------------------
    # 段 4: 各否定期望段(表驱动) —— 判据不成立的这段时间里, bp_call 一次都不该被走到
    # ------------------------------------------------------------------
    def neg_legs(self):
        """`spec["neg_legs"]` 逐条: 白盒那次"不该被走到" + 串口那次"记录未新增"。"""
        ser, wait, spec = self.ser, self.wait, self.spec
        for _nl in spec["neg_legs"]:
            self._neg_leg(_nl)

    def _neg_leg(self, _nl):
        ser, wait, spec = self.ser, self.wait, self.spec
        _n_crit, _n_txt, _n_inj = _nl["crit"], _nl["txt"], _nl["inj"]
        _n_fal = _nl["falsify"]
        _n_secs = self._WIN[_nl["win"]]      # 未知窗口名 ⇒ KeyError, 当场炸(静默取默认值是不行的)
        # 该段靠注入造触发条件、而该支在本台不启用 ⇒ 这一趟证不了任何事(见 pre-flight 那段)。
        _n_skip = _n_inj is not None and self._branch_off
        _n_rec = None
        if _n_skip:
            _n_why = ("**本台证不了**: %s 读回 0 ⇒ `:1923 if (limit != 0)` 常假、该支整段被跳过 "
                      "⇒ 注入造不出触发条件, 这一趟只会得到『没触发所以没落库』—— 那不是固件对的证据。"
                      "要证须先写参数区" % spec["limit_field"])
            runlog.emit("text", "      !! 否定期望段(%s) 本次不做: %s" % (_n_txt, _n_why), channel='A')
        elif self.have_wb:
            if _n_inj is None:
                _n_rec = self.neq(self.bp_call, _n_secs, vars=("i", "delay"),
                                  label="断[A] 否定期望: %s: %.0fs 内 %s(Recd_OverLoad 调用点)"
                                        "**不该**被走到" % (_n_txt, _n_secs, breakpoint.text(self.bp_call)),
                                  crit=_n_crit, falsify=_n_fal)
            else:
                _n_rec = self.inj(self.bp_judge, _n_inj, watch=self.bp_call, watch_vars=("i", "delay"),
                                  at_vars=self.judge_vars, timeout=_n_secs,
                                  label="断[A] 否定期望: %s: 停 %s 注入后等 %.0fs, %s"
                                        "**不该**被走到"
                                        % (_n_txt, breakpoint.text(self.bp_judge), _n_secs,
                                           breakpoint.text(self.bp_call)),
                                  crit=_n_crit, falsify=_n_fal)
        else:
            time.sleep(_n_secs)
        rows_n = self._reads(wait=wait, quiet=True)
        _seq_n = (rows_n.get(1) or {}).get("seq")
        if _n_skip:
            self._add("断[A] 否定期望 —— %s ⇒ Recd_OverLoad 调用点未被走到" % _n_txt, None, _n_why,
                      crit=_n_crit, obs=judge.DEBUG,
                      falsify="不做这一次时无从判 —— 本记录不作为固件证据")
        elif _n_rec is not None:
            runlog.emit("text", "      断[A] 否定那一趟(%s): ok=%s | %s"
                  % (_n_txt, _n_rec.get("ok"), _n_rec.get("detail")), channel='A')
            for _ln in (_n_rec.get("injects") or []):
                runlog.emit("text", "      注入账: %s" % _ln, channel='A')
            self._add("断[A] 否定期望 —— %s ⇒ Recd_OverLoad 调用点未被走到" % _n_txt,
                      _n_rec.get("ok"), _n_rec.get("detail") or "没做成 —— 未证",
                      crit=_n_crit, obs=judge.DEBUG, falsify=_n_fal)
        else:
            self._add("断[A] 否定期望 —— %s" % _n_txt, None,
                      "没有调试会话(或用户指定只做黑盒)⇒ 白盒这一次没做成",
                      crit=_n_crit, obs=judge.DEBUG,
                      falsify="不做这一次时无从判 —— 本记录不作为固件证据")
        self._add("串口 否定期望 —— %s ⇒ %s记录未新增" % (_n_txt, self._name),
                  (None if _n_skip else (_seq_n == self.seq0))
                  if _seq_n is not None else None,
                  "序号 %s → %s%s" % (self.seq0, _seq_n,
                                     "" if _seq_n is not None else "(本轮读不回 ⇒ 没做成)"),
                  crit=_n_crit, falsify=_n_fal)

    # ------------------------------------------------------------------
    # 段 5: ① ⑤ 发生·自然去抖 —— 停 bp_judge 只注判据那几样, 等 :2021 读 i/delay
    # ------------------------------------------------------------------
    def happen_natural(self):
        """自然去抖那一趟(必须逐拍重注, 理由见 `_meas_event_roundtrip` 的「触发通道」)。"""
        ser, spec = self.ser, self.spec
        self.t_nat0 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True)) or self.t0
        self._t_inj = time.time()
        self.r_nat = None
        if self.have_wb and not self._branch_off:
            self._inject_natural()
        self._t_trip = time.time()
        self.t_nat1 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
        self._report_natural()

    def _inject_natural(self):
        """`happen_natural` 里"真去注入"那一半(该支在本台启用、且有会话时才走)。"""
        spec = self.spec
        _lab_nat = ("断[A] %s ⇒ 自然去抖满后等 %s(Recd_OverLoad 调用点, 读 i/delay)"
                    % (spec["on_txt"], breakpoint.text(self.bp_call)))
        _fal_nat = ("判据成立后不去抖落库(移位/计时那两段不通)⇒ 注入后走不到 %s"
                    % breakpoint.text(self.bp_call))
        if self.hold is not None:
            # ⚠ 这一支**必须逐拍重注**: 判据条件每周期被数据通路刷回(见段头「触发通道」),
            #   单次注入只成立一拍, 而去抖要几十拍 —— 回退到 `inj` 的那条路在本台面攒不满。
            self.r_nat = self.hold(self.bp_judge, spec["inj_on"], EVT_HOLD_TICKS,
                                   at_vars=self.judge_vars, watch=self.bp_call,
                                   watch_vars=self.call_vars, watch_timeout=EVT_HOLD_WATCH,
                                   budget=max(self.nat_timeout, EVT_HOLD_BUDGET),
                                   label=_lab_nat)
            if self.r_nat is not None:
                self.r_nat["crit"], self.r_nat["falsify"], self.r_nat["name"] = "①", _fal_nat, _lab_nat
        else:
            runlog.emit("text", "      !! 本次没给 `hold`(逐拍重注)⇒ 回退到单次注入 —— 而本支的判据条件每周期被"
                  "数据通路刷回原值, 单次注入攒不满去抖, 这一趟只会得到『没走到判据断点』。"
                  "那不是固件没落库的证据。", channel='A')
            self.r_nat = self.inj(self.bp_judge, spec["inj_on"], watch=self.bp_call,
                                  watch_vars=self.call_vars, at_vars=self.judge_vars,
                                  timeout=self.nat_timeout, label=_lab_nat,
                                  crit="①", falsify=_fal_nat)
            # ⚠ **没走进判据断点这一半, 不许记成 FAIL** —— 2026-09-18 立的规矩, 起因是 9-2 / 9-3
            #   两个脚本漏给了 `wb["hold"]`, 那两趟正是走这条路: 上面那行警告已经写明"那不是固件
            #   没落库的证据", 可下面仍按 `crit="①"` 记了 FAIL, 于是账本里躺着一条**归错人**的结论
            #   (5-2 那一趟有 `hold`、① 同样是 FAIL, 两条看着一模一样, 没人分得出来)。
            #   口径与 judge 模块头一致: **证不了 ≠ 证不过** ⇒ 这里改成"没做成"(ok=None)。
            #   反向不对称是**有意**的: 单次注入**走到了**断点 —— 那是硬证, 照样算 ① 满足;
            #   只有"没走到"才不可归因。
            if self.r_nat is not None and self.r_nat.get("ok") is False:
                self.r_nat["ok"] = None
                self.r_nat["detail"] = ("单次注入只成立一拍、攒不满去抖 ⇒ 没走到判据断点; 本趟没给 `hold`"
                                        " ⇒ 库按『没做成』记账(**不是固件没落库的证据**) · 原记录: %s"
                                        % (self.r_nat.get("detail") or ""))

    def _report_natural(self):
        """`happen_natural` 的记账那一半(读到的 i/delay → ① ⑤ 两条)。"""
        spec = self.spec
        r_nat = self.r_nat
        # ⚠ `inject_hit` 交回来的是 **judge 记录**(`common/judge.rec`), 键只有
        #   `name/ok/detail/crit/obs/falsify/trig` —— **没有 `hit`**。判"命中没有"只认 `ok` 三态。
        _delay_txt = ((r_nat or {}).get("vars") or {}).get("delay")
        _i_txt = ((r_nat or {}).get("vars") or {}).get("i")
        _i_nums = gdb_ints(_i_txt)
        # ⚠ 停在**调用点**读到的是 `i` —— 那是**循环计数器**(0..8), **不是事件号**: `:2021` 调的是
        #   `Recd_OverLoad(EV_OverLoadA+i)`。事件的真相 = `EV_OverLoadA + i`。
        #   **2026-09-18 实测栽过**: 这一处早先写成 `gdb_ints(_i_txt) == [_idx]`, 于是 5-2 / 9-2 / 9-3
        #   三个子项**各记一条归错人的 FAIL** —— 读回的 `i=0`(过载) 与 `i=3`(反向 24−21) 全是对的。
        _i_at = [spec["loop_base"] + n for n in _i_nums] if _i_nums else []
        _dlyf_txt = ((r_nat or {}).get("at_vals") or {}).get(spec["dly_field"])
        _dly_hope = _ovl_dly_expect(_dlyf_txt)
        _dly_got = gdb_ints(_delay_txt)
        # 参数为 0 ⇒ `:1923 if (limit != 0)` 那一判定常闭, 该支整个不启用 —— 这不是"固件错", 是**本台证不了**
        # `_branch_off` 已由 pre-flight 定过; 这里只兜底 —— pre-flight 没跑时从"发生那一停"的对照值里补看一眼。
        # ⚠ 兜底只补 `details`, **补不了否定期望段** —— 那几段在 pre-flight 之前就跑了。
        if not self._lv and spec.get("limit_field"):
            self._lv = gdb_ints(((r_nat or {}).get("at_vals") or {}).get(spec["limit_field"]) or "")
            self._branch_off = bool(self._lv) and self._lv[0] == 0
        if r_nat is None:
            _why_no = ("没有调试会话(或用户指定只做黑盒)⇒ 注入观测这一次没做成"
                       "(注入没有可降级的黑盒替身)")
            if self._branch_off:
                _why_no = ("**该支在本台不启用**: %s 读回 0 ⇒ `:1923 if (limit != 0)` 常假, "
                           "该支整段被跳过 ⇒ 注入造不出 `state[%d]`。这不是固件错, 是**本台证不了** —— "
                           "要证须先写参数区(受 Cmp_CompFlag 的 CRC 每秒复检; 走 645 写参会动表参数)"
                           % (spec["limit_field"], self._idx))
            self._add("断[A] 判据成立 ⇒ 执行到 Recd_OverLoad 调用点", None, _why_no,
                      crit="①", obs=judge.DEBUG,
                      falsify="不做这一次时无从判 —— 本记录不作为固件证据")
            self._add("断[A] 去抖秒数 = clamp(%s − %d, ≥ %d)"
                      % (spec["dly_field"], EVT_C_EVEFLT, EVT_C_EVDLY),
                      None, _why_no, crit="⑤", obs=judge.DEBUG,
                      falsify="不做这一次时无从判 —— 本记录不作为固件证据")
            return
        runlog.emit("text", "      断[A] 发生那一趟: ok=%s | %s" % (r_nat.get("ok"), r_nat.get("detail")), channel='A')
        runlog.emit("text", "      停时读到: %s" % (r_nat.get("vars") or {}), channel='A')
        _ins = r_nat.get("injects") or []
        # 逐拍重注有**几十条**注入账 —— 全打会把这一趟的证据淹掉, 全吞又丢了证据。取头尾各几条
        # + 总数: 「条件被每一拍重按一遍」这件事由头尾 + 条数就能看清(条数本身就是"按了几拍")。
        _show = _ins if len(_ins) <= 12 else \
            _ins[:4] + ["…(逐拍重注: 中间 %d 条省略)" % (len(_ins) - 6)] + _ins[-2:]
        for _ln in _show:
            runlog.emit("text", "      注入账: %s" % _ln, channel='A')
        _vl = r_nat.get("vals_log") or []
        if len(_vl) > 1:
            runlog.emit("text", "      逐拍读数(共 %d 拍): 第 1 拍 %s | 末拍 %s" % (len(_vl), _vl[0], _vl[-1]), channel='A')
        runlog.emit("text", "      注入前那一停读到: %s" % (r_nat.get("at_vals") or {}), channel='A')
        self._add("断[A] 判据成立 + 去抖满 ⇒ 执行到 Recd_OverLoad 调用点(:2021), 且本次命中的正是 %s"
                  % self._txt,
                  (r_nat.get("ok") if r_nat.get("ok") is not True
                   else (_i_at == [self._idx] if _i_at else None)),
                  "%s; 循环计数器 i=%s ⇒ 事件号 EV_OverLoadA+i = %s(应为 %d —— 该调用点在 "
                  "for(i=0;i<9;i++) 里, 9 个事件共用)"
                  % (r_nat.get("detail") or "没命中 —— 未证", _i_txt,
                     ("[%s]" % ", ".join(str(x) for x in _i_at)) if _i_at else "读不到", self._idx),
                  crit="①", obs=judge.DEBUG,
                  falsify="判据成立也不落库(去抖不满 / 移位那一段不通)⇒ 不会停在 %s"
                          % breakpoint.text(self.bp_call))
        # ⑤ 的期望值由 `_ovl_dly_expect` 按**停点处现读**的参数现算 —— 不是写死一个数。
        # ⚠ `delay` 是 `Chk_OverLoad` 的**局部量**, 编译器在 `:2021` 那一停上不保证留得下位置
        #   (2026-09-20 实跑读回来是空的) ⇒ 只认那一个变量的话, 这一条会一直挂在"没做成"。
        #   故补一条**同量的另一路测量**: 发生那一趟注的是判据条件、**没有**注 `g_EventTmr`,
        #   计时是固件自己从 0 累上去的; 停到调用点的那一拍正是 `++g_EventTmr >= delay` 第一次
        #   成立的那一拍 ⇒ **命中拍数 = delay**。两条证据各自独立(一条读变量、一条数拍)。
        _dly_ticks = r_nat.get("at_hit")
        if _dly_got and _dly_hope is not None:
            _dly_ok = _dly_got[0] == _dly_hope
        elif _dly_ticks and _dly_hope is not None and r_nat.get("ok") is True:
            _dly_ok = _dly_ticks == _dly_hope
        else:
            _dly_ok = None
        self._add("断[A] 去抖秒数 = clamp(%s − %d, ≥ %d): 读回 delay=%s / 停到调用点的拍数=%s, "
                  "按停点处 %s=%s 现算应为 %s"
                  % (spec["dly_field"], EVT_C_EVEFLT, EVT_C_EVDLY, _dly_got or "读不到",
                     _dly_ticks if _dly_ticks else "读不到", spec["dly_field"], _dlyf_txt, _dly_hope),
                  _dly_ok,
                  "delay=%s; 本趟没注 Tmr ⇒ 拍数即去抖拍数(墙钟 注入→命中 = %.1fs)"
                  % (_delay_txt, self._t_trip - self._t_inj),
                  crit="⑤", obs=judge.DEBUG,
                  falsify="固件不减 C_EveFlt / 不按 TAB_RecdId[idx].dly 取参 / 不钳 C_EveDly "
                          "⇒ 读回的 delay(或命中拍数)与现算值不同")

    # ------------------------------------------------------------------
    # 段 6: ① ③ 串口 —— 序号推进 + 新行未结束 + 时标落在窗口
    # ------------------------------------------------------------------
    def ser_after_happen(self):
        ser, wait = self.ser, self.wait
        t_after = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
        rows2 = self._reads(wait=wait)
        self.by2 = rows_by_seq(rows2)
        new_seqs = sorted(s for s in self.by2 if s > self.seq0)
        self.seq_new = new_seqs[-1] if new_seqs else None
        self.t_after = t_after
        self._add("串口 %s序号推进(新落「发生」行)且新行未结束" % self._name,
                  None if not self.by2 else (bool(new_seqs) and self.by2[self.seq_new]["t_end"] is None),
                  "序号 %s → %s(新行 %s; 新行结束时刻=%s)"
                  % (self.seq0, (rows2.get(1) or {}).get("seq"), new_seqs or "无",
                     (self.by2[self.seq_new]["t_end"] if self.seq_new else "-") or "(未结束)"),
                  crit="①",
                  falsify="固件不在去抖满后落『发生』⇒ 序号不推进 / 新行结束时刻不为空")
        self._add("串口 新「发生」行的发生时刻落在本次窗口(=当时表钟)",
                  lp_in_window(self.by2[self.seq_new]["t_start"] if self.seq_new else None,
                               self.t_nat0, clock_add(t_after or self.t_nat0, 15)),
                  "发生时刻=%s; 窗口=[%s, %s+15s]"
                  % (self.by2[self.seq_new]["t_start"] if self.seq_new else None,
                     self.t_nat0, t_after or self.t_nat0),
                  crit="③",
                  falsify="时标取的不是当时表钟(Get_MeterTime 写错偏移 / 用了旧时间)⇒ 落窗外")

    # ------------------------------------------------------------------
    # 段 7: ② 恢复·跳时 —— 停 bp_judge 注 OFF + Tmr, 等 :3653(「记录结束」支写库位置)
    # ------------------------------------------------------------------
    def recover_jump(self):
        ser, spec = self.ser, self.spec
        self.t_inj2 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True)) or self.t_after or self.t0
        self.r_end = None
        if self.have_wb:
            self.r_end = self._land(
                self.bp_judge, spec["inj_off_fast"], self.bp_wre, self.wre_vars,
                "断[A] 注入 %s(判据翻假)并把 g_EventSta[%d] 钉在 TRUE(否则 :2004 每拍把计时清零)"
                "⇒ 等「记录结束」写库位置 %s"
                % (spec["off_txt"], self._idx, breakpoint.text(self.bp_wre)))
        self.t_inj2b = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
        if self.r_end is not None:
            runlog.emit("text", "      断[A] 恢复那一趟: ok=%s | %s" % (self.r_end.get("ok"), self.r_end.get("detail")), channel='A')
            runlog.emit("text", "      停时读到: %s" % (self.r_end.get("vars") or {}), channel='A')
            for _ln in (self.r_end.get("injects") or []):
                runlog.emit("text", "      注入账: %s" % _ln, channel='A')
            runlog.emit("text", "      注入前那一停读到: %s" % (self.r_end.get("at_vals") or {}), channel='A')
            _eidx = (self.r_end.get("vars") or {}).get("idx")
            # ⚠ **没命中 = 这一次没证成, 不是固件没动**: 注入按不按得住、守卫放不放行, 都在固件之外。
            #   写库口这一路**只有命中**时才谈得上"固件走到了哪一支"; 没命中记 `None`, 本判据的账由
            #   串口那两条认领。
            self._add("断[A] 判据翻假 ⇒ 落到「记录结束」写库位置(:3653), 且写的 idx 正是 %s" % self._txt,
                      (None if self.r_end.get("ok") is not True
                       else (gdb_ints(_eidx) == [self._idx] if gdb_ints(_eidx) else None)),
                      "%s; %s; idx=%s id=%s(应为 %d)"
                      % (self.r_end.get("detail") or "没命中 —— 未证",
                         "写库口没命中 ⇒ 本次没证成(按不按得住、放不放行都在固件之外), 不据此判固件"
                         if self.r_end.get("ok") is not True else "写库口命中",
                         _eidx, (self.r_end.get("vars") or {}).get("id"), self._idx),
                      crit="②", obs=judge.DEBUG,
                      falsify="固件不走『记录结束』支, 或写的是别的事件号(idx≠%d)⇒ 不会停到 %s / idx 不匹配"
                              % (self._idx, breakpoint.text(self.bp_wre)))
        else:
            self._add("断[A] 判据翻假 ⇒ 恢复写库", None,
                      "没有调试会话(或用户指定只做黑盒)⇒ 白盒这一次没做成", crit="②", obs=judge.DEBUG,
                      falsify="不做这一次时无从判 —— 本记录不作为固件证据")

    # ------------------------------------------------------------------
    # 段 8: ② ③ 串口 —— 上一行的结束时刻被补上, 序号不推进
    # ------------------------------------------------------------------
    def ser_after_recover(self):
        wait = self.wait
        rows3 = self._reads(wait=wait)
        by3 = rows_by_seq(rows3)
        _row_new = by3.get(self.seq_new) if self.seq_new is not None else None
        self._row_new = _row_new
        self._t_end_new = (_row_new or {}).get("t_end")
        self._win3 = (self.t_inj2, clock_add(self.t_inj2b or self.t_inj2, 12))
        self._add("串口 『发生』行(序号=%s)的结束时刻被补上 = 落了「恢复」一笔(未新开行)" % self.seq_new,
                  None if _row_new is None
                  else (self._t_end_new is not None and lp_in_window(self._t_end_new, *self._win3)),
                  "结束时刻=%s; 注入窗口=[%s, %s+12s]"
                  % (self._t_end_new or "(未结束)", self._win3[0], self.t_inj2b or self.t_inj2),
                  crit="②",
                  falsify="固件不把结束时刻补进上一行(或另开一行)⇒ 该行结束时刻仍为空 / 序号多推进一次")
        # ⚠ 这一条**只在『发生』那一行确实落了**的时候才成立:`seq_new is None` / 那一行读不回时,
        #   "最大序号没变"是**空判**(什么都没落当然没变)。2026-09-20 实跑里它就是这么记了一条 PASS ——
        #   而那一趟一个字节都没落库。空判的 PASS 比 FAIL 更难查, 故没有立足点时记 `None`。
        self._add("串口 序号在「恢复」后不推进(恢复不新开一行)",
                  None if (_row_new is None or not by3) else (max(by3) == self.seq_new),
                  "最大序号 %s(恢复后应与发生后同为 %s)%s"
                  % (max(by3) if by3 else "-", self.seq_new,
                     "" if _row_new is not None else " —— 『发生』那一行没落/读不回 ⇒ 本判据无立足点"),
                  crit="②",
                  falsify="恢复也新开一行 ⇒ 最大序号再推进一格")
        self._add("串口 新「发生」行的结束时刻落在本次窗口(=当时表钟)",
                  lp_in_window(self._t_end_new, *self._win3),
                  "结束时刻=%s; 窗口=[%s, %s+12s]"
                  % (self._t_end_new or "(未结束)", self._win3[0], self.t_inj2b or self.t_inj2),
                  crit="③",
                  falsify="结束时刻取的不是当时表钟(Get_MeterTime 写错偏移)⇒ 落窗外")

    # ------------------------------------------------------------------
    # 段 9: ① (④) 发生·跳时 —— 停 bp_judge 注 ON + Tmr, 等 :3634
    # ------------------------------------------------------------------
    def happen_jump(self):
        spec = self.spec
        self.r_start = None
        if self.have_wb:
            self.r_start = self._land(
                self.bp_judge, spec["inj_on_fast"], self.bp_wrs, self.wrs_vars,
                "断[A] 再注入 %s(判据复真)并把 g_EventSta[%d] 钉在 FALSE(否则 :2004 每拍把计时清零)"
                "⇒ 等「记录开始」写库位置 %s%s"
                % (spec["on_txt"], self._idx, breakpoint.text(self.bp_wrs),
                   "(读 buff/g_EngyData)" if spec.get("snapshot") else ""))
        if self.r_start is not None:
            runlog.emit("text", "      断[A] 二次发生那一趟: ok=%s | %s"
                  % (self.r_start.get("ok"), self.r_start.get("detail")), channel='A')
            _sv = self.r_start.get("vars") or {}
            runlog.emit("text", "      停时读到: idx=%s id=%s" % (_sv.get("idx"), _sv.get("id")), channel='A')
            for _ln in (self.r_start.get("injects") or []):
                runlog.emit("text", "      注入账: %s" % _ln, channel='A')
            runlog.emit("text", "      注入前那一停读到: %s" % (self.r_start.get("at_vals") or {}), channel='A')
            # ⚠ 同 ② 那条: 没命中 ⇒ `None`(本次没证成), 不记 "固件仍未动"。
            self._add("断[A] 判据复真 ⇒ 落到「记录开始」写库位置(:3634), 且写的 idx 正是 %s" % self._txt,
                      (None if self.r_start.get("ok") is not True
                       else (gdb_ints(_sv.get("idx")) == [self._idx] if gdb_ints(_sv.get("idx")) else None)),
                      "%s; %s; idx=%s id=%s(应为 %d)"
                      % (self.r_start.get("detail") or "没命中 —— 未证",
                         "写库口没命中 ⇒ 本次没证成(按不按得住、放不放行都在固件之外), 不据此判固件"
                         if self.r_start.get("ok") is not True else "写库口命中",
                         _sv.get("idx"), _sv.get("id"), self._idx),
                      crit="①", obs=judge.DEBUG,
                      falsify="固件不走『记录开始』支, 或写的是别的事件号 ⇒ 不会停到 %s / idx 不匹配"
                              % breakpoint.text(self.bp_wrs))
            if spec.get("snapshot"):
                # ④ 电量快照: 写库那一刻 buff[6..85] 应当**逐字节等于**固件那份 g_EngyData。
                #   ⚠ 两个量都是 `INT8U[]`, gdb 按**字符串字面量**印(不是 `{1,2,3}`)⇒ 必须用 `gdb_bytes`,
                #     拿 `gdb_ints` 抠会静默读出差一截的序列(见 `gdb_bytes` 的说明)。
                _bb = gdb_bytes(_sv.get("buff"))
                _be = gdb_bytes(_sv.get("g_EngyData"))
                _snap = _bb[6:86] if len(_bb) >= 86 else []
                _allzero = bool(_be) and not any(_be)
                self._add("断[A] ④a 「发生」一笔的电量快照取自 g_EngyData(写库那一刻 buff[6..85] 与之逐字节相同)",
                          (_snap == _be) if (_snap and _be) else None,
                          "buff[6..85] 长 %d / g_EngyData 长 %d; 两者%s; g_EngyData %s"
                          % (len(_snap), len(_be), "逐字节相同" if (_snap and _snap == _be) else "不同或读不出",
                             "**全 0**(⇒ 本台『快照非空壳』那一半证不了)" if _allzero else "非全 0"),
                          crit="④a", obs=judge.DEBUG,
                          falsify="固件不把 g_EngyData 拷进记录正文(或拷到别的偏移)⇒ 那一段与它不同")
        else:
            self._add("断[A] 判据复真 ⇒ 发生写库", None,
                      "没有调试会话(或用户指定只做黑盒)⇒ 白盒这一次没做成", crit="①", obs=judge.DEBUG,
                      falsify="不做这一次时无从判 —— 本记录不作为固件证据")
            if spec.get("snapshot"):
                self._add("断[A] ④a 电量快照取自 g_EngyData", None,
                          "没有调试会话(或用户指定只做黑盒)⇒ 白盒这一次没做成", crit="④a", obs=judge.DEBUG,
                          falsify="不做这一次时无从判 —— 本记录不作为固件证据")

    # ------------------------------------------------------------------
    # 段 10: ② 末段 —— 再落一次「恢复」, 让跑完的记录是完整的、g_EventSta[idx] = FALSE
    # ------------------------------------------------------------------
    def recover_last(self):
        ser, wait, spec = self.ser, self.wait, self.spec
        self.r_end2 = None
        if self.have_wb:
            self.r_end2 = self._land(
                self.bp_judge, spec["inj_off_fast"], self.bp_wre, self.wre_vars,
                "断[A] 末段: 注入 %s 并把 g_EventSta[%d] 钉在 TRUE ⇒ 等「记录结束」写库位置 %s"
                "(跑完记录完整、状态复位)" % (spec["off_txt"], self._idx, breakpoint.text(self.bp_wre)))
        self.t_last = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
        rows4 = self._reads(wait=wait)
        self.by4 = rows_by_seq(rows4)
        if self.r_end2 is not None:
            runlog.emit("text", "      断[A] 末段恢复: ok=%s | %s"
                  % (self.r_end2.get("ok"), self.r_end2.get("detail")), channel='A')
            # ⚠ 同 ② 那条: 没命中 ⇒ `None`。
            self._add("断[A] 末段恢复落到「记录结束」写库位置(:3653)",
                      self.r_end2.get("ok") if self.r_end2.get("ok") is True else None,
                      "%s; %s" % (self.r_end2.get("detail") or "没命中 —— 未证",
                                  "写库口没命中 ⇒ 本次没证成, 不据此判固件" if self.r_end2.get("ok") is not True
                                  else "写库口命中, 且写的 idx 是 %s" % (self.r_end2.get("vars") or {}).get("idx")),
                      crit="②", obs=judge.DEBUG,
                      falsify="固件不走『记录结束』支 ⇒ 不会停在 %s" % breakpoint.text(self.bp_wre))
        else:
            self._add("断[A] 末段恢复写库", None,
                      "没有调试会话(或用户指定只做黑盒)⇒ 白盒这一次没做成", crit="②", obs=judge.DEBUG,
                      falsify="不做这一次时无从判 —— 本记录不作为固件证据")

    # ------------------------------------------------------------------
    # 段 11: 参考记录 + 本次范围 + 未证的话 ⇒ (recs, details, scope)
    # ------------------------------------------------------------------
    def finish(self):
        """收尾: 三条 `crit=None` 的参考记录(不进判据计数)、本次范围与未证的话。

        返回 `(recs, details, scope)`; **不总结论** —— 判定只有 `common/judge.py` 一处。
        """
        spec = self.spec
        _o2 = self.by4.get(max(self.by4)) if self.by4 else None
        self._add("参考: 跑完最新一条%s记录的形状(末段停在「恢复」⇒ 应当是有头有尾)" % self._name,
                  None, "序号=%s 发生=%s 结束=%s"
                  % ((_o2 or {}).get("seq"), (_o2 or {}).get("t_start") or "-",
                     (_o2 or {}).get("t_end") or "(未结束)"))
        self._add("参考: 表钟在本次窗口内正常走时(记录时标可与之对拍)",
                  None, "起=%s 末=%s" % (self.t0, self.t_last))
        if spec.get("snapshot"):
            self._add("参考(源码级, 与判据无关): Recd_OverLoad 的「记录结束」支有越界写 —— "
                      "`INT8U buff[95]`(:3604; RecdData.h:280 = 55+40) 而 :3652 `Get_RecdData(&buff[92], 0)` "
                      "按 :4228 `Copy_Data(pBuff, g_EngyData, 80)` 写 buff[92..171](越界 77 字节); "
                      "另 :4222-4225 用了从未赋值的局部量 `i`", None,
                      "证据 = 本项白盒那一段停 :3653 时读到的 buff 长度与 :4228 那次 Copy_Data 的常量; "
                      "本项不修改、不据此下任何结论")

        if not self.have_wb:
            self.scope = "仅黑盒(用户指定)" if self.wb_waived else "仅黑盒(无调试会话)"
        else:
            self.scope = "黑盒+白盒"
        recs = self.recs
        n_fail = sum(1 for r in recs if r["ok"] is False)
        n_tbd = sum(1 for r in recs if r["ok"] is None)
        runlog.emit("text", "===== %s事件: %d 条证据(FAIL=%d 没做成=%d)  [本次范围: %s] ====="
              % (self._name, len(recs), n_fail, n_tbd, self.scope), channel='A')
        details = ["%s: %s" % (r["name"], r["detail"]) for r in recs]
        if not self.have_wb:
            details.append("未做: 断点观测(白盒) —— %s; 要证『发生/结束两条写库路径 / 去抖秒数%s』"
                           "需接 J-Link 重跑"
                           % ("用户本次指定只做黑盒" if self.wb_waived else "本次无调试会话",
                              " / 电量快照取自 g_EngyData" if spec.get("snapshot") else ""))
        if spec.get("snapshot"):
            details.append("未证: 电量快照『值等于当时真实电能』那一半 —— 要记录列解码器"
                           "(把 80 字节电量正文按列 OAD 解回六个电能): 本项只证它取自 g_EngyData")
        details.append("未证: 去抖秒数的**下钳位**那一支(%s ≤ %d ⇒ delay 被抬到 %d) —— "
                       "要改参数区; 参数区受 Cmp_CompFlag 的 CRC 每秒复检, 注入活不过一秒, 走 645 写参"
                       "又会动表参数 ⇒ 本台不建这一支"
                       % (spec["dly_field"], EVT_C_EVEFLT + EVT_C_EVDLY, EVT_C_EVDLY))
        if self._branch_off:
            details.append("未证: **%s 整支**在本台不启用(%s 读回 0 ⇒ `:1923 if (limit != 0)` 常假) —— "
                           "不是固件错, 是台面参数为默认值; 要证须先写参数区"
                           % (self._name, spec["limit_field"]))
        if self._rq == 0:
            details.append("未证(且**在本台证不了**): 『%s 的记录一定落着库』那一半 —— 本固件这一口的"
                           "**记录区容量 = 0**(%s), `Read_RecdData`(RecdData.c:448-455)直接 FALSE 且不写 pBuff、"
                           "`Write_RecdData` 同样出不去 ⇒ 一条都存不下; 而帧侧照样登着这个 OI, 读回是一段"
                           "**空区应答**而不是报错(别把『空』读成『固件不落库』)。判据算得对不对那半边不受影响"
                           "(判据行、去抖、调用点都照证)。要证这一半须先把 %s 改成非 0 重编固件。"
                           % (self._name, spec.get("rec_quota_txt") or self._rq,
                              spec.get("rec_quota_txt") or "该容量宏"))
        self.details = details
        return recs, details, self.scope




def overload_roundtrip(ser, wb=None, wb_waived=False, wait=3.0, sample_gap=40.0,
                       nat_timeout=150.0, jump_timeout=60.0,
                       bp_judge=None, bp_call=None, bp_wrs=None, bp_wre=None, bp_guard=None,
                       judge_vars=(), call_vars=(), wrs_vars=(), wre_vars=(), guard_vars=()):
    """**5-2 过载事件**(也供 **9-3** 复用 —— 规格明写「与 5-2 过载同一个断点(附录E 复验)」)。

    全流程 + 判据全在 `_meas_event_roundtrip` 里(两个子项共用那一份); 本函数只钉住过载的 `spec`。
    `bp_judge` = `TaskMetering.c:1882`(`limit = g_EventSet.OverLoadPlower;` @0x24822)。
    """
    return _meas_event_roundtrip(ser, OVL_SPEC, wb=wb, wb_waived=wb_waived, wait=wait,
                                 sample_gap=sample_gap, nat_timeout=nat_timeout,
                                 jump_timeout=jump_timeout, bp_judge=bp_judge, bp_call=bp_call,
                                 bp_wrs=bp_wrs, bp_wre=bp_wre, bp_guard=bp_guard,
                                 judge_vars=judge_vars, call_vars=call_vars, wrs_vars=wrs_vars,
                                 wre_vars=wre_vars, guard_vars=guard_vars)




def revpower_roundtrip(ser, wb=None, wb_waived=False, wait=3.0, sample_gap=40.0,
                       nat_timeout=150.0, jump_timeout=60.0,
                       bp_judge=None, bp_call=None, bp_wrs=None, bp_wre=None, bp_guard=None,
                       judge_vars=(), call_vars=(), wrs_vars=(), wre_vars=(), guard_vars=()):
    """**9-2 功率反向(总)** —— 与 `overload_roundtrip` 同一份驱动, 只换 `spec`。

    `bp_judge` = `TaskMetering.c:1898`(`limit = g_EventSet.RevPowerPlower;` @0x2486c)——
    **不是** `:1882`: 停在 `:1898` 时过载支已算完, 注入只落进反向支(9-2 与 5-2 互不串味)。
    其余三个断点与它们读的变量与 5-2 完全相同(同一趟 `Recd_OverLoad`)。
    """
    return _meas_event_roundtrip(ser, RVP_SPEC, wb=wb, wb_waived=wb_waived, wait=wait,
                                 sample_gap=sample_gap, nat_timeout=nat_timeout,
                                 jump_timeout=jump_timeout, bp_judge=bp_judge, bp_call=bp_call,
                                 bp_wrs=bp_wrs, bp_wre=bp_wre, bp_guard=bp_guard,
                                 judge_vars=judge_vars, call_vars=call_vars, wrs_vars=wrs_vars,
                                 wre_vars=wre_vars, guard_vars=guard_vars)
