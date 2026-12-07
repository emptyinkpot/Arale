# -*- coding: utf-8 -*-
"""display_digit —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog
from swdbg import breakpoint
from application import objects as _objects698


# 本模块使用的混测布局、样例、等待参数；从旧工程画像迁入，数值保留。
DISP_TYPE_LEN = {0x05: 4, 0x0F: 1, 0x14: 8}

DISP_TAIL = 2

DISP_IDX0 = 0x01

DISP_NIDX = 5

DISP_DOT_IDX = 8

DISP_BORROW_IDX = 11

DISP_DOT_NAME = "g_DispPara[%d]" % DISP_DOT_IDX

DISP_BORROW_NAME = "g_DispPara[%d]" % DISP_BORROW_IDX

DISP_VAR = "g_DispPara"

DISP_INJ_VARS = ("u64", DISP_DOT_NAME, DISP_BORROW_NAME)

DISP_LMT_DOT_CFG = (0, 2)

DISP_DOT_SWITCH_MAX = 4

DISP_BPT_SWITCH = ("TaskDisplay.c", 3137)

DISP_BPT_END = ("TaskDisplay.c", 3199)

DISP_BPT_SETDP = ("TaskDisplay.c", 1849)

DISP_BIG_U64 = 10 ** 17

from meterlib.p698 import encode_request

from application.meter import Meter

from common import judge
from application.services_debug.energy import _rec_bag, _rec_close, kwh_num



# ============================================================================
# 1-3 电能数据 · 支持 2 / 4 位小数与尾数
# ============================================================================
# 判过三条: ①改 DotE→液晶 2/4 位随之切换; ②借位联动正确;
# ③(有源)698 读数按对象位数量纲正确。两种观测的分工是**死的**, 不是可选的:
#   · ①② —— **只有断点观测给得出**: 位数是 `Disp_Energy` 函数内的局部量 `dot`(寄存器驻留),
#     液晶本身没有回读入口; 而且固件**外部改参口全注释**(698 写 0x40070200=DLT698App.c:10338
#     注释、645 写 0x00030301/0x00030401=DLT645App.c:1823/1832 注释) ⇒ 只能注入。
#   · ③ —— **只有串口观测给得出**: 量纲折算在固件里, 外部能看到的就是上线的那几个整数。
DISPLAY_HARMONIC_OI = "0220"


DISPLAY_DIGIT_ATTRIBUTES = _objects698.DISPLAY_DIGIT_ATTRIBUTES





































def disp_oad(oi, attr, idx):
    """位数对象的 OAD 文本: `<OI2><属性2><索引1>`。属性 = 位数(02/04/06尾数/08), 索引+1 = 项号。"""
    return "%s%s%02X" % (oi, attr, idx & 0xFF)




def disp_scalar_ud(ud, oad):
    """普通 GET 标量对象应答 → `(类型字节, 值)` 或 None(**形态/长度对不上就不认, 不猜**)。

    实测形态(探针真表打出, 5 项 × 4 属性 20 次全同构):
        `85 01 <PIID> <OAD4> 01 <type> <值 nB> <2B 外壳>`   (n 由 `DISP_TYPE_LEN[type]` 定)
    长度是**等式**不是下限: `len == 9 + n + 2` —— 多一字节少一字节都判不认。这样"外壳到底几个
    字节"这种会在别处静默取错字节的问题, 在这里变成一声明确的 None。"""
    b = bytes(ud or b"")
    if len(b) < 11 or b[0] != 0x85 or b[1] != 0x01:
        return None
    if b[3:7].hex().upper() != str(oad).upper() or b[7] != 0x01:
        return None
    n = DISP_TYPE_LEN.get(b[8])
    if n is None or len(b) != 9 + n + DISP_TAIL:
        return None
    return (b[8], int.from_bytes(b[9:9 + n], "big"))




