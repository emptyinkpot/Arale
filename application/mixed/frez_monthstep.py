# -*- coding: utf-8 -*-
"""frez_monthstep —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.mixed.commands。"""


# 本模块使用的混测布局、样例、等待参数；从旧工程画像迁入，数值保留。
MST_PARAM_BYTES = (0, 5, 0) + (99,) * 9

MST_MONTH_BACK_EXPR = "g_CurTime[4] > 1 ? g_CurTime[4] - 1 : 12"

MST_YEAR_BACK_EXPR = "g_CurTime[4] > 1 ? g_CurTime[5] : g_CurTime[5] - 1"

MST_INJ_ASSIGN = ([("g_HisTime[4]", MST_MONTH_BACK_EXPR), ("g_HisTime[5]", MST_YEAR_BACK_EXPR)]
                  + [("buff[%d]" % _i, "%d" % _v) for _i, _v in enumerate(MST_PARAM_BYTES)])


from common import judge
from application.mixed.commands import P, read_freeze_row
from application.mixed.energy import _rec_bag, _rec_close
from application.mixed.frez_common import st_int
from application.mixed.frez_year import (
    BFY_AT_VARS, BFY_GATE_VARS, BFY_INJ_WAIT, BFY_NEG_WIN, BFY_SAME_WIN, LADDER_SETTLEMENT_FREEZE_SUBCLASS,
    BFY_WAIT, BFY_WRITE_VARS, _bfy_dates_from_bytes, bfy_pos_ok, bfy_style_txt,
    rec_advanced, rec_row_txt
)

_MST_FALSIFY = {
    "①": "风格判定方向反了(本台实为 TP_Remote) ⇒ 判定体在 :875-878 就 return, 月阶梯这一路永不执行",
    "②": "月形态被判成年形态(或整条被 `:917 if (dateNum == 0) return;` 挡掉) ⇒ 月支写点 "
         "`TaskFreeze.c:1041` 不被走到",
    "③": "`frezNum` 按**年差**算(把月形态当成『年差 × 条数』) ⇒ 那一停读到的 `frezNum` "
         "与回退的月数不符",
    "④": "两支串判定(月形态却走年支) ⇒ 年支写点 `TaskFreeze.c:1075` 在那一趟被走到",
    "⑤": "走到月支却没落库 ⇒ 那一趟之后 698 的阶梯结算冻结记录(子类 0x11)记录序号不推进、也没有新记录",
}





# ---------------------------- 11-2 月阶梯 ----------------------------
# 月形态注入值: 第 0 组 = (时 0, 日 5, 月 0)。月 0 **逃过年形态**那条 `月 1..12` 的判据, 而
# `时 ≤ 23 且 日 1..28` 成立 ⇒ 落进 `else if (i == 0)` 的**月形态**支 ⇒ `date[0] = 0 | 5<<8`,
# `flag = FALSE` ⇒ 走月支写点 `:1041`。后 3 组留 99(无效值, 固件 `continue` 跳过)。
# ⚠ 日取 5 而不是 1: 本台运行期是当月中旬, 日 5 ≤ 当日 ⇒ 月支那两条 `date[0] <= …` 都成立
#   ⇒ `frezNum` 稳定等于**月差**; 取 1 会让它随日期抖动(判据就得多写几条分支, 而多出来的分支
#   没有一个能在离线核过)。











def month_step_inject_allow():
    """11-2 要注入的表达式名字 —— 与 4-7/11-1 **不同的一份**(多一个 `g_HisTime[4]` 月字节)。"""
    return tuple(e for e, _v in MST_INJ_ASSIGN)




