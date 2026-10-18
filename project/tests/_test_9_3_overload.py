# -*- coding: utf-8 -*-
from functools import partial
from application import execution
from project import CURRENT
from swdbg import breakpoint
from swdbg import gdbinit
import application.services_debug.events

# ---- 断点: 模块级**字面量元组** ----
# `scripts/_check_anchors.py` 用 `ast.literal_eval` 抠 `BP_<X>`/`VARS_<X>` 这两个名字逐条对源码
# (变量在断点那一行赋过值没有); 写成 `CB.SOMETHING` 那种表达式就抠不出来, 等于没人核过。
# ⚠ 这里**逐字保留 5-2 那一组**(两次跑用同一组断点, 差异才归因得了)。
# ⚠ 上面七个量都是**全局量** ⇒ 在 `:1882` 那一停全部可读。它们给的是**注入前**的读数, 用来证明
#   "这一次真把值改掉了"(只看 injects 的话, "注入生效"与"恰好注在原值上"长得一样)。
#   `g_EventFlg[idx]` 是那个**去抖移位寄存器**: `:1984` 每拍左移一位、`:1985` 在 `state[i]==TRUE`
#   时置最低位、`:1993` 在低三位满时把 `state[i]` 抬成 TRUE —— 三者自锁, 一旦满就再不衰减。
#   稳态下 `g_EventSta[idx] != state[i]` 时去抖照样累加(`:2019`), 累到 delay 就走到调用点 ⇒
#   "这一次注入为什么没落地"要看它是不是满量程(见 `_meas_event_roundtrip` 的补完段)。
#   ⚠ **不许**把 `limit`/`i`/`sFlag` 加进来 —— `info scope Chk_OverLoad` 说那一停它们没有位置区间
#     (`i` 是空洞), 读回来是"读不到", 而那看起来像"固件没给值"。
# ⚠ `buff`/`g_EngyData` 是 `INT8U` 数组 —— gdb 按**字符串字面量**印(`"\001\002…"`), 不是 `{1,2,3}`。
#   库里的 `gdb_bytes` 就是为这个单列的(拿 `_gdb_ints` 抠会把八进制当十进制、把可打印字符整个丢掉)。
# ⚠ `sta` 在 0x25f3a 就死了 ⇒ 两个写库位置的 VARS 里都不能带它 —— 只有 `BP_GUARD` 那一停读得到。


