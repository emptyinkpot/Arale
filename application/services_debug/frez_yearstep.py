# -*- coding: utf-8 -*-
"""frez_yearstep —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog


# 本模块使用的混测布局、样例、等待参数；从旧工程画像迁入，数值保留。
YST_YEAR_BACK_CARRY = 1

YST_YEAR_BACK_OVER = 5

YST_DOSE_BYTES = (0xA5, 0x5A, 0x00, 0x00)

YST_DOSE_ASSIGN = [("buff[%d]" % (6 + _i), "0x%02X" % _b) for _i, _b in enumerate(YST_DOSE_BYTES)]

from meterlib.p698 import encode_request

from application.meter import Meter

from common import judge
from application.services_debug.commands import read_freeze_row
from application.services_debug.energy import _rec_bag, _rec_close
from application.services_debug.frez_common import st_int
from application.services_debug.frez_year import (
    BFY_AT_VARS, BFY_FREZ_ADD, BFY_GATE_VARS, BFY_INJ_ASSIGN, BFY_INJ_WAIT, BFY_NEG_WIN,
    BFY_PARAM_BYTES, FREEZE_SUBCLASS_LADDER_SETTLEMENT, BFY_WAIT, BFY_WRITE_VARS, SETTLEMENT_ENERGY_OAD,
    ST_RCSD_KWH, _bfy_dates_from_bytes, bfy_inject_allow, bfy_neg_ok, bfy_style_txt,
    freeze_settle_kwh_raw, rec_advanced, rec_row_txt
)



# ---------------------------- 11-1 年阶梯 ----------------------------
# 注入(两处, 同一趟): :887 造跨年边界, :1008 改档位电量那一列的源。
# 年份回退数写成常量 —— 超档那条的判定是 `frezNum > frezAdd`, 而 `frezNum = 年差 × dateNum`,
# 本台 dateNum=1、frezAdd=4 ⇒ **年差 ≥ 5 才超档**。两个场景一个 1、一个 5, 判据离线能算清。











def year_step_inject_allow():
    """11-1 要注入的表达式名字 —— 与 4-7 **同一份名单**(同一停点 :887、同一批名字)。

    两处注入(`:887` 的年字节+日期表、`:1008` 的 `buff[6..9]`)合起来要点的名字就是这些:
    `buff[6..9]` 本来就含在 `buff[0..11]` 里。白名单按**名字**点名、与值无关, 故两个场景
    (年份 −1 / 年份 −5)与两组写值**共用这一份**。
    """
    return bfy_inject_allow()




def year_step_dose_allow():
    """11-1 `:1008` 那一停补写的名字(`then_assigns`) —— 白名单要并进会话里。"""
    return tuple(e for e, _v in YST_DOSE_ASSIGN)




def _yst_expected(date_bytes, back, frez_add=BFY_FREZ_ADD):
    """**纯函数**: 本台这一趟(时钟同步、只把年份回退 `back` 年)固件会算出的 `frezNum` 与 `over`。

    照 `TaskFreeze.c:975-996`: `frezNum = 年差 × dateNum`, 再对每条 date 按 cur/his 各 ±1;
    **cur 与 his 除年份外同值**(`g_HisTime` 每趟结尾被 `Copy_Data` 刷成 `g_CurTime`) ⇒ 那些 ±1
    两两抵消, 只剩 `back × len(dates)`。返回 `(frezNum, over)`。
    用它离线核"注进去的年数到底超没超档"—— 注错了只会看到一句"写点没命中", 而那与"固件没走这支"
    在账本里长得一样(本仓最忌讳的那类)。
    """
    dates, _flag = _bfy_dates_from_bytes(date_bytes)
    n = int(back) * len(dates)
    return (frez_add if n > frez_add else n), (n > frez_add)




def _yst_raw_kept(raw, dose_bytes=YST_DOSE_BYTES):
    """记录尾部原始字节里**还找不找得到**注入源的特征字节 → 三态 True/False/None(读不到)。

    `dose_bytes` 里的 0 不参与判定(0 到处都是, 没有区分力)。`raw is None`(没读到记录)返 None ——
    那是"这一次没做成", 不是"源没被保留"(judge 三态)。
    """
    if raw is None:
        return None
    return all(any(_b == _x for _x in raw) for _b in dose_bytes if _b)




def year_step_criteria():
    """11-1 的**预设条目**。测试前定死。

    ⚠ 规格 I 列原文三条:「年边界档位电量结转正确; 冻结一条; 档状态与规范一致(远程费控不适用)」。
      照 4-7 的口径:
        · 「远程费控不适用」= 本台**是**本地表(4-7 已证 `style==TP_Local`), 那半支在本台不构成条目;
        · 「前提 style==TP_Local」写在 I 列的「判不过/待核」里 ⇒ 它是 ①, 照 4-7 的做法用断点读 style;
        · 「档状态与规范一致」落到**超档那一支**(`:993-996` 截到 frezAdd 并置 `over`) ⇒ ④。
      ⚠ 「结转」那一条**必须靠注入造出一个非零的源**(本台那一列当前值是 0, 结转与清零写出来同形)——
        这不是"证不了", 是**触发通道缺一条**(帧通道没有写 `g_HisTime`、也没有写那一列的口)。
    """
    return {
        "①": "前提: `Check_BillFrezY` 判定体真被走到(`TaskFreeze.c:875` 命中), 且那刻 "
             "`TAB_MeterSty.style == TP_Local`(=1) —— 年阶梯只对本地表成立",
        "②": "没有跨结算边界时不产生: 普通分钟步进里两个写点 `:1041`/`:1075` 都不命中, 且 698 的"
             "阶梯结算冻结记录(子类 0x11)记录序号不推进",
        "③": "未超档那趟(`over == FALSE`)档位电量**结转**: 清零点 `TaskFreeze.c:1012` **不**被执行, "
             "且那趟记录尾部那一列**原样保留**当时的值(注入源的特征字节还找得到)",
        "④": "超档那趟(`frezNum > frezAdd`)档状态与规范一致: 清零点 `TaskFreeze.c:1012` **被执行**, "
             "且那趟记录尾部那一列**被清零**(注入源的特征字节找不到)",
    }




# ---- 11-1 的八步: 一步一个积木, 脚本正文一行一步(顺序即步骤, 见 project/tests/_test_11_1_year_step.py) ----
# 与 4-6 同一形状: 判据文字 / crit / falsify 由脚本给(那是本子项的判过汇总, 库不替它起名);
# 本段每个动词只做一件事 —— 一次读 / 一次发 / 一次比, 返回数据或证据记录, 各自打印读过什么、
# 比了什么。`wb` = 脚本给的那个会话偏函数袋(`arm`/`wait`/`neq`/`inj`), 没会话时整个是 `None`。
# ⚠ **两个场景的顺序**: 结转在前、超档在后。两趟都会各写一条记录、各把序号推一格, 而判据看的是
#   **各自那趟之后读回的那一列**, 与顺序无关; 定这个次序只是让"先看正常档、再看越界档"读日志顺一点。
# ⚠ **③ 为什么不另开一个"清零点未命中"的否定期望**(与 4-7 的 ② 不同): `inject_hit` 在 `:1008`
#   那一停写完剂量就 `resume` 了, 而此刻清零点 `:1012` 的断点**还没挂上** —— 中间隔着从 :1008 走到
#   :1012 的那几条指令(微秒级)。等它返回再去挂, 那一趟早已跑过 ⇒ 那种"否定期望"**必然超时达成**,
#   是静默无效的。改用**等价的黑盒读数**: 剂量写在 `:1008`(那时 `Prep_ObjData` 已填完、写入点还没跑),
#   而**唯一**能抹掉那 4 个字节的地方就是 `:1012 Set_Data`(`:1075` 只读不写) ⇒
#   「记录尾部还找得到剂量」与「`:1012` 没被执行」是同一件事, 且可黑盒读到。故 ③ 不用断点否定期望。
# ⚠ ② 的两个否定期望反过来**要**开满 `neg_win`(70s): 它们盯的是**普通趟**(窗口里必然含一个自然
#   分钟步进), 断点在整段窗口里一直挂着, 没有上面那种竞态。


def year_step_intro(have_wb, wb_waived=False):
    """第一步 · 开场: 本段在造什么、走哪条支 —— 只打印, 不判。"""
    runlog.emit("text", "\n===== 11-1 年阶梯: 自然分钟步进(否定期望) + 注入造跨年边界(结转/超档两趟) =====", channel='A')
    runlog.emit("text", "   本台 %s = %d(:993 的 frezAdd; 年差 ≥ %d 才超档)"
          % ("TAB_FrezAdd[7]", BFY_FREZ_ADD, BFY_FREZ_ADD + 1), channel='A')
    if not have_wb and not wb_waived:
        runlog.emit("text", "   !! 本次无调试会话 → 断点观测(白盒)整体**未做**; 本次范围 = 仅黑盒 (③④ 的"
              "「清零点被执行没有」没有可降级的黑盒替身 —— 台面那一列当前值是 0, 光读记录分不开"
              "结转与清零; 见 CLAUDE.md「凭什么算「真实测试」·两种观测」)", channel='A')
    elif not have_wb:
        runlog.emit("text", "   -- 本次**用户指定**只做黑盒(串口观测) ⇒ 断点观测(白盒)按指定不做"
              "(J 列须记明本次范围)", channel='A')




def year_step_read_row(ser, tag, *, subclass=FREEZE_SUBCLASS_LADDER_SETTLEMENT, wait=3.0):
    """第二步/第五步 · 黑盒读一条: 阶梯结算冻结最新一条(比"记录推进了没有"用)。"""
    row = read_freeze_row(ser, subclass, 1, wait=wait, empty_ok=True)
    runlog.emit("text", "   %s: 阶梯结算冻结(子类 0x%02X) 最新一条 = %s" % (tag, subclass, rec_row_txt(row)), channel='A')
    return row




def year_step_read_raw(ser, tag, *, subclass=FREEZE_SUBCLASS_LADDER_SETTLEMENT, wait=3.0):
    """第二步 · 黑盒读那一列: 数据结算用电量的**原始字节**(比"注入的剂量还在不在"用)。"""
    raw = freeze_settle_kwh_raw(Meter.attach(ser).exchange(encode_request('read_record', 0, f'50{subclass:02X}0200', pos=1, rcsd=ST_RCSD_KWH), chip='管理芯', timeout=wait)['apdu'])
    runlog.emit("text", "   %s: 那一列(数据结算用电量 %s)原始字节 = %s"
          % (tag, SETTLEMENT_ENERGY_OAD, raw.hex(" ").upper() if raw else "读不到"), channel='A')
    return raw




def year_step_neg(wb, *, bp_month, bp_year, write_vars=(), neg_win=BFY_NEG_WIN,
                  crit=None, falsify=None):
    """第三步 · ② 的白盒半边: 两个写点在**普通趟**都不该命中(窗口里必然含一个自然分钟步进)。

    本台参数区那份年结算日期表是出厂无效值(12 个 99) ⇒ 普通趟在 `:917` 就 return,
    **月支/年支谁也到不了** ⇒ 这两个否定期望证的是"没有跨边界就不走到写点"。
    """
    recs, why, _add = _rec_bag()
    if wb is None:
        return recs
    write_vars = tuple(write_vars or BFY_WRITE_VARS)
    for bp, nm in ((bp_month, "月支 :1041"), (bp_year, "年支 :1075")):
        if bp is None:
            continue
        r = wb["neq"](bp, neg_win, vars=write_vars,
                      label="11-1 %s 写点否定期望(普通分钟步进)" % nm,
                      crit=crit, falsify=falsify)
        if r is not None:
            recs.append(r)          # ⚠ 并进账本, 不是只打给人看: 这一条才是 ② 的**白盒半边**
            runlog.emit("text", "      %s: %s" % (nm, r.get("detail") or ""), channel='A')
    return _rec_close(recs, why)




def year_step_gate(wb, *, bp_gate, gate_vars=(), timeout=BFY_WAIT, label="", crit=None, falsify=None):
    """第四步 · ① 判定: 风格判定那个断点停到没有 + 那刻 `TAB_MeterSty.style` 是不是 TP_Local。"""
    recs, why, add = _rec_bag()
    if wb is None:
        add(label, None, "本次无调试会话(或用户指定只做黑盒) ⇒ 判定体走到没有这件事本次没做成",
            crit=crit, falsify=falsify, obs=judge.DEBUG)
        return _rec_close(recs, why)
    gate_vars = tuple(gate_vars or BFY_GATE_VARS)
    bpno = wb["arm"](bp_gate)
    r = wb["wait"](bpno, timeout, vars=gate_vars,
                   label="11-1 风格判定那个断点(TaskFreeze.c:875)", crit=None, falsify=None)
    hit_detail = (r or {}).get("detail") or "没停到"
    style_txt = ((r or {}).get("vars") or {}).get("TAB_MeterSty.style")
    st = bfy_style_txt(style_txt)
    if r is None or r.get("ok") is not True:
        add(label, None, "没停到 :875(等满 %.0fs) ⇒ 判定体走到没有这件事本次没做成 —— %s"
            % (timeout, hit_detail), crit=crit, falsify=falsify, obs=judge.DEBUG)
    elif st is None:
        add(label, None, "停在 :875 了(%s), 但 `TAB_MeterSty.style` 读不出来(值=%r) ⇒ 判定朝哪边这次判不了"
            % (hit_detail, style_txt), crit=crit, falsify=falsify, obs=judge.DEBUG)
    else:
        add(label, st, "停在 :875(%s), 那刻 TAB_MeterSty.style=%s ⇒ 风格判定%s"
            % (hit_detail, style_txt, "放行" if st else "**拦掉**(判定体不执行)"),
            crit=crit, falsify=falsify, obs=judge.DEBUG)
    return _rec_close(recs, why)




def year_step_advance(pre, mid, *, label="", crit=None, falsify=None):
    """第五步 · ② 的黑盒半边: 走完普通分钟步进, 记录序号**没有**推进。"""
    recs, why, add = _rec_bag()
    adv0 = rec_advanced(pre, mid)
    add(label, bfy_neg_ok(adv0),
        "基线 %s → 走完普通分钟步进 %s (没推进 ⇒ 本条达成)%s"
        % (rec_row_txt(pre), rec_row_txt(mid),
           " —— !! 这一趟**推进了**, 而没有跨结算边界, 固件不该产生" if adv0 is True else ""),
        crit=crit, falsify=falsify)
    return _rec_close(recs, why)




def _yst_carry_label(label):
    """③ 那一条的判据文字 —— 三条路径(注入成了 / 注入点没配齐 / 没会话)共用同一句, 不许只在一支里写。"""
    return label or "③ 未超档那趟(`over == FALSE`)档位电量结转"




def year_step_carry(wb, *, bp_inj, bp_over, at_vars=(), write_vars=(), assigns=None, dose=None,
                    inj_timeout=BFY_INJ_WAIT, label="", crit=None, falsify=None):
    """第六步 · ③ 结转那趟(年份 −1 ⇒ over=FALSE): 停 `:887` 注入年份回退, 等 `:1008` 写剂量。

    ⚠ `watch=:1008` 有两个用处: ① 它是"判定体真走到这一步"的硬证(那一停 `Prep_ObjData` 已填完
      记录正文、清零与写入点都还没跑); ② 它是**唯一**能改"源"的地方 —— 剂量写在那一停
      (`then_assigns`, 写在 `resume()` 之前), 才不会被 `:1004` 的 `Prep_ObjData` 覆盖掉。
      `:1008` 那句 `if (over == TRUE)` 两个场景都过(它是 `if` 本身, 不是分支体), 故两趟共用。

    返回 `(recs, r)` —— `r` 是那一停的记录, 第七步据它读回那一列来判(造不出来时是 `None`)。
    """
    recs, why, add = _rec_bag()
    at_vars = tuple(at_vars or BFY_AT_VARS)
    write_vars = tuple(write_vars or BFY_WRITE_VARS)
    assigns = list(assigns or BFY_INJ_ASSIGN)
    dose = list(dose or YST_DOSE_ASSIGN)
    label = _yst_carry_label(label)
    r = None
    if wb is None:
        add(label, None, "本次无调试会话(或用户指定只做黑盒) ⇒ 这一半不做 —— 本台那一列当前值是 0, "
            "光靠读记录分不开『结转』与『清零』, 没有可降级的黑盒替身", crit=crit, falsify=falsify,
            obs=judge.DEBUG)
    elif bp_inj is None or bp_over is None:
        add(label, None, "脚本没把注入点配齐(`bp_inj`=%r / `bp_over`=%r) ⇒ 跨年边界与那一列要注入的"
            "源都造不出来, 这一半不做" % (bp_inj, bp_over), crit=crit, falsify=falsify,
            obs=judge.DEBUG)
    else:
        r = wb["inj"](bp_inj, [("g_HisTime[5]", "g_CurTime[5] - %d" % YST_YEAR_BACK_CARRY)] + assigns[1:],
                      watch=bp_over, at_vars=at_vars, watch_vars=write_vars,
                      label="11-1 停 :887 注入(年份 −%d) → 等 :1008 写剂量" % YST_YEAR_BACK_CARRY,
                      timeout=inj_timeout, crit=crit, falsify=falsify, then_assigns=dose)
        if r is not None:
            recs.append(r)
            runlog.emit("text", "      %s" % (r.get("detail") or ""), channel='A')
    return _rec_close(recs, why), r




def year_step_judge_carry(ser, r, base_raw, *, subclass=FREEZE_SUBCLASS_LADDER_SETTLEMENT, wait=3.0,
                          label="", crit=None, falsify=None):
    """第七步 · ③ 判定: 那趟之后记录尾部那一列**原样保留**了注入源没有。"""
    recs, why, add = _rec_bag()
    if r is None:
        return recs
    raw = freeze_settle_kwh_raw(Meter.attach(ser).exchange(encode_request('read_record', 0, f'50{subclass:02X}0200', pos=1, rcsd=ST_RCSD_KWH), chip='管理芯', timeout=wait)['apdu'])
    kept = _yst_raw_kept(raw)
    n, _over = _yst_expected(BFY_PARAM_BYTES, YST_YEAR_BACK_CARRY)
    add(_yst_carry_label(label), kept,
        "注入前 %s → 那趟后 %s ; 离线算 frezNum=%d ≤ frezAdd=%d ⇒ over=FALSE, 不应清零; "
        "剂量 %s 写在 :1008 那一停, 而唯一能抹掉它的地方就是 :1012 ⇒ 记录尾部还找得到它 "
        "与『:1012 没被执行』是同一件事。实测%s"
        % (base_raw.hex(" ").upper() if base_raw else "读不到",
           raw.hex(" ").upper() if raw else "读不到", n, BFY_FREZ_ADD,
           bytes(YST_DOSE_BYTES[:2]).hex(" ").upper(),
           "保留 ⇒ 达成" if kept else
           ("**没保留** ⇒ 那一趟把剂量清了(或剂量没写进去)" if kept is False else "读不到 ⇒ 未证")),
        crit=crit, falsify=falsify)
    return _rec_close(recs, why)




def year_step_over(wb, *, bp_inj, bp_clear, at_vars=(), clear_vars=(), assigns=None, dose=None,
                   inj_timeout=BFY_INJ_WAIT, label="", crit=None, falsify=None):
    """第八步 · ④ 超档那趟(年份 −5 ⇒ over=TRUE): 停 `:887` 注入, 等**清零句** `:1012` 命中。

    与第六步同形, 只换三样: 回退年数(`YST_YEAR_BACK_OVER`, 离线算 `frezNum > frezAdd`)、
    等的那个断点(`bp_clear`, 清零点本身)、那刻要读的量(多一个 `off`)。返回 `(recs, r)`。
    """
    recs, why, add = _rec_bag()
    at_vars = tuple(at_vars or BFY_AT_VARS)
    clear_vars = tuple(clear_vars or (tuple(BFY_WRITE_VARS) + ("off",)))
    assigns = list(assigns or BFY_INJ_ASSIGN)
    dose = list(dose or YST_DOSE_ASSIGN)
    r = None
    if wb is None:
        add(label, None, "本次无调试会话(或用户指定只做黑盒) ⇒ 这一半不做"
            "(清零点被没被执行只有指令路径答得了)", crit=crit, falsify=falsify, obs=judge.DEBUG)
    elif bp_inj is None or bp_clear is None:
        add(label, None, "脚本没把注入点配齐(`bp_inj`=%r / `bp_clear`=%r) ⇒ 超档那一趟没造出来, "
            "这一半不做" % (bp_inj, bp_clear), crit=crit, falsify=falsify, obs=judge.DEBUG)
    else:
        r = wb["inj"](bp_inj, [("g_HisTime[5]", "g_CurTime[5] - %d" % YST_YEAR_BACK_OVER)] + assigns[1:],
                      watch=bp_clear, at_vars=at_vars, watch_vars=clear_vars,
                      label="11-1 停 :887 注入(年份 −%d) → 等清零句 :1012" % YST_YEAR_BACK_OVER,
                      timeout=inj_timeout, crit=crit, falsify=falsify, then_assigns=dose)
        if r is not None:
            recs.append(r)
            runlog.emit("text", "      %s" % (r.get("detail") or ""), channel='A')
    return _rec_close(recs, why), r




def year_step_judge_over(ser, r, *, subclass=FREEZE_SUBCLASS_LADDER_SETTLEMENT, wait=3.0, label="", crit=None, falsify=None):
    """第九步 · ④ 判定: 清零点命中没有 + 那趟记录尾部那一列**被清零**没有。

    未截前的年份差(= 回退年数 × 有效日期组数)与 `_yst_expected` 返回的 `n` 分开写 ——
    `n` 是**被 frezAdd 截过**的那个数, 直接写进「n > frezAdd」会读成 4>4(假话)。
    """
    recs, why, add = _rec_bag()
    if r is None:
        return recs
    raw = freeze_settle_kwh_raw(Meter.attach(ser).exchange(encode_request('read_record', 0, f'50{subclass:02X}0200', pos=1, rcsd=ST_RCSD_KWH), chip='管理芯', timeout=wait)['apdu'])
    kept = _yst_raw_kept(raw)
    n_pre = YST_YEAR_BACK_OVER * len(_bfy_dates_from_bytes(BFY_PARAM_BYTES)[0])
    # ⚠ 判"命中没有"只认 `ok` 三态 —— `record()` 把 `hit` 折进 detail/ok 之后**不再返还**
    #   它(`common/judge.rec` 只有七键), `r.get("hit")` 恒 None(见 `_rec_hit` 的 ⚠)。
    hit = r.get("ok") is True
    off = st_int((r.get("vars") or {}).get("off"))
    add(label, None if not hit else (kept is False),
        "停 :887 注入年份 −%d ⇒ 离线算年份差 %d > frezAdd=%d ⇒ over=TRUE ⇒ 清零点 "
        "`TaskFreeze.c:1012` 应被执行; 实测%s; 那一停的 `off`=%r(清零落在 `buff[off..off+3]`); "
        "那趟后记录尾部 %s (剂量 %s %s)"
        % (YST_YEAR_BACK_OVER, n_pre, BFY_FREZ_ADD,
           "**命中了 :1012**" if hit
           else "**没命中** ⇒ 超档支没走到(这一半没做成)",
           off,
           raw.hex(" ").upper() if raw else "读不到", bytes(YST_DOSE_BYTES[:2]).hex(" ").upper(),
           "已清掉 ⇒ 达成" if kept is False else
           ("**还在** ⇒ 没清(或清的偏移不是那一列)" if kept is True else "读不到 ⇒ 未证")),
        crit=crit, falsify=falsify, obs=judge.DEBUG)
    return _rec_close(recs, why)
