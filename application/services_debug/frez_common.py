# -*- coding: utf-8 -*-
"""frez_common —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog


# 本模块使用的混测布局、样例、等待参数；从旧工程画像迁入，数值保留。
FREZ_STORE_BLOCK = "s_stFrzStorageInfo"

FREZ_STORE_CLAMP = 128

FREZ_STORE_ENTRY_LEN = 12

FREZ_PAGE_SIZE = 4096

FREZ_END_ADDR = 4032


import re

from application import freezes
from application.services_debug import watch
from meterlib.p645 import AA80_MAX_LEN
from application.services_debug.commands import _ENUM_NUM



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


def check_record_sequence(current, previous, period):
    """检查相邻冻结记录的序号和时间间隔。"""
    gap = freezes.frez_ts_gap(current, previous)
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
        runlog.emit("text", "   !! %s 读不到(无应答) ⇒ 存储信息这一次拿不到" % block, channel='A')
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



