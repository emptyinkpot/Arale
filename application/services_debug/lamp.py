# -*- coding: utf-8 -*-
"""lamp —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog
from swdbg import breakpoint
from meterlib.p698 import encode_frame, encode_request

from meterlib.transport import exchange_bytes

import time

from common import judge


from application.services_debug.energy import _rec_bag, _rec_close, kwh_num
from application.services_debug.frame_dispatch import DISP_OAD, DISP_PORT_BLE, _disp_port_name



# ============ 8-7 通信唤醒点亮背光(蓝牙口发 698 读表钟 + 停通信唤醒投递点) ============
# 只做**蓝牙口**那一条路: 投唤醒消息那一句写在 `if (port == PT_BLE_M)` 里(DLT698Link.c:321-324),
# 485 口走到那里不投 —— 拿 485 口跑, 判出来的是"这条通路不投唤醒消息", 不是"背光会不会亮"。
LAMP_TICK = "u32LampTicker"       # TaskDisplay.c:73 static __no_init INT32U —— 背光精确计时


DISP_STAT = "g_DispStatus"        # TaskDisplay.c:50 static __no_init ST_DISP —— 显示状态


DISP_SLCT = "g_DispPara[SlctT]"   # TaskDisplay.c:60 的 static 数组; 下标用 TaskDisplay.h 的枚举名,


#                                   不写字面量(枚举序不是身份, 见 CLAUDE.md 第 22 条)
C_SYS_TICK = 64                   # Config\MengXi\UserCfg.h:125 —— 背光计时中断 64 Hz


DISP_ST_STOP = "ST_StopDisp"      # 息屏态(TaskDisplay.c:1151 SwTo_StopMode 写的那个值)


LAMP_BASE_KEYS = (LAMP_TICK, DISP_STAT, DISP_SLCT)   # 发帧前那一次基线回读的三个量




def lamp_wake_criteria():
    """8-7 的**预设判据条目**。

    为什么不判"背光那个 GPIO": 背光由 `TaskSystem.c:413` 每轮按 `Get_LampTimer()` 开/关,
    而 `Get_LampTimer()` 为真有两路 —— `u32LampTicker != 0` **或** `g_DispStatus == ST_FullDisp`。
    上电那一段本来就是全屏、灯本来就在亮, 所以"灯亮着"答不出"是不是这一帧点亮的";
    `u32LampTicker` 只由一个赋值点、一个递减点管, 它变了才归得到这一帧头上。
    """
    return {
        "①": "通信唤醒的投递点被执行: 蓝牙口发一帧 698 读表钟(单播本表地址), 3 s 内停在 "
              "Application\\DLT698Link.c:324(Analyse_698Prot 里蓝牙口那一支的 "
              "Post_Message(ID_TaskDisplay, MSG_DispWake)), 且停住时读回入参 port == 4(PT_BLE_M)",
        "②": "背光计时器被置上: 发帧前基线 u32LampTicker == 0, ① 那一停放行后等 1.5 s 叫停回读 "
              "u32LampTicker != 0",
        "③": "亮显时长等于该表参数: ② 那次回读 u32LampTicker == g_DispPara[SlctT] × C_SysTick"
              "(C_SysTick=64,Config\\MengXi\\UserCfg.h:125;SlctT 默认 10 ⇒ 640)",
        "④": "到时熄灭: 从 ① 那一停放行起等满\"③ 判出的时长 + 1 s\"叫停回读 u32LampTicker == 0, "
              "且 ② 那次读到过非 0",
        "⑤": "液晶从息屏态被唤醒: 发帧前基线 g_DispStatus == ST_StopDisp, 发帧后回读 != ST_StopDisp",
    }




def _send_clock_698_lamp(ser, frame, oad, wait=2.0):
    """8-7 的触发动作: 把这帧发出去并收应答(由 `with_trigger` 放在**后台线程**里跑)。

    ⚠ 功能名里**不写协议词** —— "[698]" 那一格是帧自己的属性(`frame_types.Frame`), 再写一遍
      就是两条通道说同一件事(`_check_loghead` 判据③)。
    """
    return exchange_bytes(ser, frame, wait=wait, tag='lamp_698', what='读表钟 OAD %s(8-7 通信唤醒触发帧)' % oad)




def _lamp_stop_read(sess, keys):
    """叫停 → 读一组表达式 → 放行。读不成给 `None`(**不抛** —— "没读到"与"读到 0"必须分得开)。

    为什么非得叫停: `read_vars` 走 `-data-evaluate-expression`, 核跑着时读不了(DWARF 表达式求值
    要逐条读目标内存)。读完立刻放行 —— 停着超过 ~8 s 会被 IWDT 复位。
    """
    try:
        sess.ensure_stopped()
        try:
            return sess.read_vars(tuple(keys))
        finally:
            sess.ensure_running()
    except Exception:                       # noqa: BLE001 —— 读不成记"没做成", 不许当 FAIL
        return None




# ---- 8-7 的九步: 一步一个积木, 脚本正文一行一步(顺序即步骤, 见 project/tests/_test_8_7_lamp_wake.py) ----
# 与 4-6 同一形状: 判据文字 / crit / falsify 由脚本给(那是本子项的判过汇总, 库不替它起名);
# 本段每个动词只做一件事 —— 一次读 / 一次发(连它那一次命中) / 一次比, 各自打印读过什么、比了什么。
# 本子项**全部证据都是断点观测**(obs=DEBUG): 帧虽是发出去的, 但"这帧走没走到该唤醒的那一句 /
# 背光计时器有没有被置上 / 亮了多久"串口自己答不出。

LIGHT_WAIT = 1.5        # ① 命中放行后先等它一会儿再回读计时器(那一下是 TurnOnLampLed 之后的几拍)


OFF_EXTRA = 1.0         # ④ 在"判出的时长"之外再多等 1 s, 免得卡在边界上


HIT_WAIT = 3.0          # ① 触发帧发出后等命中的上限(秒)


JOIN_EXTRA = 8.0        # 触发那个后台线程的收尾余量(秒)




def lamp_intro(have_sess):
    """第一步 · 开场: 发哪条口、触发帧长什么样、本次有没有断点会话 —— 只打印, 不判。"""
    frame = encode_frame(encode_request('read', 3, DISP_OAD))
    runlog.emit("text", "\n== 8-7 通信唤醒点亮背光 (蓝牙口发 698 读表钟 / 停 DLT698Link.c:324 / 回读 u32LampTicker) ==", channel='A')
    runlog.emit("text", "   发帧走 %s 口, 触发帧 %d 字节: %s"
          % (_disp_port_name(DISP_PORT_BLE), len(frame), bytes(frame).hex(" ").upper()), channel='A')
    if not have_sess:
        runlog.emit("text", "   !! 本次没有断点会话(没接 J-Link) ⇒ 判①②③④⑤ 没做成; 本次范围 = 无白盒通路", channel='A')




def lamp_read_base(sess):
    """第二步 · 基线: 发帧前叫停回读 `u32LampTicker` / `g_DispStatus` / `g_DispPara[SlctT]`。

    返回 `{"tick": int|None, "stat": str|None, "slct": int|None}`; 那一次**读失败**(抛了)时返回
    `None` —— "没读到"与"读到 0"必须分得开。
    """
    base = _lamp_stop_read(sess, LAMP_BASE_KEYS)
    if base is None:
        runlog.emit("text", "   [白盒] 基线那一次回读没做成(叫停/读那一步抛了)", channel='A')
        return None
    runlog.emit("text", "   [白盒] 基线: %s=%s | %s=%s | %s=%s"
          % (LAMP_TICK, base.get(LAMP_TICK), DISP_STAT, base.get(DISP_STAT),
             DISP_SLCT, base.get(DISP_SLCT)), channel='A')
    return {"tick": kwh_num(base.get(LAMP_TICK)),
            "stat": (base.get(DISP_STAT) or "").strip() or None,
            "slct": kwh_num(base.get(DISP_SLCT))}




def lamp_trigger_post(sess, link, bp_post, *, oad=DISP_OAD, port=DISP_PORT_BLE,
                      timeout=HIT_WAIT, join=JOIN_EXTRA):
    """第三步 · ① 的触发: 蓝牙口发一帧 698 读表钟, 并发中停在投递点上(`with_trigger` 当场挂当场撤)。

    返回 `with_trigger` 的那份记录(`hit` / `vars` / `error` 三样都在里面) —— 判成没判成由脚本
    下一步的 `lamp_judge_post` 说, 本步只管"发出去 + 有没有停住"。
    """
    frame = encode_frame(encode_request('read', 3, oad))
    r1 = sess.with_trigger(bp_post, _send_clock_698_lamp, link, frame, oad, timeout=timeout,
                           _join=join, _vars=("port",),
                           _pair_name="8-7 通信唤醒触发帧 698 读表钟")
    if r1.get("error") is not None:
        runlog.emit("text", "   !! 触发那一侧抛了异常(帧可能没发出去): %s" % r1.get("error"), channel='A')
    return r1




def lamp_judge_post(r1, bp_post, port=DISP_PORT_BLE, timeout=HIT_WAIT):
    """判① · 那个投递点被执行了没有 + 停住时入参 `port` 是不是发帧那条口。"""
    h1, v1 = (r1 or {}).get("hit"), (r1 or {}).get("vars") or {}
    got_port = kwh_num(v1.get("port"))
    _f1 = ("蓝牙帧没走到 698 分析口 ⇒ 断点不命中; 端口索引串了 ⇒ port 不是 %d" % port)
    if got_port is None:
        return None, "停住了但入参 port 没读到 ⇒ 本次没做成"
    runlog.emit("text", "   [白盒] 断[A] 停在 %s | port=%s" % (h1.where(), v1.get("port")), channel='A')
    return got_port == port, \
        "%s 在 %.1fs 内命中(停在 %s); 停住时 port=%d(发帧走的填的是 %s) ⇒ %s" % (
            breakpoint.text(bp_post), timeout, h1.where(), got_port, _disp_port_name(port),
            "这条通信帧走到了该投唤醒消息的那一句" if got_port == port else
            "**这条帧不是从蓝牙口进来的** —— 投递点判的是蓝牙那一支")




def lamp_read_after_wake(sess):
    """第四步 · ① 放行后等 `LIGHT_WAIT` 秒, 叫停回读 `u32LampTicker` 与 `g_DispStatus`。

    返回 `{"tick": int|None, "stat": str|None}`; 那一次读失败返回 `None`。
    """
    time.sleep(LIGHT_WAIT)
    mid = _lamp_stop_read(sess, (LAMP_TICK, DISP_STAT))
    if mid is None:
        runlog.emit("text", "   [白盒] 放行后 %.1f s 那一次回读没做成" % LIGHT_WAIT, channel='A')
        return None
    runlog.emit("text", "   [白盒] 放行后 %.1f s: %s=%s | %s=%s"
          % (LIGHT_WAIT, LAMP_TICK, mid.get(LAMP_TICK), DISP_STAT, mid.get(DISP_STAT)), channel='A')
    return {"tick": kwh_num(mid.get(LAMP_TICK)),
            "stat": ((mid.get(DISP_STAT) or "").strip() or None)}




def lamp_judge_ticker(tick0, tick1, light_wait=LIGHT_WAIT):
    """判② · 背光计时器被这一帧置上了没有(发帧前基线必须是 0, 否则分不出是谁置的)。"""
    _f2 = "通信帧那条路没人调 TurnOnLampLed(TaskDisplay.c:3936) ⇒ 计时器一直是 0"
    if tick1 is None:
        return None, "放行后 %.1f s 回读 %s 没读到 ⇒ 本次没做成" % (light_wait, LAMP_TICK)
    if tick0 != 0:
        return None, ("发帧前基线 %s=%s 就不是 0(上一次亮显还没走完) ⇒ 这一帧有没有置上它分不出来, "
                      "本次没做成" % (LAMP_TICK, tick0))
    return tick1 != 0, "发帧前 %s=0; 放行后 %.1f s 回读 =%s ⇒ %s" % (
        LAMP_TICK, light_wait, tick1,
        "被这一帧置上了(背光该亮)" if tick1 != 0 else "**仍是 0** —— 通信帧跑完没人点亮背光")




def lamp_judge_duration(tick1, slct):
    """判③ · 置上的时长等于该表参数(计时器 == `g_DispPara[SlctT]` × C_SysTick)没有。"""
    _f3 = "置上的是别的秒数 ⇒ 计时器不等于 g_DispPara[SlctT]×C_SysTick"
    if tick1 is None:
        return None, "② 那次回读没读到 ⇒ 本次没做成"
    if slct is None:
        return None, "基线里 %s 没读到 ⇒ 比不上" % DISP_SLCT
    want = slct * C_SYS_TICK
    return tick1 == want, "%s=%s; %s=%s × C_SysTick(%d) = %s ⇒ %s" % (
        LAMP_TICK, tick1, DISP_SLCT, slct, C_SYS_TICK, want,
        "对上了" if tick1 == want else "**对不上** —— 置上的不是这个时长(该参数默认 10 ⇒ 640)")




def lamp_judge_disp(st0, st1):
    """判⑤ · 液晶从息屏态被唤醒没有。

    ⚠ 息屏那个前置**帧路径造不出**(驱得动 `Run_StopDisp` 的只有 RTC 中断与按键) ⇒ 基线不是息屏态
      时记"没做成", 不记 FAIL —— 记成 FAIL 就是拿台面属性判固件(CLAUDE.md 第 28 条)。
    """
    _f5 = "唤醒只投了消息没换显示状态 ⇒ 回读仍是 ST_StopDisp"
    if st0 is None or st1 is None:
        return None, "%s 两次有一边没读到(基线=%s / 发帧后=%s) ⇒ 本次没做成" % (DISP_STAT, st0, st1)
    if st0 != DISP_ST_STOP:
        return None, "前置不满足: 发帧前 %s=%s, 不是 %s ⇒ 息屏这个前置帧路径造不出" \
                     "(驱得动 Run_StopDisp 的只有 RTC 中断与按键), 本次没做成" % (
                         DISP_STAT, st0, DISP_ST_STOP)
    return st1 != DISP_ST_STOP, "发帧前 %s=%s(息屏); 发帧后 =%s ⇒ %s" % (
        DISP_STAT, st0, st1,
        "离开了息屏态" if st1 != DISP_ST_STOP else "**仍在息屏态** —— 通信帧没把液晶唤醒")




def lamp_read_tick(sess):
    """第五步 · 等到时候叫停回读一次 `u32LampTicker` → int 或 None(那一次读没做成)。"""
    end = _lamp_stop_read(sess, (LAMP_TICK,))
    if end is None:
        runlog.emit("text", "   [白盒] 到时那一次回读没做成", channel='A')
        return None
    runlog.emit("text", "   [白盒] 到时回读: %s=%s" % (LAMP_TICK, end.get(LAMP_TICK)), channel='A')
    return kwh_num(end.get(LAMP_TICK))




def lamp_judge_off(tick1, tick2, slct, waited):
    """判④ · 到时熄灭没有 —— 先看②那次读到过非 0 没有(压根没置上就无从谈起)。

    `tick2` 是等满 `waited` 秒之后那一次回读(`None` = 那一次没做成); `slct` 与 `waited` 只进
    判词 —— 判的仍然只有一件事: 到时该是 0。
    """
    _f4 = "INT_LampLedTicker(TaskDisplay.c:3921) 没在递减 ⇒ 到时回读仍非 0"
    if tick1 in (None, 0):
        return None, "② 那次没读到非 0(压根没被置上, %s s 的时长 = %s) ⇒ 熄灭无从谈起, 本次没做成" \
                     % (slct, "读不到" if slct is None else slct)
    if tick2 is None:
        return None, "等满 %.1f s 后回读 %s 没读到 ⇒ 本次没做成" % (waited, LAMP_TICK)
    return tick2 == 0, "放行后共等 %.1f s 回读 %s=%s ⇒ %s" % (
        waited, LAMP_TICK, tick2,
        "计时走完, 背光该灭" if tick2 == 0 else "**还非 0** —— 到时没灭(或计时没在递减)")




def lamp_unproven(entries, falsify, why):
    """半途中止时把**没做成**的条目一次记全 —— 每条 `ok=None`(没做成绝不当 FAIL)。

    `entries`(每条 `(认领号, 判据文字)`)与 `falsify`(认领号 → falsify)都由脚本给(纯数据),
    与正常路径上那五条**同名同号** —— 中止那一趟少记一条, 等于把那条判据从分母里拿掉。
    """
    recs, w2, add = _rec_bag()
    for crit, text in entries:
        add("%s %s" % (crit, text), None, why, crit=crit, obs=judge.DEBUG,
            falsify=falsify.get(crit, "不做这一次时无从判 —— 本记录不作为固件证据"))
    w2.append("   [白盒] %s" % why)
    return _rec_close(recs, w2)




def lamp_clear_breaks(sess):
    """兜底撤断点 —— 命中那一路 `with_trigger` 已自撤, 这里防"已命中但后面某步抛了"的残局。

    ⚠ 撤断点只能在停住态(见 `breakpoint.clear_breaks` 的 ⚠): 留着断点它自己会把核撂停, 于是其后
      每条串口帧整帧无应答 —— 与"表死机"一模一样。没会话时是空动作。
    """
    if sess is None:
        return
    try:
        if sess.breakpoints():
            sess.ensure_stopped()
            sess.clear_breaks()
    finally:
        sess.ensure_running()
