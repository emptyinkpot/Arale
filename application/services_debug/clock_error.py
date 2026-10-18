# -*- coding: utf-8 -*-
"""clock_error —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from application import operations as app_ops, meter as app_clocks
from application import objects as _objects698


# 本模块使用的混测布局、样例、等待参数；从旧工程画像迁入，数值保留。
CE_REC_CAP = 10

CE_BPT_INJ = ("TaskTime.c", 275)

CE_BPT_HIT = ("TaskRecord.c", 1508)

CE_BPT_HIT_VARS = ("str", "sour")

CE_BPT_CLR = ("DLT645App.c", 734)

CE_INJ_VARS = ("g_MeterTime", "g_MeterTime_Backup")

CE_INJ_ASSIGN = [("g_MeterTime[5]", "g_MeterTime[5] - 1")]

CE_CALI_DELTA = 120

CE_TOL = 15

CE_VARS_CLR = ("setTime", "is698", "mode")

CE_BP_WAIT = 20.0

from application.meter import Meter

from common import judge
from application.services_debug.commands import clock_add, clock_dt, event_advanced, read_event_row, send
from common.judge import rec



# ==================== 5-8『时钟故障』: 注入造故障 + 645 广播校时清故障(2026-09-16 建) ====================

#   ① 超差/倒退/超前正确判故障并写库  ② 恢复/校时后事件清除  ③ 时标正确
#
# ---- 为什么触发只能走注入(结构性, 不是"本台缺通道") ----
#   `Run_TaskTime` 的每秒分支(`TaskTime.c:265-275`): :272 把上一秒的 `g_MeterTime` 拷进
#   `g_MeterTime_Backup`, :273 从 RTC 重读 `g_MeterTime`, :275 把这两者交给
#   `Check_And_Correct_RTC(PTime=备份, Buff2=当前)`。判故障的三个条件(:1095-1097)就是比这两者:
#   `Check_DateTime(Buff2)!=TRUE`(无效) / `Comp_Data(Buff2,PTime,6)<0`(倒退) / `Diff_Days>1000`。
#   **所有写钟帧都经 `Set_MeterTime`, 它同时更新 RAM 镜像与 RTC 硬件** ⇒ 下一轮这两个值恒等
#   ⇒ `Comp_Data == 0` ⇒ 帧通道**永不判故障**。这是《调试器注入》§1 那个"写入口把值判定住"的
#   标准形状 ⇒ 不是"证不了", 是**触发通道缺一条**。
#   (645 0x14 直写管理芯 RTC 看似能绕开, 但归档文实测它"几秒内被计量芯 SPI3 回拨拉回", 与本仓每秒
#    的 `MSG_SecStep` 是**同量级的抽签** —— 正是 2-1 判据③ 踩过的那个形状, 故不用它。)
#
# ---- 断点(全部经 gdb `info line` 现核, 2026-09-16) ----
#   TaskTime.c:275    0x27f88 <Run_TaskTime+54>            注入停靠点(参数求值之前)
#   TaskTime.c:1103   0x28c30 <Check_And_Correct_RTC+76>   判据断点: 分支①(用备份时间校正)
#   DLT645App.c:734   0x33c6a <CMD_CaliTime+966>           清除断点 `Recd_TimeError(FALSE,0)`
#   ⚠ 为什么断点在 :275 而不是 :273 之后: :274 `Fetch_CRC(g_MeterTime, 6)` 会重算尾部两字节, 注在它
#     之前会被覆盖 ⇒ 判据断点永不命中 ⇒ **静默假阴性**。:275 这一停在参数求值之前, 改的是将要传进去的
#     那个数组; 且 `Check_And_Correct_RTC` 只校验 `PTime` 的 CRC(:1099) **不校验 Buff2**。
#   ⚠ 不给 `gate`: 本项**没有触发帧**(状态是我们自己造的) ⇒ 不存在"别人的一次调用"; :275 每秒执行
#     一次, 任何一秒都同等合格。(`gate` 的用途见《调试器注入》§2.3 —— 那是热路径**且有帧**时的事。)
#
# ---- 判据②的观测口径(容易判错, 单独钉住) ----
#   `Recd_TimeError(FALSE, 0)`(`TaskRecord.c:1503` 的 `str==FALSE` 支)的语义是**给这条记录补结束时间**
#   (`buff[6..11]` 写结束时间、`buff[22]/[27]` 写结束时刻电量), **不是删记录**。
#   ⇒ 「事件清除」在本固件的可观测形态是「最近一条的**结束时间**由空变成校时时刻」, **不是条数回落**。
#   ⚠ 规格「不清→核 698/:10204」那半句指向的是**死代码**: `DLT698App.c` 的整块 `case 0x400002` 被块注释
#     罩住(`/*` 起于 :10190 之前, `*/` 收于 :10254 之后) ⇒ **698 侧根本没有清除路径, 只有 645 侧**。
#     故本项不列"698 清除"条目 —— 列了就是把"测不到"伪装成"待测"。
# ---- 判据① 的"写库"那一半**受固件自己的判定管**(2026-09-16 实跑定死, 别当成固件不判故障) ----
#   `Recd_TimeError` 体首有一道判定(`TaskRecord.c:1508-1526`): 读最新一条, 若「头有(发生时间)、
#   尾无(结束时间)」⇒ `str=TRUE`(判故障要记新的一条)时**直接返 FALSE、一个字都不写**;
#   反过来, 没有未闭合记录时 `str=FALSE`(清故障要补尾巴)也返 FALSE。
#   ⇒ 台上只要已经躺着一条**未闭合**的时钟故障记录, 三个分支的 `Recd_TimeError(TRUE,0)`
#     (`:1103`/`:1115`/`:1125`)全都写不进去 ⇒ 「事件 0x2E 新增一条」这个观测口径
#     **结构上不成立** —— 它不是"固件不判故障", 是**台面状态把判定关上了**。
#   故本项**跑法是 ② 先、① 后**: 先让 645 广播校时给那条未闭合记录补上尾巴(判定就开了),
#   再注入 —— 此时"判故障并写库"才观测得到。基线里没有未闭合记录时判定本就是开的, 顺序无关。
EVENT_CODE_CLOCK_ERROR = _objects698.EVENT_CODE_CLOCK_ERROR


CLOCK_ERROR_RECORD_COLUMNS_END = _objects698.CLOCK_ERROR_RECORD_COLUMNS_END


























_CE_FALSIFY = {
    "①": "固件在年字节倒退时不进判定(守卫被短路) ⇒ 不调 Recd_TimeError(TRUE,…)(TaskRecord.c:1508 "
         "不命中), 且事件 0x2E 不新增一条",
    "②": "校时成功后不清故障(:734 的 Recd_TimeError(FALSE,0) 被删/被判定挡) ⇒ 结束时间保持空 且 :734 不命中",
    "③": "时标取自**校正后**的时间而非故障发生的那一刻 ⇒ 发生时间会等于校时时刻, 而非注入时刻",
}




def clock_error_criteria():
    """5-8 的**预设条目**。测试前定死, 证据照它认领。

    ⚠ 四条都**可证**(①②③ 靠注入造故障, ⑦ 靠连造), 故没有 `unprovable` 条目。台面没接 J-Link 时
      ① 落 `ok=None`(造不出故障 ⇒ 没做成)→ 未定论 —— 那与"固件不判故障"是两件事, 不许混。
      ⑦ 只走帧通道(注入 + 645 闭合帧成对推进), 没会话时同样 `ok=None`。
    ⚠ ① 的**写库那一半**要先把台面上那条未闭合记录收掉(固件自己的判定, 见本节头那张说明)
      ⇒ 本项**跑法是 ② 先、① 后**; 没先跑 ② 时 ① 的写库半边如实记 `ok=None`, 不是 FAIL。
    """
    return {
        "①": "表钟被造出倒退 ⇒ 固件判『时钟故障』(调 `Recd_TimeError(str=TRUE)`, `TaskRecord.c:1508`)"
             "并在事件 0x2E 新增一条",
        "②": "校时成功后事件清除(:734 Recd_TimeError(FALSE,0)): 最近一条的**结束时间**被补上",
        "③": "时标正确: 故障的发生时间 ≈ 触发时刻, 结束时间 ≈ 校时时刻",
        # 规范「事件记录」那一节的「最近 N 次」: 容量在固件里就是 `NUM_TimeError`(= CE_REC_CAP,
        #   RecdData.h:170)。本条判它**封顶在容量上**且顶掉的是最早那条。
        "⑦": "最近 %d 次『时钟故障』封顶在容量上: 连造 %d 回后该口条数停在 %d, 且第 %d 条"
             "(最早那条)被顶掉 —— 其序号与发生时刻不再是连造前那对"
             % (CE_REC_CAP, CE_REC_CAP + 1, CE_REC_CAP, CE_REC_CAP),
    }




def ce_inject_allow():
    """本子项要注入的表达式名字 —— 脚本构造会话时喂 `inject_allow=`(库**不替脚本开会话**)。

    白名单按名字点名、不按值: 改注入什么值(今天 −1 年, 明天换个方向)名单一个字都不用动。
    """
    return tuple(e for e, _v in CE_INJ_ASSIGN)




def ce_blank(ts):
    """结束时间列『还没补』的两种形态: 解不出(None) 或 全零时标('0000-00-00 00:00:00')。"""
    return (not ts) or str(ts).startswith("0000-00-00")




def _ce_secs(a, b):
    """两个钟串的秒差(b − a); 任一读不出 → None(**不猜 0**)。
    解析与平移一律走库里的 `clock_dt`/`clock_add`(通用钟串积木), 本函数只做减法。"""
    da, db = clock_dt(a), clock_dt(b)
    return None if (da is None or db is None) else (db - da).total_seconds()




def read_clock_error_event(ser, pos=1, chip=None, wait=3.0):
    """读事件 0x2E『时钟故障』第 pos 条 → `{"occur": rec, "end": rec}`(两次记录读回)。

    列定义源 = 固件 `TAB_TimeError`(`DLT698App.c:2739`): 序号 `20220200` /
    **发生时间 `201E0200`(存储偏移 0)** / **结束时间 `20200200`(偏移 6)** / 事件源 `20240200`。
    两列都是 `T_DateTimeS`, 各发一次 GetRequestRecord(**只换 RCSD 那一列**), 复用 `read_event_row`
    的解码(它取记录头之后第一个 `0x1C`)。请求 OAD 经 `record_req_oad` 归一成 `302E0200`。
    ⚠ 结束时间列若解不出/为全零, 就是"还没补" —— 由 `ce_blank` 统一判, **不猜 0**。
    """
    return {"occur": read_event_row(ser, EVENT_CODE_CLOCK_ERROR, pos, chip=chip, wait=wait, col="发生时间"),
            "end": read_event_row(ser, EVENT_CODE_CLOCK_ERROR, pos, rcsd=CLOCK_ERROR_RECORD_COLUMNS_END, chip=chip, wait=wait,
                                  col="结束时间")}




def clock_error_inject_evidence(ser, inj, at=None, watch=None, assigns=None,
                                at_vars=None, watch_vars=(), timeout=30.0, pre=None, rd=None):
    """5-8 判据① + ③(发生侧) —— 注入造出『时间倒退』, 固件应判故障并写库。

    返回 `(recs, why, scope)`: recs = 证据记录列表, why = 逐条说明, `scope=None` = 半中途中止(没做成)。
    `inj is None`(没接 J-Link)⇒ 返回 `(None, …, None)`: **故障造不出来 ⇒ 这一半不做**。
    不许拿"读不到故障事件"去写"固件没判" —— 那是拿没做成的观测给固件定罪。
    ⚠ 这一半在本固件**没有可降级的黑盒替身**(与 5-3/5-5 不同): 事件不会自己产生,
      没会话时不是"换个通道看", 是**什么都没得看**。
    ⚠ **写库那一半受固件自己的判定管**(本节头那张说明): `pre` 里最近一条若**未闭合**, 固件在
      `TaskRecord.c:1508-1526` 就返 FALSE 了 ⇒ 事件不会新增 —— 那是**台面属性**, 记 `ok=None`,
      不是 FAIL。要观测到写库, 调用方须**先跑判据②**(让校时给那条尾巴补上), 再调本函数。

    `rd` = 读回回调二元组 `(读表钟, 读事件)`; 缺省即真函数。**这是给"只想验判定逻辑"的调用方
      留的口子** —— 判定逻辑(三态分不分得开)本身与 698 应答编码无关, 不该为了验它去搭一台真表。
    """
    at = at or CE_BPT_INJ
    watch = watch or CE_BPT_HIT
    watch_vars = tuple(watch_vars or CE_BPT_HIT_VARS)
    assigns = assigns or CE_INJ_ASSIGN
    at_vars = tuple(at_vars or CE_INJ_VARS)
    if inj is None:
        return None, "5-8: 没接 J-Link ⇒ 注入造不出『时间倒退』⇒ 故障事件不会产生, 这一半不做", None
    _clock, _event = rd or (lambda serial, **kw: app_ops.decoded(app_clocks.read_clock(Meter.attach(serial), chip='管理芯', **kw)), read_clock_error_event)
    if pre is None:
        pre = _event(ser)
    t0 = _clock(ser, quiet=True)                           # 触发时刻的下界(与记录时标比)
    r = inj(at, assigns, watch=watch, watch_vars=tuple(watch_vars), at_vars=at_vars,
            label="注入 g_MeterTime 年字节 −1(造倒退)", timeout=timeout,
            crit="①", falsify=_CE_FALSIFY["①"])
    post = _event(ser)
    recs, why = [], []

    # ---- ① 白盒: 注入点停到 + 判据断点(TaskRecord.c:1508)命中, 且停时 `str=TRUE` ----
    # ⚠ `inj`(`GD.inject_hit`)交回来的是 **judge 记录**, 它只有 `name/ok/detail/crit/obs/falsify/trig`
    #   —— **没有 `hit`** 那个键(`hit` 在 `record()` 里就被拿去定 `ok` 并折进 `detail` 了)。
    #   判"停到没有"只认 `ok` 三态: True 命中 / **None 没做成**(与"固件不判"分开) 。
    #   两次停靠的实录在 `at_hit`(注入点)/`watch_hit`(判据断点)——那两键由 `inject_hit` 专门补上。
    # ⚠ 断点在汇合点 `Recd_TimeError` 上 ⇒ 它会**同时**被"判故障"(str=TRUE)与"清故障"(str=FALSE)两类
    #   调用走到 —— 所以"停到了"本身还不够, 必须读 `str` 认形态。读不到/不是 TRUE ⇒ 记『没做成』,
    #   **不许**把一次清故障的停靠记成"判故障成立"(那是拿别人的一次执行当证据)。
    okw = (r or {}).get("ok")
    if okw is None:
        d = "注入点或判据断点没停到 ⇒ 这一次**没做成**(不是固件不判): %s" % ((r or {}).get("detail") or "无详情")
        recs.append(rec("断[:1508] 固件判定为时钟故障(Recd_TimeError str=TRUE)", None, d, crit="①",
                        obs=judge.DEBUG, falsify=_CE_FALSIFY["①"], trig=judge.TRIG_INJECT))
        why.append(d)
        return recs, why, None
    _ah, _wh = (r or {}).get("at_hit"), (r or {}).get("watch_hit")
    _rv = (r or {}).get("vars") or {}
    _sv = str(_rv.get("str") or "").strip().upper()
    d = ("注入点停在 %s; 判据断点停在 %s; 注入账 %s; 停时 str=%s sour=%s"
         "(年字节被改小 ⇒ Comp_Data(Buff2,PTime,6)<0 ⇒ 该进判定支)"
         % (_ah.where() if _ah else "未命中", _wh.where() if _wh else "未命中",
            (r or {}).get("injects"), _sv or "读不到", _rv.get("sour")))
    if not _sv:
        _okw, _note = None, " —— 停时 `str` 读不到 ⇒ 是『判故障』还是『清故障』证不了(记『没做成』)"
    elif _sv != "TRUE":
        _okw, _note = None, (" —— `str=%s` 不是 TRUE ⇒ 那一次是**清故障**那一类调用, 不是判故障"
                             "(记『没做成』)" % _sv)
    else:
        _okw, _note = True, ""
    recs.append(rec("断[:1508] 固件判定为时钟故障(Recd_TimeError str=TRUE)", _okw, d + _note,
                    crit="①", obs=judge.DEBUG, falsify=_CE_FALSIFY["①"], trig=judge.TRIG_INJECT))
    why.append(d + _note)

    # ---- ① 黑盒: 事件 0x2E 新增一条(用现成的 event_advanced —— 它认"库刚被清过"这种情形) ----
    # ⚠ 没新增**分两种**, 别一律判 FAIL(2026-09-16 实跑定死): 基线里那条若**未闭合**, 固件自己的判定
    #   (`TaskRecord.c:1508-1526`) 本就不放行 ⇒ 这一次**观测不到**写库, 是台面属性, 记 `ok=None`。
    #   基线里没有未闭合记录而仍没新增, 才是"固件判了却没写库", 那才报代码侧。
    ok_new, d = event_advanced(post.get("occur"), pre.get("occur"), t0)
    _po = ((pre.get("occur") or {}).get("ts") or "").strip()
    _pe = ((pre.get("end") or {}).get("ts") or "").strip()
    if ok_new is None:
        # 一个字节都没读到 ⇒ 没做成。**不许**掉进最下面那支"判定是开的**却**没写库"——那句话
        # 的前提是"基线读到了、判定的状态知道", 而这里连基线都没读到。
        recs.append(rec("事件 0x2E 新增一条(读回)", None, d, crit="①",
                        falsify=_CE_FALSIFY["①"], trig=judge.TRIG_INJECT))
    elif ok_new:
        recs.append(rec("事件 0x2E 新增一条(读回)", True, d, crit="①",
                        falsify=_CE_FALSIFY["①"], trig=judge.TRIG_INJECT))
    elif _po and ce_blank(_pe):
        d += (" —— 但基线里最近一条是**未闭合**的(发生时间 %s / 结束时间 %r)⇒ `TaskRecord.c:1508-1526` "
              "的判定(`str=TRUE` 且已有未闭合记录 ⇒ 直接返 FALSE)本就不放行 ⇒ 这一次**观测不到**写库, "
              "记『没做成』(**不是固件不判故障**; 要观测须先让判据② 把这条尾巴补上)"
              % (_po, _pe or "(空)"))
        recs.append(rec("事件 0x2E 新增一条(读回)", None, d, crit="①",
                        falsify=_CE_FALSIFY["①"], trig=judge.TRIG_INJECT))
    else:
        d += " —— 基线里没有未闭合记录(判定是开的)⇒ 固件判了故障却没写库, 报代码侧"
        recs.append(rec("事件 0x2E 新增一条(读回)", False, d, crit="①",
                        falsify=_CE_FALSIFY["①"], trig=judge.TRIG_INJECT))
    why.append(d)

    # ---- ③ 发生侧: 记录的**发生时间**应落在 [触发前, 触发后 + 容差] ----
    # ⚠ **先认「到底有没有新增」**(2026-09-16 第二轮实跑定死, 首轮那个假 FAIL 就是这里): 判定挡着时
    #   固件一个字都没写, 此时 `post` 里那条仍是**旧记录** —— 拿它的时间戳去比注入窗口, 会判出
    #   一条**假 FAIL**(实跑里旧记录 `2026-09-11 17:47:45` 落在窗口外, 于是记了"时标取自别处,
    #   报代码侧"), 那不是"固件把时标取错了", 是**这一次没有可比的时标**。与 ① 的写库半边同源
    #   (同一道判定 `TaskRecord.c:1508-1526`), 故同样记『没做成』, **不许**判 False。
    ts = ((post.get("occur") or {}).get("ts") or "").strip()[:19]
    lo, hi = clock_add(t0, -CE_TOL), clock_add(t0, CE_TOL)
    if ok_new is None:
        d = ("这一次**根本没读到记录**(与上一条同因)⇒ 没有可比的时标 —— "
             "记『没做成』(**不是固件把时标取错了**)")
        recs.append(rec("时标 发生时间 ≈ 触发时刻", None, d, crit="③", falsify=_CE_FALSIFY["③"],
                        trig=judge.TRIG_INJECT))
    elif not ok_new:
        d = ("这一次**没有新记录**(与上一条同因)⇒ 最近一条 %r 是**旧的**, 没有可比的时标 —— "
             "记『没做成』(**不是固件把时标取错了**)" % (ts,))
        recs.append(rec("时标 发生时间 ≈ 触发时刻", None, d, crit="③", falsify=_CE_FALSIFY["③"],
                        trig=judge.TRIG_INJECT))
    elif lo is None or hi is None:
        # 触发前后的表钟没读回 ⇒ 摆不出窗口。**不许拿本机时钟顶**(那会把一个与表无关的时刻
        # 当成判据基准 —— 2-1 判据③ 实测踩过这个坑, 见 `clock_add` 的 ⚠)。
        d = "触发时刻读不回(t0=%r)⇒ 摆不出比对窗口, ③ 发生侧未证" % (t0,)
        recs.append(rec("时标 发生时间 ≈ 触发时刻", None, d, crit="③", falsify=_CE_FALSIFY["③"],
                        trig=judge.TRIG_INJECT))
    elif clock_dt(ts) is None:
        d = "故障记录的发生时间读不回(ts=%r)⇒ ③ 发生侧未证" % ts
        recs.append(rec("时标 发生时间 ≈ 触发时刻", None, d, crit="③", falsify=_CE_FALSIFY["③"],
                        trig=judge.TRIG_INJECT))
    elif lo <= ts <= hi:
        d = "发生时间 %s ∈ [%s, %s](触发时刻 %s)" % (ts, lo, hi, t0)
        recs.append(rec("时标 发生时间 ≈ 触发时刻", True, d, crit="③", falsify=_CE_FALSIFY["③"],
                        trig=judge.TRIG_INJECT))
    else:
        d = "发生时间 %s 不在 [%s, %s] 内(触发时刻 %s)—— 时标取自别处, 报代码侧" % (ts, lo, hi, t0)
        recs.append(rec("时标 发生时间 ≈ 触发时刻", False, d, crit="③", falsify=_CE_FALSIFY["③"],
                        trig=judge.TRIG_INJECT))
    why.append(d)
    return recs, why, True




def clock_error_clear_path_evidence(sres, accepted):
    """5-8 判据②(白盒段) —— 停在 `DLT645App.c:734 Recd_TimeError(FALSE,0)` = "清故障"那条指令真的执行了。

    与黑盒那条(回读结束时间)认领**同一个 ②**: 一条说"库里补上了", 一条说"补库那句真跑过"。
    黑盒是结论、白盒是路径 —— 两条都成 ② 才算硬证。

    `accepted=False`(校时被判定拒)时 `:734` **本就不该命中** ⇒ 记旁证(crit=None): 它是旁证不是判据,
    免得"没命中"在账本里被当成"固件不清故障"。
    ⚠ 旁证**也要把 `:734` 到底停没停印出来**(2026-09-16 定): 被判定拒时"没命中"是**预期且一致**的,
      而"命中了却没起作用"是**矛盾**——两种情形都必须看得出是哪一种, 不许因为"反正不认领判据"
      就把这条事实扔掉(库拿到 `sres` 却不报, 等于白停一次)。
    """
    _w = "校时被受理却没走到 :734 ⇒ :734 那句没执行(或断点没挂上/残留断点搅局)⇒ 未证"
    if sres is None:
        return rec("断[:734] Recd_TimeError 执行(清故障)", None,
                   "没有调试会话(或用户指定只做黑盒)⇒ 断点观测这一次没做成", crit="②",
                   obs=judge.DEBUG, falsify=_CE_FALSIFY["②"])
    if not accepted:
        _h = sres.get("hit")
        if _h:
            _f = ("**停靠实录: :734 命中了** %s(停时 setTime/is698/mode = %s)—— 这与『校时被判定拒』"
                  "**矛盾**: 判定拒了就本走不到这一句。要么这一帧其实被受理了(那黑盒那边看错了表钟), "
                  "要么停的不是这一处(残留断点/停错地方) —— 两种都要先查清再谈固件"
                  % (_h.where(), sres.get("vars") or {}))
        else:
            _f = ("停靠实录: :734 **未命中** —— 与『校时被判定拒』一致(判定拒了本就走不到这一句); %s"
                  % (sres.get("detail") or ""))
        return rec("断[:734] Recd_TimeError 执行(清故障)", None,
                   "校时被判定拒 ⇒ 这一帧根本没走到 :734, 谈不上固件清没清(旁证, 不认领判据)。%s" % _f,
                   crit=None, obs=judge.DEBUG)
    if sres.get("ok") is None:
        return rec("断[:734] Recd_TimeError 执行(清故障)", None, _w, crit="②",
                   obs=judge.DEBUG, falsify=_CE_FALSIFY["②"])
    return rec("断[:734] Recd_TimeError 执行(清故障)", True,
               "停在 %s; 停时 setTime/is698/mode = %s"
               % ((sres.get("hit").where() if sres.get("hit") else "?"), sres.get("vars") or {}),
               crit="②", obs=judge.DEBUG, falsify=_CE_FALSIFY["②"])




def calitime_bc645_evidence(ser, delta=CE_CALI_DELTA, pre=None, wait=3.0, quiet=False, rd=None,
                            trig=None, bp=None, bp_vars=()):
    """5-8 判据② + ③(结束侧) —— 645 广播校时成功后, 固件应给故障记录**补上结束时间**。

    返回 `(recs, why, scope)`; `scope=None` = 半中途中止(没做成)。

    判定(`DLT645App.c CMD_CaliTime` mode=0, 2026-09-16 逐行核过):
      |Δ|∈[limit0,limit1] = [60,300]s(:624/:628, `TAB_CaliTPara` — `Config/MengXi/UserCfg.c:581`) /
      同自然日(:634 `Comp_Data(setTime[EM_Day], curTime[EM_Day], 3)`) / 不跨结算日(:639-653) /
      不跨年计(**仅 `TAB_MeterSty.style==TP_Local`**, :655-700) /
      **当日不重复校时**(:713 读 `ID_LastChTime`; 成功才在 :729 写当天)⇒ **当天只能成功一次**。
    被任何一道判定拒 ⇒ 记 `ok=None`『未做成』(**不判 FAIL**): 那一帧根本没走到 :734, 谈不上固件清没清。

    ⚠ **`|Δ|` 那道窗口拒不了 ±120s**(2026-09-16 核 `Platform/DateTime.c:226-240`): `Diff_Secs` 两支
      都返回大减小、返回类型是 `INT32U` —— **方向被丢掉**, 送 +120 与送 −120 得到的都是 `120`。
      故本项 delta=120 必然过这道窗口; 真正会拒它的只有 `:713` 与 `:720`(见下)。
    ⚠ **`:607-611` 那个"试校时"旁路在本台永不生效**: `TAB_CaliNum = {0}`(`Config/MengXi/UserCfg.c:580`)
      ⇒ `s_CaliNum < TAB_CaliNum[0]` 恒假 ⇒ 严格判定链每次都要走。
    ⚠ **`:720 Recd_CaliTimeBC` 写的是另一条记录**(`ID_CaliTimeBC` = 698 事件 **0x3C「广播校时」**,
      `DLT698App.c:3013` OAD `303C0B64`, 列定义 `TAB_CaliTimeBC:2765` 与时钟故障事件前十列逐条相同)。
      2026-09-16 实读 第 1 到第 5 个单元 **全是空单元**(固件"该单元没有值"的形态 = 数据段只有 `01 00 00 00`;
      对照: 5-3 掉电事件 最新一条 有值、倒数第 2 条/3 就是这个形状)⇒ **本台广播校时一次都没走通过 `:720`**。
      这是复核清除段被拒时的第一条线索。

    `rd` = 读回回调二元组 `(读表钟, 读事件)`; 缺省即真函数(给只想验判定逻辑的调用方留的口子, 同注入段)。
    `trig`/`bp`/`bp_vars` = 白盒段: 给出时**发帧那一步经 `trig` 下断点**(`bp` = `(文件,行号)`),
      于是同一次发帧既驱动了固件、又停在了清除口上。不给就是纯黑盒(那条记录记『没做成』)。
    """
    bad = _CE_FALSIFY["②"]
    _clock, _event = rd or (lambda serial, **kw: app_ops.decoded(app_clocks.read_clock(Meter.attach(serial), chip='管理芯', **kw)), read_clock_error_event)
    if pre is None:
        pre = _event(ser)
    t0 = _clock(ser, quiet=True)
    tgt = clock_add(t0, delta)          # 目标 = 当前 + delta(**基准读不出就返 None, 不拿本机钟顶**)
    if tgt is None:
        d = "校时前读不回表钟(%r)⇒ 摆不出目标时刻, 清除这一半不做" % (t0,)
        return [rec("645 广播校时受理(回读表钟)", None, d, crit="②", falsify=bad)], [d], None
    sres = None
    if trig is not None and bp is not None:
        sres = trig(bp, send, "645.time.broadcast_sync", timeout=CE_BP_WAIT, wait=wait,
                    _json=True, ser_shared=ser, param=tgt, _vars=tuple(bp_vars), _drop=True)
    else:
        send("645.time.broadcast_sync", wait=wait, _json=True, ser_shared=ser, param=tgt)
    t1 = _clock(ser, quiet=True)
    post = _event(ser)
    recs, why = [], []
    dlt = _ce_secs(t0, t1)
    if dlt is None or abs(dlt - delta) > CE_TOL:
        d = ("校时后表钟 %s → %s, 未按预期 +%ds ⇒ 这一帧**没被受理**。"
             "逐行核过(2026-09-16)⇒ `:734` 之前只剩两道 `return ER_OTHER`: "
             "**当日不重复校时**(`:713` 读 `ID_LastChTime`, 成功才在 `:729` 写当天)与 "
             "**广播校时记录写不进**(`:720 Recd_CaliTimeBC` 里的 `Write_RecdData`)——"
             "本台实测该记录块 第 1 到第 5 个单元 **全是空单元**, 本条线索指向后者。"
             "⚠ **不是 |Δ| 那道窗口**: `Diff_Secs` 取的是**绝对值**、方向被丢掉, 本帧 |Δ|=%d "
             "正落在 [60,300] 内(见 `Platform/DateTime.c:226-240`)。"
             "没走到 :734 ⇒ 谈不上固件清没清, 记『没做成』" % (t0, t1, delta, abs(delta)))
        recs.append(rec("645 广播校时受理(回读表钟)", None, d, crit="②", falsify=bad))
        why.append(d)
        recs.append(clock_error_clear_path_evidence(sres, False))
        return recs, why, None
    d = "表钟 %s → %s(目标 %s, 实走 %s 秒)" % (t0, t1, tgt, dlt)
    recs.append(rec("645 广播校时受理(回读表钟)", True, d, crit="②", falsify=bad))
    why.append(d)
    recs.append(clock_error_clear_path_evidence(sres, True))
    why.append(recs[-1]["detail"])

    # ---- ② 结束时间被补上(⚠ 不是看条数 —— 见本节头) ----
    e0 = ((pre.get("end") or {}).get("ts") or "").strip()[:19]
    e1 = ((post.get("end") or {}).get("ts") or "").strip()[:19]
    if clock_dt(e1) is None and not ce_blank(e1):
        d = "结束时间列读不回(e1=%r, 原始 RX 见上)⇒ 未证" % e1
        recs.append(rec("清除: 结束时间被补上", None, d, crit="②", falsify=bad))
    elif ce_blank(e1):
        d = ("校时被受理了, 但最近一条的结束时间仍是 %r(未补)⇒ `:734 Recd_TimeError(FALSE,0)` "
             "没执行或没落库, 报代码侧" % (e1 or "(空)",))
        recs.append(rec("清除: 结束时间被补上", False, d, crit="②", falsify=bad))
    else:
        d = "结束时间 %s → %s" % (e0 or "(空)", e1)
        recs.append(rec("清除: 结束时间被补上", True, d, crit="②", falsify=bad))
    why.append(d)

    # ---- ③ 结束侧: 结束时间 ≈ 校时时刻 ----
    gap = _ce_secs(t1, e1)
    if clock_dt(e1) is None:
        d = "结束时间 %r 不成形 ⇒ ③ 结束侧未证" % (e1,)
        recs.append(rec("时标 结束时间 ≈ 校时时刻", None, d, crit="③", falsify=_CE_FALSIFY["③"]))
    elif gap is not None and abs(gap) <= CE_TOL:
        d = "结束时间 %s ≈ 校时后表钟 %s(差 %s 秒)" % (e1, t1, gap)
        recs.append(rec("时标 结束时间 ≈ 校时时刻", True, d, crit="③", falsify=_CE_FALSIFY["③"]))
    else:
        d = "结束时间 %s 与校时后表钟 %s 差 %s 秒(容差 %ds)—— 时标取自别处, 报代码侧" % (e1, t1, gap, CE_TOL)
        recs.append(rec("时标 结束时间 ≈ 校时时刻", False, d, crit="③", falsify=_CE_FALSIFY["③"]))
    why.append(d)
    return recs, why, True
