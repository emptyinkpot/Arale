from common.gdbvalue import gdb_bytes
from application import operations as app_ops, meter as app_clocks
from application import objects as _objects698
# -*- coding: utf-8 -*-
"""采集什么: 5-3 掉电事件的**现场实测数据** —— 按五条基准逐条执行现场操作, 收原始证据。

本脚本**只执行步骤 + 采集数据 + 打印原始实测材料**, 不做 PASS/FAIL/TBD 判定, 不设判据条
(criteria), 不设计 falsify, 不调 `application.services_debug.lostpower.lostpower_criteria()`, 不出结论。
最终由人拿 `_dump_data` 打出的「实测数据汇总」对照《管理芯功能设计规范》5-3 那五条自己判断。

三个容器: `ctx.data`(各步现场数据) / `runlog.store()["bp"]`(断点留痕, **不进账本**) / 串口日志本身。

断点只有**三条**(全为稳定锚点, 不抄可能变的行号; 见 `BP_*` 那一段):
  BP_JUDGE    判据行所在函数的入口 —— 注入停靠点 + 读判据现场四个量与去抖参数
  BP_WR_START `Recd_LostPower` 里第 1 处 `Write_RecdData` 之前 —— 「记录开始」那一笔
  BP_WR_END   同函数第 2 处 —— 「记录结束」那一笔
另外三样信息**不占断点**:
  · 上报标志 —— 不再停 `TaskReport.c:2229`; 改走 AA80 按名直读 `g_CheckAutoRptSta`。
    ⚠ 采到的是**被调函数写回的那个全局量**, 不是 `bFlag`。`bFlag` 是 :3994 传进来的**实参**,
      只有停到 :2229 才看得到; 本脚本**没有观测它**, 汇总里也不许把它当成 `bFlag`。
      且该全局是**一次闩锁**(TaskReport.c:2262-2270 上报任务读到 TRUE 就写回 FALSE) ⇒ 迟读多
      半读到 FALSE, 那是「已被消费」不是「没置过」 —— 只记实际读到的值。
  · 守卫两个出口 —— 不装断点。三条预算装不下 `:3965`/`:3972` 两处 `return`, 故**未采集**是事实。
    要的那一面改由「哪一处写库点命中 + `g_EventSta` + 698 记录区前后条数」间接体现。
  · 索引区总次数/有效条数/容量 —— 不装断点; 走 698 属性读(属性4/5/7)。⚠ 属性7 在**掉电**这个
    对象上被固件自己挡住(见 `step_5_oad698` 与汇总里的「实现核查」那几行), 总次数因此**采不到**。

已知缺口(必须在报告里如实写, 不许用别的数据顶替):
  · **实际断电在 ⑥, 且必须排在最后**。这一步就是"等外部条件"的那一步: 打提示 → 阻塞到表**真的**
    不应答 → 强制保持 → 阻塞到表**重新**应答 → 接着跑, 全程一条直路(与 4-6 的真实停电同一套,
    不靠键盘也不等回车)。它排最后不是偏好: 真实断电后管理芯重上电, 而 `runtime` 的调试会话**只开
    一次**(`_Run.open_session` 复用 `session_obj`, 没有重开路径) ⇒ 断电后三条断点全部失效(现象与
    「串口坏了」一模一样)。把它塞进②, ③④⑤ 就全变成「没会话」, 那才是真正的分支。4-6 的真实停电
    也正是排在最后一步。⑥ 因此是**纯黑盒**: 698 记录区 + 免会话的 AA80 直读。
    步骤②末句「再通过实际断电验证恢复后的记录内容」由 ⑥ 承担(放在②里做不到, 理由同上)。
  · 断电上电后**补不补一笔、补哪一支, 脚本不预测**: `g_EventSta[EV_LostPower]` 是
    `static __no_init BOOL`(TaskMetering.c:277), 上电既不归零也不从 EEPROM 取; 掉电/全失压被特意
    排除在批量初始化之外(`i < EV_EventNum-2`), 只在「既非 TRUE(0xAA) 也非 FALSE(0x55)」时才拿**最新
    一条记录的头尾形状**反推(TaskMetering.c:472-488) ⇒ 上电后那一笔只由上电后的实际读数说话。
  · 本台交流源固定在 ~124V(在台面外), 脚本**不能**「把电压降到 124V」 —— 它只能记录真实的
    `g_Volt[0]` 实测值并说明本台此刻的实际电压。基准③要的「高于启动电压」这一侧本台造不出。
  · `TAB_LostPDly=(4,1)` 与基准④「掉电发生、结束判定延时时间均为 0」的出入, 只并列打印**实测值**,
    不做判断。

会向表写什么: 只有 645 进厂内(读记录同样受 `Chk_SafeMode` 管, 厂外每条记录读回都被 DAR 打回)。
**没有一个帧造得出状态** —— 「恢复」那一笔靠停判据函数入口把 `g_Volt[0]` 写成 140000 且把
`g_EventSta[EV_LostPower]` 写成 TRUE(判据翻假 ⇒ 同拍移位寄存器成「混合」 ⇒ state 取反 ⇒ 同拍去抖满);
注入只改触发条件, 记录的时刻与电量快照仍是固件现读的。「发生」**不注入**: 下一拍 SPI 把 g_Volt
刷回 ~124V 后固件自己到点(约 4s)。参数区一个字节不动; 产物就是那几笔掉电记录(本就该增, 属被测对象)。
台面收尾走 `python scripts/_restore_all.py`(它退厂内并放核)。

跑法: `python project/tests/_test_5_3_lostpower.py`(要接 J-Link; 没接照样跑, 白盒那几条如实记未采到)。
全程一条直路, 中间只在 ⑥ 停一次: 打印提示后**阻塞等外部条件**(表真的没电、再真的来电), 你只管
操作电源, 不用按回车；它自己认出断电与上电再往下跑。①②③④⑤ 都跑完之后才会走到那一步。
"""

from meterlib.p698 import encode_request

from application.meter import Meter
import time
from common import runlog
from application import execution
from application.services_debug import watch
from application.services_debug import commands
from project import CURRENT
from swdbg import breakpoint
from swdbg import gdbinit
import application.services_debug.event_rows
import application.services_debug.lostpower

