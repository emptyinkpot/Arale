from common.gdbvalue import gdb_bytes
from common.snapdiff import snap_diff
from application import operations as app_ops, meter as app_clocks

import application.services_debug.billfrez as _defs_billfrez
import application.services_debug.frez_common as _defs_frez_common
from meterlib.p698 import dar_reason

from application.meter import Meter
import datetime
import time
from common import runlog
from application import execution
from application.services_debug import watch
from application.services_debug import commands
from project import CURRENT
from swdbg import breakpoint
from swdbg import gdbinit
from swdbg.probe import Probe
import application.services_debug.billfrez
import application.services_debug.frez_common
import application.freezes
import application.services_debug.frez_obj
import application.services_debug.frez_year

# ---- 子项参数(纯数据; 要改的在这里改) ----
SUB_SETTLE = 0x05        # 结算冻结(子类 0x05, OAD 50 05 02 00)
WRITE_SLEEP = 1.5        # 0x14 写后等 EEPROM 回落再读回
TIMEOUT_CROSS = 150      # 第一步等自然跨次日00:00 最长秒数
CATCHUP_MONTHS = 13      # 第四步: 拨钟一次往前跨这么多个月(> 12 条上限)
CATCHUP_HIT = 30.0       # 第四步拨钟那一趟等第一次停住的最长秒数
CATCHUP_STEP = 3.0       # 第 2..12 次停住: 循环里两写之间只有几条指令, 短窗口就够
CLOCK_SKEW = 3           # 收尾回拨: 目标 = 本机墙钟 + 这么多秒(要严格晚于"现在")
POWER_CROSS_LEAD = 90    # 真实停电测试: 结算日前预留秒数, 给人工断电操作留窗口
POWER_ON_WAIT = 8        # 上电后等待启动/补冻完成
POWER_OFF_TIMEOUT = 180  # 断电/上电各自的轮询上限(秒)
POWER_MIN_OFF = 120      # 确认断电后**强制**保持断电的秒数(让表内 RTC 跨过结算日 0 点)

# 断点(纯数据) —— 全走**地图锚点**: 地址由 `gdbinit.build(ctx.g)` 建的整片地图查, 不抄行号。
# 字面量元组是 `(写法, 函数, 被调, 第几处)`。
# ⚠ B/C 要的是**这次调用的实参** `usekWh`(马上就写进 ID_MonthUsed) ⇒ `("prev", …)`:
#   实参的最后一次使用就是那条 `bl`, 它的 DWARF 位置恰在 `bl` 那一刻结束 ⇒ 只有 `bl` 之前那条读得到。

# 观察集: 地址/长度单一源 = 当前 .out 的符号表(swdbg.elf), 按名定址 AA80 直读。
VARS = list(CURRENT.WATCH_VARS)          # 表钟锁存副本 + 分钟冻结 FIFO 台账
STABLE_NAMES = list(CURRENT.STABLE_VARS)  # 结算绝不能碰的配置/状态变量(基线→终点快照)
CLOCK_NAMES = list(CURRENT.CLOCK_VARS)   # 时钟派生量: 只观测, 不参与"没野写"的佐证集

OBJ_ROW = 4        # 结算日冻结用的对象表行号(TAB_FrezObj 第 4 行)
DAY_LO = 1         # 第二步: 结算日范围下界(规范: 每月 1 日至 28 日内的整点)
DAY_HI = 28        # 第二步: 范围上界
DAY_BAD = 29       # 第二步: 界外值 —— 必须被拒

def _stop_unproven(ctx, why):
    """当前步骤采不下去: 出声 → 停住; 后面的采集步与实测数据汇总都不再跑。"""
    ctx.J.note("4-6 结算段: 半途中止(这一次没做成) —— %s" % why)
    raise execution.Stop("%s ⇒ 本次采集就此为止" % why)


_DATA_KEYS = ("settlement", "boundary", "demand", "catchup", "poweroff")


def _D(ctx):
    d = getattr(ctx, "data", None)      # 采集层容器: 只放现场读到的原始值
    if d is None:
        d = ctx.data = {k: {} for k in _DATA_KEYS}
    return d


def _abort(D, ok, why):
    D["abort"] = (ok, why)      # 这一步没走完: 把"为什么停"连同当时读到的值留给汇总一起打出来


