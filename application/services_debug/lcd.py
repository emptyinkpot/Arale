# -*- coding: utf-8 -*-
"""lcd —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog
from swdbg import breakpoint

from common import judge
from application.services_debug import watch
from common.judge import rec
from application.services_debug.keep import KP_ST_ALLOWON, KP_ST_ALLOWONKP, KP_ST_RELAYONKP, KP_ST_TXT
from application.services_debug.relay import ST_RELAY_ON, n8txt



# ==================== 12-2『保电功能·液晶是否显示拉闸』判据与证据(2026-09-22 建) ====================

#   命令态为"非合闸类"时液晶上显“拉闸”两字; 与实际液晶目测一致。
#
# ---- 判据链(源码; 行号逐条离线核过 `info line` / `info scope`) ----
#   TaskDisplay.c:699   Run_TaskDisplay 收到 MSG_SecStep(每秒一次)整块重画:
#                       `Clear_DispBuf()` → `Disp_Others()` → `ST75263S_Refresh()`。
#                       这条路径上**没有** g_LampTimer 判据(那条只在 :919 Run_StopDisp 停电环里)
#                       ⇒ 本台带电, 影子缓冲每秒被重画一次, AA80 读到的就是最新一帧。
#   TaskDisplay.c:3824  Disp_Others 的总闸: `if (Is_StopDispStatus() == FALSE) return;`
#   TaskDisplay.c:3961  Is_StopDispStatus() 判的是 g_DispStatus(画像已登记该变量); 名字与语义相反 ——
#                       它真 = 处于正常显示窗口(`>ST_FullDisp(0) && <ST_StopDisp(7)` = 1..6),
#                       故 :3824 那句的真意是"不在 1..6 就不画"
#   TaskDisplay.c:3867  `if (Get_VoltStatus() == TRUE) {`
#   TaskDisplay.c:3869    `if (Get_RelayCmd() < ST_RelayOn) {`      ← **本条判据的那道闸**
#   TaskDisplay.c:3871      `Curr_Value = Status_Zone_Offset[6];`
#   TaskDisplay.c:3872      `Fill_La__Zha_(Curr_Value);`
#   TaskDisplay.c:3876/77   `Curr_Value = Status_Zone_Offset[7]; Fill_Jie_Ti_x(Curr_Value, 0);`
#                       ⚠ :3877 **不在** :3867 那个 volt 块里(缩进与 :3867 同级, `cat -A` 核过)
#                         —— 它无条件画, 故拿它当**对照区**(理由见下面那组常量的注)。
#   TaskDisplay.c:3817  `Status_Zone_Offset[9] = {0, 9, 19, 28, 37, 49, 85, 109, 193}`
#                       ⇒ [6] = 85(“拉闸”左端) / [7] = 109(“阶梯T1”左端)
#   LCDcode.h:192       `Fill_La__Zha_(n)`  = DrawChar(n,68,3,…) + DrawChar(n+12,68,4,…) 两块 12×12
#   LCDcode.h:197       `Fill_Jie_Ti_x(n,m)` = DrawChar(n,68,m,Font_Status_Zone_Ladder_Tx_8x12P,…) 一块 8×12
#   ST75263S.c:9        `INT8U lcd_buffer[LCD_BUFFER_SIZE]`  (LCD_WIDTH 208 / LCD_PAGES 10)
#   ST75263S.c(~490)    DrawPixel: `page = y/8; bit = y%8; addr = page*208 + x;` 置位/清位
#   TaskRelay.c:51-66   TAB_RelaySta[命令行][现态-1] —— 阶梯每一步的落点由它算(库内走 `kp_expect`)
#   DLT645App.c:3416    TAB_RelayCmdR = {0x1A,0x1B,0x1C,0x1D,0x1E,0x3A,0x3B,0x2A,0x2B}
#
# ⚠ **拉闸那一步的落点钉不住, 只能钉谓词** —— TaskRelay.c:887-920: 收到拉闸命令时 newSta 先落
#   ST_WaitOffR(10); `g_RelayTmr = u16Lag_Cutoff`(= ID_SwOffDly, 读不到时 TAB_SwOffDly[0]) 落在
#   1..9999 就停在 10, 否则当场翻 ST_RlyOffR(1); 停在 10 的再由 :577 的状态机倒计时翻到 1。
#   1 与 10 都满足那道显示闸(`< ST_RelayOn`), 所以判据不关心是哪一个。
# ⚠ 但**"非合闸"≠"≠合闸"**: :3869 是个纯数值比较 `Get_RelayCmd() < ST_RelayOn(8)`, 而
#   ST_WaitOffR = 10 > 8 ⇒ 停在 10 的那一瞬**不画**“拉闸”。故阶梯每一步发完都要**轮询到落进谓词**
#   再读数, 不能发完就立刻读(否则读到的可能是 10, 会误判成"固件不画")。
#
# ---- 影子缓冲里那两块窗口(全部由下面的常量算出, 一个数都不写死) ----
#   y=68 ⇒ 落在 page 8 与 page 9; “拉闸” n=85 ⇒ x 85..108(24B);
#   “阶梯T1” n=109 ⇒ x 109..116(8B)。窗口 = (起点 85, 长 32), 前 24B = 拉闸区, 后 8B = 对照区。
#   ⚠ 字是 12 像素高、y=68 起, **跨 page 8/9 两页**, 只读一页会漏掉一半笔画 —— 故两页都读。
#   ⚠ page 8 按整字节读会把 **y64..67 也读进来**: DrawPixel 是 `page=y/8; bit=y%8`,
#     所以 page 8 覆盖 y64..71, 而这两个字只占 y68..79(= page 8 的高 4 位 + page 9 全 8 位)。
#     y64 恰好是主数字行(`Decode_MainLine` 的 24×48 大字, y=17..64)的最下一行, 它随屏上
#     数字变 —— 不掩掉的话, “拉闸字各态逐字节相同”会被这行像素顶成假 FAIL。故 page 8
#     那一页的字节一律过 LCD_P0_MASK。⚠ 这是**把不属于该字形的像素剔出去**, 不是放宽判据。
#   ⚠ 对照区是**反静默**用的: 它无条件画, 所以它全 0 = 整条显示路径没跑(或 :3877 被去掉),
#     而不是"没画拉闸" —— 只看拉闸区时, 这两种在账本里长得一模一样。
LCD_WIDTH_PX = 208             # ST75263S.c 的 LCD_WIDTH(一页的字节数)


LCD_PAGE_H   = 8               # 一页几位


LCD_P0_MASK  = 0xF0            # page 8 上只有高 4 位(y68..71)属于这两个字; 低 4 位是 y64..67


LCD_STATUS_Y = 68              # Fill_La__Zha_ / Fill_Jie_Ti_x 的 y


LCD_LZ_X     = 85              # Status_Zone_Offset[6]


LCD_LZ_W     = 24              # 两块 12×12


LCD_LADDER_X = 109             # Status_Zone_Offset[7]


LCD_LADDER_W = 8               # 一块 8×12


LCD_WIN = tuple(((LCD_STATUS_Y // LCD_PAGE_H + p) * LCD_WIDTH_PX + LCD_LZ_X,
                 LCD_LZ_W + LCD_LADDER_W)
                for p in (0, 1))                     # → ((1749, 32), (1957, 32))




def lcd_window_blocks(tag="lcd"):
    """影子缓冲那两块窗口 → `[(名, 绝对地址, 长度)]` 供 `W.aa80_ram_snapshots`(**纯规划, 不碰串口**)。

    ⚠ 地址一律现算: 基址由 `swdbg.resolve.resolve("lcd_buffer")` 现算, 块内偏移由上面那组常量算出
      —— 别在这儿写死 `0x200090E0` 或 `1749`。AA80 那条路的**区内偏移**折算在 `aa80_ram_snapshots` 里做。
    基址解析不到 → 空表(读只读得到空表, 由 `lcd_window_obs` 记成"读不到")。
    """
    rec_ = watch._pvar_addr("lcd_buffer")
    if not rec_:
        return []
    return [("lcd_%s_p%d" % (tag, i), rec_[0] + LCD_WIN[i][0], LCD_WIN[i][1]) for i in (0, 1)]




def lcd_window_obs(got, state, tag="lcd"):
    """`W.aa80_ram_snapshots` 读回的两页 → 本态的观察点 `{"state", "tag", "lz", "ladder"}`。

    拉闸区 = 两页各前 24B 拼起来(48B); 对照区 = 两页各后 8B 拼起来(16B)。取两页是因为字跨页(见上)。
    page 8 那一页的字节过 `LCD_P0_MASK`, 只留字真正占的高 4 位(理由见上面那段 ⚠)。
    读不到的那一块给 `None`(不是空字节串) —— 判据那边靠 `is None` 分"没读到"与"读到全 0",
    这两件事结论相反(见 `lcd_judge_lz_low` 的 falsify)。
    """
    lz, ladder = b"", b""
    for pg in (0, 1):
        b = (got or {}).get("lcd_%s_p%d" % (tag, pg))
        if b is None or len(b) < LCD_LZ_W + LCD_LADDER_W:
            lz, ladder = None, None
            break
        if pg == 0:
            b = bytes(v & LCD_P0_MASK for v in b)   # 剔掉 y64..67(主数字行), 见上面那段 ⚠
        lz += b[:LCD_LZ_W]
        ladder += b[LCD_LZ_W:LCD_LZ_W + LCD_LADDER_W]
    runlog.emit("text", "   影子缓冲[%s]: 拉闸区=%s | 对照区=%s"
          % (tag, lz.hex(" ").upper() if lz else "(读不到)",
             ladder.hex(" ").upper() if ladder else "(读不到)"), channel='A')
    return {"state": state, "tag": tag, "lz": lz, "ladder": ladder}




def lcd_relay_criteria():
    """12-2『保电功能·液晶是否显示拉闸』的预设条目。库内单点。

    ⚠ ⑦ 本台证不了: 判据要的是"**实际液晶**上看见“拉闸”", 而四条通路读的都是内存里的影子缓冲
      (`lcd_buffer`) —— 那是**驱动液晶的那一份数据**, 不是玻璃上真出现的像素(驱动断线/背光坏/段码
      没接, 影子缓冲照样是对的)。要证须有人在台边目测, 或接液晶驱动输出做电气观测。
      故写 `unprovable`, 整项据此记未定论 —— 不是 `_suite.py` 的`台面`项: 本项其余七条都做得出,
      按硬性规矩 27「只有半段够不到就仍记`可跑`」。
    """
    return {
        "①": "五态阶梯逐级到位: 645 0x1C 的 0x1A/0x1B/0x3A/0x1C/0x3B 各发一次, "
              "g_RelayCmd[0] 依次落进 非合闸侧→ST_AllowOn(6)→ST_AllowOnKp(7)→ST_RelayOnKp(9)→ST_RelayOn(8)",
        "②": "非合闸态(6/7 与拉闸侧) `TaskDisplay.c:3872` **被执行**, 且那一刻 `Curr_Value == "
              "Status_Zone_Offset[6]`(= 85, “拉闸”两字的左端)",
        "③": "合闸态(8/9) `TaskDisplay.c:3872` **不**被执行(否定期望) —— 阳性对照是 ②",
        "④a": "影子缓冲拉闸区(两页各前 24B, 共 48B; 页0 只取高 4 位)在**非合闸态**非全 0 且各态**逐字节相同**",
        "④b": "影子缓冲拉闸区在**合闸态**(8/9)该 48B **全 0**",
        "⑤": "对照区(两页各后 8B, 共 16B, “阶梯T1”那块 8×12 —— 它无条件画)在每一个观察态都非全 0 "
              "⇒ 显示路径整条在跑, ④ 的『全 0』不是「没画」与「没跑」混在一起",
        "⑥": "合闸允许态(6/7) `Get_RelayTimer()` 走到 `TaskDisplay.c:1461 return b_Blink`(拉闸灯闪) —— "
              "`g_DispStatus` 不在停显区间内时该支才到得了",
        "⑦": {"text": "实际液晶屏上目测到与影子缓冲一致的“拉闸”显示",
              "unprovable": "四条通路读的都是内存里的影子缓冲, 那是驱动液晶的那份数据, 不是玻璃上的像素 —— "
                            "驱动断线/背光坏/段码没接时影子缓冲照样对。要证须台边目测或接液晶驱动输出做电气观测"},
    }




# ---- 12-2 的六步: 一步一个积木, 脚本正文一行一步(顺序即步骤) ----
# 每步只做一件事: 开场说明 / 读显示状态机前置 / 归一现态 / 阶梯一步 / 读影子缓冲窗口 /
# 若干条判定。判据文字、crit、falsify 都写在脚本里(见 project/tests/_test_12_2_lcd_relay.py);
# 下面每个函数只说自己那一步做什么、为什么这么做。

def lcd_relay_intro(have_wb, wb_waived=False):
    """第一步 · 开场: 本次走哪两种观测 —— 只打印, 不判。"""
    runlog.emit("text", "\n===== 12-2 液晶是否显示拉闸: 645 0x1C 五态 × 影子缓冲(AA80) + 断点 =====", channel='A')
    if not have_wb and not wb_waived:
        runlog.emit("text", "   !! 本次无调试会话 → 断点观测(白盒)整体**未做**; 本次范围 = 仅黑盒"
              "(影子缓冲可判『画没画』, 判不了『:3872 那一行执行没执行』与『画的哪个偏移』"
              " —— 见 CLAUDE.md「凭什么算「真实测试」·两种观测」)", channel='A')
    elif not have_wb:
        runlog.emit("text", "   -- 本次**用户指定**只做黑盒(串口观测) ⇒ 断点观测(白盒)按指定不做(J 列须记明本次范围)", channel='A')




def lcd_disp_decode(disp):
    """第二步 · 前置(纯解码): 脚本读回的 `g_DispStatus` → `(那个值, 在运行窗口里没)`。

    `TaskDisplay.c:3824` `if (Is_StopDispStatus() == FALSE) return;`, 而 `:3961 Is_StopDispStatus()`
    判的是 `g_DispStatus > ST_FullDisp(0) && < ST_StopDisp(7)` —— **函数名与语义相反**: 它返回真
    = 当前处于正常显示窗口(轮显/按显/固定/点播/插卡/金额 = 1..6)。0(上电全显)与 7(停显) 两支
    都直接 return, 影子缓冲不会更新。

    ⚠ 读不到、或不在 1..6 时调用点**必须中止**: 那时整条显示路径不跑, 再往下读全是全 0,
      会被读成"固件不画拉闸"。本函数只回事实, 中止与否由脚本定。
    """
    runlog.emit("text", "   前置: g_DispStatus=%s(0全显/1轮显/2按显/3固定/4点播/5插卡/6金额/7停显/8测试)" % n8txt(disp), channel='A')
    if disp is None:
        runlog.emit("text", "   !! g_DispStatus 读不到 ⇒ 无法确认显示路径在跑, 本项本次**没做成**(不是固件不对)", channel='A')
        return None, False
    if not (1 <= disp <= 6):
        runlog.emit("text", "   !! g_DispStatus=%d 不在 Disp_Others 的运行窗口(1..6)⇒ 它一进门就 return,"
              " 影子缓冲不会更新; 本项本次**没做成** —— 先让表进到轮显/按显一类的正常显示态再跑" % disp, channel='A')
        return disp, False
    return disp, True




# 非合闸侧 = 现态 `Get_RelayCmd() < ST_RelayOn(8)`: 这一侧才该画"拉闸"(裁决表那一行与显示闸同界)
LCD_LOW_STATES = tuple(range(ST_RELAY_ON))




def lcd_norm_needed(st0):
    """第三步 · 归一(纯解码): 脚本读回的起点 → 要不要先解除保电再往下走。

    为什么: 起点在 `ST_RelayOnKp(9)` 时拉闸会被 `TAB_RelaySta` 第 1 行第 9 列判成 `ST_Error0`
    (**拒**, 状态不动), 阶梯第一级就走不下去; 起点在 8/10..15 时拉闸直接有效, 不动它。
    """
    runlog.emit("text", "\n[阶梯] 起点 g_RelayCmd[0]=%s" % n8txt(st0), channel='A')
    return st0 == KP_ST_RELAYONKP




def lcd_ladder_decode(tag, op, verdict, st, want_states, settle=8.0):
    """第四步 · 阶梯一步(**纯解码**): 脚本发过帧、也轮询过了 → 这一步到位没到位。

    返回 `(现态, ok, 详情)`: `ok is True` = 到位, `ok is None` = **没到位**(这一态的判据本次不做;
    ⚠ 不是 FAIL —— 落不进目标态是台面/前置没打通, 与"固件不画拉闸"是两件事)。
    `want_states` 给一组而不是一个数: 拉闸那一步先落 ST_WaitOffR(10) 再倒计时翻 1, 而这两态在
    显示闸上结论相反 ⇒ 它要的是"落进非合闸侧这一整片"。
    """
    runlog.emit("text", "   · %s: 操作字 0x%02X 应答=%s → g_RelayCmd[0]=%s%s"
          % (tag, op, verdict, n8txt(st),
             "" if (st is not None and st in want_states) else "(未落进目标态, 至多等 %.0fs)" % settle), channel='A')
    if st is not None and st in want_states:
        why = "g_RelayCmd[0]=%s(%s)" % (n8txt(st), KP_ST_TXT.get(st, "?"))
        runlog.emit("text", "   [PASS] 阶梯·%s 到位 —— %s" % (tag, why), channel='A')
        return st, True, why
    why = ("操作字 0x%02X 应答=%s, 但 g_RelayCmd[0]=%s 没落进目标态(至多等 %.0fs) ⇒ 这一态的判据本次不做"
           % (op, verdict, n8txt(st), settle))
    runlog.emit("text", "   [TBD] 阶梯·%s 到位 —— %s" % (tag, why), channel='A')
    return st, None, why




def lcd_probe_draw(fire, nohit, trig, bp, vars_, st, crit, crit_nohit, falsify, falsify_nohit,
                   settle=8.0):
    """第五步之一 · 断[A] 一次: 非合闸态读 `Curr_Value`(判"该画"), 合闸态等"不该被走到"(否定期望)。

    `trig` = 白盒那一次的**触发**动作(由脚本给, 它就是脚本里那一行再读一次 `g_RelayCmd[0]`):
    对 `fire_hit` 而言它是"让核跑起来、跑到断点停住"的那一下(本态的帧在阶梯里已发过, 这里只是
    重新给核一个动作 —— 显示路径每秒走一趟, 所以命中的是下一个秒沿); 对 `expect_no_hit` 而言
    它顺带叫一次 `ensure_running()`, 免得核被上次残留撂停时"窗口内没命中"变成一次**假通过**。

    返回记录表(0 或 1 条)。没会话时给一条 `ok=None` 的记录(只进日志, 不认领条目) —— 这一半没做成。
    ⚠ 递**断点元组**而不是已挂好的 bpno: `fire_hit` / `expect_no_hit` 见到元组都自己挂、命中与
      没命中**两条路都撤**(传 bpno 则撤不撤只由 `drop=` 管, 没命中就留在槽里 —— 那是"核被自己
      撂停、其后串口全哑"的来源)。
    """
    if fire is None or nohit is None:
        return [rec("断[A] %s %s" % (breakpoint.text(bp), "不该被走到" if st >= ST_RELAY_ON else "读 Curr_Value"),
                    None, "没有调试会话 ⇒ 这一半不做", obs=judge.DEBUG)]
    if st >= ST_RELAY_ON:
        r = nohit(bp, settle + 2.0, label="12-2 断[A] %s 不该被走到" % breakpoint.text(bp),
                  crit=crit_nohit, trigger=trig, trigger_args=(), vars=tuple(vars_),
                  falsify=falsify_nohit)
    else:
        r = fire(bp, trig, label="12-2 断[A] %s(读 Curr_Value)" % breakpoint.text(bp),
                 timeout=settle + 2.0, vars=tuple(vars_), crit=crit, falsify=falsify)
    if r is not None:
        runlog.emit("text", "      断[A] 记录: ok=%s | %s" % (r.get("ok"), r.get("detail")), channel='A')
        runlog.emit("text", "      停时读到: %s" % (r.get("vars") or {}), channel='A')
    return [r] if r is not None else []




def lcd_probe_blink(fire, trig, bp, vars_, st, crit, falsify, settle=8.0):
    """第五步之二 · 断[B] 一次: 只有合闸允许态(6/7)才该走到 `:1461` 那个 `return b_Blink`。

    `trig` 同 `lcd_probe_draw`(脚本给)。
    别的态返回**空表** —— 这一条判的就是"合闸允许态才走到那一行", 在别的态上探它答不出任何事。
    没会话时给一条 `ok=None` 的记录(只进日志)。
    """
    if st not in (KP_ST_ALLOWON, KP_ST_ALLOWONKP):
        return []
    if fire is None:
        return [rec("断[B] %s 读 b_Blink" % breakpoint.text(bp), None, "没有调试会话 ⇒ 这一半不做",
                    obs=judge.DEBUG)]
    r = fire(bp, trig, label="12-2 断[B] %s(读 b_Blink)" % breakpoint.text(bp),
             timeout=settle + 2.0, vars=tuple(vars_), crit=crit, falsify=falsify)
    if r is not None:
        runlog.emit("text", "      断[B] 记录: ok=%s | %s" % (r.get("ok"), r.get("detail")), channel='A')
    return [r] if r is not None else []




def lcd_judge_ladder(landed, missed):
    """判① · 五态阶梯**全**到位才算满足 → `(ok, 详情)`。

    ⚠ 整条**只记一次**, 不逐级各记一条 `crit="①"`: `judge.crit_states` 的判据是「至少一条认领记录
      ok=True 且没有 ok=False」, 逐级记的话"到了 4 级、差 1 级"照样算满足。差的那一级记 `ok=None`
      (不是 FAIL —— 落不进目标态是台面/前置没打通)。
    """
    if not missed:
        return True, "五级全到位: %s" % "/".join(landed)
    return None, ("差 %d 级没到位(%s), 已到位: %s ⇒ 没到位的那些态本次不取证"
                  % (len(missed), "/".join(missed), "/".join(landed) or "无"))




def _lcd_sides(obs):
    """把观察点按现态分成 (`非合闸侧`, `合闸侧`) —— 两半各自只看**读到了窗口**的那些点。"""
    got = [o for o in obs if o["lz"] is not None and o["ladder"] is not None]
    return ([o for o in got if o["state"] < ST_RELAY_ON],
            [o for o in got if o["state"] >= ST_RELAY_ON])




def lcd_judge_lz_low(obs):
    """判④a · 非合闸态: 拉闸区非全 0 且各态逐字节相同 → `(ok, 详情)`; 没有这样的观察点 → 没做成。"""
    low, _high = _lcd_sides(obs)
    if not low:
        return None, "本次没有落到非合闸态的观察点(或窗口读不到) ⇒ 这一条没做成"
    nz = all(any(o["lz"]) for o in low)
    same = all(o["lz"] == low[0]["lz"] for o in low)
    return (nz and same), ("非全 0=%s; 逐字节相同=%s(基准=%s)"
                           % (nz, same, low[0]["lz"].hex(" ").upper()))




def lcd_judge_lz_high(obs):
    """判④b · 合闸态(8/9): 拉闸区 48B **全 0** → `(ok, 详情)`; 没有这样的观察点 → 没做成。"""
    _low, high = _lcd_sides(obs)
    if not high:
        return None, "本次没有落到合闸态的观察点(或窗口读不到) ⇒ 这一条没做成"
    all0 = all(not any(o["lz"]) for o in high)
    return all0, "; ".join("%s=%s" % (o["tag"], "全 0" if not any(o["lz"]) else o["lz"].hex(" ").upper())
                           for o in high)




def lcd_judge_ctrl(obs):
    """判⑤ · 对照区("阶梯T1"那块 8×12, 它**无条件**画)在每一个观察态都非全 0 → `(ok, 详情)`。

    反静默用的: 它全 0 ⇒ 整条显示路径没跑(或 `:3877` 被去掉), 而不是"没画拉闸" —— 只看拉闸区时,
    这两种在账本里长得一模一样。所以 ④b 的『全 0』要这一条成立才作数。
    """
    _low, _high = _lcd_sides(obs)
    got = [o for o in obs if o["lz"] is not None and o["ladder"] is not None]
    if not got:
        return None, "本次一个窗口都没读成 ⇒ 这一条没做成"
    nz_all = all(any(o["ladder"]) for o in got)
    return nz_all, "; ".join("%s=%s" % (o["tag"], "非全 0" if any(o["ladder"]) else "**全 0**") for o in got)




def lcd_relay_end_notes(have_wb, wb_waived=False):
    """收尾: 本次够不到的那两块讲明白 —— 只打印, 不记条目(它们不是判据, 是本次范围)。"""
    if not have_wb:
        runlog.emit("text", "   · 未做: 断点观测(白盒) —— %s; 要证『:3872 那一行执行没执行』与『画的哪个偏移』"
              "需接 J-Link 重跑(断点 = TaskDisplay.c:3872, 见脚本 BP_DRAW)"
              % ("用户本次指定只做黑盒" if wb_waived else "本次无调试会话"), channel='A')
    runlog.emit("text", "   · 未证: ⑦『实际液晶屏上目测到与影子缓冲一致的“拉闸”显示』—— 四条通路读的都是内存里的"
          "影子缓冲(驱动液晶的那份数据), 不是玻璃上的像素; 驱动断线/背光坏/段码没接时影子缓冲照样对。"
          "要证须台边目测或接液晶驱动输出做电气观测。", channel='A')