WAIT = 3.0                     # 一次 698/645 读的等待秒数(进厂内 / 读钟 / 读记录 / AA80)
SAMPLE_GAP = 5.0               # ① 稳态对照的采样间隔(秒)
STOP_WAIT = 15.0               # 纯读的判据现场那一停最多等多久(该函数每个计量拍都过)
INJ_WAIT = 30.0                # 注入后等「记录结束」写库位置
START_WAIT = 25.0              # 注入后等 SPI 把 g_Volt 刷回、固件自然去抖满走「记录开始」
ROUND_END_WAIT = 20.0          # ④ 每回等「记录结束」写库位置
ROUND_START_WAIT = 25.0        # ④ 每回等「记录开始」写库位置(自然到点)
NUM_LOSTPOWER = 10             # 掉电记录区容量(Platform/RecdData.h `#define NUM_LostPower 10u`)
N_ROUND = NUM_LOSTPOWER + 1    # ④ 连造回合数 = 容量加 1(第 11 回该把最早那条顶掉)
OAD_EV_NUM = "30110400"        # 属性4 当前记录条数(DLT698App.c:9130 支)
OAD_EV_CAP = "30110500"        # 属性5 最大记录条数 = 容量(DLT698App.c:9141 支)
OAD_EV_IDX = "30110700"        # 属性7 索引0 = 总次数 + 累计时长(DLT698App.c:9181 支; 掉电被挡, 见下)
EV_LOSTPOWER = 52              # `EV_LostPower` 的枚举值(TaskMetering.h 那个枚举自 0 起数到 52)
POWER_OFF_TIMEOUT = 180.0      # ⑥ 等「表真的没电」与等「表重新应答」各自的轮询上限(秒), 与 4-6 同值
POWER_MIN_OFF = 30.0           # ⑥ 确认断电后**强制**保持断电的秒数(资料未规定时长; 本值只为保证表
                               #    真的复位、且断电期间与上电后的记录能分开, 要改就改这一行)
POWER_ON_SETTLE = 20.0         # ⑥ 上电后先静置多久再开始读(给启动过程走完)

# ---- 断点: 模块级**字面量元组** ---------------------------------------------------
# `scripts/_check_anchors.py` 用 `ast.literal_eval` 抠 `BP_<X>`/`VARS_<X>` 两个名字, 先按
# `swdbg.gdbinit` 与运行时同一个换算把锚点解成源码行, 再逐条对源码核「要读的变量在那一行赋过值没有」;
# 写成 `LP_BP_JUDGE` 那种表达式就抠不出来, 等于没人核过(画像里那份 `LP_BP_*` 正是这么留的盲区)。
# ⚠ 用**函数入口**而不是 `("line", "TaskMetering.c", 2415)`: 函数名不会随源码行漂移, 而且
#   `g_Volt[0]`/`g_EventSta[…]` 都是**全局量**, 在入口停住读到的是**注入前**那一拍的值, 注入写进去
#   的也是同两个全局量 —— 判据行 :2415 读的就是它们(该函数唯一的调用点 = TaskMetering.c:605)。
# ⚠ `C_60Un` **读不到** —— 它是宏 `#define C_60Un (TAB_Standard.Un * 60)`(TaskMetering.c:53), 不是
#   `.out` 里的符号; 它的乘数是真的符号, 所以读 `TAB_Standard.Un` 再乘 60(换算, 不是判断)。
# `sta` = 进函数时读的**旧**事件状态(= 这一趟走的是哪一支的直接目击); `buff` = 那一整行(22B):
#   buff[0..5] 发生时刻 / buff[6..11] 结束时刻 / buff[12..16] 停电时刻正向有功 / buff[17..21] 反向有功
#   (TAB_LostPower, DLT698App.c:2445-2454; 时刻形态 = 固件内部 6B: 秒分时日月年, 见 `_fw_time6`)。
#   `secs` 只在「记录结束」那一段(`:4005` 才算出来)⇒ **只有第 2 处读得到**(第 1 处读回来是「读不到」)。

_ASSIGNS = application.services_debug.lostpower.LP_INJECT_ASSIGNS   # [(表达式, 新值), …] 原样传: `with_inject` 按**对**解包


# ---- 采集层: 每步一个 key, 一次采集追加一条(压成一个 dict 会把后一次覆盖掉前一次) ----
_DATA_KEYS = ("undervolt", "recover", "occur", "guard", "oad698", "powercut")


def _D(ctx, key, value):
    """`ctx.data[key]` 追加一条现场数据并把它返回 —— **只放实际读到的原始值**。

    (与 4-6 的 `_D(ctx)` 同一条纪律; 这里改成「按站追加」是因为本项每一步要停好几次、每次停各是
    一份现场值。`_keep()` 那个名字留给断点留痕, 与 4-6 一致。)
    """
    d = getattr(ctx, "data", None)
    if d is None:
        d = ctx.data = dict((k, []) for k in _DATA_KEYS)
    d.setdefault(key, []).append(value)
    return value


def _abort(ctx, why):
    """前置条件不成立 ⇒ 这一轮到此为止(退 2)。现场已经采到的那些照样在 `ctx.data` 里。"""
    runlog.emit('text', "   没做成(这一轮到此为止): %s" % why, channel='B')
    raise execution.Stop(why)


def _stop_unproven(ctx, why):
    """某一样**采不到**的统一出口: 出声 + 留下原因 + 继续跑(不许用别的数据顶替, 也不许中止整轮)。"""
    runlog.emit('text', "   没采到: %s" % why, channel='B')
    return None


def _keep(rec):
    """断点那一次的记录丢进本次跑的贯通存储区(`runlog.store()`) —— **不进账本**, 故无判定。"""
    bag = runlog.store()
    if bag is None:
        runlog.emit('text', "   !! 断点留痕没处可放(本次跑那一层没绑上) ⇒ 这一条只在上面那行日志里", channel='B')
        return rec
    if rec is not None:
        bag.setdefault("bp", []).append(rec)
    return rec


# ---- 最小解析辅助(只在当前脚本用; 公共库接口一律不改) ------------------------
def _bs(v):
    """gdb 读回的字节数组 → bytes(读不到 → b"")。**必须用 `gdb_bytes` 不是 `gdb_ints`** —— 后者把
    八进制转义当十进制、把可打印字符整个丢掉, 而 `buff` 里的时标字节全是可打印字符(commands:2234)。"""
    return bytes(gdb_bytes(v))


def _hexs(b):
    return b.hex(" ").upper() if b else None


def _fw_time6(b):
    """固件内部 6 字节时标 → `YYYY-MM-DD HH:MM:SS`; 形状不符 → None。

    布局 = `[0]秒 [1]分 [2]时 [3]日 [4]月 [5]年(0..99)`(`TaskTime.h:10-15` 的 `EM_Sec..EM_Year`),
    源 = `Get_MeterTime` 的 `Copy_Data(pTime, &g_MeterTime[0], 6)`(TaskTime.c:368)。
    ⚠ 这是**固件内部**形态; 698 线上的 `D_DateTimeS` 是 7B(年 2B 大端 + 月日时分秒), 不是一套。
    """
    if not b or len(b) < 6:
        return None
    s, mi, h, d, mo, y = b[0], b[1], b[2], b[3], b[4], b[5]
    if not (1 <= mo <= 12 and 1 <= d <= 31 and h <= 23 and mi <= 59 and s <= 59):
        return None
    return "%04d-%02d-%02d %02d:%02d:%02d" % (2000 + y, mo, d, h, mi, s)


def _row_brief(row):
    """一行 698 记录 → 一行摘要(`None`/空 = 这一条读不出, 原因在日志的 `[读回]` 行上)。

    带上 `raw` —— 汇总要留原始负载, 不能只剩解码后的三个字段。
    ⚠ `row["raw"]` 已经是 hex **字符串**(`event_rows.py` 里 `ud.hex(" ")`), 不要再 `bytes()` 一遍。
    """
    if not row:
        return "读不出"
    raw = row.get("raw")
    return "序号=%s 发生=%s 结束=%s | raw=%s" % (
        row.get("seq"), row.get("t_start") or "-", row.get("t_end") or "(未结束)",
        raw if raw else "无")