# ============================================================================
# 第一步 —— 结算数据
# ============================================================================
def step_settlement_data(ctx):
    """结算日发生时该转存什么、转存到哪、记录是否形成。

    对象表(转存什么) → 存储深度(装得下几条) → 自然跨结算点(结算日发生)
    → 断点读 usekWh(结算时刻取值) → 记录逐条存进 S。
    """
    ser = ctx.ser
    S = _D(ctx)["settlement"]
    ctx.state["d0"] = None       # 第1结算日现值 = 收尾段的恢复目标; 只有真读到才非 None
    ctx.state["dirty"] = False   # 是否"写过非 d0 的结算日值且尚未确认写回"

    # ---- 结算日(后续每一步都要用) ----
    ctx.enter_factory()                    # 发送 → 管理芯: 进厂内(0x14 写的前提)
    bd = commands.read_billday(ser)                # 发送 → 管理芯: 读第1结算日
    if not bd:
        _stop_unproven(ctx, "读第1结算日无应答(后续结算边界无从确定)")
    d0 = bd[1]
    ctx.state["d0"] = d0
    S["billday_before"] = bd

    # ---- 对象表: 结算日冻结到底是哪些对象(探针读 FLASH 常量表; 不停核) ----
    # ⚠ 探针那一次读排在开会话**之前** —— 探针与 gdb 会话抢同一支 J-Link, 用完即关(`with Probe()`)。
    fb = so = None
    if not ctx.waived:
        try:
            with Probe() as pb:
                fb = pb.read_symbol('TAB_FrezObj', CURRENT.OUT_PATH)
                so = pb.read_symbol('TAB_SelObj', CURRENT.OUT_PATH)
        except Exception as exc:            # 探针开不起来 / 读不成 → 这一条记"没做成"
            runlog.emit('text', "   !! 探针不可用(%s) ⇒ 对象表这一次读不到" % exc, channel='B')
    rows_ob = application.services_debug.frez_obj.freobj_row(fb, so, OBJ_ROW)
    ok_ob, why_ob = application.services_debug.frez_obj.freobj_check(rows_ob, OBJ_ROW, tag=application.services_debug.frez_obj.FREZOBJ_ROW_TAG[OBJ_ROW])
    S["obj"] = (ok_ob, ("用户指定只做黑盒 ⇒ 这一条不做" if ctx.waived else why_ob))

    # ---- 存储深度: 装得下几条 ----
    store = application.services_debug.frez_common.frez_store_read(ser, _defs_frez_common.FREZ_STORE_BLOCK, [_defs_billfrez.BILLFREZ_INDEX],
                                     clamp=_defs_frez_common.FREZ_STORE_CLAMP, tag="结算存储信息")
    ok_dp, why_dp = application.services_debug.frez_common.frez_store_depth_evidence(
        store, _defs_billfrez.BILLFREZ_INDEX, want_depth=_defs_billfrez.BILLFREZ_DEPTH, tag="4-6 结算冻结")
    S["depth"] = (ok_dp, "%s; 本项补冻上限 = TAB_FrezAdd[EM_BillFrezM] = %d(UserCfg.c:196)"
                  % (why_dp, _defs_billfrez.BILLFREZ_ADD))

    # ---- 基线与会话 ----
    stable = watch.named_blocks(*STABLE_NAMES)   # 符号名→(绝对地址,size): 库经 .out 解析, 脚本不摸地址
    watch.watch_vars(ser, CLOCK_NAMES, "时钟派生量基线")
    S["base_seq"] = (commands.read_freeze_row(ser, SUB_SETTLE, 1) or {}).get("seq")
    watch.watch_vars(ser, VARS, "改前基线")
    pre_stable = watch.aa80_ram_snapshots(ser, stable, "稳定态基线")

    ctx.session()
    if ctx.g is not None:
        # 整片 .out 解一次(要停核遍历, 内部按块喂狗, 收尾放行) —— 之后断点只查这张图。
        gdbinit.build(ctx.g)

    # ---- 自然跨结算点 ----
    ct = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯'))                          # 发送 → 管理芯: 读表钟(定目标)
    tgt, cross_day = commands.next_billday_eve(ct, d0) if ct else (None, None)
    S["clock_before"], S["clock_target"], S["cross_day"] = ct, tgt, cross_day
    if not tgt:
        _stop_unproven(ctx, "表钟读不出 ⇒ 自然跨结算点这一趟做不成")

    bpB = ctx.bp(("prev", "Check_BillFrezM", "Write_ParaData", 1))                                       # 地图锚点 → TaskFreeze.c:823
    runlog.keep_breakpoint(breakpoint.fire_hit(ctx.g, bpB, application.services_debug.billfrez.settle_across_master, ser, tgt,
                          timeout=TIMEOUT_CROSS, billday=d0, vars=("usekWh",), join=20.0,
                          drop=True, crit=None,
                          label="结算日前夜自然跨结算点(应经 Check_BillFrezM)",
                          falsify="结算支没被执行 ⇒ 不会停在 :823(串口只能证『记录多了条』)"))
    #  发送 → 计量芯: 698 Set 40000200 拨主钟到结算日前夜 → 等自然跨0点 → 读结算冻结判0点时标
    #  断[B] 应停在 Check_BillFrezM:823(结算取数落库那行, **只在真走结算支时才到**),
    #  读 usekWh(即将写进 ID_MonthUsed 的月用电量转存值) —— 结算时刻取值, 串口拿不到
    rA = commands.read_freeze_row(ser, SUB_SETTLE, 1)   # 发送 → 管理芯: 读跨点后最新1条
    S["cross_rows"] = rA
    _ev = application.services_debug.billfrez.bill_freeze_evidence(rA, base_seq=S["base_seq"], want_ts_day=cross_day,
                                                    tag="跨 %s 0 点后" % cross_day)
    S["cross_ev"] = (_ev.get("ok"), _ev.get("detail"))
    S["snapshot_natural"] = commands.check_freeze_snapshot(ser, tag="自然跨点后", subclass=SUB_SETTLE)
    watch.watch_vars(ser, VARS, "跨点后当刻")

    watch.watch_vars(ser, CLOCK_NAMES, "时钟派生量终点")
    post_stable = watch.aa80_ram_snapshots(ser, stable, "稳定态终点")
    # **佐证, 不是检查**: 逐块打印谁变了, 交给人/日志判。全块"无变化"是佐证, 不能反过来当判过。
    snap_diff(pre_stable, post_stable, stable)


