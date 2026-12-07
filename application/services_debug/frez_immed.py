# -*- coding: utf-8 -*-
"""frez_immed —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog
from meterlib.p698 import encode_request

from application.meter import Meter

from application.services_debug.commands import energy_ele_of, rcsd, read_freeze_row, record_energy_cols



IMMED_FREZ_FALSIFY = {
    "①": "触发那一刻的表钟与落库记录里的时标不是同一次取数(或写库前又被改写) ⇒ 两者对不上",
    "②": "出厂冻结对象表的第 0 行不是规范要的那批电量/功率对象, 或对象号查错了表(查出来的 OAD 对不上)",
    "③": "瞬时冻结写的是空快照/旧值, 或被其它路的冻结覆盖 ⇒ 记录里的电量整列与当前电能量对象对不上",
    "③b": "一次动作写了不止一条(序号跳号)、或一条没写(序号不动)、或账记错了 ⇒ 序号不是恰好多 1",
    "③c": "写库那一刻缓冲里的电量与落库后读回的那一列不是同一份(写入丢字节/改字节/换算与源码不符) ⇒ 两边对不上",
    "④": "瞬时冻结没有环回记账(只写不顶) ⇒ 连发 4 次后条数不是 3, 或最早那条还在",
}




def immed_frez_criteria():
    """4-1「瞬时冻结」的预设条目 —— 一条对一步; 第 3 步拆成三条(记录读回 / 恰好多一条 / 与第 1 步同一批字节)。"""
    return {
        "①": "落库记录里的时标 == 触发那一刻读到的表钟(分/时/日/月/年, 秒写死 0)",
        "②": "TAB_FrezObj 第 0 行翻出的 OAD == 规范要的 8 个电能量 + 有功/无功功率(共 10 项)",
        "③": "698 读回瞬时冻结记录应答 85 03, 记录里的电量整列与当前电能对象整列逐字节一致",
        "③b": "触发一次之后恰好多出一条: 最新一条的记录序号 == 基线序号 + 1",
        "③c": "记录里那条的电量 == 停住那一刻 `Save_FrezData` 的 `buff[6:]` 里的电量项",
        "④": "连发 4 次后条数封顶 3, 最早那条(第 1 次那条)被顶掉",
    }




def immed_frez_count(ser, subclass, upto=6, chip=None, wait=3.0, quiet=True):
    """数记录条数: 从 pos=1 逐条读到第一条读不到为止 → `(条数, 逐条说明)`。

    条数封顶那一条判据(4-1④)要的是"第 4 条读不出来" —— 这是**黑盒唯一**能数条数的办法(固件不报条数)。
    `answered=False`(对端一个字都没回)不算"读完了", 整次返回 `None`: 断链不许数成"只有几条"。
    """
    n = 0
    detail = []
    for pos in range(1, upto + 1):
        r = read_freeze_row(ser, subclass, pos, chip=chip, wait=wait, empty_ok=True)
        if not r.get("answered"):
            return None, detail + ["pos%d 无应答 ⇒ 条数数不出来" % pos]
        if r.get("empty") or not r.get("seq"):
            detail.append("pos%d 无行" % pos)
            return n, detail
        n += 1
        detail.append("pos%d 序号=%s 时标=%s" % (pos, r.get("seq"), r.get("ts")))
    detail.append("读到 pos%d 还有行(上限 %d 不够数)" % (upto, upto))
    return None, detail




IMMED_FREZ_SUB = 0x00               # 瞬时冻结记录子类(记录 OAD = 50 00 02 00)


# 第 0 行前 8 个对象是 4 位小数的**电能整列**(每个 = 总 + 费率 1..4, 规范 47B);
# 后两个(20040200 有功功率 / 20050200 无功功率)不是电能整列, 不参与"整列 == 当前读数"的对拍。
IMMED_FREZ_ENE_OADS = ("00100400", "00200400", "00300400", "00400400",
                       "00500400", "00600400", "00700400", "00800400")



def immed_frez_snapshot(ser, tag="", oads=IMMED_FREZ_ENE_OADS, pos=1, chip=None, wait=3.0):
    """判据③: 瞬时冻结记录第 `pos` 条里那几个电能整列 == 698 当前同名 OAD 的整列 → `(ok, 说明)`。

    ok: True=列列逐字节一致 / False=有列不一致 / None=没做成(记录无行 / GET 读不出元素)。本函数自打印.
    形态: 两侧各截前 47B 再比 —— 该列元素本体的前 47B 就是「总 + 费率 1..4」(与全库其余整列对拍同口径)。

    ⚠ 本台 0 负载: 两侧多半都是 0 ⇒ 这一条分开的是「写进去了」与「写进去的不是当前读数」,
      分不开「0 是真的」与「空快照恰好也是 0」(同 4-4⑨ 那条的台面限制, 证据里照实写)。
    """
    runlog.emit("text", "\n   数值判据(瞬时冻结 pos%d 记录电量整列 == 当前电能量对象) [%s] ..."
          % (pos, tag or "untagged"), channel='A')
    rec = Meter.attach(ser).exchange(encode_request('read_record', 0, f'50{IMMED_FREZ_SUB:02X}0200', pos=pos, rcsd=rcsd(*oads)), chip=chip, timeout=wait)['apdu']
    if not rec:
        runlog.emit("text", "   !! 记录第 %d 条一个字都没回来 ⇒ 对拍做不成" % pos, channel='A')
        return None, "记录第 %d 条一个字都没回来 ⇒ 这一次没做成" % pos
    if rec[:2] != b"\x85\x03":
        runlog.emit("text", "   !! 记录第 %d 条的应答是 %s, 不是 85 03(记录应答) ⇒ 这一次没读成记录行"
              % (pos, rec[:2].hex(" ").upper()), channel='A')
        return False, "记录第 %d 条的应答是 %s, 不是 85 03" % (pos, rec[:2].hex(" ").upper())
    cols = record_energy_cols(rec, len(oads))
    if not cols:
        runlog.emit("text", "   !! 记录第 %d 条读回无行(ud 空 / 无 1C / 列界的 01 05 不够 %d 个) ⇒ 对拍做不成"
              % (pos, len(oads)), channel='A')
        return None, "记录第 %d 条读回无行 ⇒ 这一次没做成" % pos
    bad = []
    for oad, got in zip(oads, cols):
        cur = energy_ele_of(Meter.attach(ser).exchange(encode_request('read', 0, oad), chip=chip, timeout=wait)['apdu'])
        if cur is None:
            runlog.emit("text", "   !! OAD %s 的当前读数读不出元素 ⇒ 对拍做不成" % oad, channel='A')
            return None, "OAD %s 的当前读数读不出元素 ⇒ 这一次没做成" % oad
        runlog.emit("text", "   %s %s" % (oad, got.hex(" ").upper()), channel='A')
        if cur != got:
            bad.append(oad)
    if bad:
        return False, "%d/%d 列与当前读数不一致: %s" % (len(bad), len(oads), ", ".join(bad))
    return True, "%d 列逐字节一致(各截前 47B; 本台 0 负载 ⇒ 两侧多为 0)" % len(oads)
