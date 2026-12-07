# -*- coding: utf-8 -*-
"""auto_off —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog
from common.gdbvalue import gdb_ints
from swdbg import breakpoint


# 本模块使用的混测布局、样例、等待参数；从旧工程画像迁入，数值保留。
AO_CASH_OVR = 4

AO_INJ_ASSIGN = [("g_CashStatus[0]", 4)]

AO_AT_VARS = ("g_RelayCmd",)

AO_WATCH_VARS = ("newSta",)


from application.services_debug.keep import (
    KP_CMD_KEEP, KP_CMD_KEEPOFF, KP_CMD_ON, KP_KP_STATES, KP_ST_RELAYONKP, KP_ST_RLYOFFL,
    kp_expect, kp_state_txt
)











# ==================== 12-3『保电功能·解除后本地费控根据剩余电费决定是否执行拉闸』判据与证据 ====================

#   本地费控 —— 解除保电且余额低于透支门限 ⇒ 不等主站再发命令, 自己续拉;
#   远程费控 —— 解除保电后续用电, 需主站再发拉闸。
#
# ---- 源码现场(Application\TaskRelay.c, 函数 Set_RelayCmdR; 行号逐条核过 `info line`) ----
#   :848  Upd_RelayCmd();
#   :849  newSta = TAB_RelaySta[cmd][g_RelayCmd[0]-1];   ← 裁决表算出的新态(七行见 KP_STA_TAB)
#   :851  if (newSta == ST_Error0 || newSta >= ST_Error1) ⇒ :885 return ER_PSWD(非法转移当场拒)
#   :1009 else if ((TAB_MeterSty.style == TP_Local)      ← 条件一: 本地表(**编译期常量**)
#   :1010     && (cmd == CMD_OutKeep))                   ← 条件二: 收到的是"解除保电"
#   :1011     && (Get_CashStatus() == ST_OvrCash2))      ← 条件三: 低于透支金额门限
#   :1013   if ((TAB_MeterSty.relay == TP_In) && (g_RelayCmd[0] == ST_AllowOnKp)) → :1016 newSta = ST_RlyOffL;
#   :1018   if (g_RelayCmd[0] == ST_RelayOnKp)                                    → :1020 newSta = ST_RlyOffL;
#   :1075 if (newSta != g_RelayCmd[0])                   ← **只有真发生转换才往下走**
#   :1090   g_RelayCmd[0] = newSta;                      ← **裁决汇合点**(读 newSta 停在这)
#   :1091   Fetch_CRC(&g_RelayCmd[0], LEN_RelayCmd);  :1092 Write_ParaData(ID_RelayCmd, …);
#
# ⚠ `:1090` 在 `if (newSta != g_RelayCmd[0])` **里面** —— 状态不变时它根本不执行, 断点不命中。
#   这既是判据③拿"状态不变"当阴性证据的根据, 也是"没命中"必须分两种解释的原因(见 ③ 的记录口径)。
# ⚠ `:1016`(0x2d586)与 `:1020`(0x2d590)这两行上 `newSta` **落在 DWARF 位置表的空洞区间**
#   (`info scope` 给的区间是 0x2d560-0x2d586 与 0x2d652-0x2d6ae), 停在那儿读它只会得到一句"读不到"
#   ⇒ 要读它的新值是 `:1090`。**不是被优化掉了**: 换个行号就出来了(见 CLAUDE.md〈断点〉末段)。
#
# ---- 三个条件里哪一个证得了 ----
#   条件一(TP_Local): **证不了** —— `TAB_MeterSty` 是编译期 const(UserCfg.c:26),
#     `Local_Meter` 在 UserCfg.h:102 已经 define ⇒ 本台固件烘成 TP_Local, 没有任何帧或注入能改它。
#     要证须烧一版 Local_Meter 未定义的固件重跑 ⇒ 判据④声明 `unprovable`(整项据此记未定论)。
#   条件三(ST_OvrCash2): **帧通道造不出** —— 充值/退费/开户都过 `Read_Esam` 的 MAC 校验
#     (TaskRmtFee.c:2156-2163 / :2212-2218), 清零只落 ST_OvrCash1(3) ⇒ 只能用**注入**:
#     停在 `:1009`(条件正在求值那一行)、把 `g_CashStatus[0]` 写成 ST_OvrCash2。
#     ⚠ 改的是**当时正在求值的那个条件**, 值只须活过微秒级 ⇒ 不必重算 `Fetch_CRC`
#       (LEN_CashStatus=3: [0]=状态, [1][2]=`Fetch_CRC` 的 sum^0x55 / xor^0xAA),
#       也遇不上 `Run_TaskLclFee` 的 MSG_SecStep 守卫(TaskLclFee.c:224-233)。
#   条件二(cmd == CMD_OutKeep): 判据③ —— 同样透支、同现态, 换发 0x3A(CMD_InKeep 保电)
#     ⇒ 裁决**不**落 ST_RlyOffL。
#
# ---- 为什么每条都要断言 `newSta`, 而不是只看 `g_RelayCmd[0]` ----
#   表值 `kp_expect(KP_CMD_KEEPOFF, 9)` = `TAB_RelaySta[6][8]` = ST_RelayOn(8), 而续拉块写的是
#   ST_RlyOffL(4)。`newSta` 是**裁决汇合点上的内部值**, 读到 4 只能是 :1016/:1020 写的;
#   只看对外的 `g_RelayCmd[0]` 答不了"是裁决改的还是别处写回来的"。两条读的是同一件事的两端
#   (内部值 / 对外落点), 互为对照物 —— 这正是"读到的字节要外接一个对照物"那条(two 观测)。

def ao_inject_allow():
    """12-3 要注入的表达式名字 —— 脚本构造会话时喂 `inject_allow=`(库**不替脚本开会话**)。

    白名单按名字点名、不按值(同 5-8 的 `ce_inject_allow`): 改注入什么值, 名单一个字都不用动。
    """
    return tuple(e for e, _v in AO_INJ_ASSIGN)




def auto_off_criteria():
    """12-3『保电功能·解除后本地费控根据剩余电费决定是否执行拉闸』的预设条目
    。库内单点, 测试前定死。

    ⚠ ④ 本台证不了: 三个条件里的 `TAB_MeterSty.style == TP_Local` 是**编译期常量**
      (UserCfg.c:26; `Local_Meter` 在 UserCfg.h:102 已 define)⇒ 没有任何口能把这块表改成远程表,
      "远程费控需主站再发"这一半跑不出来。要证须烧一版 Local_Meter 未定义的固件重跑。
      故写 `unprovable`, 整项据此记未定论 —— 不是 `_suite.py` 的`台面`项:
      本项其余三条都做得出, 按硬性规矩 27「只有半段够不到就仍记`可跑`」。
    ⚠ ①③ 都要**注入**(透支态帧通道造不出)。台面没接 J-Link 时两条一起落 `ok=None`(没做成),
      与"固件不续拉"是两件事 —— 本项**没有可降级的黑盒替身**: 不透支时帧发下去在好固件上
      也只会走表值 8, 读到的 8 什么也证不了。
    """
    return {
        "①": "本地表处在 ST_RelayOnKp(9)、收到 645 0x3B(解除保电)、费控为 ST_OvrCash2(低于透支门限), "
              "裁决当场落 ST_RlyOffL(4), 不等主站再发命令。证据: 停 `TaskRelay.c:1090` 读到 "
              "`newSta == ST_RlyOffL`, 且 `g_RelayCmd[0]` 读回 4",
        "②": "阴性对照: 同一现态(9)、同一命令(0x3B)、但不透支(实测 `g_CashStatus[0] != ST_OvrCash2`), "
              "裁决走表值 `ST_RelayOn(8)`(= `TAB_RelaySta[6][8]`), 不落 ST_RlyOffL",
        "③": "`cmd == CMD_OutKeep` 是那块续拉的必要条件: 透支在位、同现态, 换发 0x3A(CMD_InKeep 保电), "
              "裁决不落 ST_RlyOffL, `g_RelayCmd[0]` 仍是 ST_RelayOnKp(9)(状态不变)",
        "④": {"text": "远程费控表: 解除保电后续用电, 需主站再发拉闸(不自动续拉)",
              "unprovable": "`TAB_MeterSty.style == TP_Local` 是编译期常量(UserCfg.c:26; "
                            "`Local_Meter` 在 UserCfg.h:102 已 define), 本台固件烘成本地表, "
                            "没有任何帧或注入能把它改成远程表。要证须烧一版 Local_Meter 未定义的固件重跑"},
    }




# ---- 12-3 的分步积木: 一步一个, 脚本正文一行一步(顺序即步骤) ----
# 每步只做一件事: 开场说明 / 走到现态 / ①③ 的注入+发帧一次 / ② 的读数+发帧一次 / 若干条判定。
# 判据文字、crit、falsify 都写在脚本里(见 project/tests/_test_12_3_auto_off.py);
# 下面每个函数只说自己那一步做什么、为什么这么做。

def auto_off_intro(have_wb, wb_waived=False):
    """第一步 · 开场: 本次走哪两种观测 —— 只打印, 不判。"""
    runlog.emit("text", "\n===== 12-3 解除保电后的本地续拉: 645 0x3B/0x3A × 注入造透支 × 断点看裁决 =====", channel='A')
    if not have_wb and not wb_waived:
        runlog.emit("text", "   !! 本次无调试会话 → ①③ **不做**: 透支态(ST_OvrCash2)过 Read_Esam MAC, 帧造不出,"
              " 本项没有可降级的黑盒替身; 本次范围 = 仅黑盒的 ② 一条"
              "(见 CLAUDE.md「凭什么算「真实测试」·两种观测」)", channel='A')
    elif not have_wb:
        runlog.emit("text", "   -- 本次**用户指定**只做黑盒(串口观测) ⇒ ①③ 按指定不做(J 列须记明本次范围)", channel='A')




def auto_off_walk_plan(st):
    """第二步 · 走到 `ST_RelayOnKp(9)` 的**规划**(纯数据): 按序该发的那两帧 → `[(操作字, 目标态组, 档名)]`。

    0x3A 从任何态都落 7 或 9(裁决表 row 5 全 7, 列 8-15 落 9); 落在 7 时再发一次 0x1C(row 2 列 7 → 9)。
    已经在 9 → 空表(一帧都不用发)。**读与轮询在脚本**: 脚本读一次现态, 再按这张表逐条发帧、逐条轮询。
    ⚠ 走不到 9 时调用点**必须中止**: 前置没达成 ⇒ 三条判据都没做成, 与"固件不续拉"是两件事。
    """
    if st == KP_ST_RELAYONKP:
        return []
    return [(KP_CMD_KEEP, KP_KP_STATES, "归一到保电侧"),
            (KP_CMD_ON, (KP_ST_RELAYONKP,), "合闸保电")]




def auto_off_neg_decode(cash, resp, got):
    """第三步 · ②的装配(**纯解码**): 脚本读过的两个数 + 那一帧的应答 → `{"cash", "resp", "got", "exp"}`。

    `exp` = 表值 `TAB_RelaySta[6][8]`, 查不到给 `None`。
    ⚠ 它只回事实, 成不成立由调用点判: `cash` 读不到、或它**本来就**是 ST_OvrCash2 时,
      "不透支"这个前提不成立, 阴性对照不成立。
    """
    exp = kp_expect(KP_CMD_KEEPOFF, KP_ST_RELAYONKP)
    runlog.emit("text", "\n[② 阴性对照] 先读费控状态字, 再发 0x3B(解除保电) —— 现态 9, 期望落 %s" % kp_state_txt(exp), channel='A')
    return {"cash": cash, "resp": resp, "got": got, "exp": exp}




def auto_off_inject_intro(st, bp_inj, bp_decide):
    """第四步之一 · ①③的注入前一句(**只打印**): 现态多高、要停在哪儿写什么。

    **触发通道**: 透支态帧造不出(见本节头) ⇒ 这一条走**注入**。条件三改的是**当时正在求值的那
    个条件**(停在 `:1009`), 值只须活过微秒级 ⇒ 不必重算 `Fetch_CRC`(LEN_CashStatus=3:
    [0]=状态, [1][2]=sum^0x55 / xor^0xAA), 也遇不上 `Run_TaskLclFee` 的 MSG_SecStep 守卫。

    ⚠ 调用点发的那一帧(`ctrl_relay`)是**必需的**而不是顺手: `Set_RelayCmdR` 由 `MSG_CtrlRelay`
      驱动, 不发帧它永远不跑。`with_inject` 把触发放后台线程(它的 ⚠ 那一段), 故不会与等待死锁。
    ⚠ 断点按**元组**递进去(`bp_inj` / `bp_decide`), 由 `inject_hit` 当场挂、用完必撤 ——
      传 bpno 则撤不撤只由 `drop=` 管, 没命中就留在槽里; 本核只有 4 个 FPB 槽。
    """
    runlog.emit("text", "\n[注入] 现态 %s; 停在 %s 把 g_CashStatus[0] 写成 ST_OvrCash2(%d)%s"
          % (kp_state_txt(st), breakpoint.text(bp_inj), AO_CASH_OVR,
             ", 停 %s 读 newSta" % (breakpoint.text(bp_decide)) if bp_decide else ""), channel='A')




def auto_off_inject_decode(rec, got):
    """第四步之二 · ①③的装配(**纯解码**): 注入那一次的记录 + 脚本读回的现态 → 本步的 `step`。

    返回 `{"rec", "hit", "watch", "injects", "ns", "state"}`:
      `rec` = 注入那一次的记录(没做成给 `None`);
      `hit` / `watch` = 注入停点 / 裁决汇合点的命中(`None` = 没停到);
      `injects` = 注入账(改前 → 改后); `ns` = 裁决点读到的 `newSta`(没读成给 `None`);
      `state` = 帧之后脚本读回的 `g_RelayCmd[0]`。
    """
    _ns = gdb_ints(((rec or {}).get("vars") or {}).get("newSta"))
    return {"rec": rec, "hit": (rec or {}).get("at_hit"), "watch": (rec or {}).get("watch_hit"),
            "injects": (rec or {}).get("injects"),
            "ns": (_ns[0] if _ns else None), "state": got}




def auto_off_judge_neg(obs):
    """判② · 不透支时 0x3B 走表值 → `(ok, 详情)`。"""
    cash, exp, got = obs["cash"], obs["exp"], obs["got"]
    if cash is None:
        return None, "`g_CashStatus` 读不到 ⇒ 证不了本次**真的**不透支, 阴性对照不成立, 这一条没做成"
    if cash == AO_CASH_OVR:
        return None, ("台面上 `g_CashStatus[0]=%d` **本来就是** ST_OvrCash2(低于透支门限)"
                      "⇒ 阴性对照不成立, 这一条没做成(先把费控状态弄回不透支再跑)" % cash)
    if exp is None:
        return None, "裁决表 `TAB_RelaySta[6][8]` 查不到 ⇒ 期望值不可知, 这一条没做成"
    return got == exp, ("g_CashStatus[0]=%d(非 ST_OvrCash2=%d)⇒ 确实不透支 | 0x3B 应答=%s | "
                        "g_RelayCmd[0]=%s, 期望 %s(= TAB_RelaySta[6][8])"
                        % (cash, AO_CASH_OVR, obs["resp"], kp_state_txt(got), kp_state_txt(exp)))




def auto_off_judge_ovr(step):
    """判① · 三条件齐时发 0x3B ⇒ 裁决当场落 `ST_RlyOffL(4)` → `(ok, 详情)`。

    ⚠ 要断言的是**裁决汇合点上的内部值** `newSta`, 不是只看对外的 `g_RelayCmd[0]`:
      表值 `kp_expect(KP_CMD_KEEPOFF, 9)` = `TAB_RelaySta[6][8]` = ST_RelayOn(8), 而续拉块写的是
      ST_RlyOffL(4)。读到 4 只能是 `:1016`/`:1020` 写的; 只看对外值答不了"是裁决改的还是别处写回来的"。
    """
    ns, hit, watch = step["ns"], step["hit"], step["watch"]
    d = ("停 %s 注入(%s); 裁决点 %s; newSta=%s; 注入账 %s; g_RelayCmd[0]=%s(期望 ST_RlyOffL=%d, "
         "表值 ST_RelayOn=%s)"
         % (hit.where() if hit else "未命中(注入点)", step["injects"],
            watch.where() if watch else "未命中(裁决点)",
            kp_state_txt(ns) if ns is not None else "读不到", step["injects"],
            kp_state_txt(step["state"]), KP_ST_RLYOFFL, kp_state_txt(kp_expect(KP_CMD_KEEPOFF, KP_ST_RELAYONKP))))
    if hit is None:
        return None, "注入点没停到 ⇒ 透支态没造出来, 这一次没做成(**不是固件不续拉**): " + d
    if ns is None:
        return None, "裁决点 `newSta` 读不到(位置表空洞 / 没命中)⇒ 这一条没做成: " + d
    return ns == KP_ST_RLYOFFL, d




def auto_off_judge_keep(step, ovr_ns):
    """判③ · 透支在位、换发 0x3A ⇒ 状态不动 → `(ok, 详情)`。

    ⚠ 这一条的阴性**只有 ① 演示过续拉之后才作数**: 若 ① 读到表值 8(那块根本没生效), 则
      "发 0x3A 也不动"是理所当然的, 证不了 `:1010` 那半句 ⇒ 记 `ok=None`(没做成),
      **不许**记成"③ 通过"(那是拿一个恒真的观测冒充证据)。`ovr_ns` = ① 在裁决点读到的值。
    """
    hit = step["hit"]
    d = ("停 %s 注入(%s); 0x3A 应答后 g_RelayCmd[0]=%s(期望停在 ST_RelayOnKp=%d)"
         % (hit.where() if hit else "未命中(注入点)", step["injects"],
            kp_state_txt(step["state"]), KP_ST_RELAYONKP))
    if ovr_ns != KP_ST_RLYOFFL:
        return None, ("① 没演示出续拉(newSta=%s)⇒ 『换 0x3A 也不动』是理所当然的, 证不了 `:1010` "
                      "那半句 —— 这一次没做成。%s"
                      % (kp_state_txt(ovr_ns) if ovr_ns is not None else "读不到", d))
    if hit is None:
        return None, "注入点没停到 ⇒ 透支态没造出来, 这一次没做成: " + d
    return step["state"] == KP_ST_RELAYONKP, d




def auto_off_end_notes(have_wb, wb_waived=False, bp_inj=None, bp_decide=None):
    """收尾: 本次够不到的那两块讲明白 —— 只打印, 不记条目(它们不是判据, 是本次范围)。"""
    if not have_wb:
        runlog.emit("text", "   · 未做: ①③(需注入造透支) —— %s; 透支态(ST_OvrCash2)过 Read_Esam 的 MAC 校验,"
              " 帧通道造不出, 本项**没有可降级的黑盒替身**; 要证须接 J-Link 重跑"
              "(停 %s 写 g_CashStatus[0], 停 %s 读 newSta)"
              % ("用户本次指定只做黑盒" if wb_waived else "本次无调试会话",
                 breakpoint.text(bp_inj), breakpoint.text(bp_decide)), channel='A')
    runlog.emit("text", "   · 未证: ④『远程费控表: 解除保电后续用电, 需主站再发拉闸(不自动续拉)』—— "
          "`TAB_MeterSty.style == TP_Local` 是编译期常量(UserCfg.c:26; `Local_Meter` 在 "
          "UserCfg.h:102 已 define), 本台固件烘成本地表, 没有任何帧或注入能把它改成远程表。"
          "要证须烧一版 Local_Meter 未定义的固件重跑。", channel='A')
