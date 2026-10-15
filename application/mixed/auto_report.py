# -*- coding: utf-8 -*-
"""auto_report —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.mixed.commands。"""
from application import objects as _objects698

import meterlib.p698 as _defs_p698

# 本模块使用的混测布局、样例、等待参数；从旧工程画像迁入，数值保留。
AR_PLC_M = 3

AR_RPT_NUM = 3

AR_INJ_TIME = ("TaskTime.c", 275)

AR_BPT_RPT = ("TaskReport.c", 1632)

AR_BPT_SEND = ("TaskReport.c", 2050)

AR_AT_VARS = ("rptnum", "event", "g_ReportIdx[3][0].bit.eve",
              "TAB_ReportObj[g_ReportIdx[3][0].bit.eve].OAD")

AR_VARS_SEND = ("buff", "len", "TAB_RevByte", "g_FollowSta[3]", "g_AutoRptNum", "g_AutoRptGap")

AR_TIME_VARS = ("g_MeterTime", "g_MeterTime_Backup")

AR_SETTLE = 3.0

AR_POST_VARS = ("g_AutoRptNum", "g_AutoRptGap")

AR_KEEP_ZERO = ("g_FollowMod", "g_ReportEn", "g_ReportMod", "g_AutoRptNum")

AR_FOLLOW_BIT = 0x00004000

AR_ASSIGN_TIME = [("g_MeterTime[5]", "g_MeterTime[5] - 1"), ("g_AutoRptGap", "10")]

AR_ASSIGN_RPT = [("g_FollowSta[3]", "0x00004000"), ("g_AutoRptGap", "0")]

AR_APDU_EVENT = "51 30 2E 02 00"

AR_APDU_ARRAY = "01 33 20 02 00 01 01"

AR_APDU_FOLLOW = "20 15 02 00 01 04 20"

AR_FRAME_TAIL = 0x16

AR_FRAME_CMD = 0x83

AR_FRAME_AF = 0x05

AR_FRAME_CA = 0x00

AR_MAX_SEND = 3

AR_GAP_LAST = 15

AR_GAP_IDLE = 10

AR_SEND_WAIT = 25.0


from application.mixed.commands import P, gdb_bytes, gdb_ints






AUTO_REPORT_CLOCK_ERROR_OAD = _objects698.AUTO_REPORT_CLOCK_ERROR_OAD
















