def _rows3(ser, quiet=True):
    """读掉电记录区第 1/2/3 条 → `{pos: row|None}`(列选 = 序号 + 发生 + 结束)。"""
    return application.services_debug.lostpower.read_lostpower_rows(ser, (1, 2, 3), wait=WAIT, quiet=quiet)


def _oad_payload(ud):
    """698 普通 GET 的成功应答(`85 01 <PIID> <OAD4>`) → OAD 之后的负载字节; 形态不符 → None。"""
    return ud[7:] if (ud and len(ud) >= 8 and ud[0] == 0x85 and ud[1] == 0x01) else None


def _oad_u16(ud):
    """属性4/5 的负载(`D_LongUnsigned`=0x12 + 2B 大端) → int; 形态不符 → None。

    源 = 固件 `Get_RecordData0` 的属性 4/5 两支(DLT698App.c:9130/:9141): 都是
    `pOutput[] = D_LongUnsigned, hi, lo`。属性4 = 当前记录条数(读记录口头部的 `num`),
    属性5 = `TAB_RecordObj[sch].num` = 容量(NUM_LostPower)。
    """
    b = _oad_payload(ud)
    return ((b[1] << 8) | b[2]) if (b and len(b) >= 3 and b[0] == 0x12) else None


def _oad_idx_tmr(ud):
    """属性7 索引0 的负载 → `(总次数, 累计时长秒)`; 形态不符/空负载 → `(None, None)`。

    负载 = `01 01 02 02 00 02 02 06 <总次数4B大端> 06 <累计秒4B大端>`(共 17B), 源 = 固件
    `Get_RecordData0` 属性 7 支(DLT698App.c:9181+)里掉电走的那一支: 掉电在 `#ifndef bug_V828`
    的名单里, 所以累计时长是**真的** `D_DoubleLongUn`(0x06) 而不是 `D_NULL`。
    """
    b = _oad_payload(ud)
    if not (b and len(b) >= 17 and b[0] == 0x01 and b[2] == 0x02
            and b[7] == 0x06 and b[12] == 0x06):
        return (None, None)
    return (int.from_bytes(b[8:12], "big"), int.from_bytes(b[13:17], "big"))


def _read_attr3(ser):
    """698 普通 GET 读掉电事件对象的属性 4/5/7 → `((ud,值), (ud,值), (ud,(次数,秒)))`。

    走 `commands.read_oad_ud`(**普通 GET**, 不是 `GetRequestRecord`): 属性 4/5/7 是对象的普通属性,
    帧形态与「读一条记录」不同, 不要混。选芯默认 = 管理芯(`chip_addr(None)`), 这张表就在管理芯上。
    """
    u4 = Meter.attach(ser).exchange(encode_request('read', 0, OAD_EV_NUM), chip='管理芯', timeout=WAIT)['apdu']
    u5 = Meter.attach(ser).exchange(encode_request('read', 0, OAD_EV_CAP), chip='管理芯', timeout=WAIT)['apdu']
    u7 = Meter.attach(ser).exchange(encode_request('read', 0, OAD_EV_IDX), chip='管理芯', timeout=WAIT)['apdu']
    return ((u4, _oad_u16(u4)), (u5, _oad_u16(u5)), (u7, _oad_idx_tmr(u7)))


def _watch_bool(ser, name):
    """AA80(免断点)按名直读管理芯 RAM 里的一个 BOOL → `TRUE(0xAA)`/`FALSE(0x55)`/原始 hex/None。

    地址与长度按名从当前画像的 `.out` 符号表解析(`application.services_debug.watch`), **不需要调试会话**。
    BOOL 枚举 = `{FALSE=0x55, TRUE=0xAA}`。读不到/符号解析不到 → None(`watch` 自己会打原因)。
    """
    got = watch.watch_vars(ser, (name,), tag="5_3_%s" % name, wait=WAIT).get(name)
    if got is None:
        return None
    b = bytes(got)
    if len(b) == 1 and b[0] == 0xAA:
        return "TRUE(0xAA)"
    if len(b) == 1 and b[0] == 0x55:
        return "FALSE(0x55)"
    return _hexs(b)


def _watch_hex(ser, name):
    """AA80(免断点)按名直读一个**非 BOOL** 标量(如 `g_EventTmr[52]`) → 原始 hex/None。

    与 `_watch_bool` 同一通路 —— **不需要调试会话**, 所以断电之后这一步还读得动。
    """
    got = watch.watch_vars(ser, (name,), tag="5_3_%s" % name, wait=WAIT).get(name)
    return _hexs(bytes(got)) if got is not None else None


def _rec_line(rec):
    """一条断点/注入记录 → 一行事实(没会话 / 没停到 / 触发报错三者分得开)。"""
    if rec is None:
        return "没做成: 无调试会话(或用户指定只做黑盒) —— 白盒这一半本次未采集"
    ok = rec.get("ok")
    shape = "停到了" if ok is True else ("没做成(没停到 / 断点没下上)" if ok is None else "触发动作报错")
    return "%s | %s | 停时读到 %s" % (shape, rec.get("detail"), rec.get("vars") or {})


def _base_row(rows, seq0):
    """按序号取那一行(位置会随新记录漂移, 所以按序号找); 找不到给空 dict。"""
    return application.services_debug.event_rows.lp_rows_by_seq(rows or {}).get(seq0) or {}