# ============================================================================
# 第二步 —— 结算边界
# ============================================================================
def step_settlement_boundary(ctx):
    """什么时间允许转存(1..28) + 改结算日是否也触发一次。"""
    ser = ctx.ser
    B = _D(ctx)["boundary"]
    d0 = ctx.state["d0"]

    # ---- 结算日范围: 1 号 / 28 号被收下, 29 号被拒 ----
    # ⚠ 三次写完必须**回到 d0** 才交给改日那一段 —— 改日靠"值真变了"才走 Chg_BillDayM,
    #   若停在 28 而 alt 恰好也是 28, 那一次写会被静默跳过, 「改日」会跟着假红。
    ctx.state["dirty"] = True          # 先记脏: 这以后到写回 d0 之前挂掉, 收尾段兜得回来
    cur6 = d0                          # 表上现值; 只有"写进去且与它不同"才算值真变了
    pre6 = commands.read_freeze_row(ser, SUB_SETTLE, 1)      # 发送 → 管理芯: 写前最新1条(基线序号)
    days = []
    for day, want in ((DAY_LO, True), (DAY_HI, True), (DAY_BAD, False)):
        ev = commands.billday_range_evidence(ser, day, want=want, tag="结算日范围")
        time.sleep(WRITE_SLEEP)                              # 等 EEPROM 回落再读记录
        post6 = commands.read_freeze_row(ser, SUB_SETTLE, 1)  # 发送 → 管理芯: 写后最新1条
        days.append({"day": day, "want": want, "ok": ev[0], "detail": ev[1], "cur_before": cur6,
                     "seq_before": (pre6 or {}).get("seq"), "seq_after": (post6 or {}).get("seq")})
        if ev[0] is not None and ((ev[0] is True) if want else (ev[0] is False)):
            cur6 = day                                           # 这次写被收下 ⇒ 现值跟着改
        pre6 = post6                     # 下一轮"写前"= 这一轮"写后"
    B["days"] = days
    if any(d["ok"] is None for d in days):
        _stop_unproven(ctx, "写 1/28/29 号那次读回没做成(无应答) ⇒ 范围三写无从对照")
    # 把结算日留在 28 号 ⇒ 写回 d0 并回读命中才撤脏标记(没命中就留给收尾段兜)。
    commands.write_billday(ser, d0)
    time.sleep(WRITE_SLEEP)
    rb6 = commands.read_billday(ser)
    B["writeback_d0"] = {"want": d0, "read": rb6}
    if rb6 and rb6[1] == d0:
        ctx.state["dirty"] = False
    else:
        runlog.emit('text', "   !! 结算日收尾写回 d0=%d 未命中(实为 %s), 留给收尾段兜底" % (d0, rb6), channel='B')

    # ⚠ 基线必须**在这一刻**重取: 上面 1 号/28 号两次被收下的写已经各落了一条记录,
    #   沿用第一步的序号会让下面「每改一次恰 +1」当场假红。
    B["base_seq_after_range"] = (commands.read_freeze_row(ser, SUB_SETTLE, 1) or {}).get("seq")

    # ---- 改结算日 → 应经 Chg_BillDayM 并各恰 +1 条 ----
    # ⚠ alt 必须落在 **1..28** —— 645 写结算日有硬门槛(DLT645App.c:2227):
    #   只收 `时<=23 && 日1..28`; 且**值真变了**(:2234)才走 Chg_BillDayM(:2246, 仅 DI0==1)。
    alt = next(x for x in (d0 + 1, d0 - 1, 1, 2) if 1 <= x <= 28 and x != d0)
    B["alt"] = alt
    ctx.state["dirty"] = True          # **先记脏再发帧**: 万一途中挂了, 收尾段照样兜得回来
    bpC = ctx.bp(("prev", "Chg_BillDayM",   "Write_ParaData", 1))                 # 地图锚点 → TaskFreeze.c:851
    runlog.keep_breakpoint(breakpoint.fire_hit(ctx.g, bpC, commands.write_billday, ser, alt, vars=("usekWh",), crit=None,
                          label="改结算日到 %d 号(应经 Chg_BillDayM)" % alt,
                          falsify="改结算日不经 Chg_BillDayM ⇒ 不会停在 :851"))
    #  发送 → 管理芯: 写第1结算日=每月 alt 号(应恰+1条)
    time.sleep(WRITE_SLEEP)                  # 等 EEPROM 回落
    r1 = commands.read_freeze_row(ser, SUB_SETTLE, 1)   # 发送 → 管理芯: 读结算冻结最新1条
    commands.read_freeze_row(ser, SUB_SETTLE, 2)   # 发送 → 管理芯: 读倒数第2条(应=旧顶, 供人工核)
    _ev1 = application.services_debug.billfrez.bill_freeze_evidence(r1, base_seq=B["base_seq_after_range"],
                                                     tag="改到 %d 号后" % alt)
    B["alt_after"] = {"tag": "改到 %d 号后" % alt, "row": r1,
                      "ev": (_ev1.get("ok"), _ev1.get("detail")),
                      "snapshot": commands.check_freeze_snapshot(
                          ser, tag="改到 %d 后" % alt, subclass=SUB_SETTLE)}
    watch.watch_vars(ser, VARS, "改到 %d 当刻" % alt)
    base_seq = (r1 or {}).get("seq")         # 下一次的基线 = 这一次的新顶

    runlog.keep_breakpoint(breakpoint.fire_hit(ctx.g, bpC, commands.write_billday, ser, d0, vars=("usekWh",), drop=True,
                          crit=None, label="改结算日写回 %d 号(应经 Chg_BillDayM)" % d0,
                          falsify="改结算日不经 Chg_BillDayM ⇒ 不会停在 :851"))
    #  发送 → 管理芯: 写回每月 d0 号(恢复, 应再+1条); _drop: 趁停住撤该断点
    time.sleep(WRITE_SLEEP)                  # 等 EEPROM 回落
    r2 = commands.read_freeze_row(ser, SUB_SETTLE, 1)   # 发送 → 管理芯: 读结算冻结最新1条(序号应再+1)
    commands.read_freeze_row(ser, SUB_SETTLE, 2)   # 发送 → 管理芯: 读倒数第2条(应=旧顶, 供人工核)
    _ev2 = application.services_debug.billfrez.bill_freeze_evidence(r2, base_seq=base_seq, tag="写回 %d 号后" % d0)
    B["back_after"] = {"tag": "写回 %d 号后" % d0, "row": r2,
                       "ev": (_ev2.get("ok"), _ev2.get("detail")),
                       "snapshot": commands.check_freeze_snapshot(
                           ser, tag="写回 %d 后" % d0, subclass=SUB_SETTLE)}
    watch.watch_vars(ser, VARS, "写回 %d 当刻" % d0)
    # 回读命中才撤脏标记 —— 写回那次打了不等于真的生效, 没命中就留给收尾段兜。
    rb = commands.read_billday(ser)
    B["readback"] = rb
    if rb and rb[1] == d0:
        ctx.state["dirty"] = False
    else:
        runlog.emit('text', "   !! 结算日回读 != d0=%d (实为 %s), 留给收尾段兜底" % (d0, rb), channel='B')