def part_overload(ctx):
    """一段 = 9-3 的全部条目(与 5-2 同一段代码、同一批判据): 基线 → 否定期望 → 发生 → 恢复 → …"""
    # ---- 开调试会话(断点观测)。台面没接 J-Link / 用户指定只做黑盒 ⇒ None, 白盒那几条记"没做成" ----
    # ⚠ 观测一律 attach(**禁用 launch**: launch 会复位表、RAM 态清零); 见 CLAUDE.md 调试链纪律 1。
    ctx.session()
    # 整片 .out 解一次(要停核遍历, 内部按块喂狗, 收尾放行) —— 之后 `ctx.bp()` /
    # `inject_anchor()` / `decision_anchor()` 一律查这张图, 谁都不再独立反汇编。
    if ctx.g is not None:
        gdbinit.build(ctx.g)
    g = ctx.g
    # 递**断点元组**而不是已挂好的 bpno: 库原语见到元组都会自己挂、**命中与没命中两条路都撤**。
    # 传 bpno 则撤不撤只由调用方管, 万一没命中就留在槽里 —— 那是"核被自己撂停、其后串口全哑"的来源。
    # `hit`(`wait_hit`)只在库的 pre-flight 用: 先停一次 BP_JUDGE 读参数区门槛, 好知道
    # `:1883 if (limit != 0)` 这个判定在本台是开着还是关着 —— 关着的话, 靠注入造触发条件的那几条
    # 否定期望段会"如期"报"没走到"(`inject_miss` 的 ok=True), 那是**假通过**。库据此改记"本台证不了"。
    wb = {"inj": partial(breakpoint.inject_hit, g),
          "neq": partial(breakpoint.expect_no_hit, g),
          "hit": partial(breakpoint.wait_at, g),
          # ⚠ `hold`(逐拍重注)不是可选项 —— **与 5-2 那份一字不差**: 本项与 5-2 走同一段固件、
          #   同一支「发生」段, 判据条件同样每周期被数据通路刷回原值, 单次注入只成立一拍。
          #   2026-09-18 实测漏过这一行: 那一趟回退到 `inj`, 日志里打印了「本次没给 hold ⇒ 回退到
          #   单次注入 … 那不是固件没落库的证据」, 结果 ① 判失败 —— 而它**不是固件的账**。
          #   漏在这里比漏在别处更阴: 结论仍是个像样的 FAIL, 只是归错了人。
          "hold": partial(breakpoint.inject_hold, g)} if g is not None else None
    ctx.hold(*application.services_debug.events.overload_roundtrip(
        ctx.ser, wb=wb, wb_waived=ctx.waived,
        bp_judge=("TaskMetering.c", 1882), bp_call=("prev", "Chk_OverLoad", "Recd_OverLoad", 1), bp_wrs=("prev", "Recd_OverLoad", "Write_RecdData", 1), bp_wre=("prev", "Recd_OverLoad", "Write_RecdData", 3), bp_guard=("TaskMetering.c", 3611),
        judge_vars=("g_SFlag", "g_PowP[0]", "g_EventSet.OverLoadPlower", "g_EventSet.OverLoadDelay",               "g_EventSta[21]", "g_EventTmr[21]", "g_EventFlg[21]"), call_vars=("i", "delay"), wrs_vars=("idx", "id", "buff", "g_EngyData"), wre_vars=("idx", "id", "buff"),
        guard_vars=("sta", "id", "buff[3]", "buff[4]", "buff[89]", "buff[90]")),
        "9-3 过载事件段(附录E 复验)")
    # ⚠ 注入表达式表(`OVL_INJ_ON/OFF/_FAST/_HEAL`)**不往这里传** —— 它们住库里, 且
    #   `CB.ovl_inject_allow()`(下面 `session_kw` 那句)就是从它们推出来的白名单。
    #   再递一份进来 = 同一件事有两个事实源, 而两者一旦分叉, 白名单会放行一个表里没有的表达式,
    #   `Session.inject()` 当场抛 `GdbError`(精确串匹配), 现象却是"注入没做"。
    # ⚠ 判据条目也**不另抄一份**: `CB.overload_criteria()` 与 5-2 共用(9-3 规格原文即「判据同 5-2」)。


def _banner():
    return ("== 9-3 测量及监测·过载(附录E 复验) | 工程=%s 表号=%s ==\n"
            ".. **与 5-2 同一段固件、同一批判据、同一组断点** —— 本项证的是可复现性, 不是新覆盖;\n"
            ".. 触发=**注入**(g_PowP 恒 0 + 相启动判定常闭 ⇒ 帧通道造不出过载); "
            "停 %s 一次写 %d 样(PowP 越限 + 清 g_SFlag 的 A 相位 + 去抖计时), 参数区一个字节都不动; "
            "白盒停 %s(调用点/读 delay)/%s(「记录开始」写库位置)/%s(「记录结束」写库位置)"
            % (CURRENT.PROJECT, CURRENT.TABLE_ADDR.hex().upper(),
               breakpoint.text(("TaskMetering.c", 1882)), len(application.services_debug.events.OVL_INJ_ON_FAST),
               breakpoint.text(("prev", "Chk_OverLoad", "Recd_OverLoad", 1)), breakpoint.text(("prev", "Recd_OverLoad", "Write_RecdData", 1)), breakpoint.text(("prev", "Recd_OverLoad", "Write_RecdData", 3))))


if __name__ == "__main__":
    raise SystemExit(execution.run_subitem(
        "9-3 测量及监测·过载(附录E 复验: 与 5-2 同一个断点, 发生/恢复两笔 + 去抖秒数 + 电量快照)",
        application.services_debug.events.overload_criteria,                     # 与 5-2 **同一份**预设条目(规格原文「判据同 5-2」)
        name="9_3_overload",
        parts=[("9-3 过载事件段(附录E 复验)", part_overload)],
        gdb=breakpoint, banner=_banner(),
        # ⚠ `inject_allow` 必须在**会话构造时**点名 —— 白名单精确匹配符号名, 事后补不了。
        session_kw=dict(out=CURRENT.OUT_PATH, watchdog=CURRENT.IWDT_SERV,
                        inject_allow=application.services_debug.events.ovl_inject_allow())))
