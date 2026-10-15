# -*- coding: utf-8 -*-
"""frez_day —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.mixed.commands。"""
from application import objects as _objects698

import meterlib.p698 as _defs_p698

# 本模块使用的混测布局、样例、等待参数；从旧工程画像迁入，数值保留。
DAYFREZ_INDEX = 10

DAYFREZ_DEPTH = 365

DAYFREZ_ADD = 7

DAYFREZ_GATE_VARS = ("normal", "frezNum", "over", "days", "stInfo")

DAYFREZ_WRITE_VARS = ("frezNum", "i", "stInfo", "buff")

DAYFREZ_WAIT = 190.0

DAYFREZ_NEG_WIN = 95.0

DAYFREZ_MIDDAY_TOD = "12:00:05"

DAYFREZ_MONTHEND_TOD = "23:59:05"


import datetime

from application.mixed.commands import P
from application.mixed.frez_common import frez_abs_min, frez_target
from application.mixed.frez_minute import _MINFREZ_BASE



# ============================ 日冻结(4-4) ============================
# 本表事实(离线读固件源码得到, 判据②/③/⑦/⑧ 靠它):
#   `TAB_FrezAdd[EM_Day] == 7`(UserCfg.c:196, EM_Day=3) ⇒ 校时那趟最多补写 7 条(`:472` 的 frezAdd
#     与 `:481-485` 的 clamp), 超过时 `over = TRUE`(`:485`)并先 `Clr_FrezData`(`:497`);
#   **日边界 = 绝对天数是 prd 整数倍的那一天的 00:00**(`:474 day1 % prd == 0`), 绝对天数基准
#     2000-01-01(`Point_Days`, 与 `frez_abs_day` 同一算法: 2026-09-21 → 9760);
#   自然跨日那趟 `frezNum == 1`(:469/:470 的 day1 = day2+1, 区间里最多一个 prd 的整数倍);
#   校时跨多日那趟补 `#{d : day2 < d <= day1, d % prd == 0}` 条(`:473-480`), 其中
#     day1 = 拨钟目标那一天, day2 = `g_HisTime` —— `:140 Copy_Data(g_HisTime, g_CurTime, 6)`
#     每趟收尾把历史时间置为当前时间;
#   写库那一刻 `buff[0..2] = 0`(`:506-508` 写死秒/分/时), `buff[3..5] = [日, 月, 年偏移]`
#     (`:509 Locate_Days`, 末尾 pTime[0]=day / pTime[1]=month / pTime[2]=year, DateTime.c)。
# ⚠ **写点 `:510` 处读不到 `normal`/`over`/`prd`** —— DWARF 位置表的空洞(`normal` 可读区止于
#   `0x326b8`, `over` 止于 `0x326c6`, 写点在 `0x32730`; `prd` 从 `0x3268a` 起就是空洞)。所以本项用
#   **两个断点**: 断[A] `:493 Prep_ObjData(...)`(它在 `:487 if (frezNum != 0)` 之内 ⇒ 走到它就说明
#   这一趟真要写)在那里读 `normal`/`frezNum`/`over`/`days`; 断[B] `:510 Write_FrezData(...)` 读
#   `buff`/`frezNum`/`i`。`prd` 两处都读不到 ⇒ 一律走 `stInfo.u16Period`。
# ⚠ 两个断点必须**在放行之前都挂好**(见 `_frez_arm`)。⑦ 的校时那趟是"发帧即到"(698 校时 →
#   `Set_MeterTime` → `Post_Message(ID_TaskFreeze, MSG_ChgTime)`, DLT698App.c:10209), 所以那一处
#   必须**先挂再拨钟**。⚠ 反过来, ①~⑥ 那两趟是**自然步进**驱动的: 校时那趟 `day1 == day2`
#   (`:473` 的 while 不跑)⇒ `frezNum == 0` ⇒ `:487` 早退, 所以 断[A] 只会在真跨日那趟停住。
# ⚠ **⑦ 之前必须先把 `g_HisTime` 钉在白天**: `:140` 每趟收尾把 `g_HisTime` 置为当前时间, 若紧接着
#   在 00:00:0x 那一刻去拨月末, day2 可能是当天 00:00:00 也可能是上一分钟的 23:59:59(差一天 ⇒
#   补冻条数差 1 ⇒ 判据⑦ 冤红)。所以先做一次**同一天内**的校时(`DAYFREZ_MIDDAY_TOD` 那一步)把
#   它钉死, 再拿那次拨钟的读数去排月末。
DAY_FREEZE_SUBCLASS = _objects698.DAY_FREEZE_SUBCLASS


















# ⑧ 挂断点前先等校时那趟把补冻写完(它连着写 7 条, 挂早了会停在中间那一条上)。55s 后才自然跨月,
# 所以这 15s 只用掉不到三分之一。**本项自己的流程常数**, 不进画像。
DAYFREZ_CATCHUP_SETTLE = 15.0



