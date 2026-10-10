# -*- coding: utf-8 -*-
"""frez_year —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 meterlib.cmd_bank。"""

import re

from meterlib.p698 import REC_SEQ_OAD, REC_TIME_OAD, record_seq_at, record_time_at
from meterlib.cmd_bank import P, rcsd



# **前提订正(2026-09-16)**: 规格的 E/H/I/K 四列都写「本台非本地表 ⇒
#   `TaskFreeze.c:875-878` 直接返回不产生」, 那是**错的**。两条独立证据:
#     ① 源码 `Config/MengXi/UserCfg.h:102` 走的是 `#define Local_Meter` 那条活动分支,
#        `:344-345` 定义 `TP_Remote 0` / `TP_Local 1`;
#     ② 从 `.out` 直读 `TAB_MeterSty.style` 得 **1**(== TP_Local)。
#   ⇒ 风格判定在本台是**放行**的, 判定体与写点 `:1041`/`:1075` 都可达 ⇒ **本项整项可测**,
#     不再只是"证被拦掉"那半支。同一条订正一并废掉本文件 3-x 段头那句「本台非本地表,
#     故 11-1/11-2 死、3-2 活」—— 11-1/11-2 与 4-7 共用 `Check_BillFrezY`, 同样可测。
#
# 断点(2026-09-16 离线实核 gdb `info line`, 逐条记地址):
#   `TaskFreeze.c:875`  → 0x32e80 <Check_BillFrezY+16>   风格判定所在, **有码**
#   `TaskFreeze.c:877`  → **无独立机器码**(那条 return 并进 :875 的区间) ⇒ **不可作断点**
#   `TaskFreeze.c:1041` → 0x332a2 <Check_BillFrezY+1074> 月支写点
#   `TaskFreeze.c:1075` → 0x3338c <Check_BillFrezY+1308> 年支写点
#
# 触发通道 = **自然分钟步进**, 零写动作、不碰表钟:
#   `TaskTime.c:287` 分钟一变就 `Post_Message(ID_TaskFreeze, MSG_MinStep)` ⇒ `Run_TaskFreeze`
#   (`TaskFreeze.c:105`, 汇合点 :112-118)⇒ `Check_BillFrezY` 在 :138 被调(每分钟一次)。
#   跨结算边界那一趟**造不出来**(帧通道没有写 `g_HisTime` 的口) ⇒ 走**注入**:
#   停在 :887 改 `buff`(那份参数拷贝)与 `g_HisTime` 的月/年 ⇒ 固件照自己的判据算出条数并落记录。
#   这一趟结尾 `Copy_Data(g_HisTime, g_CurTime, 6)`(`TaskFreeze.c:143`)会把 `g_HisTime` 刷回真值
#   ⇒ **固件自愈**, 不需要额外还原(注入账仍照记)。
#   `g_HisTime` 的字节序 = `[秒,分,时,日,月,年]`(与 `g_CurTime` 同; 4-4 的 J 列有同类取证) ⇒ 年 = 下标 5。
#
# ⚠ **光回退年份造不出边界**(2026-09-16 实探定案):
#   年支除"年份差"之外还要一张**有效的年结算日期表**, 而本台参数区那份是**出厂无效值**
#   (12 个 99) ⇒ 停在 :917 读到 `dateNum=0`、`flag=OTHER` ⇒ `:917 if (dateNum==0) return;`
#   每趟都成立, 月支 :1041 与年支 :1075 **谁也到不了**。所以注入点放在 **:887**
#   (`dateNum = 0;` @0x32eb2 —— 参数刚读完 :883-886、循环 :888 还没跑), 在**同一个停点**写两样:
#   · `buff[0..11]`(那份参数拷贝) 写成一个**有效的年结算日期**;
#   · `g_HisTime` 的月/年(造月份差, 或把差写成 0)。
#   于是 :888 的循环照固件自己的判据算出 `dateNum=1` ⇒ 写点 :1041/:1075 才是活的。
#   ⚠ 4-7 的 ③(年支正向)不走这条路 —— 它靠**拨钟自然跨年**造年份差, 只写 `buff`(`BFY_YEAR_ASSIGN`);
#     回退年字节那一版(`BFY_INJ_ASSIGN`)留给了 11-1。4-7 那几张表见本段 `bfy_neg_trip()` /
#     `bfy_month_assign()`。
#   这不是"改表参数": 改的是**栈上那份拷贝**, 参数区一个字节都没动, 函数返回即消失。
#   `buff` 在 :887 处有位置表区间(`info scope`: 0x32e9c-0x32fc0, $sp+8, 12B) ⇒ 按地址可写;
#   `dateNum` 在那一处**还没有**位置(它的区间从 0x32eb4 起、在 `$r7` 里) ⇒ 别把它写进 at_vars。