# ==================== 13-1『主动上报』判据与证据 ====================
# 判过: 事件发生 → 按周期上送 → 应答/超时后标志复位; 帧内容含该事件对象与状态字。
#
# ---- 源码现场(Application\TaskReport.c; 行号逐条核过 `info line`) ----
#   `Chk_ReportSta` 与 `Auto_Report(C_AutoRptGap)` 在同一拍背靠背(:865-866), 前者汇聚、后者组帧:
#     :1562-1566 for (port…) { g_FollowSta[port] &= TAB_RptMask; g_FollowSta[port] &= g_FollowMod[0]; }
#     :1582-1589 掉电事件 → rptnum[0] = C_AutoRptNum;  其余事件 → rptnum[1] = C_AutoRptNum
#     :1599-1605 `(g_FollowSta[PT_PLC_M] & g_FollowMod[0]) != 0` 那条**跟随入队**支
#     :1613-1621 g_ReportEn[1] != 1 或 g_ReportEn[3+PT_PLC_M] != 1 → event = FALSE
#     :1624-1631 两个 rptnum 各自钳到 ≤ C_AutoRptNum
#     :1632-1638 `if (g_AutoRptNum[i] < rptnum[i]) g_AutoRptNum[i] = rptnum[i];`(**只抬不降**)
#   `Auto_Report`:
#     :1773 if ((g_ReportEn[1] != 1) || (g_ReportEn[3+PT_PLC_M] != 1)) { g_AutoRptGap = 0; return; }
#     :1793-1802 钳到 u8AutoRptGap → 非 0 则 −−; (g_AutoRptGap != 0) || (两个 g_AutoRptNum 都为 0) → return
#     :1808-1819 掉电支: PIID = C_AutoRptNum − g_AutoRptNum[0]
#     :1848-1862 非掉电支: 88 01 <PIID> 01 33 20 02 00 01 01 <计数占位> 51 <OAD 4B 大端>
#     :1865-1902 事件循环: .bit.rpt = 1(:1875) → 计数++(:1891) → 51 + OAD(:1892-1896)
#     :1904-1909 计数 == 0 → 把计数与列表头一起撤掉
#     :1911-1932 跟随支(**g_FollowMod[1] == 0 且 g_FollowSta[PT_PLC_M] != 0 才进**):
#                `20 15 02 00 01 04 20` + 4B(= `sta` 按 TAB_RevByte 逐字节变换, 低字节先)
#     :1934-1938 计数 == 0 → g_AutoRptNum[1] = 0; return
#     :2033-2049 帧壳: len = outAddr − 1 + 2; 68 <len LE 2B> 83 05 <表号 6B> 00 … <FCS> 16
#     :2050-2065 Send_Report(buff, len+2) 之后**才**递减 g_AutoRptNum[i]、复位 g_AutoRptGap = u8AutoRptGap;
#                两个计数都为 0 时再 g_AutoRptGap += 5
#
# ---- 三条判据各归哪种观测 ----
#   ①②③④⑤ **都只有断点观测给得出**: 事件靠注入造(见下), 而 `rptnum`(Chk_ReportSta 的栈上局部)与
#   `buff`/`len`(Auto_Report 的栈上局部)在串口上根本读不到; AA80 只读得到全局量。
#   ⑥ 本台**证不了**(见 auto_rpt_criteria 的 ⑥)。本项**没有可降级的黑盒替身**。
#
# ---- 为什么事件必须注入造 ----
#   时钟故障的帧通道是"发一帧校时"(645 0x08 广播 / 0x14 写 DI 0400010C), 而**每条校时路都走
#   Set_MeterTime**, 它同时刷 RAM 镜像与 RTC 硬件 ⇒ 帧通道只能造出真故障, 造不出"表判定的那一刻"。
#   注入点 `TaskTime.c:275` 与 5-8 同一条(把 `g_MeterTime` 的月字节 −1 造时钟倒退)。
#
# ---- 三轮帧为什么不靠真实周期等 ----
#   `g_AutoRptGap` 每拍 −1, 初值 10 ⇒ 帧间隔 ~10s, 三轮要等 ~20s。而"周期"这条判据问的是
#   「帧送完之后 `g_AutoRptGap` 被复位为 u8AutoRptGap」(:2060), 与"等多久"无关 ——
#   故每轮在 :1632 把 `g_AutoRptGap` 一起注入成 0, 让当拍就成组。这是**压缩等待**, 不碰任何判据
#   阈值: 帧数仍由固件自己的 `g_AutoRptNum[1]` 递减决定, 复位仍读同一个变量。
#
# ---- 跑完台面留下什么 ----
#   注入由 `inject()` 的 `close()` 自动还原(白名单点名了才写得进去); 但**表钟被 −1 个月**的那一次
#   不还原(那是它自己走的 Set_MeterTime 路径), 故跑完必须 `python scripts/_restore_all.py` 拨钟。
#   跑中会先 `enter_factory`, 台面留厂内态 —— 同一条复位命令收。
AR_FALSIFY = {
    "①": "时钟故障已记档, 但 Chk_ReportSta 没把它排进主动上报队列 —— 停 断[A] `TaskReport.c:1632` "
          "读到 `rptnum[1] != C_AutoRptNum(3)`(或 `rptnum[0] != 0`): :1582-1589 那一路的判定没过, "
          "或 :1613-1621 `g_ReportEn` 把它整条否掉",
    "②": "断[B] 那一帧的 APDU 里搜不到 `51 30 2E 02 00`, 或事件列表计数为 0 —— 说明 :1865-1902 "
          "那段事件循环没把这笔事件写进载荷(帧壳组对了, 内容却是空的)",
    "③": "同一帧里搜不到 `20 15 02 00 01 04 20`, 或其后 4 字节与本机按 `TAB_RevByte` 算出的 "
          "`g_FollowSta[PT_PLC_M]` 变换值不同 —— :1918-1931 那段组帧块或位序变换写错了",
    "④": "三轮帧的 `g_AutoRptNum[1]` 不是 3→2→1、或帧后 `g_AutoRptGap` 没落回 (0, u8AutoRptGap] "
          "—— :2051-2065 那段递减/复位写错或漏执行",
    "⑤": "交给 `Send_Report` 的那一段帧壳不合规: 起头不是 `68`、CMD≠`83`、AF≠`05`、尾≠`16`、"
          "CA≠`00`, 或两个 LEN 字节与 `len` 对不上 —— :2033-2049 组帧写错",
}




def ar_inject_allow():
    """13-1 要注入的表达式名字 —— 脚本构造会话时喂 `inject_allow=`(库**不替脚本开会话**)。

    白名单按名字点名、不按值(同 5-8 / 12-3): 改注入什么值, 名单一个字都不用动。
    ⚠ 两处注入名单里 `g_AutoRptGap` 各出现一次(造事件置 10 / 每轮成组置 0), 故去重。
    """
    out = []
    for e, _v in tuple(AR_ASSIGN_TIME) + tuple(AR_ASSIGN_RPT):
        if e not in out:
            out.append(e)
    return tuple(out)