def _mst_expected(date_bytes, cur, his):
    """**纯函数**: 月支那一趟固件会算出的 `frezNum`(照 `TaskFreeze.c:963-971`)。

    `cur`/`his` 各 = `(时, 日, 月, 年)`(从 `g_CurTime`/`g_HisTime` 的 `[2],[3],[4],[5]` 取)。
    `Diff_Months(New, Old)`(`Platform/DateTime.c:318-332`)吃的是 `&g_xTime[EM_Month]`, 那两个字节
    依次是 (月, 年) ⇒ `New[1]*12 + New[0]` = `年*12 + 月`, 返回**绝对差**(`_bfy_year_freznum` 的
    年支用法与此不同, 别混)。随后按 `date[0] = 时|日<<8` 与 cur/his 各 ±1。
    """
    dates, _flag = _bfy_dates_from_bytes(date_bytes)
    if not dates:
        return None
    d0 = dates[0]
    n = abs((cur[3] * 12 + cur[2]) - (his[3] * 12 + his[2]))
    if d0 <= (cur[0] | cur[1] << 8):
        n += 1
    if d0 <= (his[0] | his[1] << 8):
        n -= 1
    return n




def _mst_expected(month_back=1, date_bytes=MST_PARAM_BYTES):
    """**纯函数**: 月支那一趟固件会算出的 `frezNum` —— 在本支注入下**恒等于回退的月数**。

    ⚠ 用不着读表钟(这是它与 `_yst_expected` 的分工): 照 `TaskFreeze.c:963-971`,
      `frezNum = |Diff_Months(月)|`, 然后 `date[0]` 与 cur/his **各**比一次 (`:965` 加一、`:970` 减一)。
      而 `g_HisTime` 每趟结尾都被 `Copy_Data(g_HisTime, g_CurTime, 6)` 刷成 `g_CurTime`
      (`TaskFreeze.c:143`), 本支只改它的**月**(1 月还要连年一起回退) ⇒ cur 与 his 的**时/日一模一样**
      ⇒ 那两条比较结果必然相同 ⇒ 一加一减相消。`Diff_Months` 返回的是 `年*12+月` 的**绝对差**
      (`Platform/DateTime.c:318-332`), 12 月→次年 1 月也正好是 1 ⇒ **恒等于回退的月数**。
    返回 None = 注进去的那份表固件不认(不是月形态) —— 那时写点也不会命中, 两件事在账本里要分得开。
    """
    dates, flag = _bfy_dates_from_bytes(date_bytes)
    if not dates or flag:
        return None
    return int(month_back)




def month_step_criteria():
    """11-2 的**预设条目**。测试前定死。

    ⚠ 规格 I 列原文三条:「月阶梯按月结转正确; 与年阶梯不混; 远程费控不适用」, 「判不过/待核」里
      写着「误按年→核 ID_YearCount1 组别」。落成五条:
        · 「远程费控不适用」同 4-7/11-1 —— 本台是本地表, 那半支不构成条目;
        · 「前提 style==TP_Local」= ①(同 11-1);
        · 「按月结转正确」拆成 **②走月支**(写点 `:1041` 命中) + **③`frezNum` 按月差算**;
        · 「与年阶梯不混」= **④** 那**同一趟**年支写点 `:1075` 不命中 —— 两个写点分处 `flag` 的两支,
          同一趟只会过一个, 所以这是**同一个断点阴性对照**;
        · 「冻结一条」= ⑤ 黑盒记录推进。
    """
    return {
        "①": "前提: `Check_BillFrezY` 判定体真被走到(`TaskFreeze.c:875` 命中), 且那刻 "
             "`TAB_MeterSty.style == TP_Local`(=1) —— 月阶梯只对本地表成立",
        "②": "月形态(`ID_YearCount1` 第 0 组只带 时/日)走的是**月支**: 月支写点 "
             "`TaskFreeze.c:1041` 被走到",
        "③": "`frezNum` 按**月差**算: 月支写点那一刻的 `frezNum` == 离线按 "
             "`Diff_Months(月)`+`date[0]` 两条比较算出来的值",
        "④": "与年阶梯不混: **同一趟**里年支写点 `TaskFreeze.c:1075` 不被走到(两个写点分处 "
             "`flag == FALSE` 的两支)",
        "⑤": "698 读回: 该趟之后阶梯结算冻结记录(子类 0x11)最新一条记录推进(或由『无记录』变为有一条)",
    }