def step_1_undervolt(ctx):
    """① 欠压与发生 —— 采判据现场四个量 + 去抖参数 + 判据另一半(SVD->ISR) + 记录区基线(含稳态对照)。

    现场操作: 本次**不操作**。本台此刻的供电电压是否已满足判据, 由 `g_Volt[0]` 的**实测值**与
    门槛 `C_60Un` 并列摆出来 —— 脚本不会去动电压(交流源在台面外, 降不了也升不了)。
    """
    # ⚠ 会话**必须先开**: `ctx.g` 只是个缓存字段(`execution.py:85-87` 直接返回 `session_obj`), 它自己
    #   不去连 —— 不调 `ctx.session()` 就恒为 None, 白盒那几条会全部静默变成「无调试会话」, 而现象
    #   与「这台没接 J-Link」一模一样。4-6 也是靠这一句开的(`_test_4_6_aa80.py:135`)。
    ctx.session()
    ser, g = ctx.ser, ctx.g
    if g is not None:
        # 整片 .out 解一次(要停核遍历, 内部按块喂狗、收尾放行) —— 之后断点/注入点只查这张图;
        #   没建图时 `wait_hit`/`with_inject` 一律报「这个会话还没有地图」, 白盒那几条会全空。
        gdbinit.build(g)
    else:
        runlog.emit('text', "   !! 调试会话没开成(原因在本行上面的 `[调试]` 那几句) ⇒ 白盒这几条本次如实记未采集", channel='B')
    runlog.emit('text', "\n----- ① 欠压与发生 -----", channel='B')
    # ⚠ 进厂内是前置: **读记录同样受 `Chk_SafeMode` 管** —— 厂外每条记录读回都被 DAR=20 打回, 而
    #   现象与「表里没记录」一模一样(帧合法、应答照回, 负载里却是 00 14 而非记录)。
    ctx.enter_factory()

    # `Is_PowerOff()` 是宏 `(SET != SVD_ISR_SVDO_Chk())`, 读的是寄存器、不是符号 ⇒ 走串口只读通路
    # (AA80 区2)。它是**台面事实**(这台表此刻算有电还是没电), 只作证据行, 不是判据。
    svd = application.services_debug.lostpower.read_svd_isr(ser, wait=WAIT)

    rec_j = None
    if g is not None:
        rec_j = breakpoint.wait_at(g, ("func", "Chk_LostPower"), STOP_WAIT, fields={'g_Volt[0]': ('g_Volt[0]', 'int'), 'g_EventSta[EV_LostPower]': ('g_EventSta[EV_LostPower]', 'int'), 'g_EventTmr[EV_LostPower]': ('g_EventTmr[EV_LostPower]', 'int'), 'TAB_Standard.Un': ('TAB_Standard.Un', 'int'), 'TAB_LostPDly[0]': ('TAB_LostPDly[0]', 'int'), 'TAB_LostPDly[1]': ('TAB_LostPDly[1]', 'int')}, label="① 判据函数入口现场 %s" % breakpoint.text(("func", "Chk_LostPower")))
    _keep(rec_j)
    jv = (rec_j or {}).get("vars") or {}
    un = (rec_j or {}).get("TAB_Standard.Un")
    c_60un = un * 60 if un is not None else None          # 换算: 门槛 = Un × 60(宏, 见 BP_JUDGE 那段)
    d1 = _D(ctx, "undervolt", {
        "what": "判据现场(不注入) —— 判据 = (g_Volt[0] < C_60Un) || Is_PowerOff(), TaskMetering.c:2415",
        "bp": breakpoint.text(("func", "Chk_LostPower")), "hit": _rec_line(rec_j),
        "g_Volt_0": jv.get("g_Volt[0]"), "g_EventSta": jv.get("g_EventSta[EV_LostPower]"),
        "g_EventTmr": jv.get("g_EventTmr[EV_LostPower]"),
        "TAB_Standard_Un": jv.get("TAB_Standard.Un"), "C_60Un": c_60un,
        "TAB_LostPDly": (jv.get("TAB_LostPDly[0]"), jv.get("TAB_LostPDly[1]")),
        "SVD_ISR": ("0x%08X" % svd) if svd is not None else None,
        "Is_PowerOff_bit8为0": (None if svd is None else (svd & 0x100) == 0),
    })
    runlog.emit('text', "   判据现场: g_Volt[0]=%s | C_60Un=Un×60=%s | g_EventSta=%s | g_EventTmr=%s | "
          "TAB_LostPDly=%s/%s | SVD->ISR=%s (Is_PowerOff=%s)"
          % (d1["g_Volt_0"], d1["C_60Un"], d1["g_EventSta"], d1["g_EventTmr"],
             d1["TAB_LostPDly"][0], d1["TAB_LostPDly"][1], d1["SVD_ISR"],
             d1["Is_PowerOff_bit8为0"]), channel='B')

    # ---- 基线: 表钟 + 掉电记录区头三条 + 记录区条数 ----
    # ⚠ **空记录区是合规的起点, 不是故障** —— `resolve_event_baseline` 对空区给 seq0=0。
    t0 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=WAIT, quiet=True))
    if not t0:
        _abort(ctx, "表钟读不出 ⇒ 本次没有时间基线, 后面所有时标与窗口都对不上")
    rows0 = _rows3(ser, quiet=False)
    seq0, why0 = application.services_debug.event_rows.resolve_event_baseline(
        ser, rows0, _objects698.EVENT_CODE_POWER_LOSS, "掉电", chip=None, wait=WAIT)
    if why0 is not None:
        _abort(ctx, why0)
    ctx.state["t0"] = t0
    ctx.state["seq0"] = seq0
    ctx.state["rows0"] = rows0
    n_area = application.services_debug.event_rows.event_area_count(ser, _objects698.EVENT_CODE_POWER_LOSS, wait=WAIT)
    b0 = rows0.get(1)
    _D(ctx, "undervolt", {
        "what": "记录区基线(本次一切「新增」都只认基线之后的行)",
        "table_clock": t0, "seq0": seq0, "area_count": n_area,
        "row1": b0, "row2": rows0.get(2), "row3": rows0.get(3),
    })
    runlog.emit('text', "   基线: 表钟=%s | 最新一条 %s | 记录区条数=%s | 本次基线序号=%s%s"
          % (t0, _row_brief(b0), n_area, seq0, "(记录区为空 ⇒ 干净起点)" if b0 is None else ""), channel='B')

    # ---- 稳态对照: 判据恒真、状态不变时, 记录区这 N 秒里该不动(去抖计时复位) ----
    time.sleep(SAMPLE_GAP)
    rows1 = _rows3(ser, quiet=True)
    d3 = _D(ctx, "undervolt", {
        "what": "稳态对照 %.0fs: 记录区有没有新增(只记前后序号/条数)" % SAMPLE_GAP,
        "seq_before": seq0, "seq_after": (rows1.get(1) or {}).get("seq"),
        "row1_after": rows1.get(1),
        "area_count_after": application.services_debug.event_rows.event_area_count(ser, _objects698.EVENT_CODE_POWER_LOSS, wait=WAIT),
    })
    runlog.emit('text', "   稳态 %.0fs: 序号 %s → %s(记录区条数 %s → %s)"
          % (SAMPLE_GAP, d3["seq_before"], d3["seq_after"], n_area, d3["area_count_after"]), channel='B')


