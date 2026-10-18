# -*- coding: utf-8 -*-
from functools import partial
from application import execution
from project import CURRENT
from swdbg import breakpoint
from swdbg import gdbinit
import application.services_debug.frez_year
import application.services_debug.frez_yearstep

# ---- 断点: 模块级**字面量元组** ----
# `scripts/_check_anchors.py` 用 `ast.literal_eval` 抠 `BP_<X>`/`VARS_<X>` 这对名字逐条对源码
# (变量在断点那一行赋过值没有); 写成 `CB.SOMETHING` 那种表达式就抠不出来, 等于没人核过。
# 停点处的**注入前对照量**(证注入确实改了状态)。⚠ **不收 `flag`**: 位置表说它在 `$sp-124` 可读,
# 但 :887 那一停它还没被赋过 —— 声明 `BOOL flag = OTHER;` 在 :871, 真值要到 :895/:903 才写,
# 读回来恒是那个占位值 ⇒ 它做对照量**不带任何信息**(断点体检会照实点出来)。
# ⚠ `frezNum`/`buff` 在 `:1008`/`:1012`/`:1041`/`:1075` 四处都落在同一个可读区间
#   `0x331ec-0x33418` 里(由 `info scope Check_BillFrezY` 的位置表逐区间核过)。
#   **别把 `flag`/`over`/`flg` 加进来** —— 它们在那些断点处是**空洞区间**, 读回来是"读不到",
#   而那看起来像"固件没给值"(取证时会把停错地方误读成固件问题)。
#   ⚠ `frezNum` 是**寄存器驻留**(`$r6`), 只能读、不能按地址写回。

# ---- 判过汇总(纯数据; 每条判据的文字 / crit / falsify 都住这儿, 库不替本子项起名) ----
FALSIFY = {
    "①": "风格判定方向反了(本台实为 TP_Remote) ⇒ 判定体在 :875-878 就 return, `TaskFreeze.c:875` "
         "之后一条指令都不执行, 年阶梯这一路永不执行",
    "②": "边界判定无条件成立 ⇒ 没有跨结算边界也落记录: 写点 :1041/:1075 在普通分钟步进里命中, "
         "或 698 的阶梯结算冻结记录(子类 0x11)记录序号自己推进",
    "③": "未超档那趟也被清零(把 `frezNum != 0` 当成了『要清』) ⇒ 记录尾部那一列被抹平, "
         "写在 :1008 那一停的剂量特征在记录里找不到",
    "④": "超档那趟不清零 ⇒ 或清零点 `TaskFreeze.c:1012` 不被走到, 或走到了却清的不是那一列"
         "(记录尾部仍带着剂量)",
}
LABEL_GATE = "① 风格判定那个断点(TaskFreeze.c:875)停到 + style==TP_Local"
LABEL_ADV = "② 没有跨结算边界 ⇒ 阶梯结算冻结记录不推进"
LABEL_CARRY = "③ 未超档那趟(`over == FALSE`)档位电量结转"
LABEL_OVER = "④ 超档那趟(`frezNum > frezAdd`)清零被执行且记录那一列被清零"


