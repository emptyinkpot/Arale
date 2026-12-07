# -*- coding: utf-8 -*-
"""billfrez —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog


# 本模块使用的混测布局、样例、等待参数；从旧工程画像迁入，数值保留。
BILLFREZ_INDEX = 12

BILLFREZ_DEPTH = 12

BILLFREZ_ADD = 12

BILLFREZY_INDEX = 19

BILLFREZY_DEPTH = 6

BILLFREZY_ADD = 4

from meterlib.p698 import dar_reason

from application import operations as app_ops, meter as app_clocks
from application.meter import Meter

import datetime
import time

from common import judge
from application.services_debug.commands import read_freeze_row



def bill_freeze_criteria():
    """4-6「结算日冻结」的预设判据条目。

    与 3-2 同一套用法(见 common/judge.py): 测试**前**定死, 测试后只数它满足了几条。
    """
    return {
        "边界": "结算日边界自然生成一条结算冻结(自然跨结算点)",
        "快照": "电量 = 结算时刻的快照(记录整列 47B 逐字节 == 当前电能量对象整列)",
        "账期": "账期对得上(冻结时标日 == 该结算日)",
        "改日": "改结算日也触发一次(每次改动恰 +1 条)",
        "对象表": "TAB_FrezObj 第 4 行翻出的 OAD == 出厂表登记的那 16 项(电能集合 00000400 + "
                 "8 个分项电能量 + 4 个基波/谐波总电能 + 20310200 + 2E600200 + 2E610200)",
        "结算日范围": "转存边界落在每月 1 日至 28 日内的整点: 写 1 号、28 号被收下且回读命中; "
                    "写 29 号被拒(回读仍是原值) —— 与规范『或在每月的 1 日至 28 日内的整点时刻』一致",
        "容量": "存储上 12 个结算日: 结算冻结的存储深度 == 12, 且一次补冻上限 == 12",
        "需量复零": {"text": "每月第 1 结算日转存的同时当月最大需量复零",
                  "unprovable": "本机固件没有可观测的需量载体: 冻结对象表 12 行里 0x10 开头的 OAD "
                                "一个都没有(探针读 TAB_FrezObj/TAB_SelObj 逐行核过), 结算冻结记录里"
                                "没有需量列, `Clear_DayFreCurDmd` 在 TaskMetering.h 有声明、全固件无"
                                "定义无调用 ⇒ 本台量不到『复零的是哪一个量』, 这一条答不出 falsify; "
                                "要证须先由固件补出需量载体(变量或记录列), 再按它观测"},
        "需量补NULL": {"text": "非第 1 结算日的那几条记录里需量读回补 NULL",
                    "unprovable": "同上: 结算冻结记录里根本没有需量列, 698 按需量 OAD 读不出这一列, "
                                  "所以『不转存』与『补 NULL』在本台都无从观测 —— 固件 `TaskFreeze.c` "
                                  "里那段 `Set_Data(…, 0xFF, …)` 也因需量对象不在对象表里而恒不命中; "
                                  "要证须先由固件补出需量列"},
    }




BILLFREZ_FALSIFY = {
    "边界": "跨 0 点没生成冻结 / 生成两条 ⇒ 序号不恰 +1; 或时标不是结算日 0 点 ⇒ 账期对不上",
    "快照": "记录里没写电量整列/写错对象(lead 位不是 组合14+正向15)/与当前电能量对不上",
    "账期": "跨 0 点没生成冻结 / 生成两条 ⇒ 序号不恰 +1; 或时标不是结算日 0 点 ⇒ 账期对不上",
    "改日": "改结算日不触发(或一次改动落两条) ⇒ 序号不恰 +1",
    "对象表": "出厂冻结对象表的第 4 行不是出厂登记的那批电量/金额对象, 或对象号查错了表 ⇒ 逐项比当场不符",
    "结算日范围": "结算日的范围判定不是 1..28(29 号也被收下), 或不看范围就写 ⇒ 29 号写后回读变了; "
                "范围判定反了 ⇒ 1 号/28 号反而被拒",
    "容量": "出厂存储信息的深度不是 12、或补冻上限不是 12 ⇒ 与规范『至少能存储上 12 个结算日』对不上",
    "需量复零": "本机没有可观测的需量载体 ⇒ 这一条不作为固件证据(见 criteria 里那条的 unprovable)",
    "需量补NULL": "本机没有可观测的需量列 ⇒ 这一条不作为固件证据(见 criteria 里那条的 unprovable)",
}




def bill_freeze_evidence(row, base_seq=None, want_ts_day=None, tag="", crit=None, falsify=None):
    """把 `read_freeze_row`/`settle_across_master` 的**一次读数**判成证据记录(common/judge.rec 形状)。

    判的是两件与 4-6 判据直接对应的事(各自的"什么固件会让它 FAIL"由调用方经 `falsify=` 说清):
      · `base_seq` 给定时: 最新结算冻结序号应恰 == base_seq + 1(每次事件**恰落一条**)。
        ⚠ 结算冻结序号是**单调计数**(实测 42→43→44 / …→9 / …→45), 不是 3-2 切换冻结那种 2 格
          环形缓冲 —— 所以这里能直接比 +1; 若哪天固件改成环形, 这里会红(红比静默好)。
      · `want_ts_day`("YYYY-MM-DD")给定时: 记录时标日应 == 该日(判据③账期: 账期无独立列,
        由冻结时标隐含 —— 见总纲 §616)。
    `row` 为 None(读回无行/触发没走成) ⇒ `ok=None`(**没做成**, 不是 FAIL)。
    """
    if not row:
        return judge.rec(tag or "结算冻结读回", None, "无记录行(读回无应答/触发没走成)",
                          crit=crit, falsify=falsify)
    if base_seq is None:
        # **没有基线就没有"恰 +1"可言** —— 不静默跳过这一半(跳过 = 偷偷把判据降级成"只要有条记录")。
        return judge.rec(tag or "结算冻结", None, "基线序号没读到(基线那一次无行) ⇒ 判不了『恰 +1 条』",
                          crit=crit, falsify=falsify)
    seq, ts = row.get("seq"), row.get("ts")
    got, want = [], []
    if base_seq is not None:
        got.append("序号 %s(基线 %s)" % (seq, base_seq))
        want.append("序号 == %s+1" % base_seq)
    if want_ts_day:
        got.append("时标 %s" % ts)
        want.append("时标日 == %s" % want_ts_day)
    # ⚠ 三态: 序号/时标**没读回来**(`None`)时, 手写的 `and` 链会当场变 False ⇒ 记成"序号不对/
    #   时标日不对" —— 那是把探针没读到说成固件错。走 `tri_eq` 让它回 `None`(未定论)。
    #   (`row` 本身为假、`base_seq` 没基线的两条已在上面各自 return None, 到这里的 row 是有行的。)
    _pairs = [(seq, base_seq + 1)]
    if want_ts_day:
        _pairs.append((ts[:10] if ts else None, want_ts_day))
    ok = judge.tri_eq(*_pairs)
    return judge.rec(tag or "结算冻结", ok, "; ".join(got) + " ← 期望 " + " 且 ".join(want),
                      crit=crit, falsify=falsify)




def settle_across_master(ser, target, timeout=150, wait=3.0, billday=5):
    """4-6 阶段二汇合点: 拨计量芯主钟到结算日前夜 target → 自然跨结算日 0 点 → 读结算冻结判 0 点时标(自打印)
    → 返回最新结算冻结记录 dict(read_freeze_row 结果)或 None(任一步失败/未到跨点)。
    封成一步因为这是"改真钟"而非管理芯 0x14(0x14 只改管理芯 RTC, 会被计量芯 SPI3 回拨;
    而 Set 40000200 → 计量芯 动的是主钟, 管理芯自动跟随, 表钟真正停在 target 等自然跨 0 点)。
    流程: 改钟(Set→计量芯) → 回读双芯确认停住 → 静默轮询到结算日 00:00:00 → 读结算冻结 最新一条 判时标日。
    调用方可用返回 dict 的 ts 与期望结算日比对, 不必再自己读一遍。"""
    # 0) 发送 → 管理芯: 进厂内(Set 写对象过 Chk_SafeMode; OOPT 日志也是先 645.factory 再 Set)
    app_ops.decoded(Meter.attach(ser).enter_factory())
    # 1) 发送 → 计量芯: 698 Set 把主钟拨到 target(结算日前夜)
    dar = app_ops.dar_value(app_clocks.set_clock(Meter.attach(ser), target, chip='计量芯', timeout=3.0))
    v, note = ('PASS' if dar == 0 else 'FAIL'), f'DAR={dar} ({dar_reason(dar)})'
    if v != "PASS":
        runlog.emit("text", "[4-6阶段二] 停: 计量芯 Set 拒写(%s)——改不了主钟" % note, channel='A')
        return None
    # 2) 回读双芯确认主钟停住 & 管理芯跟随(防被回拨), 比对到"分"
    got_m = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='计量芯'))
    got_n = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯'))
    if not got_m or got_m[:16] != target[:16]:
        runlog.emit("text", "[4-6阶段二] 停: 计量芯回读 %s ≠ 目标 %s(疑似被拒/回拨)" % (got_m, target), channel='A')
        return None
    runlog.emit("text", "[4-6阶段二] 主钟已拨定=%s; 管理芯跟随=%s" % (got_m, got_n), channel='A')
    # 3) 计算结算日 0 点 = target 所在自然日次日 00:00:00
    ev = datetime.datetime.strptime(target, "%Y-%m-%d %H:%M:%S")
    cross = ev.replace(hour=0, minute=0, second=0) + datetime.timedelta(days=1)
    assert cross.day == billday, "目标夜应是结算日前夜, 跨点日=%d ≠ billday=%d" % (cross.day, billday)
    runlog.emit("text", "[4-6阶段二] 等表钟自然跨 %s(结算日 0 点, 最长 %ss)..." % (cross, timeout), channel='A')
    t0 = time.time(); reached = False
    while time.time() - t0 < timeout:
        now = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='计量芯', timeout=1.2, quiet=True))
        if now and datetime.datetime.strptime(now, "%Y-%m-%d %H:%M:%S") >= cross:
            runlog.emit("text", "[4-6阶段二] 表钟已达 %s" % now, channel='A')
            reached = True
            break
        time.sleep(1)
    if not reached:
        runlog.emit("text", "[4-6阶段二] 停: %s 秒内未自然跨到 %s" % (timeout, cross), channel='A')
        return None
    # 4) 发送 → 管理芯: 读结算冻结最新1条(应在跨 0 点当刻生成; 序号/时标由 read_freeze_row 打印)
    time.sleep(3)   # 等冻结任务把 0 点记录写完
    r = read_freeze_row(ser, 0x05, 1)
    good = bool(r and r["ts"] and r["ts"][:10] == cross.strftime("%Y-%m-%d"))
    runlog.emit("text", "[4-6阶段二] 期望冻结时标日 == %s(结算日 0 点)  判定: %s" % (
        cross.strftime("%Y-%m-%d"), "命中" if good else "未命中"), channel='A')
    return r