def step_2_recover(ctx):
    """② 注入恢复 —— 抬压让判据翻假 ⇒ 固件落「记录结束」那一笔(把结束时刻与累计秒补进上一行)。

    ⚠ 这一笔**只能**走注入: 本台交流恒定, 自然恢复路径一次都走不到, 帧通道也造不出。
    末句要的「实际断电核验」不在这里, 由**⑥**承担 —— 断电必须排在全程最后(见模块头)。
    """
    ser, g = ctx.ser, ctx.g
    runlog.emit('text', "\n----- ② 注入恢复 -----", channel='B')
    rows_b = _rows3(ser, quiet=True)
    t_b = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=WAIT, quiet=True))
    rec = None
    if g is not None:
        rec = breakpoint.inject_hit(
            g, ("func", "Chk_LostPower"), _ASSIGNS, watch=("prev", "Recd_LostPower", "Write_RecdData", 2), watch_vars=("sta", "buff", "secs"), at_vars=("g_Volt[0]", "g_EventSta[EV_LostPower]", "g_EventTmr[EV_LostPower]",               "TAB_Standard.Un", "TAB_LostPDly[0]", "TAB_LostPDly[1]"),
            timeout=INJ_WAIT, label="② 注入抬压 ⇒ 停在「记录结束」写库位置 %s"
                                    % breakpoint.text(("prev", "Recd_LostPower", "Write_RecdData", 2)))
    _keep(rec)
    t_a = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=WAIT, quiet=True))
    rows_a = _rows3(ser, quiet=False)
    rv = (rec or {}).get("vars") or {}
    buf = (rec or {}).get("buff") or b""
    seq0 = ctx.state.get("seq0")
    d = _D(ctx, "recover", {
        "what": "注入抬压后「记录结束」那一笔(改的是触发条件, 记录内容仍是固件现读的)",
        "hit": _rec_line(rec),
        "injected": (rec or {}).get("injects"),
        "at_vals_before_inject": (rec or {}).get("at_vals"),
        "sta_old": rv.get("sta"), "secs": rv.get("secs"),
        "buff_raw": _hexs(buf),
        "buff0_5_发生时刻": _fw_time6(buf[0:6]) if buf else None,
        "buff6_11_结束时刻": _fw_time6(buf[6:12]) if buf else None,
        "buff12_21_电能快照": _hexs(buf[12:22]) if len(buf) >= 22 else None,
        "clock_before": t_b, "clock_after": t_a,
        "row1_before": rows_b.get(1), "row1_after": rows_a.get(1),
        "baseline_row_before": _base_row(rows_b, seq0),
        "baseline_row_after": _base_row(rows_a, seq0),
    })
    runlog.emit('text', "   注入: %s" % d["hit"], channel='B')
    runlog.emit('text', "   停时读到: sta=%s secs=%s | 结束时刻 buff[6..11]=%s ⇒ %s | 电能快照 buff[12..21]=%s"
          % (d["sta_old"], d["secs"], _hexs(buf[6:12]) if len(buf) >= 12 else "读不到",
             d["buff6_11_结束时刻"] or "(读不到)", d["buff12_21_电能快照"]), channel='B')
    runlog.emit('text', "   基线行(序号=%s): 结束时刻 %s → %s"
          % (seq0, (d["baseline_row_before"] or {}).get("t_end") or "(未结束)",
             (d["baseline_row_after"] or {}).get("t_end") or "(仍未结束)"), channel='B')
    if rec is not None and rec.get("ok") is not True:
        runlog.emit('text', "   ⚠ 这一笔没停到「记录结束」写库位置。若此时 698 读回的最新一行**已完整**(结束时刻"
              "非空), 则无尾段可补 —— 能否走到 :4006 由守卫按「上一行完不完整」分工决定"
              "(源码依据: TaskMetering.c:3958-3974 那道守卫)。", channel='B')


def step_3_occur(ctx):
    """③ 自然发生 —— 注入撤掉后 SPI 把 g_Volt 刷回低压, 固件自己到点落「记录开始」那一笔。

    这一笔**不注入** —— 是真正的自然到点。顺带记 `g_CheckAutoRptSta`(AA80 免断点)的前后值。
    """
    ser, g = ctx.ser, ctx.g
    runlog.emit('text', "\n----- ③ 自然发生 -----", channel='B')
    seq0 = ctx.state.get("seq0")
    rows_b = _rows3(ser, quiet=True)
    flag_b = _watch_bool(ser, "g_CheckAutoRptSta")
    rec = None
    if g is not None:
        rec = breakpoint.wait_at(g, ("prev", "Recd_LostPower", "Write_RecdData", 1), START_WAIT, fields={'sta': ('sta', 'int'), 'buff': ('buff', 'bytes')}, label="③ SPI 刷回低压后自然去抖满 ⇒ 停在「记录开始」写库位置 %s"
                                        % breakpoint.text(("prev", "Recd_LostPower", "Write_RecdData", 1)))
    _keep(rec)
    flag_a = _watch_bool(ser, "g_CheckAutoRptSta")
    t_a = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=WAIT, quiet=True))
    rows_a = _rows3(ser, quiet=False)
    rv = (rec or {}).get("vars") or {}
    buf = (rec or {}).get("buff") or b""
    by_seq = application.services_debug.event_rows.lp_rows_by_seq(rows_a)
    new_seqs = sorted(s for s in by_seq if seq0 is not None and s > seq0)
    d = _D(ctx, "occur", {
        "what": "注入撤掉后固件自然到点落「记录开始」那一笔(不注入)",
        "hit": _rec_line(rec), "sta_old": rv.get("sta"),
        "buff_raw": _hexs(buf),
        "buff0_5_发生时刻": _fw_time6(buf[0:6]) if buf else None,
        "buff6_11_结束时刻": _fw_time6(buf[6:12]) if buf else None,
        "buff12_21_电能快照": _hexs(buf[12:22]) if len(buf) >= 22 else None,
        "clock_after": t_a,
        "row1_before": rows_b.get(1), "row1_after": rows_a.get(1),
        "new_seqs_after_baseline": new_seqs,
        "g_CheckAutoRptSta_before": flag_b, "g_CheckAutoRptSta_after": flag_a,
    })
    runlog.emit('text', "   自然到点: %s" % d["hit"], channel='B')
    runlog.emit('text', "   停时读到: sta=%s | 新行 发生时刻 buff[0..5]=%s ⇒ %s | 结束时刻 buff[6..11]=%s"
          "(本支应在 :3985 清零) | 电能快照=%s"
          % (d["sta_old"], _hexs(buf[0:6]) if buf else "读不到",
             d["buff0_5_发生时刻"] or "(读不到)",
             _hexs(buf[6:12]) if len(buf) >= 12 else "读不到", d["buff12_21_电能快照"]), channel='B')
    runlog.emit('text', "   698: 基线之后新增序号=%s | 最新一条 %s"
          % (new_seqs or "无", _row_brief(rows_a.get(1))), channel='B')
    runlog.emit('text', "   AA80 g_CheckAutoRptSta: %s → %s(该量是一次闩锁: 上报任务读到 TRUE 就写回 FALSE, "
          "见 TaskReport.c:2262-2270 —— 迟读多为 FALSE, 那是「已被消费」不是「没置过」; "
          "`bFlag` 那个实参本脚本没有观测)" % (flag_b, flag_a), channel='B')