# ============================================================================
# 第三步 —— 最大需量
# ============================================================================
def step_demand(ctx):
    """验证规范第 3 条: 月最大需量。

    这里**不把"没有需量载体"记成未证**。按源码核查, 当前固件缺的是实现本身:

      · `g_MaxDemand[]` 只有清零写入, 没找到实际最大需量生成/更新的写入
      · `g_MaxDmdTmr[][]` 也只有清零
      · `Chk_DmdOver` 只有声明, 没有定义/调用
      · `Clear_DayFreCurDmd` 只有声明, 没有定义/调用
      · `TAB_FrezObj` / `TAB_SelObj` 的结算冻结对象里没有需量 OAD
      · 698 结算冻结记录没有需量列
      · 现有 0xFF → D_NULL 通路没有对应的结算需量对象可以命中

    本台现场量不到需量: 没有可观测的载体, 也没有可采的记录列, 所以只登记"采不到"的理由;
    上面这批源码核查**不是现场实测数据**, 单独进 `source_audit`。
    """
    D = _D(ctx)["demand"]
    D["field_exists"] = False
    D["reason"] = "698 结算冻结记录没有需量列, TAB_FrezObj/TAB_SelObj 的结算冻结对象里没有需量 OAD"
    D["source_audit"] = [
        "g_MaxDemand[] 只有清零写入, 没有实际最大需量生成/更新的写入",
        "g_MaxDmdTmr[][] 也只有清零",
        "Chk_DmdOver 只有声明, 没有定义/调用",
        "Clear_DayFreCurDmd 只有声明, 没有定义/调用",
        "TAB_FrezObj / TAB_SelObj 的结算冻结对象里没有需量 OAD",
        "698 结算冻结记录没有需量列",
        "现有 0xFF → D_NULL 通路没有对应的结算需量对象可以命中",
    ]


