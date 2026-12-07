# -*- coding: utf-8 -*-
"""keep —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog
from common.gdbvalue import gdb_ints

import meterlib.p645 as _defs_p645

# 本模块使用的混测布局、样例、等待参数；从旧工程画像迁入，数值保留。
KP_REMOTE_NUM = 7

KP_CMD_ROW = {26: 0, 27: 1, 28: 2, 29: 3,
              30: 4, 58: 5, 59: 6}

KP_ST_ERROR0, KP_ST_ERROR1 = 0, 16

KP_ST_RLYOFFR, KP_ST_ALLOWON, KP_ST_RELAYON, KP_ST_WAITOFFR = 1, 6, 8, 10

KP_ST_ALLOWONKP, KP_ST_RELAYONKP = 7, 9

KP_ST_RLYOFFL = 4

KP_KP_STATES = (KP_ST_ALLOWONKP, KP_ST_RELAYONKP)

KP_ST_TXT = {0: "ST_Error0", 1: "ST_RlyOffR", 2: "ST_AdvOff1R", 3: "ST_AdvOff2R", 4: "ST_RlyOffL",
             5: "ST_AdvOffL", 6: "ST_AllowOn", 7: "ST_AllowOnKp", 8: "ST_RelayOn", 9: "ST_RelayOnKp",
             10: "ST_WaitOffR", 11: "ST_RlyOffGdR", 12: "ST_AdvOff1GdR", 13: "ST_AdvOff2GdR",
             14: "ST_RlyOffGdL", 15: "ST_AdvOffGdL", 16: "ST_Error1"}

KP_STA_TAB = (
    (1, 1, 1, 1, 1, 1, 0, 10, 0, 10, 10, 10, 10, 10, 10),      # 拉闸
    (6, 6, 6, 6, 6, 6, 7, 8, 9, 8, 8, 8, 8, 14, 8),            # 允许合闸
    (8, 8, 8, 8, 8, 8, 9, 8, 9, 8, 8, 8, 8, 14, 8),            # 直接合闸
    (0, 2, 2, 0, 0, 0, 0, 12, 0, 0, 0, 12, 12, 0, 0),          # 预跳闸1
    (0, 3, 3, 0, 0, 0, 0, 13, 0, 0, 0, 13, 13, 0, 0),          # 预跳闸2
    (7, 7, 7, 7, 7, 7, 7, 9, 9, 7, 7, 7, 7, 7, 7),             # 保电
    (1, 2, 3, 4, 5, 6, 6, 8, 8, 10, 11, 12, 13, 14, 15),       # 保电解除
)

KP_ERR_BYTE_PSWD = 0x04

KP_CTRLSTAT_RLYKEEP = 0x0020

KP_STA3_KP_BIT = 0x10

from application import operations as app_ops
from application.meter import Meter

from application.services_debug.commands import read_param_di



# ==================== 10-1『费控功能·远程』遥控裁决(2026-09-17 建) ====================

#   判过:  优先级高者生效; 保电期间拉闸被拦且回明确错误(ER_RlyOffKeep); 状态与事件正确
#   判不过: 某组合放行错 → 对照 TAB_RelaySta 逐格核期望裁决
#   ⇒ 前者与后者是**同一把尺子**的两个方向, 故判据① 就把整张表逐格对(见下"逐格转抄")。
#
# ---- 触发源(两条入口, 都汇合点到同一个裁决函数) ----
#   645: CMD_CtrlRelay(DLT645App.c:3428) LEN=0x10, DAT4 = 操作字(TAB_RelayCmdR :3416) → :3504 Set_RelayCmdR
#   698: Action_Control(DLT698App.c:11652) 保电 0x80017F(:11757) / 解除 0x800180(:11772) → :11798 Set_RelayCmdR
#   **本项走 645 那一条** —— 库的 `ctrl_relay_reply` 就是它。698 那条入口本脚本**没有建通道**
#   (本库没有 698 Action 组帧), 未证, 写在本段里(不是判据条目 —— 条目只出规格那一行)。
#
# ---- 裁决层(本项的真对象): TaskRelay.c:818 Set_RelayCmdR ----
#   :823 操作字越界早退;  :828-846 报警(0x2A/0x2B)走**另一支** —— 写参数直接 OK_FRAME, 不经裁决表
#   :848 Upd_RelayCmd() 刷新现态
#   :849 newSta = TAB_RelaySta[cmd][g_RelayCmd[0]-1]        ← **整张表**, 裁决的唯一出处
#   :851 新态是 ST_Error0 或 ≥ST_Error1 ⇒ 按**现态**分派错误码:
#        :855-859 现态 ∈ {ST_AllowOnKp, ST_RelayOnKp}(保电位的两个态) 且 cmd==CMD_RelayOff → ER_RlyOffKeep
#        :861-864 同两个现态收 预跳闸1/2 → ER_AdvOffKeep
#        :870-879 现态 ∈ {5 个拉闸态} 收 预跳闸 → ER_AdvOffOff
#        :881 default → ER_Password
#        :885 return ER_PSWD      ← **三条错路回的是同一个 ST_COM 值**
#   :1026-1045 外置继电器(TP_Ex)的后置改写 —— 本台若不是 TP_Ex 则一格都不生效(判据① 的对表前提)
#   :1075/:1090 只有 newSta != 现态 才写 g_RelayCmd[0]  ← 被拦时命令状态**原地不动**(判据④)
#
# ---- 为什么"回明确错误(ER_RlyOffKeep)"必须拆成两条判据(本项最要紧的一条事实) ----
#   线上**分不出** ER_RlyOffKeep。应答形状由 DLT645Link.c:515-532 定: 错误 ⇒ CMD |= 0xC0(=0xDC)、
#   LEN=0x01、DAT0 = 0x01<<comSta —— 而 `comSta` 是 Set_RelayCmdR 的返回值, **密码判定被拦(:3478)与
#   保电被拦(:859) 都 `return ER_PSWD`(=2)** ⇒ 线上这两处**同形**: DAT0 恒 0x04。
#   (:525 那个"捎带控制状态字"的形态只在 LEN==0x1C 的帧上开 —— 本帧 LEN=0x10, 于是 `back` 恒 0
#    (DLT645Link.c:219 初始化 / :447 只在 LEN==0x1C 时赋) ⇒ 数据域就 1 字节, 装不下状态字。)
#   具体**按哪条规矩**拦的, 只落在 `g_CtrlStat[1]`: Set_CtrlStat(TaskComm.c:1242-1260) 拿 sta-16 作位号,
#   ER_RlyOffKeep=(16+5) ⇒ **bit5 = 0x0020**; ER_Password=(16+2) ⇒ 0x0004。
#   ⇒ 判据② = 线上被拒(0xDC 且 DAT0==0x04);  判据③ = g_CtrlStat[1] 读出 0x0020(不是 0x0004)。
#   ②证"拒了", ③证"按保电那条规矩拒的" —— 不是重复。
#   ⚠ Set_CtrlStat 会**把另一半清零**(sta<16 写 [0] 清 [1], 否则写 [1] 清 [0]) ⇒ 读 [1] 那一半即可,
#     但**被拒之前**该位若已经置着(上一轮跑剩的), 本次就分不出是谁置的 ⇒ ③ 记"没做成"(三态, 不是 FAIL)。
#
# ---- TAB_RelaySta(TaskRelay.c:51-66)逐格转抄 ----
#   行 = cmd(CMD_RelayOff..CMD_OutKeep, TaskRelay.h:9-23 的序号 0..6), 列 = **现态-1**(现态取 ST_Relay* 的
#   枚举值 1..15)。下面按**符号名**转抄成数字, 抄错一格**不会当场报错**, 只会在实跑时把"放行/拦截"判反
#   ⇒ `_keep_checks` 拿源码那一行一行的符号名反查了三条不变量(现态=保电两列、cmd 表的行号、越界防护)。
#   ⚠ 第 8/9 行(报警 0x2A/0x2B)**不在**这张表里(任务表只留 CMD_RemoteNum+2 = 9 行, 后两行另有分支)。
#     本项不测报警 —— 规格判据里没有它。
KP_CMD_OFF = _defs_p645.KP_CMD_OFF


KP_CMD_INDIR = _defs_p645.KP_CMD_INDIR


KP_CMD_ON = _defs_p645.KP_CMD_ON


KP_CMD_OFF1 = _defs_p645.KP_CMD_OFF1


KP_CMD_OFF2 = _defs_p645.KP_CMD_OFF2


KP_CMD_KEEP = _defs_p645.KP_CMD_KEEP


KP_CMD_KEEPOFF = _defs_p645.KP_CMD_KEEPOFF


































KP_STA3_DI = _defs_p645.KP_STA3_DI







def kp_expect(code, state):
    """(操作字, 现态) → 裁决表算出来的新态(int); 查不到(操作字不在表里/现态不在 1..15) → None。

    ⚠ `state` 是 `g_RelayCmd[0]` 的读数, 而固件是拿它**直接减一当下标**(TaskRelay.c:849) —— 读到 0
      (`ST_Error0`) 时固件自己就是越界读。这里返 None 而不是复现那次越界: 那格的期望值**不可知**,
      记"没做成"才诚实。同理 TP_Ex 台面 :1026-1045 会再改写新态, 本函数算的是**表值**, 不是终值。
    """
    row = KP_CMD_ROW.get(code)
    if row is None or not (1 <= int(state) <= 15):
        return None
    return KP_STA_TAB[row][int(state) - 1]




def kp_reply_kind(cmd, seg=b""):
    """645 0x1C 应答 → "受理"(0x9C) / "被拒"(0xDC) / None(没收到或不是这两种)。

    `seg` 只用于把错误位并进文案; **判"被拒"不看 seg** —— 0xDC 本身就够了(错误位另有专门判据)。
    """
    if cmd == 0x9C:
        return "受理"
    if cmd == 0xDC:
        return "被拒"
    return None




def kp_state_txt(v):
    """`g_RelayCmd[0]` 的读数 → 打印文本(`ST_RelayOnKp(9)` / 明写读不到)。脚本读完之后自己打这一句。"""
    if v is None:
        return "读不到"
    return "%s(%d)" % (KP_ST_TXT.get(v, "?"), v)




def _kp_gdb_u8(txt):
    """gdb 印出来的 **INT8U 标量** → int; 读不懂/读回来不是单个数 → None(三态, 不猜)。

    ⚠ 不吃字符串字面量: `INT8U` 形参 gdb 会写成 `5 '\\005'`, `gdb_ints` 先剥掉那截再抠(它的头注
      讲了为什么) —— 不剥的话八进制转义会被当十进制, 于是 `cmd` 静默解成一个错的行号。
    """
    n = gdb_ints(txt)
    return n[0] if len(n) == 1 else None




def _kp_sta3(ser, wait=2.0):
    """645 读运行状态字3(DI 04000503) → 值字节(bytes) 或 None。判据⑦ 只看它的第二字节 bit4。

    ⚠ 拿到的就是**已去 0x33 的字节**, 直接返回 —— `decode_645_reply` 已经做过那一层
      (`p645.py` 收帧即 -0x33), 再解一次会把 `00 C2` 变成 `CD 8F`, bit4 位跟着翻。
      本台基线实测 `00 C2`(bit4=0, 保电位未置), 与"跑在保电之前"相符。
    """
    val = read_param_di(ser, KP_STA3_DI, wait=wait, quiet=True,
                        head="读运行状态字3(DI %s, 保电位 bit4)" % KP_STA3_DI)
    if not val:
        return None
    return bytes(val)




def _kp_sta3_ok(a_keep, a_free):
    """(保电位下的读数, 解除后的读数) → 保电位 bit 该置的置了、该清的清了 → 三态。"""
    if a_keep is None or a_free is None or len(a_keep) < 2 or len(a_free) < 2:
        return None
    return bool(a_keep[1] & KP_STA3_KP_BIT) and not (a_free[1] & KP_STA3_KP_BIT)




# ---- 10-1 的九步: 一步一个积木, 脚本正文一行一步(顺序即步骤, 见 project/tests/_test_10_1_keep_remote.py) ----
# 与 4-6 同一形状: 判据文字 / crit / falsify 由脚本给(那是本子项的判过汇总, 库不替它起名);
# 本段每个动词只做一件事 —— 一次读 / 一次发(连它那一次读回) / 一次比, 各自打印读过什么、比了什么。
# `fire` = 脚本给的断点观测偏函数(`partial(GD.fire_hit, g)`), 没会话时是 `None`。
#
# ⚠ 白盒那一次的四个断点都是**同一个** `TaskRelay.c:851`(四步全过这一行) ⇒ 断点那条必须拿
#   **当次那一个操作字**去对, 不能只看"停住了"; 这条对照在 `keep_judge_table` 里做。


def kp_ctrlstat_word(body):
    """`W.watch_vars` 读回的 `g_CtrlStat` 原始字节 → `g_CtrlStat[1]`(偏移 2 起 2 字节小端) 或 None。

    读在脚本(`W.watch_vars`)、解在这里。读不到 / 回来太短 → None(不拿 0 冒充 "没置位")。
    """
    if not body or len(body) < 4:
        return None
    return int.from_bytes(body[2:4], "little")




def kp_step_decode(code, res, sta_before, sta_after, ctrl, hit):
    """把**脚本当场读过的那几个数**装配成本段的 `step` —— 纯解码, 一次串口都不碰。

    `sta_before` / `sta_after` = 那两次 `g_RelayCmd[0]` 的读数(int 或 None);
    `ctrl` = `kp_ctrlstat_word` 解出的 `g_CtrlStat[1]`; `res` = `ctrl_relay_reply` 的应答四元组;
    `hit` = 断点那一次的记录(没会话时 None)。返回的形状与 `keep_judge_*` 逐条比的那份一致。
    """
    _code, cmd, seg, _frame = res if res else (None, None, b"", None)
    vals = (hit or {}).get("vars") or {}
    return {
        "code": code, "kind": kp_reply_kind(cmd, seg),
        "dat0": seg[0] if len(seg) >= 1 else None,
        "sta_before": sta_before, "sta_after": sta_after, "ctrl": ctrl,
        "new_sta": _kp_gdb_u8(vals.get("newSta")), "cmd_got": _kp_gdb_u8(vals.get("cmd")),
        "hit": hit,
        "sta_before_txt": kp_state_txt(sta_before), "sta_after_txt": kp_state_txt(sta_after)}




def keep_intro(have_wb, wb_waived=False):
    """第一步 · 开场: 本段在造什么、走哪条入口 —— 只打印, 不判。"""
    runlog.emit("text", "\n===== 10-1 费控·远程: 645 0x1C 保电 → 保电态下拉闸(应被拦) → 解除 → 拉闸(应放行) =====", channel='A')
    if not have_wb and not wb_waived:
        runlog.emit("text", "   !! 本次无调试会话 → 断点观测(白盒)整体**未做**; 本次范围 = 仅黑盒"
              "(对外行为可判, 『裁决算出来的新态是什么』未取证 —— 见 CLAUDE.md「凭什么算「真实测试」·两种观测」)", channel='A')
    elif not have_wb:
        runlog.emit("text", "   -- 本次**用户指定**只做黑盒(串口观测) ⇒ 断点观测(白盒)按指定不做(J 列须记明本次范围)", channel='A')




def keep_goto_factory(ser):
    """第二步 · 进厂内 —— 0x3A/0x3B/0x1A 都不在密码 bypass 里(DLT645App.c:3454-3456)。"""
    app_ops.decoded(Meter.attach(ser).enter_factory())




def keep_read_sta3(ser, tag, *, wait=3.0):
    """(保电态 / 解除后)各读一次运行状态字3(645 DI 04000503) → 值字节或 None。"""
    v = _kp_sta3(ser, wait=wait)
    runlog.emit("text", "   %s: 运行状态字3=%s" % (tag, "读不到" if not v else v.hex(" ").upper()), channel='A')
    return v




def keep_judge_table(step, expect):
    """判据① · 那一次的双向对表: 断点的 `cmd` 应是查表得出的行, `newSta` 应是那一格的表值。"""
    row = KP_CMD_ROW.get(step["code"])
    if step["new_sta"] is None:
        return None, "断点没停到/没读到 newSta ⇒ 这一格没做成"
    ok = (step["new_sta"] == expect) and (step["cmd_got"] == row)
    return ok, "断点 cmd=%s(应 %s) newSta=%s(表值 %s)" % (
        step["cmd_got"], row, kp_state_txt(step["new_sta"]), kp_state_txt(expect))




def keep_judge_reply(step, want, *, err=None):
    """这一次的对外应答: 该受理的受理了没有 / 该被拒的被拒了没有(给了 `err` 就连错误位一起对)。"""
    k, d = step["kind"], step["dat0"]
    if k is None:
        return None, "应答=无应答"
    ok = (k == want) and (err is None or d == err)
    if d is None:
        return ok, "应答=%s" % k
    return ok, "应答=%s 错误位=0x%02X%s" % (k, d, "(应 0x%02X)" % err if err is not None else "")




def keep_judge_state_in(step, states):
    """这一步之后命令状态落进 `states` 里没有(保电位是两个态, 故收一个集合)。"""
    s = step["sta_after"]
    if s is None:
        return None, "g_RelayCmd[0] 读不到 ⇒ 这一格没做成"
    return s in states, "g_RelayCmd[0]=%s(应 ∈ %s)" % (kp_state_txt(s), [kp_state_txt(v) for v in states])




def keep_judge_state_is(step, expect):
    """这一步之后命令状态**等于** `expect`(裁决表算出来的那一格)没有。"""
    s = step["sta_after"]
    if s is None:
        return None, "g_RelayCmd[0] 读不到 ⇒ 这一格没做成"
    return s == expect, "g_RelayCmd[0] %s→%s(表值 %s)" % (
        step["sta_before_txt"], kp_state_txt(s), kp_state_txt(expect))




def keep_judge_hold(step):
    """这一步命令状态**原地不动**没有 —— 被拒时 `:1090` 的写入口不该被走到。"""
    if step["sta_after"] is None or step["sta_before"] is None:
        return None, "g_RelayCmd[0] 读不到 ⇒ 这一格没做成"
    return step["sta_after"] == step["sta_before"], "g_RelayCmd[0] %s→%s" % (
        step["sta_before_txt"], step["sta_after_txt"])




def keep_judge_ctrlstat(step, base):
    """被拒的**具体原因**是 ER_RlyOffKeep 没有(基线那一位若已置, 本次分不出是谁置的)。"""
    c = step["ctrl"]
    if c is None:
        return None, "g_CtrlStat[1] 读不到 ⇒ 这一格没做成"
    base_txt = "基线 读不到" if base is None else "基线 0x%04X" % base
    tail = " —— 基线该位已置, 本次分不出是谁置的" if base == KP_CTRLSTAT_RLYKEEP else ""
    return (c == KP_CTRLSTAT_RLYKEEP and base != KP_CTRLSTAT_RLYKEEP), \
        "g_CtrlStat[1]=%s(应 0x%04X; %s%s)" % ("0x%04X" % c, KP_CTRLSTAT_RLYKEEP, base_txt, tail)




def keep_judge_release(step, expect):
    """判据⑤ 的正面半支: 应答受理 且 命令状态**跨到拉闸侧**(不是错误态)。

    ⚠ 不判"落的是不是表值那一格" —— 现态在合闸侧时表值算出来是瞬态 `ST_WaitOffR`, 状态机下一拍
      就推进到 `ST_RlyOffR`, 串口那趟读到的是推进过的值; 那一格由判据①在断点上判(两处不重不漏)。
    """
    k, s = step["kind"], step["sta_after"]
    if k is None or s is None:
        return None, "应答=%s / g_RelayCmd[0]=%s ⇒ 这一格没做成" % (k or "无应答", kp_state_txt(s))
    return (k == "受理" and s < KP_ST_RELAYON and s != KP_ST_ERROR0), \
        "应答=%s | g_RelayCmd[0] %s→%s(拉闸侧 = < %s 且非 %s; 裁决那一格表值 %s)" % (
            k, step["sta_before_txt"], kp_state_txt(s), kp_state_txt(KP_ST_RELAYON), kp_state_txt(KP_ST_ERROR0),
            kp_state_txt(expect))




def keep_judge_sta3(a_keep, a_free):
    """保电位在运行状态字3 上该置的置了、该清的清了没有(两趟读数一起比)。"""
    return _kp_sta3_ok(a_keep, a_free), \
        "保电态状态字3=%s(bit4 应置) / 解除后=%s(bit4 应清)" % (
            "读不到" if not a_keep else a_keep.hex(" ").upper(),
            "读不到" if not a_free else a_free.hex(" ").upper())




def keep_end_notes(have_wb, wb_waived=False):
    """收尾把本次够不到的那两块讲明白 —— 只打印, 不记条目(它们不是判据, 是本次范围)。"""
    if not have_wb:
        runlog.emit("text", "   · 未做: 断点观测(白盒) —— %s; 要证『裁决算出来的 newSta 就是 TAB_RelaySta 那一格、"
              "操作字解到的行号也对』需接 J-Link 重跑(断点 = TaskRelay.c:851, 见脚本 BP_STA)"
              % ("用户本次指定只做黑盒" if wb_waived else "本次无调试会话"), channel='A')
    runlog.emit("text", "   · 未证: 698 那条入口(断[A] 的 698 半支, DLT698App.c:11652 → :11798) —— 本库没有 698 Action "
          "组帧, 本次只走 645 0x1C。两条入口汇合点到同一个 Set_RelayCmdR(:3504 / :11798), 故裁决本身的"
          "结论对两条都适用; 『698 那个入口也真能到得了』这一句没证。", channel='A')




def keep_criteria():
    """10-1『远程』的预设条目。

    ⚠ ② 与 ③ **不是重复**: 线上应答只装得下"被拒"(0xDC + 错误位 0x04), 而**具体拒在哪条规矩上**只落在
      `g_CtrlStat[1]` 的位上 —— ②证"拒了", ③证"按保电那条规矩拒的"。依据见本段头注。
    ⚠ ⑤ 与 ⑥ 也不是重复: ⑤ 看**命令状态**(g_RelayCmd[0], AA80), ⑥ 看**对外上报**(645 运行状态字3) ——
      两者由不同的代码写(裁决层 :1090 写前者, Get_MeterRunSta :1006 读前者算后者)。
    ⚠ ⑦ 本台证不了: 遥控事件经 `Recd_CtrlRelay` 落库, 而那在 TaskRelay.c:282-284 的**≥75%Un 许可判定**里面
      —— 本台实测 38V 够不到 ⇒ g_RelayBlk=TRUE, 继电器不动、事件按设计不产生(与 5-9/5-10 判据⑤ 同一条理由)。
    """
    return {
        "①": "裁决逐格对表(判过『优先级高者生效』与判不过『某组合放行错』的同一把尺子): "
              "每个组合的 newSta == TAB_RelaySta[cmd][现态-1], 且 cmd 由操作字查表得出",
        "②": "保电期间拉闸**线上被拒**: 645 0x1C 答 0xDC 且错误位 == 0x04(1<<ER_PSWD)",
        "③": "被拒的具体原因是 ER_RlyOffKeep 而不是密码判定: g_CtrlStat[1] == 0x0020(bit5)",
        "④": "被拦时命令状态原地不动: 被拒前后 g_RelayCmd[0] 相同",
        "⑤": "优先级高者生效的**落位**: 保电落到 {ST_AllowOnKp, ST_RelayOnKp}、解除落回普通态、"
              "解除后拉闸被放行 —— 落的是表值, 不是「方向大致对」",
        "⑥": "状态上报正确: 保电位下 645 运行状态字3(DI 04000503)第二字节 bit4 置位, 解除后清零",
        "⑦": {"text": "事件正确: 保电/解除/拉闸各落一条对应事件记录",
              "unprovable": "遥控事件经 Recd_CtrlRelay 落库(TaskRelay.c:335), 而那在 :282-284 的 ≥75%Un "
                            "许可判定里面 ⇒ 本台 38V 够不到, 继电器不动、事件按设计不产生。要证须把台面电压"
                            "加到 ≥75%Un(本台 ≈165V)后重跑 —— 与 5-9/5-10 判据⑤ 同一条台面理由"},
    }