def step_4_guard(ctx):
    """④ 守卫两序连造 N_ROUND 回 —— 每回一次「退出」(记录结束)加一次「进入」(记录开始)。

    要证的那一面本来是守卫的两个出口(`:3965` / `:3972` 两处 `return`)。**三条断点预算装不下
    它们 ⇒ 那两个出口本次「未采集」**, 这是事实不是失败。可采到的是每回「哪一处写库点停到了 +
    `g_EventSta` 当时值 + 698 记录区前后条数/序号」, 逐回完整保存(不压成一个布尔)。
    """
    ser, g = ctx.ser, ctx.g
    runlog.emit('text', "\n----- ④ 守卫两序连造 %d 回 -----" % N_ROUND, channel='B')
    seq0 = ctx.state.get("seq0")
    for k in range(1, N_ROUND + 1):
        runlog.emit('text', "   [第 %d/%d 回]" % (k, N_ROUND), channel='B')
        rows_b = _rows3(ser, quiet=True)
        rec_e = rec_s = None
        if g is not None:
            rec_e = breakpoint.inject_hit(
                g, ("func", "Chk_LostPower"), _ASSIGNS, watch=("prev", "Recd_LostPower", "Write_RecdData", 2), watch_vars=("sta", "buff", "secs"),
                at_vars=("g_Volt[0]", "g_EventSta[EV_LostPower]", "g_EventTmr[EV_LostPower]",               "TAB_Standard.Un", "TAB_LostPDly[0]", "TAB_LostPDly[1]"), timeout=ROUND_END_WAIT,
                label="④ 第 %d 回 退出(记录结束)停在 %s" % (k, breakpoint.text(("prev", "Recd_LostPower", "Write_RecdData", 2))))
            _keep(rec_e)
            rec_s = breakpoint.wait_at(g, ("prev", "Recd_LostPower", "Write_RecdData", 1), ROUND_START_WAIT, fields={'sta': ('sta', 'int'), 'buff': ('buff', 'bytes')}, label="④ 第 %d 回 进入(记录开始)停在 %s" % (k, breakpoint.text(("prev", "Recd_LostPower", "Write_RecdData", 1))))
            _keep(rec_s)
        rows_a = _rows3(ser, quiet=True)
        rve = (rec_e or {}).get("vars") or {}
        rvs = (rec_s or {}).get("vars") or {}
        be, bsn = _bs(rve.get("buff")), (rec_s or {}).get("buff") or b""
        by_seq = application.services_debug.event_rows.lp_rows_by_seq(rows_a)
        d = _D(ctx, "guard", {
            "what": "第 %d 回: 退出(记录结束) + 进入(记录开始); 守卫两个出口未采集(无断点)" % k,
            "round": k, "round_total": N_ROUND,
            "end_hit": _rec_line(rec_e), "end_sta_old": rve.get("sta"), "end_secs": rve.get("secs"),
            "end_buff6_11": _fw_time6(be[6:12]) if len(be) >= 12 else None,
            "start_hit": _rec_line(rec_s), "start_sta_old": rvs.get("sta"),
            "start_buff0_5": _fw_time6(bsn[0:6]) if bsn else None,
            "start_buff6_11_应为零": _hexs(bsn[6:12]) if bsn else None,
            "row1_before": rows_b.get(1), "row1_after": rows_a.get(1),
            "seq_after": (rows_a.get(1) or {}).get("seq"),
            "new_seqs_after_baseline": sorted(s for s in by_seq if seq0 is not None and s > seq0),
        })
        runlog.emit('text', "      退出: %s" % d["end_hit"], channel='B')
        runlog.emit('text', "      进入: %s" % d["start_hit"], channel='B')
        runlog.emit('text', "      698: 最新一条 %s → %s" % (_row_brief(rows_b.get(1)), _row_brief(rows_a.get(1))), channel='B')


def step_5_oad698(ctx):
    """⑤ 698 对账与容量 —— 读回记录行、记录条数、容量、索引区(属性4/5/7), 与本次基线并列。

    属性7(总次数 + 累计时长)在**掉电**这个对象上被固件自己挡住: `Get_RecordData0` 属性7 支的
    第一道门是 `if (pRecd[3].pos != 0)`(DLT698App.c:9184), 而 `TAB_LostPower[3]` 是虚拟列
    `{0x20240200, 0, 0}` ⇒ `pos == 0` ⇒ 整支跳过、应答负载为空。故**总次数本次采集不到**,
    如实留原因; 属性4(当前条数)与属性5(容量)照读。
    """
    ser = ctx.ser
    runlog.emit('text', "\n----- ⑤ 698 对账与容量 -----", channel='B')
    seq0 = ctx.state.get("seq0")
    t = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=WAIT, quiet=True))
    rows = _rows3(ser, quiet=False)
    (u4, n4), (u5, n5), (u7, n7) = _read_attr3(ser)
    ud7 = application.services_debug.event_rows.read_event_ud(ser, _objects698.EVENT_CODE_POWER_LOSS, pos=1,
                                              rcsd=commands.rcsd(*_objects698.POWER_LOSS_RECORD_COLUMNS_EXTENDED), wait=WAIT)
    cols = application.services_debug.event_rows.event_cols(ud7) if ud7 else None
    n_area = application.services_debug.event_rows.event_area_count(ser, _objects698.EVENT_CODE_POWER_LOSS, wait=WAIT)
    by_seq = application.services_debug.event_rows.lp_rows_by_seq(rows)
    new_seqs = sorted(s for s in by_seq if seq0 is not None and s > seq0)
    flag = _watch_bool(ser, "g_CheckAutoRptSta")
    if n7[0] is None:
        _stop_unproven(ctx, "属性7(%s)没给出总次数/累计时长 ⇒ 基准① 要的「总次数」这一次采集不到"
                            "(原因见本步源码核查; 不许用 698 记录序号或条数顶替)" % OAD_EV_IDX)
    _D(ctx, "oad698", {
        "what": "698 对账: 记录行 / 条数(属性4) / 容量(属性5) / 索引(属性7) / 列集合",
        "table_clock": t, "seq0_baseline": seq0, "new_seqs_after_baseline": new_seqs,
        "row1": rows.get(1), "row2": rows.get(2), "row3": rows.get(3),
        "area_count": n_area,
        "attr4_ud": _hexs(u4), "attr4_当前记录条数": n4,
        "attr5_ud": _hexs(u5), "attr5_容量": n5,
        "attr7_ud": _hexs(u7), "attr7_总次数": n7[0], "attr7_累计时长秒": n7[1],
        "cols_ud": _hexs(ud7), "cols_read": (sorted(cols) if cols is not None else None),
        "cols_requested": list(_objects698.POWER_LOSS_RECORD_COLUMNS_EXTENDED),
        "g_CheckAutoRptSta": flag,
    })
    runlog.emit('text', "   698: 表钟=%s | 记录区条数=%s | 属性4 当前条数=%s | 属性5 容量=%s | 属性7 → 总次数=%s "
          "累计时长=%s" % (t, n_area, n4, n5, n7[0], n7[1]), channel='B')
    runlog.emit('text', "   基线之后新增序号=%s | 最新一条 %s" % (new_seqs or "无", _row_brief(rows.get(1))), channel='B')
    runlog.emit('text', "   列集合: 要求 %s | 读回 %s"
          % ("/".join(_objects698.POWER_LOSS_RECORD_COLUMNS_EXTENDED),
             ("/".join("%08X" % c for c in cols) if cols is not None
              else "读不出(原因见上面 [读回] 那几行)")), channel='B')
    runlog.emit('text', "   AA80 g_CheckAutoRptSta=%s" % flag, channel='B')