# ============================================================================
# 第四步 —— 停电补全
# ============================================================================
def step_poweroff_catchup(ctx):
    """错过结算时刻后能不能补回来。

    当前做的是**前半段: 历史补全能力/容量** —— 拨钟往前跨 CATCHUP_MONTHS 个月, 回读是不是填满
    12 格、时标是不是往回排的连续结算日 0 点。两项全走 698 黑盒读回, 不依赖调试会话。

    探针侧那趟补冻写点(连停几次 / 每次 frezNum / i 走到几)只作**日志留痕** ——
    断电重启后 SWD 不保证还在, 拿它当前置条件会把上面那两条黑盒读数一起废掉。
    """
    ser = ctx.ser
    C = _D(ctx)["catchup"]
    d0 = ctx.state["d0"]

    ct7 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯'))                                  # 发送 → 管理芯: 读表钟(算目标)
    C["clock_before"] = ct7
    tgt7 = commands.clock_add_months(ct7, CATCHUP_MONTHS, d0)
    C["clock_target"] = tgt7
    if tgt7 is None:
        _abort(C, None, "表钟读不出来(%r) ⇒ 拨钟目标算不出, 这一趟没做成" % ct7)
        return

    runlog.emit('text', "\n[拨钟] 历史补全: 往前跨 %d 个月 —— 表钟=%s → 目标=%s(日取结算日 %d 号, 时刻 12:00:00)"
          % (CATCHUP_MONTHS, ct7, tgt7, d0), channel='B')
    hits = []
    if ctx.g is None:
        # 台面没接探针: 白盒那半不做, 但**这一帧照发** —— 黑盒那两条(条数/时标)全靠它
        app_ops.dar_value(app_clocks.set_clock(Meter.attach(ser), tgt7, chip='计量芯', timeout=3.0))
    else:
        bpD = ctx.bp(("prev", "Check_BillFrezM", "Write_FrezData", 1))              # 地图锚点 → TaskFreeze.c:748 那条 Write_FrezData 之前
        ctx.g.ensure_running()          # ⚠ 下断点把核叫停了 —— 不放行这条拨钟帧表根本不处理
        r0 = breakpoint.fire_hit(ctx.g, bpD, lambda target, **kw: app_ops.dar_value(app_clocks.set_clock(Meter.attach(ser), target, **kw)), tgt7,
                                 chip="计量芯", timeout=CATCHUP_HIT, vars=("frezNum", "i", "buff", "over"), drop=False,
                                 label="补冻写点第 1/%d 次" % _defs_billfrez.BILLFREZ_ADD,
                                 falsify="拨钟那趟没走结算支 ⇒ 至多 %.0fs 内停不到 %s"
                                         % (CATCHUP_HIT, breakpoint.text(("prev", "Check_BillFrezM", "Write_FrezData", 1))), crit=None)
        if (r0 or {}).get("ok") is True:
            hits.append(r0)
        for k in range(1, _defs_billfrez.BILLFREZ_ADD):
            if len(hits) < k:
                break                   # 上一停就没停到 ⇒ 后面不必再等
            rk = breakpoint.wait_at(ctx.g, bpD, CATCHUP_STEP, fields={'frezNum': ('frezNum', 'int'), 'i': ('i', 'int'), 'buff': ('buff', 'bytes'), 'over': ('over', 'int')}, drop=k == _defs_billfrez.BILLFREZ_ADD - 1, label="补冻写点第 %d/%d 次" % (k + 1, _defs_billfrez.BILLFREZ_ADD), falsify="补 %d 条的中途停了(写库失败提前 return / 条数截错)"
                                             % _defs_billfrez.BILLFREZ_ADD, crit=None)
            if (rk or {}).get("ok") is not True:
                break
            hits.append(rk)
        if len(hits) < _defs_billfrez.BILLFREZ_ADD:
            ctx.g.disarm(bpD)           # ⚠ 没停满 ⇒ 断点还在槽里, 它自己命中会把核撂停
    time.sleep(WRITE_SLEEP)             # 等这一趟的 12 条落完再读回

    # 写点观察(只留痕): 停几次 / 每次都读到 frezNum == 上限、i 依次 0..11
    # ⚠ 断电重启后 SWD 不保证在 ⇒ 这份数据可能压根取不到。
    vs7 = [((h or {}).get("vars") or {}) for h in hits]
    fn7 = [application.services_debug.frez_common.st_int(v.get("frezNum")) for v in vs7]
    ix7 = [application.services_debug.frez_common.st_int(v.get("i")) for v in vs7]
    b7 = gdb_bytes(vs7[0].get("buff")) if vs7 else []
    ts7 = application.freezes.frez_expect_ts(b7) or "读不到"
    runlog.emit('text', "   [观察] 补冻写点: 停 %d 次(要 %d 次); frezNum=%s(期望 %d); i=%s(期望 0..%d); "
          "第一次那刻 buff[:6]=%s(时标 %s)"
          % (len(hits), _defs_billfrez.BILLFREZ_ADD, fn7, _defs_billfrez.BILLFREZ_ADD, ix7,
             _defs_billfrez.BILLFREZ_ADD - 1,
             " ".join("%02X" % x for x in b7[:6]) if b7 else "读不到", ts7), channel='B')
    C["hits"] = hits

    # 黑盒读回: 12 条 + 第 13 格
    # ⚠ 归属只靠这两条**读回**本身: 12 条都在, 且顶格时标落在**这一趟拨到的目标月**。
    #   留一个已知缺口 —— 若这趟补冻压根没发生、而 EEPROM 里恰好躺着同一目标月的 12 条旧记录,
    #   这两条读回分不出。要看死归属得在拨钟前先记一次顶格序号, 拨完比对是否推进(纯 698, 待加)。
    C["rows"] = [commands.read_freeze_row(ser, SUB_SETTLE, p, empty_ok=True)
                 for p in range(1, _defs_billfrez.BILLFREZ_ADD + 1)]              # 发送 × 12
    C["over_row"] = commands.read_freeze_row(ser, SUB_SETTLE, _defs_billfrez.BILLFREZ_ADD + 1, empty_ok=True)


