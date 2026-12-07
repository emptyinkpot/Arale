# -*- coding: utf-8 -*-
"""keep_698 —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from meterlib.p698 import encode_request

from application import operations as app_ops, meter as app_clocks
from application.meter import Meter

from common import runlog

from meterlib.p698 import DAR, build_timetag698

from application.services_debug.keep import _kp_gdb_u8, kp_state_txt



# ==================== 12-1『保电功能·保电/解除』698 Action 通道(2026-09-21 建) ====================

#   判过: 保电期间拉闸被拒且回明确错误; 解除后命令可执行; 保电位正确上报
#
# ---- 与 10-1 的关系: 同一段裁决, 两条不同的入口 ----
#   10-1 走 **645** CMD_CtrlRelay(DLT645App.c:3428 → :3504, 操作字 DAT4 = 0x3A 保电 / 0x3B 解除);
#   12-1 走 **698** Action_Control(DLT698App.c:11652, OMD 0x80017F 保电 / 0x800180 解除 → :11798)。
#   两条入口汇合到**同一个** Set_RelayCmdR(TaskRelay.c:818) ⇒ 裁决层那几条两边同形(兄弟复用);
#   12-1 独有的是**698 这条入口本身** —— 10-1 的积木只建了 645 半支, 它自己在 details 里写着
#   「698 那条入口本库没有建通道, 未证」。本段就是把那半支补上。
#
# ---- 698 Action 那帧长什么样(逐字节, 源 = 本表固件) ----
#   APDU = `07 01 <PIID> <OMD4> <参数数据元素> <时标域>`
#     · Check_TimeTag(DLT698App.c:16411-16437) 从 tag=3 起 +4 跳掉 OMD, 再用 Spread_StructArray
#       量出参数长度 —— 所以**时标域紧跟在参数之后**;
#     · 时标域 = **11 字节** `01 <年2B大端> <月 日 时 分 秒> <TI> <gap2B大端>`(:16476-16483),
#       长度必须恰 `tag + 11 == apduIn`, 否则 DAR_ErrorApdu(253);
#     · 不带时标 = 一个 `00` 字节, 长度必须恰 `tag + 1 == apduIn`。
#
# ⚠ **时标是这条入口的闸, 不是可选装饰** —— Action_Control 里 跳闸(:11682)/保电(:11763)/解除(:11778)
#   每一支都先判 `if (g_TimeTag[0] != 0x01) { DAR = DAR_TimeStamp; break; }`, 于是**不带时标的帧
#   根本到不了 Set_RelayCmdR**。动作请求在这些 OMD 上需要有效的时间标签。
#   冻结动作允许省略时间标签。带标签时的放行条件(:16530)为
#   `表钟 <= 标签时刻 + gap`, 单向 —— 表钟快过窗口才被拒 ⇒ 时标取**刚读回来的表钟**加
#   `TI=1(分)/gap=1` 的一分钟窗口即可(见 `keep698_timetag`)。
#
# ⚠ **保电/解除在 698 上还多一道 645 上没有的闸**: 两支都先判 `TAB_MeterSty.relay ∈ {TP_In, TP_Ex}`,
#   不是就 `DAR = DAR_RefuseOp(3)` 早退(:11758 / :11773)。645 那条入口没有这道判定
#   (:3452 判的是厂内/密码) ⇒ 本台若 relay 不属于这两种, 698 保电**结构上做不成** ——
#   那是表型/台面事实, 判据③ 会把 DAR 原样记进 detail 而不是记成固件错。
KEEP698_OMD_ON = "80017F00"          # 投入保电(参数::NULL)


KEEP698_OMD_OFF = "80018000"         # 解除保电(参数::NULL)


KEEP698_OMD_DROP = "80008100"        # 遥控跳闸(参数::array<struct{OAD,unsigned,long-unsigned,bool}>)


KEEP698_NULL = bytes([0x00])         # 「参数::NULL」的数据元素 = 一个类型字节


KEEP698_DAR_TIMESTAMP = 32           # DAR_TimeStamp(TaskComm.h)


# 时标被拒时 `Action_Control` 调 `Set_CtrlStat(ER_InvalidTmr)`(:11805)。⚠ 但那一位**落不到 bit4**:
# `Set_CtrlStat`(TaskComm.c:1251-1255)把 `ER_ErrorMAC` 与 `ER_InvalidTmr` **归并成 `ER_Password`**
# 再取位 —— 于是线上拒绝理由从"时间无效"被有意改写成"密码错", g_CtrlStat[1] = 1<<2 = 0x0004。
# 本台实测值就是 0x0004(见 log/), 不是 0x0010; 0x0010 是按 ER_InvalidTmr=16+4 硬推的错值。
KEEP698_CTRLSTAT_TMR = 0x0004




def keep698_drop_param(lag=0, duration=0, auto=0, oad="00000000"):
    """遥控跳闸(0x800081)的参数 —— 照固件 `T_RelayOff`(DLT698App.c:607-615) 逐字节编码。

    `T_RelayOff` = `D_Array,1, D_Struct,4, D_OAD, D_Unsigned, D_LongUnsigned, D_Bool` ⇒ 线上是
    `01 01 | 02 04 | 51 <OAD4> | 11 <告警延时> | 12 <限电时间2B> | 03 <自动合闸>`(共 16B)。
    ⚠ **OAD 那格是 `51` 不是 `09`** —— 类型码 `D_OAD = 81 = 0x51`(DLT698App.c:158 的 `D_` 枚举)。
      `0x09` 是 `D_OctetString`, 在 `Spread_NormalData`(:15893-15937)的 switch 里**没有 case**,
      落到 `default: len = 0`; 于是 APDU 预扫那一步(:16411-16437)算出 `length == 0` 当场
      `return DAR_ErrorApdu(253)`, 帧**根本进不了 Action_Control**, 断点自然一次都不命中。
      实测指纹: 同一条 OMD 换 `51` 之前回 253、换之后 DAR=0 —— 预扫与 OMD 无关、时标字节两帧相同,
      所以 参数是唯一的变量。
    ⚠ **这不是猜的**: Action_Control 直接按 `pInput[14]` / `pInput[16..17]` / `pInput[19]` 取这三个值
      (:11687 / :11690 / :11695)。把上面那串按 pInput[4] 起数一遍, 三个下标**恰好**落在编码好的
      三格里 —— 对得上就是这份布局的凭据;**对不上就取到类型字节**, 于是 lag/duration 读出离谱的值
      或走错分支。所以这条编码本身是**可证伪**的, 不是照着注释抄的。
    `duration == 0` ⇒ `CMD_RelayOff`(直接拉闸); 非 0 且 auto==1 ⇒ 预跳闸1(:11695-11701)。
    """
    o = bytes.fromhex(oad.replace(" ", "")) if isinstance(oad, str) else bytes(oad)
    if len(o) != 4:
        raise ValueError("继电器 OAD 须 4 字节, 收到 %r" % (oad,))
    return (bytes([0x01, 0x01, 0x02, 0x04, 0x51]) + o
            + bytes([0x11, lag & 0xFF])
            + bytes([0x12, (duration >> 8) & 0xFF, duration & 0xFF])
            + bytes([0x03, 1 if auto else 0]))




def keep698_timetag(ser, wait=2.0):
    """时标 = **刚读回来的表钟**, `TI=1(分) / gap=1`(一分钟窗口) → 11 字节; 读不到表钟 → None。

    为什么取表钟而不取本机时间: 窗口是拿**表钟**跟标签时刻比的(:16528 `pGet_Time(EM_Sec)`),
    取本机时间就得先信"两块表钟同步"。读回来多少就写多少, 窗口开一分钟, 一次交换稳稳落在里面。
    """
    ts = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=wait, quiet=True))
    if not ts:
        return None
    return build_timetag698(int(ts[0:4]) - 2000, int(ts[5:7]), int(ts[8:10]),
                            int(ts[11:13]), int(ts[14:16]), int(ts[17:19]), ti=1, gap=1)




def keep698_send(ser, omd, param, timetag=None, wait=3.0, head=""):
    """发一帧 698 Action(管理芯) + 解 `87 01` 应答 → `(dar, ack, frame)`; dar=None = 没收到/认不出。

    `timetag=None` 传下去就是 p698 的"不带时标"形(一字节 `00`), 不是"忘了给" —— 判据③ 要的正是那一次。
    """
    ack = Meter.attach(ser).exchange(encode_request('action',3,omd,data=param,timetag=timetag),timeout=wait)
    frame = ack['request_frame']
    dar = ack.get("dar") if ack else None
    runlog.emit('operation',
        name=head,
        frame=frame,
        detail='DAR=%d(%s)' % (dar, DAR.get(dar, '?')) if dar is not None else '无应答 / 不是 87 01 动作应答',
        ok=dar == 0, channel='A')
    return dar, ack, frame




def keep698_intro(have_wb, wb_waived=False):
    """第一步 · 开场: 本段走哪条入口、本次有没有断点会话 —— 只打印, 不判。"""
    runlog.emit("text", "\n===== 12-1 保电·解除: 698 Action 0x80017F/0x800180 (裁决锚点 TaskRelay.c:851) =====", channel='A')
    if not have_wb and not wb_waived:
        runlog.emit("text", "   !! 本次无调试会话 → 断点观测(白盒)整体**未做**; 本次范围 = 仅黑盒"
              "(对外行为可判, 『裁决算出来的新态是什么』未取证 —— 见 CLAUDE.md「凭什么算「真实测试」·两种观测」)", channel='A')
    elif not have_wb:
        runlog.emit("text", "   -- 本次**用户指定**只做黑盒(串口观测) ⇒ 断点观测(白盒)按指定不做(J 列须记明本次范围)", channel='A')




def keep698_step_decode(omd, op_txt, res, s_before, s_after, ctrl, hit):
    """把**脚本当场读过的那几个数**装配成这一步的 `step` —— 纯解码, 一次串口都不碰。

    `s_before` / `s_after` = 那两次 `g_RelayCmd[0]` 的读数(int 或 None);
    `ctrl` = `kp_ctrlstat_word` 解出的 `g_CtrlStat[1]`; `res` = `keep698_send` 的应答三元组;
    `hit` = 断点那一次的记录(没会话时 None)。
    """
    dar, _ack, _fr = res if res else (None, None, None)
    vals = (hit or {}).get("vars") or {}
    return {
        "omd": omd, "op_txt": op_txt, "dar": dar, "ctrl": ctrl,
        "s_before": s_before, "s_after": s_after,
        "new_sta": _kp_gdb_u8(vals.get("newSta")), "cmd_got": _kp_gdb_u8(vals.get("cmd")),
        "hit": hit,
        "s_before_txt": kp_state_txt(s_before), "s_after_txt": kp_state_txt(s_after)}




def keep698_judge_action(step, cmd_want, expect, *, dar_want=None):
    """判①/②/④/⑥ · 这一帧的结果: 断点解出的行号 == `cmd_want`, 新态落在 `expect`, 线上 DAR 对得上。

    `expect` 给一个值 = 落的就是表值那一格; 给一组 = 落在其中即可(保电位是两态)。
    `dar_want=None` = 这一条不比线上应答(①/② 只判"入口走通"这件事, 线上那半由别的条目管)。
    """
    if step["new_sta"] is None:
        return None, "断点没停到/没读到 newSta ⇒ 这一格没做成"
    want = tuple(expect) if isinstance(expect, (tuple, list, set, frozenset)) else (expect,)
    ok = (step["cmd_got"] == cmd_want) and (step["new_sta"] in want)
    if dar_want is not None:
        ok = ok and (step["dar"] == dar_want)
    return ok, "断点 cmd=%s(应 %s) newSta=%s(应 %s)%s | 线上 DAR=%s | g_RelayCmd[0] %s→%s" % (
        step["cmd_got"], cmd_want, kp_state_txt(step["new_sta"]), [kp_state_txt(v) for v in want],
        "" if dar_want is None else "(应 %s)" % dar_want, step["dar"],
        step["s_before_txt"], step["s_after_txt"])




def keep698_judge_timetag(step, s_pre, dar_want=KEEP698_DAR_TIMESTAMP,
                          ctrl_want=KEEP698_CTRLSTAT_TMR):
    """判③ · 这条入口的时标闸在起作用: 不带时标那帧应回 `DAR_TimeStamp`, 控制状态字落下原因位,
    且命令状态原地不动(闸把它挡在裁决层之前, `:11763` 的时标判定在做 `Set_RelayCmdR` 之前)。
    """
    if step["dar"] is None:
        return None, "不带时标那帧没收到认得出的应答 ⇒ 这一次没做成"
    ok = (step["dar"] == dar_want) and (step["ctrl"] == ctrl_want) \
        and (step["s_after"] == s_pre) and (s_pre is not None)
    return ok, "DAR=%s | g_CtrlStat[1]=%s(应 0x%04X) | g_RelayCmd[0] %s→%s" % (
        step["dar"], "读不到" if step["ctrl"] is None else "0x%04X" % step["ctrl"], ctrl_want,
        step["s_before_txt"], step["s_after_txt"])




def keep698_end_notes(have_wb, wb_waived=False):
    """收尾把本次够不到的那两块讲明白 —— 只打印, 不记条目(它们不是判据, 是本次范围)。"""
    if not have_wb:
        runlog.emit("text", "   · 未做: 断点观测(白盒) —— %s; 要证『OMD 解出来的就是那一个 cmd、裁决算出来的 "
              "newSta 就是 TAB_RelaySta 那一格』需接探针重跑(断点 = TaskRelay.c:851, 见脚本 BP_STA)"
              % ("用户本次指定只做黑盒" if wb_waived else "本次无调试会话"), channel='A')
    runlog.emit("text", "   · 本次走的是 **698 Action** 那条入口(DLT698App.c:11652 → :11798); 645 那条入口"
          "(DLT645App.c:3428 → :3504)是 10-1 的地盘。两条入口汇合到同一个 Set_RelayCmdR, "
          "裁决层那几条两处同形 —— 本条只证 698 这一条真能到得了。", channel='A')




def keep698_criteria():
    """12-1『保电功能·保电/解除』的预设条目。

    ⚠ ①/②/③ 是**本条独有**的: 它们证的只是"698 这条入口", 而 10-1 的积木只建了 645 半支
      (10-1 自己的 details 里写着 698 那条未证)。④⑤⑥⑦ 与 10-1 的 ②③⑤⑥ 同形 ——
      同一段裁决代码(TaskRelay.c:818)的两个触发器, 兄弟复用, 不是重测。
    ⚠ ④ 与 ⑤ **不是重复**: 线上应答只装得下"被拒"(DAR_RefuseOp), 而**具体拒在哪条规矩上**只落在
      `g_CtrlStat[1]` 的位上 —— ④证"拒了", ⑤证"按保电那条规矩拒的"。依据见 10-1 段头注。
    ⚠ ④/⑥ 的 `newSta` 与 `cmd` 都读自同一个断点(`TaskRelay.c:851`) —— 那是 `Set_RelayCmdR` 里
      `cmd` 与 `newSta` **唯一**同时读得到的点(`info scope` 核过; `:859` 两者都在空洞里)。
    ⚠ ⑧ 本台证不了: 遥控事件经 `Recd_CtrlRelay` 落库, 而那在 TaskRelay.c:282-284 的 **≥75%Un 许可判定**
      里面 —— 本台实测 38V 够不到 ⇒ 继电器不动、事件按设计不产生(与 10-1 判据⑦ 同一条台面理由)。
    """
    return {
        "①": "698 保电入口走通: Action 0x80017F 走到裁决层 —— 停 TaskRelay.c:851 且 "
              "cmd == CMD_InKeep(5)、newSta ∈ {ST_AllowOnKp, ST_RelayOnKp}",
        "②": "698 解除入口走通: Action 0x800180 在同一处 cmd == CMD_OutKeep(6), "
              "newSta 落回普通合闸态(表第 7 行 6/8)",
        "③": "698 这条入口的时标闸在起作用: 同一 OMD **不带时标** ⇒ 线上 DAR_TimeStamp(32)、"
              "g_CtrlStat[1] == 0x0004(ER_InvalidTmr 在 Set_CtrlStat 里被归并成 ER_Password 那位)、"
              "命令状态原地不动",
        "④": "保电期间拉闸**(698 0x800081)** 被拒: 线上 DAR_RefuseOp(3), 裁决定在 newSta == ST_Error0, "
              "操作字解到拉闸那一行(cmd == CMD_RelayOff(0) = TAB_RelaySta 第 1 行)",
        "⑤": "被拒的具体原因是 ER_RlyOffKeep 而不是密码判定: g_CtrlStat[1] == 0x0020(bit5)",
        "⑥": "解除后拉闸放行: 线上 DAR_Success(0) 且裁决定在表值上(TAB_RelaySta[拉闸][解除后现态-1])",
        "⑦": "保电位正确上报: 保电态下 645 运行状态字3(DI 04000503)第二字节 bit4 置位, 解除后清零",
        "⑧": {"text": "事件正确: 保电/解除/拉闸各落一条对应事件记录",
              "unprovable": "遥控事件经 Recd_CtrlRelay 落库(TaskRelay.c:335), 而那在 :282-284 的 ≥75%Un "
                            "许可判定里面 ⇒ 本台 38V 够不到, 继电器不动、事件按设计不产生。要证须把台面电压"
                            "加到 ≥75%Un(本台 ≈165V)后重跑 —— 与 5-9/5-10 判据⑤、10-1 判据⑦ 同一条台面理由"},
    }