def step_6_powercut(ctx):
    """⑥ 实际断电与上电复核 —— 等外部条件的那一步: 打提示 → 阻塞到表**真的**不应答 → 强制保持 →
    阻塞到表**重新**应答 → 只读「基线之后新增」的记录。

    ⚠ 不靠键盘, 也不等回车: 阻塞条件是**可观测**的「表还答不答」(`read_clock(quiet=True)`)——
      它同时是闸门与证据(表从「应」变成「不应」, 就是断电真的发生过的直接观察)。与 4-6 同一套。
    ⚠ 这一步**必须排在最后**: 断电后调试会话不可重开(`_Run.open_session` 复用 `session_obj`,
      没有重开路径) ⇒ 其后任何断点都只会是「没做成」。把它塞进②, ③④⑤ 就全变成"没会话" ——
      那才是真正的分支。故 ⑥ 是**纯黑盒**: 698 记录区 + 免会话的 AA80 按名直读。
    ⚠ 上电后表**退出厂内**(断电会丢), 读记录前必须重新进厂内, 否则每笔读都回 DAR=20, 看着像
      「读不到记录」(4-6 同款踩点)。
    """
    ser = ctx.ser
    runlog.emit('text', "\n----- ⑥ 实际断电与上电复核 -----", channel='B')
    # ---- 断电前基线: 只认基线之后新增的行(§十一) ----
    ctx.enter_factory()
    t_off_b = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=WAIT, quiet=True))
    rows_b = _rows3(ser, quiet=False)
    n_b = application.services_debug.event_rows.event_area_count(ser, _objects698.EVENT_CODE_POWER_LOSS, wait=WAIT)
    seq_off = (rows_b.get(1) or {}).get("seq")
    if t_off_b is None or seq_off is None:
        _abort(ctx, "断电前的表钟或最新序号读不出 ⇒ 断电后分不开「本次新增」与原有记录")
    runlog.emit('text', "\n" + "=" * 72, channel='B')
    runlog.emit('text', "真实断电复核(全程由脚本自动判定, 不用按回车)", channel='B')
    runlog.emit('text', "  断电前表钟 : %s" % t_off_b, channel='B')
    runlog.emit('text', "  断电前序号 : %s" % seq_off, channel='B')
    runlog.emit('text', "  断电前条数 : %s" % n_b, channel='B')
    runlog.emit('text', "请执行: 1) 现在切断被测表真实电源; 2) 保持断电 ≥ %d 秒; 3) 重新上电。" % POWER_MIN_OFF, channel='B')
    runlog.emit('text', "        (脚本自己认出断电与上电, 你只管操作电源)", channel='B')
    runlog.emit('text', "=" * 72, channel='B')

    # ---- 必阻塞: 等**真实断电** ----
    runlog.emit('text', "\n>>> 现在切断被测表真实电源 <<<", channel='B')
    t_end = time.time() + POWER_OFF_TIMEOUT
    while time.time() < t_end:
        if app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=1.0, quiet=True)) is None:
            break
        time.sleep(1.5)
    else:
        _abort(ctx, "%.0fs 内表一直在应答 ⇒ 没有断电 ⇒ 本步中止(不是固件的事)"
               % POWER_OFF_TIMEOUT)
    t_off = time.time()
    runlog.emit('text', "   [OK] 已确认断电(表不再应答)", channel='B')

    runlog.emit('text', "   保持断电 %d 秒(资料未规定时长; 只为保证表真的复位)..." % POWER_MIN_OFF, channel='B')
    time.sleep(POWER_MIN_OFF)

    # ---- 必阻塞: 等**重新上电** ----
    runlog.emit('text', ">>> 现在可以重新上电了 <<<", channel='B')
    t_end = time.time() + POWER_OFF_TIMEOUT
    while time.time() < t_end:
        if app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=1.0, quiet=True)) is not None:
            break
        time.sleep(1.5)
    else:
        _abort(ctx, "%.0fs 内表一直不应答 ⇒ 没有上电 ⇒ 本步中止(不是固件的事)"
               % POWER_OFF_TIMEOUT)
    t_on = time.time()
    runlog.emit('text', "   [OK] 已确认上电(表恢复应答), 实测断电 %.1fs" % (t_on - t_off), channel='B')

    ctx.enter_factory()          # 断电会丢厂内态, 读记录前必须重进
    time.sleep(0.5)
    time.sleep(POWER_ON_SETTLE)
    t_on_read = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=WAIT, quiet=True))

    # ---- 免会话的 AA80: 上电后的事件状态 / 去抖计时 / SVD ----
    # 断电后没有调试会话, 但"按名直读 RAM"不靠会话 —— 这三条是 ⑥ 里唯一的变量级观察。
    # ⚠ 读的是**上电后**的 RAM: `g_EventSta` 是 __no_init, 初值取决于残留 + 那圈归一
    #   (TaskMetering.c:277 / :472-488) ⇒ 读到什么记什么, 不解释成"固件该/不该写"。
    sta_on = _watch_bool(ser, "g_EventSta[%d]" % EV_LOSTPOWER)
    tmr_on = _watch_hex(ser, "g_EventTmr[%d]" % EV_LOSTPOWER)
    svd_on = application.services_debug.lostpower.read_svd_isr(ser, wait=WAIT)

    # ---- 轮询序号: 等启动过程把该写的写完 ----
    # ⚠ 等不到**不是错**: 「上电后没补一笔」本身也是本项的实采结果(见模块头那段 __no_init 的推导),
    #   所以这里不 `_abort`, 只把实际读到的并列摆出来。
    deadline = time.time() + POWER_OFF_TIMEOUT
    rows_a = _rows3(ser, quiet=True)
    while time.time() < deadline:
        n = (rows_a.get(1) or {}).get("seq")
        if n is not None and n != seq_off:
            break
        time.sleep(2.0)
        rows_a = _rows3(ser, quiet=True)
    rows_a = _rows3(ser, quiet=False)
    n_a = application.services_debug.event_rows.event_area_count(ser, _objects698.EVENT_CODE_POWER_LOSS, wait=WAIT)
    by_seq = application.services_debug.event_rows.lp_rows_by_seq(rows_a)
    new_seqs = sorted(s for s in by_seq if s > seq_off)
    _D(ctx, "powercut", {
        "what": "真实断电与上电复核(纯黑盒: 断电后没有调试会话, 不再下断点)",
        "白盒": "断电后没有调试会话(无重开路径) ⇒ 断点这一半本次未采集; "
                "下面三条是按名直读 RAM 的免会话读数",
        "power_off_confirmed": True, "power_on_confirmed": True,
        "off_keep_s": POWER_MIN_OFF, "off_measured_s": round(t_on - t_off, 1),
        "g_EventSta_上电后": sta_on, "g_EventTmr_上电后": tmr_on,
        "SVD_ISR_上电后": ("0x%08X" % svd_on) if svd_on is not None else None,
        "clock_before_off": t_off_b, "clock_after_on": t_on_read,
        "seq_off": seq_off, "seq_on": (rows_a.get(1) or {}).get("seq"),
        "area_count_off": n_b, "area_count_on": n_a,
        "rows_before_off": rows_b, "rows_after_on": rows_a,
        "new_seqs_after_baseline": new_seqs, "新增条数": len(new_seqs),
    })
    runlog.emit('text', "   断电前: 表钟=%s 序号=%s 条数=%s" % (t_off_b, seq_off, n_b), channel='B')
    runlog.emit('text', "   上电后: 表钟=%s 序号=%s 条数=%s | 基线之后新增=%s"
          % (t_on_read, (rows_a.get(1) or {}).get("seq"), n_a, new_seqs or "无"), channel='B')
    runlog.emit('text', "   AA80(免会话) 上电后: g_EventSta[%d]=%s | g_EventTmr[%d]=%s | SVD->ISR=%s"
          % (EV_LOSTPOWER, sta_on, EV_LOSTPOWER, tmr_on,
             ("0x%08X" % svd_on) if svd_on is not None else "读不回"), channel='B')
    runlog.emit('text', "   断电前/后表钟只并列保存原始值(§十一: 断没断期间走时由人判断, 脚本不解释)", channel='B')


