# -*- coding: utf-8 -*-
"""clear_event —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog
from common.gdbvalue import gdb_ints

import meterlib.p645 as _defs_p645

# 本模块使用的混测布局、样例、等待参数；从旧工程画像迁入，数值保留。
CLR_EV_ER_PSWD = 0x02

CLR_EV_ER_D0D1 = 0x01

CLR_EV_ST_PSWD = 1 << CLR_EV_ER_PSWD

CLR_EV_ST_D0D1 = 1 << CLR_EV_ER_D0D1

CLR_EV_CMD_OK = 0x9B

CLR_EV_CMD_ERR = 0xDB

CLR_EV_ID_PRG = 0x12

CLR_EV_ID_CLR = 0x15

CLR_EV_IDX_DIS = (18, 19, 20, 21)

CLR_EV_BPT_STORE = ("DLT645App.c", 3399)

CLR_EV_BPT_GATE = ("DLT645App.c", 3317)

CLR_EV_VARS_DIS = tuple("pFrame[%d]" % i for i in CLR_EV_IDX_DIS)

from meterlib.transport import exchange_bytes

from common import judge

from meterlib.p645 import decode_645_reply, frame_645
from application.services_debug.commands import CLEAR_EVENT_DATA, event_advanced, send
from common.judge import rec



# ==================== 5-5『事件清零』判据与证据(2026-09-11 建) ====================

#   只清指定块或全清与帧标识一致; 永久记录保留且新增一条; 无权限被拒(返回拒绝且原事件未动)。
#
# ---- 源码口径(Application/DLT645App.c `CMD_ClearEvent`, 2026-09-11 逐行核过) ----
#   · 命令判定(:3313-3318): 简单路径须 `LEN==0x0C` 且 `DI0==0x02` 且 `Is_EnablePrg()==TRUE`,
#     否则 `return ER_PSWD`。⚠ **这一处 return 与 LEN/DI0 两处共用同一出口** —— 反汇编实测
#     三条路都跳到 0x36482(`movs r0,#2`), 所以"停在 ER_PSWD 出口"不能单独区分是哪一条不满足;
#     本次发的是标准 LEN=0x0C/DI0=0x02 帧, 于是到达该出口只能是非编程态判定 —— 但要**明说**。
#   · :3321 `if (dis != 0xFFFFFFFF) return ER_D0D1;` —— **无条件**, 在查表(:3328)之前, 且**在
#     if/else 之外** ⇒ **两条路(简单 + 远程)都过它**。远程路 :3309 `Copy_Data(DAT4,DAT12,4)` 先把
#     解密后的标识搬进 DAT4, :3320 仍从 DAT4 取 dis ⇒ 照样撞这句。**结论: 部分清整条是死代码**,
#     不是"本台缺通道"(2026-09-11 订正, 见 ⑤ 的 unprovable 声明)。
#   · :3349 `Clear_RecdData(ID_AllEvent)` → Platform/RecdData.c:801-804 把 EEPROM
#     `[IE_RecdStr, IE_ClrEvent)` 整段写 0 ⇒ **清掉全部事件块**; 而 ID_ClrEvent(事件清零, 枚举 90)/
#     ID_ClrMeter 两条记录在区界**之外** ⇒ 天然保留(RecdData.h:113 注释: ID_ClrEvent 必须倒数第二,
#     "要清掉的事件都在它前面") ⇒ 这就是判据③b"永久记录保留"的**结构**依据, 不是表态断言。
#   · :3392-3393 全清支把帧内标识**归一化**为 `0x43000500`(698 事件起始化 OAD)后才落库。
#   · :3399 `Recd_ClrEvent(&pFrame[DAT4], &pFrame[DAT0])` → TaskRecord.c:941 落 14B 记录
#     (发生时刻.6 + 操作者代码.4 + **数据标识码.4**), 标识码取的就是 DAT4..DAT7。
#
# 帧偏移(DLT645App.c:44-88 的 enum, 2026-09-11 核对):
#   STR1=0 ADR0..5 CMD=8 LEN=9 DI0=10 DI1..3 DAT0=14 … **DAT4=18** DAT5=19 DAT6=20 DAT7=21
#   ⇒ 帧内标识 = `pFrame[18..21]` 小端; 操作者 = `pFrame[14..17]`。这正是规格「帧 index18-21」的来处。
CLR_EV_DIS_ALL = _defs_p645.CLR_EV_DIS_ALL


CLR_EV_DIS_SAVED = _defs_p645.CLR_EV_DIS_SAVED


CLR_EV_DIS_PART = _defs_p645.CLR_EV_DIS_PART




























_CLR_EV_FALSIFY = {
    "①": "固件把全清也判成无权限/参数错 ⇒ 回 0xDB 或 0xD4 而不是 0x9B, 且 :3399 根本不会被执行",
    "②": "若 :3392-3393 的归一化没执行 ⇒ 读到 0xFFFFFFFF(帧内原值); 若改写成别的值 ⇒ 读到那个值",
    "③a": "全清不抹事件块(只清了个别块, 或 Clear_RecdData 的实现只写自己那一块) ⇒ 清前写下的『编程』记录还在",
    "③b": "『事件清零』记录自己被清掉(NUM_ClrEvent=0 或区界算错 ⇒ ID_ClrEvent 落在被抹区间内), "
           "或受理了却没落新记录(Recd_ClrEvent 的判定没走通)",
    "④a": "非编程态也放行(判定失效/Is_EnablePrg 恒真) ⇒ 应答 0x9B 而不是 0xDB, 或状态字节不是 0x04",
    "④b": "被拒前已经动过记录库(拒之前先清) ⇒ 『事件清零』记录的时刻/序号会变",
}




def clear_event_criteria():
    """5-5 的**预设条目**。测试前定死, 证据照它认领。

    ⚠ ⑤ 声明 `unprovable`, 且理由比"本台缺通道"更硬 —— **固件结构性封死**(2026-09-11 逐行核过,
      订正了本文件先前那句错误的归因): :3321 的 `if (dis != 0xFFFFFFFF) return ER_D0D1;` 在 if/else
      **之外**、一层缩进、无 #ifdef 包着 ⇒ **两条路都得过它**; 远程路(LEN==0x1C)在 :3309 先
      `Copy_Data(&pFrame[DAT4], &pFrame[DAT12], 4)`(`Copy_Data(pDest,pSour,len)` ⇒ 把 DAT12 拷进
      DAT4), :3320 照样从 DAT4 取 `dis`, **还是撞 :3321**。于是任何 645 帧下 `dis` 只能是 0xFFFFFFFF,
      表里的部分清分支与 :3337 的 style 判定**全是死代码** —— 密钥/认证/加密机都改变不了。
      实测复核(「先证能力再改判据」): 发 0x033000FF 得 0xDB + 状态字节 0x02=ER_D0D1。
      ⚠ 698 侧**不是同一件事**: `430005 事件起始化`(DLT698App.c:11347)同为无条件全清;
      另一条 OMD `way==1`(:11410-11428)是按**记录对象**逐个清(粒度 OAD、且显式跳过 ID_ClrMeter),
      与 645 的 4B 标识不是同一条判据。
    """
    return {
        "①": "编程态发 645 0x1B 全清(帧内标识 0xFFFFFFFF)被受理(应答 0x9B 且数据域长 0)",
        "②": "落库标识与固件口径一致: :3392-3393 把全清标识归一为 0x43000500 后交 Recd_ClrEvent(:3399)",
        "③a": "全清抹掉事件块: 清前写下的『编程』记录(0x12)清后消失",
        "③b": "永久『事件清零』记录在区界之外 ⇒ 保留且新增一条(发生时刻推进)",
        "④a": "非编程态被拒: 应答 0xDB 且错误状态字节 0x04(= 1<<ER_PSWD, DLT645Link.c:519)",
        "④b": "被拒时原事件未动(『事件清零』记录的时刻/序号一字未变)",
        "⑤": {"text": "按标识部分清(如 0x033000FF)只清该块、其余不动",
               "unprovable": "**固件结构性封死**(2026-09-11 订正 —— 早先记作『本台缺远程/加密通道』, "
                             "那是把结论说轻了): :3321 的条件句 `if (dis != 0xFFFFFFFF) return ER_D0D1;` "
                             "在 if/else **之外**、一层缩进、无 #ifdef ⇒ **两条路都得过它**。"
                             "远程路(LEN==0x1C 且 DI0==0x98)在 :3309 先 "
                             "`Copy_Data(&pFrame[DAT4], &pFrame[DAT12], 4)`(`Copy_Data(pDest,pSour,len)` "
                             "⇒ 把 DAT12 拷进 DAT4), :3320 照样从 DAT4 取 dis, **还是撞 :3321**。"
                             "⇒ 任何 645 帧下 dis 只能是 0xFFFFFFFF: 表里 0x031100FF/0x033000FF/0x033014FF/"
                             "0x033500FF/0x033600FF 那些分支、以及 :3337 按 style 拦费率时段/阶梯/插卡事件的"
                             "那道判定,**全是死代码**; 密钥、安全认证、加密机都改变不了这件事。"
                             "要证须**改固件**(把那句挪进 else 支, 或让远程路按 DAT12 的标识放行)。"
                             "⚠ 698 侧不是同一件事: `430005 事件起始化`(DLT698App.c:11347)同为无条件全清; "
                             "另一条 OMD way==1(:11410-11428)是按**记录对象**逐个清(粒度是 OAD、且显式跳过 "
                             "ID_ClrMeter), 与 645 的 4B 标识不是同一条判据。"},
        "⑥a": "645 0x19 清最大需量 受理后, 管理芯内当前的需量及发生时间被清空(规范 6-3 需量清零第 1 条)",
        "⑥b": "每次需量清零落一条记录: 该口总次数 +1、最近 10 次时刻可读(规范 5-5 事件清零第 1 条)",
    }




def clr_event_send(ser, wait=2.5, dis=None, quiet=False):
    """发 645 0x1B 事件清零 → `{cmd, err, rx, tx, dis}`。**不判**(判定在证据积木里, 免得两套口径)。

    打印: 传输层的帧行(收/发各一行, `exchange_bytes` 自带)+ 本函数的一行操作头 —— 判定留白, 由 `clr_event_*_evidence` 给。
    dis=None  → 发目录里那条全清帧(`645.clear.event`, 帧内标识 0xFFFFFFFF) —— 走 `send()` 的
                单一组帧点, 免得在库里再拼一遍(`_json=True` 只压它的自判自印, 帧行照出)。
    dis=0x... → 组一条**只换标识**的同形帧(`DAT4..DAT7` = dis 小端), 供"部分清"的负向复核用。
    err = 645 异常应答的状态字节(0xD4/0xDB 才有; 已由 `decode_645_reply` 解掉 +0x33)。
    """
    if dis is None:
        if not quiet:
            runlog.emit("text", "\n== 5-5 发送 645 0x1B 事件清零 | 帧内标识 = 0x%08X(全清) ==" % CLR_EV_DIS_ALL, channel='A')
        res = send("645.clear.event", wait=wait, _json=True, ser_shared=ser)
        rx_hex, tx = res.get("rx") or "", res.get("tx") or ""
        rx = bytes.fromhex(rx_hex.replace(" ", ""))
    else:
        if not quiet:
            runlog.emit("text", "\n== 5-5 发送 645 0x1B 事件清零 | 帧内标识 = 0x%08X(按标识部分清) ==" % int(dis), channel='A')
        data = bytearray(CLEAR_EVENT_DATA)
        data[8:12] = int(dis).to_bytes(4, "little")     # CLEAR_EVENT_DATA[8:12] = DAT4..DAT7
        frame = frame_645(0x1B, bytes(data), addr=_defs_p645.table_address())
        rx = exchange_bytes(ser, frame, wait=wait, tag='clr_ev_dis%08X' % dis, peer='管理芯', what='0x1B 事件清零 帧内标识=0x%08X(按标识部分清) 原始应答' % int(dis))
        tx = frame.hex(" ").upper()
    cmd, seg, _note = decode_645_reply(rx)
    err = seg[0] if (seg and cmd in (0xD4, 0xDB)) else None
    return {"cmd": cmd, "err": err, "rx": rx.hex(" ").upper(), "tx": tx, "dis": dis}




def clr_event_dis_read(vals):
    """断点读回的 `pFrame[18..21]` → `(dis, 文本)`; 拼不成(缺字节/读不到)回 `(None, 原因)`。

    小端: `pFrame[18] | [19]<<8 | [20]<<16 | [21]<<24`(与固件 :3320 那行同序)。
    `gdb_ints` 归一出整数(它认 `0x..`/十进制/`15 '\\017'`, 并把 `<optimized out>`/`No symbol`
    归成空 ⇒ 这里读不到就返回 None, **不猜 0**) —— 与 3-2 的 `swTime`/`g_RatePara` 同一招。
    """
    out, raw = 0, []
    for i in (0, 1, 2, 3):
        e = "pFrame[%d]" % CLR_EV_IDX_DIS[i]
        got = gdb_ints(vals.get(e))
        if not got:
            return None, "%s 没读回(值=%r)" % (e, vals.get(e))
        n = got[0] & 0xFF
        out |= n << (8 * i)
        raw.append("%02X" % n)
    return out, "pFrame[18..21]=%s → 0x%08X" % (" ".join(raw), out)




def clr_event_accept_evidence(trig_r, tag=""):
    """5-5 判据① → rec: 全清帧被**受理**(应答 0x9B 且数据域长 0, 即无异常状态字节)。

    吃的是 `GD.trigger` 的**整份返回**(库认识自己的返回结构; 与 5-4 的 `clear_library_evidence`
    吃 `id` 原文同一处分寸): 串口观测的读数在 `result`(= `clr_event_send` 的 dict), 断点观测的在
    `hit`/`vars`。本块**只看串口那一半** —— "表受理了没有"本就属对外行为。
    无 `result`(触发器抛错)= 没做成 ⇒ `ok=None`, 不写"通过"。
    """
    bad = _CLR_EV_FALSIFY["①"]
    nm = tag or "全清受理(645 0x1B 应答)"
    r = (trig_r or {}).get("result")
    if not isinstance(r, dict):
        return rec(nm, None, "这一次没有串口读数(触发器抛错: %r) —— 未证"
                   % ((trig_r or {}).get("error"),), crit="①", falsify=bad)
    cmd, err = r.get("cmd"), r.get("err")
    if cmd == CLR_EV_CMD_OK:
        return rec(nm, True, "应答 0x%02X 且数据域长 0(无异常状态字节) —— 受理" % cmd,
                   crit="①", falsify=bad)
    if cmd is None:
        return rec(nm, None, "无 645 应答帧(表没回; RX=%s) —— 未证" % r.get("rx"),
                   crit="①", falsify=bad)
    return rec(nm, False, "应答 0x%02X + 异常状态字节 %s, 期望 0x%02X —— 未受理"
               % (cmd, ("0x%02X" % err) if err is not None else "(无)", CLR_EV_CMD_OK),
               crit="①", falsify=bad)




def clr_event_id_evidence(trig_r, tag=""):
    """5-5 判据② → rec: 断点停在 :3399 读到的**落库标识**是否 == 固件归一化值 0x43000500。

    这是「与帧标识一致」的**白盒那一半**, 比串口读回强在: 串口只能读回"记录落没落", 读不到固件
    **交给落库函数的那个 4B 标识**(记录里的标识码列要另配 RCSD 才读得到, 本台未校准)。
    吃 `GD.trigger` 的整份返回; `hit is None` ⇒ 没命中/没接 J-Link ⇒ `ok=None`(没做成), **不写"通过"**。
    """
    bad = _CLR_EV_FALSIFY["②"]
    nm = tag or "落库标识(:3399 Recd_ClrEvent 实参)"
    hit, vals = (trig_r or {}).get("hit"), ((trig_r or {}).get("vars") or {})
    if hit is None:
        return rec(nm, None, "断点没命中 / 没接 J-Link ⇒ 落库入参未取证", crit="②",
                   obs=judge.DEBUG, falsify=bad)
    dis, txt = clr_event_dis_read(vals or {})
    if dis is None:
        return rec(nm, None, "命中了但标识读不回: %s" % txt, crit="②", obs=judge.DEBUG, falsify=bad)
    if dis == CLR_EV_DIS_SAVED:
        return rec(nm, True, "%s == 0x%08X(帧内 0x%08X 经 :3392-3393 归一) —— 落库标识与固件口径一致"
                   % (txt, CLR_EV_DIS_SAVED, CLR_EV_DIS_ALL), crit="②", obs=judge.DEBUG, falsify=bad)
    if dis == CLR_EV_DIS_ALL:
        return rec(nm, False, "%s == 0x%08X = **帧内原值** —— 归一化(:3392-3393)没执行, 报代码侧"
                   % (txt, CLR_EV_DIS_ALL), crit="②", obs=judge.DEBUG, falsify=bad)
    return rec(nm, False, "%s == 0x%08X, 既不是归一值 0x%08X 也不是帧内值 0x%08X —— 标识被改错, 报代码侧"
               % (txt, dis, CLR_EV_DIS_SAVED, CLR_EV_DIS_ALL), crit="②", obs=judge.DEBUG, falsify=bad)




def clr_event_block_evidence(pre_prg, post_prg, tag=""):
    """5-5 判据③a → rec: 全清**抹掉事件块**没有 —— 用清前**种下的**『编程』记录当要读的那一条。

    为什么要种: 本台事件库可能本就是空的, 空 → 空**与**"清了"长得一模一样(假通过)。所以前置
    用 `billday_rw_roundtrip` 写一次参量(自带恢复 ⇒ 表无净变, 但固件必落一条 645 编程记录),
    那一次既是"要读的那一条"又是它的**前提自证**。种不进去 ⇒ `ok=None`(没做成), 不写"通过"。
    """
    bad = _CLR_EV_FALSIFY["③a"]
    nm = tag or "全清抹掉事件块(编程记录为要读的那一条)"
    s0, s1 = (pre_prg or {}).get("seq"), (post_prg or {}).get("seq")
    if s0 is None:
        return rec(nm, None, "清前种不下『编程』记录(基线为空)⇒ 清后为空没有区分力, 本条未证",
                   crit="③a", falsify=bad)
    if s1 is None:
        return rec(nm, True, "清前『编程』记录 序号=%s、时刻=%s → 清后无记录 —— 事件块被抹"
                   % (s0, (pre_prg or {}).get("ts")), crit="③a", falsify=bad)
    return rec(nm, False, "清前『编程』记录 序号=%s → 清后 **还在** 序号=%s(时刻=%s) —— 全清没抹到该块, "
               "报代码侧(:3349 Clear_RecdData(ID_AllEvent) 的区界或实现不符)"
               % (s0, s1, (post_prg or {}).get("ts")), crit="③a", falsify=bad)




def clr_event_keep_evidence(pre_ev, post_ev, t0=None, tag=""):
    """5-5 判据③b → rec: 永久『事件清零』记录**保留且新增一条**。

    复用 `event_advanced`(它已把"前条读不到(库刚被清)"当正常, 判"本次触发落了新记录")。
    与 ③a 合起来才是完整的「它被清、我留下」——单看本条会让"什么都没清"也通过。
    时刻下界 `t0` 取触发前表钟 ⇒ 挡住"读到的是库里的旧记录"。
    """
    bad = _CLR_EV_FALSIFY["③b"]
    nm = tag or "永久『事件清零』记录保留且新增"
    ok, why = event_advanced(post_ev, pre=pre_ev, not_before=t0)
    if ok is None:
        return rec(nm, None, "%s —— 本条未证" % why, crit="③b", falsify=bad)
    if ok:
        # ⚠ `event_advanced` 的 `why` **自己就带**「前=… 后=…」 —— 别再前缀一次(会印成
        #   「前=(无记录) 后=前=(无记录) 后=…」, 2026-09-11 自检输出里当场看见)。
        return rec(nm, True, why, crit="③b", falsify=bad)
    return rec(nm, False, "%s —— 全清把『事件清零』记录自己也抹了, 或受理了却没落新记录, 报代码侧" % why,
               crit="③b", falsify=bad)




def clr_event_reject_evidence(rej, pre_ev, post_ev, tag=""):
    """5-5 判据④a/④b → (rec, rec): 非编程态被拒(错状态字节=1<<ER_PSWD) **且** 原事件未动。

    两半**必须同挂**, 且 ④b 的"未动"要拿 ④a 的"被拒"当前提 —— 只发"记录没变"是空话(没触发的动作不会造成状态, 证不了任何事): 固件若**根本没回拒**而是安静地没清, ④b 照样绿。故 ④a 不成立时 ④b 记
    `ok=None`(没测成), 不记 True。
    """
    bad_a, bad_b = _CLR_EV_FALSIFY["④a"], _CLR_EV_FALSIFY["④b"]
    cmd, err = (rej or {}).get("cmd"), (rej or {}).get("err")
    rej_ok = (cmd == CLR_EV_CMD_ERR and err == CLR_EV_ST_PSWD)
    if cmd is None:
        rec_a = rec("非编程态被拒(645 应答)", None, "无 645 应答帧(表没回) —— 未证", crit="④a", falsify=bad_a)
    elif cmd == CLR_EV_CMD_OK:
        rec_a = rec("非编程态被拒(645 应答)", False,
                    "应答 0x9B = **受理**了 —— 非编程态也放行 ⇒ 判定失效, 报代码侧", crit="④a", falsify=bad_a)
    elif rej_ok:
        rec_a = rec("非编程态被拒(645 应答)", True,
                    "应答 0x%02X + 状态字节 0x%02X = 1<<ER_PSWD(DLT645App.c:3317 那处 return ER_PSWD) "
                    "⇒ 拒在 :3313-3318 命令判定" % (cmd, err), crit="④a", falsify=bad_a)
    else:
        rec_a = rec("非编程态被拒(645 应答)", False,
                    "应答 0x%02X + 状态字节 %s, 期望 0x%02X/0x%02X(=1<<ER_PSWD) —— 拒的理由不是『未授权』"
                    % (cmd, ("0x%02X" % err) if err is not None else "(无)", CLR_EV_CMD_ERR,
                       CLR_EV_ST_PSWD), crit="④a", falsify=bad_a)
    s0, s1 = (pre_ev or {}).get("seq"), (post_ev or {}).get("seq")
    t0, t1 = (pre_ev or {}).get("ts"), (post_ev or {}).get("ts")
    if not rej_ok:
        rec_b = rec("被拒时原事件未动", None,
                    "前置(被拒)没成立 ⇒ 『原事件未动』无从谈起(没触发的动作不会造成状态, 证不了任何事); "
                    "本次读得 前=(%s,%s) 后=(%s,%s)" % (s0, t0, s1, t1), crit="④b", falsify=bad_b)
    elif (s0, t0) == (None, None) and (s1, t1) == (None, None):
        # ⚠ 防假通过: 两次都**读不回**时 (None,None)==(None,None) 也成立 —— 若不加这一支,
        #   "表没答"会被记成"记录一字未变"。与 4-6/3-2 那些"读到栈垃圾"同类的静默假通过。
        rec_b = rec("被拒时原事件未动", None,
                    "两次都读不回『事件清零』记录(表没答/记录读被拒) ⇒ 『未动』无从比对 —— 未证",
                    crit="④b", falsify=bad_b)
    elif (s0, t0) == (s1, t1):
        rec_b = rec("被拒时原事件未动", True, "『事件清零』记录 序号=%s 时刻=%s 前后一字未变" % (s0, t0),
                    crit="④b", falsify=bad_b)
    else:
        rec_b = rec("被拒时原事件未动", False,
                    "被拒了但记录动了: 前=(%s,%s) → 后=(%s,%s) —— 拒之前先清过, 报代码侧"
                    % (s0, t0, s1, t1), crit="④b", falsify=bad_b)
    return rec_a, rec_b




def clr_event_gate_evidence(trig_r, tag=""):
    """旁证(不认领条目): 那一次**真的停在了** :3317 的 ER_PSWD 出口 —— 给 ④a 的串口结论配一次白盒落点。

    ⚠ **crit=None 是刻意的, 不是漏填**: 0x36482 这个出口被**三条路共用**(LEN!=0x0C / DI0!=0x02 /
    Is_EnablePrg 为假 —— 反汇编实测 0x3646e-0x36482 三段全跳到它), 所以"停在这儿"本身**证不了**
    是哪一条不满足, 答不出 falsify ⇒ 按 common/judge.py 的口径不算证据。它证的是"拒**不是**发生在
    更早的调度层, 而是发生在 CMD_ClearEvent 自己的判定里" —— 有用的一步, 但不够格认领条目。
    ④a 的认领只在串口那半(异常状态字节 0x04 = 1<<ER_PSWD)。
    (本帧 LEN=0x0C / DI0=0x02 已固定, 另两条不满足不了 ⇒ 实际只剩 Is_EnablePrg 一条, 但这属推理,
     不是读数, 所以仍旧只作旁证。)

    ⚠ **没命中记 `ok=None`, 不许记 False**: `judge.decide` 的 `bad` 是**全量记录**扫 `ok is False`
    (不看 crit/falsify), 于是任何一条 ok=False 都会把整轮判成「失败」。而"这个旁证没取到"是**没做成**
    (没接 J-Link / 拒发生在别处), 不是"固件不对" —— 记 False 就成了拿旁证给固件定罪。
    """
    hit, vals = (trig_r or {}).get("hit"), ((trig_r or {}).get("vars") or {})
    if hit is None:
        return rec(tag or "旁证 拒在 CMD_ClearEvent 的命令判定(:3317 ER_PSWD 出口)", None,
                   "没命中 —— 拒可能发生在更早的调度层, 或断点没下上/没接 J-Link(未取到, 不判不下)",
                   crit=None, falsify=None)
    # 停住时读这一帧自己的 LEN/DI0 —— 它们把"三条路共用同一个出口"这个不确定性**收窄掉**:
    # 若读到 LEN==0x0C 且 DI0==0x02, 那么没满足的就只剩 Is_EnablePrg 一条(另外两条已被读数排除)。
    # 这一步才是这条旁证真正的分辨力所在; 只报"停在某个地址"等于什么都没说。
    ln = gdb_ints(vals.get("pFrame[9]"))
    d0 = gdb_ints(vals.get("pFrame[10]"))
    ln = (ln[0] & 0xFF) if ln else None
    d0 = (d0[0] & 0xFF) if d0 else None
    if ln == 0x0C and d0 == 0x02:
        return rec(tag or "旁证 拒在 CMD_ClearEvent 的命令判定(:3317 ER_PSWD 出口)", True,
                   "停在 %s; 且读得帧内 LEN=0x0C、DI0=0x02 ⇒ 另两条(长度/子命令)排除了, "
                   "这个出口只能是 Is_EnablePrg()==FALSE 落下来的" % hit.where(),
                   crit=None, falsify=None)
    return rec(tag or "旁证 拒在 CMD_ClearEvent 的命令判定(:3317 ER_PSWD 出口)", None,
               "停在 %s, 但帧内 LEN=%s、DI0=%s(期望 0x0C/0x02)未读回或不符 ⇒ "
               "分不清是哪一条判定落的(未取到, 不判不下)"
               % (hit.where(), ("0x%02X" % ln) if ln is not None else "读不到",
                  ("0x%02X" % d0) if d0 is not None else "读不到"),
               crit=None, falsify=None)




def clr_event_partial_probe(ser, wait=2.5, dis=None):
    """旁证(不认领条目): 按标识部分清在该台面**被 :3323 拒** —— 给 ⑤ 的 unprovable 提供实测支撑。

    「先证能力再改判据」: 说"本台做不到"之前, 先把那个动作真发一遍。期望 0xDB + 状态字节 0x02
    (=1<<ER_D0D1, 即 `dis != 0xFFFFFFFF` 那道无条件判)。
    `crit=None` —— ⑤ 已声明 unprovable ⇒ **不许有认领者**(既说"证不了"又说"证到了"是两套话)。
    """
    dis = CLR_EV_DIS_PART if dis is None else dis
    r = clr_event_send(ser, wait=wait, dis=dis)
    cmd, err = r["cmd"], r["err"]
    ok = (cmd == CLR_EV_CMD_ERR and err == CLR_EV_ST_D0D1)
    return rec("旁证 部分标识 0x%08X 被拒(⑤ 的实测支撑)" % dis, True if ok else None,
               "应答 0x%02X + 状态字节 %s(期望 0x%02X = 1<<ER_D0D1, 出自 :3323 无条件判)"
               % (cmd if cmd is not None else -1,
                  ("0x%02X" % err) if err is not None else "(无)", CLR_EV_ST_D0D1),
               crit=None, falsify=None)
