# -*- coding: utf-8 -*-
"""frez_common —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""


# 本模块使用的混测布局、样例、等待参数；从旧工程画像迁入，数值保留。
FREZ_STORE_BLOCK = "s_stFrzStorageInfo"

FREZ_STORE_CLAMP = 128

FREZ_STORE_ENTRY_LEN = 12

FREZ_PAGE_SIZE = 4096

FREZ_END_ADDR = 4032


import datetime
import re

from meterlib import watch
from meterlib.p645 import AA80_MAX_LEN
from application.services_debug.commands import _ENUM_NUM
from application.services_debug.frez_minute import _MINFREZ_BASE



def st_int(v):
    """断点读回的一个整型量 → int 或 None(读不懂就 None, 别猜)。

    ⚠ 与 `bfy_style_txt` 同一条分寸, **不做**通用枚举解释。两种印法各认一种:
      数字: gdb 印成 `170 '\\252'`(值 + 字符形), 故按进制逐个试、取第一个能转的;
      枚举名: `TRUE`/`FALSE` —— 按 `_ENUM_NUM` 那一条收窄的映射换回数字。
    """
    s = str(v if v is not None else "").strip()
    if not s or "optimized out" in s or "No symbol" in s:
        return None
    for tok in re.findall(r"0x[0-9a-fA-F]+|\d+", s):
        try:
            return int(tok, 16) if tok[:2].lower() == "0x" else int(tok, 10)
        except ValueError:
            continue
    m = re.match(r"[A-Za-z_]\w*", s)
    return _ENUM_NUM.get(m.group(0).upper()) if m else None








def wait_freeze_write(session, breakpoint_spec, timeout, trigger=None,
                      trigger_args=(), trigger_kwargs=None, fields=None):
    """挂写库断点，执行触发动作并返回停点现场。"""
    if session is None:
        return None
    return session.wait_at(
        breakpoint_spec, timeout, trigger=trigger,
        trigger_args=trigger_args, trigger_kwargs=trigger_kwargs or {},
        fields=fields or {})


def read_freeze_record(ser, subclass, position=1, wait=3.0, empty_ok=False):
    """读取一条冻结记录，统一冻结测试脚本的记录入口。"""
    from application.services_debug import commands
    return commands.read_freeze_row(
        ser, subclass, position, wait=wait, empty_ok=empty_ok)


def check_record_sequence(current, previous, period):
    """检查相邻冻结记录的序号和时间间隔。"""
    gap = frez_ts_gap(current, previous)
    ok = (bool(current) and bool(previous) and gap == period
          and current.get('seq') is not None
          and previous.get('seq') is not None
          and current['seq'] == previous['seq'] + 1)
    return ok, gap



# 分冻结记录表第 1 行(`FREZOBJ_SPEC[1]`)的前 12 个是电能量对象, 后 6 个是电压/电流/功率(不是电量列)。
# 12 个都走「单项」那一支(`g_ArrayNum[0] = 1`) ⇒ 记录里每列恰好 1 个元素(9B, 无 `01 xx` 头),
# 与 `IMMED_FREZ_ENE_OADS` 那种"整列 5 项 / 47B"不是一个形态, 读回时要走 `record_cols_chained`(见它那一句)。
MINFREZ_ENE_OADS = ("00100401", "00200401", "00300401", "00400401",
                    "00500401", "00600401", "00700401", "00800401",
                    "01100401", "01200401", "02100401", "02200401")



FREZ_BODY_OBJ_OFF = 6       # 写库那一刻 `buff` 里电量项的起点: 前 6 字节是冻结时标(秒分时日月年)




def st_field(text, field):
    """gdb 打印的**结构体**文本里按**字段名**取一个整型量 → int 或 None。

    ⚠ 按名字取, 不按位置取(拿 `st_int` 抠"第一个数字"就是按位置取): 结构体成员次序一改,
      位置取法会**静默**换一个量的值 —— 读回来的仍然是个数, 只是不是要的那个(CLAUDE.md 第 22 条)。
    """
    m = re.search(r"\b%s\s*=\s*(0x[0-9a-fA-F]+|\d+)" % re.escape(field), str(text or ""))
    return st_int(m.group(1)) if m else None




def frez_abs_min(dt):
    """datetime → 绝对分钟数(基准 2000-01-01 00:00; 与固件 `Point_Mins`/`Point_Days` 同一算法)。

    分钟冻结与小时冻结共用这一把尺子: 整点边界就是**绝对分钟数整除 60** 的那一分钟
    (`Point_Mins = Point_Days*1440 + 时*60 + 分`, 而 `Point_Hours = Point_Days*24 + 时` —— 两者
    在整点上是同一个时刻的两种数法)。
    """
    return int((dt.replace(second=0, microsecond=0) - _MINFREZ_BASE).total_seconds() // 60)




def frez_boundary(base_min, prd, kmin=3):
    """≥ `base_min + kmin` 的**下一个边界分钟数**(绝对分钟数整除 `prd`)。纯算术, 不碰串口。

    `prd` 是**以分钟计**的周期: 分钟冻结传通道自己的 `u16Period`(分钟); 小时冻结传
    `u16Period * HOURFREZ_UNIT_MIN`(固件比的是"绝对小时数整除 prd", 而整点那一分钟的绝对分钟数
    正好是 60 的整数倍 ⇒ 两边是同一个边界)。

    `kmin = 3` 是留给"校时帧 + 计量芯 SPI 跟随"的时间: 拨到边界前 1 分钟那一刻, 距当下至少
    2 分钟 ⇒ `MINFREZ_LEAD` 必然满足, 不必再加分支判它。
    """
    k = kmin
    while (base_min + k) % prd:
        k += 1
    return base_min + k




def frez_target(now_dt, boundary_min, sec=5):
    """边界分钟数 → 校时目标串 = **[边界 − 1 分钟] 那一分、秒位 `sec`**。

    这样表钟自然步进在 `60 - sec` 秒后落到边界那一分钟(校时那趟自己不落库, 见本节头部)。
    分钟冻结与小时冻结共用它 —— 整点边界也是"某一分钟", 拨到它前一分钟同样到点。

    `sec` 取大 = 离边界更近(4-2 要 ≤30s ⇒ 传 35)。⚠ 不能大到让目标时刻落到**当下之前**:
    固件有"时间只能前进"守卫(TaskTime.c:127-128), 往回拨会被拒 —— 排边界时刻那一头
    (`frez_boundary` 的 `kmin`)已经留够余量, 所以只要 `sec < 60 - kmin*60` 就安全。
    """
    base_min = frez_abs_min(now_dt)
    return (now_dt.replace(second=sec, microsecond=0)
            + datetime.timedelta(minutes=(boundary_min - 1) - base_min)
            ).strftime("%Y-%m-%d %H:%M:%S")




def frez_step_target(now_dt, prd, lead=59):
    """`(边界时刻, 校时目标串)` —— 拨到**边界之后** `lead` 秒(默认 59), 边界取 `now_dt` 之后的下一个。

    与 `frez_target` 的方向相反: 那个拨到边界**前**一分钟等自然步进走完那一分钟, 这个拨到边界**后**
    只剩 1 秒 —— 固件那条记录本来就写在"边界之后的那次自然分钟步进"上(时标回填成边界整点),
    所以落点贴着下一次步进才最短: 落边界后 59 秒只等 1 秒, 落边界后 5 秒要等 55 秒(实测)。
    返回边界时刻是给调用方拿它当**对照物**核读回来的时标。
    """
    b = frez_boundary(frez_abs_min(now_dt), prd, kmin=1)
    bdt = _MINFREZ_BASE + datetime.timedelta(minutes=b)
    return bdt, (bdt + datetime.timedelta(seconds=lead)).strftime("%Y-%m-%d %H:%M:%S")




def frez_expect_ts(b):
    """冻结 buff 的 [秒,分,时,日,月,年偏移] → 时标串；取不全返回 None。"""
    if len(b) < 6:
        return None
    return "%04d-%02d-%02d %02d:%02d:%02d" % (2000 + b[5], b[4], b[3], b[2], b[1], b[0])




def frez_ts_gap(r1, r2):
    """两条记录读数的**时标相差几分钟** → int 或 None(任一条读不到/无时标 ⇒ None)。"""
    a = (r1 or {}).get("ts")
    b = (r2 or {}).get("ts")
    if not a or not b:
        return None
    try:
        d1 = datetime.datetime.strptime(a, "%Y-%m-%d %H:%M:%S")
        d2 = datetime.datetime.strptime(b, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return int((d1 - d2).total_seconds() // 60)




def frez_crossed(t0, t1):
    """窗口两端两次表钟读数 → 中间跨过整分了吗(True/False); 任一次读不出来 → None。

    ⑤ 的否定期望要靠它**非空转**: 窗口里没跨过整分时"断点不命中"是必然的, 什么也没看 ——
    那种"达成"是假的(与 4-7 两个窗口的 ⚠ 同一个病)。读不出来记 None(没做成), 不记达成。
    """
    try:
        a = datetime.datetime.strptime(t0 or "", "%Y-%m-%d %H:%M:%S")
        b = datetime.datetime.strptime(t1 or "", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return frez_abs_min(b) > frez_abs_min(a)




def frez_store_decode(body, idxs):
    """`s_stFrzStorageInfo` 的**原始字节** → {表项序号: {prd,size,depth,addr}}; 纯解码, 不碰串口。

    表项序号 = `ID_FREZ` 枚举值(分钟通道 t 的是 `MINFREZ_CHANNEL0 + t`, 小时冻结的是
    `HOURFREZ_INDEX`)。每个表项 12B, 前 2B 小端 = `u16Period`。⚠ 偏移按 `FREZ_STORE_ENTRY_LEN` 算,
    不写死 12 —— 表项布局的单一事实源是 `TS_FrzStorageInfo`(FrezData.h)。

    `body` 读不全的表项**不占位**(该序号直接不出现在结果里)—— 那是"这一格没读全",
    不是"这变量读不到", 上层据此排不出边界时刻、记"没做成", 别把它说成固件不好测。
    """
    out = {}
    for idx in idxs:
        e = (body or b"")[idx * FREZ_STORE_ENTRY_LEN: (idx + 1) * FREZ_STORE_ENTRY_LEN]
        if len(e) < FREZ_STORE_ENTRY_LEN:
            continue
        out[idx] = {"prd": e[0] | (e[1] << 8), "size": e[2] | (e[3] << 8),
                    "depth": e[4] | (e[5] << 8), "addr": e[6] | (e[7] << 8)}
    return out




def frez_store_tail(block, idxs, got_len):
    """首段读到 `got_len` 字节之后, 点名的表项还**差哪一段** → `(名字, 绝对地址, 长度)`; 够了 → None。

    ⚠ 点名的表项若落在 AA80 单次上限之外, 首段只截到它的一部分: 日冻结(表项 10)的偏移是 120..132,
      截读前 128B 只给它前 8B ⇒ 表项整个缺位, 上层拿 `prd=None` 排不出边界日。
      这一段补读少了不会报错, 只会让整项退成"没做成"。

    纯解析, 不碰串口 —— 读那一下由调用方自己发(`W.aa80_ram_snapshots(ser, [tail], …)`);
    拼与解码在 `frez_store_decode`。地址解析不出 → None。
    """
    first = watch.named_blocks(block, clamp=None)
    if not first:
        return None
    name, addr = first[0][0], first[0][1]
    need = (max(int(i) for i in idxs) + 1) * FREZ_STORE_ENTRY_LEN
    if got_len >= need:
        return None
    return ("%s_%d" % (name, got_len), addr + got_len, min(AA80_MAX_LEN, need - got_len))




def frez_store_read(ser, block, idxs, clamp=None, wait=3.0, tag=""):
    """AA80 读冻结存储信息区 → `{表项序号: {prd, size, depth, addr}}`; 读不到 → None。

    两段读: 首段截 `clamp` 字节(AA80 单次负载 ≤128B), 点名的表项若落在首段之外, 再按
    `frez_store_tail` 算出的那一段补读。⚠ 少补这一段不会报错, 只会让整项退成"没做成"。

    深度与间隔的单一来源就是它 —— 固件 `FrezGetStorageInfo`(FrezData.c:754) 从同一份
    `s_stFrzStorageInfo` 取数, 所以这条读的是固件自己据以判边界的那个值, 不是另抄的常量。
    """
    idxs = list(idxs)
    snap = watch.aa80_ram_snapshots(ser, watch.named_blocks(block, clamp=clamp), tag=tag or block)
    body = snap.get(block)
    if not body:
        print("   !! %s 读不到(无应答) ⇒ 存储信息这一次拿不到" % block)
        return None
    tail = frez_store_tail(block, idxs, len(body))
    if tail:
        body += (watch.aa80_ram_snapshots(ser, [tail], tag=(tag or block) + "_尾").get(tail[0])
                 or b"")[:tail[2]]
    return frez_store_decode(body, idxs) or None




def frez_store_depth_evidence(store, idx, want_prd=None, want_depth=None, tag=""):
    """存储信息第 `idx` 项的 `(prd, depth)` 对期望值 → `(ok, detail)`; 读不到 → `ok=None`。

    ⚠ `want_*` 给 None 表示这条不判它(只把读到的值写进证据), 不是"期望是 None"。
    """
    e = (store or {}).get(idx)
    if not e:
        return None, "存储信息第 %d 项(%s)没读到 ⇒ 这一条没做成" % (idx, tag or "?")
    got_prd, got_dep = e.get("prd"), e.get("depth")
    bad = []
    if want_prd is not None and got_prd != want_prd:
        bad.append("间隔 %s(期望 %s)" % (got_prd, want_prd))
    if want_depth is not None and got_dep != want_depth:
        bad.append("深度 %s(期望 %s)" % (got_dep, want_depth))
    detail = ("%s 第 %d 项: 间隔=%s 深度=%s 记录长=%s 区首地址=%s"
              % (tag or "存储信息", idx, got_prd, got_dep, e.get("size"), e.get("addr")))
    return (not bad), (detail if not bad else detail + " —— 不符: " + "; ".join(bad))




def frez_store_capacity(store, idx, want_depth, page_size, end_addr, tag=""):
    """存储信息第 `idx` 项按固件自己的折页式排 `want_depth` 条, 装得进记录区吗 → `(ok, detail)`。

    折页式逐字抄固件 `FrezUpdateStorageInfo` 的分钟那一支(FrezData.c:878):
        `末扇区 = 区首 + (深度-1)/(页大小/记录长) + 2`
    (末尾 +2 是固件留的余量页与循环擦除页); 判据 = `末扇区 <= 记录区末扇区` —— 固件在同一处
    用的就是这道闸(`u32Addr_end > FH_FrezEnd` 即 FALSE, FrezData.c:884)。区首与记录长取
    **固件自报**的值, 页大小与末扇区由画像登记; 三者任一读不到 → `ok=None`(没做成)。

    ⚠ 这一条证的是「固件自报的这份布局排得下 `want_depth` 条」, **不是**「真铺满了 `want_depth` 条」
      —— 铺满要表自然走过 365 天, 本台做不到。
    """
    e = (store or {}).get(idx)
    if not e:
        return None, "存储信息第 %d 项(%s)没读到 ⇒ 这一条没做成" % (idx, tag or "?")
    size, depth, addr = e.get("size"), e.get("depth"), e.get("addr")
    if not size or not page_size or not end_addr:
        return None, ("记录长 %s / 页大小 %s / 末扇区 %s 有一样没读到 ⇒ 这一条没做成"
                      % (size, page_size, end_addr))
    per = page_size // size
    if not per:
        return None, ("记录长 %s 比一页(%sB)还大 ⇒ 固件自己的折页式都除不下去, 这一条没做成"
                      % (size, page_size))
    pages = (want_depth - 1) // per + 2
    if addr is None:
        return None, "存储信息区首地址没读到 ⇒ 排不出末扇区, 这一条没做成"
    end = addr + pages
    detail = ("%s 第 %d 项: 记录长=%s 区首=%s 深度=%s(要 %d 条) ⇒ 每页 %d 条、%d 页、末扇区 %d"
              "(区末 %s)" % (tag or "存储信息", idx, size, addr, depth, want_depth, per, pages,
                             end, end_addr))
    return (end <= end_addr), (detail if end <= end_addr else detail + " —— 超界 %d 个扇区" % (end - end_addr))