BFY_SUBCLASS = P.BFY_SUBCLASS


BFY_STYLE_LOCAL = P.BFY_STYLE_LOCAL


BFY_TABLE_TRIPLE = P.BFY_TABLE_TRIPLE


BFY_PARAM_BYTES = P.BFY_PARAM_BYTES


BFY_INJ_ASSIGN = P.BFY_INJ_ASSIGN


BFY_YEAR_ASSIGN = P.BFY_YEAR_ASSIGN


BFY_MONTH_BUFF_ASSIGN = P.BFY_MONTH_BUFF_ASSIGN


BFY_YEAR_BYTES = P.BFY_YEAR_BYTES


BFY_MONTH_BYTES = P.BFY_MONTH_BYTES


BFY_GATE_VARS = P.BFY_GATE_VARS


BFY_AT_VARS = P.BFY_AT_VARS




BFY_HIS_FIELDS = ("g_HisTime[4]", "g_HisTime[5]")     # `g_HisTime` 的月 / 年两个字节


BFY_BUFF_FIELDS = tuple("buff[%d]" % _i for _i in range(12))


BFY_MONTH_BACK = 2        # ⑤ 月支那一趟把 `g_HisTime` 的月份回退几个月(造 `frezNum == 2`)




def bfy_months_back(gcur, k):
    """`g_CurTime` 的 6 字节往前 `k` 个月 → `(月, 年字节)`; 跨年借位。取不全 → `None`。

    ⚠ 年给的是**字节原值**(2000 起的偏移), 不是 `bfy_ymd` 那种四位年份 —— 这个数要原样写回
      `g_HisTime[5]`。与固件落时标那两句同式(`:1029-1030`): 月减到 0 以下就 +12、年 −1。
    """
    if not gcur or len(gcur) < 6:
        return None
    m, y = gcur[4] - k, gcur[5]
    while m <= 0:
        m += 12
        y -= 1
    return m, y & 0xFF




def _bfy_his_assign(my):
    """`(月, 年字节)` → 写 `g_HisTime` 那两格的一对注入项。"""
    return [(BFY_HIS_FIELDS[0], str(my[0])), (BFY_HIS_FIELDS[1], str(my[1]))]




def _bfy_neg_head(kind, gcur):
    """② 那两趟各自要注进去的 12 字节表的第 0 组 `(时, 日, 月)` —— 固件认它**有效**、而按这一刻
    表钟**还没走到**的那个结算点。后 3 组一律留 99(`:911` 那支对非第 0 组的三元组不做)。

    月支那个固定 `(0, 1, 99)`: 月那一格 99 落月结算形态(`:891` 收 时 ≤ 23 且 日 1..28), 而它的
    比较只带 `时 | 日<<8` —— 日 1 早被当月跨过, 两个端点于是都比它大。
    年形态那个要与表钟**同月往后**排: 当月不是 12 月就取下一月 1 日 0 点; 是 12 月就取本月里比
    当天更晚的一天; 12 月 31 日 23 时之后再没有更晚的时点 ⇒ `None`(那一趟不做)。
    """
    if kind == "month":
        return (0, 1, 99)
    h, d, m = gcur[2], gcur[3], gcur[4]
    if m < 12:
        return (0, 1, m + 1)
    if d < 31:
        return (0, d + 1, 12)
    if h < 23:
        return (23, 31, 12)
    return None




def bfy_neg_trip(kind, gcur, ghis):
    """② 一趟否定期望的**整张注入表** + 离线算出的 `(dateNum, flag, frezNum)`; 取不全 → `None`。

    `kind` 认 `"year"`(年支那一趟) 与 `"month"`(月支那一趟)。两趟注入的表**都是固件认它有效**
    的 —— 出厂那份 12 个 99 的参数表会让 `:917` 每趟早退, 两个写点对**任何**固件都不命中, ② 于
    是成了恒真(这正是本次改动要拆掉的)。

    注入同时把 `g_HisTime` 的月/年改成表钟所在的月年 ⇒ 月份差为 0。不这么做的话那一趟本就有条数
    要写, "写点没命中"就判不出是"还没走到"还是"被别的什么挡住了"。

    ⚠ 返回的那个 `frezNum` 是**照固件算式离线算的**, 调用方拿它当"这一趟确实还没走到"的凭据:
      `dateNum ≥ 1 且 frezNum == 0`。算不出 0 就**不许硬跑** —— 那样跑出来的"写点没命中"与
      "表注错了"在账本里长得一样(本仓最忌讳的那类)。
    """
    head = _bfy_neg_head(kind, gcur) if gcur and len(gcur) >= 6 else None
    my = bfy_months_back(gcur, 0)
    if head is None or my is None or not ghis or len(ghis) < 6:
        return None
    b12 = tuple(head) + (99,) * 9
    chk = bfy_boundary_check(b12, gcur, bytes(ghis[:4]) + bytes((my[0], my[1])))
    if chk is None:
        return None
    assigns = [("buff[%d]" % i, "%d" % v) for i, v in enumerate(b12)] + _bfy_his_assign(my)
    return (assigns, chk)




