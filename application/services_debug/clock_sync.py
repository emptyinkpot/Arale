# -*- coding: utf-8 -*-
"""clock_sync —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog
from swdbg import breakpoint


# 本模块使用的混测布局、样例、等待参数；从旧工程画像迁入，数值保留。
CLOCK_BIG = 90

CLOCK_SMALL = 1

CLOCK_SETTLE = 8.0

CLOCK_ALIGN_SETTLE = 2.0

INJECT_AT = ("TaskTime.c", 1085)

INJECT_WATCH = ("TaskTime.c", 1087)

INJECT_DECIDE = ("Save_DateTime_Data", "Diff_Secs")

INJECT_TIMEOUT = 3.0

INJECT_SHOTS_STEADY = (              # 期望**不**跟随(expect="miss" ⇒ follow=False): 判定落点是 `target`
    {"delta": 1,  "crit": "③b", "expect": "miss"},
    {"delta": 0,  "crit": "③d", "expect": "miss"},
    {"delta": -1, "crit": "③e", "expect": "miss"},
)

INJECT_SHOTS_SHIFT = (               # 期望**跟随**(expect="hit" ⇒ follow=True): 落点是 `fallthru`
    # ⚠ 它**不会自愈**, 别写"扰动自愈": 前推 2s 之后两芯自然差变成 1s(恰在阈值内), 谁都不再跟随,
    #   于是管理芯就停在"比计量芯快 1s"这个新稳态上, 一直到收尾拨回真实时间。
    {"delta": 2,  "crit": "③c", "expect": "hit"},
)

INJECT_SHOTS = INJECT_SHOTS_STEADY + INJECT_SHOTS_SHIFT

CLOCK_STAMP_SECS = ((54, "④a"), (3, "④b"))

HOLD_SAMPLES = 12

HOLD_GAP = 2.0

HOLD_SETTLE = 8.0

HOLD_THRESH = 0.5

HOLD_CONFIRM = 3

from meterlib.p698 import dar_reason

from application import operations as app_ops, meter as app_clocks
from application.meter import Meter

import datetime
import time

from application.services_debug.commands import clock_add, clock_dt, inject_assigns, read_freeze_row, send_frame_id
from common.judge import rec



# ============================ 2-1『同步时钟·偏差计量芯钟不大于1s』(纯数据 + 判据, 2026-09-11) ============================

# ⚠ `CLOCK_BIG` 取 90(不是"一眼看得出跳没跳"的 30)是**为判据④服务的**: 瞬时冻结记录的时标是
#   **分钟粒度**(首跑实测: 10:33:47 触发, 记录写 10:33:00), 而 30s 的拨偏很可能跨不过分钟边界 ——
#   那就成了"改前改后同一分钟", 拿分钟去比**没有分辨力**。90s 保证跨过至少一个分钟。



















# ③ 每一次的**观察超时**(秒) —— 不是"窗口": 判定指令是**放行后第一停**, 微秒级的事。给这几秒
# 只是让"没停到"这条路有个上限(断点下不上/核没放起来), 与"归谁"无关(那把尺子已换成就地读判定)。
# ⚠ 旧的两个常量 `INJECT_WINDOW=1.5` / `INJECT_ATTRIB=0.5` 已**删掉**(2026-09-11): 窗口法连同
#   "拿放行后的秒数判这一停归谁"一起被推翻(见 `INJECT_DECIDE` 上面那段)。留着它们会变成两个
#   **读着像现行规矩的死常量**, 下次有人照着调参就白调。












def clock_sync_criteria():
    """2-1 的预设判据条目。

    拆分说明(**不是洁癖, 不拆就会记出假通过**):
      · ② 拆 a/b: ②a「管理芯钟真被改了」= **对外行为**, 串口读双芯钟即得; ②b「跟随支真被执行」
        = **指令路径**, 只有断点观测给得出。合成一条的话, 台面没接 J-Link 时 ②b 的证据根本不存在,
        而 ②a 一过整条就记「满足」—— 内部路径没人证过却报了绿。
      · ③ 同理拆 a/b, 而且 ③ 的**多半重量在 b**: 跟随窗口只有 |差| ≤ 1s, 而 RTC 读数是**秒粒度**,
        "跟了"与"没跟"在串口上只差 1 秒 —— 与串口往返噪声同量级(②a 那种 30s 的跳变才一眼可辨)。
        所以 ③a 是**佐证**、③b/c/d/e(判定指令**就地读出的落点** = 指令路径硬证)才是 ③ 的承重墙。
      · ③ 的边界点是**四点不是一点**: 判据是 `> 1`, 秒是整数 ⇒ 边界只有 {0, 1, 2}。只证 `差 1 不跟随`
        等于只证了阈值的一个侧面(阈值仍可能被写成 ≥1、或写成 ≥5 —— 后者单看 ③b 与 ② 都发现不了)。
        ⇒ 拆 ③b(差 1 不跟随)/ ③c(差 2 **跟随**, 与 ③b 配对把阈值夹死在 (1, 2])/ ③d(差 0 不动)/
        ③e(差 −1 不动)。四条各有各的 falsify, 合成一条就只剩"这个窗口没动"这一个观感。
      · ④ 一条: 「改后时标正常」是一个整体观感(时标既要是新钟、又要落得下来), 不拆。
        ⚠ 它**不是** ②a 的复述: ②a 只证"钟被改了", ④ 证"改完之后**拿这颗钟给记录打戳**还是对的"
        (RTC 写坏/时标基址跑偏这类故障只在记录时标上显形)。本函数跑**两次**, 分别覆盖判据接受的
        "当分钟"与"自然跨下一分钟"两支 —— 只是同一判据的两条样本, 不是两条判据。
    """
    return {
        "②a": "计量芯钟被拨偏 >1s ⇒ 管理芯钟跳到计量芯钟(自动跟随, 对外行为; **正反两个方向各一次**"
               " —— 判据没写方向, 只测正向分辨不出『有符号当无符号比较』与『只认正向』这两类实现)",
        "②b": "断点观测: 断[A] TaskTime.c:1087 Set_MeterTime(objtime) 被执行(跟随支真被走到)",
        "③a": "计量芯钟偏差 ≤1s ⇒ 管理芯**本地钟未被拉走**。量法 = **不停核窗口**: 把两芯摆到 |差| ≤ 1 的稳态, 然后连采 `管理芯−墙钟` 12 点(约 42s), **全程不碰调试器**; 窗口前 1/3 点 与后 1/3 点各取 max, 之差 = 阶跃, 阈值 0.5s(跟随即被拉 ±1s)。两个窗口各走一侧 —— **自然稳态** 与 **把计量芯拨到管理芯另一侧** —— 跟随的方向两侧相反, 只测一侧看不出『只认一侧』的实现",
        "③b": "断点观测: 差恰 1s ⇒ 判定指令(`cmp r0,#2` 后的 `bcc`)就地读出**落点 = 跳走那一支**"
               "(= `Set_MeterTime` 没被执行; 边界内不跟随)",
        "③c": "断点观测: 差恰 2s ⇒ 判定指令就地读出**落点 = 被保护那一支** —— 与『差恰 1s ⇒ "
               "落点 = 跳走那一支』那一条配对, 把阈值夹死在 (1, 2]",
        "③d": "断点观测: 差恰 0s ⇒ 判定指令就地读出落点 = 跳走那一支(没被执行)",
        "③e": "断点观测: 差恰 −1s(反方向)⇒ 判定指令就地读出落点 = 跳走那一支(判据两个方向对称)",
        "④":  "跟随改钟后, 新落的瞬时冻结记录时标 == 新钟(改后时标正常; 两次覆盖 '当分钟' 与"
               "'自然跨下一分钟' 两支)",
    }




def clock_offset_samples(ser, n=3, gap=1.0, wait=2.0, tag=""):
    """连读 n 次双芯钟 → 每次的 `(计量芯 − 管理芯)` 秒差列表(读不回来的那次跳过)。

    为什么要有它: 2-1 要判的偏差只有 **1 秒**, 而 RTC 读数是**秒粒度** —— 单次读数差 1 秒与量化
    噪声同量级。多采几次才敢说"差一直在那儿"(见 `clock_sync_evidence` 里 ③a 的说明)。
    """
    offs, lines = [], []
    for i in range(n):
        m = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=wait, quiet=True))
        g = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='计量芯', timeout=wait, quiet=True))
        dm, dg = clock_dt(m), clock_dt(g)
        if dm is None or dg is None:
            lines.append("   样本%d: 读不回(管理芯=%s 计量芯=%s) → 跳过" % (i + 1, m, g))
            continue
        offs.append((dg - dm).total_seconds())
        lines.append("   样本%d: 管理芯=%s 计量芯=%s ⇒ 差 %+.0fs" % (i + 1, m, g, offs[-1]))
        if i != n - 1:
            time.sleep(gap)
    if tag:
        runlog.emit("text", "   -- %s 双芯差采样(%d/%d 有效) --" % (tag, len(offs), n), channel='A')
        for x in lines:
            runlog.emit("text", x, channel='A')
    return offs, lines




def _wall_series(ser, n=8, gap=2.0, wait=3.0):
    """连读 n 次**管理芯**钟 + 墙钟 → `(偏移列表, 明细行)`。**一份采样, 两个用法**。

    `wall_offset_samples`(返 max)与 ③a 的**计分窗口**(`clock_hold_evidence` —— 它要把窗口切成
    前/后两段各取 max, 需要**整条序列**而不是那一个 max)共用这一段。抄第二份迟早分叉。
    """
    offs, lines = [], []
    for i in range(n):
        t0 = time.time()
        m = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=wait, quiet=True))
        t1 = time.time()
        g = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='计量芯', timeout=wait, quiet=True))
        dm, dg = clock_dt(m), clock_dt(g)
        if dm is None:
            lines.append("   样本%d: 管理芯读不回(%r) → 跳过" % (i + 1, m))
        else:
            # 墙钟取**往返中点**: 管理芯回的钟是它组帧那一刻的, 取中点把往返延迟对折。
            o = (dm - datetime.datetime.fromtimestamp((t0 + t1) / 2.0)).total_seconds()
            offs.append(o)
            lines.append("   样本%d: 墙钟=%s 管理芯=%s ⇒ 管理芯−墙钟=%+.2fs   双芯差=%s(仅诊断)"
                         % (i + 1, datetime.datetime.fromtimestamp(t0).strftime("%H:%M:%S.%f")[:-3],
                            m, o, ("%+.0fs" % (dg - dm).total_seconds()) if dg else "读不回"))
        if i != n - 1:
            time.sleep(gap)
    return offs, lines




def wall_offset_samples(ser, n=8, gap=2.0, wait=3.0, tag=""):
    """连读 n 次**管理芯**钟, 每次配一个本机墙钟 → 返回 `(偏移估计, 明细行)`。

    **为什么要换这把尺子**(2026-09-11 实探):
    ③a 原先量的是 `计量芯−管理芯` 的秒差, 而那个数**量不动 1 秒**:
      · `read_clock(chip="计量芯")` 读的是**管理芯手里的 SPI 时间对象**(约 1 Hz 更新), 不是计量芯当场
        ⇒ 系统性滞后;
      · 两端都是**整秒字段**, 差的量化误差 ∈ (−1, +1)s。
    实探里同一段"没扰动"的稳态中, 那个差在 0/1/2 之间跳 —— **噪声底(±1s)与信号(1s)同量级**, 判不出来。
    而 `管理芯−墙钟` 那一列极稳, 因为管理芯钟是我们**自己发的帧**读回来的, 不经镜像、不掺第二颗钟。

    **为什么取 max 而不是均值**: 管理芯钟是**整秒截断**(floor), 单次 `管理芯−墙钟` 的误差落在 `(−1, 0]`
    —— 是个**单边**偏置。取 max 就把这个单边误差从 1s 压到 `≤1/n`(n=8 ⇒ ≤0.125s), 于是 **1 秒的阶跃**
    分辨得开。均值**做不到**(单边偏置不随 n 收敛)。
    ⚠ 判据要的是"两段估计的**差**", 往返延迟带来的固定偏置在相减时自己抵消 —— 所以这里只求"同一把
      尺子前后一致", 不追求偏移本身是个绝对真值。
    ⚠ 本函数**只采样、不判断**, 且**不碰调试器** —— ③a 的窗口就是靠这一点成立的(见 `clock_hold_evidence`)。

    返回 `(估计值或 None, 明细行列表)`。顺带把 `计量芯−管理芯` 也打出来 —— 它当诊断看还行, **不当判据**。
    """
    offs, lines = _wall_series(ser, n=n, gap=gap, wait=wait)
    est = max(offs) if offs else None
    if tag:
        runlog.emit("text", "   -- %s 管理芯−墙钟采样(%d/%d 有效; 取 max 作估计) --" % (tag, len(offs), n), channel='A')
        for x in lines:
            runlog.emit("text", x, channel='A')
        if est is not None:
            runlog.emit("text", "   ⇒ %s 偏移估计 = %+.2fs(单次误差 ≤1s 且单边, 故取 max: n=%d ⇒ ≤%.2fs)"
                  % (tag, est, n, 1.0 / n), channel='A')
    return est, lines




def _align_chips(ser, why, settle=CLOCK_ALIGN_SETTLE, wait=3.0):
    """把**计量芯**钟拨到管理芯钟当前值 ⇒ 两芯对齐 ⇒ **停核造成的滞后从 0 起算**。返回是否做成。

    **为什么要它**(2026-09-11 第二次实跑抓出来的, 是 ③b/③d/③e 假命中的根因):
    注入**每一次都要停核**。停核期间管理芯的**时钟会停**(软件走时), 而计量芯照跑 ⇒ 每停一次,
    管理芯就落后计量芯约 0.3s。这个滞后**不会自己消掉**: 跟随把管理芯设成 `objtime` = **SPI 镜像**
    那一刻的计量芯时间, 而镜像本身就滞后 ~1s ⇒ 跟完仍有 ~1s 差, 恰好在 `> 1` 的边界内、不再纠正。

    于是**连停三次, 滞后就能攒到 1.5s 以上** —— 而 `Diff_Secs` 是**秒粒度**的整数比较, 1.5s 的滞后
    有一半时候算出 **2 > 1** ⇒ **固件按自己的规矩正常跟随**, `:1087` 被走到 ⇒ 我的 1.5s 观察窗
    把这次**自然跟随**记成了"注入那一次被跟随了"(假命中, 实跑 ③d/③e 就是这么红的)。
    这不是固件问题, 是**触发通道把被测的量本身推过了阈值**。

    对策: **每次执行前把两芯拨齐**(写计量芯 = 管理芯)。滞后于是每次都从 0 起算, 单次只攒 ~0.3s
    ⇒ 永远够不到 `> 1`, 自然跟随在窗口里**不可能**发生 —— 窗口里剩下的任何命中, 都只能来自
    我们注入的那一次执行。⚠ 对齐**只动计量芯**, 管理芯不受影响(差 ≈0 就不会触发跟随)⇒ 不会
    扰动 ③a 那把量 `管理芯−墙钟` 的尺子。
    ⚠ 读不回管理芯钟 ⇒ 当场说清楚并返回 False(**不静默**): 对齐没做上, 这一次的假命中风险照旧在。
    """
    m = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=wait))
    d = clock_dt(m)
    if d is None:
        why.append("   !! 对齐: 管理芯钟读不回 ⇒ 这一次**没对齐**, 停核滞后会照旧累积"
                   "(假命中风险仍在)")
        return False
    tgt = d.strftime("%Y-%m-%d %H:%M:%S")
    dar = app_ops.dar_value(app_clocks.set_clock(Meter.attach(ser), tgt, chip='计量芯', timeout=wait))
    v, note = ('PASS' if dar == 0 else 'FAIL'), f'DAR={dar} ({dar_reason(dar)})'
    why.append("   -- 对齐: **计量芯**钟 ← 管理芯钟 %s (%s / %s, DAR=%s)⇒ 停核滞后从 0 起算 --"
               % (tgt, v, note, dar))
    if settle:
        time.sleep(settle)
    return True




# ---- ③a 的**不停核窗口**参数(纯数据) ----













def _chip_diff(ser, wait=3.0):
    """读一次双芯差 `(计量芯 − 管理芯)` 秒数, 读不回给 None。**只作诊断**。

    ⚠ **不当判据**: `read_clock(chip="计量芯")` 读的是管理芯手里的 SPI 镜像(约 1 Hz 更新),
      系统性滞后约 1s ⇒ 这个数**偏负**、且量化 ±1s。判据用它就是把噪声当信号。
    """
    m = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=wait, quiet=True))
    g = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='计量芯', timeout=wait, quiet=True))
    dm, dg = clock_dt(m), clock_dt(g)
    return (dg - dm).total_seconds() if (dm is not None and dg is not None) else None




def _fs(x):
    return ("%+.2fs" % x) if x is not None else "未知"




def clock_hold_evidence(ser, release=None, crit="③a", samples=HOLD_SAMPLES, gap=HOLD_GAP,
                        wait=3.0, settle=HOLD_SETTLE, align_settle=CLOCK_ALIGN_SETTLE,
                        tag="", shift=None, tries=3, thresh=HOLD_THRESH, confirm=HOLD_CONFIRM):
    """③a 的**不停核**量法 —— 在"窗口内一次都不停核"的前提下, 看管理芯本地钟有没有被拉走。

    **为什么要换掉旧量法**(2026-09-11 定案; 2-1 连卡五跑的根因就在这儿):
      旧量法在 ③ 的注入动作**前后**各采一段 `管理芯−墙钟`, 拿两段的差判"有没有阶跃"。可 ③ 的动作
      **每一次都要停核**(注入只在停住态成立), 而管理芯钟是**软件走时** —— 停核期间它不走, 于是
      **观察手段本身把被测的量动掉了**: 实测单次停核 0.24~4.8s, 比 1s 的判据还大, 而且抖。
      拿"同样次数空停"的对照段去扣也救不了 —— 对照段量到的只是**它自己那几次**的账, 两段账差一倍。
      ⇒ 卡住的**不是这条判据证不了**, 是**旧量法把停核放进了窗口**。

    **新量法**: 窗口里一次也不停核, 也不用 J-Link —— 只走串口读管理芯钟(CPU 一直在跑)。
      ① **摆状态**: `_align_chips`(只动计量芯)把两芯拨齐; `shift=k` 时再把计量芯拨到管理芯的
         **另一侧**(写 `管理芯 + k s`);
      ② 等 `settle` 秒 —— 系统**自稳**: 差若 > 1 固件会跟随, 而跟随把管理芯设成**滞后 SPI 镜像
         ~1s** 的那个值 ⇒ 落回 |差| ≤ 1;
      ③ **先证明它稳了再计分**: 采 `confirm` 点, 全读到才算稳, 否则再等一轮(最多 `tries` 轮)——
         这是**前提的确认**, 不是判据本身; 摆不到稳态就记「没做成」, **绝不当 PASS**;
      ④ **计分窗口**: 连采 `samples` 点(`_wall_series`), 全程**无任何调试器动作**;
      ⑤ **判**: 窗口**前 1/3 点的 max** 与**后 1/3 点的 max** 之差 = 阶跃。跟随一定伴随阶跃
         (管理芯被拉到 `objtime` 那一刻); 不跟随则两段同相位、差 ≈ 0。
         ⚠ 取 **abs**: 反向跟随是**倒退**(阶跃为负), 单边阈值会把误动读成"没动"。
         ⚠ 取 **max 不取均值**: 管理芯钟是整秒截断, 单点误差**单边**落在 (−1, 0], 均值不收敛;
           max 把它压到 ≤1/n(n=12 ⇒ ≤0.083s), 阈值 0.5s 留 6 倍裕度。

    `shift`: `None` ⇒ 自然稳态那一侧; 整数 ⇒ 把计量芯拨到管理芯**另一侧**。**两侧都要测**: 判据是
      `|差| ≤ 1`, 而跟随的方向两侧相反(管理芯被拉向前 / 向后)——只测一侧看不出"只认一侧"的实现。

    `release`: 可选回调, **进窗口前**调一次(脚本传 `GD.ensure_running`)—— 把上一段注入留下的停住态
      放掉。库不认调试会话, 所以这根线由调用方给; 没给就不调(纯串口观测本来也不需要)。

    返回 `(recs, lines)`。**证得成报 True/False, 前提摆不出来报 None(没做成)** —— 三态如实。
    """
    lines, recl = [], []
    name = "③a 偏差 ≤1s 时管理芯**本地钟**未被拉走(不停核窗口%s)" % (
        "·自然稳态" if shift is None else "·把计量芯拨到另一侧")

    def _fail(msg):
        recl.append(rec(name, None, "【没做成】%s" % msg, crit=crit))
        return recl, lines

    if release is not None:
        try:
            release()
        except Exception as exc:
            lines.append("   !! release 回调抛了 %r ⇒ 本窗口可能停在停核态(读数会整段失踪)" % (exc,))

    # ---- ① 摆状态 ----
    _align_chips(ser, lines, settle=align_settle, wait=wait)
    if shift is not None:
        m0 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=wait, quiet=True))
        d0 = clock_dt(m0)
        if d0 is None:
            return _fail("窗口前读不回管理芯钟(%r) ⇒ 摆不出状态" % m0)
        tgt = (d0 + datetime.timedelta(seconds=shift)).strftime("%Y-%m-%d %H:%M:%S")
        dar = app_ops.dar_value(app_clocks.set_clock(Meter.attach(ser), tgt, chip='计量芯', timeout=wait))
        v, note = ('PASS' if dar == 0 else 'FAIL'), f'DAR={dar} ({dar_reason(dar)})'
        lines.append("   -- %s: 把计量芯拨到 %s(管理芯 %s 的另一侧) ⇒ %s / %s (DAR=%s) --"
                     % (name, tgt, m0, v, note, dar))

    # ---- ② + ③ 等自稳, 并**先证明它稳了** ----
    ready = False
    for k in range(tries):
        time.sleep(settle)
        offs_c, ls_c = _wall_series(ser, n=confirm, gap=gap, wait=wait)
        lines.append("   -- %s 第 %d/%d 次确认稳态(%d 点全读到才算稳) 双芯差(诊断)=%s --"
                     % (name, k + 1, tries, confirm, _fs(_chip_diff(ser, wait=wait))))
        lines += ls_c
        if offs_c:
            ready = True
            break
    if not ready:
        return _fail("%d 轮都没读到管理芯钟 ⇒ 摆不出稳态" % tries)

    # ---- ④ 计分窗口(全程不停核) ----
    offs, ls = _wall_series(ser, n=samples, gap=gap, wait=wait)
    lines.append("   -- %s 计分窗口(%d 点, **全程不停核**) --" % (name, samples))
    lines += ls
    if len(offs) < 2 * max(confirm, 1):
        return _fail("计分窗口只读到 %d 点(要 ≥%d) ⇒ 分不了前后两段" % (len(offs), 2 * confirm))
    k3 = max(confirm, len(offs) // 3)
    early, late = max(offs[:k3]), max(offs[-k3:])
    step = late - early
    ok = abs(step) < thresh
    recl.append(rec(name, ok,
                    "计分窗口 %d 点(**全程不停核**); 前 %d 点 max = %s, 后 %d 点 max = %s ⇒ "
                    "阶跃 = %s(阈值 %.1fs); 双芯差(诊断)=%s。跟随一定伴随阶跃 —— 管理芯被拉到 "
                    "`objtime` 那一刻; 不跟随则两段同相位、差 ≈ 0。⚠ 窗口内**没有任何停核** ⇒ "
                    "旧量法那个『观察手段把被测的量动掉』的坑在这里不存在"
                    % (len(offs), k3, _fs(early), k3, _fs(late), _fs(step), thresh,
                       _fs(_chip_diff(ser, wait=wait))),
                    crit=crit,
                    falsify="固件在 |差| ≤ 1s 时就跟随 ⇒ 管理芯被拉到 objtime ⇒ 阶跃 ≈ ±1s"))
    return recl, lines




def resolve_decide(sess):
    """把 `INJECT_DECIDE`(函数名 + 被调名)解析成**判定断点** —— 没有会话就给 `None`。

    为什么这一步在**脚本**里(而解析器在库里的 swdbg): 会话在脚本手里, 而本层(L2 语义层)不许
    import swdbg —— 那是与 `meterlib` **平行**的独立包, 一行都不该被拽进来(见 CLAUDE.md「swdbg」)。
    于是本函数只是个**名字口径的单点**: 脚本写 `decide = CB.resolve_decide(g)`, 换表/换固件改
    `INJECT_DECIDE` 一处即可; 地址仍由 `.out` 反汇编推出并打进证据, 脚本里**不出现任何 `0x…`**。
    """
    if sess is None:
        return None
    d = sess.decision_anchor(*INJECT_DECIDE)
    # ⚠ 反汇编**要停住态**(`_disasm` 的 ⚠: 核跑着发 `-data-disassemble` 会挂死), 于是这一步
    #   返回时核是**停着的** —— 而调用方紧接着就要发串口帧(读钟/写钟), 停着的核**一条都不应答**,
    #   现象与"串口坏了"一模一样(CLAUDE.md 调试链纪律 5)。在本函数里放行, 别指望每个调用点记得。
    sess.ensure_running()
    return d




def inject_allow_names():
    """本子项要注入的表达式名字 —— 会话构造时喂 `inject_allow=`(库**不替脚本开会话**)。

    四个边界点(delta = 2/1/0/−1)写的都是同一批名字(`objtime[0..5]`)—— **白名单按名字点名,
    不按值**: 换一个 delta 只是换写进去的表达式, 名单一个都不用改。
    """
    return tuple(e for e, _v in inject_assigns(1))




def wait_second_at_least(ser, lo=3, wait=3.0, tries=8):
    """等表钟的**秒** ≥ `lo` 再返回; 返回读到的钟串(读不回/等不到 → None)。

    为什么非有不可(③e 的负方向那一次): 注入表达式 `objtime[0] = g_MeterTime[0] + (-1)` 在
    **秒 = 0** 时会绕成 255(`unsigned char`) —— 造出来的不是"差 1 秒"而是"差 255 秒", 固件**该跟随**
    ⇒ ③e 会把它读成"反方向也跟随", **冤枉固件**。这是**触发通道自身的坑**, 不是固件属性, 所以在这里
    把它堵掉, 而不是事后在判据里加解释。
    秒是 1 Hz 走的, 等一两秒必然跨过去; `tries` 次还不行就认输返回 None(调用方记"没做成")。
    """
    for _ in range(tries):
        s = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=wait, quiet=True))
        d = clock_dt(s)
        if d is not None and d.second >= lo:
            return s
        time.sleep(1.0)
    return None




def clock_sync_evidence(ser, hit_bp=None, inject_bp=None, bp=None, decide=None,
                       release=None,
                        wb_waived=False, big=CLOCK_BIG, small=CLOCK_SMALL,
                        settle=CLOCK_SETTLE, wait=3.0, samples=8, wall_gap=2.0,
                        align_settle=CLOCK_ALIGN_SETTLE):
    """2-1 判据②③④ 的证据(库内单点, 脚本不留): 拨偏计量芯钟 **>1s 看跟随 / ≤1s 看误不误动**。

    **② 走帧、③ 走注入 —— 两条触发通道**(与「观察观测」正交的那根轴, 见 CLAUDE.md「两种观测」):
      · ② 的偏差**只能从计量芯侧制造**: `698 Set 40000200` → **计量芯**(它的写入口 DAR=0), 管理芯靠
        SPI 自动跟随(管理芯的 40000200 写已被注释禁用, AF=0x05 回 DAR=0xFF —— `set_meter_clock_set`
        的 docstring 有实测)。这与 2-1 规格「判不过/待核」那条"无双向写佐证"一致。
      · ③ 的偏差**造不出精确值**(同一条写路径落地要等 SPI 送达, 1~3s 抖动, 与 1s 判据同量级 —— 两次
        实跑一次命中一次没命中), 故改用**注入**: 在 `TaskTime.c:1085` 停住直接改写 `objtime`,
        四个边界点见 `INJECT_SHOTS_STEADY`/`INJECT_SHOTS_SHIFT`。

    返回 `(recs, why, scope)` —— 与 3-1/3-2 同形: **`scope is None` 表示半途中止**(不靠文案嗅探)。

    两种观测的分工(库不 import swdbg, 会话由脚本持有, 这里只收回调 —— 见 `direct_trigger`):
      · `hit_bp(bp, fn, *a, **kw)`      = `partial(GD.fire_hit, g)`      —— **帧**触发 + **期望命中**(②b);
      · `inject_bp(at, assigns, **kw)`  = `partial(GD.inject_decide, g)` —— ③ 的四个边界点**共用**这一个
        (期望哪一支由 `follow=` 给, 见 `_inject_shot`); `decide` = `CB.resolve_decide(g)` 的产物。
    ⚠ `hit_bp` 给 `None` 时写钟仍会发出去(直呼 `set_meter_clock_set`)——**降级只能降白盒**;
      而 `inject_bp` 给 `None` 时那几次**没有可降级的替身**(注入本身就是白盒那一半), 记"没做成"。
    ⚠ `hit_bp` **没会话时照样返回 None 且触发照发**(`fire_hit` 就是这么设计的), 所以脚本可以直接传
      `partial(GD.fire_hit, g)` 而 g 就是 None —— **不要**在脚本里写 `if g:`。
    ⚠ 注入要 `inject_allow=` 点名(会话构造时给, 见 `inject_allow_names()`), 开会话是**脚本**的事。
    """
    recs, why = [], []
    bp = bp or {}
    follow_at = bp.get("follow")
    wb = bool(follow_at and bp.get("vars") is not None)
    if not wb and not wb_waived:
        runlog.emit("text", "   !! 本次无调试会话 → 断点观测(白盒)整体**未做**; 本次范围 = 仅黑盒"
              "(②b/③b 的内部指令路径未取证 —— 见 direct_trigger 与 CLAUDE.md『两种观测』)", channel='A')
    elif not wb:
        runlog.emit("text", "   -- 本次**用户指定**只做黑盒(串口观测) ⇒ 断点观测(白盒)按指定不做", channel='A')

    # ---- 基线: 双芯钟各读一次(偏差起点) ----
    m0 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=wait))
    g0 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='计量芯', timeout=wait))
    dm0, dg0 = clock_dt(m0), clock_dt(g0)
    why.append("基线双芯钟: 管理芯=%s 计量芯=%s" % (m0, g0))
    if dm0 is None or dg0 is None:
        return [], why + ["双芯钟读不出 ⇒ 偏差起点无从定位, 不写不动, 半途中止"], None
    why.append("基线双芯差 = %+.0fs(计量芯 − 管理芯)" % (dg0 - dm0).total_seconds())

    # ================= 判据②: 偏差 > 1s ⇒ 应跟随(**两个方向都测**) =================
    # ⚠ 为什么补负方向(2026-09-11): 规格写的是"偏差 > 1s 才跟随", **没写方向**; `Diff_Secs` 的
    #   docstring 声称返回绝对差 —— 但**声称不是证据**。只测正向时, 下面两类实现都分辨不出来:
    #     · `Diff_Secs` 其实是有符号、比较却当无符号用 ⇒ 差 −90 绕成巨大正数 ⇒ 照样跟随(看着"对");
    #     · 哪天改成"只认正向偏差" ⇒ **+90 那一次照旧绿**。
    #   ③e 只在小尺度(−1s)上验了对称; 这里补**大偏差的负方向**: 管理芯钟必须**倒退** 90s 才跟得上。
    #   顺带一个好处: 正反两次抵掉 ⇒ ② 跑完两芯钟**净变 ≈ 0**(不是"停在 +90s 等收尾")。
    for _dir, _sgn in (("正", 1), ("反", -1)):
        m_pre = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=wait))
        d_pre = clock_dt(m_pre)
        if d_pre is None:
            why.append("【②%s】拨偏前管理芯钟读不回 ⇒ 这一次不做" % _dir)
            recs.append(rec("②a 拨偏%+ds(%s向)后管理芯钟跟上了" % (big * _sgn, _dir), None,
                            "拨偏前管理芯钟读不回 ⇒ 这一次没做成", crit="②a",
                            falsify="管理芯不跟随 ⇒ 钟纹丝不动/只走了 %.0f 秒(位移仍 ≈ 0)" % settle))
            continue
        tgt = clock_add(m_pre, big * _sgn)
        why.append("【②%s】把**计量芯**钟拨到 管理芯钟 %+ds → %s" % (_dir, big * _sgn, tgt))
        if hit_bp is not None:
            # 这一次**既是 ② 的写、又是 ②b 的取证** —— 下 :1087 断点 → 发 Set → 等命中。
            r = hit_bp(follow_at, lambda target: app_ops.dar_value(app_clocks.set_clock(Meter.attach(ser), target, chip='计量芯', timeout=wait)), tgt,
                       vars=("objtime",),
                       label="断[B] %s 跟随支 Set_MeterTime(objtime)[%s向]" % (breakpoint.text(follow_at), _dir),
                       crit="②b",
                       falsify="固件不跟随(阈值写成 >30s 之类、或只认正向)或跟随支被注释掉 ⇒ :1087 永不命中")
            if r is not None:
                recs.append(r)
                why.append("   断点观测: 停在 :1087 ⇒ objtime=%s" % (r.get("vars") or {}).get("objtime"))
        else:
            dar = app_ops.dar_value(app_clocks.set_clock(Meter.attach(ser), tgt, chip='计量芯', timeout=wait))
            v, note = ('PASS' if dar == 0 else 'FAIL'), f'DAR={dar} ({dar_reason(dar)})'
            why.append("   写计量芯钟(无会话, 直呼): %s / %s (DAR=%s)" % (v, note, dar))
        time.sleep(settle)
        m1 = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=wait))
        dm1 = clock_dt(m1)
        d_tgt = clock_dt(tgt)
        gap = (dm1 - d_tgt).total_seconds() if (dm1 and d_tgt) else None     # 落点相对目标
        moved = (dm1 - d_pre).total_seconds() if dm1 else None               # 位移(仅打印)
        why.append("   等 %.0fs 后: 管理芯=%s ⇒ 落点相对目标 %s(位移 %s)"
                   % (settle, m1,
                      ("%+.0fs" % gap) if gap is not None else "读不回",
                      ("%+.0fs" % moved) if moved is not None else "读不回"))
        # ⚠ **判落点, 不判位移**(2026-09-11 实跑改正, 反向那一次就是这么被冤枉的): 跟随之后管理芯
        #   是**从落点继续自然走时**的, 所以"相对拨偏前的位移"里**混着 `settle` 那几秒**:
        #     正向那一次位移 = +big + settle(偏大, 看着更"对");  反向那一次 = −big + settle(偏小)。
        #   同一条固件行为, 两个方向算出两个数 —— 而 `位移×方向 ≥ big−2` 只对正向成立。
        #   实测: 反向把计量芯拨到 11:48:54, 管理芯老老实实跟到 **11:49:01**(落点 +7s), 却被
        #   "位移 −83s < −88s" 判 FAIL —— **罚的是 settle, 不是固件**。
        #   落点判据与方向无关: 跟随 ⇒ 管理芯跳到目标、之后只往**后**走 ⇒ `0 ≤ gap ≤ big/2`;
        #   不跟随 ⇒ 钟停在原处、只走了 settle ⇒ `gap ≈ settle − big×方向`(正向 ≈ −big, 反向 ≈ +big)。
        #   `-2` 是给**秒粒度**留的余量(目标串与读回的钟都截到秒)。
        ok_big = (gap is not None) and (-2.0 <= gap <= big * 0.5)
        recs.append(rec("②a 拨偏%+ds(%s向)后管理芯钟跟上了" % (big * _sgn, _dir),
                        ok_big if gap is not None else None,
                        "把**计量芯**钟拨到 %s(拨偏前管理芯 %s); 等 %.0fs 后管理芯=%s ⇒ 落点 %s"
                        % (tgt, m_pre, settle, m1,
                           ("%+.0fs" % gap) if gap is not None else "读不回"),
                        crit="②a" if gap is not None else None,
                        falsify="管理芯不跟随 ⇒ 钟**停在原处**、只走完 settle %ds ⇒ 落点 ≈ %+.0fs, "
                                "远在 [−2, +%ds] 之外(跟随则会落到目标上、再自然往前走几秒)"
                                % (int(settle), settle - big * _sgn, int(big * 0.5))))

    # ================= 判据④: 改后时标正常(跟随后落瞬时冻结, 两次覆盖判据接受的两支) =================
    # 两次各自**重新写一次钟**并把 want 的**秒位钉死**(`CLOCK_STAMP_SECS`), 而不是复用 ② 的 `tgt_big`:
    #   `tgt_big` 的秒位是"当时读到多少就是多少", 记录落在哪一支全看运气 —— 首轮恰好落在 "+1 分" 支,
    #   但换个时刻(比如 m0 的秒是 10)同一句就会落在"当分钟"支。**要证"两支都成立"就不能靠运气**。
    # `want` 一律取 `floor(当前分钟) + 2min + 秒位` ⇒ 与写钟前的钟**至少差 60s**(必然跨分钟, 有分辨力)。
    why.append("【④】两次: want 秒位 %s(判据接受『当分钟』与『自然跨下一分钟』两支, 各走一支)"
               % "/".join("%s=%d" % (tag, sec) for sec, tag in CLOCK_STAMP_SECS))
    for sec, tag in CLOCK_STAMP_SECS:
        m_pre = app_ops.decoded(app_clocks.read_clock(Meter.attach(ser), chip='管理芯', timeout=wait))
        d_pre = clock_dt(m_pre)
        if d_pre is None:
            why.append("【%s】写钟前读不回(管理芯=%r) ⇒ 这一次不做" % (tag, m_pre))
            recs.append(rec(("④%s 新记录时标落在新钟那一分钟" % ((" " + tag) if tag else "")), None,
                            "写钟前读不回 ⇒ 这一次没做成", crit="④",
                            falsify="RTC 写没生效 ⇒ 新记录时标落在**改前那一分钟**"))
            continue
        tgt4 = d_pre.replace(second=0, microsecond=0) + datetime.timedelta(minutes=2, seconds=sec)
        tgt4s = tgt4.strftime("%Y-%m-%d %H:%M:%S")
        dar = app_ops.dar_value(app_clocks.set_clock(Meter.attach(ser), tgt4s, chip='计量芯', timeout=wait))
        v, note = ('PASS' if dar == 0 else 'FAIL'), f'DAR={dar} ({dar_reason(dar)})'
        why.append("【%s】写**计量芯**钟 ← %s(改前 %s): %s / %s (DAR=%s)"
                   % (tag, tgt4s, m_pre, v, note, dar))
        time.sleep(settle)                       # 等 SPI 送达、管理芯跟随(探针实测 ≤3s)
        r4, l4 = clock_stamp_evidence(ser, tgt4s, since=m_pre, tag=tag, wait=wait)
        recs += r4
        why += ["【%s】%s" % (tag, x) for x in l4]

    # ================= 判据③: 偏差 ≤1s ⇒ 不应误动 =================
    # **触发通道 = 注入**(2026-09-11 定, 实现 `swdbg.inject_miss`)。早先靠"写计量芯钟造一个 ≤1s 的
    #   偏差", 那条路**不可用**(2026-09-11 实测): 698 往返只有
    #   0.69s, 可计量芯的新时间要等 SPI 时间对象下一次送达(~1 Hz)管理芯才**看得见** —— 这段 1~3s
    #   抖动与 1s 的判据**同量级**。两次实跑因此一次 `:1087` 命中一次没命中(命中的那次管理芯钟还
    #   **后退了 2.56s**, 说明落地偏差远超 +1 的意图) —— 测的是 SPI 时序抽签, 不是固件。
    #   现改为在 `TaskTime.c:1085`(判据那句)停住, 把 `objtime` 直接写成 `g_MeterTime ± 1s`:
    #   精确到字节、不经过任何传输, 也不碰表钟(净变更小)。
    # ⚠ **每次执行前仍要对齐两芯**(`_align_chips`)—— ⚠ 旧注释在这里写过"② 的跟随已经把两芯拉齐,
    #   不再需要对齐", **那句是错的**(2026-09-11 第二次实跑当场推翻): 跟随只把管理芯拉到 `objtime`
    #   = **滞后 ~1s 的 SPI 镜像**, 跟完仍差 ~1s, 恰在阈值内不再纠正; 此后**每一次的停核**又在这
    #   个差上再加 ~0.3s ⇒ 连停三次就把自然跟随推进观察窗里(③d/③e 假命中的根因)。
    why.append("   -- ③ 的注入动作每一次都要**停核**, 故它的前后**量不了**本地钟的阶跃"
               "(观察手段把被测的量动掉了); ③a 因此改成**窗口内不停核**的独立量法 --")
    if inject_bp is None:
        why.append("   !! 注入回调是 None ⇒ ③ 的四次全部没做成(注入没有可降级的黑盒替身)")
    elif decide is None:
        why.append("   !! 注入回调有了、但判定断点没解析出来(`CB.resolve_decide(g)`)"
                   " ⇒ ③ 的四次没做成(不知道停在哪条指令上读判定)")
    # 四个边界点**一次一条记录**(形状与 `fire_hit`/`wait_hit` 同族)。每次自带:
    #   · `at_vars` = **注入之前**那一刻的对照量 —— 首轮实跑里计量芯本来就快 ~1s, 于是
    #     `objtime[0]` 原本就是 `g_MeterTime[0]+1`, **注入恰好写在原值上**; 不把原状态留在记录里,
    #     "注入生效"与"注入是个空操作"在账本里分不出来(`injects` 逐条带原值, `at_vals` 带两串字节)。
    #   · `inject_allow_names()` 已经把这批名字点进白名单(开会话时给的), 换 delta 不用改名单。
    # ⚠ **每次执行前先把两芯拨齐** —— 这是 2026-09-11 第二次实跑抓出来的假命中根因(③d/③e 红,
    #   而固件是对的): 注入**每次都停核**, 管理芯钟是**软件走时**(停核期间不走)而计量芯照跑 ⇒
    #   每停一次管理芯就落后约 0.3s, 而跟随只能把它拉到 `objtime` = **滞后 ~1s 的 SPI 镜像** ⇒
    #   滞后**不归零**、**连停三次攒过 1s**。`Diff_Secs` 是秒粒度的整数比较, 1.5s 的滞后有一半
    #   时候算出 `2 > 1` ⇒ **固件按自己的规矩正常跟随**, `:1087` 被走到 ⇒ 我的 1.5s 观察窗把这次
    #   **自然跟随**记成了"注入那一次被跟随了"。**这不是固件的问题, 是触发通道把被测的量推过了阈值。**
    #   对齐(写计量芯 = 管理芯)让滞后每次都从 0 起算 ⇒ 单次只攒 ~0.3s, 永远够不到 `> 1` ⇒
    #   窗口里剩下的任何命中**只可能**来自我们注入的那一次执行。详见 `_align_chips`。
    #   ⚠ 只在对齐**有意义**时才做(有注入会话 = 真会停核); 没会话时不做也**照说**一句, 不静默。
    if inject_bp is not None:
        steady_recs = []
        for shot in INJECT_SHOTS_STEADY:
            _align_chips(ser, why, settle=align_settle, wait=wait)
            steady_recs.append(_inject_shot(ser, shot, inject_bp, why, decide=decide))
    else:
        why.append("   !! 注入会话缺席 ⇒ 这三次没停核, 也**没对齐**(滞后无从谈起)")
        steady_recs = [_inject_shot(ser, shot, inject_bp, why, decide=decide)
                       for shot in INJECT_SHOTS_STEADY]
    recs += steady_recs
    # ================= 判据③a: 偏差 ≤1s ⇒ 本地钟未被拉走(**不停核**窗口) =================
    # ⚠ 位置是承重的: 它必须排在三次**之后**(那三次每次都停核 —— 停核期间管理芯钟不走, 落在窗口里
    #   就是"观察手段把被测的量动掉"), 又要排在 ④c **之前**(那一次期望跟随, 一定会把管理芯钟前推)。
    # ⚠ 两个窗口各走一侧: 自然稳态(对齐后系统自落在 |差| ≤ 1)/ 把计量芯拨到管理芯另一侧。跟随的
    #   方向两侧相反(管理芯被拉向前 / 向后), 只测一侧看不出"只认一侧"的实现。
    for _sh, _tag in ((None, "自然稳态"), (2, "计量芯拨到另一侧")):
        _rh, _lh = clock_hold_evidence(ser, release=release, crit="③a", samples=samples,
                                       gap=wall_gap, wait=wait, settle=settle,
                                       align_settle=align_settle, tag=_tag, shift=_sh)
        recs += _rh
        why += _lh
    # ---- ④c: 期望**跟随**的那一次。排在三次之后: 它一定会把管理芯钟前推, 不能落在 ③a 的窗口里 ----
    for shot in INJECT_SHOTS_SHIFT:
        recs.append(_inject_shot(ser, shot, inject_bp, why, decide=decide))
    why.append("   ⚠ ③a 用的是**不停核窗口**(窗口里一次都不碰调试器) —— 旧量法把停核的账"
               "(0.24~4.8s/次, 比 1s 的判据还大)算进了被测的量里, 那是**量法的毛病**, 不是"
               "台面的: 管理芯钟是软件走时, 停核它就停走")
    why.append("   ⚠ ③ 的承重墙是 ③b/③c/③d/③e —— 注入把差钉在 +2/+1/0/−1, 再**停在判定指令上"
               "就地读**: 单步落点落到 `fallthru`(= `Set_MeterTime` 的第一个字节)⇔ 跟随支被执行;"
               " 落到 `target` ⇔ 没被执行。**判的是那条指令自己**, 没有窗口、没有『这一停归谁』")
    return recs, why, True




def _inject_shot(ser, shot, cb, why, decide=None):
    """③ 的一个边界点 = 一次。期望跟随与否由 `shot["expect"]` 给出(`inject_decide(..., follow=…)`)。

    为什么四个边界点现在**共用同一个回调**(`GD.inject_decide`): 旧口径下"期望命中"与"否定期望"
    是两个函数(`inject_hit`/`inject_miss`), 因为它们各自要拿 `stop_latency` 与窗口比 —— 而**那把
    尺子已经整条换掉了**(见 `INJECT_DECIDE`)。新尺子是"停在判定指令上就地读", 期望哪一支只是
    `follow=True/False` 一个参数 ⇒ 分成两个函数已无意义, 分成两条口径(=两处口径可能分叉)更危险。
    """
    delta, crit = shot["delta"], shot["crit"]
    want_follow = shot["expect"] == "hit"
    name = "③%s 差 %+ds ⇒ 判定指令就地读判定: %s" % (
        crit[-1], delta, "该跟随(差 > 1)" if want_follow else "不该跟随(差 ≤ 1)")
    falsify = ("固件把阈值写成 >%d ⇒ 差 %+ds 时判定不跟随 ⇒ 这一次**落点跑到跳走那一支**"
               % (abs(delta), delta)
               if want_follow else
               "固件把阈值写成 ≥%d 或无条件跟随 ⇒ 差 %+ds 时判定照样跟随 ⇒ 这一次**落点落在"
               "被保护那一支**" % (max(abs(delta), 2), delta))
    if cb is None or decide is None:
        runlog.emit("text", "   !! %s —— 没有注入回调/没解析出判定断点 ⇒ 这一次不做(注入没有可降级的黑盒替身)" % name, channel='A')
        return rec(name, None, "没有调试会话(或判定断点没解析出)⇒ 注入观测这一次没做成",
                   crit=crit, falsify=falsify)
    # ⚠ `delta < 0` 必须等**秒足够大**再执行: `g_MeterTime[0] + (-1)` 在秒 = 0 处会绕成 255
    #   (`unsigned char`)⇒ 造出来的是"差 255 秒"而不是"差 1 秒", 固件**该**跟随 ⇒ 会**冤枉固件**。
    if delta < 0:
        s = wait_second_at_least(ser, lo=3)
        if s is None:
            return rec(name, None, "等不到秒 ≥3(避免 -1 绕成 255)⇒ 这一次没做成",
                       crit=crit, falsify=falsify)
        why.append("   ③%s(差 %+ds): 先等秒 ≥3(读到 %s), 免得 -1 绕成 255" % (crit[-1], delta, s))
    r = cb(INJECT_AT, inject_assigns(delta), decide=decide, follow=want_follow,
           at_vars=("objtime", "g_MeterTime"), crit=crit, falsify=falsify,
           timeout=INJECT_TIMEOUT,
           label="注入 %s objtime←g_MeterTime%+ds → 停在判定指令看落点"
                 % (breakpoint.text(INJECT_AT), delta))
    if r is None:
        return rec(name, None, "没有调试会话 ⇒ 没做成", crit=crit, falsify=falsify)
    if r.get("injects"):
        why.append("   ③%s(差 %+ds)注入账: %s" % (crit[-1], delta, "; ".join(r["injects"])))
        why.append("      注入前那一停读到: objtime=%s  g_MeterTime=%s"
                   % ((r.get("at_vals") or {}).get("objtime"),
                      (r.get("at_vals") or {}).get("g_MeterTime")))
    # 判定的原始读数**无条件打出来** —— 它是这条判据的地基, 事后复核要能自己看:
    # 判定指令落在哪、前一句比的是什么、寄存器读出多少、单步落点归哪一支。打出来, 结论就不是我拍的。
    _d = r.get("decide") or {}
    if r.get("injects"):
        why.append("      判定就地读: %s @%s(前一句 %r)  r0=%s  单步落点=%s(fallthru=%s / target=%s)"
                   % (_d.get("loc"), ("0x%08X" % _d["addr"]) if _d.get("addr") else "?",
                      _d.get("prev"),
                      ("0x%X" % r["regs"]["r0"]) if (r.get("regs") or {}).get("r0") is not None else "?",
                      ("0x%08X" % r["step_pc"]) if r.get("step_pc") is not None else "**没走成**",
                      ("0x%08X" % _d["fallthru"]) if _d.get("fallthru") else "?",
                      ("0x%08X" % _d["target"]) if _d.get("target") else "?"))
    return r





def clock_stamp_evidence(ser, want_ts, since=None, pre=None, tag="跟随改钟后", crit="④",
                         falsify=None, settle=6.0, wait=3.0):
    """判据④「改后时标正常」的证据: 跟随后**新落一条瞬时冻结**, 其记录时标落在**新钟那一分钟**。

    为什么这么证(而不是读 `Set_MeterTime` 自己): `Set_MeterTime`(TaskTime.c:351)只做
    `Copy_Data` + `Set_RTCTime`, **不产生任何记录** —— "改完钟, 时标还正常吗"在它身上看不出来。
    改看**下一条落库记录的时间戳**: 它由同一颗 RTC 打戳, 时标没生效/打戳跑偏都会在这里显形。
    这条**不是** ②a 的复述: ②a 只证"钟被改了", ④ 证"改完之后拿这颗钟给记录打戳还是对的"。

    用**瞬时冻结**而不是分钟冻结: 本表分钟冻结实测是 **15 分钟**粒度(`read_freeze_row(subclass=2)`
    读到 10:15:00/10:00:00/09:45:00), "等它落一条"要十几分钟; 触发型的瞬时冻结当场就落
    (`698.action.freeze.immed` 广播动作 → OAD 50000200 回读)。

    ⚠ **比到分钟为止, 不是秒**(2026-09-11 首跑踩到): 瞬时冻结记录的时标是**分钟粒度** —— 实测
    10:33:47 触发, 落库写成 `10:33:00`(秒被清零)。按 ±3s 比秒会把它误判成 FAIL。
    ⚠ **而"落在哪一分钟"必须容得下自然跨分钟**(2026-09-11 第二跑踩到): 从"写钟"到"记录落库"
      中间隔着 settle 秒的**真实时间**, 表钟自己会往前走。写下去那一刻若离分钟边界不足 settle 秒
      (实测 `want=11:12:58`, 8 秒后表钟已跨进 11:13), 记录就落在**下一分钟** —— 那是**固件正常**
      (它拿自己那一刻的钟打戳, 打的对). 判"必须同一分钟"会把这条正常行为记成 FAIL(那一次就是这么红的)。
      ⇒ 判的是 `记录那一分钟 − want 那一分钟 ∈ {0, +1 分}`: 同一分钟或**自然跨过一分钟**;
        落在 want **之前**的那些分钟一律不算 —— 那正是本判据要抓的(写没生效 ⇒ 仍拿旧钟打戳)。
      · `want_ts` = 拨到的新钟(即**改后**的钟);
      · `since`   = **改之前**的钟 —— 用来守"这次比较有没有分辨力": 若改前改后**同一分钟**,
        那"记录落在新钟那一分钟"是改不改钟都成立的 (**假通过**), 此时记 `ok=None`(没造成可分辨状态)
        而不是记满足。所以 `CLOCK_BIG` 取 90s 让它必然跨分钟。
    `pre` 可传入**触发之前**读到的 最新一条(更严: 强制要求序号变化); 不给则本函数当场读一条。
    返回 `(recs, lines)`。
    """
    falsify = falsify or ("RTC 写没生效 / 记录打戳用的是旧钟 ⇒ 新记录时标仍落在**改前那一分钟**"
                          "(或读不到新记录)")
    recs, lines = [], []
    if pre is None:
        pre = read_freeze_row(ser, subclass=0x00, pos=1, wait=wait)
    lines.append("④基线 瞬时冻结最新一条: %s" % pre.get("reason"))
    r = send_frame_id(ser, "698.action.freeze.immed", wait=wait)
    lines.append("④触发广播瞬时冻结: %s / %s" % (r["verdict"], r["reason"]))
    time.sleep(settle)
    post = read_freeze_row(ser, subclass=0x00, pos=1, wait=wait)
    lines.append("④改后 瞬时冻结最新一条: %s" % post.get("reason"))
    dpost, dwant, dsince = clock_dt(post.get("ts")), clock_dt(want_ts), clock_dt(since)
    same_min = lambda a, b: bool(a and b and a.strftime("%Y-%m-%d %H:%M") == b.strftime("%Y-%m-%d %H:%M"))
    seq_ok = (post.get("seq") is not None and pre.get("seq") is not None
              and str(post["seq"]) != str(pre["seq"]))
    if dpost is None or dwant is None:
        recs.append(rec(("④%s 新记录时标落在新钟那一分钟" % ((" " + tag) if tag else "")), None,
                        "时标读不回(改后=%s 期望=%s) ⇒ 本次不做判据" % (post.get("ts"), want_ts),
                        crit=crit, falsify=falsify))
        return recs, lines
    # "记录落在哪一分钟" —— 允许**自然跨过一分钟**(见 docstring 的 ⚠)。`drift` 单位=分钟数差:
    # 0 = 同一分钟; 60 = 写钟后表钟自己走进了下一分钟(写钟→落库之间隔了 settle 秒, 正常);
    # 负值 = 记录落在 want **之前** ⇒ 拿旧钟打的戳(本判据要抓的 FAIL)。
    want_min = dwant.replace(second=0, microsecond=0)
    drift = (dpost.replace(second=0, microsecond=0) - want_min).total_seconds()
    ok_on_minute = 0.0 <= drift <= 60.0
    discriminating = not same_min(dsince, dwant)      # 改前/改后不同分钟 ⇒ 这次比较才有分辨力
    detail = ("改后时标=%s 拨到的新钟=%s ⇒ 记录那一分钟在 want %s; 序号 %s→%s"
              % (post.get("ts"), want_ts,
                 "当分钟" if drift == 0.0 else ("+1 分(写钟后自然走进, 正常)" if drift == 60.0
                                              else "**之前 %+.0f 分**" % (drift / 60.0)),
                 pre.get("seq"), post.get("seq")))
    if not discriminating:
        detail += "; ⚠ 改前(%s)与改后同一分钟 ⇒ 这次比较没有分辨力" % since
        lines.append("   ⚠ 拨偏量没有跨过分钟边界 ⇒ 本判据这次证不了(记未定论, 不记 FAIL)")
    if not seq_ok:
        detail += "; ⚠ 序号没变 ⇒ 没落**新**记录(拿旧记录比时标不算证据)"
    ok = (ok_on_minute and seq_ok and discriminating) if discriminating else None
    lines.append("   " + detail)
    recs.append(rec(("④%s 新记录时标落在新钟那一分钟" % ((" " + tag) if tag else "")), ok, detail, crit=crit, falsify=falsify))
    return recs, lines