def auto_rpt_criteria():
    """13-1『主动上报』的预设条目。库内单点, 测试前定死。

    ⚠ ⑥ 本台**证不了**: 上送走载波(`TAB_PortOAD[PLC_M] = F2090201`, DLT698App.c:3227),
      台上无集中器/载波主站收帧。故写 `unprovable`, 整项据此记未定论 —— 不记 `_suite.py` 的`台面`项:
      本项其余五条都做得出, 按硬性规矩 27「只有半段够不到就仍记`可跑`」。
    ⚠ ①②③④⑤ 都要**注入 + 断点**(事件造不出、局部量读不回)⇒ 台面没接探针时五条一起落
      `ok=None`(没做成), 与"固件不上报"是两件事。本项**没有可降级的黑盒替身**。
    """
    return {
        "①": "Chk_ReportSta 汇聚: 非掉电事件排进主动上报队列, `rptnum[1] == C_AutoRptNum(3)` "
              "且 `rptnum[0] == 0`(掉电那一路空)",
        "②": "上报内容/新增上报事件列表: 断[B] 那一帧的 APDU 里, 事件列表 D_Array 的计数 ≥ 1, "
              "且列表里含 D_OAD 标签 `51` 与时钟故障 OAD `30 2E 02 00`",
        "③": "上报内容/跟随上报状态字: 同一帧里含 `20 15 02 00 01 04 20` 与紧随的 4 字节, "
              "且这 4 字节等于同一刻 `g_FollowSta[PT_PLC_M]` 按 "
              "`TAB_RevByte[tmp&0x0F]<<4 | TAB_RevByte[tmp>>4]` 逐字节变换(低字节先)的结果",
        "④": "上报次数与周期: 一轮事件对应 C_AutoRptNum(3) 帧; 每送出一帧 `g_AutoRptNum[1]` "
              "递减(3→2→1→0), `g_AutoRptGap` 复位为 u8AutoRptGap(10s)",
        "⑤": "帧链路层自洽: 交给 Send_Report 的那一段起 `68`、CMD=`83`、AF=`05`、尾 `16`, "
              "两个 LEN 字节与 `len` 自洽, CA=`00`",
        "⑥": {"text": "帧真上送到对端、且对端应答后标志复位",
              "unprovable": "上送走载波(TAB_PortOAD[PLC_M] = F2090201, DLT698App.c:3227), "
                            "台上无集中器/载波主站收帧, Send_Report 送出去的那一帧没有任何东西能收。"
                            "要证须在台上接一台载波主站录帧, 或改烧一版走 485 口的固件重跑"},
    }






def ar_u8s(text, n):
    """gdb 打印的一个 `INT8U` 数组 → 定长 `[int]`; 读不到 / 凑不齐 → None。

    ⚠ **必须走 `gdb_bytes`**: 本表 gdb 把 `INT8U[]` 印成字符串字面量(`"\\000\\003"`),
      拿 `gdb_ints` 去抠会把八进制当十进制(见 `gdb_bytes` 的 ⚠)。`rptnum`/`g_AutoRptNum`
      正是 `INT8U[]`, 这一条是承重的。
    """
    t = str(text or "").strip()
    if not t or "optimized out" in t or "No symbol" in t:
        return None
    if t.startswith('"') or t.startswith("'"):
        b = gdb_bytes(t)          # ⚠ 字符串字面量: 三位八进制必须按八进制解
        return [x & 0xFF for x in b[:n]] if len(b) >= n else None
    iv = gdb_ints(t)              # 标量与 `{…}` 两种印法都走这条(数组/单个 `INT8U` 都在内)
    return [x & 0xFF for x in iv[:n]] if len(iv) >= n else None




def ar_u32s(text, n):
    """gdb 打印的一个 `INT32U` 数组 → 定长 `[int]`; 读不到 / 凑不齐 → None。

    元素是 32 位、gdb 印成十进制数, 故直接抠数(`g_FollowMod` 是 `INT32U[3]`)。
    """
    t = str(text or "")
    if not t or "optimized out" in t or "No symbol" in t:
        return None
    iv = gdb_ints(t)
    return [x & 0xFFFFFFFF for x in iv[:n]] if len(iv) >= n else None




def ar_u32(text):
    """gdb 打印的**一个 32 位量** → int; 读不到 → None。

    吃三种印法: `16384` / `0x4000`(标量) 与 `"\\000@"`(万一被印成字符串字面量)。
    ⚠ 与 `gdb_ints` 的分野: 那个对单个标量也返回列表, 而调用方要"读不到必须是 None"。
    """
    t = str(text or "").strip()
    if not t or "optimized out" in t or "No symbol" in t:
        return None
    if t.startswith('"') or t.startswith("'") or "{" in t:
        b = gdb_bytes(t)
        if len(b) >= 4:
            return sum((b[i] & 0xFF) << (8 * i) for i in range(4))
    iv = gdb_ints(t)
    if len(iv) >= 4:
        return sum((iv[i] & 0xFF) << (8 * i) for i in range(4))
    return (iv[0] & 0xFFFFFFFF) if iv else None




def ar_rev4(sta, rev):
    """按固件 `TaskReport.c:1925-1931` 把状态字变换成那 4 个字节(低字节先)。

    逐字节: `tmp = sta; sta >>= 8; out = TAB_RevByte[tmp & 0x0F] << 4 | TAB_RevByte[tmp >> 4]`。
    ⚠ `tmp` 在固件里是 `INT8U`(否则 `tmp >> 4` 会越出那张 16 项表) —— 这里照它的宽度取低 8 位。
    """
    out = bytearray()
    for _ in range(4):
        t = sta & 0xFF
        out.append(((rev[t & 0x0F] << 4) | rev[t >> 4]) & 0xFF)
        sta >>= 8
    return bytes(out)
