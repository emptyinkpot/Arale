# -*- coding: utf-8 -*-
"""event_rows —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.mixed.commands。"""
from application import objects as _objects698

import meterlib.p698 as _defs_p698
from meterlib.p698 import decode_frame, encode_frame, encode_request, extract_frame, record_req_oad

from meterlib.transport import exchange_bytes
from meterlib.session import chip_addr


from meterlib.p698 import record_rows, ud_record_count
from application.objects import EVENT_RECORD_COLUMN_SELECTOR, EVENT_END_OAD, EVENT_OCCURRENCE_OAD
from application.mixed.commands import P, _EVENT_REC_OAD, _chip_name, _event_code, _event_req_attr, rcsd



def read_event_ud(ser, code, pos=1, rcsd=None, chip=None, wait=3.0):
    """发送 → 698 GetRequestRecord 读**事件记录**第 pos 条 → 原始 ud(APDU) 或 b''(静默, 判读归上层)。

    与 `read_record_ud` 只差 OAD 与**属性字节**: 事件记录用 `30<编码><属性>00`, 冻结用 `50<子类>0200`。
    属性按 `_event_req_attr`(Class 24 事件 = 10-evenum, 其余 2) —— 取错会被回 DAR=4。
    RCSD 由调用方给(列选随子项而异) —— 不给则与 `read_event_row` 同口径(序号 + 发生时刻)。
    """
    _code = _event_code(code)
    oad = _EVENT_REC_OAD.get(_code)
    if oad is None:
        return b""
    apdu = encode_request('read_record', 3, record_req_oad(oad, attr=_event_req_attr(_code), index=0), rsd=bytes([9, int(pos) & 255]), rcsd=bytes(rcsd) if rcsd else EVENT_RECORD_COLUMN_SELECTOR)
    rx = exchange_bytes(ser, encode_frame(apdu, address=chip_addr(chip)), wait=wait, tag='ev_ud_%02x_p%d' % (_event_code(code), pos), peer=_chip_name(chip), what='读事件记录 pos%d 原始 ud (OAD=%s, 上层判读)' % (int(pos), oad))
    return decode_frame(extract_frame(bytearray(rx or b'')))['apdu']




def event_row3(ud):
    """事件记录单行 ud → {"seq","t_start","t_end","n_ts","raw"} 或 None(不是 85 03 / 无行)。

    定位走 `p698.record_rows`(**逐列按类型字节定长切**) —— 不再作 `06 00 00 00`/`1C` 那种
    字形扫描: 字形会被时标里凑出来的字节骗到(见 `p698.record_seq_at` 那段), 而列长不会。
    两列时标按**列 OAD** 认(`201E0200` = 发生 / `20200200` = 结束), 不再按先后位置认 ——
    列选一换(比如只选 序号 + 结束)位置法就会把结束当成发生读。
    ⚠ 结束时刻回 `D_NULL`(全 0)或全零时标都归成 `None` —— 那是掉电行"有头无尾"的**正常**形态
      (固件在 DLT698App.c:5788-5798 显式写 NULL, :3985 显式清零), 不是读失败;
      把它与"没读到"混成一句, 就会把"未结束"说成"读不回来"。
    `raw` 原样带出: 列选/解码一旦与固件对不上, 复核时能拿它自己看(不靠猜)。
    """
    rows = record_rows(ud)
    if not rows:
        return None
    row = rows[-1]
    vals = list(row.values())

    def _blank(s):
        return None if (not isinstance(s, str) or s.startswith("0000-")) else s

    times = [_blank(v) for v in vals if isinstance(v, str)]
    t_start = row.get(EVENT_OCCURRENCE_OAD, times[0] if times else None)
    t_end = row.get(EVENT_END_OAD, times[1] if len(times) > 1 else None)
    return {"seq": vals[0] if vals else None, "t_start": _blank(t_start),
            "t_end": _blank(t_end), "n_ts": len(times), "raw": ud.hex(" ")}




def event_cols(ud):
    """事件记录第 1 条的 ud → `{列OAD: 值}`; 骨架不是成功应答 / 无行 → None。

    与 `event_row3` 的分工: 那个按列名取**三个量**, 这个交出**列集合本身** —— 5-3 判据⑦ 量的
    是"对象登记了哪几列", 所以取不回值时回 None(这一问没做成), 不许拿空 dict 冒充"没有列"。
    """
    rows = record_rows(ud)
    return dict(rows[-1]) if rows else None




def lp_rows_by_seq(rows):
    """`{pos: row}` → `{seq: row}`(丢掉没读到的), 供"按序号找那一行"用(位置会随新记录漂移)。"""
    return dict((r["seq"], r) for r in (rows or {}).values() if r)




def lp_in_window(ts, lo, hi):
    """时标串 ts 是否落在 [lo, hi](三个都是 'YYYY-MM-DD HH:MM:SS')。任一为空 → None(判不了)。"""
    if not ts or not lo or not hi:
        return None
    return (str(lo)[:19] <= str(ts)[:19] <= str(hi)[:19])


EVENT_RECORD_COLUMNS = _objects698.EVENT_RECORD_COLUMNS




def event_area_count(ser, code, chip=None, wait=3.0):
    """该事件**记录区有几条** → int; 读不出(静默 / DAR 打回 / 不是成功应答) → None。

    与 `read_overload_rows`(→ `{pos: row|None}`)合用, 才能把两种"最新一条 是 None"分开:
      · **记录区为空**(0 条)—— 台面本来一条都没有, 是**干净的基线**, 不是故障;
      · **有记录却解不出行** —— 协议侧真问题, 那时中止才是对的。
    只问"最新一条 是不是 None"时两者长得一模一样, 于是一块干净台面会被判成"基线无对照, 中止"
    —— 而"中止"读起来像表有问题, 实际上一次动作都还没发。
    """
    return ud_record_count(read_event_ud(ser, code, pos=1, rcsd=rcsd(*EVENT_RECORD_COLUMNS),
                                        chip=chip, wait=wait))




def resolve_event_baseline(ser, rows, code, name, chip=None, wait=3.0):
    """基线行 → `(seq0, why)`:`seq0` 有值 = 有得对照(空记录区给 **0**); `why` 有值 = 该中止。

    `rows` = 已读过的 `read_overload_rows(...)` 返回; 只在"最新一条 读不出"时**再发一帧只读**
    问记录区条数, 据此把"空区"与"解码失败"分开(见 `event_area_count`)。
    **空区给 seq0=0**: 固件应答里的序号是 `rcd.idx - s_Sch + 1`(`DLT698App.c:5686`),
    真实记录**从 1 起**, 0 不会与任何真记录撞号 ⇒ 可当"无基线行"的哨兵,
    下游那句 `序号不推进 = (_seq_n == seq0)` 与 `新序号 = {s > seq0}` 因此照旧成立。
    """
    top = rows.get(1)
    if top is not None:
        return top["seq"], None
    n = event_area_count(ser, code, chip=chip, wait=wait)
    if n == 0:
        return 0, None
    return None, ("%s记录读不出(第1条解不出, 而记录区%s)⇒ 基线无对照, 中止"
                  % (name, "有 %d 条" % n if n is not None else "条数也读不出"))




def rows_by_seq(rows):
    """`{pos: row}` → `{seq: row}`(丢掉没读到的), 供"按序号找那一行"用(位置会随新记录漂移)。"""
    return dict((r["seq"], r) for r in (rows or {}).values() if r)