# ---- 11-2 的九步: 一步一个积木, 脚本正文一行一步(顺序即步骤, 见 project/tests/_test_11_2_month_step.py) ----
# 读动词(首参 ser)返回数据, 判据动词返回证据记录 —— 与 1-2 段同一形状。
# `wb` = 脚本给的那个会话偏函数袋(五个键 arm/wait/neq/inj/miss), 没会话时整个是 `None` ——
# 那样本段每一步各自记「没做成」, 不冒充成"断点没命中"。
# ⚠ ② 与 ④ 要各注入一趟(各占一个自然分钟步进, 各写一条记录):
#   · ② 用 `inject_hit(watch=:1041)` —— 命中了就是"月支被走到";
#   · ④ 用 `inject_miss(watch=:1075)` —— **造出月形态之后, 年支写点仍未被走到**。
# ⚠ ④ 为什么必须用 `inject_miss` 而不能"命中 :1041 之后另开一个否定期望": 后者要等 `inject_hit`
#   返回才去挂 `:1075` 的断点, 而那一趟早已在放行后的微秒级里跑完了 ⇒ 那个窗口里永远静默、
#   必然"超时达成" —— 看着是通过, 其实什么都没看(与 4-7 段头记的"窗口开错"同一类)。


def month_step_intro(have_wb, wb_waived=False):
    """第一步 · 开场: 本段在造什么、走哪条支 —— 只打印, 不判。"""
    print("\n===== 11-2 月阶梯: 自然分钟步进(否定期望) + 注入月形态造跨月边界 =====")
    if not have_wb and not wb_waived:
        print("   !! 本次无调试会话 → 断点观测(白盒)整体**未做**; 本次范围 = 仅黑盒 (②③④ 都答不了"
              "『走的是哪一支』, 见 CLAUDE.md「凭什么算「真实测试」·两种观测」)")
    elif not have_wb:
        print("   -- 本次**用户指定**只做黑盒(串口观测) ⇒ 断点观测(白盒)按指定不做"
              "(J 列须记明本次范围)")




def month_step_read_row(ser, tag, *, subclass=LADDER_SETTLEMENT_FREEZE_SUBCLASS, wait=3.0):
    """第二步/第五步 · 黑盒读数: 读阶梯结算冻结最新一条。

    `tag` 是**打屏用的那一格**(第二趟要读同一行时, 它得说清这是哪一趟 —— 别名混着读,
    读数才比得明白)。
    """
    row = read_freeze_row(ser, subclass, 1, wait=wait, empty_ok=True)
    print("   %s: 阶梯结算冻结(子类 0x%02X) 最新一条 = %s" % (tag, subclass, rec_row_txt(row)))
    return row




def month_step_gate(wb, *, bp_gate=("TaskFreeze.c", 875), gate_vars=(), timeout=BFY_WAIT):
    """第三步 · ① 判定: 风格判定那个断点停到没有 + 那刻 `TAB_MeterSty.style` 是不是 TP_Local。"""
    recs, why, add = _rec_bag()
    if wb is None:
        add("① 风格判定那个断点(TaskFreeze.c:875)停到 + style==TP_Local", None,
            "本次无调试会话(或用户指定只做黑盒) ⇒ 这一半不做", crit="①",
            falsify=_MST_FALSIFY["①"], obs=judge.DEBUG)
        return _rec_close(recs, why)
    gate_vars = tuple(gate_vars or BFY_GATE_VARS)
    bpno = wb["arm"](bp_gate)
    r = wb["wait"](bpno, timeout, vars=gate_vars,
                   label="11-2 风格判定那个断点(TaskFreeze.c:875)", crit=None, falsify=None)
    hit_detail = (r or {}).get("detail") or "没停到"
    style_txt = ((r or {}).get("vars") or {}).get("TAB_MeterSty.style")
    st = bfy_style_txt(style_txt)
    if r is None or r.get("ok") is not True or st is None:
        add("① 风格判定那个断点(TaskFreeze.c:875)停到 + style==TP_Local", None,
            "没停到 :875 或 style 读不出来(等满 %.0fs, 值=%r) ⇒ 判定朝哪边这次判不了 —— %s"
            % (timeout, style_txt, hit_detail), crit="①", falsify=_MST_FALSIFY["①"],
            obs=judge.DEBUG)
    else:
        add("① 风格判定那个断点(TaskFreeze.c:875)停到 + style==TP_Local", st,
            "停在 :875(%s), 那刻 TAB_MeterSty.style=%s ⇒ 风格判定%s"
            % (hit_detail, style_txt, "放行" if st else "**拦掉**(判定体不执行)"),
            crit="①", falsify=_MST_FALSIFY["①"], obs=judge.DEBUG)
    return _rec_close(recs, why)