def part_year_step(ctx):
    """11-1 的全部条目 —— **一行一步, 顺序即步骤**: 每行都是库 11-1 段里的一个积木
    (`CB.year_step_*`); 读动词返回数据, 判据动词返回证据记录, 由 `ctx.J.extend` 收账。
    每个积木自己打印它读了什么、比了什么 —— 这一列注释就是全部流程, 不必再翻库。"""
    ser = ctx.ser
    ctx.session()                          # 观测一律 attach(**禁用 launch**: launch 复位表、RAM 清零)
    # 整片 .out 解一次(要停核遍历, 内部按块喂狗, 收尾放行) —— 之后 `ctx.bp()` /
    # `inject_anchor()` / `decision_anchor()` 一律查这张图, 谁都不再独立反汇编。
    if ctx.g is not None:
        gdbinit.build(ctx.g)
    g = ctx.g
    # 递**断点元组**而不是已挂好的 bpno: 库原语见到元组都会自己挂、**命中与没命中两条路都撤**。
    wb = {"arm": lambda a: ctx.bp(a),
          "wait": partial(breakpoint.wait_at, g),
          "neq": partial(breakpoint.expect_no_hit, g),
          "inj": partial(breakpoint.inject_hit, g)} if g is not None else None
    application.services_debug.frez_yearstep.year_step_intro(wb is not None, ctx.waived)              # 开场: 本段在造什么
    ctx.enter_factory()                                       # 发送 → 管理芯: 进厂内(记录读回受安全判定管)
    pre = application.services_debug.frez_yearstep.year_step_read_row(ser, "基线")                     # 读: 记录最新一条(② 与它比推进)
    base_raw = application.services_debug.frez_yearstep.year_step_read_raw(ser, "基线")                # 读: 那一列原始字节(③④ 与它比剂量)
    # ② 白盒半边: 普通分钟步进里两个写点都不该命中(窗口 70s, 必然含一个自然分钟步进)
    ctx.J.extend(application.services_debug.frez_yearstep.year_step_neg(wb, bp_month=("prev", "Check_BillFrezY", "Write_FrezData", 1), bp_year=("prev", "Check_BillFrezY", "Write_FrezData", 2), write_vars=("frezNum", "buff"),
                                  crit="②", falsify=FALSIFY["②"]))
    # ① 风格判定方向: 等 :875 自然命中, 读那刻的 TAB_MeterSty.style
    ctx.J.extend(application.services_debug.frez_yearstep.year_step_gate(wb, bp_gate=("TaskFreeze.c", 875), gate_vars=("TAB_MeterSty.style",), crit="①",
                                   falsify=FALSIFY["①"], label=LABEL_GATE))
    mid = application.services_debug.frez_yearstep.year_step_read_row(ser, "普通分钟步进走完")          # ② 黑盒半边: 没推进才算达成
    ctx.J.extend(application.services_debug.frez_yearstep.year_step_advance(pre, mid, crit="②", falsify=FALSIFY["②"], label=LABEL_ADV))
    # ③ 结转那趟: 停 :887 注入年份 −1 ⇒ 等 :1008 那一停写非零剂量
    # ⚠ 为什么非注入不可: 跨年边界帧通道造不出(没有口能写 `g_HisTime`, 也没有口写记录正文那一列);
    #   本台那一列当前值是 0, 源为 0 时「结转」与「清零」写出来一模一样 ⇒ 光读记录分不开。
    # ⚠ 剂量只能写在 :1008 那一停 —— :1004 `Prep_ObjData` 会把记录正文重新填一遍, 写在 :887 会被它覆盖。
    recs, r3 = application.services_debug.frez_yearstep.year_step_carry(wb, bp_inj=("TaskFreeze.c", 887), bp_over=("TaskFreeze.c", 1008), at_vars=("g_CurTime", "g_HisTime", "buff"),
                                  write_vars=("frezNum", "buff"), assigns=application.services_debug.frez_year.BFY_INJ_ASSIGN,
                                  dose=application.services_debug.frez_yearstep.YST_DOSE_ASSIGN, crit="③", falsify=FALSIFY["③"],
                                  label=LABEL_CARRY)
    ctx.J.extend(recs)
    ctx.J.extend(application.services_debug.frez_yearstep.year_step_judge_carry(ser, r3, base_raw, crit="③", falsify=FALSIFY["③"],
                                          label=LABEL_CARRY))
    # ④ 超档那趟: 停 :887 注入年份 −5 ⇒ 等清零句 :1012 命中
    # ⚠ 不另开一个「清零点未命中」的否定期望: `inject_hit` 在 :1008 写完剂量就放行了, 那时 :1012 的
    #   断点还没挂上 ⇒ 那种窗口必然「超时达成」, 是静默无效的。改用等价的黑盒读数 —— 唯一能抹掉那
    #   4 个字节的地方就是 :1012(:1075 只读不写) ⇒ 「记录尾部还找得到剂量」与「:1012 没被执行」同一件事。
    recs4, r4 = application.services_debug.frez_yearstep.year_step_over(wb, bp_inj=("TaskFreeze.c", 887), bp_clear=("prev", "Check_BillFrezY", "Set_Data", 1), at_vars=("g_CurTime", "g_HisTime", "buff"),
                                  clear_vars=("frezNum", "buff", "off"), assigns=application.services_debug.frez_year.BFY_INJ_ASSIGN,
                                  dose=application.services_debug.frez_yearstep.YST_DOSE_ASSIGN, crit="④", falsify=FALSIFY["④"],
                                  label=LABEL_OVER)
    ctx.J.extend(recs4)
    ctx.J.extend(application.services_debug.frez_yearstep.year_step_judge_over(ser, r4, crit="④", falsify=FALSIFY["④"], label=LABEL_OVER))


def _banner():
    return ("== 11-1 年阶梯(与 4-7 共用 Check_BillFrezY) | 工程=%s 表号=%s ==\n"
            ".. 驱动=自然分钟步进(不发表钟帧); 本台 frezAdd=%d(年差 ≥%d 才超档); "
            "白盒停 %s(风格判定)/%s(月支写点否定期望)/%s(年支写点否定期望); "
            "两趟靠停 %s 注入造(年字节回退 + 12B 日期表写在栈上 `buff`, 参数区一个字节都不动), "
            "剂量写在 %s 那一停(等 %s 命中)"
            % (CURRENT.PROJECT, CURRENT.TABLE_ADDR.hex().upper(), application.services_debug.frez_year.BFY_FREZ_ADD, application.services_debug.frez_year.BFY_FREZ_ADD + 1,
               breakpoint.text(("TaskFreeze.c", 875)), breakpoint.text(("prev", "Check_BillFrezY", "Write_FrezData", 1)), breakpoint.text(("prev", "Check_BillFrezY", "Write_FrezData", 2)),
               breakpoint.text(("TaskFreeze.c", 887)), breakpoint.text(("TaskFreeze.c", 1008)),
               breakpoint.text(("prev", "Check_BillFrezY", "Set_Data", 1))))


if __name__ == "__main__":
    raise SystemExit(execution.run_subitem(
        "11-1 年阶梯(未超档结转/超档清零/698 读回那一列)",
        application.services_debug.frez_yearstep.year_step_criteria,
        name="11_1_year_step",
        parts=[("11-1 年阶梯段", part_year_step)],
        gdb=breakpoint, banner=_banner(),
        # ⚠ `inject_allow` 必须在**会话构造时**点名 —— 白名单精确匹配符号名, 事后补不了。
        session_kw=dict(out=CURRENT.OUT_PATH, watchdog=CURRENT.IWDT_SERV,
                        inject_allow=application.services_debug.frez_yearstep.year_step_inject_allow())))
