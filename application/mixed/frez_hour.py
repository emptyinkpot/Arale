# -*- coding: utf-8 -*-
"""frez_hour —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.mixed.commands。"""
from application import objects as _objects698

import meterlib.p698 as _defs_p698

# 本模块使用的混测布局、样例、等待参数；从旧工程画像迁入，数值保留。
HOURFREZ_INDEX = 9

HOURFREZ_DEPTH = 254

HOURFREZ_UNIT_MIN = 60

HOURFREZ_GATE_VARS = ("normal", "frezNum", "hours", "stInfo")

HOURFREZ_WRITE_VARS = ("frezNum", "buff", "stInfo")

HOURFREZ_WAIT = 190.0

HOURFREZ_NEG_WIN = 95.0

HOURFREZ_MONTHEND_TOD = "23:59:05"


import datetime

from application.mixed.commands import P





# ============================ 小时冻结(4-3) ============================
# 本表事实(离线读固件源码得到, 判据②/③/⑥/⑦ 靠它):
#   `TAB_FrezAdd[EM_Hour] == 0`(UserCfg.c:196, EM_Hour=2) ⇒ 一趟最多补 1 条(`:409` 的 `frezAdd = 1`),
#     且 `normal != TRUE` 那趟(校时消息)在 `:399` 直接 return —— **校时不落库**;
#   边界 = 绝对小时数是 `prd` 整数倍的那个整点。绝对小时数基准 2000-01-01 00:00, 与固件
#     `Point_Hours`(DateTime.c:162) 同一算法(`Point_Days` 已离线逐日比过: 2026-09-21 → 9760 天)。
# ⚠ **写点 `:436` 处读不到 `normal`/`prd`/`hour1`/`hour2`** —— DWARF 位置表的空洞(`normal` 的可读区
#   止于 `0x32588`, 写点在 `0x325ce`; `prd` 的可读区止于 `0x3256a`)。所以本项用**两个断点**:
#     断[A] `:425 Prep_ObjData(...)` —— 走到这一行就说明"判定已过、这一趟真要写了", 且 `normal`/
#       `frezNum`/`hours`/`stInfo` 在那里都有位置表区间(0x32578 落在 0x32518-0x32588 内);
#     断[B] `:436 Write_FrezData(...)` —— `buff`/`frezNum`/`stInfo` 在那里可读(0x325ce 落在
#       0x32590-0x325da 内)。判据①(驱动源)只能在 断[A] 读, 判据③(buff 时标)只能在 断[B] 读。
# ⚠ 两个断点必须**在放行之前都挂好**: 断[A] 停完一放行, 核几十微秒就到 断[B], 那时再挂已经晚了 ——
#   它会掠过一次写库, 而现象是"断[B] 从没命中过"(与断点没挂上一模一样)。
HOUR_FREEZE_SUBCLASS = _objects698.HOUR_FREEZE_SUBCLASS

















HOURFREZ_FALSIFY = {
    "①": "校时那趟也走到 :425(`normal` 没被用来早退) ⇒ 停到的那一趟可能是校时而不是自然步进",
    "②": "一趟补写多于 1 条(周期判定或 frezAdd 失效), 或写的是别的冻结子类 ⇒ `frezNum != 1`",
    "③": "写库不看整点(把当前时刻原样写进 buff) ⇒ 秒/分不为 0、时不是 prd 的整数倍, 或日月年与拨钟算出的那个整点对不上",
    "④": "记录里那一格不是写库那一刻的 `buff`(时标另取时钟 / 漏写秒分位 / 写错子类) ⇒ 两者对不上",
    "⑤": "非整点那些分钟也落库(整点判定失效, 退化成每分钟一条) ⇒ 那个窗口里 :436 命中",
    "⑥": "记录时标不落在整数倍 prd 的小时上(时标取的是写库时刻而不是边界整点) ⇒ 相邻两条相差的不是 prd 小时; "
         "或序号不接着上一号(同一条被写两次 / 两条之间漏了一条)",
    "⑦": "跨月那一刻不算整点(月进位后 Point_Hours/Locate_Hours 对不上) ⇒ :436 不命中, 或时标不是次月 1 日 00:00:00",
    "⑧": "出厂冻结对象表的第 2 行不是本表登记的那两个总电能对象, 或对象号查错了表 ⇒ 逐项比当场不符",
    "⑨": "固件把小时冻结的深度配成别的值(出厂配置被改 / 深度按别的周期算) ⇒ 读回的 depth != 254, "
         "与规范『应可存储 254 个数据』对不上",
    "⑩": "记录区写满 254 格之后停止写、或原地覆盖不推进(环回记账失效) ⇒ 最新一条的序号不再前进、"
         "最旧那一格还是原来那条, 或第 255 格读得到",
}




def _frez_month_end(dt):
    """dt 所在月的月末那一天的日期(纯算术)。"""
    first_next = (dt.date().replace(day=1) + datetime.timedelta(days=32)).replace(day=1)
    return first_next - datetime.timedelta(days=1)




def hourfrez_month_target(now_dt):
    """⑦ 的校时目标串 = **未来最近的那个月末**的 `HOURFREZ_MONTHEND_TOD`(月末这天 23:59:05)。

    为什么必须是"未来": ⑦ 要的是表钟**自然跨过**月界, 所以目标时刻不能已经过去。本月的月末若已经
    过了(今天就是月末且已过那一刻), 就顺延到下个月的月末 —— 一律**向前**拨, 不往回跨月。
    """
    t = datetime.datetime.combine(_frez_month_end(now_dt),
                                  datetime.datetime.strptime(HOURFREZ_MONTHEND_TOD, "%H:%M:%S").time())
    if t <= now_dt:
        t = datetime.datetime.combine(_frez_month_end(now_dt + datetime.timedelta(days=32)),
                                      t.time())
    return t.strftime("%Y-%m-%d %H:%M:%S")




def hour_frez_criteria():
    """4-3「小时冻结」预设条目。

    ⚠ 本函数与那一节的文字**逐字相等**, 改一处就得两处一起改。
    """
    return {
        "①": "停在 TaskFreeze.c:425 那一刻 normal == TRUE(自然分钟步进驱动, 不是校时那趟)",
        "②": "那一趟只写 1 条(frezNum == 1)且写的是小时冻结(ID_HourFrez)",
        "③": "写库那一刻 buff[0](秒)== 0 且 buff[1](分)== 0 且 buff[2](时)是 stInfo.u16Period "
             "的整数倍, 且 buff[3..5] 解出的日月年就是拨钟算出的那个整点",
        "④": "698 GetRequestRecord 子类 0x03 最新一条的冻结时标 == 那一刻 buff[1..5] 解出的整点",
        "⑤": "紧随写库那一趟的 95 秒窗口里 TaskFreeze.c:436 不命中(非整点那些分钟不落库), "
             "且该窗口里表钟确实跨过一个整分",
        "⑥": "698 读回相邻两条记录的时标相差 stInfo.u16Period 小时且序号接着上一号",
        "⑦": "拨到月末最后一个整点前, 表钟自然跨过月界后 :436 仍命中, "
             "且那一条的时标 == 次月 1 日 00:00:00",
        "⑧": "TAB_FrezObj 第 2 行翻出的 OAD == 规范要的那 2 项(正向有功总电能、反向有功总电能)",
        "⑨": "小时冻结的存储深度 == 254",
        "⑩": "记录区装满 254 格后环回顶掉最早那条(不是停止写): 拨钟逐条补满 254 条之后最新一条的"
             "序号恰好前进 254, 最旧那一条的序号是补之前最新那条的下一个, 且第 255 格读不到",
    }