def month_step_neg(wb, *, bp_month=("TaskFreeze.c", 1041), write_vars=(), neg_win=BFY_NEG_WIN):
    """第四步 · ② 的白盒半边: 普通分钟步进里, 月支写点**不该**命中(那一趟固件在 :917 就 return)。

    ⚠ 这条否定期望要开满 `BFY_NEG_WIN` —— 它盯的是普通分钟步进, 断点在整段窗口里一直挂着。
    """
    recs, why, add = _rec_bag()
    if wb is None:
        return recs
    write_vars = tuple(write_vars or BFY_WRITE_VARS)
    r = wb["neq"](bp_month, neg_win, vars=write_vars,
                  label="11-2 月支写点否定期望(TaskFreeze.c:1041, 普通分钟步进)",
                  crit="②", falsify=_MST_FALSIFY["②"])
    if r is not None:
        recs.append(r)              # ② 的白盒半边并进账本
        print("      ②(普通趟): %s" % (r.get("detail") or ""))
    return _rec_close(recs, why)




def month_step_leg_month(wb, *, bp_inj, bp_month, at_vars=(), write_vars=(),
                         assigns=None, inj_timeout=BFY_INJ_WAIT):
    """第五步 · ②③ 的第一趟: 停 `:887` 注入月形态(月字节回退 + 12B 表写成月形态) ⇒ 月支写点应命中。

    返回 `(recs, r2)` —— `r2` 是那一停的记录, 第六步据它比 `frezNum`(造不出来时是 `None`)。
    """
    recs, why, add = _rec_bag()
    at_vars = tuple(at_vars or BFY_AT_VARS)
    write_vars = tuple(write_vars or BFY_WRITE_VARS)
    assigns = list(assigns or MST_INJ_ASSIGN)
    r2 = None
    if wb is not None and bp_inj is not None and bp_month is not None:
        r2 = wb["inj"](bp_inj, assigns, watch=bp_month, at_vars=at_vars, watch_vars=write_vars,
                       label="11-2 停 :887 注入: g_HisTime 月 −1 + buff[0..2]=月形态日期 (0,5,0)",
                       timeout=inj_timeout, crit="②", falsify=_MST_FALSIFY["②"])
        if r2 is not None:
            recs.append(r2)
            print("      ②: %s" % (r2.get("detail") or ""))
    else:
        add("② 月形态走月支: 写点 TaskFreeze.c:1041 被走到", None,
            "本次无调试会话(或用户指定只做黑盒)或注入点没配齐 ⇒ 跨月边界**造不出来**, 这一半不做 —— "
            "本半支没有可降级的黑盒替身(帧通道没有写 g_HisTime 的口)", crit="②",
            falsify=_MST_FALSIFY["②"], obs=judge.DEBUG)
    return _rec_close(recs, why), r2