def disp_read_digits(ser, oi=DISPLAY_HARMONIC_OI, idxs=None, wait=2.0, verbose=True):
    """逐 (位数对象, 索引) 发标量 GET → `{索引: {属性: (类型, 值)}}`。读不到/形态不规的落 `None`。

    打印原始 hex —— 形态一旦与 `disp_scalar_ud` 的等式不符, 这一行就是唯一的线索(下次照它改表)。"""
    idxs = list(range(DISP_IDX0, DISP_IDX0 + DISP_NIDX)) if idxs is None else list(idxs)
    out = {}
    for idx in idxs:
        row = {}
        for attr, _name in DISPLAY_DIGIT_ATTRIBUTES:
            oad = disp_oad(oi, attr, idx)
            ud = Meter.attach(ser).exchange(encode_request('read', 0, oad), chip='管理芯', timeout=wait)['apdu']
            row[attr] = disp_scalar_ud(ud, oad)
            if verbose:
                b = bytes(ud or b"")
                runlog.emit("text", "      %-10s %s" % (
                    oad, ("%d" % row[attr][1]) if row[attr] else "读不到(ud=%s)" % (
                        b.hex(" ").upper() if b else "空")), channel='A')
        out[idx] = row
    return out




def disp_digit_relation(v6, v4, v2, vm):
    """判据③ 的**关系式**(不是"能不能读到"): 4位==6位//100, 尾数==6位%100, 2位==6位//10000。
    → `(ok, 失败项说明)`。四条任一读不到由调用方先拦。"""
    bad = []
    if v4 != v6 // 100:
        bad.append("4位=%d≠6位//100=%d" % (v4, v6 // 100))
    if vm != v6 % 100:
        bad.append("尾数=%d≠6位%%100=%d" % (vm, v6 % 100))
    if v2 != v6 // 10000:
        bad.append("2位=%d≠6位//10000=%d" % (v2, v6 // 10000))
    return (not bad), ("; ".join(bad) if bad else "4位×100+尾数=%d×100+%d=%d==6位"
                       % (v4, vm, v4 * 100 + vm))




def disp_digit_criteria():
    """1-3 的**预设判据条目**。
    原文『①改 DotE→液晶 2/4 位随之切换; ②借位联动正确; ③(有源)698 读数按对象位数量纲正确』,
    其中 ② 拆成下限/写入两支(源码里是两处独立判定, 一条判据一个 falsify 对不上两处)。"""
    return {
        "①": "改 g_DispPara[DotE] ⇒ 液晶电能小数位数随之切换(:3188 dot = DotE - 进位)",
        "②a": "借位下限: 进位 dot < g_DispPara[Borrow] ⇒ 显示位数被 Borrow 抬起(:3174)",
        "②b": "借位写入: 进位 dot > g_DispPara[Borrow] ⇒ :3171 自动把 Borrow 改成 dot",
        "③": "698 读数按对象位数量纲: 4位==6位//100, 尾数==6位%100, 2位==6位//10000",
    }




def _disp_shot(inj, label, assigns, watch=DISP_BPT_END, watch_vars=("dot",),
               then_assigns=None, at=DISP_BPT_SWITCH, at_vars=(), timeout=30.0):
    """1-3 断点观测的一次(库内私有): 停 `at` → 写 `assigns` → 等 `watch` → 读 `watch_vars`。

    收在一个地方的**唯一**理由是两个断点 + 两个收尾钩子(`at_vars`/`then_assigns`)在 1-3 里是常量:
    ① 的注入点在 `switch(g_DispPara[DotE])` **载入之前**(`:3137`), 读点在同一次执行的末句(`:3199`)——
    这样读到的 `dot` 一定是"这一刀刚切出来的", 不必赌注入值能活到下一轮(活不到: 注入会破坏
    `g_DispPara` 的 CRC ⇒ `Run_TaskVessel:750 Renew_DispPara` 立刻按 CRC 从 EEPROM 整块恢复,
    2026-09-11 实踩)。"""
    if inj is None:
        return None, "%s: 本次无断点会话(J-Link 没接 / 用户指定只做串口观测)" % label
    out = inj(at=at, assigns=list(assigns), watch=watch, watch_vars=tuple(watch_vars),
              at_vars=tuple(at_vars), then_assigns=then_assigns, timeout=timeout)
    if out.get("unavailable"):
        return out, "%s: 断点没下上 —— %s" % (label, out.get("note"))
    if out.get("at_hit") is None:
        return out, "%s: 没停到注入点(%s) ⇒ 这一次一个字都没改" % (label, breakpoint.text(at))
    if out.get("hit") is None:
        return out, "%s: 注入了但判据断点(%s)没命中" % (label, breakpoint.text(watch))
    return out, None




def disp_gdispara_decode(raw):
    """`g_DispPara` 的**原始字节** → `{"dot": …, "borrow": …, "raw": hex}` 或 None(短于 12B 不认)。

    读由脚本自己做(裸 `watch.watch_vars(ser, [CB.DISP_VAR])` —— 本项唯一一次 AA80 直读), 这里只解码。
    用途只有一个: **收尾净零核对** —— ②b 会让固件自己把 `Borrow` 写进 EEPROM(`Set_DispPara:1850
    Write_ParaData`), 而本台没有反向复位口, 全靠那一次的 `then_assigns` 把它改回 0 之后由固件
    亲手写回。读回来对一眼, 免得"证完联动、把表改脏"。"""
    raw = bytes(raw or b"")
    if len(raw) < 12:
        return None
    return {"dot": raw[DISP_DOT_IDX], "borrow": raw[DISP_BORROW_IDX],
            "raw": raw.hex(" ").upper()}




# ---- 1-3 的四步: 一步一个积木, 脚本正文一行一步(顺序即步骤, 见 project/tests/_test_1_3_display_digits.py) ----
# ③ 读数侧量纲走串口; ①②a②b 是 `Disp_Energy` 的函数内局部量(液晶无回读入口、外部改参口全注释)
# ⇒ **只有断点/注入观测给得出**, 没会话时各自记 `ok=None`(没做成), 不拿另一种观测的读数去顶。
# 每一步的判据口径写在下面 1-3 段头; 每个函数只说自己那一步做什么。


def disp_digit_intro():
    """第一步 · 开场: 本项在比什么(只打印, 不判)。"""
    runlog.emit("text", "\n== 1-3 电能数据 · 支持 2/4 位小数与尾数 ==", channel='A')



def disp_digit_readings(ser, oi=DISPLAY_HARMONIC_OI, idxs=None, wait=2.0):
    """第二步 · ③ 读: 位数对象族(`0220{02,04,06,08}{01..05}` 标量 GET) → 逐项字典。只读不比。"""
    runlog.emit("text", "   [串口观测] 位数对象标量 GET(%s 族, 索引 01..05 = 第 0..4 项):" % oi, channel='A')
    return disp_read_digits(ser, oi=oi, idxs=idxs, wait=wait)




def disp_digit_scale(got):
    """第三步 · ③ 判定: 4位==6位//100, 尾数==6位%100, 2位==6位//10000(全 0 项不计, 0==0 不算证据)。"""
    recs, why, add = _rec_bag()
    if not got:
        why.append("位数对象一次都没读回 ⇒ 判③无证据")
        add("③ 698 读数按对象位数量纲", None, "半途中止: " + why[-1],
            crit="③", falsify="量纲折算错(如 4位用 /1000) ⇒ 三个对象不再差 100 的幂")
        return _rec_close(recs, why)
    nz = 0
    ok3 = True
    det3 = []
    for idx in sorted(got):
        row = got[idx]
        cells = {}
        miss = [attr for attr, _n in DISPLAY_DIGIT_ATTRIBUTES if not row.get(attr)]
        if miss:
            det3.append("第%d项(索引%02X) 读不到: %s" % (idx - DISP_IDX0, idx, ",".join(miss)))
            ok3 = False
            continue
        for attr, _n in DISPLAY_DIGIT_ATTRIBUTES:
            cells[attr] = row[attr][1]
        v6, v4, vm, v2 = cells["08"], cells["04"], cells["06"], cells["02"]
        if v6 == 0:
            # 空载项: 关系式 0==0 恒成立、**任何**折算错都照样绿 ⇒ 不计入(避免假通过)。
            continue
        nz += 1
        good, note = disp_digit_relation(v6, v4, v2, vm)
        ok3 = ok3 and good
        det3.append("第%d项: 6位=%d 4位=%d 尾数=%d 2位=%d → %s" % (
            idx - DISP_IDX0, v6, v4, vm, v2, note if not good else "关系成立"))
    if nz == 0:
        add("③ 698 读数按对象位数量纲", None,
            "5 个项的 6 位读数全为 0 ⇒ 本台面这条无分辨力(0==0 恒成立, 不算证据); 明细: %s"
            % " | ".join(det3),
            crit="③", obs=judge.SERIAL, falsify="量纲折算错 ⇒ 三个对象不再差 100 的幂")
    else:
        runlog.emit("text", "   ③ 明细: %s" % " | ".join(det3), channel='A')
        add("③ 698 读数按对象位数量纲", ok3,
            "%d 个非零项对拍: %s" % (nz, " | ".join(det3)),
            crit="③", obs=judge.SERIAL, falsify="量纲折算错(如 4位用 /1000) ⇒ 三个对象不再差 100 的幂")

    return _rec_close(recs, why)




def disp_digit_dote(inj, dot_points=(0, 2, 4), bp_sw=DISP_BPT_SWITCH, bp_end=DISP_BPT_END):
    """第四步 · ① 判定: 注入 `g_DispPara[DotE]=k` → 停 `:3137`(切换载入点) → 等 `:3199` 读 `dot`, 逐点比 `dot == k`。"""
    recs, why, add = _rec_bag()
    if inj is None:
        add("① 改 DotE ⇒ 液晶位数随之切换", None,
            "本次无断点会话 ⇒ 位数/借位都是 `Disp_Energy` 的函数内局部量, "
            "液晶无回读入口、外部改参口全注释, 串口观测给不出",
            crit="①", obs=judge.DEBUG, falsify="位数写死/switch 恒取 case 2 ⇒ 注入后 dot 不变")
        return _rec_close(recs, why)
    # ---------- ① 改 DotE → 液晶位数随之切换(断点观测) ----------
    # 三点: 0 / 2 是本版**合法配置范围**(TAB_DispParaLmt[DotE]={0,2})内的两个端点, 4 越界但
    # `switch` 有 case 4 —— 拿它把"显示逻辑本身支持 4 位"与"配置表不放行 4 位"分开写清。
    runlog.emit("text", "   [断点观测] 注入 g_DispPara[DotE]=%s, 停 :3137 → 等 :3199 读 dot:"
          % "/".join(str(k) for k in dot_points), channel='A')
    ok1 = True
    det1 = []
    for k in dot_points:
        out, err = _disp_shot(inj, "①DotE=%d" % k, [(DISP_DOT_NAME, k)],
                              at=bp_sw, watch=bp_end,
                              watch_vars=("dot", "num", "u64", DISP_DOT_NAME))
        if err:
            why.append(err)
            add("① 改 DotE ⇒ 液晶位数随之切换", None, err, crit="①", obs=judge.DEBUG,
                falsify="位数写死/switch 恒取 case 2 ⇒ 注入后 dot 不变",
                trig=judge.TRIG_INJECT)
            ok1 = None
            break
        dot = kwh_num(out["vars"].get("dot"))
        back = kwh_num(out["vars"].get(DISP_DOT_NAME))
        u64 = kwh_num(out["vars"].get("u64"))
        runlog.emit("text", "      DotE=%-2d → 读回 g_DispPara[DotE]=%-4s dot=%-4s u64=%-14s (停 @%s)" % (
            k, back, dot, u64, out["hit"].where()), channel='A')
        good = (dot == k)
        ok1 = ok1 and good
        det1.append("DotE=%d→dot=%s%s" % (k, dot, "" if good else "(不符)"))
    if ok1 is not None:
        add("① 改 DotE ⇒ 液晶位数随之切换", ok1,
            "%s; ⚠ 本版 TAB_DispParaLmt[DotE]={0,2} ⇒ 4 只能是注入态、外部存不住(见段头)"
            % "; ".join(det1),
            crit="①", obs=judge.DEBUG,
            falsify="位数写死/switch 恒取 case 2 ⇒ 注入后 dot 不变", trig=judge.TRIG_INJECT)

    return _rec_close(recs, why)




def disp_digit_borrow_floor(inj, bp_sw=DISP_BPT_SWITCH, bp_end=DISP_BPT_END):
    """第五步 · ②a 判定: 注入 `Borrow=2`(进位为 0) → 看 `:3174` 是否把 dot 抬到 「DotE-Borrow」。"""
    recs, why, add = _rec_bag()
    if inj is None:
        add("②a 借位下限(dot < Borrow ⇒ dot=Borrow)", None,
            "本次无断点会话 ⇒ 位数/借位都是 `Disp_Energy` 的函数内局部量, "
            "液晶无回读入口、外部改参口全注释, 串口观测给不出",
            crit="②a", obs=judge.DEBUG, falsify="漏掉 :3174 的下限夹取 ⇒ dot 仍为进位值")
        return _rec_close(recs, why)
    # ---------- ②a 借位下限(断点观测) ----------
    runlog.emit("text", "   [断点观测] 注入 g_DispPara[Borrow]=2(进位为 0), 看 :3174 是否把 dot 抬到 2:", channel='A')
    out, err = _disp_shot(inj, "②a", [(DISP_BORROW_NAME, 2)],
                          at=bp_sw, watch=bp_end,
                          watch_vars=("dot", DISP_BORROW_NAME, DISP_DOT_NAME),
                          at_vars=(DISP_DOT_NAME, DISP_BORROW_NAME))
    if err:
        why.append(err)
        add("②a 借位下限(dot < Borrow ⇒ dot=Borrow)", None, err, crit="②a", obs=judge.DEBUG,
            falsify="漏掉 :3174 的下限夹取 ⇒ dot 仍为进位值", trig=judge.TRIG_INJECT)
    else:
        dot = kwh_num(out["vars"].get("dot"))
        bor = kwh_num(out["vars"].get(DISP_BORROW_NAME))
        dot_e = kwh_num(out["vars"].get(DISP_DOT_NAME))
        runlog.emit("text", "      注入前(停 :3137) DotE=%s Borrow=%s | 注入后 :3199 dot=%s Borrow=%s" % (
            out["at_vals"].get(DISP_DOT_NAME), out["at_vals"].get(DISP_BORROW_NAME), dot, bor), channel='A')
        # dot@:3199 = DotE - max(进位, Borrow); 本台进位恒 0 ⇒ 期望 = DotE - Borrow。
        exp = None if (dot_e is None or bor is None) else dot_e - bor
        good = (dot is not None and exp is not None and dot == exp and bor == 2)
        add("②a 借位下限(dot < Borrow ⇒ dot=Borrow)", good,
            "Borrow=2 注入后 :3199 dot=%s(期望 DotE(%s)-Borrow(%s)=%s) —— dot 被 Borrow 抬起时"
            "`dot = DotE - Borrow` 会变小 = 液晶少显示小数位; 本台进位恒 0(见段头)" % (
                dot, dot_e, bor, exp),
            crit="②a", obs=judge.DEBUG, trig=judge.TRIG_INJECT,
            falsify="漏掉 :3174 的下限夹取 ⇒ dot 仍为进位值(0), 与 DotE-Borrow 不符")

    return _rec_close(recs, why)




def disp_digit_borrow_write(inj, big_u64=DISP_BIG_U64, bp_sw=DISP_BPT_SWITCH, bp_setdp=DISP_BPT_SETDP):
    """第六步 · ②b 判定: 注入进位值 → 看 `:3171` 是否把 Borrow 由 0 写成 dot(同一次已改回 0, 表侧净零)。"""
    recs, why, add = _rec_bag()
    if inj is None:
        add("②b 借位写入(:3171 把 Borrow 改成 dot)", None,
            "本次无断点会话 ⇒ 位数/借位都是 `Disp_Energy` 的函数内局部量, "
            "液晶无回读入口、外部改参口全注释, 串口观测给不出",
            crit="②b", obs=judge.DEBUG, falsify="缺 :3169-3172 的回写 ⇒ Borrow 恒为原值")
        return _rec_close(recs, why)
    # ---------- ②b 借位写入(断点观测) ----------
    # ⚠ 这一次会让**固件自己**把 Borrow 写进 EEPROM(`Set_DispPara:1850 Write_ParaData`), 本台没有
    #   反向复位口 ⇒ 用 `then_assigns` 在 `:1849`(Fetch_CRC 正要跑)把 Borrow 改回 0, 于是固件算出
    #   来的 CRC 与写进 EEPROM 的都是 {DotE:2, Borrow:0} = **原值** —— 证联动与"表侧净零"同一次完成。
    runlog.emit("text", "   [断点观测] 注入 u64=%d 造进位, 看 :3171 是否把 Borrow 由 0 写成 dot:" % big_u64, channel='A')
    out, err = _disp_shot(inj, "②b", [("u64", big_u64)], at=bp_sw, watch=bp_setdp,
                          watch_vars=(DISP_BORROW_NAME,), at_vars=(DISP_BORROW_NAME,),
                          then_assigns=[(DISP_BORROW_NAME, 0)])
    if err:
        why.append(err)
        add("②b 借位写入(:3171 把 Borrow 改成 dot)", None, err, crit="②b", obs=judge.DEBUG,
            falsify="缺 :3169-3172 的回写 ⇒ Borrow 恒为原值", trig=judge.TRIG_INJECT)
    else:
        bor_in = kwh_num(out["at_vals"].get(DISP_BORROW_NAME))
        bor = kwh_num(out["vars"].get(DISP_BORROW_NAME))
        runlog.emit("text", "      停 :3137 时 Borrow=%s → 停 Set_DispPara:1849 时 Borrow=%s(这就是 :3171 写下的); "
              "随即按 then_assigns 改回 0, 让固件自己的 Fetch_CRC/Write_ParaData 落回原值" % (
                  bor_in, bor, ), channel='A')
        good = (bor_in == 0 and bor is not None and bor > 0)
        add("②b 借位写入(:3171 把 Borrow 改成 dot)", good,
            "Borrow 由 %s 变 %s(@Set_DispPara:1849, 即 :3171 调进来的那一刻; 同一次已把它改回 0 再"
            "让固件写 EEPROM —— 联动被证、表侧净零)" % (bor_in, bor),
            crit="②b", obs=judge.DEBUG, trig=judge.TRIG_INJECT,
            falsify="缺 :3169-3172 的回写, 或进位门槛(1e12)判错 ⇒ Borrow 保持 %s 不变" % bor_in)

    return _rec_close(recs, why)




def disp_digit_netzero(gd):
    """第七步 · 收尾核对(**不是预设判据条目, crit=None 只进日志**): 脚本 AA80 直读并解码后的
    `g_DispPara` → 看 ②b 那一次是否把表写回了原值。`gd is None` = 那一次读没读成。"""
    recs, why, add = _rec_bag()
    # ---------- 收尾净零核对(crit=None: 本项不是预设判据条目, 只进日志) ----------
    if gd is None:
        why.append("收尾 AA80 直读 g_DispPara 失败 ⇒ ②b 的 EEPROM 净零未经核对")
    else:
        runlog.emit("text", "   [收尾] AA80 g_DispPara = %s" % gd["raw"], channel='A')
        add("收尾: g_DispPara 已回到 {DotE:2, Borrow:0}", None,
            "AA80 直读 DotE=%d Borrow=%d —— %s" % (
                gd["dot"], gd["borrow"],
                "与出厂默认一致" if (gd["dot"], gd["borrow"]) == (2, 0)
                else "**不是默认值, 需处置**(②b 的 then_assigns 没兜住)"))
    return _rec_close(recs, why)
