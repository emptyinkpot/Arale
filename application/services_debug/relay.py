# -*- coding: utf-8 -*-
"""relay —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog
from common.gdbvalue import gdb_bytes
from common.gdbvalue import gdb_ints
from swdbg import breakpoint
from application import operations as app_ops, meter as app_clocks
from application import objects as _objects698


# 本模块使用的混测布局、样例、等待参数；从旧工程画像迁入，数值保留。
RFL_CMP_075UN = 2

RFL_CMP_120UN = 3

RFL_CMP_NUM = 4

RFL_CMP_MASK = 0xFF >> (8 - RFL_CMP_NUM)

RFL_CMD_ON = 8

RFL_FLG_MASK = 0x0F

RFL_FLG_ON = RFL_FLG_MASK

RFL_FLG_OFF = 0x00

RELAY_EVENT = {"拉": "拉闸", "合": "合闸"}

RELAY_ACT_TXT = {"拉": "FALSE(ST_SwOff)", "合": "TRUE(ST_SwOn)"}

RELAY_CMD_DIR = {"拉": "低于 ST_RelayOn(8)", "合": "不低于 ST_RelayOn(8)"}

ST_RELAY_ON = 8

RELAY_REC_CAP = 10

from application.meter import Meter

import re
import time

from common import judge
from meterlib.p698 import ud_record_count

from application.services_debug.commands import _EVENT_REC_OAD, _event_code, _rec_none_reason, clock_add, rcsd
from common.judge import rec
from application.services_debug.event_rows import event_row3, lp_in_window, read_event_ud, rows_by_seq



# ==================== 5-9/5-10『拉闸 / 合闸』: 645 0x1C → Recd_CtrlRelay 落库(2026-09-16 建) ====================

#   5-9 「观察与判据」= 每次成功拉闸一条, 含操作方式
#   5-10「观察与判据」= 每次成功合闸一条、方式正确
# 两条同源 —— 固件里拉/合共用 `Run_TaskRelay` 一条链, 只在命令帧操作字上分向。故证据函数只写一份,
#   以 `op`(拉/合)为参数; 两条子项各有自己的 `criteria` 函数(条目文案不同), 各自过双向对表。
#
# ---- 触发源 ----
#   645 0x1C 跳合闸(操作字 0x1A=拉闸 / 0x1C=直接合闸), 库动词 `ctrl_relay`。
#
# ---- 固件语义: 这条链上三个读数各证明什么(它决定了条目怎么拆) ----
#   `Run_TaskRelay`(TaskRelay.c:265) 由 main 每主循环调一次, 只在**有消息**时往下走:
#     :278 `Upd_RelayCmd()` —— 先把命令状态落进 RAM 的 `g_RelayCmd[]`(画像 0x20009090)。
#           **这一步在动作许可判定之前** ⇒ 判定闭锁时它照样执行。
#     :282-284 动作许可判定 = `((g_PlcState==0xFFFFFFFF) || (g_PlcState&0xF)==0) && Get_CompFlag(CMP_075Un,4)==0xFF`
#     :352     判定不过 → `g_RelayBlk=TRUE`【闭锁】: 继电器不动作、**不调** Recd_CtrlRelay ⇒ 本事件【不产生】。
#     判定过 → 驱动继电器 → `recd` 按新状态翻转 → 调用点 `Recd_CtrlRelay(&oper[0], recd)`
#   ⇒ `g_RelayCmd[0]` 与那道判定是**两件事**: 前者证"命令进来了、定了向"(即使被闭锁), 后者证"允不允许动"。
#     两者分得开, 才不会把"命令压根没到"错读成"被防误跳闭锁" —— 那正是本项历史上记 TBD 的那条链。
#
# ---- 断点的订正(2026-09-16 离线核对断点 + 读调用点: `gdb-multiarch -ex "info line"`) ----
#   规格 F 列写 `断[B] TaskRelay.c:335(动作参数=拉→写库 Recd_CtrlRelay, def TaskRecord.c:1249)`。两处订正:
#     · `TaskRelay.c:335` 是**调用点**, 读不到被调函数的入参(与 5-6 那条同源: 入参住在被调函数栈帧里);
#     · `TaskRecord.c:1249` 是**函数入口行** —— `info line` 实测它解析到 `Recd_CtrlRelay` 首地址,
#       而该行前后是空行/注释, 那一停可读变量为空。**真写点是 `:1253`**(`id = (ST_SwOff==action)?…`)。
#   ⇒ 断点改订 `TaskRecord.c:1253` → 0x1ea90 `Recd_CtrlRelay+6`; 该停可读 `pOper`/`action`/`buff`/`eveObj`。
#     **一个断点同时给三样**: 调用**发生了**(= 指令路径) + 入参 **pOper 是什么** + **动作方向**(action)。
#   ⚠ `action` 就是拉/合判据, 不是别的: `ptype BOOL` = `enum {FALSE=85, TRUE=170, OTHER=102}`,
#     而该函数头注释逐字写着 `action |__FALSE, 拉闸记录 |__TRUE, 合闸记录`, 函数体第一行据它选记录口
#     (`ST_SwOff == action ⇒ ID_RelayOff`, 即 301F0B0A 那条口)。
#   ⚠ `pOper` **不是本帧带来的**: 调用点前一行是 `Read_ParaData(ID_Operator, &oper[0])`,
#     即固件从**参数区**取存着的操作者代码。故 ④ 只证"非空", 证不了"与本帧操作者一致"。













def _relay_criteria(op):
    """5-9/5-10 的预设条目。

    ⚠ ④ 只证**入参确实被传进去**(pOper 非空), **不证值对不对** —— 固件取的是**参数区**里存着的
      操作者代码(调用点前一行 `Read_ParaData(ID_Operator, …)`), 不是本帧带来的那个; "与本帧一致"
      这半支要先把参数区写成已知值才谈得上, 本脚本手上没有那个已知值。
    ⚠ ⑤ 只在动作许可判定通过时才成立; 判定闭锁时本事件**按设计不该产生**, 那不算"没满足", 记未证。
    """
    ev = RELAY_EVENT[op]
    oad = _EVENT_REC_OAD.get(_event_code(ev))
    return {
        "①": "645 0x1C %s 受理后继电器命令状态落到本方向: g_RelayCmd[0] %s(AA80 直读)" % (ev, RELAY_CMD_DIR[op]),
        "②": "落库那次 action 指向『%s』: Recd_CtrlRelay 的 BOOL action = %s" % (ev, RELAY_ACT_TXT[op]),
        "③": "写库位置真走到 Recd_CtrlRelay 调用(TaskRecord.c:1253): %s 那一刻停在那儿" % ev,
        "④": "记录里的操作者代码非空(TaskRecord.c:1253 读 pOper; 固件取自参数区 ID_Operator, 非本帧带来)",
        "⑤": "每次成功%s落一条『%s』记录(%s): 判定通过时触发后最新一条的序号/时标推进" % (ev, ev, oad),
        "⑥": "动作许可判定与落库结果一致: 判定通 ⇒ 落库; 判定闭锁 ⇒ 不落库且 g_RelayBlk 置位(DL/T698 防误跳)",
        # 规范「事件记录」那一节的「最近 N 次」: 容量这一档在固件里就是 `NUM_Relay{Off,On}`
        #   = RELAY_REC_CAP(RecdData.h:142-145)。本条判它**封顶在容量上**且顶掉的是最早那条。
        "⑦": "最近 %d 次『%s』封顶在容量上: 连发 %d 回后该口条数停在 %d, 且第 %d 条(最早那条)"
              "被顶掉 —— 其序号不再是连发前那一个" % (RELAY_REC_CAP, ev, RELAY_REC_CAP + 1,
                                                  RELAY_REC_CAP, RELAY_REC_CAP),
    }




def relay_off_criteria():
    """5-9『拉闸』的预设条目。"""
    return _relay_criteria("拉")




def relay_on_criteria():
    """5-10『合闸』的预设条目。"""
    return _relay_criteria("合")




def n8txt(v):
    """AA80 读回的字节 → 打印文本(**读不到就明写"读不到"**, 不拿 0 冒充)。

    ⚠ 不加下划线: 脚本自己读回那个字节时(5-9/5-10 的 `g_RelayCmd[0]` 那一路)要用同一个字形,
      抄一份到脚本里就有了第二处, 两处迟早对不上。
    """
    return "读不到" if v is None else "0x%02X" % v




def gdb_bool(txt):
    """gdb 印出来的**三态布尔** → `True`/`False`; 读不懂(含 `OTHER`/`optimized out`/空) → `None`。

    认的形态: `TRUE`/`FALSE`(DWARF 带枚举名时 gdb 印这个) / `ST_SwOn`/`ST_SwOff` / `0xAA`/`0x55`
    / `170`/`85` / `1`/`0`。**读不懂返 `None`(没做成), 不猜** —— 拿"我看不懂"当"值是假"
      会造出假 FAIL。

    为什么非有不可: 本表 `g_RelaySta` 的类型是 `enum {FALSE=85, TRUE=170, OTHER=102}`
      (TaskRelay.h:30-59), Debug 配置的 DWARF 带着枚举名 ⇒ gdb 印**枚举名**而不是数字。
      ⚠ **不许拿 `gdb_ints` 顶**: `gdb_ints("TRUE")` 返回 `[]`, 而那看起来像"固件没给值"
      —— 同一个坑见 CLAUDE.md 调试链纪律 4(判据直接断言枚举名, 勿硬编码数字)。
    """
    s = str(txt if txt is not None else "").strip()
    if not s or "optimized out" in s or "No symbol" in s:
        return None
    up = s.upper()
    if "TRUE" in up and "FALSE" not in up:
        return True
    if "FALSE" in up:
        return False
    if "SWON" in up and "SWOFF" not in up:
        return True
    if "SWOFF" in up:
        return False
    nums = re.findall(r"0x[0-9a-fA-F]+|\d+", s)
    if not nums:
        return None
    return {0x55: False, 0xAA: True}.get(int(nums[-1], 0))   # ST_SwOff=FALSE=0x55 / ST_SwOn=TRUE=0xAA




def relay_act_ok(txt, op):
    """断点读回的 `action` 文本 → 「方向对不对」→ **三态**(解析交 `gdb_bool`, 这里只比方向)。"""
    got = gdb_bool(txt)
    if got is None:
        return None
    return got == (op == "合")







# ==================== 5-11『事件记录·负荷开关误动作』判据与证据(2026-09-17 建) ====================

#   命令与实测不符 ⇒ 记失败事件; 一致 ⇒ 正常、不误记; 操作方式/时标正确。
#   「待核」那半句(一致却记失败 ⇒ 核比对判据与去抖 / 看是否误判硬件反馈)落在判据⑤ 的文字里。
#
# ---- 判据链(源码 Application\TaskRelay.c; 行号逐条核过 `info line`, 命中地址一并记下) ----
#   :261-265 TaskRelay() 局部量: MSG msg; INT16U delay; INT8U newSta, oper[LEN_Operator];
#            BOOL recd, temp, stat;
#   :267 Is_PowerOff() 早退;  :271 只对 TAB_MeterSty.relay ∈ {TP_In, TP_Ex} 干活
#   :275-278 收 MSG_CtrlRelay ⇒ Upd_RelayCmd()
#   :282-284 645 0x1C 命令的下发判定: (g_PlcState 全 F 或低 4 位为 0) && Get_CompFlag(CMP_075Un, 4)==0xFF
#   :286-316 按 g_RelayCmd[0] 分派: 拉闸 SwOff_Pulse() / 合闸 SwOn_Pulse(); g_RelayFlg = 0xAA / 0x55
#   :320-355 继电器回读与联动记录: :328 recd ^= 0xFF; :329 Write_ParaData(ID_RelayRcd, …)
#            :334 Read_ParaData(ID_Operator, &oper[0]); :335 Recd_CtrlRelay(&oper[0], recd)
#            :337-340 if (FALSE == Get_RelayFail()) Recd_RelayFail(TRUE)
#            :341-346 g_FailStat[0]=0 复位并写回;  :348 / :352 g_RelayBlk = FALSE / TRUE
#   :407 g_RelayFlg <<= 1;                       ← **实测反馈移位**(三拍移位寄存器)
#   :409-415 分/合那一位的置位条件(电平型 rlychk == TP_LevelL/H 要 4/5 拍, 脉冲型要 1/5 拍)
#   :416-423 (g_RelayFlg & 0x07) 全 1 ⇒ g_RelaySta = ST_SwOn; 全 0 ⇒ g_RelaySta = ST_SwOff
#   :426-428 **比对段的判定**: (g_PlcState 全 F 或低 5 位为 0) && Get_CompFlag(CMP_075Un, 5)==0xFF
#            ⚠ 这里是 **5**, 而 :282-284 那条命令判定用的是 **4** —— 两个不同的位数, 别对调
#   :430-431 比对: ((cmd < ST_RelayOn) && (g_RelaySta == ST_SwOff)) ||
#                  ((cmd >= ST_RelayOn) && (g_RelaySta == ST_SwOn))
#   :432-460 **一致支**: 复位 g_CheckSec / g_CheckNum, 上报开关变位
#   :461-480 **不符支**: ++g_CheckSec >= TAB_RelayRep[0] ⇒ 复位计数, 再按 TAB_RelayRep[1] 限次
#            重发 MSG_CtrlRelay(并把 g_RelayFlg 重写成 0xAA / 0x55)
#   :484 temp = Get_RelayFail();                 ← **上一次记下的状态**
#   :485-497 if ((relay == TP_Ex) && (cmd >= ST_RelayOn)) {…} else {…}
#            ⚠ 本台 relay == TP_In(Config/MengXi/UserCfg.c:26-61 的 TAB_MeterSty) ⇒ **恒走 else**
#              ⇒ :498 那一句**每拍都到**
#   :498-499 **写库判定**: (Get_CompFlag(CMP_075Un, 4)==0xFF) && (Get_CompFlag(CMP_120Un, 4)==0x00)
#   :501-514 现算 stat 的四条规则(Flg = g_RelayFlg, 比的是**低 4 位**):
#              拉闸命令 && (Flg&0x0F)==0x00  ||  合闸命令 && (Flg&0x0F)==0x0F   ⇒ stat = TRUE (一致)
#              拉闸命令 && (Flg&0x0F)==0x0F  ||  合闸命令 && (Flg&0x0F)==0x00   ⇒ stat = FALSE(不符)
#              低 4 位是"混合态"(移位还没走满)                                  ⇒ stat = temp(沿用)
#   :515 if (stat != temp)                        ← 只有"状态翻了"才记
#   :517-519 if (((cmd >= ST_RelayOn) && (TAB_Function.againrcd == TRUE)) || (g_FailStat[0] < 2))
#   :521 Recd_RelayFail(stat);                     ← **写库调用点 @0x2ce38**(判据的落点)
#   :523-525 if (++g_FailStat[0] > 3) g_FailStat[0] = 2;
#   :527-528 Fetch_CRC(&g_FailStat[0], …) + Write_ParaData(ID_FailStat, …)
#   :533-635 状态机: newSta = g_RelayCmd[0] 之后按 cmd 分派 —— **没有 case ST_RelayOn**
#            ⇒ default: break(即"合闸"这个命令值不产生任何继电器动作);
#            :635 只在值变了时才写回 ID_RelayCmd
#   :1277-1289 Upd_RelayCmd(): CRC 不过 / 值为 ST_Error0(0) / >= ST_Error1 ⇒ **从参数区重读**
#   :1308-1325 Get_RelaySta(): 前半段全注释掉, **正文就是 `return g_RelaySta;`**
#   :1337-1358 Get_RelayFail(): 先 Check_CRC(g_FailStat) 不过或值 > 3 ⇒ 从参数区重读;
#            末了 if (g_FailStat[0]==1 || ==3) return FALSE; else return TRUE
#            ⇒ **temp 是"参数区那一份"的反映 —— 注入 g_FailStat 骗不到它**(每秒复检)
#   ---- 落库那一头(Application\TaskRecord.c; 行号逐条核过 `info line`) ----
#   :1292 布局注释: 时间.6 + 时间.6 + 开关状态.1 + 事件前正反向有功总电能.10 + 事件后正反向有功总电能.10
#   :1294 Recd_RelayFail(BOOL end) —— ⚠ 这一行 `info line` 说 **contains no code**, 不能作断点
#   :1299 if (TRUE != Read_RecdData(ID_RelayFail, &buff[0], 1, 0, LEN_RelayFail)) return FALSE;
#   :1303-1317 **有头无尾守卫**: 上一条"开始时刻月日有效 && 结束时刻月日为空" ⇒ 只许 end == TRUE;
#            否则(空表 / 上一行完整) ⇒ 只许 end == FALSE。两支都不满足 ⇒ 直接 return FALSE
#            (**一个字都不写**, 但调用方 :523 那个 ++ 照样发生)
#   :1318-1337 「记录开始」支(end == FALSE):
#              :1320 Set_Data(&buff[33], 0x00, 20);   :1321-1322 事件对象写入
#              :1326 Get_MeterTime(&buff[0]);        :1327 Set_Data(&buff[6], 0x00, 6)
#              :1328 buff[12] = (TRUE==Get_RelaySta())? 0: 1;   ← **操作后开关状态**
#              :1329 Set_Data(&buff[23], 0x00, 10)
#              :1330-1332 (Read_CurkWh→buff[13]) && (Read_CurkWh→buff[18]) && Write_RecdData(…, 0, 53, 0)
#              ⇒ :1330 = **「记录开始」支那条写库语句的首行 @0x1ec40**(真 Write_RecdData
#                 是 :1332 那一句 = **@0x1ec70**, 中间夹两次 Read_CurkWh; 任一失败就在
#                 @0x1ec84 提前 return、一个字都不写 ⇒ **断点命中 ≠ 已写库**。
#                 ⚠ 断点只能打 :1330 —— 行表里 :1332 **无条目**, 见上面「不能作断点」那条注)
#   :1339-1356 「记录结束」支(end == TRUE):
#              ⚠ :1341 那句"清 buff[33..52]"是**注释掉的** ⇒ 这一支不动事件对象区
#              :1342-1343 事件对象; :1347 Get_MeterTime(&buff[6])
#              :1348-1350 (Read_CurkWh→buff[23]) && (Read_CurkWh→buff[28]) && Write_RecdData(&buff[6], 6, 47, 0)
#              ⇒ :1348 = **「记录结束」支那条写库语句的首行 @0x1ecb8**(真 Write_RecdData
#                 是 :1350 那一句 = **@0x1ecea**, 失败分支 @0x1ecfe; 同上, 命中 ≠ 已写库)
#   ⇒ **恢复不新开一行**: 「记录结束」只从 buff[6] 起写 47 字节 ⇒ 是把结束时刻补进**上一行**。
#     故"两笔" = 序号推进 1 + 旧行的结束时刻从(未结束)变成注入那一刻。
#   :1268-1273 Recd_CtrlRelay 要**六个** Read_CurkWh(正/反向 + Q1..Q4)全成 —— 那是 Recd_RelayFail
#            这两个的**超集** ⇒ 5-9/5-10 记得成的表, 本项这两个也读得成。
#
# ---- 本台事实(2026-09-17 离线核: 源码 + `info line`/`info scope`/`ptype /o`; 无一处靠猜) ----
#   · 台面交流 0V ⇒ 实测反馈永远"分闸"(`g_RelayFlg` 低 4 位恒 0x00), 而命令可以是"合闸"
#     ⇒ 看上去天然满足"命令≠实测"。**但它造不出来**: 命令得先发得出去, 而 :282-284 那条命令判定要
#     `Get_CompFlag(CMP_075Un, 4) == 0xFF`, 75%Un 在本台是 0V ⇒ **恒关着** ⇒ 帧通道下 645 0x1C
#     连 g_RelayFlg 都改不动。这就是"非用注入不可"的结构性理由(与 5-2 的 g_PowP 恒 0、
#     5-3 的抬压同类): **不是"证不了", 是触发通道缺一条**。
#   · 三处"电压窗口"判定用的是同一个量的**不同位数**: :282-284(命令判定, 4 位) / :426-428(比对判定, 5 位)
#     / :498-499(写库判定, 4 位, 且要 120%Un 那一位为 0)。
#     ⇒ 停 :498 一处把 `g_CompFlg[2]` 的**低 4 位**置 1、`g_CompFlg[3]` 的低 4 位清 0:
#         · `Get_CompFlag(CMP_075Un, 4)` 看低 4 位 ⇒ 0x0F == 掩码 ⇒ 返 0xFF ⇒ 写库判定开 ✓
#         · `Get_CompFlag(CMP_075Un, 5)` 看低 5 位 ⇒ 0x0F ≠ 掩码 ⇒ 返 0xAA ⇒ **比对判定仍关着**
#           ⇒ :463 那一次重发与 `SwOn_Pulse()` **不会发生**(这是本项注入的一个**结构性安全界**:
#             只开低 4 位, 不是"顺手把整个字节铺满"。铺满会打开比对判定, 那才会真的动继电器。)
#     · 这两处写进的是**全局 RAM**, 而 `g_CompFlg` 由 `Cmp_CompFlag` 每秒按实测量重算
#       ⇒ 注入**只活到下一次刷新(≤1s)**; 但"停住 → 注入 → 落库"在**同一拍内**走完, 够用。
#       ⇒ 本项**一个字节的参数区都不碰**。
#   · `TAB_Function.againrcd == TRUE`(Config/MengXi/UserCfg.c:67, 注释原文: 内置表合闸时误动记录:
#     FALSE=不重复; TRUE=重复) ⇒ :517-519 那个限次判定对**合闸方向**恒放行
#     (`(cmd >= ST_RelayOn) && againrcd` 那一支为真), 不受 `g_FailStat[0] < 2` 约束。
#     ⚠ 这就是把命令方向钉在**合闸**的结构性理由: 拉闸方向只剩 `g_FailStat[0] < 2` 一条路,
#       而 :523-525 每记一次就 ++ ⇒ 交替注"不符/一致"时第二条"不符"会被限次判定挡掉。
#       代价如实写在判据⑥ 的文字里: :501-514 那四条规则**只走到合闸方向那两条**。
#   · 命令值取 `ST_RELAY_ON = 8`(TaskRelay.h:30-59 的枚举)—— 它是**唯一**既 ≥ ST_RelayOn
#     (满足 :430-431 与 :501-514 的 `cmd >= ST_RelayOn`)、又**不会真的动继电器**的值:
#     :533 那个状态机 switch 里**没有 case ST_RelayOn** ⇒ default: break ⇒ 不发脉冲;
#     且 newSta == g_RelayCmd[0] ⇒ :635 那句写回也不执行。⇒ 注入 8 是**旁路**。
#   · 注入 `g_RelayCmd[0]` 靠得住: 它坏了 g_RelayCmd 的 CRC ⇒ 下一次 `Upd_RelayCmd:1279-1288` 从参数区
#     重读 ⇒ 值自己回去(那一步只在收到消息时才跑, 所以本次注入在此之前一直有效)。
#   · `Get_RelaySta()` 的正文就是 `return g_RelaySta;` ⇒ :1330 那一停读全局量 `g_RelaySta` 就是
#     :1328 那一位用的值(同一个 tick, 中间没有写点)。它是枚举型 ⇒ 必须用 `gdb_bool` 判读。
#   · ⚠ **不注入 `g_FailStat`**: :484 的 `Get_RelayFail()` 拿 `Check_CRC` 复检它, 注入的字节过不了
#     那道校验 ⇒ 当场被参数区那一份覆盖 ⇒ 骗不到 `temp`。**没有任何必要去碰参数区。**
#
# ---- 顺序为什么承重: 有头无尾守卫(:1303-1317) ----
#   读出的上一条记录: 开始时刻月日有效 && 结束时刻月日为空 ⇒ **该行未结束**, 此时只许 end == TRUE
#   (把尾巴补上); 否则只许 end == FALSE(开新行)。
#   ⇒ 段必须 **不符 → 一致 → 不符 → 一致** 交替, 且**末段停在「记录结束」**: 跑完记录完整、
#     `g_FailStat[0]` 停在偶数(= temp 真, 即"无故障"), 下一次跑仍是干净的起点。
#   ⚠ 与 5-2 不同: 本项**不需要**先探基线有没有悬空行 —— 归位那两段(先"不符"后"一致",
#     `RFL_INJ_DIFF` / `RFL_INJ_SAME`)在任何基线下都收敛到"无悬空行 + temp 为真", 逐条推过:
#       · 基线有悬空行 + temp 真  → "不符"被守卫拒(不写, 但 :523 的 ++ 照样发生 ⇒ temp 翻假),
#                                  接着"一致"把悬空行的尾巴补上;
#       · 基线有悬空行 + temp 假  → "不符"两者相同 ⇒ 不调; 接着"一致"补完;
#       · 基线空/完整 + 任一 temp → 最坏是多写一对**完整**的记录, 不留悬空行。
#     (逐条按 :1303-1317 / :501-514 / :515 / :523-525 推的; 这也是"第一段是 DIFF 而不是 SAME"的理由。)
#
# ---- 触发通道: 本项**只有注入**(CLAUDE.md「触发也有两个通道」) ----
#   停 `:498` 一次写四样: `g_CompFlg[2] |= 0x0F`(开写库判定) / `g_CompFlg[3] &= ~0x0F`(关 120%Un 那一位)
#   / `g_RelayCmd[0] = 8`(命令=合闸) / `g_RelayFlg = 0x0F`(实测=合闸) 或 `0x00`(实测=分闸)。
#   判定体随后**自己**走完 :501-514 现算 → :515 比对 → :521 调 Recd_RelayFail → 落库。
#   除了进厂内与读记录, 一个帧都不发。
#
# ---- ⚠ 本项**未证**的两半支(如实写进 details, 不许拿"另一种观测过了"去顶) ----
#   ① 「真电压下硬件反馈不跟随」—— 本台交流 0V, `g_RelayFlg` 恒分闸、75%Un 窗口常闭,
#      "命令 vs 实测不符"这个状态是**注入造出来的**。要证须把台面电压加到 ≥75%Un(本台 ≈165V),
#      让开关状态**真的**与命令不符。
#   ② 「拉闸方向」那两条规则(:501/:506)与 :461-480 那半支限次重发 —— 见上(`againrcd == TRUE`
#      只对合闸方向免掉 `g_FailStat[0] < 2`)。要证须先把参数区的 againrcd 改成 FALSE(动参数区)。
#
# ---- 副作用 ----
#   **不碰参数区、不发表钟动作、不改表钟**。跑完表留下**两到三条**负荷开关误动作记录(那是要证的
#   产物), 台面停在**厂内态**, 收尾由 `scripts/_restore_all.py` 收拾。**不碰** clear_meter/clear_event。
#   ⚠ 固件自己会在每次 `stat != temp` 时 `++g_FailStat[0]` 并**写回参数区**(:523-528)——那是
#     "上一次记下的状态"的**持久**值。末段停在「记录结束」⇒ 跑完它停在**偶数**(0 或 2, 即 temp 真);
#     具体是 0 还是 2 取决于起点, 脚本在最末一段的 `at_vals` 里如实记下。
#     `_restore_all.py` 不还原它(它不在那 6 步里) —— **照实说明, 不悄悄过**。
EVENT_CODE_RELAY_MALFUNCTION = _objects698.EVENT_CODE_RELAY_MALFUNCTION


RELAY_FAILURE_RECORD_COLUMNS = _objects698.RELAY_FAILURE_RECORD_COLUMNS


















RFL_REC_CAP = RELAY_REC_CAP     # 该口容量(条) = RecdData.h:142 `NUM_RelayFail` 10u



_RFL_WIN = (("g_CompFlg[2]", "g_CompFlg[2] | 0x%02X" % RFL_CMP_MASK),
            ("g_CompFlg[3]", "g_CompFlg[3] & ~0x%02X" % RFL_CMP_MASK))


RFL_INJ_DIFF = _RFL_WIN + (("g_RelayCmd[0]", str(RFL_CMD_ON)),
                           ("g_RelayFlg", "0x%02X" % RFL_FLG_OFF))    # 命令=合闸, 实测=分闸 ⇒ 不符


RFL_INJ_SAME = _RFL_WIN + (("g_RelayCmd[0]", str(RFL_CMD_ON)),
                           ("g_RelayFlg", "0x%02X" % RFL_FLG_ON))     # 命令=合闸, 实测=合闸 ⇒ 一致




def rfl_inject_allow():
    """本子项要注入的表达式名字 —— 脚本构造会话时喂 `inject_allow=`(库**不替脚本开会话**)。

    由 `RFL_INJ_*` 两表单点导出(去重、保序)。白名单**精确匹配符号名**、事后补不了,
    所以这里多写一个名字的代价是"写不进去", 少写一个的代价是"调用期当场抛"。
    """
    out = []
    for _t in (RFL_INJ_DIFF, RFL_INJ_SAME):
        for _e, _v in _t:
            if _e not in out:
                out.append(_e)
    return tuple(out)




def relayfail_criteria():
    """5-11 的**预设条目**。测试前定死。

    拆分说明(每条都答得出 falsify, 见 `relayfail_roundtrip` 内各 add 的 falsify):
      · ① / ② 拆开 —— 「不符」与「一致」是**两条独立的写库路径**(TaskRecord.c:1330 与 :1348)。
        合成一条的话, 一个"只会记开始、结束那半根本不通"的固件照样记"满足"。
      · ③ 时标单列 —— "落没落库"与"落进去的时刻对不对"是两件事: 固件若把 Get_MeterTime 写到
        错偏移, 前两条照样绿。
      · ④a / ④b 拆开 —— `Recd_RelayFail` **没有操作者字段**(布局见 TaskRecord.c:1292:
        时间 + 时间 + **开关状态.1** + 电能), 所以规格里「操作方式正确」那一列的可核对项只有
        `buff[12]`。④a 问"它写的是实测状态还是本帧命令"(本次两者相反 ⇒ 分得开);
        ④b 问"那一位的 0/1 与规范的合/分同向"。④b 拿 `:1328` 那一句(被验对象自己)当定义
        ⇒ 两边同源, 声明本台不可证(要 ≥75%Un 造出真的合闸态), **不是**把它从账上抹掉。
        ⚠ 与 5-9/5-10 的 `Recd_CtrlRelay` 不同 —— 那一支才有 `pOper`。
      · ⑤ 一致时不误记 —— 否定期望那一条(判据⑤ 的出处就是规格「待核」那半句: 一致却记失败 ⇒
        核比对判据与去抖 / 看是否误判硬件反馈)。它同时钉住 `:515` 那个 `stat != temp` 与
        `:2004-2006` 那类去抖复位 —— 否则一致状态每拍都在记。
      · ⑥ 现算值 —— 规格写的是"命令与实测不符"; 而固件判的是 `:501-514` 那四条**现算规则**
        (输入 = 命令 + `g_RelayFlg` 低 4 位 + 上一次的 temp), 不是直接比 `g_RelaySta`。
        这一条把这两者的差钉住: 在 :521 读回的 `stat` 必须与按四条规则现算的值相同。
        ⚠ **本台只走合闸方向那两条**(:502/:511) —— 拉闸方向那两条(:501/:506)要 `againrcd == FALSE`
          或 `g_FailStat[0] < 2` 才走到, 见段头「未证」。这一条**不覆盖**拉闸方向。
    """
    return {
        #   2026-09-18 改口径: 「:1330/:1348 写库位置被执行」是**过claim** —— 那两个断点是写库
        #   **语句的首行**(真调用 @0x1ec70/@0x1ecea 在其后), 任一 Read_CurkWh 失败就提前
        #   return、一个字都不写, 而断点已经停过 ⇒ 落库与否**只认串口侧**。
        "①": "命令与实测**不符** ⇒ 落一笔失败事件(走 Recd_RelayFail 的「记录开始」支): "
              "串口侧该口序号推进 1、且新行的结束时刻为空 —— **落库与否只认串口侧这一条**; "
              "白盒停 断[C] TaskRecord.c:1330 只证走到那条写库语句的首行(真写调用 @0x1ec70 "
              "在其后, 两次 Read_CurkWh 任一失败就提前 return, 而断点已经停过)⇒ "
              "**命中 ≠ 已写库**",
        "②": "命令与实测**一致** ⇒ 落「恢复」一笔(走「记录结束」支; 白盒停 断[D] :1348 "
              "同样只证走到那条写库语句的首行 —— **命中 ≠ 已写库**), 把结束时刻补进"
              "**上一行**(序号不推进 —— 结束不新开一行; 落库认串口侧读回)",
        "③": "两笔的时标 == 当时表钟(「记录开始」支的时刻在行首 buff[0..5], "
              "「记录结束」支的时刻在 buff[6..11])",
        "④a": "「操作后开关状态」写库那一刻 buff[12] 与**固件当时的开关状态量**同向: 本次命令=合闸、"
               "实测=分闸, 而写进去的那一位与 `g_RelaySta`(连同 `g_RelayFlg` 低 4 位)所指的分闸"
               "状态一致 —— 写反 / 写错偏移 / 沿用上一笔都报这里",
        "④b": {"text": "①那一位的 0 / 1 与规范定义的「合 / 分」同向; ②固件认定的开关状态 == "
                        "开关的物理位置(记录里那一列要反映的是实际位置)",
               "unprovable": "本台 0V ⇒ 两个都分辨不了: ⓵实测只有「分」这一种(`g_RelayFlg` 恒分闸、"
                             "75%Un 窗口常闭), 拿不到一个真的「合」去对拍, 0/1 的指向无从分辨 —— "
                             "本台只有 `TaskRecord.c:1328` 那一句 `(TRUE==Get_RelaySta())? 0: 1` 可看, "
                             "而它正是被验的对象; ⓶本台没有开关位置的独立读数(判据拿的 `g_RelaySta` "
                             "就是固件自己那一份), 要证须接到辅助触点/开关位置反馈。"
                             "两条都要 ≥75%Un(本台 ≈165V) 才谈得上"},
        "⑤": "命令与实测**一致**时不误记: 那一段里写库调用点(:521)**不被走到**, 记录一条都不新增。"
              "查不过时应核比对判据与去抖 —— 一致却记失败就是这里报出来的",
        "⑥": "判据不是直接比 g_RelaySta, 而是 :501-514 那条现算规则: 在 :521 读回的 `stat` 必须与按"
              "「命令 + g_RelayFlg 低 4 位」现算的值相同, 且那一次走的是**合闸方向**那两条规则"
              "(:502/:511)—— **拉闸方向那两条(:501/:506)本台未走**(要 againrcd==FALSE 或"
              " g_FailStat[0] < 2, 见段头「未证」); 低 4 位是混合态时固件沿用 temp 那一路也未走",
        # 规范「事件记录」那一节的「最近 N 次」: 容量这一档在固件里就是 `NUM_RelayFail`(=10)
        "⑦": "最近 %d 次『负荷开关误动作』封顶在容量上: 连造 %d 回后该口条数停在 %d, 且第 %d 位"
              "那条(最早)被顶掉 —— 其序号与发生时刻不再是连造前那一对"
              % (RFL_REC_CAP, RFL_REC_CAP + 1, RFL_REC_CAP, RFL_REC_CAP),
    }




def read_relayfail_rows(ser, positions=(1, 2, 3), chip=None, wait=3.0, quiet=False):
    """读 负荷开关误动作 第 1/2/3 条(1=最新) → `{pos: row|None}`; 每行自打印一行摘要(quiet 关掉)。

    列选 = 序号 + 发生时刻 + 结束时刻(`RELAY_FAILURE_RECORD_COLUMNS`)。记录布局与掉电不同(发生时刻 @buff[0..5],
    结束时刻 @buff[6..11]), 但**三个列 OAD 与 5-3 完全一样**(同一张事件记录表项), 所以
    `read_event_ud`/`event_row3`/`rcsd` 直接复用, 只是编码与列选组合换了。
    """
    out = {}
    for p in positions:
        ud = read_event_ud(ser, EVENT_CODE_RELAY_MALFUNCTION, pos=p, rcsd=rcsd(*RELAY_FAILURE_RECORD_COLUMNS), chip=chip, wait=wait)
        row = event_row3(ud) if ud else None
        out[p] = row
        if not quiet:
            # ⚠ 四种"读不出"必须分清(5-3 实踩的同一处): DAR 打回 / 记录区为空 / 解不出行 / 真静默。
            #   混成一句会把**固件状态错**说成"表里没记录"。
            if row is None:
                runlog.emit("text", "   [读回] 负荷开关误动作 pos%d: %s"
                      % (p, _rec_none_reason(ud, "负荷开关误动作")), channel='A')
            else:
                runlog.emit("text", "   [读回] 负荷开关误动作 pos%d: 序号=%s 发生=%s 结束=%s"
                      % (p, row["seq"], row["t_start"] or "-", row["t_end"] or "(未结束)"), channel='A')
    return out




def relayfail_list_state(ser, chip=None, wait=3.0):
    """负荷开关误动作记录表的状态 → `"empty"` / `"has"` / `None`(读不成)。

    ⚠ **非有不可**: 本项**从来没跑过**, 0x2B 这张列表在跑之前**很可能是空的** —— 而空表的应答
      与 5-2/5-3 那两张"已经有记录"的表**长得不一样**: `event_row3` 对空列表同样返回 `None`,
      与"DAR 打回 / 静默"混在一起。基线那一步若把"空表"读成"读不出"就会**整体中止**,
      现象是"本项没做成", 而那看起来像固件问题。
    判据是**记录条数**(`ud_record_count`), 不是"应答是不是 `85 03` 开头"(2026-09-17 收紧):
      "`85 03` 却解不出行"里其实挤着两种情形 —— **真 0 条**(空表)与**有条数却解不出行**(协议侧
      真问题), 把它们都叫"空表"就是把一个故障说成"本来就没有"。条数只认 `85 03` 里的那一个字节,
      读不出 / DAR 打回 / 别的应答一律 `None`(不猜)。
    """
    ud = read_event_ud(ser, EVENT_CODE_RELAY_MALFUNCTION, pos=1, rcsd=rcsd(*RELAY_FAILURE_RECORD_COLUMNS), chip=chip, wait=wait)
    n = ud_record_count(ud)
    if n is None:
        return None
    if n == 0:
        return "empty"
    return "has" if event_row3(ud) is not None else None




def rfl_top(by):
    """按序号归位后的 `{seq: row}` → 当前**最大序号**; 空表记 `0`(记录区还没开时的起点)。"""
    return max(by) if by else 0




def rfl_stat_expect(cmd_txt, flg_txt, temp_txt=None):
    """`g_RelayCmd[0]` / `g_RelayFlg` 的 gdb 文本 → 固件**应当**算出的 `stat`; 读不懂 → `None`。

    就是 `TaskRelay.c:501-514` 那四条规则(比的是 `g_RelayFlg & RFL_FLG_MASK`), 低 4 位是混合态时
    固件沿用 `temp` —— 那时只有 `temp_txt` 给得出来才答得出, 否则返 `None`(不猜)。
    ⚠ 纯函数, 离线可自检(见 `_relayfail_checks`)。判据⑥ 的期望值由它算, **不许在调用处内联** ——
      否则"算式写错了"与"固件不按算式走"在账本里长得一样。
    """
    c = gdb_ints(cmd_txt)
    f = gdb_ints(flg_txt)
    if not c or not f:
        return None
    cmd = c[0]
    win = f[0] & RFL_FLG_MASK
    if (cmd < RFL_CMD_ON and win == RFL_FLG_OFF) or (cmd >= RFL_CMD_ON and win == RFL_FLG_ON):
        return True                                   # 命令与实测一致
    if (cmd < RFL_CMD_ON and win == RFL_FLG_ON) or (cmd >= RFL_CMD_ON and win == RFL_FLG_OFF):
        return False                                  # 命令与实测不符
    return gdb_bool(temp_txt)                        # 混合态: 固件沿用 temp(读不到就 None)




def relayfail_roundtrip(ser, wb=None, wb_waived=False, wait=3.0, neg_window=4.0,
                        settle_timeout=12.0, hit_timeout=60.0,
                        bp_judge=None, bp_call=None, bp_wrs=None, bp_wre=None,
                        judge_vars=(), call_vars=(), wrs_vars=(), wre_vars=()):
    """5-11 全流程 + 判据(库内单点, 脚本不留): 归位 → 一致(否定) → 不符 → 一致 → 不符 → 末段一致。

    **四个断点与四组变量由脚本递进来**(库里**不留第二份**)—— 这是承重约定, 不是风格:
    `scripts/_check_anchors.py` 只扫**脚本**里的 `BP_*`/`VARS_*`, 断点写进库里那条路它看不见
    (5-3 的 `LP_BP_*` 就是这么留下的盲区: 判定全绿, 而"停在哪一行"没人核过)。

      `bp_judge`  `TaskRelay.c:498` 写库判定那一句 @0x2cda8 —— **注入停靠点**
                  该停 `stat` 还没活(`:501` 才起)⇒ `judge_vars` **不许收 `stat`**;
                  `temp` 可读(0x2cda8-0x2ce20 ✓), 其余用全局量。
      `bp_call`   `:521` Recd_RelayFail 调用点 @0x2ce38(`stat` 可读 ✓)
      `bp_wrs`    `TaskRecord.c:1330` 「记录开始」写库位置 @0x1ec40(`buff` 可读 ✓)
      `bp_wre`    `TaskRecord.c:1348` 「记录结束」写库位置 @0x1ecb8(`buff` 可读 ✓)
      ⚠ `TaskRecord.c:1294`(函数定义行)/:1332/:1339/:1350 四行 `info line` 说 **contains no code**,
        **不能作断点** —— 抄下来 gdb 照样停得住、变量照样"读得出", 读回来却是别处的现场。
      ⚠ `end` 这个形参在两个写库位置的 PC 区间里**没有位置**(死了)⇒ **不许**放进
        `wrs_vars`/`wre_vars`。

    **触发通道**: 本项**只有注入**(见段头 —— 命令判定与写库判定都吃 75%Un, 而本台 0V ⇒ 恒关)。

    **白盒动作**(库不 import swdbg, 会话由脚本持有, 这里只收回调):
      `wb = {"inj": partial(GD.inject_hit, g), "miss": partial(GD.inject_miss, g)}`
      · 归位①·不符: 停 :498 注"命令=合闸·实测=分闸", 等 :521(读调用点)              —— 参考
      · 归位②·一致: 停 :498 注"命令=合闸·实测=合闸", 等 :1348(可能把悬空行补完)      —— 参考
      · 一致·否定:  停 :498 注"一致" ⇒ :521 **不该**被走到                           —— ⑤
      · 不符:       停 :498 注"不符" ⇒ 等 :521(读 stat / 命令 / g_RelayFlg)          —— ⑥
      · 一致:       停 :498 注"一致" ⇒ 等 :1348(「记录结束」写库位置)                   —— ②
      · 不符·二次:  停 :498 注"不符" ⇒ 等 :1330(「记录开始」写库位置, 读 buff/状态)      —— ① ④
      · 一致·末段:  同上再走一趟, 跑完记录完整、g_FailStat[0] 停在偶数               —— ②

    **顺序是承重的**(有头无尾守卫 TaskRecord.c:1303-1317): 必须 不符 → 一致 → 不符 → 一致,
    且**末段停在「记录结束」**(见段头那段逐条推导)。

    **记录行怎么变**(串口侧的形状): 「记录结束」**不新开一行**, 是把上一行的结束时刻补上
    (:1348 只从 buff[6] 起写 47 字节); 「记录开始」才新开一行(:1330 写全行, 结束时刻为空)。
    故"两笔" = **序号推进 1 + 旧行的结束时刻从 (未结束) 变成注入那一刻**。

    **厂内态是前置**(与 5-3/5-2 同一处): `CMD_GetRequestRecord` 照样过 `Chk_SafeMode`, 不在厂内态时
    事件记录 OI 全落 `DAR_MatchAuth` ⇒ **每条读回都被 20 打回**, 而现象是"帧完全合法、应答照回、
    负载里是 `00 14`", 与"表里没记录"长得一样。故本函数**自己进厂内**且**不退** —— 退厂内是
    `_restore_all.py` 第 [5a] 步的事, 必须排在拨钟/合闸/复核之后。

    **本函数不碰参数区、不发表钟帧、不改表钟**; 跑完表留下**两到三条**负荷开关误动作记录(那是要证的
    产物), 台面停在厂内态, 收尾由 `scripts/_restore_all.py` 收拾。**不碰** clear_meter / clear_event。

    返回 `(recs, details, scope)` —— 与 3-1/3-2/5-2/5-3/4-7 同形: **`scope is None` = 半途中止**
    (结构信号, 别让脚本去嗅文案)。**本函数不总结论** —— 判定只有 `common/judge.py` 一处。
    """
    runlog.emit("text", "\n===== 5-11 负荷开关误动作: 归位 → 一致(否定) → 不符 → 一致 → 不符 → 末段一致 → 698 读回 =====", channel='A')
    recs = []

    # 进厂内: **读记录同样受 Chk_SafeMode 管**(见 docstring) —— 缺了这一步整种观测读空。
    app_ops.decoded(Meter.attach(ser).enter_factory())

    def add(label, ok, why, crit=None, falsify=None, obs=judge.SERIAL):
        """`ok` 三态: True 达成 / False 观察到不对 / **None 没做成**(没命中、没读到)。"""
        recs.append(rec(label, ok, why, crit=crit, obs=obs, falsify=falsify))
        runlog.emit("text", "   [%s] %s —— %s" % ({True: "PASS", False: "FAIL", None: "TBD"}[ok], label, why), channel='A')

    # 断点观测接线: 没有会话时六次注入全不做(注入没有可降级的黑盒替身), 但**要说全**。
    wb = wb or {}
    inj, miss = wb.get("inj"), wb.get("miss")
    have_wb = inj is not None and miss is not None
    if not have_wb and not wb_waived:
        runlog.emit("text", "   !! 本次无调试会话 → 断点观测(白盒)整体**未做**; 本次范围 = 仅黑盒"
              "(对外行为可判, 内部现算规则 / 两条写库路径 / 开关状态位未取证 —— "
              "见 CLAUDE.md「凭什么算「真实测试」·两种观测」)", channel='A')
    elif not have_wb:
        runlog.emit("text", "   -- 本次**用户指定**只做黑盒(串口观测) ⇒ 断点观测(白盒)按指定不做(J 列须记明本次范围)", channel='A')

    # ---- 基线 ----
    t0 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
    rows0 = read_relayfail_rows(ser, (1, 2, 3), wait=wait)
    lst0 = None
    if rows0.get(1) is None:
        # 空表与"读不成"必须分清(见 `relayfail_list_state` 的 ⚠): 空表是**正常起点**, 不是中止理由。
        lst0 = relayfail_list_state(ser, wait=wait)
        if lst0 is None:
            why = ("表钟或负荷开关误动作记录读**不成**(表钟=%s; 最新一条 的读回既不是「有行」也不是"
                   "「空表应答」)⇒ 基线无对照, 中止" % t0)
            runlog.emit("text", "   !! %s" % why, channel='A')
            return [rec("基线读取 ⇒ 中止", None, why, obs=judge.SERIAL)], [why], None
    by0 = rows_by_seq(rows0)     # 同形复用(它只碰 r["seq"], 无子项色彩; 本仓已另有 lp_rows_by_seq, 不再添第三份)
    seq0 = rfl_top(by0)
    _sh0 = ("记录区当前为空" if rows0.get(1) is None
            else "序号=%s 发生=%s 结束=%s" % (seq0, rows0[1]["t_start"] or "-",
                                             rows0[1]["t_end"] or "(未结束)"))
    runlog.emit("text", "   基线: 表钟=%s | %s" % (t0, _sh0), channel='A')
    add("参考: 基线形态(记录区空 / 最新一条是否有头无尾 —— 归位那两段在任何形态下都收敛)",
        None, _sh0)

    # ---- 归位① / 归位②(见段头: 两段收敛到「无悬空行 + temp 为真」) ----
    r_h0 = r_h1 = None
    if have_wb:
        r_h0 = inj(bp_judge, RFL_INJ_DIFF, watch=bp_call, watch_vars=call_vars,
                   at_vars=judge_vars, timeout=settle_timeout,
                   label="断[A] 归位①: 停 %s 注入 命令=合闸·实测=分闸(不符) ⇒ 等 %s"
                         "(注入前那一停读回 temp / g_FailStat[0], 那是基线的「上一次记下的状态」)"
                         % (breakpoint.text(bp_judge), breakpoint.text(bp_call)),
                   crit=None,
                   falsify="命令与实测不符也不进比对 ⇒ 走不到 %s(即便如此, 归位仍然成立)" % breakpoint.text(bp_call))
        _h0v = (r_h0.get("at_vals") or {}) if r_h0 is not None else {}
        runlog.emit("text", "      断[A] 归位①: ok=%s | %s" % ((r_h0 or {}).get("ok"), (r_h0 or {}).get("detail")), channel='A')
        runlog.emit("text", "      注入前那一停读到: %s" % _h0v, channel='A')
        add("参考: 归位①(注入 命令=合闸·实测=分闸) —— 基线 temp=%s / g_FailStat[0]=%s / "
            "g_RelayFlg=%s" % (_h0v.get("temp"), _h0v.get("g_FailStat[0]"), _h0v.get("g_RelayFlg")),
            None, "命中=%s(命中 ⇔ 基线 temp 为真 ⇒ 这一段真的调了一次 Recd_RelayFail)"
                  % ((r_h0 or {}).get("ok"),))
        r_h1 = inj(bp_judge, RFL_INJ_SAME, watch=bp_wre, watch_vars=wre_vars,
                   at_vars=judge_vars, timeout=settle_timeout,
                   label="断[A] 归位②: 停 %s 注入 命令=合闸·实测=合闸(一致) ⇒ 等「记录结束」"
                         "写库位置 %s(把可能的悬空行补完; 基线本来就干净时这一段等不到, "
                         "那不是失败)" % (breakpoint.text(bp_judge), breakpoint.text(bp_wre)),
                   crit=None,
                   falsify="基线有悬空行而「记录结束」支仍走不到 ⇒ 不会停到 %s" % breakpoint.text(bp_wre))
        runlog.emit("text", "      断[A] 归位②: ok=%s | %s" % ((r_h1 or {}).get("ok"), (r_h1 or {}).get("detail")), channel='A')
        add("参考: 归位②(注入 命令=合闸·实测=合闸)", None,
            "命中=%s; %s" % ((r_h1 or {}).get("ok"), (r_h1 or {}).get("detail") or "-"))
    else:
        add("参考: 归位(不符 → 一致 两段)", None, "没有调试会话(或用户指定只做黑盒)⇒ 本次没做")

    # ---- ⑤ 一致时不误记(否定期望) ----
    # ⚠ 为什么这一段**必成立**: 归位那两段之后 temp 恒为真(逐条推过, 见段头), 而"命令=合闸·实测=合闸"
    #   ⇒ :501-514 现算 stat = TRUE == temp ⇒ :515 那一支不进 ⇒ :521 走不到。若它**照样被走到**,
    #   那就是"一致却记失败"—— 正是规格「待核」那半句要查的形态。
    # ⚠ ⑤ 的**比较基准取在此刻这一读回**, 不是基线 `seq0` —— 归位① 在"基线 temp 为真"时
    #   会**合法地**落一笔「记录开始」把序号推进一格(归位那两段的读数即证据), 拿基线比会恒判
    #   "序号推进 ⇒ 一致时也记失败", 而固件根本没在一致时记过(2026-09-21 首跑实测: 序号 10 → 11,
    #   新行发生=08:54:41 / 结束=08:54:42 正落归位①窗口, 与一致那一趟无关)。
    _seq_pre = rfl_top(rows_by_seq(
        read_relayfail_rows(ser, (1, 2, 3), wait=wait, quiet=True)))
    r_miss = None
    if have_wb:
        r_miss = miss(bp_judge, RFL_INJ_SAME, watch=bp_call, window=neg_window,
                      timeout=settle_timeout, at_vars=judge_vars,
                      label="断[A] 否定期望: 注入 命令=合闸·实测=合闸(一致) ⇒ %.0fs 内 %s **不该**被走到"
                            % (neg_window, breakpoint.text(bp_call)),
                      crit="⑤",
                      falsify="命令与实测一致时也进 stat != temp 那一支(或去抖计时没被复位)"
                              "⇒ :521 照样被走到, 一致状态每拍都在记失败")
    else:
        time.sleep(neg_window)
    rows_a = read_relayfail_rows(ser, (1, 2, 3), wait=wait, quiet=True)
    _seq_a = rfl_top(rows_by_seq(rows_a))
    if r_miss is not None:
        runlog.emit("text", "      断[A] 否定那一趟: ok=%s | %s" % (r_miss.get("ok"), r_miss.get("detail")), channel='A')
        runlog.emit("text", "      注入前那一停读到: %s" % (r_miss.get("at_vals") or {}), channel='A')
        add("断[A] 命令与实测一致时, 写库调用点(:521)**未被走到**(该指令路径不存在)",
            r_miss.get("ok"), r_miss.get("detail") or "没做成 —— 未证",
            crit="⑤", obs=judge.DEBUG,
            falsify="一致时也走到 %s ⇒ 一致状态每拍都在记失败(规格「待核」那一形态)" % breakpoint.text(bp_call))
    else:
        add("断[A] 一致时不走到写库调用点", None,
            "没有调试会话(或用户指定只做黑盒)⇒ 白盒这一次没做成", crit="⑤", obs=judge.DEBUG,
            falsify="不做这一次时无从判 —— 本记录不作为固件证据")
    add("串口 命令与实测一致: 记录未新增(序号不推进)",
        (_seq_a == _seq_pre) if (_seq_a is not None and _seq_pre is not None) else None,
        "序号 %s → %s(基准取在否定窗口之前那一次读回; 基线曾为 %s, 归位段合法推进不计入)"
        % (_seq_pre, _seq_a, seq0),
        crit="⑤",
        falsify="一致状态也推进序号 ⇒ 判定体在命令与实测相符时照样落库")

    # ---- ⑥ 不符: 停 :498 注"不符", 等 :521 读现算出来的 stat ----
    r_diff = None
    # ⚠ ③ 那个窗口的**下界必须读在触发之前** —— `inj` 返回时记录已经写完, 下界读在它之后
    #   等于"窗口从写完那一刻之后才开始", 时标正确的固件也落窗外(2026-09-21 首跑实测: 发生
    #   时刻 08:54:58 落进窗口 [08:55:00, …]; 同一场里 ② 的「结束时刻」窗口取在触发两侧 ⇒ 通过)。
    t_diff0 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True)) or t0
    if have_wb:
        r_diff = inj(bp_judge, RFL_INJ_DIFF, watch=bp_call, watch_vars=call_vars,
                     at_vars=judge_vars, timeout=hit_timeout,
                     label="断[A] 注入 命令=合闸·实测=分闸(不符) ⇒ 等 %s(Recd_RelayFail 调用点, "
                           "读 stat / 命令 / g_RelayFlg)" % (breakpoint.text(bp_call)),
                     crit="⑥",
                     falsify="命令与实测不符也不进比对 ⇒ 走不到 %s" % breakpoint.text(bp_call))
    t_diff1 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
    if r_diff is not None:
        _dv = r_diff.get("vars") or {}
        runlog.emit("text", "      断[A] 不符那一趟: ok=%s | %s" % (r_diff.get("ok"), r_diff.get("detail")), channel='A')
        runlog.emit("text", "      停时读到: %s" % _dv, channel='A')
        for _ln in (r_diff.get("injects") or []):
            runlog.emit("text", "      注入账: %s" % _ln, channel='A')
        runlog.emit("text", "      注入前那一停读到: %s" % (r_diff.get("at_vals") or {}), channel='A')
        _cmd_v = gdb_ints(_dv.get("g_RelayCmd[0]"))
        _flg_v = gdb_ints(_dv.get("g_RelayFlg"))
        _stat_got = gdb_bool(_dv.get("stat"))
        _stat_hope = rfl_stat_expect(_dv.get("g_RelayCmd[0]"), _dv.get("g_RelayFlg"), None)
        add("断[A] :501-514 现算的 stat 与「命令 + g_RelayFlg 低 4 位」现算值相同(且走的是合闸方向那两条)",
            (_stat_got == _stat_hope) if (_stat_got is not None and _stat_hope is not None
                                          and _cmd_v == [RFL_CMD_ON]) else None,
            "读到 stat=%s; 命令=%s g_RelayFlg=%s ⇒ 现算应为 %s"
            % (_dv.get("stat"), _cmd_v or "读不到", _flg_v or "读不到", _stat_hope),
            crit="⑥", obs=judge.DEBUG,
            falsify="固件不按 :501-514 那四条规则算 stat(如直接比 g_RelaySta / 比 g_RelayFlg 整字节 / "
                    "方向搞反)⇒ 读回的 stat 与现算值不同")
    else:
        add("断[A] 现算的 stat 与四条规则一致", None,
            "没有调试会话(或用户指定只做黑盒)⇒ 注入观测这一次没做成(注入没有可降级的黑盒替身)",
            crit="⑥", obs=judge.DEBUG,
            falsify="不做这一次时无从判 —— 本记录不作为固件证据")

    # ---- ① ③ 串口: 「记录开始」那一笔(序号推进 + 新行未结束 + 时标落窗) ----
    rows_b = read_relayfail_rows(ser, (1, 2, 3), wait=wait)
    by_b = rows_by_seq(rows_b)
    _new_b = sorted(s for s in by_b if s > seq0)
    seq_b = _new_b[-1] if _new_b else None
    t_b = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
    add("串口 负荷开关误动作序号推进(新落「记录开始」行)且新行未结束",
        None if not by_b else (bool(_new_b) and by_b[seq_b]["t_end"] is None),
        "序号 %s → %s(新行 %s; 新行结束时刻=%s)"
        % (seq0, rfl_top(by_b), _new_b or "无",
           (by_b[seq_b]["t_end"] if seq_b else "-") or "(未结束)"),
        crit="①",
        falsify="固件在命令与实测不符时不落「记录开始」⇒ 序号不推进 / 新行结束时刻不为空")
    add("串口 新「记录开始」行的发生时刻落在本次窗口(=当时表钟)",
        lp_in_window(by_b[seq_b]["t_start"] if seq_b else None,
                      t_diff0, clock_add(t_b or t_diff0, 15)),
        "发生时刻=%s; 窗口=[%s, %s+15s]" % (by_b[seq_b]["t_start"] if seq_b else None,
                                            t_diff0, t_b or t_diff0),
        crit="③",
        falsify="时标取的不是当时表钟(Get_MeterTime 写错偏移 / 用了旧时间)⇒ 落窗外")

    # ---- ② 一致: 停 :498 注"一致", 等 :1348(「记录结束」写库位置) ----
    t_same0 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True)) or t_b or t0
    r_end = None
    if have_wb:
        r_end = inj(bp_judge, RFL_INJ_SAME, watch=bp_wre, watch_vars=wre_vars,
                    at_vars=judge_vars, timeout=hit_timeout,
                    label="断[A] 注入 命令=合闸·实测=合闸(一致) ⇒ 等「记录结束」写库位置 %s"
                          % (breakpoint.text(bp_wre)),
                    crit="②",
                    falsify="固件没有「记录结束」这条路径 ⇒ 命令与实测恢复一致后走不到 %s" % breakpoint.text(bp_wre))
    t_same1 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
    if r_end is not None:
        runlog.emit("text", "      断[A] 一致那一趟: ok=%s | %s" % (r_end.get("ok"), r_end.get("detail")), channel='A')
        runlog.emit("text", "      停时读到: %s" % (r_end.get("vars") or {}), channel='A')
        for _ln in (r_end.get("injects") or []):
            runlog.emit("text", "      注入账: %s" % _ln, channel='A')
        runlog.emit("text", "      注入前那一停读到: %s" % (r_end.get("at_vals") or {}), channel='A')
        add("断[A] 命令与实测恢复一致 ⇒ 落到「记录结束」写库位置(%s)"
            % (breakpoint.text(bp_wre)), r_end.get("ok"),
            r_end.get("detail") or "没命中 —— 未证", crit="②", obs=judge.DEBUG,
            falsify="固件不走「记录结束」支, 或那一行已有头有尾被守卫拦掉 ⇒ 不会停到 %s" % breakpoint.text(bp_wre))
    else:
        add("断[A] 命令与实测恢复一致 ⇒ 落「记录结束」一笔", None,
            "没有调试会话(或用户指定只做黑盒)⇒ 白盒这一次没做成", crit="②", obs=judge.DEBUG,
            falsify="不做这一次时无从判 —— 本记录不作为固件证据")

    # ---- ② ③ 串口: 上一行的结束时刻被补上, 序号不推进 ----
    rows_c = read_relayfail_rows(ser, (1, 2, 3), wait=wait)
    by_c = rows_by_seq(rows_c)
    _row_b = by_c.get(seq_b) if seq_b is not None else None
    _t_end_b = (_row_b or {}).get("t_end")
    _win_c = (t_same0, clock_add(t_same1 or t_same0, 12))
    add("串口 「记录开始」行(序号=%s)的结束时刻被补上 = 落了「记录结束」一笔(未新开行)" % seq_b,
        None if _row_b is None else (_t_end_b is not None and lp_in_window(_t_end_b, *_win_c)),
        "结束时刻=%s; 注入窗口=[%s, %s+12s]" % (_t_end_b or "(未结束)", _win_c[0], t_same1 or t_same0),
        crit="②",
        falsify="固件不把结束时刻补进上一行(或另开一行)⇒ 该行结束时刻仍为空 / 序号多推进一次")
    add("串口 序号在「记录结束」后不推进(结束不新开一行)",
        (None if (not by_c or seq_b is None) else (max(by_c) == seq_b)),
        "最大序号 %s(与「记录开始」后应同为 %s)" % (rfl_top(by_c), seq_b),
        crit="②",
        falsify="结束也新开一行 ⇒ 最大序号再推进一格")
    add("串口 「记录开始」行的结束时刻落在本次窗口(=当时表钟)",
        lp_in_window(_t_end_b, *_win_c),
        "结束时刻=%s; 窗口=[%s, %s+12s]" % (_t_end_b or "(未结束)", _win_c[0], t_same1 or t_same0),
        crit="③",
        falsify="结束时刻取的不是当时表钟(Get_MeterTime 写错偏移)⇒ 落窗外")

    # ---- ① ④ 不符·二次: 停 :498 注"不符", 等 :1330 读 buff 与 g_RelaySta ----
    r_start = None
    # ⚠ 同上: ③ 窗口的下界读在触发之前(2026-09-21 首跑: 读在 inj 之后 ⇒ 发生时刻 08:55:07
    #   落进窗口 [08:55:08, …], 与上一段同病)。
    t_start0 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True)) or t_same1 or t0
    if have_wb:
        r_start = inj(bp_judge, RFL_INJ_DIFF, watch=bp_wrs, watch_vars=wrs_vars,
                      at_vars=judge_vars, timeout=hit_timeout,
                      label="断[A] 再注入 命令=合闸·实测=分闸(不符) ⇒ 等「记录开始」写库位置 %s"
                            "(读 buff 与 g_RelaySta)" % (breakpoint.text(bp_wrs)),
                      crit="①",
                      falsify="固件不走「记录开始」支 ⇒ 走不到 %s" % breakpoint.text(bp_wrs))
    t_start1 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
    if r_start is not None:
        _sv = r_start.get("vars") or {}
        runlog.emit("text", "      断[A] 二次不符那一趟: ok=%s | %s" % (r_start.get("ok"), r_start.get("detail")), channel='A')
        runlog.emit("text", "      停时读到: g_RelaySta=%s" % _sv.get("g_RelaySta"), channel='A')
        for _ln in (r_start.get("injects") or []):
            runlog.emit("text", "      注入账: %s" % _ln, channel='A')
        runlog.emit("text", "      注入前那一停读到: %s" % (r_start.get("at_vals") or {}), channel='A')
        add("断[A] 命令与实测不符 ⇒ 落到「记录开始」写库位置(%s)" % (breakpoint.text(bp_wrs)),
            r_start.get("ok"), r_start.get("detail") or "没命中 —— 未证",
            crit="①", obs=judge.DEBUG,
            falsify="固件不走「记录开始」支 ⇒ 不会停到 %s" % breakpoint.text(bp_wrs))
        # ④ 操作后开关状态: `:1328 buff[12] = (TRUE == Get_RelaySta())? 0: 1;`
        #   `Get_RelaySta()` 的正文就是 `return g_RelaySta;`(TaskRelay.c:1308-1325)⇒ 读全局量即是那一刻的值。
        _bv = gdb_bytes(_sv.get("buff"))
        _b12 = _bv[12] if len(_bv) > 12 else None
        _sta = gdb_bool(_sv.get("g_RelaySta"))
        _want = None if _sta is None else (0 if _sta else 1)
        add("断[A] ④a 「操作后开关状态」buff[12] 与当时的开关状态量同向",
            (_b12 == _want) if (_b12 is not None and _want is not None) else None,
            "buff[12]=%s; g_RelaySta=%s ⇒ 应为 %s; buff 长 %d"
            % (_b12, _sv.get("g_RelaySta"), _want, len(_bv)),
            crit="④a", obs=judge.DEBUG,
            falsify="固件不按 g_RelaySta 现写那一位(写反 / 写错偏移 / 沿用上一笔)⇒ buff[12] 与现算值不同")
    else:
        add("断[A] 命令与实测不符 ⇒ 落「记录开始」一笔", None,
            "没有调试会话(或用户指定只做黑盒)⇒ 白盒这一次没做成", crit="①", obs=judge.DEBUG,
            falsify="不做这一次时无从判 —— 本记录不作为固件证据")
        add("断[A] ④a 「操作后开关状态」buff[12] 与当时的开关状态量同向", None,
            "没有调试会话(或用户指定只做黑盒)⇒ 白盒这一次没做成", crit="④a", obs=judge.DEBUG,
            falsify="不做这一次时无从判 —— 本记录不作为固件证据")

    # ---- ① ③ 串口: 第二次「记录开始」那一笔 ----
    rows_d = read_relayfail_rows(ser, (1, 2, 3), wait=wait)
    by_d = rows_by_seq(rows_d)
    _new_d = sorted(s for s in by_d if s > rfl_top(by_c))
    seq_d = _new_d[-1] if _new_d else None
    t_d = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
    add("串口 第二次「记录开始」: 序号再推进一格且新行未结束",
        None if not by_d else (bool(_new_d) and by_d[seq_d]["t_end"] is None),
        "序号 %s → %s(新行 %s; 新行结束时刻=%s)"
        % (rfl_top(by_c), rfl_top(by_d), _new_d or "无",
           (by_d[seq_d]["t_end"] if seq_d else "-") or "(未结束)"),
        crit="①",
        falsify="第二笔「记录开始」不落库 ⇒ 序号不再推进 / 新行结束时刻不为空")
    add("串口 第二次「记录开始」行的发生时刻落在本次窗口(=当时表钟)",
        lp_in_window(by_d[seq_d]["t_start"] if seq_d else None,
                      t_start0, clock_add(t_d or t_start0, 15)),
        "发生时刻=%s; 窗口=[%s, %s+15s]" % (by_d[seq_d]["t_start"] if seq_d else None,
                                            t_start0, t_d or t_start0),
        crit="③",
        falsify="时标取的不是当时表钟 ⇒ 落窗外")

    # ---- ② 末段: 再落一次「记录结束」, 让跑完的记录是完整的、g_FailStat[0] 停在偶数 ----
    r_end2 = None
    if have_wb:
        r_end2 = inj(bp_judge, RFL_INJ_SAME, watch=bp_wre, watch_vars=wre_vars,
                     at_vars=judge_vars, timeout=hit_timeout,
                     label="断[A] 末段: 注入 命令=合闸·实测=合闸(一致) ⇒ 等「记录结束」写库位置 %s"
                           "(跑完记录完整、g_FailStat[0] 停在偶数)" % (breakpoint.text(bp_wre)),
                     crit="②",
                     falsify="固件不走「记录结束」支(或那一行已有头有尾被守卫拦掉)⇒ 走不到 %s" % breakpoint.text(bp_wre))
    t_last = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', quiet=True))
    rows_e = read_relayfail_rows(ser, (1, 2, 3), wait=wait)
    by_e = rows_by_seq(rows_e)
    if r_end2 is not None:
        runlog.emit("text", "      断[A] 末段一致: ok=%s | %s" % (r_end2.get("ok"), r_end2.get("detail")), channel='A')
        runlog.emit("text", "      注入前那一停读到: %s" % (r_end2.get("at_vals") or {}), channel='A')
        add("断[A] 末段一致落到「记录结束」写库位置(%s)" % (breakpoint.text(bp_wre)),
            r_end2.get("ok"), r_end2.get("detail") or "没命中 —— 未证",
            crit="②", obs=judge.DEBUG,
            falsify="固件不走「记录结束」支 ⇒ 不会停在 %s" % breakpoint.text(bp_wre))
    else:
        add("断[A] 末段一致落「记录结束」一笔", None,
            "没有调试会话(或用户指定只做黑盒)⇒ 白盒这一次没做成", crit="②", obs=judge.DEBUG,
            falsify="不做这一次时无从判 —— 本记录不作为固件证据")
    add("串口 末段「记录结束」把第二笔的结束时刻补上(序号不推进)",
        None if seq_d is None or by_e.get(seq_d) is None
        else (by_e[seq_d]["t_end"] is not None and rfl_top(by_e) == rfl_top(by_d)),
        "序号 %s → %s; 该行结束时刻=%s"
        % (rfl_top(by_d), rfl_top(by_e),
           ((by_e.get(seq_d) or {}).get("t_end") or "(未结束)") if seq_d is not None else "-"),
        crit="②",
        falsify="末段「记录结束」没补上尾巴 / 另开了一行 ⇒ 结束时刻仍为空 / 序号又推进")

    # ---- crit=None 的参考记录(答不出 falsify, 不进判据计数, 只进日志) ----
    _e2 = by_e.get(rfl_top(by_e)) if by_e else None
    add("参考: 跑完最新一条负荷开关误动作记录的形状(末段停在「记录结束」⇒ 应当是有头有尾)",
        None, "序号=%s 发生=%s 结束=%s" % ((_e2 or {}).get("seq"), (_e2 or {}).get("t_start") or "-",
                                          (_e2 or {}).get("t_end") or "(未结束)"))
    add("参考: 表钟在本次窗口内正常走时(记录时标可与之对拍)", None,
        "起=%s 末=%s" % (t0, t_last))
    if r_end2 is not None:
        _fv = (r_end2.get("at_vals") or {})
        add("参考: 末段注入前那一停的 g_FailStat[0]=%s(跑完它停在偶数 ⇒ temp 为真 = 「无故障」)"
            % _fv.get("g_FailStat[0]"), None,
            "该值由固件 :523-528 自己写回参数区, `_restore_all.py` 不还原它 —— 见段头「副作用」")

    if not have_wb:
        scope = "仅黑盒(用户指定)" if wb_waived else "仅黑盒(无调试会话)"
    else:
        scope = "黑盒+白盒"
    n_fail = sum(1 for r in recs if r["ok"] is False)
    n_tbd = sum(1 for r in recs if r["ok"] is None)
    runlog.emit("text", "===== 5-11 负荷开关误动作: %d 条证据(FAIL=%d 没做成=%d)  [本次范围: %s] ====="
          % (len(recs), n_fail, n_tbd, scope), channel='A')
    details = ["%s: %s" % (r["name"], r["detail"]) for r in recs]
    if not have_wb:
        details.append("未做: 断点观测(白盒) —— %s; 要证『两条写库路径 / 现算规则 / 开关状态位』"
                       "需接 J-Link 重跑"
                       % ("用户本次指定只做黑盒" if wb_waived else "本次无调试会话"))
    details.append("未证: 「真电压下硬件反馈不跟随」那一半 —— 本台交流 0V, g_RelayFlg 恒分闸、"
                   "75%%Un 窗口常闭, 「命令≠实测」这个状态是**注入造出来的**; 要证须把台面电压加到 "
                   "≥75%%Un(本台 ≈165V) 让开关状态真的与命令不符")
    details.append("未证: 「拉闸方向」那两条现算规则(TaskRelay.c:501/:506)与 :461-480 那半支限次重发 —— "
                   "TAB_Function.againrcd == TRUE 只对合闸方向免掉 g_FailStat[0] < 2; 要证须先把参数区的 "
                   "againrcd 改成 FALSE(动参数区)。判据⑥ 因此只覆盖合闸方向那两条")
    details.append("未证: 「低 4 位是混合态 ⇒ stat 沿用 temp」那一路(:508/:513) —— 本项注入的两张表都把低 4 位"
                   "铺成全 0 或全 1, 走不到混合态")
    return recs, details, scope