# ============================================================================
# 第四步-2 —— 真实停电跨结算点
# ============================================================================
def step_poweroff_real(ctx):
    """真实停电跨结算点 → 上电 → 启动补冻。

    **不能用软件复位代替真实掉电。**

      1. 确认结算日已恢复为 d0;
      2. 读停电前冻结记录最新序号 before_seq;
      3. 表钟拨到 d0 日 00:00 前约 POWER_CROSS_LEAD 秒;
      4. **人工切断被测表真实电源**;
      5. 断电跨过 d0 00:00;
      6. 人工重新上电;
      7. 等启动补冻完成;
      8. 读 before_seq **之后新增**的记录;
      9. 只检查本次新增记录是不是连续 12 个结算日。

    ⚠ 不拿断电前已有的记录冒充本次补冻; 不把 Reset_CPU()/软件复位当成停电。
    ⚠ 断电/上电由测试人员完成, 本函数负责验证结果。
    """
    ser = ctx.ser
    P = _D(ctx)["poweroff"]
    d0 = ctx.state["d0"]

    # ---- 结算日必须是原值 ----
    rb = commands.read_billday(ser)
    P["billday_before"] = rb
    if not rb or rb[1] != d0:
        _abort(P, False, "真实停电测试前结算日不是原始 d0=%d, 当前=%s ⇒ 不允许继续做停电补全" % (d0, rb))
        return

    # ---- 停电前冻结序号基线 ----
    before = commands.read_freeze_row(ser, SUB_SETTLE, 1, empty_ok=True)
    before_seq = (before or {}).get("seq")
    P["before_seq"] = before_seq
    if before_seq is None:
        _abort(P, None, "停电前最新冻结记录序号读不到 ⇒ 无法区分上电补冻的新增记录和原有记录")
        return

    # ---- 算"结算日前"目标时间 ----
    ct = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯'))
    P["clock_before"] = ct
    if not ct:
        _abort(P, None, "停电测试前表钟读不到 ⇒ 无法计算跨结算点目标时间")
        return
    eve = commands.next_billday_eve(ct, d0)
    target = eve[0] if eve else None
    if not target:
        _abort(P, None, "无法计算 d0=%d 的结算日前时间" % d0)
        return
    base = commands.clock_dt(target)
    if base is None:
        _abort(P, None, "结算日前目标时间无法解析: %r" % target)
        return
    power_target = (base - datetime.timedelta(seconds=POWER_CROSS_LEAD)).strftime("%Y-%m-%d %H:%M:%S")
    P["power_target"] = power_target

    runlog.emit('text', "\n" + "=" * 72, channel='B')
    runlog.emit('text', "真实停电补全测试", channel='B')
    runlog.emit('text', "  结算日       : 每月 %d 日" % d0, channel='B')
    runlog.emit('text', "  停电前目标钟 : %s" % power_target, channel='B')
    runlog.emit('text', "  停电前序号   : %s" % before_seq, channel='B')
    runlog.emit('text', "请执行: 1) 脚本即将把表钟拨到结算日前; 2) 立即切断被测表真实电源;", channel='B')
    runlog.emit('text', "        3) 保持断电, 跨过每月 %d 日 00:00; 4) 重新上电; 5) 回车继续。" % d0, channel='B')
    runlog.emit('text', "=" * 72, channel='B')

    _dar = app_ops.dar_value(app_clocks.set_clock(Meter.attach(ser), power_target, chip='计量芯', timeout=3.0))
    v, note = ('PASS' if _dar == 0 else 'FAIL'), f'DAR={_dar} ({dar_reason(_dar)})'
    P["set_result"] = (v, note)
    if v != "PASS":
        _abort(P, False, "停电前拨钟失败: Set=%s(%s)" % (v, note))
        return
    time.sleep(0.5)
    check_clock = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='计量芯'))
    P["clock_check"] = check_clock
    if not check_clock or check_clock[:16] != power_target[:16]:
        _abort(P, False, "停电前表钟没有到目标: 实读=%s, 目标=%s" % (check_clock, power_target))
        return

    # ---- 必阻塞: 等**真实断电** ----
    # 不靠键盘 —— 靠"表还答不答"这个**可观测**的条件。它是必要阻塞: 没断电就一直等, 不放行;
    # 而且它顺带就是证据: 表从"应"变成"不应", 是断电真的发生过的直接观察。
    runlog.emit('text', "\n>>> 现在切断被测表真实电源 <<<", channel='B')
    t_end = time.time() + POWER_OFF_TIMEOUT
    while time.time() < t_end:
        if app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=1.0, quiet=True)) is None:
            break
        time.sleep(1.5)
    else:
        _abort(P, False, "%.0fs 内表一直在应答 ⇒ 没有断电 ⇒ 本步中止(停电补全没做成)"
               % POWER_OFF_TIMEOUT)
        return
    P["off_confirmed"] = True
    runlog.emit('text', "   [OK] 已确认断电(表不再应答)", channel='B')

    # ---- 强制保持断电时长, 不让"没跨过 0 点就上电"蒙混过去 ----
    runlog.emit('text', "   保持断电 %d 秒(让表内 RTC 跨过每月 %d 日 00:00)..." % (POWER_MIN_OFF, d0), channel='B')
    time.sleep(POWER_MIN_OFF)

    # ---- 必阻塞: 等**重新上电** ----
    runlog.emit('text', ">>> 现在可以重新上电了 <<<", channel='B')
    t_end = time.time() + POWER_OFF_TIMEOUT
    while time.time() < t_end:
        if app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=1.0, quiet=True)) is not None:
            break
        time.sleep(1.5)
    else:
        _abort(P, False, "%.0fs 内表一直不应答 ⇒ 没有上电 ⇒ 本步中止" % POWER_OFF_TIMEOUT)
        return
    P["on_confirmed"] = True
    runlog.emit('text', "   [OK] 已确认上电(表恢复应答)", channel='B')
    # ⚠ 上电后表已退出厂内模式(断电会丢) —— 读冻结记录前必须重新进厂内,
    #   否则每一笔读都回 DAR=20(安全认证不匹配), 看着像"读不到记录"。
    ctx.enter_factory()
    time.sleep(0.5)

    # ---- 留证 + 定性: 断电期间钟走没走 ----
    # 断电前表钟 = power_target; 断电至少 POWER_MIN_OFF 秒 ⇒ 上电后钟**只该更晚**, 绝不会更早。
    #   钟 ≥ power_target → 钟保住了(有 RTC) ⇒ "错过结算时刻"成立, 补冻该发生
    #   钟 <  power_target → 钟倒退了       ⇒ 断电期间钟没走 ⇒ 这个硬件上根本没有"错过",
    #                                            补冻无从触发(不是固件不补, 是没东西可补)
    ct_after = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='计量芯'))      # 不 quiet: 这个值必须进日志
    P["clock_after"] = ct_after
    runlog.emit('text', "   断电后表钟 = %s   (断电前 = %s; 断电 ≥ %d 秒, 只该更晚)"
          % (ct_after, power_target, POWER_MIN_OFF), channel='B')
    _a, _b = commands.clock_dt(ct_after), commands.clock_dt(power_target)
    if _a is None or _b is None:
        _abort(P, None, "上电后表钟读不到/解析不了 ⇒ 断没断电期间走时定性不了, 停电补全判不了")
        return
    if _a < _b:
        _abort(P, False, "断电后表钟倒退了(断电前 %s → 上电后 %s) ⇒ 表在断电期间不保持走时 ⇒ "
                         "'错过结算时刻'这个前提在本硬件上不成立, 补冻无从触发 —— "
                         "这不是固件没补, 是没东西可补"
               % (power_target, ct_after))
        return
    runlog.emit('text', "   [结论] 钟保住了(断电期间继续走, %s → %s) ⇒ '错过结算时刻'成立, 继续看补冻"
          % (power_target, ct_after), channel='B')

    runlog.emit('text', "   上电后等待启动补冻 %d 秒..." % POWER_ON_WAIT, channel='B')
    time.sleep(POWER_ON_WAIT)

    # ---- 轮询最新序号, 不靠固定 sleep 猜补冻做完没有 ----
    deadline = time.time() + POWER_OFF_TIMEOUT
    after = None
    while time.time() < deadline:
        after = commands.read_freeze_row(ser, SUB_SETTLE, 1, empty_ok=True)
        seq = (after or {}).get("seq")
        if seq is not None and seq != before_seq:
            break
        time.sleep(2.0)
    after_seq = (after or {}).get("seq")
    P["seq_after"] = after_seq
    if after_seq is None:
        _abort(P, False, "真实上电后在 %.0fs 内没读到新的结算冻结记录; 停电前序号=%s, 上电后序号=%s"
               % (POWER_OFF_TIMEOUT, before_seq, after_seq))
        return

    # ---- 只读"本次新增"的记录 ----
    rows = []
    for pos in range(1, _defs_billfrez.BILLFREZ_DEPTH + 1):
        r = commands.read_freeze_row(ser, SUB_SETTLE, pos, empty_ok=True)
        if r and r.get("answered") is not False and r.get("seq") is not None:
            rows.append(r)
    P["rows"] = rows