def _dump_data(ctx):
    """最终实测数据汇总 —— 逐条打印本次现场实际采到的东西(不打判据, 不出总账)。"""
    d = getattr(ctx, "data", None) or {}
    runlog.emit('text', "\n== 5-3 掉电事件 实测数据汇总（本次现场实际采集结果） ==", channel='B')

    runlog.emit('text', "[基础] 工程=%s 表号=%s | 记录区容量 NUM_LostPower=%d | 本次连造 %d 回"
          % (CURRENT.PROJECT, CURRENT.TABLE_ADDR.hex().upper(), NUM_LOSTPOWER, N_ROUND), channel='B')
    runlog.emit('text', "   现场无载体/无法采集: ⑥ 断电之后没有调试会话(`_Run.open_session` 复用 `session_obj`,", channel='B')
    runlog.emit('text', "      无重开路径) ⇒ ⑥ 的白盒那一半(断点)未采集, 只有免会话的 AA80 按名直读那三条", channel='B')
    runlog.emit('text', "   现场无载体/无法采集: 交流源在台面外, 「降到 124V」与「升到启动电压以上」两侧都造不出", channel='B')
    runlog.emit('text', "   现场无载体/无法采集: 属性7(%s)在掉电对象上被固件挡住 ⇒ 总次数/累计时长读不出" % OAD_EV_IDX, channel='B')
    runlog.emit('text', "   实现核查: `g_EventSta[EV_LostPower]` 是 `static __no_init BOOL`(TaskMetering.c:277),", channel='B')
    runlog.emit('text', "      上电不归零、不取 EEPROM; 掉电/全失压被特意排除在批量初始化之外(`i < EV_EventNum-2`),", channel='B')
    runlog.emit('text', "      只在「既非 TRUE(0xAA) 也非 FALSE(0x55)」时按最新一条记录的头尾形状反推(:472-488)", channel='B')
    runlog.emit('text', "      ⇒ 上电后补不补一笔只能看上电后实际读到的序号, 脚本不预测 (BOOL 编码: Config/TypeDef.h:26-27)", channel='B')
    runlog.emit('text', "   实现核查: `Get_RecordData0` 属性7 支首道门 `if (pRecd[3].pos != 0)`(DLT698App.c:9184);", channel='B')
    runlog.emit('text', "      `TAB_LostPower[3] = {0x20240200, 0, 0,}`(DLT698App.c:2448) ⇒ pos=0 ⇒ 整支跳过、负载为空。", channel='B')
    runlog.emit('text', "      总次数实住记录口头部(Platform/RecdData.c:141-166 的 idx, 读出走 `Read_RecdData(id,…,0,0,0)`),", channel='B')
    runlog.emit('text', "      固件里**没有** RAM 台账可直读 ⇒ AA80 那条路由也走不通", channel='B')
    runlog.emit('text', "   实现核查: `Set_CheckAutoRptStaFlag(bFlag){ g_CheckAutoRptSta = bFlag; }`(TaskReport.c:2227-2230),", channel='B')
    runlog.emit('text', "      唯一调用点 = TaskMetering.c:3994(「记录开始」支收尾); 本脚本采的是那个**全局量**, 不是 bFlag;", channel='B')
    runlog.emit('text', "      守卫两个出口 = TaskMetering.c:3965 / :3972 两处 `return`, 三条断点预算装不下 ⇒ 未采集", channel='B')

    for k, title in (("undervolt", "一·欠压与发生"), ("recover", "二·注入恢复"),
                     ("occur", "三·自然发生"), ("guard", "四·守卫两序"),
                     ("oad698", "五·698 对账与容量"), ("powercut", "六·实际断电与上电复核")):
        rows = d.get(k) or []
        if not rows:
            runlog.emit('text', "   [%s] 没做成: 本步一条数据都没采到" % title, channel='B')
            continue
        for i, it in enumerate(rows, 1):
            tag = "[%s]" % title if len(rows) == 1 else "[%s·%d]" % (title, i)
            runlog.emit('text', "   %-18s %s" % (tag, it.get("what")), channel='B')
            for key, val in it.items():
                if key == "what":
                    continue
                if isinstance(val, dict) and val:
                    runlog.emit('text', "       %s: %s" % (key, _row_brief(val) if "seq" in val else val), channel='B')
                else:
                    runlog.emit('text', "       %s: %s" % (key, val if val is not None else "(没采到)"), channel='B')

    bag = (runlog.store() or {}).get("bp") or []
    runlog.emit('text', "   [参考] 断点/注入留痕 %d 条(只证「执行到了哪儿」, 不是结论):" % len(bag), channel='B')
    for rec in bag:
        runlog.emit('text', "      %s" % _rec_line(rec), channel='B')


def _banner():
    return ("== 5-3 掉电事件(纯采集: 采集步骤 + 实测数据汇总) | 工程=%s 表号=%s ==\n"
            "   三条断点: 判据函数入口 %s | 记录开始 %s | 记录结束 %s\n"
            "   恢复那一笔走注入(停判据函数入口写 g_Volt[0] 与 g_EventSta), 发生那一笔不注入、自然到点; "
            "上报标志走 AA80 按名直读(不占断点); ⑥ 走真实断电(等外部条件, 排最后: 断电后会话不可重开)"
            % (CURRENT.PROJECT, CURRENT.TABLE_ADDR.hex().upper(), breakpoint.text(("func", "Chk_LostPower")),
               breakpoint.text(("prev", "Recd_LostPower", "Write_RecdData", 1)), breakpoint.text(("prev", "Recd_LostPower", "Write_RecdData", 2))))


if __name__ == "__main__":
    raise SystemExit(execution.run_subitem(
        "5-3 掉电事件",
        lambda: {},                       # 空条目表 ⇒ 纯采集子项: 不出总账, 退出码只说采到没采到
        name="5_3_lostpower",
        parts=[("① 欠压与发生", step_1_undervolt),
               ("② 注入恢复", step_2_recover),
               ("③ 自然发生", step_3_occur),
               ("④ 守卫两序", step_4_guard),
               ("⑤ 698 对账与容量", step_5_oad698),
               ("⑥ 实际断电与上电复核", step_6_powercut),
               ("实测数据汇总", _dump_data)],
        gdb=breakpoint, banner=_banner(),
        # ⚠ `inject_allow` 必须在**会话构造时**点名 —— 白名单精确匹配符号名, 事后补不了。
        session_kw=dict(out=CURRENT.OUT_PATH, watchdog=CURRENT.IWDT_SERV,
                        inject_allow=application.services_debug.lostpower.lp_inject_allow())))