DAYFREZ_FALSIFY = {
    "①": "校时那趟也走到 :493(`:487` 的早退判错 / `normal` 没被用上) ⇒ 停到的那一趟是校时不是自然跨日",
    "②": "跨日那趟补写多于 1 条(`:473` 的 `day1 > day2` 或周期判错) ⇒ `frezNum != 1`",
    "③": "写库不看 0 点(把当前时刻原样写进 buff), 或日子不是 prd 的整数倍 ⇒ 秒/分/时不全 0 或 buff[3] % prd != 0",
    "④": "记录里那一格不是写库那一刻的 `buff`(时标另取时钟 / 日与月年写反 / 写错子类) ⇒ 两者对不上",
    "⑤": "非边界日那些分钟也落库(日界判定失效, 退化成每分钟一条) ⇒ 那个窗口里 :510 命中",
    "⑥": "记录时标不落在整数倍 prd 的天上(时标取的是写库时刻而不是边界日) ⇒ 相邻两条相差的不是 prd 天",
    "⑦": "拨钟跨多日之后那一趟不补历史(漏 `:473` 的 while / clamp 取错 / 补的是别的子类) ⇒ 补冻条数"
         "不是 min(7, 区间内 prd 的整数倍日数), 或 days[] 那几条不是等差的",
    "⑧": "跨月那一刻不算日界(月进位后 Point_Days/Locate_Days 对不上) ⇒ :510 不命中, 或时标不是次月 1 日 00:00:00",
    "⑩": "日冻结那一趟压根不动 g_MaxDemand(`Check_DayFrez` 全文没有清它的调用) ⇒ 注进去的非零值"
         "跨完日界原样留着",
    "⑪": "出厂冻结对象表的第 3 行不是出厂表登记的那 12 项电量/金额对象, 或对象号查错了表"
         " ⇒ 逐项比当场不符",
    "⑫": "出厂存储信息的深度不是 365、或补冻上限不是 7 ⇒ 与规范『应可存储 365 天』『最多补最近 7 个』对不上",
    "⑬": "上电不再补历史(掉电重启后 `Chk_FrezStamp` 没从记录重建 g_HisTime, 或上电那趟不认"
         "『当前 > 历史』) ⇒ 上电后跨过第一个分钟步进, 记录条数一条都不增(或增的不是 7 条)",
}




def frez_abs_day(dt):
    """datetime → 绝对天数(基准 2000-01-01; 与固件 `Point_Days` 同一算法)。"""
    return frez_abs_min(dt) // 1440




def frez_day_date(day):
    """绝对天数 → 那一天的 `date`(纯算术, 不碰串口)。"""
    return (_MINFREZ_BASE + datetime.timedelta(days=day)).date()




def frez_day_boundary(now_dt, prd, kmin=3):
    """≥ 现在之后 `kmin` 分钟的**下一个日边界**(绝对天数整除 `prd`)。纯算术, 不碰串口。

    边界是**那一天的 00:00**(固件 `:474` 比的是绝对天数整除 prd), 所以校时目标取它前一日 23:59:05
    (`frez_day_target`) —— 表钟自然步进 55s 后落到边界那一天。距现在不足 `kmin` 就顺延一个周期。

    ⚠ 起点取 `abs_day(now) + 1` 而不是"≥ 现在"的那个网格日: 这样校时目标落在**同一天内**
    (`day1 == day2`), 校时那趟不补冻(固件 `:473` 的 while 不跑), 于是 ①②③ 停到的一定是自然跨日那趟。
    """
    d = frez_abs_day(now_dt) + 1
    while d % prd:
        d += 1
    while (d * 1440 - 1) - frez_abs_min(now_dt) < kmin:
        d += prd
    return d




def frez_day_target(now_dt, boundary_day):
    """日边界(绝对天数)→ 校时目标串 = **前一日 23:59:05**。

    ⚠ 传给 `frez_target` 的是**边界分钟本身**(`boundary_day * 1440` = 那天 00:00), 它自己会减 1
      分钟 —— 写成 `boundary_day * 1440 - 1` 会减两次, 目标落到 23:58:05(那一分钟不是日界前一分钟)。
    """
    return frez_target(now_dt, boundary_day * 1440)




def frez_midday_target(now_dt, tod=DAYFREZ_MIDDAY_TOD):
    """⑦ 之前"把 `g_HisTime` 钉在白天"那一步的目标串 = 今天(今天已过就明天)的 `tod`。

    一律**向前**拨(固件 `:127-128` 有时间前进守卫, 往回拨会被挡)。返回目标串。
    """
    t = datetime.datetime.strptime(tod, "%H:%M:%S").time()
    tgt = datetime.datetime.combine(now_dt.date(), t)
    if tgt <= now_dt:
        tgt = datetime.datetime.combine(now_dt.date() + datetime.timedelta(days=1), t)
    return tgt.strftime("%Y-%m-%d %H:%M:%S")