# ============================================================================
# 收尾段
# ============================================================================
def cleanup_billday(ctx):
    """写回结算日: 改日那段把结算日改成了 alt —— 写回那次没确认成功就得在这一档再写一次。

    跑在 `g.close()` **之后**(核心已放行, 串口发得出去)、`ser.close()` **之前**; 无论上面那段
    是正常跑完、抛 `Stop`、还是抛异常, 它都会跑。

    ⚠ 总复位 `scripts/_restore_all.py` 明文"不动结算日", 依据是"测试脚本跑完已自恢复" ——
      本函数就是那个假设的兑现点。
    """
    ser = ctx.ser
    d0, dirty = ctx.state.get("d0"), ctx.state.get("dirty")
    if d0 is None or not dirty:
        return
    try:
        runlog.emit('text', "\n!! 结算日兜底被触发", channel='B')
        runlog.emit('text', "   原因：写回 d0 那次没确认成功", channel='B')
        runlog.emit('text', "   下面只负责恢复现场", channel='B')
        ctx.enter_factory()                    # 兜底自带前置, 不假设前面走到哪一步
        commands.write_billday(ser, d0)
        rbf = commands.read_billday(ser)
        if rbf and rbf[1] == d0:
            runlog.emit('text', "   兜底结果：表已恢复每月%d号" % d0, channel='B')
        else:
            runlog.emit('text', "   !! 兜底回读未命中：%s" % (rbf,), channel='B')     # rbf 是元组 ⇒ 必须包一层, 否则 % 把它当参数表
            runlog.emit('text', "      表结算日可能仍非 %d 号, 请人工核" % d0, channel='B')
    except Exception as exc:
        runlog.emit('text', "   !! 结算日兜底失败：%s" % exc, channel='B')
        runlog.emit('text', "      表结算日可能已非 %d 号, 请人工处理" % d0, channel='B')


def cleanup_clock(ctx):
    """把表钟拨回真实时间(自然跨点与补全那两趟各把钟拨到了别处)。

    真实时间 = **本机墙钟 + `CLOCK_SKEW` 秒**(与 `scripts/_restore_all.py` 第 [3] 步同一个算式、
    同一个理由: 目标必须严格晚于"现在", 否则那一写就成了往回拨); **不从表上读**。
    确认口径同 `_restore_all.py`: 双芯读回与目标**比到分**(`[:16]`), 秒差不算。
    ⚠ 拨钟走 698 Set 40000200 到**计量芯**(管理芯 AF=0x05 同帧回 DAR=0xFF, 只有计量芯那一颗收)。
    """
    ser = ctx.ser
    target = (datetime.datetime.now()
              + datetime.timedelta(seconds=CLOCK_SKEW)).strftime("%Y-%m-%d %H:%M:%S")
    try:
        runlog.emit('text', "\n== 表钟兜底: 拨回真实时间 %s(本机墙钟 +%d 秒) ==" % (target, CLOCK_SKEW), channel='B')
        ctx.enter_factory()                        # 兜底自带前置(理由同 cleanup_billday)
        _dar = app_ops.dar_value(app_clocks.set_clock(Meter.attach(ser), target, chip='计量芯', timeout=3.0))
        v, note = ('PASS' if _dar == 0 else 'FAIL'), f'DAR={_dar} ({dar_reason(_dar)})'
        time.sleep(0.5)
        got_m = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='计量芯'))     # 发送 → 计量芯: 主钟回读
        got_n = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯'))     # 发送 → 管理芯: 跟随那颗回读
        hit = bool(got_m and got_m[:16] == target[:16] and got_n and got_n[:16] == target[:16])
        if v != "PASS" or not hit:
            runlog.emit('text', "   !! 表钟兜底回读未命中：Set=%s(%s)" % (v, note), channel='B')
            runlog.emit('text', "      主钟=%s / 管理芯=%s, 目标 %s" % (got_m, got_n, target), channel='B')
            runlog.emit('text', "      表钟可能仍停在测试拨到的时刻, 请人工核", channel='B')
        else:
            runlog.emit('text', "   兜底结果：主钟=%s 管理芯=%s —— 都已拨回真实时间" % (got_m, got_n), channel='B')
    except Exception as exc:
        runlog.emit('text', "   !! 表钟兜底失败：%s" % exc, channel='B')
        runlog.emit('text', "      表钟可能仍停在测试拨到的时刻, 请人工核", channel='B')