def bfy_boundary_check(b12, gcur, ghis):
    """一张 12 字节表 + 那一刻的 `g_CurTime`/`g_HisTime` → `(dateNum, flag, frezNum)`; 取不全 → `None`。

    照 `TaskFreeze.c:888-995` 把固件那一趟会算出的三条离线算一遍。② 要的是
    **`dateNum ≥ 1`(表有效、固件认) 而 `frezNum == 0`(那一刻还没走到结算点)** —— 不核这一下的
    话, 注错了值(日超了那个月的天数、月份差没写成 0)会让固件照旧早退, 于是"两个写点都没命中"
    对**任何**固件都成立, ② 又成了恒真。
    """
    if not b12 or not gcur or not ghis or len(gcur) < 6 or len(ghis) < 6:
        return None
    dates, flag = _bfy_dates_from_bytes(b12)
    if not dates:
        return (0, flag, 0)
    c = (gcur[2], gcur[3], gcur[4], gcur[5])
    h = (ghis[2], ghis[3], ghis[4], ghis[5])
    n = _bfy_year_freznum(c, h, dates) if flag else _bfy_month_freznum(c, h, dates)
    return (len(dates), flag, n)




def bfy_month_assign(gcur, back=BFY_MONTH_BACK):
    """⑤ 月支那一趟的整张注入表: 月结算日期表 + `g_HisTime` 月份回退 `back` 个月。

    ⚠ ⑤ 那一趟回退**两个月**而不是一个月: 差 1 时固件算出来的条数就是 1, "条数按差值算"这件事
      测不出来 —— 固定写一条的固件也过。差 2 才逼出"同一趟连写两条", 两条各自的时标于是也成了判据。
    ⚠ `back` 是给 ⑨ 造环回用的: 那一趟要落到固件的**一次补冻上限**(`TAB_FrezAdd[7]` ⇒
      `CURRENT.BILLFREZY_ADD`)上 —— 每轮落这么多条, 6 格才真的装不下。
    """
    my = bfy_months_back(gcur, back)
    return None if my is None else (BFY_MONTH_BUFF_ASSIGN + _bfy_his_assign(my))




def bfy_step_inject_allow():
    """4-7 三个注入表要写的表达式名字(值随表钟变, 名字不变)。"""
    return BFY_HIS_FIELDS + BFY_BUFF_FIELDS





# 每月天数 —— 只为**核注入值**而抄的一份(`TaskFreeze.c:891` 的 `TAB_DayOfMonth[]`)。
# 我们注进去的月是 9(30 天), 两种抄法都一样; 换注入月时再看它二月是不是 29, 不然这条离线
# 判据会比固件松一格。
_BFY_DOM = {1: 31, 2: 28, 3: 31, 4: 30, 5: 31, 6: 30, 7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31}




