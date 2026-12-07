# -*- coding: utf-8 -*-
from application import execution
from application.services_debug import watch
from project import CURRENT
from swdbg import breakpoint
from swdbg import gdbinit
import application.services_debug.display_digit

# ---- 子项参数(纯数据) ----
OI = application.services_debug.display_digit.DISPLAY_HARMONIC_OI                      # 反谐波有功: 本台空载下唯一非零的电类
DOT_POINTS = (0, 2, 4)                    # ① 的三个点: 0/2 在配置范围(TAB_DispParaLmt)内, 4 是注入态
BIG_U64 = application.services_debug.display_digit.DISP_BIG_U64                 # ②b 造进位用的注入值(见库段头的门槛推算)

# ---- 断点观测参数(纯数据) ----
# `BP_<X>` ↔ `VARS_<X>` 是**承重的**(scripts/_check_anchors.py 靠它配对, 拿去对源码核
# "要读的变量在断点那一行赋过值没有"): 名字写歪 = 这种观测静默地没人核过。
# 这三对**真的驱动本轮的断点**, 经 `disp_digit_dote/borrow_floor/borrow_write(bp_*=…)` 传进去,
# 不是写在这里做样子的(库里的同名常量只当缺省)。


def _read_gdispara(ser):
    """AA80 直读 `g_DispPara`(16B) → 原始字节, 或 None(读不到)。解码走 `disp_gdispara_decode`。

    这一块是**本脚本唯一一次 AA80 直读**(收尾净零核对): ②b 让固件自己写 EEPROM 之后, 读回来对一眼
    看表有没有被改脏。读不成返回 None ⇒ 收尾那一条记「未经核对」, 不拿没读到的当"已净零"。"""
    name = application.services_debug.display_digit.DISP_VAR
    return watch.watch_vars(ser, [name], tag="收尾 g_DispPara", wait=2.0).get(name)


def part_digits(ctx):
    """1-3 的全部条目 —— **一行一步, 顺序即步骤**: 每行都是库 1-3 段里的一个积木
    (`CB.disp_digit_*`); 读动词(带 ser 的)返回数据, 判据动词返回证据记录, 由 `J.extend` 收账。
    唯一的例外是收尾那次 AA80 直读 —— 它由本脚本的 `_read_gdispara(ser)` 自己做(裸 `watch.*`),
    库只给纯解码 `disp_gdispara_decode(raw)`。
    每个积木自己打印它读了什么、比了什么、判 PASS/TBD/FAIL —— 这一列注释就是全部流程, 不必再翻库。"""
    ser = ctx.ser
    application.services_debug.display_digit.disp_digit_intro()                                        # 开场: 本项在比什么
    ctx.enter_factory()                                        # AA80 与 698 读都在厂内态下才稳
    ctx.session()                                                # 开调试会话(断点/注入观测); 没接 J-Link → None
    # 整片 .out 解一次(要停核遍历, 内部按块喂狗, 收尾放行) —— 之后 `ctx.bp()` /
    # `inject_anchor()` / `decision_anchor()` 一律查这张图, 谁都不再独立反汇编。
    if ctx.g is not None:
        gdbinit.build(ctx.g)

    # ③ 读数侧量纲(串口观测): 位数对象族标量 GET, 再按 4位==6位//100 / 尾数==6位%100 / 2位==6位//10000 判
    got = application.services_debug.display_digit.disp_digit_readings(ser, oi=OI, wait=2.0)
    ctx.J.extend(application.services_debug.display_digit.disp_digit_scale(got))

    # ①②a②b 是 `Disp_Energy` 的函数内局部量 ⇒ **只有断点/注入观测给得出**(外部改参口全注释)。
    # `inj` 是 `with_inject` 的偏函数形状: 没会话时是 None, 三条各自记「没做成」(没有可降级的黑盒替身)。
    inj = ctx.with_inject()
    ctx.J.extend(application.services_debug.display_digit.disp_digit_dote(inj, dot_points=DOT_POINTS, bp_sw=("TaskDisplay.c", 3137), bp_end=("prev", "Disp_Energy", "Decode_MainLine", 2)))
    ctx.J.extend(application.services_debug.display_digit.disp_digit_borrow_floor(inj, bp_sw=("TaskDisplay.c", 3137), bp_end=("prev", "Disp_Energy", "Decode_MainLine", 2)))
    # ⚠ 这一次固件自己会把 Borrow 写进 EEPROM(`Set_DispPara:1850`), 本台没有反向复位口 ——
    #   靠库里的 `then_assigns` 在 `:1849` 改回 0, 让固件亲手写回原值; 收尾再直读核对一次。
    ctx.J.extend(application.services_debug.display_digit.disp_digit_borrow_write(inj, big_u64=BIG_U64, bp_sw=("TaskDisplay.c", 3137), bp_setdp=("prev", "Set_DispPara", "Fetch_CRC", 1)))
    # 收尾净零核对(AA80 直读 g_DispPara —— 读在本脚本, 解码在库)
    ctx.J.extend(application.services_debug.display_digit.disp_digit_netzero(application.services_debug.display_digit.disp_gdispara_decode(_read_gdispara(ser))))


def _banner():
    return "== 1-3 电能数据·支持 2,4 位小数与尾数 | 工程=%s 表号=%s ==" % (
        CURRENT.PROJECT, CURRENT.TABLE_ADDR.hex().upper())


if __name__ == "__main__":
    raise SystemExit(execution.run_subitem(
        "1-3 电能数据·支持 2,4 位小数与尾数", application.services_debug.display_digit.disp_digit_criteria,
        name="1_3_display_digits", parts=[("1-3 位数段", part_digits)],
        gdb=breakpoint, banner=_banner(),
        session_kw=dict(out=CURRENT.OUT_PATH, watchdog=CURRENT.IWDT_SERV,
                        inject_allow=application.services_debug.display_digit.DISP_INJ_VARS)))