def _dump_data(ctx):
    data = getattr(ctx, "data", None) or {}

    runlog.emit('text', "\n== 4-6 实测数据汇总（本次现场实际采集结果） ==", channel='B')
    if not data:                                               # 一步都没跑到 ⇒ 没有现场值可打
        runlog.emit('text', "   !! 采集层一份数据都没存下(全部步骤都没跑到)", channel='B')

    S = data.get("settlement") or {}
    B = data.get("boundary") or {}
    D = data.get("demand") or {}
    C = data.get("catchup") or {}
    P = data.get("poweroff") or {}

    runlog.emit('text', "   [基础·结算日]     写前=%s; 范围段写回 d0 后回读=%s; 改日段写回后回读=%s"
          % (S.get("billday_before"), B.get("writeback_d0", {}).get("read"), B.get("readback")), channel='B')
    runlog.emit('text', "   [基础·表钟]       第一步=%s → 目标 %s(跨点日 %s)"
          % (S.get("clock_before"), S.get("clock_target"), S.get("cross_day")), channel='B')
    for _t, _ev in (("存储深度", S.get("depth")), ("对象表第 %d 行" % OBJ_ROW, S.get("obj"))):
        runlog.emit('text', "   [基础·%-10s] %s" % (_t, "没采到" if not _ev else _ev[1]), channel='B')

    runlog.emit('text', "   [一·跨结算点]     写前序号=%s; 跨点后=%s"
          % (S.get("base_seq"), application.services_debug.frez_year.rec_row_txt(S.get("cross_rows"))), channel='B')
    runlog.emit('text', "                     实测明细=%s" % (S.get("cross_ev") or (None, "没采到"))[1], channel='B')
    runlog.emit('text', "                     快照整列=%s" % (S.get("snapshot_natural") or (None, "没采到"))[1], channel='B')

    for d in (B.get("days") or []):
        runlog.emit('text', "   [二·写 %2d 号]     %s; 写前表上现值=%s; 序号 %s→%s"
              % (d["day"], d["detail"], d["cur_before"], d["seq_before"], d["seq_after"]), channel='B')
    for _k in ("alt_after", "back_after"):
        _a = B.get(_k) or {}
        if _a:
            runlog.emit('text', "   [二·%s] %s; %s" % (_k, application.services_debug.frez_year.rec_row_txt(_a.get("row")),
                                        (_a.get("ev") or (None, "没采到"))[1]), channel='B')

    runlog.emit('text', "   [三·需量]         现场无载体: %s" % (D.get("reason") or "本步没跑到"), channel='B')
    for _l in (D.get("source_audit") or []):                   # 实现核查证据: 源码, 不是现场实测
        runlog.emit('text', "                     实现核查: %s" % _l, channel='B')

    if C.get("abort"):
        runlog.emit('text', "   [四·历史补冻]     没做成: %s" % C["abort"][1], channel='B')
    else:
        runlog.emit('text', "   [四·历史补冻]     表钟=%s → 目标 %s; 补冻写点停 %d 次"
              % (C.get("clock_before"), C.get("clock_target"), len(C.get("hits") or [])), channel='B')
        for _p, _r in enumerate(C.get("rows") or [], 1):
            runlog.emit('text', "                     pos %2d  %s" % (_p, application.services_debug.frez_year.rec_row_txt(_r)), channel='B')
        runlog.emit('text', "                     pos %2d  %s  ← 超深度那一格, 按设计本就该是空的"
              % (_defs_billfrez.BILLFREZ_ADD + 1, application.services_debug.frez_year.rec_row_txt(C.get("over_row"))), channel='B')

    if P.get("abort"):
        runlog.emit('text', "   [四·真实停电]     没做成: %s" % P["abort"][1], channel='B')
    else:
        runlog.emit('text', "   [四·真实停电]     拨钟=%s; 断电前钟=%s 序号=%s; 上电后钟=%s 序号=%s"
              % (P.get("set_result"), P.get("clock_check"), P.get("before_seq"),
                 P.get("clock_after"), P.get("seq_after")), channel='B')
        for _r in (P.get("rows") or []):
            runlog.emit('text', "                     %s" % application.services_debug.frez_year.rec_row_txt(_r), channel='B')

    # 读取 runlog 保存的断点留痕，只报命中与否。
    bp_bag = runlog.kept_breakpoints()
    for r in bp_bag:
        if not r:                            # 没会话 / 断点没下上 ⇒ 压根没有记录
            runlog.emit('text', "   [参考]     %-6s %s" % ("没做成", "这一次没接 J-Link 或断点没下上"), channel='B')
            continue
        runlog.emit('text', "   [参考]     %-6s %s"
              % ("命中" if r.get("ok") is True else
                 ("没命中" if r.get("ok") is None else "触发出错"), r.get("name")), channel='B')


def _banner():
    return "== 4-6 结算日冻结(结算数据 / 结算边界 / 最大需量 / 停电补全) | 工程=%s ==" % CURRENT.PROJECT


if __name__ == "__main__":
    raise SystemExit(execution.run_subitem(
        "4-6 结算日冻结", lambda: {},
        name="4_6_aa80",
        parts=[("结算数据采集", step_settlement_data),
               ("结算边界采集", step_settlement_boundary),
               ("最大需量采集", step_demand),
               ("历史补冻采集", step_poweroff_catchup),
               ("真实掉电采集", step_poweroff_real),
               ("实测数据汇总", _dump_data)],
        gdb=breakpoint, banner=_banner(),
        cleanup=[("结算日兜底", cleanup_billday), ("表钟兜底", cleanup_clock)],
        session_kw=dict(out=CURRENT.OUT_PATH, watchdog=CURRENT.IWDT_SERV)))
