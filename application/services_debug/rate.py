# -*- coding: utf-8 -*-
"""rate —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog
from application.debug.observations import direct_trigger
from application.debug.observations import report_trigger
from common.gdbvalue import gdb_ints
from swdbg import breakpoint
from meterlib.p698 import dar_reason, decode_data, encode_request

from application import operations as app_ops, meter as app_clocks
from application.meter import Meter

import time

from common import judge
from application.services_debug.commands import MAX_RATE_COUNT, RATE_PARA_DI, _RATE_PARA_NB, _RP_ORDER, active_slot_no, dec_rate_val, erase_holiday, errflag_name, errflag_of, force_rate_recalc, rate_at, rate_trace_decode, rate_val, read_holiday, read_param_di, read_rate_para, read_rate_param, read_slot_tab, seg_midpoints, write_holiday, write_param_di, write_rate_param, ymd_of
from common.judge import rec



# 3-2 的**预设判据条目** —— 测试**之前**就定死, 供脚本
# `J = CB.Judge("3-2 …", CB.zone_slot_switch_criteria(), …)` 用。**为什么是函数不是全局常量**:
# 它得跟下面的 roundtrip 摆在一起(判据与取证同处一读就懂), 但本层不该往外多一个全局名。
#
# ⚠ 两条拆分, 都是被实测逼出来的(不是洁癖 —— 不拆就会记出假通过):
#   · `②a`/`②b` —— 规格原文"②到点自动切套、当前套=原备用"断的其实是**两件事**: "切套动作发生了"
#     (g_*SwNo 翻 + 设定被消费, 可证) 与 "切后的内容 == 原备用的内容"(**本台不可证**: 编译期
#     TaskRate.c:125-126 把同一个 TAB_ZoneTab 同时装进 Zone1Tab/Zone2Tab, 两套在数值上同形)。
#     合成一条的话, 证到前一半就只好记"满足", 那半条就成了白捡的。
#   · `⑤a`/`⑤b` —— 同理: "设定被清=不重复切"与"未到点不误切"是两次独立观察(后者更要紧:
#     一个"永远切"的坏实现, 前者照样过)。
#   · ④ 不拆 —— 它整条今天就**不可证**(见 ④ 那条 add 的说明), 拆也拆不出证据来。
def zone_slot_switch_criteria():
    """3-2 的预设判据条目 {条目号: 一句话|{"text":…, "unprovable":…}}。

    键名 = 脚本/库之间认领证据的号(见 common/judge.py)。
    ⚠ 2026-09-10 改口径: ②b/④ **原先声明 unprovable**, 理由是"编译期两套表同内容 ⇒ 切与不切同形"。
      那个理由只说明**当前表态**分辨不出, 不说明**证不了** —— 备用套可写(固件放行 401502/401702),
      先把两套写成不同内容再切, 两条就都能直接观察。已实测走通(log/probe_zone_tab_write_*.log),
      故撤销 unprovable, 由 roundtrip 的**前置预置**把这两条变成普通可证条目。
      要证不了也得是"写被拒"这种**台面事实**, 不能是"我没做那一步"——后者叫省略, 不叫不可证。
    """
    return {
        "②a": "到点自动切套(固件消费掉设定 ⇒ g_*SwNo 转第1套)",
        "②b": "切后的当前套内容 == 原备用套内容(整表对拍; 前置: 先把备用套写成不同内容)",
        "③": "时区/时段各出一帧对应的切换冻结",
        "④": "切后费率归属按新套(前置: 备用套时段表费率逐段改成与当前套不同)",
        "⑤a": "设定被清 = 不重复切",
        "⑤b": "未到点不误切",
    }




def rate_num_limit_evidence(ser, orig_rate, wait=2.5):
    """判据④a 的证据: 12 上限生效 + 13 被**两条独立写入口**拒。返回 (recs, lines)。
    只认领 ④a; 返回后**费率数已写回 orig_rate**。"""
    recs, lines = [], []
    # ① 上边界 12 必须受理 —— 这一半不能省: 只测"13 被拒"的话, 一个"任何值都拒"的坏固件照样过。
    v12, n12 = write_rate_param(ser, "rate", MAX_RATE_COUNT, wait=wait)
    back12 = read_rate_param(ser, "rate", wait=wait)
    ok12 = (v12 == "PASS") and (back12 == MAX_RATE_COUNT)
    lines.append("写 %d: %s 读回=%s %s" % (MAX_RATE_COUNT, v12, back12,
                                          "✓ 受理且落库" if ok12 else "✗ 未落库"))
    # ② 越界 13: 645 侧 —— ⚠ **必须走载体 `write_param_di` 把帧真发出去**。
    #    `write_rate_param` 自带越界守卫(「越界不下发」), 对正常调用是好习惯, 但在这里它会让
    #    **我们自己**把帧拦下 ⇒ 回执里没有固件的错误标志 ⇒ `errflag_of` 回 None ⇒ ④a 恒 FAIL。
    #    本句要证的恰恰是"**固件的写入口自己拦不拦**"(DLT645App.c:1750 的 C_RateNum 判定), 故绕开守卫。
    #    (2026-09-10 实踩: 首跑 ④a 就这么假 FAIL 的, 报「错误标志=0x00 (未解出)」。)
    v13, n13 = write_param_di(ser, RATE_PARA_DI["rate"], rate_val(13, 1, key="rate"),
                              wait=wait, tag="wr_ratenum_13")
    fl = errflag_of(n13)
    ok13c = (v13 == "FAIL") and (fl == (1 << 6))
    lines.append("645 写 13: %s errflag=0x%02X %s [回执 %s] ⇒ %s" % (
        v13, fl or 0, errflag_name(fl), n13 or "",
        "拒且理由是费率数超限" if ok13c else "**与期望不符**"))
    back13 = read_rate_param(ser, "rate", wait=wait)
    ok13b = back13 == MAX_RATE_COUNT
    lines.append("写 13 后读回=%s %s" % (back13, "✓ 13 未落库" if ok13b else "✗ 13 落库了!"))
    # ③ 越界 13: 698 侧(第二条独立判定)
    dar698 = Meter.attach(ser).write('400C0204', decode_data(bytes([17, 13]))[0], chip='管理芯', timeout=wait)
    v698, n698 = ('PASS' if dar698 == 0 else 'FAIL'), f'DAR={dar698} ({dar_reason(dar698)})'
    ok698 = dar698 == 19          # DAR_OverRate
    lines.append("698 写 13: %s DAR=%s %s ⇒ %s" % (
        v698, dar698, "DAR_OverRate" if ok698 else "", "与 645 同一道判定(拒)" if ok698 else "**与 645 不一致, 要核**"))
    recs.append(rec("费率数上限 12 生效(写12受理落库、写13被两路写入口拒)",
                    ok12 and ok13c and ok13b and ok698,
                    "; ".join(lines), crit="④a",
                    falsify="上限不是 12(写 12 被拒) / 写 13 被受理并落库 ⇒ 第 13 费率会生效"))
    # ---- 写回原值 ----
    vr, nr = write_rate_param(ser, "rate", orig_rate, wait=wait)
    got = read_rate_param(ser, "rate", wait=wait)
    lines.append("还原费率数 %s → %s 读回=%s %s" % (orig_rate, vr, got,
                                                 "✓ 无净变" if got == orig_rate else "✗ 需人工核!"))
    if got != orig_rate:
        recs.append(rec("费率数还原为原值 %s" % orig_rate, False, "读回=%s" % got, crit=None))
    return recs, lines




def rate_attribution_evidence(ser, entries, list_exp, date, rate_n, settle=1.6, wait=2.5,
                              trig=None, bp=None, *, read_trace):
    """判据② 的证据: 对当前套时段表**逐段**取段中点拨钟 → 重算 → 对比 rate/solt/list。返回 (recs, lines)。
    `read_trace` = 调用方给的 AA80 读原语(读在脚本, 解码在 `rate_trace_decode`), 逐段透传给 `rate_at`。
    一条 rec 认领 ②(串口观测); 若带会话, 每一拍的 `rateNo` 另出一条 obs=DEBUG 的 ② 记录 —— 两条通道
    各自递证据, 判据仍然是**那一条**(见 common/judge.py 的 rec 契约)。"""
    recs, lines = [], []
    exp = seg_midpoints(entries)
    rows, dbg = [], []
    for idx, hhmmss, want_rate in exp:
        tr, r = rate_at(ser, "%s %s" % (date, hhmmss), rate_n, settle=settle, wait=wait, trig=trig,
                        bp=bp, read_trace=read_trace)
        got = (tr["rate"], tr["solt"], tr["list"])
        # ⚠ 三态: `rate_trace_decode` 读不出来就是 `None`(见它的 docstring), 拿 `None` 去 `==` 会当场
        #   变 False ⇒ **一次读取失败被记成"错位/错费率"**。与下一条 `if dbg or …` 那个 DEBUG 记录
        #   同一个道理(那边作者已经写对了: "有会话但一拍都没读出 ⇒ ok=None, 绝不当 FAIL")。
        unread = [n for n, v in (("费率", tr["rate"]), ("段号", tr["solt"]), ("表号", tr["list"]))
                  if v is None]
        ok = judge.tri_eq((tr["rate"], want_rate), (tr["solt"], idx), (tr["list"], list_exp))
        rows.append(ok)
        lines.append("  第%d段 @%s 期望(费率%d 段号%d 表号%d) 实得%s %s"
                     % (idx, hhmmss, want_rate, idx, list_exp,
                        "(%s, %s, %s)" % got,
                        "**读不回来**(%s 为 None) ⇒ 这一拍没做成" % "/".join(unread) if unread
                        else "✓" if ok else "✗ 错位/错费率"))
        if bp is not None:
            # 注意: bp is None(无会话)时这一次是 `direct_trigger` 发的, 没有任何白盒读数
            # ⇒ 不打印"未命中"那行(否则黑盒跑法会平白多出 8 行噪音, 让人以为断点观测"试过了")。
            hit, wv = report_trigger("断[B] @%s" % hhmmss, r, hit_expected=False)
            if hit is not None and wv.get("rateNo") is not None:
                got_dbg = gdb_ints(wv["rateNo"])
                if got_dbg:
                    dbg.append(got_dbg[0] == want_rate)
                    lines.append("     断点读 rateNo=%s(期望 %d) %s"
                                 % (got_dbg[0], want_rate, "✓" if got_dbg[0] == want_rate else "✗"))
    # 汇总也是三态(原写法 `bool(rows) and all(rows)` 有两个坑: 空表直接判 FAIL; 有段没读到也判 FAIL):
    #   · 有段**错位/错费率**   ⇒ False(那才是固件错)
    #   · 一段没错、但有段没读到 ⇒ None(**"每段都对"证不了**, 不是"不对")
    #   · 一段都没有            ⇒ None(什么都没判, 不是通过)
    _done = [x for x in rows if x is not None]
    _nfail, _nunread = sum(1 for x in _done if not x), len(rows) - len(_done)
    ok_all = judge.tri_all(rows)
    recs.append(rec("逐段归属: 每段的 g_RateNo/g_SoltNo/g_ListNo == 所配",
                    ok_all, "共 %d 段(%d 段读不回来), %d 段相符 | %s"
                    % (len(rows), _nunread, sum(1 for x in _done if x), "; ".join(lines)),
                    crit="②",
                    falsify="时段表算出来的费率号与所配不符(错费率) / 段号与所在段不符(错位) ⇒ 被判 FAIL"))
    if dbg or bp is not None:
        # 有会话但一拍都没读出 rateNo ⇒ ok=None(没做成, 绝不当 FAIL); 读到了就按相符与否判。
        recs.append(rec("断点观测: Calculate_RateNo 的返回值 == 该段所配费率号",
                        all(dbg) if dbg else None,
                        ("%d/%d 拍相符" % (sum(dbg), len(dbg))) if dbg
                        else "有会话但一拍都没读回 rateNo(变量未命中/断点未命中)",
                        crit="②", obs=judge.DEBUG,
                        falsify="计算体返回的费率号与所配不符 ⇒ 被判 FAIL"))
    return recs, lines




def date_type_evidence(ser, base_when, rate_n, list_exp_normal, settle=1.6, wait=2.5, *, read_trace):
    """判据③ 的证据: 三条取表路径互斥分辨。返回 (recs, lines)。
    期望值: ③a 节假日→2 / ③b 周休→2 / ③c 普通日→list_exp_normal(从表上读的时区表选号)。
    末尾把写进去的东西**全部还原**(假日条目/假日数/特征字/周休表号)。
    `read_trace` = 调用方给的 AA80 读原语(读在脚本, 解码在 `rate_trace_decode`), 三条路径各读一次。"""
    recs, lines = [], []
    d, m, y = ymd_of(base_when[:10])
    # ---- 存原值(还原用) ----
    o_item = read_holiday(ser, 1, wait=wait)
    o_cnt = read_rate_param(ser, "holiday", wait=wait)
    o_zw = read_rate_param(ser, "zWeekDay", wait=wait)
    o_nw = read_rate_param(ser, "noWeekDay", wait=wait)
    lines.append("原值: 假日1=%s 假日数=%s 特征字=%s 周休表号=%s"
                 % (o_item["val"] if o_item["val"] else ("空" if o_item["empty"] else o_item["raw"]),
                    o_cnt, o_zw, o_nw))
    app_ops.dar_value(app_clocks.set_clock(Meter.attach(ser), base_when, chip='计量芯', timeout=wait))
    time.sleep(settle)
    # ---- ③a 节假日路径: 只有它能给出表号 2(特征字=0x7F ⇒ 周休路径关着) ----
    def _step(name, crit, want, setup, falsify):
        for fn in setup:
            fn()
        force_rate_recalc(ser, rate_n, wait=wait, quiet=True)
        tr = rate_trace_decode(read_trace(ser, tag=name))
        ok = tr["list"] == want
        lines.append("%s: g_ListNo=%s(期望%d) g_RateNo=%s g_SoltNo=%s %s"
                     % (name, tr["list"], want, tr["rate"], tr["solt"], "✓" if ok else "✗"))
        recs.append(rec(name, ok, "g_ListNo=%s 期望=%s" % (tr["list"], want), crit=crit, falsify=falsify))
        return tr
    _step("③a 节假日路径(特征字0x7F关掉周休 + 假日数1指表号2)", "③a", 2,
          [lambda: write_holiday(ser, 1, 2, d, m, y, wait=wait, quiet=True),
           lambda: write_rate_param(ser, "holiday", 1, wait=wait, quiet=True),
           lambda: write_rate_param(ser, "zWeekDay", 0x7F, wait=wait, quiet=True)],
          "节假日表被忽略/日期比对不成立 ⇒ 取不到所配表号2(会落到时区表给的表号)")
    # ---- ③b 周休路径: 特征字=0x00(天天周休) + 假日数=0 ⇒ 只有它能给出表号 2 ----
    _step("③b 周休日路径(假日数0 + 特征字0x00 + 周休表号2)", "③b", 2,
          [lambda: erase_holiday(ser, 1, wait=wait, quiet=True),
           lambda: write_rate_param(ser, "holiday", 0, wait=wait, quiet=True),
           lambda: write_rate_param(ser, "zWeekDay", 0x00, wait=wait, quiet=True),
           lambda: write_rate_param(ser, "noWeekDay", 2, wait=wait, quiet=True)],
          "周休日判定不成立/周休表号被忽略 ⇒ 取不到 2(会落到时区表给的表号)")
    # ---- ③c 普通日路径: 特征字=0x7F + 假日数=0 ⇒ 只剩时区表路径 ----
    _step("③c 普通日(时区表)路径(假日数0 + 特征字0x7F)", "③c", list_exp_normal,
          [lambda: write_rate_param(ser, "zWeekDay", 0x7F, wait=wait, quiet=True)],
          "时区表选号不生效/被前两条路径错误覆盖 ⇒ 取不到时区表给的 %s" % list_exp_normal)
    # ---- 还原 ----
    lines.append("还原: 假日1/假日数/特征字/周休表号")
    if o_item["val"]:
        write_holiday(ser, 1, *o_item["val"], wait=wait, quiet=True)
    else:
        erase_holiday(ser, 1, wait=wait, quiet=True)
    for k, v in (("holiday", o_cnt), ("zWeekDay", o_zw), ("noWeekDay", o_nw)):
        if v is not None:
            write_rate_param(ser, k, v, wait=wait, quiet=True)
    back = {k: read_rate_param(ser, k, wait=wait, quiet=True) for k in ("holiday", "zWeekDay", "noWeekDay")}
    b_item = read_holiday(ser, 1, wait=wait, quiet=True)
    same = (back["holiday"] == o_cnt and back["zWeekDay"] == o_zw and back["noWeekDay"] == o_nw
            and b_item["val"] == o_item["val"] and b_item["empty"] == o_item["empty"])
    lines.append("还原复核: 假日1=%s 假日数=%s 特征字=%s 周休表号=%s %s"
                 % (b_item["val"] or b_item["raw"], back["holiday"], back["zWeekDay"], back["noWeekDay"],
                    "✓ 无净变" if same else "✗ 需人工核!"))
    if not same:
        recs.append(rec("③ 预置物还原为原值", False, "复核不一致: %s" % back, crit=None))
    return recs, lines




def _h8(b):
    """8 字节镜像 → 'AA BB …' 可读串(None → 'None')。

    ⚠ **不许假设 `b` 是字节序列** —— 2026-09-11 09:25 实跑: gdb 对 `INT8U[10]`(实为 char 数组)
    **按 C 字符串打印**, 镜像整条读回来的就是**文本**(`"\\001\\002\\b…"`),
    这里 `"%02X" % x for x in b` 当场 `TypeError: %X format: an integer is required, not str`,
    **整趟跑挂掉、不落退出码**(`log/3_1_rate_num_20260911_092503.log`)。

    本函数是**纯打印工具** —— 唯一职责是"把拿到的东西打成人能看的", **绝不能是崩溃点**:
    它一崩, 崩的是整场测试, 而现场只剩一份写到一半的日志。
    拿到非字节序列就 `repr` 原样打出来, 让人**从日志里看见 gdb 到底回了什么形态**。
    """
    if b is None:
        return "None"
    if isinstance(b, (bytes, bytearray)):
        return " ".join("%02X" % x for x in b)
    return repr(b)




# ⚠ 镜像的 8 个字段**逐元素读, 不整条读 `g_RatePara`**(2026-09-11 3-1 实跑踩到):
#   gdb 对 `INT8U[10]`(实为 char 数组)**按 C 字符串打印**, 整条回来的是带转义的**文本**
#   (`"\001\002\b\004\000\000\177\001@\241"`) —— 我按 bytes 用, `_h8` 当场 `TypeError: %X
#   format: an integer is required, not str`。逐元素读到的是标量, gdb 必打成整数。
#   仓里早记过这条(见本文件 `gdb_ints` 上面那段 ⚠: 3-2 的 `swTime` 用同一招)。离线假件
#   喂的是 bytes, 所以假通过到真表才炸 —— 又一条"**假件必须长得像真件**"。
MIRROR8_EXPRS = tuple("g_RatePara[%d]" % i for i in range(8))




def _mirror8_from_gdb(vals, exprs=MIRROR8_EXPRS):
    """gdb 读回的 `g_RatePara[0..7]` 文本 → 8 字节; 任一个读不到 → None(不猜 0)。

    `exprs` 由**调用方(脚本)**给(`VARS_C`)—— "这个断点上读什么"是子项数据, 与"怎么把 gdb 的
    打印解成值"分开(见本文件 3-1 段头那条"各自的量 = 脚本的数据")。缺省值只是兜底。
    """
    out = []
    for e in exprs:
        v = gdb_ints((vals or {}).get(e))
        if not v:
            return None
        out.append(v[0] & 0xFF)
    return bytes(out)




# ---- ④b 的纯数据(源: TaskRate.c:180-190 的守卫链 / UserCfg.c:321 TAB_RatePara) ----
FALLBACK_MARK = 0x05     # 标记值: 写进 `zWeekDay` 的**合法且非默认**值(该字段守卫不查, 不会被拉回)


FALLBACK_RATE = 13       # 越界费率数: 帧路两个写入口都拒(实测), 只有注入送得进去


FALLBACK_DEFAULT8 = bytes.fromhex("0102080400007F01")   # TAB_RatePara 出厂默认(兜底后镜像应等于它)




def _fallback_verdict(ctrl, av8, wv8, raw=None):
    """④b 的判读: (对照成立?, 注入前那一停的镜像, 注入后那一停的镜像) → `(ok, detail)`。

    **为什么单列成纯函数**: 这段三分支原先长在 `rate_fallback_evidence()` 体里 ——
    它要串口+断点+注入才走得到, **离线测不着**。于是"`None` 被记成 `False`"那个错
    一路活到 2026-09-11 09:29 才炸在台面上(那次把一个探针读取失败说成了固件没兜底)。
    抽出来之后, 三种结局都能在 `__main__` 自检里逐条钉住 —— 不靠真表。

    **本函数只判读数, 不碰串口、不碰 judge。** 三种结局互斥:
      · `ctrl` 为假  ⇒ `None` —— 断点不可信, **本次没做成**(不是固件不对)
      · `wv8 is None` ⇒ `None` —— **镜像读不回来**, 同上
      · 否则          ⇒ `wv8 == 出厂默认` 的真假 —— 到这一步才轮到判固件
    `detail` 里**只写到那一步为止确定的事**, 不许替固件下结论。
    """
    if not ctrl:
        return None, (("对照读不回来(gdb 只回了 %s) ⇒ 断点的位置无从判断, 本次没做成" % _h8(av8))
                      if av8 is None else
                      ("断点疑: 注入点读到的镜像 %s 不含标记值 ⇒ 可能停在重读之前(静默假阴性)"
                       % _h8(av8)))
    if wv8 is None:
        return None, ("注入后镜像**读不回来**(gdb 那 8 个表达式有值没解出来) ⇒ 本次没做成, "
                      "**不判固件**。逐元素原始回读: %s" % (raw,))
    if wv8 == FALLBACK_DEFAULT8:
        return True, ("注入 %d 后镜像 %s ⇒ 整 8 字段 == TAB_RatePara 默认 ⇒ :188 兜底**执行过**"
                      % (FALLBACK_RATE, _h8(wv8)))
    return False, ("注入 %d 后镜像 %s ⇒ **未兜底**: 越界值 13 被留下了(守卫没拦)"
                   % (FALLBACK_RATE, _h8(wv8)))




def rate_fallback_evidence(ser, inj=None, at=None, watch=("TaskRate.c", 190), mirror=MIRROR8_EXPRS,
                           wait=2.5, settle=1.2, *, read_mirror):
    """判据④b 的证据: **注入** `g_RatePara[3]=13` → `:184` 拦 → `:188` 兜底 → 同拍停在 `:190` 读值。

    为什么要绕这一圈(而不是"发一帧写 13"): 两个写入口各自先按 `C_RateNum` 把 13 拒了
    (`rate_num_limit_evidence` 已实测), 帧路**造不出**这个状态。注入是**另一条触发通道**
    (CLAUDE.md「触发也有两个通道」), 于是"帧路不可达"与"证不了"第一次被分开 —— 本项不再是 unprovable。

    **分辨力从哪来**(没分辨力的对拍不算证据, 3-2 记过这条): 兜底把整 8 字段写成 `TAB_RatePara` 默认,
    而本表**台上现配置恰与默认同值** ⇒ 直接比"变没变"是同形。故先预置一个标记值: 把 `zWeekDay` 写成
    **合法且非默认**的 `FALLBACK_MARK`。于是同一次读数就能分辨 ——
      · 走了兜底        ⇒ 镜像 == `FALLBACK_DEFAULT8`(特征字 0x05→**0x7F**、费率数 13→**4**)
      · 没走兜底(坏固件) ⇒ 镜像保留注入值(费率数 **13**、特征字 **0x05**)
    判据断点取 `:190`(兜底支与正常支**都会**走到的那条 `Fetch_CRC`): 所以"停到 :190"本身**不构成证据**,
    **证据是停在那儿读到的值** —— 这正是本记录答得出 falsify 的原因。

    `at` 由**脚本**给(`GD.inject_anchor("Calculate_RateNo", "Read_ParaData")` 的产物): 该 `||` 链上
    编译器行号有洞(`:181-187` 整段无代码), 唯一可注入的时机**没有行号** ⇒ 只能从反汇编推。
    `at_vars` 读"注入**之前**"那一停的镜像 —— 它证"我们停在重读**之后**"; 若停在重读之前, 注入下一句
    就被覆盖, 表象是"固件没走那条分支"(**静默假阴性**), 故这条对照是承重的: 对照不成立时本记录记
    `ok=None`(没做成), **绝不记 FAIL**(那会冤枉固件)。

    末端**还原标记值**(注入只改 RAM, 下一拍 `:180` 重读 EEPROM 即自复原; 要还原的是写在 EEPROM 的
    `zWeekDay`)。返回 `(recs, lines)`。

    `read_mirror` = 调用方给的 AA80 读原语(`(ser, tag=…)` → `g_RatePara` 前 8 字节的原始字节):
    读在脚本(裸 `watch.watch_vars`), 库只拿它回来的字节去判。
    """
    recs, lines = [], []
    if inj is None or at is None:
        lines.append("无注入通道(台面没接 J-Link / 脚本没给注入点) ⇒ ④b 这一半**未做**, 不记 FAIL")
        return recs, lines
    base = read_rate_para(ser, wait=wait)
    o_zw = base.get("zWeekDay")
    lines.append("注入前基线: zWeekDay=%s 费率数=%s 镜像=%s"
                 % (o_zw, base.get("rate"), _h8(read_mirror(ser, wait=wait))))
    try:
        write_rate_param(ser, "zWeekDay", FALLBACK_MARK, wait=wait, quiet=True)
        time.sleep(settle)
        m0 = read_mirror(ser, tag="预置标记值后", wait=wait)
        planted = bool(m0) and len(m0) >= 8 and m0[6] == FALLBACK_MARK
        # ⚠ `m0 is None`(读不回来) 与 `planted is False`(读到了、标记值不在)**不是一件事**:
        #   前者是**探针没读到**, 后者才是"写入口没让它落"。混成一句会把读取失败说成"种不上"。
        lines.append("预置标记值 zWeekDay=%#04x: 镜像=%s ⇒ %s"
                     % (FALLBACK_MARK, _h8(m0),
                        "**镜像读不回来** ⇒ 本次不做判据(探针的事, 不是写入口的事)"
                        if m0 is None else
                        "标记值到位" if planted else "**没写进去**(本次不做判据)"))
        # ⚠ **必须给触发**: `Calculate_RateNo` **不是热点** —— 它由 `Post_Message(ID_TaskRate,
        #   MSG_MinStep)` 驱动(写一次费率参量才跑一轮)。没有触发时 `with_inject` 只会干等超时,
        #   记出来是"没停到注入点", 与"断点错了/固件不对"长得一模一样(2026-09-11 实踩, 首跑 ④b 就
        #   是这么记成 ok=None 的)。这里用**等值写费率数**当驱动: 写入口成功后自己 Post 那条消息。
        #   触发走后台线程(库内会起), 因为它是阻塞式串口动作、而应答要等核心在跑才出得来。
        r = inj(at, [("g_RatePara[3]", FALLBACK_RATE)], watch=watch,
                watch_vars=mirror,             # ⚠ 逐元素读, 见 MIRROR8_EXPRS 上面的 ⚠
                at_vars=mirror,
                label="断[C] 注入 nRateNum=%d ⇒ 停在兜底之后的 %s"
                      % (FALLBACK_RATE, breakpoint.text(watch)),
                crit="④b" if planted else None,
                falsify="守卫不拦越界 nRateNum ⇒ 不跳 :188 兜底, 镜像保留注入值(%d)与标记值(%#04x)"
                        % (FALLBACK_RATE, FALLBACK_MARK),
                trigger=force_rate_recalc, trigger_args=(ser, base.get("rate")))
        if r is None:
            lines.append("注入观测没做成(judge 侧不挂判据) ⇒ ④b 未证")
            return recs, lines
        av8 = _mirror8_from_gdb(r.get("at_vals"), mirror)
        wv8 = _mirror8_from_gdb(r.get("vars"), mirror)
        # 对照: 注入点那一停的镜像必须**已带标记值**(= 被调函数的重读已经跑过), 且费率数仍是表上的值。
        ctrl = bool(av8) and av8[6] == FALLBACK_MARK and av8[3] == base.get("rate")
        lines.append("对照(注入前那一停): 镜像=%s ⇒ %s"
                     % (_h8(av8),
                        "**读不回来** ⇒ 对照不成立(探针的事, 不是断点的事)" if av8 is None else
                        "停在**重读之后**(注入不会被覆盖)" if ctrl else
                        "**可疑**: 断点可能落在重读之前 ⇒ 注入当场被覆盖, 本次不判"))
        lines.append("注入后停在 %s: 镜像=%s" % (breakpoint.text(watch), _h8(wv8)))
        # ⚠ 判读收在 `_fallback_verdict()` 里(纯函数, 离线可测)。2026-09-11 09:29 的假 FAIL
        #   (`log/3_1_rate_num_20260911_092928.log`, 退 1) 就是这段长在函数体里、只能靠真表跑到
        #   才漏出去的: 镜像**读不回来**被记成"越界值 13 被留下了(守卫没拦)"。三分钟后同一实验
        #   读出真值并**通过** —— 那次"失败"是假的。**探针没做成 ≠ 固件不对。**
        if r.get("ok") is True:
            r["ok"], r["detail"] = _fallback_verdict(ctrl, av8, wv8, raw=r.get("vars"))
        # 结论行**三态跟着记录的 ok 走**, 不跟着"镜像变没变"走: 读不回来时后者恒假, 照它写就会
        # 把"没读到"打成"未见兜底" —— 与上面那条假 FAIL 是同一个错的另一面。
        lines.append("④b 结论: %s" % (
            "兜底执行过(镜像回默认)" if r.get("ok") is True else
            "**未见兜底**" if r.get("ok") is False else
            "**本次没做成** ⇒ ④b 未证(不判固件)"))
        recs.append(r)
        return recs, lines
    finally:
        # 还原标记值(注入只改 RAM, 下一拍自复原; 要还原的是 EEPROM 里的 zWeekDay)。
        if o_zw is not None:
            write_rate_param(ser, "zWeekDay", o_zw, wait=wait, quiet=True)
            back = read_rate_param(ser, "zWeekDay", wait=wait)
            lines.append("还原 zWeekDay=%s → 读回 %s %s"
                         % (o_zw, back, "✓ 无净变" if back == o_zw else "✗ 需人工核!"))




# ============================================================================================
# 风险①/② 的证据动词(2026-09-14 建): 把「费率参数静默兜底」这两条**在真表上造出来**
# ============================================================================================
# 出处: 工程师对 3-1 提了两条"源码里不存在这些风险(有校验)"。核过源码后结论是
# **校验确实有, 但它的产物是静默兜底** —— 于是这两条不是"文档里的一句话", 是**可造可测的故障**。
#
#   · ①(判据⑤): 参数值不合法 ⇒ 表内部**静默恢复出厂默认继续跑**, **不改 EEPROM、不通知主站、不自愈**。
#     源码依据: `Calculate_RateNo` 的守卫链 `TaskRate.c:180-189` 与 `Get_RatePara` `TaskRate.c:699-715`,
#     守卫不过时都只 `Copy_Data(&g_RatePara[0], TAB_RatePara, LEN_RatePara)` —— **两条函数体内都没有
#     `Write_ParaData`** ⇒ 只改 RAM 镜像, EEPROM 一动不动。
#     ⚠ **工程师那句"主站读 EEPROM 表实为运行 RAM 的值"实测不成立**(2026-09-14 实跑校正): 645 读
#     `noWeekDay` 走 `DLT645App.c:5685` 的 `Read_ParaData(ID_RatePara,…)` ⇒ `Platform/ParaData.c:271`
#     ⇒ `VerRd_EEprom` = **EEPROM 本体**, 不经过 `Get_RatePara` 那份镜像。于是缺陷的真实形状是
#     **两边各说各话**: 内部算费率用回默认后的 RAM, 主站读到的却是 EEPROM 里的越界原值(且出帧前先被
#     `Platform/Common.c:35` 的 `HEX_BCD` 按 `%100` 截位, `0xFF`→`0x55`=85)。详见
#     `rate_silent_default_evidence` 的 docstring。
#   · ②(判据⑥a/⑥b): 主站发**写**时表自动读整块底稿, 读失败就拿默认值初始化整块再把主站那一个值
#     写上去, **不报错**。**645 侧成立 / 698 侧相反**(这个"相反"正是工程师那句"有校验"的对错各一半):
#       645 `DLT645App.c:1752`(费率数写入口的 `if (TRUE != Read_ParaData(…))`)**等 7 处**都是
#         `Copy_Data(&pFrame[DAT9], TAB_RatePara, LEN_RatePara)` 之后照写、`comSta = OK_FRAME`(回成功);
#       698 `DLT698App.c:10480` 是 `if (TRUE == Read_ParaData(…)) {…}`(**没有 else**)⇒ 读失败时
#         `DAR` 留在 `:10441` 的 `DAR_OtherErr`, **报错且一字不写**。
#
# ---- 纯数据(区号/偏移/长度/标记值; 全部来自 .out 与源码, 不手抄地址) ----
# 费率参数块在**外部 EEPROM** 里的位置 = `TAB_Para[ID_RatePara] = {len=0x8, addr=0x92A}`(Platform/ParaData.c)。
# ⚠ 区号 3 的**区内偏移**在本台从未实测核对过(仓里只实测过区 1 RAM 的偏移换算), 故那次直读(`read_ee`,
#   实现住 3-1 脚本的 `_ee8`)的读数**必须**先与 645 读回互核才准用 —— 见 `_ee_xcheck`。
RATE_PARA_EE = (3, 0x92A, 8)


RATE_PARA_698_ALL = "400C0200"      # 698 读费率参数**整块**(应答数据域布局未核 ⇒ 只作观察, 不解读)


RATE_PARA_698_RATE = "400C0204"     # 698 写费率数单项(④a 已实测: 越界 13 回 DAR_OverRate=19)


_RP_IDX = {k: i for i, k in enumerate(_RP_ORDER)}   # 字段名 → 块内下标(enum @ TaskRate.c:160-169)


# 区3 偏移互核**只认这 5 个字段**: 它们两侧的编码是同一个二进制值, 一比就该相等。
# 不比 `holiday`(645 线上 2B / 表内 1B) · `step`(写入口死, 值恒 0) · `noWeekDay`(① 正是要种它)。
_EE_XCHECK = ("zone", "list", "slot", "rate", "zWeekDay")


_RP_WRITE_SKIP = ("step",)          # 非本地表 ⇒ 阶梯数写入口回 ER_D0D1(死); 出厂默认也是 0 ⇒ 还原时跳过


PLANT_NW = 0xFF                     # ① 的预置物: 两个写入口都**明写受理** 0xFF, 而守卫 `:186` (==0)||(>8) **拒**


PLANT_ZONE = 7                      # ② 的标记值: 合法(1~14) ⇒ 守卫不拒 ⇒ 它活没活下来就能分辨兜底发没发生


INJ_EE_BREAK = ("temp[0]", "temp[0] ^ 0xFF")   # ② 的注入: 打坏 CRC 覆盖的第一个字节(见下 ⚠)




def _ee_xcheck(base, e0):
    """`(645 读回, AA80 直读块)` → 对不上的字段名列表。**空列表 = AA80 区3 读法可用**。"""
    return [k for k in _EE_XCHECK
            if base.get(k) is not None and e0 is not None and base[k] != e0[_RP_IDX[k]]]




def _rate_write_eq(ser, key, n, wait=25.0):
    """② 的触发: **等值写**一个费率参量 —— 写入口成功后自己 `Post_Message(ID_TaskRate, MSG_MinStep)`,
    于是"我们发的那一帧"就是驱动那次调用的扳机(不靠自然分节拍)。

    ⚠ **串口超时必须给足**: 这一次里核心要停**三次**(汇合点 / 主份 / 备用份, 每次 1~3s), 而应答要等
      我们放行之后才出得来。按帧路缺省的 2.5s 会把它记成"超时", 而**帧其实成功了** ——
      `with_inject` 的 `trigger_error` 是**环境**那一类, 不是固件不对(见它的 docstring)。"""
    return write_rate_param(ser, key, n, wait=wait)




def _rate_write_eq_698(ser, oad, val, wait=25.0):
    """② 对照组(698 写入口)的触发: 同一件"等值写费率数", 走 698 的 OAD 写入口，返回整数 DAR。
    `0x11` = unsigned 外壳(出处: 2026-09-10 实测的应答形态 + ④a 已实跑的那一发)。"""
    return Meter.attach(ser).write(oad, decode_data(bytes([17, val]))[0], chip='管理芯', timeout=wait)




def rate_silent_default_evidence(ser, ee=RATE_PARA_EE, plant=PLANT_NW, wait=2.5, settle=1.5,
                                 *, read_ee, read_mirror):
    """判据⑤ 的证据(风险①): 越界参数进 EEPROM ⇒ 表内部**静默回默认继续跑**, 而 EEPROM 原文不动、
    写入口报成功、永不自愈 ⇒ **主站看到的数与表自用的数分叉**。返回 `(recs, why, scope)`,
    `scope=None` = 这一支半途中止。

    **免注入的真故障**(这是本支的可贵之处: 不需要 J-Link, `--no-gdb` 台面上照样做得成):
    两个写入口都**受理** `noWeekDay = 0xFF`(标准里"周休日不使用时段表"义, `DLT645App.c:2100` /
    `DLT698App.c` 同款 `|| (值==0xFF)`), 而计算体守卫 `TaskRate.c:186` 是 `(==0)||(>8)` ⇒ **拒它**。
    于是: 写入口把它原样写进 EEPROM ⇒ 下一拍重算时守卫判越界 ⇒ `Copy_Data(&g_RatePara[0], TAB_RatePara,
    LEN_RatePara)` **把内部镜像整个换回出厂默认**继续跑。全程 `Write_ParaData` **一次都没调**
    ⇒ EEPROM 里的 0xFF 原地不动 ⇒ **永不自愈**。

    ⚠ **分叉的方向, 实测与初判相反(2026-09-14 实跑后校正, 别再按旧说法写)**:
      工程师那句"主站读 EEPROM 表**实为运行 RAM** 的值"——就本判据用的这个 DI 而言**不成立**:
      645 读 `noWeekDay` 走的是 `DLT645App.c:5685`(`case 0x000802`, `Read_ParaData(ID_RatePara,…)`
      ⇒ `Platform/ParaData.c:271` ⇒ `VerRd_EEprom` = **外部 EEPROM 本体**), 没有走 `Get_RatePara`
      那份 RAM 镜像。所以主站读到的**恰恰是 EEPROM 里那个越界值**, 只是它出帧前先过了
      `Platform/Common.c:35` 的 `HEX_BCD`(`hex %= 100` 截位): `HEX_BCD(0xFF)` = **0x55 = 85** ——
      这解释了实测那一次 `645 读回=85` 的**来历**(85 不是厂默认 1, 也不是写进去的 255)。
      ⇒ **真正的缺陷形状是**: 内部悄悄改用默认值算费率, 主站却照 EEPROM 原样读到一个越界字节
      (还被截位成一个**看着像数**的 85), 两边自此各说各话, 且**没有任何一方被告知**。

    **四个面都要, 缺一面就不成证据**:
      · 写入口受理且回成功(`v == "PASS"`)              ⇒ 不是"被拒所以没事"
      · EEPROM 里那一字节**仍是 0xFF**                ⇒ 没被修正(AA80 直读区3, 先与 645 互核过)
      · 内部镜像 == 出厂默认(第 7 字节 = 1)           ⇒ 计算侧确实回默认了
      · 645 读回 **≠ 内部镜像的值**(实测 85 = `HEX_BCD(0xFF)`, 且 85 ≠ 1) ⇒ 两边分叉
    再**重算一次**, 四个面一模一样 ⇒ 不自愈。

    ⚠ **镜像是 AA80 直读 `g_RatePara`(区1)**, 与断点停在 `TaskRate.c:190` 读 `g_RatePara[0..7]` 是
      **同一个值的两条通道** —— 这里用 AA80 是为了本支在没接 J-Link 时也做得成: 风险①的证据全在
      "对外读数 vs EEPROM 本体"的分叉上, 两者都从串口取, 不需要停核。
    ⚠ 库里**不解读** 698 整块读(`RATE_PARA_698_ALL`)的应答 —— 它的数据域布局没核过。两次读数
      原样打进日志**只作观察**, 不参与判据(别把没核过的东西拿来下结论)。

    `read_ee` / `read_mirror` = 调用方给的两条 AA80 读原语(EEPROM 费率参数块 / `g_RatePara` 前 8 字节):
    读在脚本(裸 `watch.read_mem_aa80` / `watch.watch_vars`), 库只拿回来的字节去判。
    """
    recs, why = [], []
    base = read_rate_para(ser, wait=wait)
    if base.get("noWeekDay") is None or base.get("rate") is None:
        return [], why + ["费率参量读不出(645 无应答?) ⇒ 不写不动, 半途中止"], None
    e0 = read_ee(ser, ee, tag="基线", wait=wait)
    m0 = read_mirror(ser, tag="基线 g_RatePara 镜像", wait=wait)
    raw0 = Meter.attach(ser).exchange(encode_request('read', 0, RATE_PARA_698_ALL), chip='管理芯', timeout=wait)['apdu']
    why.append("基线: 645 %s" % {k: base[k] for k in _RP_ORDER})
    why.append("      EEPROM(AA80 区%d 0x%X)=%s | 内存镜像=%s | 698 整块=%s"
               % (ee[0], ee[1], _h8(e0), _h8(m0),
                  (raw0 or b"").hex(" ").upper() or "(无应答/只作观察)"))
    if e0 is None:
        return [], why + ["AA80 读不到外部 EEPROM 的费率参数块(整帧静默 ⇒ 越界或区3 偏移不对) "
                          "⇒ 本支**未做**(记不了'EEPROM 没被改'), 半途中止"], None
    bad = _ee_xcheck(base, e0)
    why.append("互核(区3 偏移验证, 比 %s): %s" % (list(_EE_XCHECK),
               "✓ 一致 ⇒ AA80 区3 读法可用" if not bad else
               "✗ 不一致 %s ⇒ **AA80 区3 的区内偏移未验, 本支不作数**" % bad))
    if bad:
        return [], why + ["AA80 直读块与 645 读回对不上 ⇒ 不能拿它当 EEPROM 的证据, 半途中止"], None
    e_nw, m_nw = _RP_IDX["noWeekDay"], _RP_IDX["noWeekDay"]
    o_nw = e0[e_nw]
    if o_nw == (plant & 0xFF):
        return [], why + ["基线 noWeekDay 已经是 %#04x —— 写下去毫无变化, 本支造不出故障, 半途中止"
                          % (plant & 0xFF)], None
    recs = []
    try:
        # ---- 预置(正常 645 写入口; 落一条编程记录, 与原有写参数同性质) ----
        v, n = write_rate_param(ser, "noWeekDay", plant, wait=wait)
        time.sleep(settle)                     # 写入口成功后自己 Post 了消息; 给重算 ~1.5s
        why.append("预置: 645 写 noWeekDay=%#04x → %s %s" % (plant, v, n or ""))
        force_rate_recalc(ser, base["rate"], wait=wait, quiet=True)
        time.sleep(settle)
        e1 = read_ee(ser, ee, tag="预置后", wait=wait)
        m1 = read_mirror(ser, tag="预置后镜像", wait=wait)
        b1_raw = read_param_di(ser, RATE_PARA_DI["noWeekDay"], wait=wait, quiet=True)
        b1 = dec_rate_val("noWeekDay", b1_raw, _RATE_PARA_NB["noWeekDay"])
        raw1 = Meter.attach(ser).exchange(encode_request('read', 0, RATE_PARA_698_ALL), chip='管理芯', timeout=wait)['apdu']
        why.append("预置后: EEPROM 第7字节=%s | 镜像=%s | 645 读回=%s(原始 %s) | 698 整块=%s"
                   % ((("%#04x" % e1[e_nw]) if e1 is not None else "读不到"), _h8(m1), b1,
                      ("%02X" % b1_raw[0]) if b1_raw else "-",
                      (raw1 or b"").hex(" ").upper() or "(无应答/只作观察)"))
        # ---- 再重算一次: 现象重演 = 不自愈 ----
        force_rate_recalc(ser, base["rate"], wait=wait, quiet=True)
        time.sleep(settle)
        e2 = read_ee(ser, ee, tag="第二次重算后", wait=wait)
        m2 = read_mirror(ser, tag="第二次重算后镜像", wait=wait)
        b2 = dec_rate_val("noWeekDay", read_param_di(ser, RATE_PARA_DI["noWeekDay"],
                                                    wait=wait, quiet=True), _RATE_PARA_NB["noWeekDay"])
        # ---- 四个面 ----
        d_nw = FALLBACK_DEFAULT8[_RP_IDX["noWeekDay"]]
        f_write = (v == "PASS")
        f_ee = (e1 is not None) and (e1[e_nw] == (plant & 0xFF))
        f_mirror = (m1 is not None) and (m1 == FALLBACK_DEFAULT8)
        f_read = (b1 is not None) and (b1 != d_nw)
        f_replay = (e2 is not None and m2 is not None and b2 is not None
                    and e2 == e1 and m2 == m1 and b2 == b1)
        why.append("四面: 写入口成功=%s | EEPROM 仍=%#04x=%s | 镜像==出厂默认=%s | 主站读回=%s(!= %d)=%s"
                   " | 重算重演=%s"
                   % (f_write, plant & 0xFF, f_ee, f_mirror, b1, d_nw, f_read, f_replay))
        # 三态: 探针没读回来 ⇒ **没做成**(None), 不是"固件没这个现象"
        probe_ok = (e1 is not None and m1 is not None and b1 is not None)
        ok = (f_write and f_ee and f_mirror and f_read and f_replay) if probe_ok else None
        detail = ("; ".join(why[-2:])) + (
            "" if probe_ok else " | **探针没读回来** ⇒ 本支没做成, 不判固件")
        recs.append(rec("⑤ 越界 noWeekDay 被静默回默认: EEPROM 原文不动、主站读回≠内部自用、重算重演",
                        ok, detail, crit="⑤",
                        falsify="若固件拒收 0xFF、或把内部默认**回写修正**到 EEPROM、或上报错误/落告警, "
                                "则 EEPROM 那一字节会被改 / 镜像仍是 0xFF / 回帧不是成功 —— 任一成立即本条不成立"))
    finally:
        # ---- 自还原 + 复核(走无注入的正常写入口) ----
        vr, nr = write_rate_param(ser, "noWeekDay", o_nw, wait=wait)
        time.sleep(settle)
        eR = read_ee(ser, ee, tag="还原后", wait=wait)
        bR = dec_rate_val("noWeekDay", read_param_di(ser, RATE_PARA_DI["noWeekDay"],
                                                    wait=wait, quiet=True), _RATE_PARA_NB["noWeekDay"])
        same = (eR is not None) and (eR[_RP_IDX["noWeekDay"]] == o_nw) and (bR is not None)
        why.append("还原 noWeekDay=%#04x → %s; 复核 EEPROM 第7字节=%s 645 读回=%s ⇒ %s"
                   % (o_nw, vr, ("%#04x" % eR[_RP_IDX["noWeekDay"]]) if eR is not None else "读不到",
                      bR, "✓ 无净变" if same else "✗ **需人工核!**"))
        if not same:
            recs.append(rec("① 预置物已还原为原值", False, why[-1], crit=None))
    return recs, why, True




def rate_write_fallback_evidence(ser, inj=None, at=None, watch=None,
                                 gate645=("DLT645App.c", 1752), gate698=("DLT698App.c", 10480),
                                 ee=RATE_PARA_EE, plant_zone=PLANT_ZONE, rate_n=None,
                                 timeout=25.0, wait=2.5, settle=1.5, *, read_ee):
    """判据⑥a/⑥b 的证据(风险②): "写入口读底稿失败 ⇒ 拿厂默认当底稿把主站那一个值写上去、不报错"。
    **645 侧成立(⑥a)/ 698 侧相反(⑥b, 同一故障下报错且一字不写)**。返回 `(recs, why, scope)`。

    为什么要这一圈(而不是"发一帧把 EEPROM 读坏"): 帧路**造不出**"读底稿失败" ——
    `Read_ParaData` 走 `VerRd_EEprom` 的**双份 + 双 CRC** 结构(`Platform/EEprom.c`), 只有**主份和
    备用份的 CRC 同时**不过才 `return OTHER`, 而 `Read_ParaData` 把 `OTHER` 映射成 `FALSE`。
    故换一条触发通道: 在两个可注入瞬间各打坏 CRC 覆盖的第一个字节(`temp[0] ^= 0xFF`)。
    两个瞬间都由 `.out` 反汇编推(`inject_anchors("VerRd_EEprom","Read_EEprom")` 的第 0/第 1 处),
    **不收手抄地址**。

    ⚠ **`gate` 是承重的**(本参数就是为这一支加的): `VerRd_EEprom` 是**热路径**(每个参数读都过它),
      不管住就会先命中**别人的**一次调用, 打坏的是无关参数 —— 而表象是"我们要造的状态没出现",
      也就是本仓最忌讳的**静默假阴性**。故先在**写入口那一行**停一下(那一行**只可能**由我们发的那一帧
      造成), 把"这一次调用"认下来, 再挂注入点。

    **标记值**: 先把 `zone` 写成合法的 `plant_zone`(守卫不拒 ⇒ 它**必须活下来**)。于是同一次读数
    就能分辨: 兜底发生了 ⇒ 整块 == `FALLBACK_DEFAULT8`(我预置的 7 被顶掉); 没发生 ⇒ 块里还是 7。
    ⚠ 预置必须**先复核到位**(见下 `planted`), 否则"基线本来就是厂默认 + 注入没生效"会**假通过**。

    **判据怎么落**(每条只在对照齐备时才认领, 缺一样记 `ok=None` = 没做成, **绝不记 FAIL**):
      · ⑥a: 两处都注成 + 汇合点命中 + 回帧**成功** + 块 == 厂默认;
      · ⑥b: 同一故障打 698 写入口(汇合点换成 `DLT698App.c:10480`)⇒ 回帧**错误**(DAR≠0)且块**一字未动**。

    `read_ee` = 调用方给的 AA80 读原语(`(ser, ee, tag=…)` → EEPROM 费率参数块 8 字节): 读在脚本
    (裸 `watch.read_mem_aa80`), 库只拿回来的字节去判。
    """
    recs, why = [], []
    if inj is None or at is None or watch is None:
        why.append("无注入通道(台面没接 J-Link / 脚本没给注入点) ⇒ ⑥a/⑥b 这两半**未做**, 不记 FAIL")
        return recs, why, None
    base = read_rate_para(ser, wait=wait)
    if base.get("zone") is None or base.get("rate") is None:
        return [], why + ["费率参量读不出(645 无应答?) ⇒ 不写不动, 半途中止"], None
    if rate_n is None:
        rate_n = base["rate"]
    e0 = read_ee(ser, ee, tag="基线", wait=wait)
    why.append("基线: 645 %s | EEPROM=%s" % ({k: base[k] for k in _RP_ORDER}, _h8(e0)))
    bad = _ee_xcheck(base, e0)
    if e0 is None or bad:
        why.append("AA80 区3 这一通道本次不可用(%s)—— 判读改以 **645 读回**为唯一通道"
                   % ("整帧静默/读不到" if e0 is None else "与 645 读回对不上: %s" % bad))
    z_i = _RP_IDX["zone"]
    shot = []

    def _plant():
        """预置标记值 zone=plant_zone(合法 ⇒ 守卫不拒) → 复核到位。回 (到位?, 说明)。"""
        v, n = write_rate_param(ser, "zone", plant_zone, wait=wait, quiet=True)
        time.sleep(settle)
        eb = read_ee(ser, ee, tag="预置 zone 后", wait=wait)
        rb = read_rate_param(ser, "zone", wait=wait, quiet=True)
        hit_ee = (eb is not None) and (eb[z_i] == plant_zone)
        hit_645 = (rb == plant_zone)
        return (v == "PASS") and (hit_ee or hit_645), \
            ("zone=%d 写→%s; EEPROM 首字节=%s; 645 读回=%s"
             % (plant_zone, v, (("%#04x" % eb[z_i]) if eb is not None else "读不到"), rb))

    def _after(tag):
        """一次之后: 块 + 645 读回。回 (块|None, {字段:值}, 说明)。"""
        eb = read_ee(ser, ee, tag=tag, wait=wait)
        rb = read_rate_para(ser, wait=wait, quiet=True)
        return eb, rb, ("EEPROM=%s | 645 读回=%s" % (_h8(eb), {k: rb[k] for k in _RP_ORDER}))

    try:
        # ================= ⑥a: 645 写入口 =================
        okp, info = _plant()
        why.append("【⑥a】预置标记值: " + info)
        if not okp:
            why.append("【⑥a】**标记值没写进去** ⇒ 本半支不做(写不进去时'块变成厂默认'分辨不出兜底发生没发生)")
        else:
            # ⚠ `then_assigns` 是**承重的, 不是锦上添花**: 只打坏主份 ⇒ `VerRd_EEprom` 拿**备用份**
            #   一试就过 ⇒ `Read_ParaData` 回 TRUE ⇒ 兜底根本不发生, 而表象是"我预置的标记值还在",
            #   也就是把"本次没把故障造出来"读成"固件没有这个缺陷"。**双份都要打坏**。
            r = inj(at, [INJ_EE_BREAK], watch=watch, then_assigns=[INJ_EE_BREAK],
                    label="断[D/E] 打坏 VerRd_EEprom 双份 CRC(645 写入口)",
                    timeout=timeout, gate=gate645,
                    trigger=_rate_write_eq, trigger_args=(ser, "rate", rate_n, timeout))
            shot.append(r)
            tr = (r or {}).get("trigger_result")
            why.append("【⑥a】触发帧(645 等值写费率数)=%s | 汇合点=%s | 注入点=%s | 判据断点=%s | 注入=%s | 判据断点补注=%s"
                       % (tr, (r or {}).get("gate_hit"),
                          "命中" if (r or {}).get("at_hit") else "未命中",
                          (r or {}).get("watch_hit") or "未命中",
                          "; ".join((r or {}).get("injects") or []) or "(无)",
                          "; ".join((r or {}).get("then_injects") or []) or "(无)"))
            eb, rb, info = _after("⑥a 之后")
            why.append("【⑥a】" + info)
            # 三态: 探针/注入这一次没做成 ⇒ None; 做成了才轮到判固件。
            if r is None or r.get("trigger_error") is not None:
                why.append("【⑥a】**触发里抛了**(%s)⇒ 这一次没做成(环境那一类, 不是固件)"
                           % (r or {}).get("trigger_error"))
                recs.append(rec("⑥a 645 写入口读底稿失败 ⇒ 拿厂默认当底稿整块写回并回成功",
                                None, "触发未成功收线: %s" % why[-1], crit="⑥a",
                                trig=judge.TRIG_INJECT,
                                falsify="若 645 在底稿读失败时不写、或回错误码, 则我预置的标记值仍在 / 主站收到错误"))
            elif r.get("ok") is not True:
                why.append("【⑥a】**没停到两处**(汇合点/注入点/判据断点有一处没到)⇒ 一个字都没改成, 本半支没做成")
                recs.append(rec("⑥a 645 写入口读底稿失败 ⇒ 拿厂默认当底稿整块写回并回成功",
                                None, r.get("detail") or "未停到", crit="⑥a",
                                trig=judge.TRIG_INJECT,
                                falsify="若 645 在底稿读失败时不写、或回错误码, 则我预置的标记值仍在 / 主站收到错误"))
            else:
                blk = (eb == FALLBACK_DEFAULT8) if eb is not None else None
                gone = (rb.get("zone") is not None) and (rb["zone"] != plant_zone)
                ok = bool(gone and (blk is not False))
                # ⚠ 三停**照实报**(别写死"三停全到"): 2026-09-14 实跑那一版就是写死的, 而同一份
                #   记录里 `判据断点` 因读错键印成 `None` —— 日志自相矛盾, 复核的人只能信写死的那半句。
                stops = "+".join([("汇合点" if r.get("gate_hit") else "**汇合点没到**"),
                                  ("注入点" if r.get("at_hit") else "**注入点没到**"),
                                  ("判据断点" if r.get("watch_hit") else "**判据断点没到**")])
                detail = ("三停: %s | 回帧=%s | 标记值 zone=%d "
                          "%s | 整块==厂默认=%s" % (stops, tr, plant_zone,
                                                  "**已被顶掉**" if gone else "**仍在**",
                                                  blk if blk is not None else "(AA80 通道本次不可用)"))
                recs.append(rec("⑥a 645 写入口读底稿失败 ⇒ 拿厂默认当底稿整块写回并回成功",
                                ok, detail, crit="⑥a", trig=judge.TRIG_INJECT,
                                falsify="若 645 在底稿读失败时不写、或回错误码, 则我预置的标记值仍在(块==厂默认 "
                                        "不成立)/ 主站收到错误"))
        # ================= ⑥b: 698 写入口(对照组) =================
        okp, info = _plant()
        why.append("【⑥b】重新预置标记值: " + info)
        if not okp:
            why.append("【⑥b】**标记值没写进去** ⇒ 本半支不做")
        else:
            r = inj(at, [INJ_EE_BREAK], watch=watch, then_assigns=[INJ_EE_BREAK],
                    label="断[D/E] 打坏 VerRd_EEprom 双份 CRC(698 写入口)",
                    timeout=timeout, gate=gate698,
                    trigger=_rate_write_eq_698, trigger_args=(ser, RATE_PARA_698_RATE, rate_n, timeout))
            shot.append(r)
            tr = (r or {}).get("trigger_result")
            dar = tr[2] if isinstance(tr, (tuple, list)) and len(tr) >= 3 else None
            why.append("【⑥b】触发帧(698 等值写费率数 %s)=%s | 汇合点=%s | 注入点=%s | 判据断点=%s | DAR=%s"
                       % (RATE_PARA_698_RATE, tr, (r or {}).get("gate_hit"),
                          "命中" if (r or {}).get("at_hit") else "未命中",
                          (r or {}).get("watch_hit") or "未命中", dar))
            eb, rb, info = _after("⑥b 之后")
            why.append("【⑥b】" + info)
            # ⚠ 698 的 `DAR` 与 645 的**错误标志位图**(`errflag_name`) 是两套编码, 别混着解读
            #   —— 本支只断言 `DAR != 0`(= 报了错), 不去解释那一位叫什么。
            if r is None or r.get("trigger_error") is not None:
                why.append("【⑥b】**触发里抛了**(%s)⇒ 这一次没做成" % (r or {}).get("trigger_error"))
                recs.append(rec("⑥b 698 写入口(对照): 同一故障下回错误且 EEPROM 一字未动", None,
                                "触发未成功收线", crit="⑥b", trig=judge.TRIG_INJECT,
                                falsify="若 698 也走 645 那条兜底, 则它回成功且整块变厂默认"))
            elif r.get("ok") is not True:
                why.append("【⑥b】**没停到两处** ⇒ 本半支没做成")
                recs.append(rec("⑥b 698 写入口(对照): 同一故障下回错误且 EEPROM 一字未动", None,
                                r.get("detail") or "未停到", crit="⑥b", trig=judge.TRIG_INJECT,
                                falsify="若 698 也走 645 那条兜底, 则它回成功且整块变厂默认"))
            else:
                kept = (eb is not None and eb[z_i] == plant_zone) or (rb.get("zone") == plant_zone)
                err = (dar is not None and dar != 0)
                ok = bool(kept and err)
                detail = ("注入同样打坏两处 CRC | 回帧=%s DAR=%s | 标记值 zone=%d %s"
                          % (tr, dar, plant_zone, "**仍在**(一字未动)" if kept else "**没了(被写了!)**"))
                recs.append(rec("⑥b 698 写入口(对照): 同一故障下回错误且 EEPROM 一字未动",
                                ok, detail, crit="⑥b", trig=judge.TRIG_INJECT,
                                falsify="若 698 也走 645 那条兜底, 则它回成功(DAR=0)且整块变厂默认"))
    finally:
        # ---- 整块还原 + 复核(走无注入的正常写入口) ----
        if base.get("zone") is not None:
            for k in _RP_ORDER:
                if k in _RP_WRITE_SKIP or base.get(k) is None:
                    continue
                write_rate_param(ser, k, base[k], wait=wait, quiet=True)
            time.sleep(settle)
            eR = read_ee(ser, ee, tag="还原后", wait=wait)
            rR = read_rate_para(ser, wait=wait, quiet=True)
            same645 = all(rR.get(k) == base.get(k) for k in _RP_ORDER if base.get(k) is not None)
            same_ee = (eR == e0) if (eR is not None and e0 is not None) else None
            same = same645 and (same_ee is not False)
            why.append("还原(逐字段写回基线; 跳过不可写的 %s): 645 复核=%s | EEPROM 复核=%s ⇒ %s"
                       % (list(_RP_WRITE_SKIP), "✓" if same645 else "✗ %s" % {k: rR[k] for k in _RP_ORDER},
                          {True: "✓ 与基线逐字节相同", False: "✗ %s != %s" % (_h8(eR), _h8(e0)),
                           None: "(本次 AA80 通道不可用)"}[same_ee],
                          "✓ 无净变" if same else "✗ **需人工核!**"))
            if not same:
                recs.append(rec("② 费率参数整块已还原为基线", False, why[-1], crit=None))
    return recs, why, True




def rate_para_criteria():
    """3-1 的预设判据条目。

    拆分说明(**不是洁癖, 不拆就会记出假通过**):
      · ② 一条: "归属=所设费率号"与"无错位"是同一次读数的两个面(rate/solt 一起看), 合成一条;
        一个只错位不错费率的固件照样会 FAIL 这条 —— 没必要拆。
      · ③ 拆 a/b/c: 规格原文"不同日期类型取表正确"断的是**三件独立的事**(节假日/周休日/普通日三条
        分支)。本表**出厂特征字=0x7F、假日数=0 ⇒ 前两条分支一次都不走** ⇒ 合成一条的话, 只测普通日
        也能记"满足", 那两条就成了白捡的。
      · ④ 拆 a/b: ④a(12 上限生效/13 被拒)= **帧路**能证(两个写入口各自先拦); ④b(:184 拦→:188 兜底)
        要 `g_RatePara[nRateNum]>12` 这个**帧路不可达**的状态 —— 于是它**换一条触发通道**去证:
        `rate_fallback_evidence()` 用**注入**在 `Read_ParaData` 重读之后、守卫之前把那个值写进 RAM。
        ⚠ **"帧路造不出" ≠ "证不了"**(2026-09-11 校正): 早先这里写的是 unprovable, 理由里夹了
        "swdbg 有意不提供写内存接口" —— 那把**我自己的收窄设计**说成了台面事实。事实是: 状态可达
        (注入观测造得出), 只是**不经帧**。所以 ④b 照常有人认领, 且认领它的记录带 `trig=注入` 标记
        (`common/judge.py` 会把它显形成 `[断点/注入]`, 复核时必须照同一造法复现)。
    """
    return {
        "②": "各费率时段归属 = 所设费率号、且无错位(g_RateNo/g_SoltNo 逐段对上所配时段表)",
        "③a": "节假日路径取表正确(假日条目指向的表号被取到)",
        "③b": "周休日路径取表正确(周休特征字/周休表号生效)",
        "③c": "普通日路径取表正确(时区表按当日选出的表号被取到)",
        "④a": "费率数上限 12 生效: 写 12 受理落库、写 13 被两条写入口拒",
        # ④b **触发通道 = 注入**(不是帧路: 两个写入口按 C_RateNum 先拦, 帧根本送不进 >12)。
        # 认领者在 `rate_fallback_evidence()`; 它的记录带 `trig=注入`, 汇总里显形 `[断点/注入]`。
        "④b": "nRateNum>12 时 :184 判越界 → :188 兜底默认(第 13 费率不生效)",
        # ⑤/⑥a/⑥b = 工程师提的"源码里不存在这些风险(有校验)"那两条。核过源码后结论是
        # **校验确实有, 但它的产物是静默兜底** —— 于是这三条不是"文档里的一句话", 是**可造可测的故障**:
        #   ⑤ 免注入(写入口受理 0xFF、守卫拒它, 见 `rate_silent_default_evidence`);
        #   ⑥a/⑥b 用注入造"读底稿失败"(帧路造不出: 双份+双 CRC, 见 `rate_write_fallback_evidence`)。
        # ⚠ 与 ④b 同一分寸: **本体是缺陷, 条目就断言缺陷现象** —— `ok=True` 意思是"缺陷在"(复现了),
        #   不是"表通过了"。所以每条都把 falsify 写成"什么固件会让它不成立"。
        "⑤": "越界 noWeekDay(写入口受理/守卫拒)被静默回默认: EEPROM 原文不动、"
              "主站读回(EEPROM 原值经 HEX_BCD)≠ 内部自用值、回帧成功、重算重演(不自愈)",
        "⑥a": "645 写入口读底稿失败时拿厂默认当底稿把整块写回(主站那一个值照写), 且回**写成功**",
        "⑥b": "698 写入口(对照)在**同一故障**下回错误(DAR≠0)且 EEPROM **一字未动**",
    }




def rate_para_roundtrip(ser, date, rate_n, trig=None, bp=None, wb_waived=False,
                        settle=1.6, wait=2.5, *, read_trace):
    """3-1 全流程 + 判据(库内单点, 脚本不留): ④a 上限 → ② 逐段归属 → ③ 三条取表路径 → 汇总。
    返回 (recs, why, scope) —— 与 3-2 同形: `scope is None` 表示**半途中止**(不靠文案嗅探)。
    参数: date='YYYY-MM-DD'(②③ 拨钟用的日期); rate_n=重算时等值写回的费率数(=表当前配置值)。
    `read_trace` = 调用方给的 AA80 读原语(读在脚本, 解码在 `rate_trace_decode`), 透传给 ②③。
    """
    why = []
    # ---- 断点观测接线: 脚本持会话, 库只收回调(库不许 import swdbg, 见 direct_trigger) ----
    trig = trig or direct_trigger
    # 有会话看 `at`(当场挂/用完撤)或 `no`(调用方预先挂好)任一个在。
    wb = bool((bp or {}).get("no") or (bp or {}).get("at"))
    if not wb and not wb_waived:
        runlog.emit("text", "   !! 本次无调试会话 → 断点观测(白盒)整体**未做**; 本次范围 = 仅黑盒"
              "(判过的只是对外行为, 内部指令路径未取证 —— 见 direct_trigger 与 CLAUDE.md)", channel='A')
    elif not wb:
        runlog.emit("text", "   -- 本次**用户指定**只做黑盒(串口观测) ⇒ 断点观测(白盒)按指定不做(内部指令路径未取证)", channel='A')

    # ---- 前置: 读当前配置(费率参数 + 生效时段表号 + 那张表的内容) ----
    orig = read_rate_para(ser, wait=wait)
    why.append("基线费率参数: %s" % {k: orig[k] for k in _RP_ORDER})
    if orig.get("rate") is None or orig.get("zone") is None:
        return [], why + ["费率参数读不出 ⇒ 不写不动, 半途中止"], None
    if orig["rate"] != rate_n:
        why.append("⚠ 传入 rate_n=%s 与表上费率数 %s 不一致 ⇒ 按表上的来" % (rate_n, orig["rate"]))
        rate_n = orig["rate"]
    d, m, _y = ymd_of(date)
    list_exp, alt = active_slot_no(ser, m, d, wait=wait + 0.5)
    why.append(alt)
    if list_exp is None:
        return [], why + ["当前套时区表读不出/形态不符 ⇒ 无法定②的期望表号, 半途中止"], None
    entries = read_slot_tab(ser, "cur", list_exp, wait=wait + 0.5)
    why.append("第%d号时段表: %s" % (list_exp, ("%d 段 %s" % (len(entries), entries)) if entries else "读不出"))
    if not entries:
        return [], why + ["生效时段表内容读不出 ⇒ ②无期望值可比, 半途中止"], None

    recs = []
    # ---- 判据④a(做完即把费率数写回原值) ----
    r4, l4 = rate_num_limit_evidence(ser, orig["rate"], wait=wait)
    recs += r4
    why += ["【④a】" + x for x in l4]
    # ---- 判据②(逐段拨钟) ----
    r2, l2 = rate_attribution_evidence(ser, entries, list_exp, date, rate_n,
                                       settle=settle, wait=wait, trig=trig, bp=bp, read_trace=read_trace)
    recs += r2
    why += ["【②】共 %d 段:" % len(entries)] + l2
    # ---- 判据③(三条路径, 自带还原) ----
    r3, l3 = date_type_evidence(ser, "%s 10:00:00" % date, rate_n, list_exp, settle=settle, wait=wait,
                                read_trace=read_trace)
    recs += r3
    why += ["【③】"] + l3
    return recs, why, True