def month_step_judge_freznum(r2):
    """第六步 · ③ 判定: 那一停读回来的 `frezNum` 与离线按月差算的期望值是否一致。"""
    recs, why, add = _rec_bag()
    hit2 = r2 is not None and r2.get("ok") is True   # ⚠ 只认三态, 不读 `hit`(见 11-1 ④ 那条 ⚠)
    vv = (r2 or {}).get("vars") or {}
    got = st_int(vv.get("frezNum"))
    want = _mst_expected()
    if not hit2:
        add("③ `frezNum` 按**月差**算", None,
            "月支写点 :1041 没命中 ⇒ 这一趟没走到月支, `frezNum` 没得比(这一半没做成)",
            crit="③", falsify=_MST_FALSIFY["③"], obs=judge.DEBUG)
    elif got is None:
        add("③ `frezNum` 按**月差**算", None,
            "命中 :1041 了, 但那一刻的 `frezNum` 读不出来(值=%r) ⇒ 这一条判不了"
            % (vv.get("frezNum"),), crit="③", falsify=_MST_FALSIFY["③"], obs=judge.DEBUG)
    else:
        add("③ `frezNum` 按**月差**算", got == want,
            "命中 :1041(@%s) 那刻 `frezNum`=%r; 离线按月差算 = %r(`Diff_Months` 绝对差 = 回退的"
            "月数, 而 `date[0]` 与 cur/his 的两条比较因时/日相同而相消) ⇒ %s"
            % ("命中" if hit2 else "未命中", got, want,
               "一致" if got == want else "**不一致**: 不是按月差算的"),
            crit="③", falsify=_MST_FALSIFY["③"], obs=judge.DEBUG)
    return _rec_close(recs, why)




def month_step_leg_year(wb, *, bp_inj, bp_year, at_vars=(), write_vars=(),
                        assigns=None, same_win=BFY_SAME_WIN, inj_timeout=BFY_INJ_WAIT):
    """第七步 · ④ 第二趟: 再造一次月形态, 年支写点**仍不该被走到**(与年阶梯不混)。"""
    recs, why, add = _rec_bag()
    at_vars = tuple(at_vars or BFY_AT_VARS)
    write_vars = tuple(write_vars or BFY_WRITE_VARS)
    assigns = list(assigns or MST_INJ_ASSIGN)
    r4 = None
    if wb is not None and bp_inj is not None and bp_year is not None:
        r4 = wb["miss"](bp_inj, assigns, watch=bp_year, at_vars=at_vars, watch_vars=write_vars,
                        window=same_win, timeout=inj_timeout,   # ⚠ 两个尺度: 等注入点 100s(分钟步进), 观察窗口 4s
                        label="11-2 停 :887 注入月形态 → 年支写点 :1075 应仍不被走到",
                        crit="④", falsify=_MST_FALSIFY["④"])
        if r4 is not None:
            recs.append(r4)
            print("      ④: %s" % (r4.get("detail") or ""))
    else:
        add("④ 与年阶梯不混: 同一趟里年支写点 TaskFreeze.c:1075 不被走到", None,
            "本次无调试会话(或用户指定只做黑盒)或断点没配齐 ⇒ 这一半不做(`inject_miss` 是它的唯一通道)",
            crit="④", falsify=_MST_FALSIFY["④"], obs=judge.DEBUG)
    return _rec_close(recs, why), r4




def month_step_advance(pre, post, premise):
    """第八步 · ⑤ 判定: 黑盒读回 —— 那两趟之后记录有没有推进(或由无记录变有)。

    `premise` = 跨月边界那趟真造出来了吗(注入命中才算)。没造出来时固件**本就不该生成**记录,
    那时读数既不能支持也不能否定本条 ⇒ 记未证, 不记失败。
    """
    recs, why, add = _rec_bag()
    adv1 = rec_advanced(pre, post)
    if premise:
        why5 = "边界那趟前 %s → 后 %s" % (rec_row_txt(pre), rec_row_txt(post))
    else:
        why5 = ("注入没造出跨月边界(月支写点未走到) ⇒ 这一趟固件**本就不该生成**, "
                "读数 %s → %s 既不能支持也不能否定本条 ⇒ 记未证, 不记失败"
                % (rec_row_txt(pre), rec_row_txt(post)))
    add("⑤ 698 读回: 阶梯结算冻结记录最新一条推进(或由无记录变为有一条)", bfy_pos_ok(adv1, premise),
        why5, crit="⑤", falsify=_MST_FALSIFY["⑤"])
    return _rec_close(recs, why)