def frez_catchup_plan(now_dt, prd, add, kmin=3, months=24):
    """⑦⑧ 的拨钟计划: 找**未来最近的月末** M, 使 `M+1` 落在 prd 的网格上(⑧ 那条自然跨月写得出来),
    并优先挑"该补的条数 > `add`"的那一个(走到 `:481-485` 的 `over = TRUE` 支)。

    返回 `dict(tgt, d1, trip_day, d2, count, want, want_over)` 或 None(24 个月内找不到合适的月末)。
    `d1` = 月末那一天, `trip_day = d1 + 1` = 拨钟之后**那一趟停下来写库的时刻**(次月 1 日 00:00) ——
    固件 `:469` 的 `day1` 取的是**那一刻**的绝对天数, 所以补冻的集合是
    `count = #{d : d2 < d <= trip_day, d % prd == 0}`(与 `:473-480` 同一个集合), `want = min(add, count)`。
    ⚠ 拿 `d1`(月末那天)当 `day1` 去算 `days[]` 会整整差一天 —— 实测 2026-09-22: 那一趟 `days[0] == 9252`
      (次月 1 日), 而月末是 9251。
    """
    cur = now_dt.date().replace(day=1)
    d2 = frez_abs_day(now_dt)
    tgt_tod = datetime.datetime.strptime(DAYFREZ_MONTHEND_TOD, "%H:%M:%S").time()
    fallback = None
    for _ in range(months + 1):
        nxt = (cur + datetime.timedelta(days=32)).replace(day=1)
        month_end = nxt - datetime.timedelta(days=1)      # 这个月的月末
        cur = nxt
        d1 = (month_end - _MINFREZ_BASE.date()).days
        trip_day = d1 + 1
        if trip_day % prd:                                # 自然跨月那条要落在网格上
            continue
        if (d1 * 1440 - 1) - frez_abs_min(now_dt) < kmin:
            continue
        cnt = trip_day // prd - d2 // prd
        plan = {"tgt": datetime.datetime.combine(month_end, tgt_tod).strftime("%Y-%m-%d %H:%M:%S"),
                "d1": d1, "trip_day": trip_day, "d2": d2, "count": cnt,
                "want": min(add, cnt), "want_over": cnt > add}
        if cnt > add:
            return plan                                   # 优先能走 over 支的那个月末
        if fallback is None:
            fallback = plan
    return fallback




def day_frez_criteria():
    """4-4「日冻结」预设条目。

    ⚠ 本函数与那一节的文字**逐字相等**, 改一处就得两处一起改。
    """
    return {
        "①": "停在 TaskFreeze.c:493 那一刻 normal == TRUE(该趟由自然分钟步进驱动)",
        "②": "跨日那一趟只写 1 条(frezNum == 1)且写的是日冻结(ID_DayFrez)",
        "③": "写库那一刻 buff[0..2](秒/分/时)全为 0 且 buff[3](日)是 stInfo.u16Period 的整数倍, "
             "且 buff[3..5](日月年) == 跨日那一天的日月年 —— 时标落在 0 点",
        "④": "698 GetRequestRecord 子类 0x04 最新一条的冻结时标 == 那一刻 buff[3..5] 解出的 0 点整",
        "⑤": "紧随写库那一趟的 95 秒窗口里 TaskFreeze.c:510 不命中(非边界日的分钟不落库), "
             "且该窗口里表钟确实跨过一个整分",
        "⑥": "698 读回相邻两条日冻结的时标相差 stInfo.u16Period 天",
        "⑦": "表钟被向前拨跨多日之后紧接着的那一趟补冻条数 == min(TAB_FrezAdd[EM_Day]=7, "
             "该趟区间内 prd 的整数倍日数), 且 days[] 那几条两两相差 prd",
        "⑧": "自然跨过月界后最新一条日冻结的时标 == 次月 1 日 00:00:00",
        "⑨": {"text": "记录里的冻结电能 == 前一日的累计电能(与 698 当前电能读数一致)",
              "unprovable": "本台 0 负载(实测电能 0.0000 kWh) ⇒ 前一日累计与当前累计都是 0, "
                            "任何把 0 写进去的固件都满足, 本条答不出 falsify; "
                            "要证须带非零负载跑满一日, 或把电能对象在 RAM 里注入成非零再跨日"},
        "⑩": "跨过日界那一趟把当日正反向有功最大需量归零(在 断[A] 处把 g_MaxDemand[0]/[1] 注成非零, "
             "跨完日界读回应为 0) —— 0 负载下需量恒 0 且固件只清零不写入, 帧通道分不开清没清, "
             "故这一条由注入造出非零值再跨日",
        "⑪": "TAB_FrezObj 第 3 行翻出的 OAD == 出厂表登记的那 12 项(8 个电能量 + 有功功率/无功功率"
             "集合 + 剩余金额 202C0200 + 透支金额 202D0200)",
        "⑫": "日冻结的存储深度 == 365, 且一次补冻上限 == 7",
        "⑬": "断电跨过补冻上限 + 1 天再上电, 上电那一路补出来的条数一样是 7(与校时那一路同一个上限)",
    }
