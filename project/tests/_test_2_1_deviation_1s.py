from common import runlog

from application import operations as app_ops, meter as app_clocks
# -*- coding: utf-8 -*-
from application.meter import Meter
import datetime
from functools import partial
from application import execution
from project import CURRENT
from swdbg import breakpoint
from swdbg import gdbinit
import application.services_debug.clock_sync

# ---- 断点观测参数(纯数据; `BP_<X>` ↔ `VARS_<X>` 这对命名是承重的, 见模板头) ----


def part_sync(ctx):
    """②③④ 一轮取全部条目: 两根触发通道(帧 / 注入)与两种观测共用同一段判据代码。"""
    app_ops.decoded(Meter.attach(ctx.ser).enter_factory())                      # 凡写参/动作帧, 先 645.factory 进厂内
    # ⚠ 观测一律 attach, **禁用 launch**(launch 会复位表, RAM 态清零)。
    # ⚠ ③ 判据要注入 —— 写入口必须在**会话构造时**点名(`inject_allow`, 见本文件末尾的 `session_kw`),
    #   这是库的设计: "要注入什么"在开会话前就定死, 不能被跑到一半的脚本临时放宽。
    ctx.session()
    # 整片 .out 解一次(要停核遍历, 内部按块喂狗, 收尾放行) —— 之后 `ctx.bp()` /
    # `inject_anchor()` / `decision_anchor()` 一律查这张图, 谁都不再独立反汇编。
    if ctx.g is not None:
        gdbinit.build(ctx.g)
    # 触发通道两根轴(与"观察观测"正交, 见 CLAUDE.md「两种观测」):
    #   ② 走**帧**  —— `hit_bp` = 期望**命中**(跟随支真被走到);
    #   ③ 走**注入** —— 两个方向各一次: `inject_bp`(否定期望) / `inject_hit_bp`(期望命中)。
    # ⚠ `hit_bp` 没会话时**触发照发、返回 None**(降级只能降白盒, 不能降黑盒);
    #   而两个 inject_* 没会话时返回 None 记"没做成"(注入本身就是白盒那一半, 没有黑盒替身)。
    #   三者都不要在脚本里判空 —— 库已经写好了。
    bp = {"follow": ("prev", "Save_DateTime_Data", "Set_MeterTime", 1), "vars": ("objtime",)}
    # ③ 的**判定断点**: 由 `.out` 反汇编现推(`Save_DateTime_Data` 里 `call Diff_Secs` 之后的
    # 第一条条件分支 = `cmp r0,#2` 后面那条 `bcc`)。**地址不出现在本脚本里** —— 它是推出来的,
    # 并随证据一起打印。没有会话时给 None, ③ 的四次据实记"没做成"。
    decide = application.services_debug.clock_sync.resolve_decide(ctx.g)
    ctx.hold(*application.services_debug.clock_sync.clock_sync_evidence(
        ctx.ser,
        hit_bp=partial(breakpoint.fire_hit, ctx.g),
        inject_bp=partial(breakpoint.inject_decide, ctx.g),   # ③ 四次共用(期望哪支由 follow= 给)
        decide=decide,
        # ③a 的不停核窗口**进窗前**放行核心: 上一段注入把它停在停核态, 不放行的话
        # 管理芯钟不走(软件走时)⇒ 窗口整段是个"冻住的读数", 什么都判不出来。
        # 没会话(`ctx.g is None`)时给 None ⇒ 库不调它(纯串口观测本来也没有停核)。
        # ⚠ `ensure_running` 是**会话方法**(不是模块级函数), 故这里取的是**绑好的** `ctx.g.ensure_running`;
        #   写成 `partial(GD.ensure_running, ctx.g)` 会在**调用期**炸 AttributeError(离线 ast 看不见)。
        release=(ctx.g.ensure_running if ctx.g is not None else None),
        bp=bp, wb_waived=ctx.waived), "2-1 同步段")


def cleanup_clock(ctx):
    """收尾段: 拨回**真实时间**(低风险; 拨完表钟就停在当下, 不用再人工校)。

    ⚠ 拨回这一次**必须照样发** —— ② 已经把计量芯钟拨到 +30s 了, 万一 ③ 那段抛出来
      (注入表达式写错就是当场炸, 那正是本仓要的行为), 不拨回的话表钟就停在"未来 30 秒",
      留给下一次跑一个**看着完全合理的错前提**。
    """
    try:
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        runlog.emit('text', "   -- 收尾: 把计量芯钟拨回真实时间 %s(管理芯自动跟随) --" % now, channel='B')
        app_ops.dar_value(app_clocks.set_clock(Meter.attach(ctx.ser), now, chip='计量芯', timeout=3.0))
    except Exception as exc:
        runlog.emit('text', "   !! 收尾拨钟失败(%r)—— 表钟可能停在拨偏后的时刻; "
              "收尾请跑 python scripts/_restore_all.py" % (exc,), channel='B')


if __name__ == "__main__":
    raise SystemExit(execution.run_subitem(
        "2-1 同步时钟·偏差计量芯钟不大于1s", application.services_debug.clock_sync.clock_sync_criteria,
        name="2_1_deviation_1s", parts=[("2-1 同步段", part_sync)],
        gdb=breakpoint, cleanup=[("收尾拨回真实时间", cleanup_clock)],
        session_kw=dict(out=CURRENT.OUT_PATH, watchdog=CURRENT.IWDT_SERV,
                        inject_allow=application.services_debug.clock_sync.inject_allow_names())))
