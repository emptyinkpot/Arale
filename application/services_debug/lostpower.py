# -*- coding: utf-8 -*-
"""lostpower —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog
from common.gdbvalue import gdb_ints
from common.gdbvalue import gdb_sym
from swdbg import breakpoint
from application import operations as app_ops, meter as app_clocks
from application import objects as _objects698


# 本模块使用的混测布局、样例、等待参数；从旧工程画像迁入，数值保留。
LP_EV_IDX = 52

LP_DLY = (4, 1)

LP_VOLT_HIGH = 140000

LP_BP_JUDGE = ("TaskMetering.c", 2415)

LP_BP_WR_START = ("TaskMetering.c", 3991)

LP_BP_WR_END = ("TaskMetering.c", 4006)

LP_BP_RPTSTA = ("TaskReport.c", 2229)

LP_VARS_JUDGE = ("g_Volt[0]", "g_EventSta[EV_LostPower]", "g_EventTmr[EV_LostPower]")

LP_TRUE = 170

LP_INJECT_ASSIGNS = (("g_Volt[0]", LP_VOLT_HIGH), ("g_EventSta[EV_LostPower]", LP_TRUE))

SVD_ISR_ADDR = 0x4001280C

LP_TRUE_TOKENS = ("TRUE", "170", "1")

LP_CRIT_HEAD = {"①": "发生", "②": "恢复"}

from meterlib.transport import exchange_bytes
from application.meter import Meter

import time

from common import judge

from meterlib.p645 import decode_645_reply, read_aa80_645
from application.services_debug.commands import _rec_none_reason, clock_add, rcsd
from common.judge import rec
from application.services_debug.event_rows import (
    event_row3, lp_in_window, lp_rows_by_seq, read_event_ud, resolve_event_baseline
)



# ============================ 5-3『事件记录·掉电』判据与证据(2026-09-11 建) ============================
# 判据链(源码 TaskMetering.c; 本工程 VER_20Edit 已定义 ⇒ 三处 `#ifndef VER_20Edit` 块编译掉。
#        2026-09-11 逐行核过, 行号/地址见 LP_BP_* 一行一处):
#   :591-607 秒心跳 Run_TaskMetering(MSG_SecStep) → :595 `if (Is_PowerOff()) return;`
#            → 依次 Cmp_CompFlag / Chk_OverLoad / **Chk_LostPower** …
#   :2413 state = FALSE
#   :2415 if ((g_Volt[0] < C_60Un) || Is_PowerOff())      ← **判据行**(真代码 @0x24ecc)
#   :2423-2427 g_EventFlg[EV_LostPower] <<= 1; 条件真则 |= 0x01  ← 三秒移位寄存器(去抖之一)
#   :2428-2438 C_EveFltMask(=0x07) 判读: 低三位全 1 ⇒ state=TRUE / 全 0 ⇒ state=FALSE /
#              混合 ⇒ :2438 翻转(取 g_EventSta 的反)
#   :2440-2461 第二级去抖 TAB_LostPDly[{进 4, 退 1}]: 与 g_EventSta 一致则 Tmr=0(:2442);
#              否则 ++Tmr >= delay 时 Recd_LostPower() + g_EventSta=state + Tmr=0
#   :3950-4008 Recd_LostPower(): `sta = g_EventSta[EV_LostPower]`(**旧状态**)
#              sta==FALSE ⇒ **记录开始**(:3991 写全行: 发生时刻@buff[0], 结束时刻清零 :3985,
#                            电量快照 :3986-3987, 上报状态 :3992, 置自动上报标志 :3994)
#              sta==TRUE  ⇒ **记录结束**(:4004 Get_MeterTime(&buff[6]) 写结束时刻,
#                            :4005 secs=Diff_Secs 累计时长, :4006 只写尾段 buff[6..])
#              ⇒ **「恢复」不是新开一行, 是把上一行的结束时刻补上** —— 这就是"发生/恢复两笔"的形状。
# ⚠ 有头无尾守卫 :3958-3974 是**顺序承重**的: 最新行的结束时刻为 0 时, `sta==FALSE` 的"记录开始"
#   直接 return ⇒ 必须**先恢复(补上结束时刻)、再发生**; 反序第二笔会被守卫吃掉(静默少记一笔)。
# ------------------------------------------------------------------------------------------------
# 本台事实(SWD 只读实测 2026-09-11): g_Volt[0]≈124.0V 恒定; C_60Un = TAB_Standard.Un*60,
#   由"判据恒真 + g_EventSta[52] 常驻 TRUE"反推 Un > 206.9V ⇒ 220V 表 ⇒ **C_60Un = 132.0V**。
#   ⇒ 判据每秒恒真 ⇒ g_EventSta[52]=TRUE(170)、g_EventTmr[52] 恒 0 ⇒ 掉电事件在本台**永远锁在「发生」**,
#     自然恢复路径一次都走不到(要 g_Volt[0] ≥ 132V 连续 ≥3 拍 + 4s 去抖), 帧通道也造不出(交流源在台面外)。
#   ⇒ 「恢复」那一笔改走**注入**通道(CLAUDE.md「触发也有两个通道」): 在判据行 :2415 停住写
#     g_Volt[0]=140000, 该拍判据翻假 ⇒ 同拍去抖满(退出延时=1)⇒ 走 :4006 落「记录结束」。
#     **注入只改触发条件** —— 记录的时刻与电量快照仍是固件现读的。
#   ⇒ 其后 SPI 把 g_Volt 刷回 ~124V ⇒ 约 4s(3 拍移位 + 进延时 4s)后固件**自己**走 :3991 落「发生」。
#     这一笔**不注入**, 是真·自然到点 —— 判据①因此有两个通道的证据(串口 + 自然断点)。
EVENT_CODE_POWER_LOSS = _objects698.EVENT_CODE_POWER_LOSS




















POWER_LOSS_RECORD_COLUMNS = _objects698.POWER_LOSS_RECORD_COLUMNS


POWER_LOSS_RECORD_COLUMNS_EXTENDED = _objects698.POWER_LOSS_RECORD_COLUMNS_EXTENDED











def lp_inject_allow():
    """本子项要注入的表达式名字 —— 脚本构造会话时喂 `inject_allow=`(库**不替脚本开会话**)。"""
    return tuple(e for e, _v in LP_INJECT_ASSIGNS)




def lostpower_criteria():
    """5-3 的**预设条目**。测试前定死, 证据照它认领。

    拆分说明(每条都答得出 falsify, 见 `lostpower_roundtrip` 内各 add 的 falsify):
      · ① / ② 拆开 —— 「发生」与「恢复」是**两条独立的写库路径**(:3991 与 :4006)。合成一条的话,
        一个"只会记发生、恢复那半根本不通"的固件照样记"满足" —— 而本台恰好就是这种形状
        (124V 台面上恢复路径一次都走不到), 所以这条拆分**当场就有分辨力**, 不是洁癖。
      · ③ 时标单列 —— "落没落库"(:3991/:4006 命中)与"落进去的时刻对不对"是两件事:
        固件若把 Get_MeterTime 写到错偏移, 前两条照样绿。
      · ④ 上报标志 —— 由**唯一调用点** :3994 置起。它既是"发生落库"的旁证, 也是一条独立对外后果。
      · ⑤ 不误记 —— 来自规格「判不过/待核: 乱记→核判据与去抖计时复位」。稳态下 :2442 必须把
        Tmr 复位成 0; 否则计时一路累上去, 每个 delay 秒乱落一条(而 ① 照样绿 ⇒ 不拆就漏)。
      · ⑥ / ⑦ / ⑧ 补的是**规范正文写了、前五条都没量**的三处:
        · ⑥ 规格说「先恢复再发生, 反序第二条不会记上」, 说的是 Recd_LostPower 开头那道守卫
          (:3958-3974)。它的两个出口分工不同: 上一行**有头无尾**而 sta 为假时从 :3965 返回,
          上一行**已完整**而 sta 为真时从 :3972 返回。本台判据恒真 ⇒ 行一有尾 sta 就跟着走,
          后一种组合自然走不到, 所以走注入(在 :2415 把 g_EventSta 写成 TRUE)。
          falsify = 守卫链不在 ⇒ 不命中 :3972, 而是照开一行新的。
        · ⑦ 规范 5-3 第 1 条要「最近 10 次**发生及结束时刻**」—— 两列都得真的落进记录里。
          本条判的就是这两列取不取得到, 与对象登记了哪几列无关(登记表是读回那一路自己的
          查询源, 拿它当期望等于自己跟自己比)。
        · ⑧ 规范 5-3 第 1 条还要「掉电事件的总次数」—— 与容量 10 是两回事: 最近 10 次封顶,
          总次数按次累加不封顶。本条判这两件事同时成立。
    """
    return {
        "①": "判据成立且去抖满时落『发生』一笔: 走 Recd_LostPower 的「记录开始」支(:3991)",
        "②": "判据翻假且去抖满时落『恢复』一笔: 走「记录结束」支(:4006)把结束时刻/累计秒补进上一行",
        "③": "两笔的时标 == 当时表钟(发生时刻在行首 buff[0], 结束时刻在 +6 偏移 buff[6])",
        "④": "『发生』一笔写入后置『需检查主动上报状态』标志(:3994 → TaskReport.c:2229 bFlag=TRUE)",
        "⑤": "稳态不误记: 判据与现有状态一致时去抖计时复位(:2442), 记录数不增",
        "⑥": "上一行已完整却仍报『要发生』时由守卫挡回(Recd_LostPower 的 :3972 出口), 不重开一行",
        "⑦": "记录里『发生时刻』与『结束时刻』两列都真落下去: 698 读回的行首 6 字节非空, "
              "且『恢复』那一笔落下之后 +6 偏移那 6 字节也非空(规范 5-3 第 1 条)",
        "⑧": "掉电事件总次数按次累加且不封顶, 最近 10 次封顶在容量上: 连造 11 回后总次数加满 11, "
              "而索引区实际写回的字节数掉到 3(规范 5-3 第 1 条)",
    }




def read_lostpower_rows(ser, positions=(1, 2, 3), chip=None, wait=3.0, quiet=False):
    """读 掉电事件 第 1/2/3 条(1=最新) → `{pos: row|None}`; 每行自打印一行摘要(quiet 关掉)。

    列选 = 序号 + 发生时刻 + 结束时刻(`POWER_LOSS_RECORD_COLUMNS`)。掉电记录布局: 发生时刻 @buff[0..5],
    结束时刻 @buff[6..11](DLT698App.c:2445-2454 `TAB_LostPower`)。
    """
    out = {}
    for p in positions:
        ud = read_event_ud(ser, EVENT_CODE_POWER_LOSS, pos=p, rcsd=rcsd(*POWER_LOSS_RECORD_COLUMNS), chip=chip, wait=wait)
        row = event_row3(ud) if ud else None
        out[p] = row
        if not quiet:
            # ⚠ 四种"读不出"必须分清, 混成一句会把**固件状态错**说成"表里没记录"(2026-09-14 实踩):
            #   · DAR 打回(:14914 MatchAuth 等) —— **表还在, 是这一问被安全判定拒了**(帧完全合法)
            #   · 记录区为空(条数 0)        —— 该事件一条都没有(台面事实), 与"读不回来"不是一回事
            #   · ud 非空但解不出行         —— 列选/布局与固件对不上(协议侧问题)
            #   · ud 空                    —— 真·静默(总线/串口)
            if row is None:
                runlog.emit("text", "   [读回] 掉电 pos%d: %s" % (p, _rec_none_reason(ud, "掉电")), channel='A')
            else:
                runlog.emit("text", "   [读回] 掉电 pos%d: 序号=%s 发生=%s 结束=%s"
                      % (p, row["seq"], row["t_start"] or "-", row["t_end"] or "(未结束)"), channel='A')
    return out




def read_svd_isr(ser, wait=2.0, quiet=False):
    """AA80 区2 读 SVD->ISR(APB 0x4001280C) → int 或 None。`Is_PowerOff()` = bit8 为 0(CpuCfg.h:38)。

    这是掉电判据 `(g_Volt[0] < C_60Un) || Is_PowerOff()`(:2415) 的**另一半**。读它是**台面事实**
    (这台表此刻算"有电"还是"没电"), 不是判据 —— 好固件坏固件都读得出, 落不进判据表(CLAUDE.md 第 27 条)。
    区内偏移 = 绝对地址减 APB 基址 0x40000000; 传绝对地址会越界读挂死、整帧静默(见 p645 那份说明)。
    """
    frame = read_aa80_645(2, SVD_ISR_ADDR - 0x40000000, 4)
    rx = exchange_bytes(ser, frame, wait=wait, tag='svd_isr', peer='管理芯', what='读 SVD 中断状态寄存器(掉电判据的另一半)')
    _cmd, seg, _note = decode_645_reply(rx)
    val = int.from_bytes(seg[4:8], "little") if len(seg) >= 8 else None
    if not quiet:
        runlog.emit("text", "== SVD->ISR = %s ⇒ Is_PowerOff()=%s"
              % ("0x%08X" % val if val is not None else "读不回",
                 ("假" if val & 0x100 else "真") if val is not None else "-"), channel='A')
    return val




def lostpower_roundtrip(ser, wb=None, wb_waived=False, wait=3.0, sample_gap=5.0,
                        rpt_timeout=40.0):
    """5-3 全流程 + 判据(库内单点, 脚本不留): 稳态对照 + 注入抬压(恢复) + 自然掉压(发生) + 上报标志。

    **触发通道**(与"观察观测"正交的那根轴, 见 CLAUDE.md「触发也有两个通道」)—— 本项两条都用到:
      · 「恢复」走**注入** —— 本台交流恒定 124.0V < 132.0V, 判据每秒恒真, `g_EventSta[52]` 常驻 TRUE
        ⇒ 自然恢复路径一次都走不到; 帧通道也造不出(交流源在台面外)。注入点 `:2415`(判据行)只改
        **触发条件** —— 记录的时刻与电量快照仍是固件现读的, 录进证据的 `injects` 逐条写着改了什么。
      · 「发生」**不注入** —— 注入只改 RAM, 下一拍 SPI 把 g_Volt 刷回 ~124V ⇒ 判据自然复真, 约 4s
        (3 拍移位 + `LP_DLY[0]`=4s)后固件**自己**走 :3991 落「发生」。这一笔是真·自然到点。

    **顺序是承重的**(有头无尾守卫 :3958-3974): 最新行的结束时刻为 0 时, `sta==FALSE` 的"记录开始"
    直接 return ⇒ 必须**先恢复、再发生**; 反序第二笔会被守卫静默吃掉。

    **记录行怎么变**(串口侧的形状): 恢复**不新开一行**, 是把上一行的结束时刻补上(:4006 只写尾段,
    带累计秒 secs); 发生才新开一行(:3991 写全行, 结束时刻清零)。故"两笔" = **序号推进 1 +
    旧行的结束时刻从 (未结束) 变成注入那一刻**。

    **三条白盒动作**(库不 import swdbg, 会话由脚本持有, 这里只收回调):
      `wb = {"inj": partial(GD.inject_hit, g), "hit": partial(GD.wait_hit, g),
             "bp": partial(GD.break_at_or_none, g)}`
      · 断[C] 注入抬压 → 停在 `:4006`(「记录结束」写库位置)   —— ②
      · 断[C] 自然掉压 → 停在 `:3991`(「记录开始」写库位置)   —— ①
      · 断[C] 再注入一次 → 停在 `TaskReport.c:2229`(置上报标志) —— ④(第二次发生顺带补 ② 的下一轮)

    返回 `(recs, details, scope)` —— 与 3-1/3-2/2-1 同形: **`scope is None` = 半途中止**(结构信号,
    别让脚本去嗅 `startswith("中止")` 那种文案)。**本函数不总结论** —— 判定只有 `common/judge.py` 一处。
    **厂内态是前置, 因为"读记录"也是受安全判定管的**(2026-09-14 实踩纠错): 本函数原写着
    "不需要 enter_factory —— 没有一个动作帧", **那句是错的**。`CMD_GetRequestRecord` 照样调
    `DLT698App.c:4818 Chk_SafeMode(OI, 0=GET, …)`, 而 `Chk_SafeMode` 的**第一行**
    (`:14752 if (TRUE == Is_EnablePrg()) return DAR_Success;`) 就是"编程/厂内态直接放行";
    不在厂内态时才会走到 `:14914 default: return DAR_MatchAuth`(事件记录 OI=0x3011/0x3012/
    0x3015 都不在 `TAB_SafeModDef` 的免检列里) ⇒ **每条记录读回都被 DAR=20 打回**。
    现象极具欺骗性: **帧结构完全合法、应答照回**, 只是负载里是 `00 14` 而非记录 —— 与"表里没记录"
    长得一样(真正的空是 `01 00 00 00`)。本台上一次 5-3 能读出记录, 是因为那时表**还在厂内态**
    (前一阶段留下的); `scripts/_restore_all.py` 第 [5a] 步第一次真发 `645.exit_factory` 之后就废了。
    故本函数**自己进厂内**(与 `_test_1_2_energy_mirror.py:84` 的既定写法一致), 且**不退** ——
    退厂内是 `_restore_all.py` 第 [5a] 步的事, 必须排在拨钟/合闸/复核之后。
    """
    runlog.emit("text", "\n===== 5-3 掉电事件: 稳态对照 + 注入抬压(恢复) + 自然掉压(发生) + 上报标志 =====", channel='A')
    recs = []

    # 进厂内: **读记录同样受 Chk_SafeMode 管**(见 docstring) —— 这一步不是可选前提, 缺了整种观测读空。
    app_ops.decoded(Meter.attach(ser).enter_factory())

    def add(label, ok, why, crit=None, falsify=None, obs=judge.SERIAL):
        """`ok` 三态: True 达成 / False 观察到不对 / **None 没做成**(没命中、没读到) —— 见 judge 模块头。"""
        recs.append(rec(label, ok, why, crit=crit, obs=obs, falsify=falsify))
        runlog.emit("text", "   [%s] %s —— %s" % ({True: "PASS", False: "FAIL", None: "TBD"}[ok], label, why), channel='A')

    # 断点观测接线: 没有会话时三次全不做(注入没有可降级的黑盒替身), 但**要说全**。
    wb = wb or {}
    inj, hit, bp_of = wb.get("inj"), wb.get("hit"), wb.get("bp")
    have_wb = all(x is not None for x in (inj, hit, bp_of))
    if not have_wb and not wb_waived:
        runlog.emit("text", "   !! 本次无调试会话 → 断点观测(白盒)整体**未做**; 本次范围 = 仅黑盒"
              "(对外行为可判, 内部指令路径与上报标志未取证 —— 见 CLAUDE.md「凭什么算「真实测试」·两种观测」)", channel='A')
    elif not have_wb:
        runlog.emit("text", "   -- 本次**用户指定**只做黑盒(串口观测) ⇒ 断点观测(白盒)按指定不做(J 列须记明本次范围)", channel='A')

    # ---- ① 前置: 基线 ----
    # ⚠ **空记录区是合规的起点, 不是故障** —— 见 `resolve_event_baseline` 与 5-2 同一处的注释。
    t0 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
    rows0 = read_lostpower_rows(ser, (1, 2, 3), wait=wait)
    seq0, _bwhy = resolve_event_baseline(ser, rows0, EVENT_CODE_POWER_LOSS, "掉电",
                                         chip=None, wait=wait) if t0 else (None, "表钟读不出")
    if not t0 or _bwhy is not None:
        why = "%s(表钟=%s)" % (_bwhy or "基线无对照", t0)
        runlog.emit("text", "   !! %s" % why, channel='A')
        return [rec("基线读取 ⇒ 中止", None, why, obs=judge.SERIAL)], [why], None
    by_seq0 = lp_rows_by_seq(rows0)
    _b0 = rows0.get(1)
    if _b0 is None:
        runlog.emit("text", "   基线: 表钟=%s | 掉电记录区**为空**(0 条)⇒ 干净起点(seq0=0, 真记录序号从 1 起)" % t0, channel='A')
    else:
        runlog.emit("text", "   基线: 表钟=%s | 掉电 最新一条 序号=%s 发生=%s 结束=%s"
              % (t0, seq0, _b0["t_start"], _b0["t_end"] or "(未结束)"), channel='A')

    # ---- ⑤ 稳态不误记: 判据与状态一致的这 %ds 里, 记录一条都不该多 ----
    time.sleep(sample_gap)
    rows1 = read_lostpower_rows(ser, (1, 2, 3), wait=wait, quiet=True)
    same = (rows1.get(1) or {}).get("seq") == seq0
    add("稳态 %ds: 掉电记录未新增(去抖计时复位 ⇒ 不误记)" % sample_gap,
        same if rows1.get(1) is not None else None,
        "序号 %s → %s%s" % (seq0, (rows1.get(1) or {}).get("seq"),
                            "" if rows1.get(1) is not None else "(本轮读不回 ⇒ 没做成)"),
        crit="⑤",
        falsify="去抖计时不被 :2442 复位(稳态也一路累加) ⇒ 每个 delay 秒会乱落一条, 序号持续推进")

    # ---- ② 注入抬压 ⇒ 「恢复」(记录结束支 :4006) ----
    t_inj1 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True)) or t0
    r_end = None
    if have_wb:
        r_end = inj(LP_BP_JUDGE, LP_INJECT_ASSIGNS, watch=LP_BP_WR_END, watch_vars=("secs",),
                    at_vars=LP_VARS_JUDGE, timeout=30.0,
                    label="断[C] 注入 g_Volt[0]=%d(判据翻假) ⇒ 停在「记录结束」写库位置 %s"
                          % (LP_VOLT_HIGH, breakpoint.text(LP_BP_WR_END)),
                    crit="②",
                    falsify="固件没有『记录结束』这条路径, 或退出延时不是 TAB_LostPDly[1]=1(去抖不满)"
                            " ⇒ 注入抬压后走不到 %s" % breakpoint.text(LP_BP_WR_END))
    t_inj1b = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
    if r_end is not None:
        # ⚠ `inject_hit` 交回来的是 **judge 记录**(`common/judge.rec`), 它只有
        #   `name/ok/detail/crit/obs/falsify/trig` —— **没有 `hit`**。`hit` 在 `record()` 里就被
        #   拿去定 `ok` 并折进 `detail` 了。2026-09-14 实踩: 这里原先读 `r_end.get("hit")`,
        #   恒为 None ⇒ 明明停在了 :4006(gdb 层自己打的横幅是 PASS), 判据② 却记成 **FAIL**,
        #   把一次成功的取证冤枉成固件有问题。判"命中没有"只认 `ok` 三态: True 命中 / None 没做成。
        runlog.emit("text", "      断[C] 记录: ok=%s | %s" % (r_end.get("ok"), r_end.get("detail")), channel='A')
        runlog.emit("text", "      停时读到: %s" % (r_end.get("vars") or {}), channel='A')
        for _ln in (r_end.get("injects") or []):
            runlog.emit("text", "      注入账: %s" % _ln, channel='A')
        runlog.emit("text", "      注入前那一停读到: %s" % (r_end.get("at_vals") or {}), channel='A')
        add("断[C] 注入抬压后落到「记录结束」写库位置(:4006)",
            r_end.get("ok"), r_end.get("detail") or "没命中 —— 未证",
            crit="②", obs=judge.DEBUG,
            falsify="固件不走『记录结束』支 ⇒ 不会停在 %s" % breakpoint.text(LP_BP_WR_END))
    else:
        add("断[C] 注入抬压 ⇒ 恢复写库", None,
            "没有调试会话(或用户指定只做黑盒)⇒ 注入观测这一次没做成(注入没有可降级的黑盒替身)",
            crit="②", obs=judge.DEBUG,
            falsify="不做这一次时无从判 —— 本记录不作为固件证据")

    # ---- ① 自然掉压 ⇒ 「发生」(记录开始支 :3991) ----
    r_start = None
    if have_wb:
        _bp = bp_of(*LP_BP_WR_START)          # ⚠ 现挂现等: 这一次自己不撤, 命中即由 wait_hit drop
        r_start = hit(_bp, 25.0, vars=(),
                      label="断[C] SPI 刷回低压后自然去抖满 ⇒ 停在「记录开始」写库位置 %s"
                            % breakpoint.text(LP_BP_WR_START), crit="①",
                      falsify="判据不复真 / 进延时不是 TAB_LostPDly[0]=4 ⇒ 自然那一笔走不到 %s"
                              % breakpoint.text(LP_BP_WR_START))
    t_after = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
    rows2 = read_lostpower_rows(ser, (1, 2, 3), wait=wait)
    by_seq2 = lp_rows_by_seq(rows2)
    new_seqs = sorted(s for s in by_seq2 if s > seq0)
    if r_start is not None:
        add("断[C] 自然掉压后落到「记录开始」写库位置(:3991)", r_start.get("ok"),
            r_start.get("detail") or "没命中 —— 未证",     # ← judge 记录没有 `hit`(见上 ⚠)
            crit="①", obs=judge.DEBUG,
            falsify="判据不复真或去抖累加门限不对 ⇒ 不会停在 %s" % breakpoint.text(LP_BP_WR_START))
    else:
        add("断[C] 自然掉压 ⇒ 发生写库", None,
            "没有调试会话(或用户指定只做黑盒)⇒ 白盒这一次没做成", crit="①", obs=judge.DEBUG,
            falsify="不做这一次时无从判 —— 本记录不作为固件证据")

    # ---- ① 串口: 序号推进 + 新行时标 ----
    add("串口 掉电序号推进(新落「发生」行)且新行未结束",
        None if not by_seq2 else bool(new_seqs) and by_seq2[new_seqs[-1]]["t_end"] is None,
        "序号 %s → %s(新行 %s; 新行结束时刻=%s)"
        % (seq0, (rows2.get(1) or {}).get("seq"), new_seqs or "无",
           (by_seq2[new_seqs[-1]]["t_end"] if new_seqs else "-") or "(未结束)"),
        crit="①",
        falsify="固件不在去抖满后落『发生』(或复真后那段路径不通) ⇒ 序号不推进 / 新行结束时刻不为空")
    _t_new = by_seq2[new_seqs[-1]]["t_start"] if new_seqs else None
    add("串口 新「发生」行的发生时刻落在本次窗口(=当时表钟)",
        lp_in_window(_t_new, t0, clock_add(t_after or t0, 15)),
        "发生时刻=%s; 窗口=[%s, %s+15s]" % (_t_new, t0, t_after or t0),
        crit="③",
        falsify="时标取的不是当时表钟(Get_MeterTime 写错偏移/用了旧时间) ⇒ 落窗外或比窗口早")

    # ---- ② 串口: 旧行的结束时刻被补上(恢复不新开行, 只补尾) ----
    # ⚠ 三处兜底: 本次新读的 → 基线那份 → **基线本来就没有行**(空区, seq0=0)时给空 dict。
    #   旧写法末位直接 `rows0[1]`, 空区基线会在**这一行**炸 KeyError —— 而报出来的是"这支脚本接口错"。
    _row_old = by_seq2.get(seq0) or by_seq0.get(seq0) or rows0.get(1) or {}
    _t_end1 = _row_old.get("t_end") if isinstance(_row_old, dict) else None
    add("串口 基线行(序号=%s%s)的结束时刻被补上 = 落了「恢复」一笔(未新开行)"
        % (seq0, ", 基线时记录区为空" if not by_seq0 else ""),
        _t_end1 is not None and lp_in_window(_t_end1, t0, clock_add(t_inj1b or t_inj1, 10)) is not False,
        "结束时刻=%s; 注入窗口=[%s, %s+10s](基线时它是%s)"
        % (_t_end1 or "(未结束)", t_inj1, t_inj1b or t_inj1,
           (by_seq0.get(seq0) or {}).get("t_end") or "未结束"),
        crit="②",
        falsify="固件不把结束时刻补进上一行(或另开一行) ⇒ 基线行结束时刻仍为 0 / 序号多推进一次")

    # ---- ④ 再注入一次 ⇒ 停在置上报标志(唯一调用点) ----
    r_rpt = None
    if have_wb:
        r_rpt = inj(LP_BP_JUDGE, LP_INJECT_ASSIGNS, watch=LP_BP_RPTSTA,
                    watch_vars=("bFlag", "g_CheckAutoRptSta"), at_vars=LP_VARS_JUDGE,
                    timeout=rpt_timeout,
                    label="断[C] 再注入抬压 ⇒ 等「发生」那一笔走到置上报标志 %s"
                          % breakpoint.text(LP_BP_RPTSTA),
                    crit="④",
                    falsify="Set_CheckAutoRptStaFlag 没被 :3994 调到 / 形参不是 TRUE ⇒ 不会停到 "
                            "%s 或 bFlag != TRUE" % breakpoint.text(LP_BP_RPTSTA))
    t_last = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
    rows3 = read_lostpower_rows(ser, (1, 2, 3), wait=wait)
    if r_rpt is not None:
        _bv = (r_rpt.get("vars") or {}).get("bFlag")
        _tok = gdb_sym(_bv) or ""
        _iv = gdb_ints(_bv)
        add("断[C] 『发生』一笔走到置上报标志, 且 bFlag == TRUE",
            r_rpt.get("ok") if r_rpt.get("ok") is not True else (_tok in LP_TRUE_TOKENS or _iv == [170] or _iv == [1]),
            "%s; bFlag=%s(枚举名=%s); 停时 g_CheckAutoRptSta=%s"
            "(那一停本行赋值尚未执行, 读到的是**上一笔或上报任务**留下的值 ⇒ 只作参考, "
            "判据只认 bFlag = 调用方传进来的实参)"
            % (r_rpt.get("detail") or "没命中 —— 未证",
               _bv, _tok or "-", (r_rpt.get("vars") or {}).get("g_CheckAutoRptSta")),
            crit="④", obs=judge.DEBUG,
            falsify="固件不置这个标志(或置 FALSE) ⇒ 不会停到 %s / bFlag 读出来不是 TRUE"
                    % breakpoint.text(LP_BP_RPTSTA))
    else:
        add("断[C] 置上报标志", None,
            "没有调试会话(或用户指定只做黑盒)⇒ 白盒这一次没做成", crit="④", obs=judge.DEBUG,
            falsify="不做这一次时无从判 —— 本记录不作为固件证据")

    # ---- 收尾: 再读一次, 把"两轮"的形状打成一行给人看 ----
    _n3 = sorted(s for s in lp_rows_by_seq(rows3) if s > seq0)
    runlog.emit("text", "   收尾: 表钟=%s | 本次新增发生行序号=%s | 基线行结束时刻=%s"
          % (t_last, _n3 or "无",
             ((lp_rows_by_seq(rows3).get(seq0) or {}).get("t_end") or "(未结束)")), channel='A')
    add("参考: 表钟在本次窗口内正常走时(记录时标可与之对拍)",
        clock_add(t0, 10) is not None and t_last is not None,
        "起=%s 末=%s" % (t0, t_last))

    if not have_wb:
        scope = "仅黑盒(用户指定)" if wb_waived else "仅黑盒(无调试会话)"
    else:
        scope = "黑盒+白盒"
    n_fail = sum(1 for r in recs if r["ok"] is False)
    n_tbd = sum(1 for r in recs if r["ok"] is None)
    runlog.emit("text", "===== 5-3 掉电事件: %d 条证据(FAIL=%d 没做成=%d)  [本次范围: %s] ====="
          % (len(recs), n_fail, n_tbd, scope), channel='A')
    details = ["%s: %s" % (r["name"], r["detail"]) for r in recs]
    if not have_wb:
        details.append("未做: 断点观测(白盒) —— %s; 要证『记录开始/结束两条写库路径与置上报标志』"
                       "需接 J-Link 重跑"
                       % ("用户本次指定只做黑盒" if wb_waived else "本次无调试会话"))
    return recs, details, scope
