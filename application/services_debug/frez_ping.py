# -*- coding: utf-8 -*-
"""frez_ping —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog
from common.snapdiff import snap_diff
from meterlib.p698 import FREEZE_SUBCLASS_IMMEDIATE
from application import objects as _objects698


# 本模块使用的混测布局、样例、等待参数；从旧工程画像迁入，数值保留。
PING_BLOCK_NAMES = ("s_stFrzStorageInfo", "g_FrezAdr", "g_FrezNum", "g_FrezLen")

PING_SNAP_CLAMP = 128

PING_FRAME = "698.action.freeze.immed"

PING_SETTLE = 4.0


import time

from application.services_debug import watch
from application.services_debug.commands import read_freeze_row, send
from application.services_debug.energy import _rec_bag, _rec_close
from application.services_debug.frez_year import rec_advanced, rec_row_txt



# ============================ AA80 冻结打点(4-1 瞬时冻结的**佐证观测**) ============================
# 它证的是**另一件事**: 「AA80 内存 diff」与「698 读回」两条**互相独立**的证据同向 ⇒ "冻结落了库"
# 这件事不依赖 IAR 断点。4-1 的判据要 IAR 侧看 `Save_FrezData` 的局部量那一半。
# ⚠ AA80 快照全程不停核: 没有"停住 → 8s 看门狗复位"那个坑。




FREEZE_SUBCLASS_IMMEDIATE = FREEZE_SUBCLASS_IMMEDIATE








_PING_FALSIFY = {
    "①": "冻结只落 EEPROM/外部 Flash 而不动 RAM 那一份 ⇒ 冻结存储信息区前后一个字节都不变"
         "(若本台如此, 这条佐证观测作废, 只能回到 IAR 断点看 `Save_FrezData`)",
    "②": "广播瞬时冻结被静默丢弃(安全判定没过 / 广播地址不匹配 / 该子类没有存储位) ⇒ 记录序号与时标都不动",
}




def aa80_freeze_ping_criteria():
    """4-1「瞬时冻结」的**佐证观测**预设条目(这两条就写在下面)。

    ⚠ 它**不认领 4-1 的判据条目** —— 那要 IAR/断点看 `Save_FrezData`。
      这里是**另一条独立通路**给出的同向证据; 两者同向才谈得上"落库证据成立、不必依赖 IAR"。
    """
    return {
        "①": "AA80 前/后快照 diff: 冻结存储信息区(`g_FrezAdr`/`g_FrezNum`/`g_FrezLen`/"
             "`s_stFrzStorageInfo`)有字节变化",
        "②": "698 GetRequestRecord 子类 0x00 读回: 最新一条的序号或时标相比触发前前移",
    }




# ---- 4-1 的五步: 一步一个积木, 脚本正文一行一步(顺序即步骤, 见 project/tests/_test_4_1_freeze_ping.py) ----
# 读动词(首参 ser)返回数据, 判据动词返回证据记录 —— 与 1-2 段同一形状。
# ⚠ 两条读数里**任一条没读到**(对端一个字节都没回)都记 `ok=None`(没做成), 不许读成
#   "没变化/没推进" —— 那会把一次断链写成固件结论(与 4-7 那条订正同一个口径)。
# ⚠ `falsify=` 在**调用点**逐条写出来(不在助手内部查表): 藏进助手就看不见了,
#   那会让"答不出 falsify 的证据"看起来像写过 (4-7 的 add 同此)。


def aa80_freeze_ping_intro():
    """第一步 · 开场: 本段在证什么 / 中间那一次是什么动作 —— 只打印, 不判。"""
    runlog.emit("text", "\n===== AA80 冻结打点(4-1 佐证): 前快照 → 广播瞬时冻结 → 后快照 + 698 读回 =====", channel='A')




def _ping_blocks(blocks=None):
    """本段的块表: 不给就用 `PING_BLOCK_NAMES`(名字 → 地址由画像解析; 脚本不摸硬地址)。"""
    return list(blocks or watch.named_blocks(*PING_BLOCK_NAMES, clamp=PING_SNAP_CLAMP))




def aa80_freeze_ping_pre(ser, blocks=None, *, subclass=FREEZE_SUBCLASS_IMMEDIATE, wait=4.0):
    """第二步 · 前快照 + 读回: AA80 直读冻结存储信息区, 再 698 读回最新一条。返回 `(pre, r_pre)`。"""
    blocks = _ping_blocks(blocks)
    runlog.emit("text", "\n[1] 前快照 + 读回 ...", channel='A')
    pre = watch.aa80_ram_snapshots(ser, blocks, tag="pre")
    r_pre = read_freeze_row(ser, subclass, 1, wait=wait)
    return pre, r_pre




def aa80_freeze_ping_broadcast(ser, *, frame=PING_FRAME, wait=4.0, settle=PING_SETTLE):
    """第三步 · 触发(**写动作**): 698 广播瞬时冻结 ⇒ 表里新增 1 条记录。"""
    runlog.emit("text", "\n[2] 698 广播瞬时冻结(%s, **写动作**: 新增 1 条)" % frame, channel='A')
    res = send(frame, ser_shared=ser, wait=wait)
    runlog.emit("text", "   verdict=%s reason=%s" % (res.get("verdict"), res.get("reason", "")), channel='A')
    if settle:
        time.sleep(settle)
    return res




def aa80_freeze_ping_post(ser, blocks=None):
    """第四步 · 后快照: AA80 直读同一批块(与第二步那份逐块比)。"""
    runlog.emit("text", "\n[3] 后快照 + diff ...", channel='A')
    return watch.aa80_ram_snapshots(ser, _ping_blocks(blocks), tag="post")




def aa80_freeze_ping_readback(ser, *, subclass=FREEZE_SUBCLASS_IMMEDIATE, wait=4.0):
    """第五步 · 再读回: 698 GetRequestRecord 读最新一条(与触发前那条对拍)。"""
    runlog.emit("text", "\n[4] GetRequestRecord 子类 0x%02X 读回 ..." % subclass, channel='A')
    return read_freeze_row(ser, subclass, 1, wait=wait)




def aa80_freeze_ping_diff(pre, post, blocks=None):
    """第六步 · ① 判定: 冻结存储信息区前后有无字节变化。返回 `(recs, chg)`。

    `chg` 三态: `True` 有变化 / `False` 无变化 / `None` **读不到**。**前后两块都读到**才算做成
    —— 有块无应答时记未证, 不许读成"没变化"(那是把一次断链写成固件结论)。
    """
    blocks = _ping_blocks(blocks)
    recs, why, add = _rec_bag()
    changed = snap_diff(pre, post, blocks)
    both_read = all(pre.get(n) is not None for n, _a, _l in blocks) \
        and all(post.get(n) is not None for n, _a, _l in blocks)
    chg = (True if changed else False) if both_read else None
    detail = ("有变化" if changed else "无变化(前后逐块比过)") if both_read \
        else "前后快照有块读不到(无应答) ⇒ 这一次没读到, 不是『没变化』"
    runlog.emit("text", "   AA80 前后逐块比: %s" % detail, channel='A')
    add("① AA80 冻结存储信息区前后有字节变化", chg, detail,
        crit="①", falsify=_PING_FALSIFY["①"])
    return _rec_close(recs, why), chg




def aa80_freeze_ping_advanced(r_pre, r_post, chg=None):
    """第七步 · ② 判定: 读回的最新一条序号/时标相比触发前推进。

    三态助手 `rec_advanced`: 序号不同 / 由无记录变有 / 比不出来(记未证)。
    `chg` 只用来把 ① 那一格的读数并进收尾那行, 不参与本条的判定。
    """
    recs, why, add = _rec_bag()
    adv = rec_advanced(r_pre, r_post)
    runlog.emit("text", "      AA80 diff=%s; 协议 seq 前=%s 后=%s"
          % (chg if chg is not None else "读不到",
             (r_pre or {}).get("seq"), (r_post or {}).get("seq")), channel='A')
    add("② 698 瞬时冻结读回最新一条推进", adv,
        "前 %s → 后 %s" % (rec_row_txt(r_pre), rec_row_txt(r_post)),
        crit="②", falsify=_PING_FALSIFY["②"])
    return _rec_close(recs, why)
