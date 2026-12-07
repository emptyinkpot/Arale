# -*- coding: utf-8 -*-
"""frez_obj —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog
from meterlib.p698 import FREEZE_SUBCLASS_MINUTE
from application import objects as _objects698

import application.services_debug.frez_common as _defs_frez_common
import application.services_debug.frez_minute as _defs_frez_minute
from meterlib.p698 import decode_data, encode_request

from application.meter import Meter


from meterlib.p698 import DAR
from application.objects import FREEZE_RECORD_SEQ_OAD, FREEZE_RECORD_TIME_OAD
from application.services_debug.commands import _chip_name, rcsd, record_cols_chained
from application.services_debug.energy import KWH_WIRE_BYTES, kwh_conv_sign, kwh_to_698val
from application.services_debug.frez_common import FREZ_BODY_OBJ_OFF, MINFREZ_ENE_OADS, frez_store_read



def minfrez_energy_match(ser, body, pos=1, oads=None, chip=None, wait=3.0, tag=""):
    """判据⑪: 分冻结记录第 `pos` 条的单项电量列 == 写库那一刻 `buff[6..]` 的同序槽 → `(ok, 说明)`。

    两侧各是什么、为什么要折算:
      · 写库那一刻: `buff[FREZ_BODY_OBJ_OFF + 5k]` 起 5 字节 = 第 k 个对象的**小端原始计数**
        (`Prep_ObjData` 的电量支从 `buff[6]` 起按 TAB_SelObj 顺序逐项写, 单项对象每项 5 字节,
        DLT698App.c:13440)。
      · 记录读回: `record_cols_chained` 切出的 9 字节元素(1B 对象位 + 8B 大端数值), 那个数值**该**等于
        上面 5 字节原始计数按该 OAD 的「4 位小数电能量」折算出来的值(`Convert_EnyData`,
        DLT698App.c:5814/5838 的 `j = 8` / `dot = j/2 = 4`)。
    每列判两样, 缺一不算判过: ① 线上那个 9 字节元素的值 == `kwh_to_698val(原始计数, OAD)`;
    ② 元素的对象位 == 该 OAD 该有的符号性(`kwh_conv_sign`: 有符号 0x14 / 无符号 0x15)。
    只判值不判对象位, 固件把组合无功那两列翻成无符号照样过 —— 那是尺子上少刻一道。
    OAD 没登记折算就**拒算**(记"没做成", 不拿默认值顶)。
    ⚠ 12 列**一列不落**地判, 不设"某几列不比"的口子: 一列不比, 那一路就不进分母, 而账本上
      它与"比过且相等"长得一样(CLAUDE.md 第 30 条)。`02100401`/`02200401` 恰是固件出问题的那两列
      (`OAD>>20` = 33/34 越出 `TAB_EnySign[13]`, `Convert_EnyData` 见 `sign>=2` 空转返回,
      槽里留着未初始化内容) —— 把它们摘掉, 等于把"这一列写坏了"从结果里删掉。
    返回 None 的三种情形(都记"没做成", 不是通过也不是失败): 写库那一刻 `buff` 短于要读的长度 /
    记录没读回或应答不是 `85 03` / 有列解不出元素或没登记折算。
    """
    oads = tuple(oads or MINFREZ_ENE_OADS)
    runlog.emit("text", "\n   数值判据(%s 记录第%d条的 %d 个单项电量列 == 写库那一刻 buff[6..]) [%s] ..."
          % (tag or "4-2", pos, len(oads), tag or "untagged"), channel='A')
    need = FREZ_BODY_OBJ_OFF + KWH_WIRE_BYTES * len(oads)
    b = bytes(body or b"")
    if len(b) < need:
        runlog.emit("text", "   !! 写库那一刻的 buff 只有 %d 字节, 短于 %d ⇒ 没有对照物" % (len(b), need), channel='A')
        return None, "写库那一刻 buff 只有 %d 字节(要 %d 才够 %d 项) ⇒ 没有对照物, 这一条没做成" \
                     % (len(b), need, len(oads))
    ud = Meter.attach(ser).exchange(encode_request('read_record', 0, f'50{FREEZE_SUBCLASS_MINUTE:02X}0200', pos=pos, rcsd=rcsd(FREEZE_RECORD_SEQ_OAD, FREEZE_RECORD_TIME_OAD, *oads)), chip=chip, timeout=wait)['apdu']
    if not ud or ud[:2] != b"\x85\x03":
        runlog.emit("text", "   !! 记录读回无行(ud 空 / 应答不是 85 03) ⇒ 没有对照物", channel='A')
        return None, "记录读回无行(ud 空或应答不是 85 03) ⇒ 没有对照物, 这一条没做成"
    cols = record_cols_chained(ud, len(oads))
    if not cols:
        runlog.emit("text", "   !! 读回的数据段不是「序号列+时间列+每列 9B」的形态(%d 列要不到) ⇒ 形态不认识" % len(oads), channel='A')
        return None, "读回的数据段不是「序号列+时间列+每列 9B」的形态 ⇒ 这一条没做成(不猜形态)"
    bad, skipped, objsig, lines = [], [], [], []
    for k, oad in enumerate(oads):
        raw = int.from_bytes(b[FREZ_BODY_OBJ_OFF + KWH_WIRE_BYTES * k:
                               FREZ_BODY_OBJ_OFF + KWH_WIRE_BYTES * (k + 1)], "little")
        exp = kwh_to_698val(raw, oad)
        el = cols[k]
        got = int.from_bytes(el[1:9], "big") if len(el) == 9 else None
        sign = kwh_conv_sign(oad)
        want_obj = None if sign is None else (0x14 if sign else 0x15)
        obj = el[0] if len(el) == 9 else None
        lines.append("%s 对象位0x%02X(应0x%02X) 存%s→应%s/记录%s"
                     % (oad, obj if obj is not None else 0, want_obj if want_obj is not None else 0,
                        raw, exp, got))
        if exp is None or got is None or want_obj is None:
            skipped.append(oad)
        elif obj != want_obj:
            objsig.append(oad)
        elif exp != got:
            bad.append(oad)
    runlog.emit("text", "   " + " | ".join(lines), channel='A')
    if skipped:
        return None, ("比到的 %d/%d 列全一致; 但 %s 那几列没比成(没登记去路折算 / 列解不出单个元素)"
                      " ⇒ 这一条没做成" % (len(oads) - len(skipped) - len(bad) - len(objsig),
                                          len(oads), " ".join(skipped)))
    if objsig:
        return False, ("%d/%d 列的对象位不是该 OAD 的符号性(该 %s): %s"
                       % (len(objsig), len(oads),
                          "有符号 0x14" if any(kwh_conv_sign(o) for o in objsig)
                          else "无符号 0x15", " ".join(objsig)))
    if bad:
        return False, ("%d/%d 列与写库那一刻不一致: %s"
                       % (len(bad), len(oads), " ".join(bad)))
    return True, "%d/%d 列的对象位与折算值都等于写库那一刻 buff[6..] 的同序槽" % (len(oads), len(oads))




# ============================ 4-1 瞬时冻结: 对象表读解 + 判据 ============================
# 判据按「4-1」四步写死: ①时标 ②对象表 ③读回 ④条数封顶。
# 两张表都是 FLASH 常量(与本该不该停核无关), 用探针按符号地址读; 停核只用来读"触发那一刻"的量。
FREZOBJ_SYM = "TAB_FrezObj"     # 冻结对象表: 12 行 × 32 个 INT16U(前 30 槽对象号, 末 2 槽周期/条数)


SELOBJ_SYM = "TAB_SelObj"       # 对象号 → {OAD, len, local, type*} 的查询表


FREZOBJ_ROWS = 12


FREZOBJ_SLOTS = 32


FREZOBJ_ROW_ITEMS = 30          # 每行前 30 槽才是对象号


FREZOBJ_BYTES = FREZOBJ_ROWS * FREZOBJ_SLOTS * 2


SELOBJ_NUM = 825


SELOBJ_STRIDE = 12              # OAD 4 + len 2 + local 1 + 填充 1 + type 指针 4


SELOBJ_BYTES = SELOBJ_NUM * SELOBJ_STRIDE


FREZOBJ_EMPTY = 0xFFFF          # 空槽


FREZOBJ_OBJ_MASK = 0x1FFF       # TP_OBJ0.bit.obj:13(对象号 = TAB_SelObj 的下标)


FREZOBJ_TYP_SHIFT = 13          # TP_OBJ0.bit.typ:3(记录类型)


FREZOBJ_SET_OAD = "50020300"    # 698 Set 记录对象表·分钟对象(属性 03 索引 00); 别的冻结类别是 50[子类]0300


FREZOBJ_SET_MAX_PRD = 60        # 固件收下的间隔上限(DLT698App.c:12728 的 `prd > 60` 支)


FREZOBJ_SET_MIN_PRD = 1         # 固件收下的间隔下限(同处 `prd == 0` 支; 0 不是"最小值"而是"无效")


# 698 Action 那两条(冻结类 OI 通配 0x50FF, 第 2 字节 = 冻结类型 2 = 分钟冻结, 第 3 字节 = 方法号):
#   `Action_Freeze`(DLT698App.c:11540) 的 way=4 添加一个关联对象(参数 = 上面那 11 字节的 structure),
#   way=5 删除一个关联对象(参数 = 一个 OAD), way=8 清空关联对象表(无参数)。
# ⚠ 与 Set 那条路(`FREZOBJ_SET_OAD`)的分工不是"哪条更方便":
#   Set 走 `Set_MinFrezObj(..., act=1)` = **批量设置** —— 这一帧的对象表把现有的整张替换掉,
#     别的通道的对象一并消失(DLT698App.c:11201 / :12672);
#   Action 的 way=4/5 走 `act=3/4` = **单项增删** —— 固件先把现有的读回来再改一条(:12680)。
#   要动一条**已配**通道的间隔只能在单项删减这条路上走: 一个 mod 的对象删到一个不剩时, 固件把该通道
#   的存储信息整段清零(`:12764-12779`), 间隔随之归零, 于是"已配通道不许改 prd"那道坎(`:12729`)不再挡路。
#   ⚠ way=8 清空会把 8 条通道一起推平, 而那些通道的对象表读不回来(存在 EEPROM 的 `ID_FrezObj1`,
#     AA80 三区够不到) ⇒ 本库不许用它 —— 删一条通道就逐个删那一通道的对象。
FREZOBJ_ACT_ADD = "50020400"    # 添加一个关联对象


FREZOBJ_ACT_DEL = "50020500"    # 删除一个关联对象


D698_LONG_UNSIGNED = 0x12       # 698 数据域类型码 long-unsigned(DLT698App.c:142)


D698_OAD = 0x51                 # 698 数据域类型码 OAD(DLT698App.c:158)



# 规范点名的每行出厂配置。
# 每项 = (对象号, 该对象号在 TAB_SelObj 里查出来的 OAD)。
# ⚠ 4-2 那一行 md 写「17 个」而本机 .out 里是 **18 个**: 多出的 750 属 `UserCfg.c:530` 的
#   `en_NEUTRALLINE_SAMPLING`(中性线采样)分支, 本机编了那一支 —— 判据按实物, md 已同步订正。
# 判据比的是**这份表** ⇒ 固件改了出厂配置、或 OAD 查错了表, 这一条当场不满足。
FREZOBJ_SPEC = {
    0: ((70, "00100400"), (126, "00200400"), (182, "00300400"), (238, "00400400"),
        (294, "00500400"), (350, "00600400"), (406, "00700400"), (462, "00800400"),
        (756, "20040200"), (759, "20050200")),
    1: ((71, "00100401"), (127, "00200401"), (183, "00300401"), (239, "00400401"),
        (295, "00500401"), (351, "00600401"), (407, "00700401"), (463, "00800401"),
        (519, "01100401"), (575, "01200401"), (631, "02100401"), (687, "02200401"),
        (746, "20000200"), (748, "20010200"), (750, "20010400"), (756, "20040200"),
        (759, "20050200"), (774, "200A0200")),
    2: ((71, "00100401"), (127, "00200401")),
    3: ((70, "00100400"), (126, "00200400"), (182, "00300400"), (238, "00400400"),
        (294, "00500400"), (350, "00600400"), (406, "00700400"), (462, "00800400"),
        (756, "20040200"), (759, "20050200"), (799, "202C0200"), (802, "202D0200")),
    4: ((14, "00000400"), (70, "00100400"), (126, "00200400"), (182, "00300400"),
        (238, "00400400"), (294, "00500400"), (350, "00600400"), (406, "00700400"),
        (462, "00800400"), (519, "01100401"), (575, "01200401"), (631, "02100401"),
        (687, "02200401"), (804, "20310200"), (822, "2E600200"), (823, "2E610200")),
    10: ((805, "20320200"),),
}




def freobj_row(fb, so, row):
    """解冻结对象表第 `row` 行 → `[(对象号, typ, OAD, len), ...]`(空槽跳过)。

    两张表任一为 None / 长度不对 → 返回 `[]`(调用方据此记"没做成", 不许读成"这一行是空的")。
    """
    if not fb or not so or len(fb) < FREZOBJ_BYTES or len(so) < SELOBJ_BYTES:
        return []
    base = row * FREZOBJ_SLOTS * 2
    out = []
    for j in range(FREZOBJ_ROW_ITEMS):
        v = fb[base + j * 2] | (fb[base + j * 2 + 1] << 8)
        if v == FREZOBJ_EMPTY:
            continue
        obj = v & FREZOBJ_OBJ_MASK
        if obj >= SELOBJ_NUM:
            out.append((obj, v >> FREZOBJ_TYP_SHIFT, None, None))
            continue
        k = obj * SELOBJ_STRIDE
        oad = so[k:k + 4]
        ln = so[k + 4] | (so[k + 5] << 8)
        out.append((obj, v >> FREZOBJ_TYP_SHIFT, oad[::-1].hex().upper(), ln))
    return out




def freobj_txt(rows):
    """一行对象表读解结果的文本(对象号 → OAD), 给证据行用。"""
    return " ".join("%d→%s" % (o, oad or "**OAD越界**") for o, _t, oad, _l in rows)




def freobj_check(rows, row, tag=""):
    """判据: 第 `row` 行读解出来的 (对象号, OAD) 序列 == `FREZOBJ_SPEC[row]`。

    返回 `(ok, detail)`; `ok=None` = 表没读到(这次没做成, 不是"配置不符")。
    """
    want = FREZOBJ_SPEC.get(row)
    runlog.emit("text", "\n   对象表第 %d 行(%s): %s" % (row, tag or "对规范", freobj_txt(rows) or "**读不到**"), channel='A')
    if not rows or want is None:
        return None, "冻结对象表读不到(探针没读成/符号查不到) ⇒ 这一次没做成"
    got = tuple((o, oad) for o, _t, oad, _l in rows)
    bad = [i for i, (w, g) in enumerate(zip(want, got)) if w != g]
    if len(got) != len(want):
        return False, ("第 %d 行 %d 项, 规范 %d 项; 差异项 %s"
                       % (row, len(got), len(want), bad or "长度就不对"))
    runlog.emit("text", "   规范: %s" % " ".join("%d→%s" % w for w in want), channel='A')
    return (not bad), ("逐项一致(%d 项)" % len(want) if not bad
                       else "第 %s 项不符: 实物 %s / 规范 %s"
                            % ([i + 1 for i in bad], [got[i] for i in bad], [want[i] for i in bad]))




# 第 1 行(m分钟冻结)那 18 个关联对象的 OAD —— 删空一条通道 / 按出厂重建都要逐条指名它们。
# ⚠ 它不是 `FREZOBJ_SPEC[1]` 的副本, 而是从它推出来的: 对象表改了这里跟着改。
MINFREZ_ROW_OADS = tuple(oad for _obj, oad in FREZOBJ_SPEC[1])



FREZOBJ_ROW_TAG = {             # 每行对象表属于哪个子项(取证行里点名)
    0: "4-1 瞬时冻结", 1: "4-2 分钟冻结", 2: "4-3 小时冻结",
    3: "4-4 日冻结", 4: "4-6 结算日冻结", 10: "4-7 阶梯结算冻结",
}




def frezobj_oad_wire(oad, mod=0):
    """关联对象 OAD → 线上 4 字节, 并按固件规则把通道号嵌进**第 3 字节的高 3 位**。

    ⚠ 那三位不是另给的字段 —— 固件是从 OAD 自己身上取通道号再从 OAD 里清掉它的
      (`mod = pObj[1] >> 5`, `OAD &= ~0x0000E000`; 添加支 DLT698App.c:12692/12693, 删除支 :12700/12701)，
      所以通道号是 OAD 的一部分 —— 传 OAD 与传 `mod` 说的必须是同一件事。
    """
    v = (int(oad, 16) & ~0x0000E000) | ((int(mod) & 0x07) << 13)
    return bytes(((v >> 24) & 0xFF, (v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF))




def frezobj_add_elem(oad, prd, dep, mod=0):
    """「添加一个关联对象」的那 11 字节元素(structure 头 + 逐个带类型标签的成员):
    `02 03` / 冻结周期(`12` + 2B) / 关联对象 OAD(`51` + 4B) / 存储深度(`12` + 2B)。

    Set 那条路把它包成 `T_ArrayFrezOADs` 的元素(前面再加 `01 01`), Action 的 way=4 那条路直接用它。
    ⚠ 成员在线上是**大端**(`Spread_NormalData` 用 `RevCopy_Data` 反转, DLT698App.c:15877), 与
      `Set_MinFrezObj` 从内部小端缓冲按 `pObj[j*8+0] | <<8` 取回的是同一个数 —— 两端一致。
    """
    return (b"\x02\x03" + bytes((D698_LONG_UNSIGNED, (prd >> 8) & 0xFF, prd & 0xFF))
            + bytes((D698_OAD,)) + frezobj_oad_wire(oad, mod)
            + bytes((D698_LONG_UNSIGNED, (dep >> 8) & 0xFF, dep & 0xFF)))




def build_frezobj_set_apdu(oad, prd, dep, mod):
    """组一条 698 Set「记录对象表」的 APDU: 往 `mod` 号通道上加一个对象(prd 间隔 / dep 深度)。

    数据域 = `T_ArrayFrezOADs`(DLT698App.c:330) 的形状: 数组(`01 <项数>`) + 每项一个 3 成员结构。
    ⚠ 这条路落地的是固件的 `Set_MinFrezObj(..., act=1)` = **批量设置** —— 整张分钟冻结对象表被这一帧
      替换掉, 别的通道的对象一并消失(DLT698App.c:11201 与 :12672-12676 的先初始化)。
      要改一条已配通道只能走 Action 那条**单项增删**的路, 见 `frezobj_del_one` / `frezobj_add_one`。
    """
    return encode_request('write', 7, FREZOBJ_SET_OAD, data=b'\x01\x01' + frezobj_add_elem(oad, prd, dep, mod))




def set_minfrez_obj(ser, oad, prd, dep, mod=0, chip=None, wait=3.0, tag=""):
    """698 Set `50020300` 往 `mod` 号分钟通道加一个对象 → `(verdict, note, dar)`。本函数自打印。

    判过: 应答 SetResponse(86) DAR=0。**固件收下了不等于配置变了** —— 读改由调用方回读
    `s_stFrzStorageInfo` 证实(`frez_store_read`)。
    ⚠ 固件的三道坎(DLT698App.c:12728-12733), 撞上任一道都回 DAR=3 拒绝操作:
      间隔 0 或 >60 / 深度 0 / **该通道已有非 0 间隔且与本次给的 prd 不同**(已设过的通道不许改)。
      所以要把出厂 15 改成别的, 得先把那个通道的对象删空(act=4)让它归零, 再加。
    """
    item,_ = decode_data(b'\x01\x01' + frezobj_add_elem(oad,prd,dep,mod))
    dar = Meter.attach(ser).write(FREZOBJ_SET_OAD,item,chip=chip,timeout=wait)
    note = f'SetResponse DAR={dar}({DAR.get(dar,"?")})'
    runlog.emit("text", f'设置分钟冻结 通道{mod} OAD={oad} 间隔={prd} 深度={dep} {tag}: {note}', channel='A')
    return ('PASS' if dar == 0 else 'FAIL'),note,dar








def frezobj_del_one(ser, oad, mod=0, chip=None, wait=3.0, tag=""):
    """698 Action `50020500` 删掉 `mod` 号分钟通道上的关联对象 `oad` → `(verdict, note, dar)`。本函数自打印。

    判过: ActionResponse DAR=0。⚠ **收下了不等于删掉了一个** —— 通道上还有别的对象时, 这一条收下了
    也只说明那一只没了, 该通道仍在。要证"删干净了"得看该通道的存储信息: 一个 mod 的对象删到一个
    不剩时固件把该通道那一整段清零(DLT698App.c:12764-12779), 间隔随之归零 —— 那次回读由调用方做
    (`minfrez_clear_channel`)。
    ⚠ **对象本来就不在该通道上时, 固件回 `DAR=3(拒绝操作)`**(:12738-12762 的查找循环走完没 break
      ⇒ `j >= num` 拒绝), 实测坐实(2026-09-24 16:12 那一跑: 通道 0 只剩 `00100401` 时删
      `00200401` 得 DAR=3)。所以调用方不许拿"每条都 DAR=0"当删干净的判据。
    """
    oad_wire = int.from_bytes(frezobj_oad_wire(oad,mod),'big')
    dar = Meter.attach(ser).action(FREZOBJ_ACT_DEL,oad_wire,0x51,chip=chip,timeout=wait)
    note = f'ActionResponse DAR={dar}({DAR.get(dar,"?")})'
    runlog.emit("text", f'删除分钟冻结 通道{mod} OAD={oad} {tag}: {note}', channel='A')
    return ('PASS' if dar == 0 else 'FAIL'),note,dar




def frezobj_add_one(ser, oad, prd, dep, mod=0, chip=None, wait=3.0, tag=""):
    """698 Action `50020400` 往 `mod` 号分钟通道加一个关联对象(间隔 `prd` / 深度 `dep`)。
    → `(verdict, note, dar)`; 本函数自打印。判过: ActionResponse DAR=0。

    ⚠ 与 Set 那条路(`set_minfrez_obj`)的差别是**只动这一条**: 固件先 `Read_FrezObj` 把现有的读回来
      再改一条(DLT698App.c:12680), 别的通道的对象不受影响 —— 所以它才是"改一条已配通道"能用的那条。
    ⚠ 固件那三道坎(`:12728-12730`)照旧挡路: 间隔 0 或 >60 / 深度 0 / 该通道已有非 0 的间隔或深度且
      与本次给的不同。第三道正是"已配通道不许改" —— 要改须先把这个通道删空(`frezobj_del_one`)。
    """
    item,_ = decode_data(frezobj_add_elem(oad,prd,dep,mod))
    dar = Meter.attach(ser).action(FREZOBJ_ACT_ADD,item,chip=chip,timeout=wait)
    note = f'ActionResponse DAR={dar}({DAR.get(dar,"?")})'
    runlog.emit("text", f'添加分钟冻结 通道{mod} OAD={oad} 间隔={prd} 深度={dep} {tag}: {note}', channel='A')
    return ('PASS' if dar == 0 else 'FAIL'),note,dar




def _minfrez_store_one(ser, mod, tag=""):
    """AA80 读 `mod` 号分钟通道(表项序号 = `P.MINFREZ_CHANNEL0 + mod`)的存储信息 → dict 或 None。"""
    st = frez_store_read(ser, _defs_frez_common.FREZ_STORE_BLOCK, [_defs_frez_minute.MINFREZ_CHANNEL0 + int(mod)],
                         clamp=_defs_frez_common.FREZ_STORE_CLAMP, tag=tag)
    return (st or {}).get(_defs_frez_minute.MINFREZ_CHANNEL0 + int(mod))




def minfrez_clear_channel(ser, oads, mod=0, chip=None, wait=3.0, tag="", public_only=False):
    """把 `mod` 号分钟通道上的 `oads` 逐个删掉, 再 AA80 回读该通道的间隔 → `(ok, detail)`。本函数自打印。

    判过 = 回读该通道的存储信息, 间隔归零 —— 即固件"一个 mod 的对象删到一个不剩就把该通道的
    存储信息整段清零"那一支(DLT698App.c:12764-12779)真的走了。
    ⚠ **判据落在回读上, 不落在"每一条都回 DAR=0"上** —— 删一个**不在**该通道上的对象, 固件回
      `DAR=3(拒绝操作)`, 那是"这个对象已经没有了", 不是删失败(DLT698App.c:12738-12762 的查找
      循环没 break 时 `j >= num` 走的是 `else` 拒绝支)。所以 `oads` 只要**覆盖**通道上现有的对象
      就够, 多给几个不存在的也无妨: 一旦回读见间隔归零就收工。
    ⚠ 通道号 `mod` 与存储信息的**表项序号**不是一回事: 回读取 `P.MINFREZ_CHANNEL0 + mod`。
    ⚠ 这一趟每成功一条都会连带清掉分钟冻结的记录区(`Clear_FrezData`, :12805), 且是 EEPROM 写。
    """
    oads = tuple(oads)
    chip_name = _chip_name(chip)
    if public_only:
        # 先从公开的 50020300 读实际配置，避免拿旧的候选列表删除。
        from application.services_debug.frez_common import freeze_config
        try:
            current = freeze_config(ser, chip_name, 2)
        except Exception as exc:
            return None, "公开冻结配置读取失败：%s" % exc
        actual = tuple(item[1] for item in current
                       if ((int(item[1][4:6], 16) >> 5) == int(mod)) )
        oads = tuple(dict.fromkeys(actual + oads))
    runlog.emit("text", "\n   删空 %d 号分钟通道的关联对象(至多 %d 个, 见间隔归零即收工) [%s] ..."
          % (mod, len(oads), tag or "untagged"), channel='A')
    for i, oad in enumerate(oads):
        v, n, dar = frezobj_del_one(ser, oad, mod=mod, chip=chip, wait=wait, tag=tag)
        if v == "PASS":
            continue
        if public_only:
            from application.services_debug.frez_common import freeze_config
            try:
                current = freeze_config(ser, chip_name, 2)
            except Exception as exc:
                return None, "删除后公开冻结配置读取失败：%s" % exc
            actual = [item[1] for item in current
                      if ((int(item[1][4:6], 16) >> 5) == int(mod))]
            if not actual:
                return True, "公开配置已为空；%s 不在当前通道" % oad
            if dar == 3:
                continue
            return False, "删 %s 未收下(%s)，公开配置仍有 %s" % (oad, n, actual)
        e = _minfrez_store_one(ser, mod, tag=(tag or "") + "_删%d后" % (i + 1))
        if e is not None and e.get("prd") == 0:
            return True, ("删到第 %d 个(%s)时被拒(%s), 但回读该通道 间隔=0 深度=%s ⇒ 已删空"
                          % (i + 1, oad, n, e.get("depth")))
        return False, ("删 %s 没被收下(%s), 且回读该通道的间隔是 %s(应归零) ⇒ 没删干净"
                       % (oad, n, None if e is None else e.get("prd")))
    if public_only:
        from application.services_debug.frez_common import freeze_config
        try:
            current = freeze_config(ser, chip_name, 2)
        except Exception as exc:
            return None, "删除后公开冻结配置读取失败：%s" % exc
        actual = [item[1] for item in current
                  if ((int(item[1][4:6], 16) >> 5) == int(mod))]
        if actual:
            return False, "删完候选对象后公开配置仍有 %s" % actual
        return True, "公开配置已清空"
    e = _minfrez_store_one(ser, mod, tag=(tag or "") + "_删后")
    if not e:
        return None, "删完 %d 个对象后回读该通道的存储信息没读到 ⇒ 这一条没做成" % len(oads)
    if e.get("prd") != 0:
        return False, ("删完 %d 个对象后该通道的间隔仍是 %s(应归零) ⇒ 间隔没被放开"
                       % (len(oads), e.get("prd")))
    return True, "删空 %d 个关联对象全被收下, 回读该通道 间隔=0 深度=%s" % (len(oads), e.get("depth"))




def minfrez_set_period(ser, oad, prd, dep, mod=0, chip=None, wait=3.0, tag=""):
    """698 Action 往 `mod` 号分钟通道加一个对象(间隔 `prd` / 深度 `dep`) 并回读该通道的间隔
    → `(ok, detail)`。本函数自打印。

    判过 = **两半一起**: Action 收下(DAR=0) **且** AA80 回读到的间隔就是 `prd` —— 只判 DAR 的话,
    一个收下却不落库的固件也满足。
    前提是该通道已被删空(间隔 0): 否则固件那道"已配通道已有非 0 间隔且与本次给的不同就 RefuseOp"
    的坎(`:12729`)会先挡下来, 那是 ⑨ 已判过的另一本账, 不是这一条要答的。
    """
    v, n, _d = frezobj_add_one(ser, oad, prd, dep, mod=mod, chip=chip, wait=wait, tag=tag)
    if v != "PASS":
        return False, "写间隔 %d 没被收下(%s)" % (prd, n)
    e = _minfrez_store_one(ser, mod, tag=(tag or "") + "_设%d后" % prd)
    if not e:
        return None, "写间隔 %d 被收下了, 但回读该通道的存储信息没读到 ⇒ 这一条没做成" % prd
    if e.get("prd") != prd:
        return False, "写间隔 %d 被收下, 但回读到的间隔是 %s ⇒ 收下了没落库" % (prd, e.get("prd"))
    return True, "写间隔 %d 被收下且回读命中(深度=%s 记录长=%s)" % (prd, e.get("depth"), e.get("size"))




def minfrez_restore_channel(ser, prd, dep, mod=0, oads=None, chip=None, wait=3.0, tag="", public_only=False):
    """把 `mod` 号分钟通道按出厂那 18 个关联对象重建(间隔 `prd` / 深度 `dep`), 再回读证实
    → `(ok, detail)`。本函数自打印。

    先删空再逐条加回来: 已配通道那一组坎(`:12728-12730`)会挡住第一条, 所以删空是这一步的一部分。
    判过 = 18 条全被收下 **且** 回读到的 (间隔, 深度) 就是 (出厂的 `prd`, `dep`)。
    ⚠ 这是 `_test_4_2` 的 ⑫ 动过通道配置之后的还原动作, 不是通用配置工具 —— 对象表来自
      `MINFREZ_ROW_OADS`(由 `FREZOBJ_SPEC[1]` 推出), 改了那张表这里跟着改。
    """
    oads = tuple(oads or MINFREZ_ROW_OADS)
    v, w = minfrez_clear_channel(ser, oads, mod=mod, chip=chip, wait=wait,
                                 tag=(tag or "") + "_删空", public_only=public_only)
    if v is not True:
        return None, "重建前没能把该通道删空(%s) ⇒ 没重建, 这一条没做成" % w
    for oad in oads:
        v2, n2, _d = frezobj_add_one(ser, oad, prd, dep, mod=mod, chip=chip, wait=wait, tag=tag)
        if v2 != "PASS":
            return False, "按出厂重建时加 %s 没被收下(%s) ⇒ 该通道没还原" % (oad, n2)
    if public_only:
        from application.services_debug.frez_common import freeze_config
        try:
            current = freeze_config(ser, _chip_name(chip), 2)
        except Exception as exc:
            return None, "重建后公开冻结配置读取失败：%s" % exc
        actual = [(p, o, d) for p, o, d in current
                  if ((int(o[4:6], 16) >> 5) == int(mod))]
        want = sorted((prd, oad, dep) for oad in oads)
        got = sorted(actual)
        if got != want:
            return False, "公开配置回读不符：%s" % actual
        return True, "公开配置重建 %d 条，回读 间隔=%s 深度=%s" % (len(actual), prd, dep)
    e = _minfrez_store_one(ser, mod, tag=(tag or "") + "_重建后")
    if not e:
        return None, "重建的 %d 条都被收下了, 但回读该通道的存储信息没读到 ⇒ 这一条没做成" % len(oads)
    if (e.get("prd"), e.get("depth")) != (prd, dep):
        return False, ("重建的 %d 条都被收下了, 但回读是 间隔=%s 深度=%s(要 %s / %s) ⇒ 没还原"
                       % (len(oads), e.get("prd"), e.get("depth"), prd, dep))
    return True, "按出厂重建 %d 条, 回读 间隔=%s 深度=%s 记录长=%s" \
                 % (len(oads), e.get("prd"), e.get("depth"), e.get("size"))