def _bfy_dates_from_bytes(b):
    """把那 12 字节表按 `TaskFreeze.c:888-915` 的判据算出 `date[]` 与 `flag` —— **纯函数**。

    照抄固件的三条合法性判据(时 ≤ 23 / 日 ≥ 1 且 ≤ `TAB_DayOfMonth[月]` / 月 1..12; 第 0 组
    若只满足"日 ≤ 28"则按**月结算**形态收、且立刻停)。`TAB_DayOfMonth` 用真实月份天数(`_BFY_DOM`)。
    用它离线核"注进去的那份表固件认不认、算出几条", 免得注错了值只看到一句"写点没命中"。
    """
    dates, flag = [], 0
    for i in range(len(b) // 3):
        t, d, m = b[3 * i], b[3 * i + 1], b[3 * i + 2]
        if t <= 23 and 1 <= d <= _BFY_DOM.get(m, 0) and 1 <= m <= 12:
            dates.append(t | d << 8 | m << 16)
            flag = 1                      # TRUE = 年结算形态
        elif i == 0:
            if t <= 23 and 1 <= d <= 28:
                dates.append(t | d << 8)
                flag = 0
            elif t == 99 and d == 99 and m == 99:
                continue
            break
    return dates, flag




def _bfy_year_freznum(cur, his, dates):
    """年支那一趟的 `frezNum`(照 `TaskFreeze.c:977-995`, 纯函数)。`cur`/`his` = (时,日,月,年)。

    值为 0 ⇒ 那一趟**不写记录**(`:1000 if (frezNum != 0)`), 写点 :1075 也就不会命中。
    这个函数的作用是离线核"注进去的年/表到底造不造得出边界" —— 造不出时 ③ 只会报"没命中",
    而"没命中"与"注入值不对"在账本里长得一样(本仓最忌讳的那类)。
    """
    n = (cur[3] - his[3]) * len(dates)
    for d in dates:
        if d <= (cur[0] | cur[1] << 8 | cur[2] << 16):
            n += 1
        if d <= (his[0] | his[1] << 8 | his[2] << 16):
            n -= 1
    return n




def _bfy_month_freznum(cur, his, dates):
    """月支那一趟的 `frezNum`(照 `TaskFreeze.c:963-973`, 纯函数)。`cur`/`his` = (时,日,月,年)。

    两处与年支不同, 抄的时候别顺手拉齐:
      · 月份差由 `Diff_Months`(`Platform/DateTime.c`) 给, 取**绝对值**(它两边都乘 12 再相减),
        所以 `diffMon`/`dateStr` 那套建立在"回退出来的月份差是正的"上面;
      · `date[0]` 只带 `时 | 日<<8`、**不带月** —— 月形态那个 99 的月那一格根本不进比较。
    """
    n = abs((cur[3] * 12 + cur[2]) - (his[3] * 12 + his[2]))
    ch, hh = cur[0] | cur[1] << 8, his[0] | his[1] << 8
    for d in dates:
        if d <= ch:
            n += 1
        if d <= hh:
            n -= 1
    return n



# 两个写点那一刻可读的量 —— 由 `info scope Check_BillFrezY` 的位置表逐区间核过(2026-09-16):
#   两处都落在 `frezNum`/`buff`/`obj`/`date` 的同一个可读区间 `0x331ec-0x33418` 里;
#   ⚠ `flag`/`over`/`flg`/`off` 在两处的**空洞区间**内(`0x33224-0x3341c` 等) ⇒ 读不回来,
#     别把它们写进 VARS 里 —— 那会得到一句"读不到", 而它看起来像"固件没给值"。
#   `buff[0..5]` = 本次冻结的时标 `[秒分时日月年]`(4-4 的 J 列有同类取证)。
BFY_WRITE_VARS = P.BFY_WRITE_VARS


BFY_NEG_WIN = P.BFY_NEG_WIN


BFY_SAME_WIN = P.BFY_SAME_WIN


BFY_WAIT = P.BFY_WAIT


BFY_INJ_WAIT = P.BFY_INJ_WAIT


BFY_CROSS_TRIES = 3                      # 拨钟之后认跨年那一趟至多等几个自然分钟步进


                                         # (校时那趟自己也会走到同一个停点, 要放它过去)


BFY_FALSIFY = {
    "①": "风格判定方向反了(本台实为 TP_Remote) ⇒ 判定体在风格判定那两句就 return, 它之后那条"
         "指令一条都不执行、写点永不命中",
    "②": "边界判定无条件成立 ⇒ 没有跨结算边界也落记录: 注进一张『那一刻还没走到』的结算日期表"
         "之后, 月支/年支写点仍命中, 或 698 的阶梯结算冻结记录(子类 0x11)记录序号自己推进",
    "③": "表钟自然跨到次年 1 月 1 日 0 点之后仍不进年支(年份差算不出来、或被 `:917` 早退挡掉) "
         "⇒ 年支写点不命中, 或命中那刻 `frezNum` 不等于 1",
    "④": "跨年那一趟的写点被走到了, 记录却不按跨过的结算点落: 序号**不是恰加 1**(不推进, 或一趟"
         "结转了好几条), 或最新一条的时标不是次年 1 月 1 日 0 点(落成了当场那一刻)",
    "⑤": "跨月边界造出来之后不进月支(边界判定被短路、或那趟落进了年支) ⇒ 月支写点不命中、只停一次, "
         "或命中那刻 `frezNum` 不等于 2, 或两次 `buff[0..5]` 不是 0/0/0/1/上一个月/当年 与 "
         "0/0/0/1/当月/当年(条数不按差值算、或两条的时标写成同一个)",
    "⑥": "月支那一趟之后 698 读回不推进两格, 或最新一条的时标不是当月 1 日 0 点"
         "(与那一刻 `buff[0..5]` 解出的结算点对不上)",
    "⑦": "出厂冻结对象表的第 10 行不是规范要的那个阶梯结算记录对象, 或对象号查错了表 ⇒ 逐项比当场不符",
    "⑧": "出厂存储信息的深度不是 6(容量被改过), 或 698 读回能读出第 7 格 ⇒ 与规范『应可存储 6 次』对不上",
    "⑨": "写满之后停止写(序号不再推进), 或第 7 条落在第 7 格而不是顶掉第 1 格, 或最旧那一格原地不动"
         " ⇒ 环形覆盖没实现",
}




def billfrez_y_criteria():
    """4-7 的**预设条目**。测试前定死。

    ⚠ 规格 I 列原文两条是「非本地表不产生; 本地表在年/阶梯结算边界正确生成并结转」。**非本地表
      那半支在本台不适用** —— 本台是本地表(见本节头的前提订正), 风格判定放行, 所以"不产生"要证的
      对象换成了**没有跨边界时也不产生**(②); 而"被风格判定拦掉"这件事在本台**证不了**(需要一块真
      TP_Remote 的表), 不列条目、也不假称证过。

    ⚠ 九条都**可证**(①②③⑤ 要停核的断点观测, ④⑥ 纯黑盒, ⑦⑧⑨ 走探针直读与 AA80、都不停核),
      故没有 `unprovable` 条目。台面没接 J-Link 时 ①②③⑤⑦⑨ 落 `ok=None`(没做成)→ 未定论 ——
      那与"固件不生成"是两件事, 不许混
      (④⑥ 的判据本身是黑盒的, 但它们的前提是 ③⑤ 真把边界造出来; 前提不在同样记 `ok=None`)。

    ⚠ ③④ 与 ⑤⑥ 是**同一条记录的两个支**: 本台年结算日期表是出厂无效值, 两支的边界都得自己造
      (`:917 if (dateNum == 0) return;` 每趟早退) —— 年支靠**拨钟自然跨年**, 月支靠**注入月份差**。
    """
    return {
        "①": "风格判定方向: `Check_BillFrezY` 判定体真被走到(风格判定放行、走到它后面那句 "
             "`Read_ParaData`), 且那刻 `TAB_MeterSty.style == TP_Local`(=1) —— 本台是**放行**",
        "②": "没有跨结算边界时不产生: 年支一趟、月支一趟各注入一张固件认它有效、但按那一刻表钟"
             "**还没走到**的结算日期表(月份差写成 0), 月支/年支两个写点都不命中, 且 698 的"
             "阶梯结算冻结记录(子类 0x11)记录序号不推进",
        "③": "跨年结算边界上生成: 拨表钟到 12 月 31 日 23:59:30 等它自然跨到次年 1 月 1 日 0 点, "
             "在 `buff` 刚读进来、日期循环还没跑的那一停把 `buff` 写成有效的年结算日期表"
             "(时 0 / 日 1 / 月 1) ⇒ 年支写点命中, 那刻 `frezNum == 1`",
        "④": "698 读回: 跨年那一趟之后阶梯结算冻结记录最新一条的序号**恰加 1**(一次结转只落一条), "
             "且时标 == 跨过的那个结算点(次年 1 月 1 日 0 点), 不是当场那一刻",
        "⑤": "跨月结算边界上生成: 拨回真实时间后, 在同一个停点把 `buff` 写成只带时日的月结算日期表"
             "(时 0 / 日 1 / 月 99)、并把 `g_HisTime` 的月份回退两个月(这一改只用来造 `frezNum` 的"
             "月份差)⇒ 月支写点**连停两次**(这一趟写两条), 每次都 `frezNum == 2`, 且两次 "
             "`buff[0..5]` 分别是 0/0/0/1/上一个月/当年 与 0/0/0/1/当月/当年",
        "⑥": "698 读回: 月支那一趟之后最新一条的序号**推进两格**, 且时标 == 当月 1 日 0 点",
        "⑦": "TAB_FrezObj 第 10 行翻出的 OAD == 规范要的那 1 项(阶梯结算冻结的记录对象: 805 → "
             "20320200), 第 1 槽起为空(0xFFFF)",
        "⑧": "阶梯结算冻结的存储深度 == 6(与规范『应可存储 6 次』一致), 且 698 读回子类 0x11 的 "
             "pos 1..6 各有记录、pos 7 读不到",
        "⑨": "写满 6 格之后环回顶掉最早那条(不是停止写): 再跨 2 次月结算边界、每轮落 4 条(固件一次"
             "补冻上限)之后, 记录区最早那几条被顶掉(原先那几格换人), 且格数仍是 6、序号单调递增不回退",
    }




def bfy_inject_allow():
    """本子项要注入的表达式名字 —— 脚本构造会话时喂 `inject_allow=`(库**不替脚本开会话**)。

    白名单按**名字**点名、不按值: 改注入什么值(今天年份 −1, 明天换个方向)名单一个字都不用动。
    """
    return tuple(e for e, _v in BFY_INJ_ASSIGN)




def bfy_style_txt(v):
    """断点读回的 `TAB_MeterSty.style` → **三态** True(本地) / False(非本地) / None(读不懂)。

    它是 `INT8U`, gdb 印数字(`0x01`/`1`/`'\\001'`); 优化后也可能印枚举名。**读不懂返 None
    (没做成), 不猜** —— 拿"我看不懂"当"判定拦掉了"会造出假 FAIL(与 `relay_act_ok` 同一条口径)。
    """
    s = str(v if v is not None else "").strip()
    if not s or "optimized out" in s or "No symbol" in s:
        return None
    up = s.upper()
    if "TP_LOCAL" in up:
        return True
    if "TP_REMOTE" in up:
        return False
    nums = re.findall(r"0x[0-9a-fA-F]+|\d+", s)
    if not nums:
        return None
    # ⚠ 逐个试、**别用 `int(tok, 0)`**(2026-09-16 实跑修): gdb 对枚举/字符型印的是
    #   `1 '\001'` 这种"值 + 字符形", 那个字符形的转义写成 `\001`(反斜杠+三位数字),
    #   正则抠出来的最后一个数字串是 `001`, 而 `int("001", 0)` **抛 ValueError**
    #   (base=0 不收前导零) —— 被 except 吞成 None ⇒ 判定方向判不了, ① 白记一次"未证"。
    #   改成按进制逐个数、取第一个落在 0/1 的: 值位与字符位(`'\001'` 十进制也是 1)本就同值,
    #   不会读出矛盾; 全都不在 0/1 才算读不懂(如 `2 '\002'`)。
    for tok in nums:
        try:
            n = int(tok, 16) if tok[:2].lower() == "0x" else int(tok, 10)
        except ValueError:
            continue
        if n in (0, 1):
            return n == BFY_STYLE_LOCAL
    return None




def rec_row_txt(row):
    """`read_freeze_row` 的一条读数 → 一行人话(**读不到就明写"读不到"**, 不拿 0 冒充)。

    ⚠ 通用小助手(4-7 与 AA80 冻结打点共用), 不带某一子项的色彩。
    """
    if row is None:
        return "读不到"
    if row.get("answered") is False:
        return "读不到(无应答)"
    if row.get("empty"):
        return "无记录(该记录对象无内容)"
    return "序号=%s 时标=%s" % (row.get("seq"), row.get("ts") or "无1C时标")




def rec_advanced(pre, post):
    """两次记录读数比『有没有推进』 → **三态**: True 有新条 / False 没有 / None 比不出来。

    判据: 序号不同即推进(记录序号由固件递增); 序号都读不到时退回比时标。
    **两边任一读不到 ⇒ None**(没做成), 不拿"读不到"当"没推进"。
    ⚠ "没收到应答"这一种读不到要挡在 `empty` 之前 —— `read_freeze_row` 收不到字节时
      `empty=False`(它没资格断定"该记录对象无内容"), 放它往下走就会拿两个 `seq=None` 比出
      "没推进", 而那正是② 的半支判据 ⇒ 断链会被读成"固件确实没生成记录"。
    """
    if pre is None or post is None:
        return None
    if pre.get("answered") is False or post.get("answered") is False:
        return None
    if post.get("empty") or pre.get("empty"):
        # 由『无记录』变成有一条 = 推进; 两条都无记录 = 没推进; 本来有却变没有 = 异常(记 None)。
        if pre.get("empty") and not post.get("empty"):
            return True
        if pre.get("empty") and post.get("empty"):
            return False
        return None
    a, b = pre.get("seq"), post.get("seq")
    if a is not None and b is not None:
        return a != b
    ta, tb = pre.get("ts"), post.get("ts")
    if ta and tb:
        return ta != tb
    return None




def rec_seq_delta(pre, post):
    """两次记录读数之间**推进了几格** → int 或 None(比不出来)。

    ⚠ 与 `rec_advanced` 分工: 那个答"有没有推进"(一个布尔就够, ② 用它), 这个答"推进了几格"
      —— 4-7 的 ⑥ 要的是「**两**格」(一次写两条), 一个布尔分不出"写了一条"与"写了两条"。
    序号绕回会让差值变负 —— 那正是"不是两格", 如实返回, 不在这里替它圆回来。
    """
    if pre is None or post is None:
        return None
    if pre.get("answered") is False or post.get("answered") is False:
        return None
    if pre.get("empty") or post.get("empty"):
        return None
    a, b = pre.get("seq"), post.get("seq")
    if a is None or b is None:
        return None
    try:
        return int(b) - int(a)
    except (TypeError, ValueError):
        return None




def bfy_neg_ok(adv):
    """**否定期望**半支的条目值: `rec_advanced` 出来的"推进了吗" → "这条判据满足了吗"。

    判据原文是「没有跨结算边界 ⇒ 记录**不**推进」⇒ 两者**反相关**: `adv is False`(没推进)
    才是达成。2026-09-16 实跑暴露: 原先直接把 `adv` 当 `ok` 交给账本, 于是"没推进"记成 FAIL,
    而本台正是因为没跨边界才没记录 —— **拿正确固件记了一条失败**。
    `None`(比不出来)原样传下去: 那是"这一次没做成", 不是"固件不对"(judge 三态)。
    """
    return None if adv is None else (adv is False)




def bfy_pos_ok(adv, premise):
    """**肯定期望**半支的条目值(④): "推进了吗" → "这条判据满足了吗" —— 但要先问**前提在不在**。

    ④ 的判据原文是「跨结算边界那一趟之后, 记录推进(或由无记录变为有一条)」⇒ 与 `bfy_neg_ok`
    正相反, **推进了才算达成**。可它的前提是 ③ 那一次注入**真造出了边界**(年支写点被执行到);
    前提不在(③ 没命中 / 本次没有调试会话)时, 那一趟固件**本来就该不生成** ——
    2026-09-16 实跑里就撞上这一条: ③ 没造出边界, ④ 拿"两边都没记录"记了一条 **FAIL**,
    等于**拿一次没做成的触发判固件错**(与 ② 那条极性错同一个病, 只是方向反的)。
    前提不在 ⇒ `None`(这一次没做成), 不是"固件不对"(judge 三态)。
    """
    if premise is not True:
        return None
    return None if adv is None else (adv is True)




def bfy_at_newyear(gcur):
    """`g_CurTime` 的 6 字节(`[秒,分,时,日,月,年]`)→ 这一趟**是不是跨年那一趟**(已到 1 月 1 日 0 点)。

    拨到 12 月 31 日 23:59:30 之后, 校时那一趟也会走到同一个停点 —— 拿它把"跨年那一趟"从
    "别的那几趟"里挑出来。读不全 → `None`(没做成), 与 `False`(读到了、但不是那一趟)分开。
    """
    if not gcur or len(gcur) < 6:
        return None
    return gcur[1] == 0 and gcur[2] == 0 and gcur[3] == 1 and gcur[4] == 1




def bfy_ymd(gcur):
    """`g_CurTime` 的 6 字节 → `(秒, 分, 时, 日, 月, 2000+年偏移)`; 取不全 → `None`。

    给打印与"期望的月结算点"算算术用。年份字节是 2000 起的偏移, 与 `frez_expect_ts` 同一套基准。
    """
    if not gcur or len(gcur) < 6:
        return None
    return (gcur[0], gcur[1], gcur[2], gcur[3], gcur[4], 2000 + gcur[5])




def bfy_ts_match(ok, got, want):
    """黑盒条目的值(序号推进了吗)与"读回时标 == 期望结算点"合起来 → 三态。

    两边任一没做成 ⇒ `None`; 序号没推进 / 时标对不上 ⇒ `False`。时标是**独立算出来的**
    (由拨钟目标或那一刻读到的表钟), 不是从记录里再读一遍 —— 不然同义反复, 证不出东西。
    """
    if ok is None or want is None or got is None:
        return None
    return bool(ok) and got == want






# ==================== 阶梯电价: 11-1 年阶梯 / 11-2 月阶梯(与 4-7 共用 Check_BillFrezY) ====================
# 两者与 4-7 **同一个入口**(`TaskFreeze.c:875 Check_BillFrezY`)、**同一个子类号**(0x11 阶梯结算冻结)、
# **同一套断点**(:875 风格判定 / :887 注入停点 / :1041 月支写点 / :1075 年支写点), 差别只在
# 那份年结算日期表(`ID_YearCount1`)被固件判成什么形态:
#   · **年形态**(第 0 组三元组的"月"落在 1..12) ⇒ `flag=TRUE` ⇒ 走**年支**写点 `:1075` —— **11-1**;
#   · **月形态**(第 0 组"月"不合法、但"时≤23 且 日 1..28") ⇒ `flag=FALSE` ⇒ 走**月支**写点 `:1041` —— **11-2**。
# 判据: `TaskFreeze.c:888-915` 那段循环(逐字读过, 见 4-7 段头)。**这是"两支各自独立、互不串判定"的根据**:
# 两个写点分处 `if (flag == FALSE)` 的两支, 同一趟只会过一个。
#
# 与 4-7 的**分工**(别把三项测重了):
#   · 4-7 证的是「跨结算边界 ⇒ 判定体走到 ⇒ 年支写点命中 ⇒ 记录推进」;
#   · **11-1** 证的是「**年边界上档位电量这一列**怎么处理」—— 未超档时**结转**(原值写进记录)、
#     超档(`frezNum > frezAdd`)时**清零**;
#   · **11-2** 证的是「**月形态走的是月支**且 `frezNum` 按**月差**算、与年阶梯不混」。
#
# ⚠ **本台的那一列当前值 = 0**(2026-09-16 实测:
#   普通 GET `0x20320200` 与记录里那一列都是 `06 00 00 00 00 00 00`)。**源为 0 时"结转"与"清零"
#   写出来一模一样** —— 所以 11-1 不能只"读一读看变没变", 必须**先注入一个非零的源**再判。
#   注入的两处(都在同一趟里, 靠 `with_inject` 的 `then_assigns` 串起来):
#     · 停 **`:887`** 写:`g_HisTime[5]` 年份回退 + `buff[0..11]` = 一份有效的年结算日期表(造边界);
#     · 等 **`:1008`** 命中, **在那一停**写 `buff[6..9]` = 非零的"源"(`then_assigns`)。
#   `:1008` 是 `if (over == TRUE)` 那一句(`0x331ec <Check_BillFrezY+892>`, 离线核过有独立机器码),
#   那一刻 `Prep_ObjData`(`:1004`)刚把源填进来、清零(`:1012`)与写点(`:1041`/`:1075`)都还没跑。
#   ⇒ 停这儿既能**改源**, 又让固件自己决定清不清。
#
# ⚠ **判"清没清"用指令路径, 不去解析 `over` 的枚举形态**(`over` 是 `TRUE`=170/`FALSE`=85 那一类,
#   gdb 印成 `170 '\252'` 还是 `TRUE` 随版本变; 拿不准就别猜 —— 与 `bfy_style_txt` 同一条分寸):
#   · `TaskFreeze.c:1012 Set_Data(&buff[off], 0x00, 4)` 是**清零那一句本身的地址**(`0x33206`),
#     它**只在 `over == TRUE` 支里**, ⇒ 它命中就是"清零被执行"的硬证、不命中就是"没清";
#   · `off = Sch_FrezObj(obj, 0x20320200)`(`:1010`)返回的是该对象在记录正文里的位置, 本台对象表里
#     只选了这一个 ⇒ 正文 10B = 时标 6B + 这一列 4B ⇒ `off == 6`, 清的正是 `buff[6..9]`。
#
# ⚠ 另一条边界(`:878`): `if ((TAB_FrezAdd[7] == 0) && (normal != TRUE)) return;` ——
#   本台 `TAB_FrezAdd[7] == 4`(非 0) ⇒ 这道判定放行。它也是超档判据里的 `frezAdd`(`:993`):
#   `frezAdd = (TAB_FrezAdd[7] != 0)? TAB_FrezAdd[7]: 1` ⇒ 本台 `frezAdd = 4`。
BFY_FREZ_ADD = P.BFY_FREZ_ADD


# 阶梯结算冻结记录正文尾部那一列 = 「数据结算用电量」(源 `Platform/FrezData.h:76 LEN_BillFrezY=(6+4)`;
# 类型 `DLT698App.c:2186` = T_DoubleLongUn 4B)。判 11-1 的"结转/清零"看的就是它。
ST_OAD_SETTLE_KWH = P.ST_OAD_SETTLE_KWH



ST_RCSD_KWH = rcsd(REC_SEQ_OAD, REC_TIME_OAD, ST_OAD_SETTLE_KWH)




def freeze_settle_kwh_raw(ud):
    """从记录读回应答(已切好的 ud)**取尾部那一列**(数据结算用电量)的**原始编码字节**(bytes) 或 None。

    切法: 序号元素由 `p698.record_seq_at` 定位, 时标再由 `p698.record_time_at` 从序号之后取;
    它后面固定 7B 是 `<年2B大端 月 日 时 分 秒>`(`decode_ts_698` 的判据), 再往后就是那一列。
    ⚠ 两头都不许图省事, 各栽在一个没验过反面的假定上:
      · `rfind(b"\\x06\\x00\\x00\\x00")` —— 3 列布局下那个标记在序号列和这一列各出现一次,
        `rfind` 取最后只能拿到半个标记(2026-09-16 探针实据);
      · `find(b"\\x1c")` —— **序号的低字节自己就可能是 0x1C**(序号 28、284 …),
        从头找命中的是它, 时标被跳过, 整列切错。
    ⚠ 返回的是**原始字节**、不是解出来的数值: 本仓没有这一列的编码表(T_DoubleLongUn 的载荷形态
      未实测校准), 而 11-1 要判的是"**注入的那个非零源有没有被原样留下**", 拿字节比字节就够 ——
      去猜编码反而会造出一个没人核过的解析器。
    """
    b = bytes(ud or b"")
    i = record_seq_at(b)
    j = record_time_at(b, i) if i is not None else -1
    if j < 0 or len(b) < j + 8:
        return None
    return b[j + 8:]
