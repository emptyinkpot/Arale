# -*- coding: utf-8 -*-
"""program —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog
from swdbg import breakpoint


# 本模块使用的混测布局、样例、等待参数；从旧工程画像迁入，数值保留。
PROG_EVENT = "编程"

PROG_EVENT_SUB = "结算日编程"


import re

from common import judge
from application import operations as app_ops, meter as app_clocks
from application.services_debug.commands import event_advanced, read_billday, read_event_row, write_billday
from common.judge import rec
from application.services_debug.softver import SV_ID, sv_read_698_ver
from application.meter import Meter




# ==================== 5-6『编程』: 成功写参 → Recd_Program 落库(2026-09-16 建) ====================

#   每次成功写参落一条; 操作者/项目/时标正确; 无权限写被拒且不记录。
#
# ---- 触发源(纯串口能造出、且表无净变的那一条) ----
#   成功的 645 受控写参 = 第1结算日 d0 → alt → d0。选结算日是因为它是本台**唯一被暴露为可写**
#   的费控参量(DI 04000B01), 且写回原值 ⇒ 跑完表无净变、不动表钟。
#
# ---- 固件语义: 为什么"两条口"必须分开看(它决定了条目怎么拆) ----
#   ① 「编程」事件(`Recd_Program`, TaskRecord.c:821) 带 static BOOL `b_PrgStart`(TaskRecord.c:47, 住 RAM):
#      上电后**首次**写参 → 新增一条; 同一上电周期内再写 → **就地改写**同一条(时刻保持首次编程那刻)。
#      ⇒ "每次写参都新增一条"**只在上电后首次成立**。拿它当唯一判据, 会把正常固件判成 FAIL。
#   ② 「结算日编程」事件(`Recd_PrgCntDay`, TaskRecord.c:1224; 触发点 DLT645App.c:2237) **无合并语义**,
#      每次写结算日**必新增一条**, 时刻取当下。
#   ⇒ 两条口各认领一条条目, 且口径写清: ①只证"落了一条", ②才证"每次必新增"。
#
# ---- 断点的订正(2026-09-16 离线核对断点: `gdb-multiarch -ex "info line/info scope"`) ----
#   规格 F 列写的是 `DLT645App.c:2928`。核对断点结论分两半:
#     · `:2928` → 0x36254 `CMD_WriteData+7184`, **是真可执行语句**(不是 `:307` 那种赋值空档)
#       ⇒ 它能证**指令路径**("执行到这条调用才成立");
#     · 但**读不到 `Recd_Program` 的入参** —— 那一停可读的局部量只有 `comSta`/`pFrame`/`u32`,
#       而 `pOper`/`pDIs` 住在**被调函数**的栈帧里 ⇒ 规格那句「Watch Recd_Program 入参」在 :2928 上**落空**。
#   ⇒ 入参改在**被调函数里面**读: `TaskRecord.c:824` → 0x1e416 `Recd_Program+8`,
#     该停可读 `pOper`/`pDIs`/`buff`(核对断点实测)。签名 `Recd_Program(const INT8U *pOper, const INT8U *pDIs)`。
#     ⚠ 入口那一行(:821 → 0x1e40e)是**空洞**, 可读变量为空 —— 停在那儿一个量都读不出来。
#       这正是 CLAUDE.md 那句「变量读不到通常不是被优化掉了, 而是断点停在了它的空洞区间」。
#   ⇒ **一个断点停 `:824` 同时给两样**: 调用**发生了**(= 指令路径) + 入参**是什么**(= 操作者/参数项)。
#     Cortex-M0 只有 4 个 FPB 槽, 合成一个断点比在两个地址各停一次省一口。







def program_criteria():
    """5-6 的预设条目。

    ⚠ ④ 只证**入参确实被传进去**(非空), **不证值对不对** —— "操作者/项目正确"里的"正确"要拿
      DL/T645 规范里这两个串的**期望编码**去比, 本脚本手上没有那份期望值。那半支在 J 列明写未证,
      不拿"指针非空"去顶(见 CLAUDE.md「证不到的半支照实写」)。
    """
    return {
        "①": "成功写参落一条『编程』记录(30120B0A): 触发后该口最新一条**序号推进**(新增一条); "
              "若该口已置 `b_PrgStart`(同一上电周期内第二次及以后写参)则**就地改写**同一条 —— "
              "此形态下该口序号与时刻都不动, 由『写库位置真被调用』或『结算日编程口同一次写参推进』认定",
        "②": "『结算日编程』(301A0B0A) 每次成功写结算日**必新增**一条 —— 序号 +1(该口无 b_PrgStart 合并语义)",
        "③": "写库位置真走到 Recd_Program 调用(TaskRecord.c:824): 写参那一刻停在那儿",
        "④": "Recd_Program 收到的两个入参非空(pOper 操作者 / pDIs 参数项)—— 即这两样确实被传进去了",
        "⑤": "无权限写被拒且不记录: 退厂内后同一写帧被拒, 且两条事件口都不新增",
    }




def program_roundtrip(ser, wb=None, wb_waived=False, bp_rec=None, vars_rec=(), wait=3.0):
    """5-6 全流程 + 判据(库内单点, 脚本不留): 写结算日 alt(断点看入参) → 读两条口 → 写回 d0 → 验无权限写。

    **触发通道**: 帧(645 0x14 受控写)。本项**不注入** —— 写参这条路帧通道造得出来。

    **白盒那一次**(库不 import swdbg, 会话由脚本持有, 这里只收回调):
      `wb = {"fire": partial(GD.fire_hit, g)}` —— `fire_hit` 收**断点元组**而不是已挂好的 bpno:
      传元组时 `own=True`, 它自己挂、命中与没命中**两条路都撤**(传 bpno 只由 `drop=` 管,
      万一没命中就留在槽里 —— 那是"核被自己撂停、后面串口全哑"的来源, 见 `fire_hit` 的 ⚠)。
      · 断[A] 停 `bp_rec`(= 脚本的 `BP_REC`, `TaskRecord.c:824`) —— 触发帧发出去的**同一次写参**
        停在写库位置 ⇒ 一个读数认领 ③(指令路径) 与 ④(入参)。

    **表无净变的兜底**: 本函数把结算日写成 alt。写回 d0 那一次**必须在 `finally` 里** ——
      中途抛异常/提前返回都会让表留在 alt 号上, 而 `scripts/_restore_all.py` 明文"不动结算日"
      (它的依据就是"测试脚本跑完已自恢复"), 那个假设的兑现点在这里(与 `billday_rw_roundtrip`
      同一条理由, 详见其 docstring)。

    返回 `(recs, details, scope)` —— **`scope is None` = 半途中止**(结构信号, 别让脚本去嗅文案)。
    **本函数不总结论** —— 判定只有 `common/judge.py` 一处。
    """
    runlog.emit("text", "\n===== 5-6 编程事件: 写参 → Recd_Program 落库(断点看入参) + 无权限写被拒 =====", channel='A')
    recs = []

    # 进厂内: 0x14 受控写的前提(Is_EnablePrg)。读记录同样受 Chk_SafeMode 管, 故这一步不是可选项。
    app_ops.decoded(Meter.attach(ser).enter_factory())

    def add(label, ok, why, crit=None, falsify=None, obs=judge.SERIAL, trig=None):
        recs.append(rec(label, ok, why, crit=crit, obs=obs, falsify=falsify, trig=trig))
        runlog.emit("text", "   [%s] %s —— %s" % ({True: "PASS", False: "FAIL", None: "TBD"}[ok], label, why), channel='A')

    fire = (wb or {}).get("fire")
    have_wb = fire is not None
    if not have_wb and not wb_waived:
        runlog.emit("text", "   !! 本次无调试会话 → 断点观测(白盒)整体**未做**; 本次范围 = 仅黑盒"
              "(对外行为可判, 『写库位置走到哪儿、入参是什么』未取证 —— 见 CLAUDE.md「凭什么算「真实测试」·两种观测」)", channel='A')
    elif not have_wb:
        runlog.emit("text", "   -- 本次**用户指定**只做黑盒(串口观测) ⇒ 断点观测(白盒)按指定不做(J 列须记明本次范围)", channel='A')

    # ---- 基线 ----
    bd = read_billday(ser, wait=wait)
    if not bd:
        why = "读第1结算日无应答(d0 不可得)⇒ 写参的载体都没确认住, 中止"
        runlog.emit("text", "   !! %s" % why, channel='A')
        return [rec("基线读取 ⇒ 中止", None, why, obs=judge.SERIAL)], [why], None
    d0 = bd[1]
    alt = d0 + 1 if d0 < 31 else d0 - 1
    t0 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
    pre = read_event_row(ser, PROG_EVENT, 1, wait=wait)
    pre_sub = read_event_row(ser, PROG_EVENT_SUB, 1, wait=wait)
    runlog.emit("text", "   基线: 表钟=%s | 结算日 d0=%d → 本次写 alt=%d | 编程 最新一条=%s 结算日编程 最新一条=%s"
          % (t0, d0, alt, (pre or {}).get("ts"), (pre_sub or {}).get("ts")), channel='A')

    r_rec = None
    w_res = {}                          # 触发帧(写 alt)的 verdict —— 写没写成功决定 ① ② 能不能判
    try:
        # ---- 触发 + 断点观测: 写 alt 那一次停在 Recd_Program 里 ----
        def write_alt():
            # **取值**(与别的 `fn` 不同): 写本身没成时 ① ② 是"没做成"而不是"固件没落库"。
            w_res["v"], w_res["n"] = write_billday(ser, alt, wait=wait)

        if have_wb:
            r_rec = fire(bp_rec, write_alt,
                         label="断[A] 写第1结算日=%d → 停在 Recd_Program %s(读入参)"
                               % (alt, breakpoint.text(bp_rec)),
                         vars=tuple(vars_rec), crit="③",
                         falsify="写参成功而固件不走 `Recd_Program`(或落库前 return)⇒ 不会停在 %s"
                                 % breakpoint.text(bp_rec))
        else:
            write_alt()

        # ---- ① ② 判据: 两条口触发后的最新一条 ----
        post = read_event_row(ser, PROG_EVENT, 1, wait=wait)
        post_sub = read_event_row(ser, PROG_EVENT_SUB, 1, wait=wait)
        adv, why = event_advanced(post, pre, t0)
        adv_sub, why_sub = event_advanced(post_sub, pre_sub, t0)
        # ⚠ 写参本身没被受理(verdict != PASS) ⇒ 触发没发生, ①② 记"没做成", **不许**记 FAIL。
        #   "写被拒"是 ⑤ 那一条判据的事, 别让它顺带把 ① 判成"固件没落库"。
        trig_ok = (w_res.get("v") == "PASS")
        # ---- ① 的两支合法形态 ----
        #   新增一条: 序号推进(adv=True)。
        #   **就地改写**: 同一上电周期内第二次及以后写参, `b_PrgStart`(TaskRecord.c:47)已置位 ⇒
        #     固件走 off=10 那支改写同一条, 序号与时刻**都**保持首次那刻 ⇒ 该口读数与"没落库"同形。
        #     这一支要另找凭据才判得出, 手上只有两样(任一成立即认):
        #       · 写库位置真被调用 —— 断点那一次停在了 `Recd_Program`(③ 的读数, 同一次取证的另一个方面);
        #       · 『结算日编程』口同一次写参推进了 —— 写参这条路是通的, 只是这条口按语义合并了。
        #   ⚠ 不认这一支的后果是**必然**的假 FAIL: 一台已上电跑过一整天的表, 第一支永远不成立
        #     (5-6 实跑就是这么撞上的), 而这与本段头注"拿它当唯一判据会把正常固件判成 FAIL"是同一件事。
        wb_hit = ((r_rec or {}).get("ok") is True)
        if not trig_ok:
            add("『编程』口 30120B0A 触发后最新一条", None,
                "写第1结算日=%d 本身没成(verdict=%s / %s)⇒ 触发没发生, 本条未证"
                % (alt, w_res.get("v"), w_res.get("n")), crit="①",
                falsify="不做这一次时无从判 —— 本记录不作为固件证据")
        elif adv is False and (wb_hit or adv_sub is True):
            add("『编程』口 30120B0A 触发后最新一条", True,
                "就地改写(b_PrgStart 已置位 ⇒ 同一上电周期内不新增、序号与时刻都不动): %s; "
                "另据「%s」认定这一次写参确实经写库位置落库"
                % (why, "断点停在 Recd_Program %s" % breakpoint.text(bp_rec) if wb_hit
                   else "『结算日编程』口同一次写参推进(%s)" % why_sub),
                crit="①", falsify="写参成功而 Recd_Program 没被调用(或落库前 return)⇒ 这条口一动不动")
        else:
            add("『编程』口 30120B0A 触发后最新一条", adv, why, crit="①",
                falsify="写参成功而 Recd_Program 没被调用(或落库前 return)⇒ 这条口一动不动")
        add("『结算日编程』口 301A0B0A 触发后最新一条", adv_sub if trig_ok else None,
            why_sub if trig_ok else
            "写第1结算日=%d 本身没成(verdict=%s)⇒ 触发没发生, 本条未证" % (alt, w_res.get("v")),
            crit="②",
            falsify="`Recd_PrgCntDay` 也被 b_PrgStart 那套合并语义短路 ⇒ 第二、三次写结算日不新增")
    finally:
        # ---- 复原: 写回 d0 并读回验(见 docstring 那段"表无净变的兜底") ----
        w2, _n2 = write_billday(ser, d0, wait=wait)
        v2 = read_billday(ser, wait=wait)
        ok_back = bool(v2 and v2[1] == d0)
        runlog.emit("text", "   复原: 写回 d0=%d → %s; 读回=%s ⇒ %s"
              % (d0, w2, (v2[1] if v2 else None), "已复原" if ok_back else "**没复原**, 请人工核"), channel='A')
        if not ok_back:
            recs.append(rec("结算日写回 d0 未确认", False,
                            "写回应答=%s / 读回=%s —— 表可能留在 alt=%s 号上, 需人工核"
                            % (w2, (v2[1] if v2 else None), alt), obs=judge.SERIAL))

    # ---- ③ ④ 断点那一次的记账 ----
    # ③ 由 `fire_hit` 那一条自己认领(它只答"停到没停到")。④ 是**同一个读数**说明的另一件事
    #   (两个入参非空), 从这里按同一份 `vars` 补一条 —— ③ 与 ④ 是**一次取证的两面**, 不是两次。
    # ⚠ 这里**不能**读 `r_rec["hit"]`: judge 的 record 只有 name/ok/detail/crit/obs/falsify/trig 七键,
    #   `hit` 在 `record()` 里就被拿去定 `ok` 并折进 `detail` 了(5-3 判据② 因此吃过一次假 FAIL)。
    _vals = (r_rec or {}).get("vars") or (r_rec or {}).get("at_vals") or {}
    if r_rec is not None:
        runlog.emit("text", "      断[A] 记录: ok=%s | %s" % (r_rec.get("ok"), r_rec.get("detail")), channel='A')
        runlog.emit("text", "      停时读到: %s" % _vals, channel='A')
        recs.append(r_rec)
        # `fire_hit` 没停到时 `vars` 是空的 ⇒ ④ 也记"没做成", 不冒充成"入参为空"。
        _nonnull = (all(nn(v) for v in _vals.values()) if _vals else None)
        add("Recd_Program 入参非空(pOper 操作者 / pDIs 参数项)", _nonnull,
            "读到 %s" % (_vals or "没停到, 入参没读到"), crit="④", obs=judge.DEBUG,
            falsify="固件把空操作者/空参数项传进 Recd_Program(丢掉入参)⇒ 两个指针里出现 0")
    else:
        why = ("本次无调试会话 ⇒ 断点观测这一次没做成"
               if not have_wb else "断点没停到 Recd_Program ⇒ 这一次没做成")
        add("写库位置 Recd_Program 调用(指令路径)", None, why, crit="③", obs=judge.DEBUG,
            falsify="不做这一次时无从判 —— 本记录不作为固件证据")
        add("Recd_Program 入参非空(pOper 操作者 / pDIs 参数项)", None, why, crit="④",
            obs=judge.DEBUG, falsify="不做这一次时无从判 —— 本记录不作为固件证据")

    # ---- ⑤ 无权限写被拒且不记录: 退厂内后同一写帧应被安全判定打回 ----
    t5 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
    pre5 = read_event_row(ser, PROG_EVENT, 1, wait=wait)
    pre5_sub = read_event_row(ser, PROG_EVENT_SUB, 1, wait=wait)
    vf = app_ops.decoded(Meter.attach(ser).exit_factory())
    v_free = None
    if vf is not True:
        add("退厂内(无权限写的前置)", None, "645 0x1F 未受理(verdict=%s)⇒ 这一次没做成" % vf,
            crit="⑤", falsify="不做这一次时无从判 —— 本记录不作为固件证据")
    else:
        v_free, note_free = write_billday(ser, alt, wait=wait)
        add("厂外写参被拒(verdict=%s, %s)" % (v_free, note_free), v_free != "PASS",
            "厂内态下同一帧是 PASS, 厂外应被安全判定打回", crit="⑤",
            falsify="安全判定没拦住厂外写参(verdict 仍 PASS)⇒ 无权限也能改参数")
    # ⚠ **回厂内之后才读记录**: 记录读回同样受 `Chk_SafeMode` 管(5-3 实踩), 厂外读一律被 DAR=20
    #   打回。2026-09-16 实跑第一遍那两次读就落在退厂内之后 ⇒ 读回来的是"被拒", 而当时那个把三态
    #   压成 bool 的小助手(`_ev_newer`, 已删)把"读不到"压成 False ⇒ 「两条口都不新增」是在
    #   **一个字节都没读到**的前提下记的 PASS。
    #   那是假通过: 拿"没读到"当"没新增"。改到这儿读, 并让三态显形(读不回来就记"没做成")。
    app_ops.decoded(Meter.attach(ser).enter_factory())                      # 退厂内是暂时的: 把台面交回厂内态, 免得后面几步全被安全判定打回
    if v_free is None:
        add("被拒的那一次两条事件口都不新增", None,
            "退厂内 / 厂外写参那一步没做成 ⇒ 没有『被拒的那一次』可判, 本条未证", crit="⑤",
            falsify="不做这一次时无从判 —— 本记录不作为固件证据")
    else:
        post5 = read_event_row(ser, PROG_EVENT, 1, wait=wait)
        post5_sub = read_event_row(ser, PROG_EVENT_SUB, 1, wait=wait)
        ok5a, why5a = event_advanced(post5, pre5, t5)
        ok5b, why5b = event_advanced(post5_sub, pre5_sub, t5)
        add("被拒的那一次两条事件口都不新增",
            (ok5a is False and ok5b is False) if (ok5a is not None and ok5b is not None) else None,
            "编程: %s; 结算日编程: %s" % (why5a, why5b), crit="⑤",
            falsify="写被拒了但 Recd_Program 照样落库 ⇒ 事件记录与被拒动作不成对应(记了一条没发生的编程)")

    n_fail = sum(1 for r in recs if r["ok"] is False)
    n_tbd = sum(1 for r in recs if r["ok"] is None)
    scope = "黑盒+白盒" if have_wb else ("仅黑盒(用户指定)" if wb_waived else "仅黑盒(本次无调试会话)")
    runlog.emit("text", "===== 5-6 编程事件: %d 条证据(FAIL=%d 没做成=%d)  [本次范围: %s] ====="
          % (len(recs), n_fail, n_tbd, scope), channel='A')
    details = ["%s: %s" % (r["name"], r["detail"]) for r in recs]
    if not have_wb:
        details.append("未做: 断点观测(白盒) —— %s; 要证『写库位置走到 Recd_Program 且入参非空』"
                       "需接 J-Link 重跑"
                       % ("用户本次指定只做黑盒" if wb_waived else "本次无调试会话"))
    details.append("未证: 『操作者/项目**正确**』里的『正确』半支 —— 本脚本只证两个入参非空, "
                   "值对不对要拿 DL/T645 规范里操作者串与参数项列表的期望编码去比, 手上没有那份期望值")
    return recs, details, scope




def nn(txt):
    """gdb 表达式读回的文本 → 「非空」→ bool。**读不懂的当非空**, 不拿"我看不懂"当"它是 0"。

    gdb 对指针的 `value` 形态不止一种(`0x20000abc <Recd_Program>` / `(INT8U *) 0x0` / 十进制),
    故取**第一个数**去判 0; 一个数都抠不出来(例如 `optimized out` 之外的新形态)时**返 True** ——
    这条判据只用来认领 ④「入参非空」, 把它变成"看不懂就算入参为空"会造出假 FAIL。
    """
    s = str(txt if txt is not None else "").strip()
    if not s or "optimized out" in s or "No symbol" in s:
        return False
    hexes = re.findall(r"0x[0-9a-fA-F]+", s)
    if hexes:
        return int(hexes[0], 0) != 0
    # 没有十六进制 ⇒ 取**最后一个**十进制数: 强制转型的文本里也带数字
    # (`(INT8U *) 0` 里的 `8` 是类型名的一部分, 取第一个会把 0 读成非零 —— 这正是本函数
    #  反向用例当场抓到的那一条)。gdb 把值印在末尾, 故取末尾那个。
    decs = re.findall(r"\d+", s)
    return True if not decs else (int(decs[-1]) != 0)




# ==================== 16-1『软件要求·参数设置权限 / 编程记录 / 软件标识』(2026-09-21 建) ====================

#   无权限写被拒且不记录; 成功写落一条编程记录; 软件标识读取/比对。
#
# ---- 与 5-6 / 16-2 的关系(先说清, 免得把互证读成新覆盖) ----
#   「权限/记录」半支与 5-6 走**同一条代码路径**(`CMD_WriteData` 收尾 → `Recd_Program` 落库),
#   「软件标识」半支与 16-2 是**同一批对象**(0xFF3005)。本项**独有的新观测只有 ①**:
#   正面停在**权限拒绝点**上。5-6 的 ⑤ 只有否定期望(厂外写 → `Recd_Program` 没被走到)+ 串口被拒 ——
#   那证明不了"是权限判定这一句挡下的": 帧在链路层被丢、或帧格式错被更早打回, 在否定期望下同形。
#   ⇒ ① 是新的; ②③④⑤ 与 5-6 互证(同一条路径的可复现), ⑥ 与 16-2 互证。
#
# ---- 断点(F 列订正: 2026-09-21 离线 `info line` 逐行核) ----
#   规格 F 列的 `断[B] DLT645App.c:2952 Is_EnablePrg(无权限拒绝点)` **锚错了**:
#     `:2952` → 0x36282 `CMD_WriteAddr+14` —— 那是**另一个命令**(645 0x15 写通信地址)体内的判定,
#     写参量(0x14)不经过它。照它下断点, 厂外写参那一趟永远等不到(每趟白等满 30 s 超时)。
#   写参量自己的权限判定与拒绝点在 `CMD_WriteData`(体界 `:1468`~`:2937`)里, 逐行核对:
#     · `:1538` → 0x34720 `CMD_WriteData+220`  `if ((pFrame[DAT0] != 0x02) || (TRUE != Is_EnablePrg()))`
#     · `:1539` → **无代码**(复合条件的后一行, `info line` 报 contains no code) —— 打不上
#     · `:1548` → 0x34742 `CMD_WriteData+254`  `return ER_PSWD;`   ← **本项断[B] 取这一行**
#   为什么不取 `:1538`: 它是**复合条件**, 两个半句任一成立都停在它那儿 —— 放行也要过这一行,
#     停住分不出这一趟是被拒还是放行。`:1548` 只有**被拒那一支**到得了(唯一的例外是信号强度 DI
#     `0x001301`, 它在 :1542 被摘走; 本项不发它) ⇒ 停在它 = 这一次写参被权限判定打回, 是硬证。
#   `ER_PSWD` = 2(`Application\TaskComm.h:13`), 链路层把它翻成帧上的错误位:
#     `DLT645Link.c:517 pFrame[CMD] |= 0xC0` + `:519 pFrame[DAT0] = 1<<comSta` ⇒ 应答控制码 `D4`、数据域 `04`。
#
# ---- 台面态的次序(为什么不能像 5-6 那样先厂内再厂外) ----
#   ① 要的是**厂外那一趟**; 而"不落记录"要靠**两条事件口**判, 记录读回又受 `Chk_SafeMode` 管
#   (厂外读一律被 DAR=20 打回 —— 5-3 实踩、5-6 的 ⑤ 为此改过一次)。⇒ 基线只能在**厂内**读, 于是次序:
#   厂内读基线 → 退厂内 → 厂外写两趟 → 回厂内读回比对 → 厂内有权限写 → 复原结算日 → 退厂内 → 读版本。
#   ⚠ 厂外那两趟**不产生副作用**: `:1548` 在任何写入之前 return, 结算日不会被改。另一个有副作用的口
#     (`:1512` 的软编程设置支会调 `Set_PrgTimer`)被**四个 DI 字节全等** `04 CC 00 01` 卡住, 本项的 DI
#     `04 00 0B 01` 进不去 —— 所以敢对同一帧发两次。
PROG_DENY_BP = ("DLT645App.c", 1548)      # `return ER_PSWD` —— 无权限写参的拒绝点


PROG_ALT_BP = ("TaskRecord.c", 824)       # `Recd_Program` 体内首条可执行 —— 写库位置 + 入参




def prog_auth_criteria():
    """16-1 的预设条目。

    ⚠ ① 是本项**独有**的新覆盖; ②a/②b/③④⑤ 与 5-6 互证(同一条代码路径的可复现), ⑥ 与 16-2 互证。
    ⚠ ④ 只证**入参被传进去**(非空), **不证值对不对** —— 与 5-6 ④ 同口径; "记录里的操作者/参数项
      内容"那半支未证, 要一份记录列解码器。
    """
    return {
        "①": "无权限(厂外)写参被权限判定打回: 写参那一刻停在 `DLT645App.c:1548`"
              "(`return ER_PSWD`, `CMD_WriteData+254` @0x34742)—— 该行只有被拒那一支到得了",
        "②a": "厂外写参那一趟**没走到写库位置** `TaskRecord.c:824`(否定期望: 窗口内不命中)",
        "②b": "厂外写参之后两条事件口(『编程』`30120B0A` / 『结算日编程』`301A0B0A`)都**不新增**",
        "③": "有权限(厂内)写参落一条编程记录: 写参那一刻停在写库位置 `TaskRecord.c:824`",
        "④": "落库那次 `Recd_Program` 收到的两个入参非空(pOper 操作者 / pDIs 参数项)",
        "⑤": "厂内写参之后『结算日编程』口 `301A0B0A` 序号 +1(该口无 `b_PrgStart` 合并语义)",
        "⑥": "软件标识读取/比对: 698 读 `0xFF3005`(内部软件版本)的正文 == 本机发布标识 `K_SoftVersion`",
    }




def prog_auth_roundtrip(ser, wb=None, wb_waived=False, bp_deny=PROG_DENY_BP, vars_deny=(),
                        bp_rec=PROG_ALT_BP, vars_rec=(), nohit_win=3.0, wait=3.0):
    """16-1 全流程 + 判据(库内单点, 脚本不留)。

    **触发通道**: 帧(645 0x14 受控写)。本项**不注入** —— 权限这条路帧通道造得出来。

    **白盒三停**(库不 import swdbg, 会话由脚本持有, 这里只收回调):
      `wb = {"fire": partial(GD.fire_hit, g), "no_hit": partial(GD.expect_no_hit, g)}`
      · 断[B] 停 `bp_deny`(`:1548` 拒绝点)—— 厂外写**第一**趟;
      · 断[A] 否定期望 `bp_rec`(`TaskRecord.c:824`)—— 厂外写**第二**趟, 该点不该命中;
      · 断[A] 停 `bp_rec` —— 厂内有权限写那一趟, 读 `pOper`/`pDIs`。

    **表无净变的兜底**: 厂内那次把结算日写成 alt, 写回 d0 **必须在 `finally` 里**(与
      `program_roundtrip` / `billday_rw_roundtrip` 同一条理由: `_restore_all.py` 明文"不动结算日",
      那个假设的兑现点就在这里)。收尾把台面**交回厂外态** —— 本项起点也是厂外。

    返回 `(recs, details, scope)` —— **`scope is None` = 半途中止**(结构信号, 别让脚本去嗅文案)。
    **本函数不总结论** —— 判定只有 `common/judge.py` 一处。
    """
    runlog.emit("text", "\n===== 16-1 参数设置权限: 厂外写被拒(停拒绝点) + 厂内写落记录 + 软件标识 =====", channel='A')
    recs = []

    def add(label, ok, why, crit=None, falsify=None, obs=judge.SERIAL, trig=None):
        recs.append(rec(label, ok, why, crit=crit, obs=obs, falsify=falsify, trig=trig))
        runlog.emit("text", "   [%s] %s —— %s" % ({True: "PASS", False: "FAIL", None: "TBD"}[ok], label, why), channel='A')

    fire = (wb or {}).get("fire")
    no_hit = (wb or {}).get("no_hit")
    have_wb = fire is not None
    if not have_wb and not wb_waived:
        runlog.emit("text", "   !! 本次无调试会话 → 断点观测(白盒)整体**未做**; 本次范围 = 仅黑盒"
              "(对外行为可判, 『停在哪个拒绝点 / 写库位置走没走到』未取证 —— 见 CLAUDE.md「凭什么算「真实测试」·两种观测」)", channel='A')
    elif not have_wb:
        runlog.emit("text", "   -- 本次**用户指定**只做黑盒(串口观测) ⇒ 断点观测(白盒)按指定不做(J 列须记明本次范围)", channel='A')

    # ---- 0. 进厂内读基线: 记录读回受 Chk_SafeMode 管, 厂外读一律被 DAR=20 打回 ----
    app_ops.decoded(Meter.attach(ser).enter_factory())
    bd = read_billday(ser, wait=wait)
    if not bd:
        why = "读第1结算日无应答(d0 不可得)⇒ 写参的载体都没确认住, 中止"
        runlog.emit("text", "   !! %s" % why, channel='A')
        return [rec("基线读取 ⇒ 中止", None, why, obs=judge.SERIAL)], [why], None
    d0 = bd[1]
    alt = d0 + 1 if d0 < 31 else d0 - 1
    t0 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
    pre = read_event_row(ser, PROG_EVENT, 1, wait=wait)
    pre_sub = read_event_row(ser, PROG_EVENT_SUB, 1, wait=wait)
    runlog.emit("text", "   基线: 表钟=%s | 结算日 d0=%d → 本次写 alt=%d | 编程 最新一条=%s 结算日编程 最新一条=%s"
          % (t0, d0, alt, (pre or {}).get("ts"), (pre_sub or {}).get("ts")), channel='A')

    w_free = {}
    try:
        # ============ 厂外那两趟(① ②a) ============
        vf = app_ops.decoded(Meter.attach(ser).exit_factory())
        if vf is not True:
            add("退厂内(无权限写的前置)", None, "645 0x1F 未受理(verdict=%s)⇒ 厂外那一趟没做成" % vf,
                crit="①", falsify="不做这一次时无从判 —— 本记录不作为固件证据")
            add("厂外写参没走到写库位置(否定期望)", None, "同上, 这一次没做成", crit="②a",
                obs=judge.DEBUG, falsify="不做这一次时无从判 —— 本记录不作为固件证据")
        else:
            # ---- 厂外写 #1: 停在权限拒绝点 ----
            def write_free1():
                w_free["v"], w_free["n"] = write_billday(ser, alt, wait=wait)

            deny_rec, hit_ok = None, False
            if fire is not None:
                deny_rec = fire(bp_deny, write_free1,
                                label="断[B] 厂外写第1结算日=%d → 权限拒绝点 %s"
                                      % (alt, breakpoint.text(bp_deny)),
                                vars=tuple(vars_deny))
                hit_ok = (deny_rec or {}).get("ok") is True
                runlog.emit("text", "      断[B] 记录: ok=%s | %s" % ((deny_rec or {}).get("ok"),
                                                        (deny_rec or {}).get("detail")), channel='A')
                recs.append(deny_rec)     # crit=None: 只进日志; 判据在下面按"停到"+"被拒"一起认
            else:
                write_free1()
            w_ok = (w_free.get("v") == "PASS")
            _deny_lab = "厂外写参停在权限拒绝点 %s" % breakpoint.text(bp_deny)
            if not have_wb:
                add(_deny_lab, None, "本次无调试会话 ⇒ 断点观测这一次没做成", crit="①",
                    obs=judge.DEBUG, falsify="不做这一次时无从判 —— 本记录不作为固件证据")
            elif hit_ok:
                add(_deny_lab, True,
                    "停在 %s(`return ER_PSWD`); 该次写回应答=%s(非受理)"
                    % (breakpoint.text(bp_deny), w_free.get("v")), crit="①", obs=judge.DEBUG,
                    falsify="厂外写参被放行(权限判定不生效)⇒ 走不到 `:1548` 的拒绝支, 断点不命中")
            elif w_ok:
                add(_deny_lab, False,
                    "断点没命中, 而该次写参被**受理**了(应答=%s)⇒ 权限判定没拦住厂外写参"
                    % w_free.get("v"), crit="①", obs=judge.DEBUG,
                    falsify="厂外写参被放行(权限判定不生效)⇒ 走不到 `:1548` 的拒绝支, 断点不命中")
            else:
                add(_deny_lab, None,
                    "断点没命中, 而该次写参确被拒(应答=%s)⇒ 拒绝发生了, 但不是这一句拦的"
                    "(或断点没下上/停在了别处), 这一条没做成" % w_free.get("v"),
                    crit="①", obs=judge.DEBUG,
                    falsify="厂外写参被放行(权限判定不生效)⇒ 走不到 `:1548` 的拒绝支, 断点不命中")

            # ---- 厂外写 #2: 写库位置的否定期望 ----
            def write_free2():
                w_free["v2"], w_free["n2"] = write_billday(ser, alt, wait=wait)

            if no_hit is not None:
                recs.append(no_hit(bp_rec, nohit_win,
                                   label="断[A] 厂外写第1结算日=%d → 写库位置 %s 否定期望(%.1fs)"
                                         % (alt, breakpoint.text(bp_rec), nohit_win),
                                   crit="②a",
                                   falsify="厂外写参也走到了写库位置 ⇒ 无权限也落记录",
                                   trigger=write_free2))
            else:
                write_free2()
                add("厂外写参没走到写库位置(否定期望)", None,
                    "本次无调试会话 ⇒ 断点观测这一次没做成", crit="②a", obs=judge.DEBUG,
                    falsify="不做这一次时无从判 —— 本记录不作为固件证据")

        # ============ 回厂内读回: 两条口都不新增(②b) ============
        # ⚠ 必须**回厂内之后**才读(厂外读一律被 DAR=20 打回, 拿"没读到"当"没新增"是假通过)。
        app_ops.decoded(Meter.attach(ser).enter_factory())
        post = read_event_row(ser, PROG_EVENT, 1, wait=wait)
        post_sub = read_event_row(ser, PROG_EVENT_SUB, 1, wait=wait)
        a1, y1 = event_advanced(post, pre, t0)
        a2, y2 = event_advanced(post_sub, pre_sub, t0)
        add("厂外写参之后两条事件口都不新增",
            (a1 is False and a2 is False) if (a1 is not None and a2 is not None) else None,
            "编程: %s; 结算日编程: %s" % (y1, y2), crit="②b",
            falsify="厂外写参也落了记录 ⇒ 这两条口的序号/时刻会动")

        # ============ 厂内写参: 停在写库位置(③ ④) ============
        w_res = {}

        def write_alt():
            w_res["v"], w_res["n"] = write_billday(ser, alt, wait=wait)

        r_rec = None
        if fire is not None:
            r_rec = fire(bp_rec, write_alt,
                         label="断[A] 厂内写第1结算日=%d → 停在写库位置 %s(读入参)"
                               % (alt, breakpoint.text(bp_rec)),
                         vars=tuple(vars_rec))
        else:
            write_alt()
            add("厂内写参停在写库位置 %s" % breakpoint.text(bp_rec), None,
                "本次无调试会话 ⇒ 断点观测这一次没做成", crit="③", obs=judge.DEBUG,
                falsify="不做这一次时无从判 —— 本记录不作为固件证据")
            add("Recd_Program 入参非空(pOper 操作者 / pDIs 参数项)", None,
                "本次无调试会话 ⇒ 断点观测这一次没做成", crit="④", obs=judge.DEBUG,
                falsify="不做这一次时无从判 —— 本记录不作为固件证据")
        if r_rec is not None:
            runlog.emit("text", "      断[A] 记录: ok=%s | %s" % (r_rec.get("ok"), r_rec.get("detail")), channel='A')
            # ⚠ 不读 `r_rec["hit"]`: judge 的 record 只有七键, `hit` 在 `record()` 里就被拿去定
            #   `ok` 并折进 `detail` 了(5-3 判据② 因此吃过一次假 FAIL)。
            _vals = r_rec.get("vars") or r_rec.get("at_vals") or {}
            runlog.emit("text", "      停时读到: %s" % _vals, channel='A')
            recs.append(r_rec)           # crit=None: 判据在下面按同一份读数认领
            hit3 = (r_rec.get("ok") is True)
            add("厂内写参停在写库位置 %s" % breakpoint.text(bp_rec),
                True if hit3 else (False if w_res.get("v") == "PASS" else None),
                ("停下: %s" % r_rec.get("detail")) if hit3 else
                ("写参被受理(应答=%s)而没停到写库位置 ⇒ 成功写参没落库" % w_res.get("v"))
                if w_res.get("v") == "PASS" else
                ("写参本身没被受理(应答=%s)⇒ 触发没发生, 本条没做成" % w_res.get("v")),
                crit="③", obs=judge.DEBUG,
                falsify="写参被受理而固件不走 `Recd_Program`(或落库前 return)⇒ 不停在 %s" % breakpoint.text(bp_rec))
            nonnull = (all(nn(v) for v in _vals.values()) if _vals else None)
            add("Recd_Program 入参非空(pOper 操作者 / pDIs 参数项)", nonnull,
                "读到 %s" % (_vals or "没停到, 入参没读到"), crit="④", obs=judge.DEBUG,
                falsify="固件把空操作者/空参数项传进 Recd_Program(丢掉入参)⇒ 两个指针里出现 0")

        # ============ 厂内写之后『结算日编程』口 +1(⑤) ============
        post_alt = read_event_row(ser, PROG_EVENT_SUB, 1, wait=wait)
        trig_ok = (w_res.get("v") == "PASS")
        a3, y3 = event_advanced(post_alt, post_sub, t0)
        add("『结算日编程』口 301A0B0A 厂内写之后序号 +1", a3 if trig_ok else None,
            y3 if trig_ok else
            "厂内写第1结算日=%d 本身没成(应答=%s)⇒ 触发没发生, 本条未证" % (alt, w_res.get("v")),
            crit="⑤",
            falsify="`Recd_PrgCntDay` 也被 b_PrgStart 那套合并语义短路 ⇒ 成功写结算日不新增")
    finally:
        # ---- 复原: 写回 d0 并读回验(见 docstring "表无净变的兜底") ----
        w2, _n2 = write_billday(ser, d0, wait=wait)
        v2 = read_billday(ser, wait=wait)
        ok_back = bool(v2 and v2[1] == d0)
        runlog.emit("text", "   复原: 写回 d0=%d → %s; 读回=%s ⇒ %s"
              % (d0, w2, (v2[1] if v2 else None), "已复原" if ok_back else "**没复原**, 请人工核"), channel='A')
        if not ok_back:
            recs.append(rec("结算日写回 d0 未确认", False,
                            "写回应答=%s / 读回=%s —— 表可能留在 alt=%s 号上, 需人工核"
                            % (w2, (v2[1] if v2 else None), alt), obs=judge.SERIAL))

    # ---- 收尾: 把台面交回厂外态(本项起点也是厂外; 需要厂内的那几步已经做完) ----
    app_ops.decoded(Meter.attach(ser).exit_factory())

    # ============ 软件标识(⑥; 与 16-2 ①a 同一对象、同一口径) ============
    tsv = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
    sv = sv_read_698_ver(ser, wait=wait)
    add("698 读 0xFF3005(内部软件版本) 正文 == 本机发布标识",
        None if sv is None else (sv == SV_ID),
        ("读到「%s」, 本机发布标识「%s」%s" % (sv, SV_ID, "" if sv == SV_ID else " —— **不等**"))
        if sv is not None else "没读回(或形态对不上两种封装)⇒ 本条没做成",
        crit="⑥",
        falsify="固件返回的版本串与本机发布标识不一致(填错/截断/取自别的区)⇒ 逐字节不等")
    runlog.emit("text", "   (读版本时表钟=%s)" % tsv, channel='A')

    n_fail = sum(1 for r in recs if r["ok"] is False)
    n_tbd = sum(1 for r in recs if r["ok"] is None)
    scope = "黑盒+白盒" if have_wb else ("仅黑盒(用户指定)" if wb_waived else "仅黑盒(本次无调试会话)")
    runlog.emit("text", "===== 16-1 参数设置权限: %d 条证据(FAIL=%d 没做成=%d)  [本次范围: %s] ====="
          % (len(recs), n_fail, n_tbd, scope), channel='A')
    details = ["%s: %s" % (r["name"], r["detail"]) for r in recs]
    details.append("台面态: 起于厂外 → 厂外写两趟(均被拒) → 回厂内读回 → 厂内写 alt → 复原 d0 → **收尾交回厂外**")
    if not have_wb:
        details.append("未做: 断点观测(白盒) —— %s; 要证『停在哪个拒绝点 / 写库位置走没走到 / 入参是什么』"
                       "需接 J-Link 重跑"
                       % ("用户本次指定只做黑盒" if wb_waived else "本次无调试会话"))
    details.append("未证: 『记录里的操作者/参数项**内容**』半支 —— 本项只证两个入参非空(与 5-6 ④ 同口径), "
                   "值对不对要一份记录列解码器")
    return recs, details, scope
