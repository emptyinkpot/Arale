# -*- coding: utf-8 -*-
"""
cmd_bank.py -- EZ315 管理芯白盒测试「帧资源库 + 用例层 + 发帧 CLI」(AI 侧使用)
位置: E:\\My Work\\MengXi\\帧收发基础
目的: 把所有要发的帧收敛成"数据"(帧是资源, 不是代码)。用户/AI 只需说发哪一帧/跑哪个用例,
     程序从目录选帧、构造、发送、按期望自动判过(PASS/TBD/FAIL), 不再每次临时拼帧改代码;
     回头重测 = 翻库重放, 字节级可复现。
帧来源:
  - SPECS(本文件 Python 目录): 唯一权威. 配方式/参数化帧在此用 p698/p645 构建器定义.
  - 每表 .frames.json(该表环境帧, project/<画像名>.frames.json): 纯静态"已验证帧"在此贴 hex 登记,
      不动 .py. 当前活动表由 project/CURRENT 指到谁, 就合并谁的帧文件. 通用规范帧留 SPECS.
记录读回纪律: 698 冻结/事件记录必须走 GetRequestRecord(服务0x03, OAD属性字节=02),
     普通读(0x01)对记录对象只回空 -> 见 归档/probe_frez_readback.py(已归档) / 经验总结.md.

用法(通常由 Claude 调用, 也可命令行):
    python -m meterlib.cmd_bank list [tag] [--json]        列帧(可按 tag 筛)
    python -m meterlib.cmd_bank search <kw> [--json]       按 id/名/别名/tag/kind/oad/omd/di 搜
    python -m meterlib.cmd_bank show  <id|别名|名字> [--json]
    python -m meterlib.cmd_bank dry   <id|别名|名字> [--json]   离线打印将发帧(不碰串口)
    python -m meterlib.cmd_bank send  <id|别名|名字> [--wait S] [--json]   COM3 发送+自动判过
    python -m meterlib.cmd_bank cases [--json]             列用例
    python -m meterlib.cmd_bank verbs [词] [--json]        列语义动词积木(活查询, 拼脚本用)
    python -m meterlib.cmd_bank plan  [用例id|tag]          打印用例/相关帧
    python -m meterlib.cmd_bank runcase <用例id> [--dry] [--wait S] [--json]  按序执行用例步骤
    python -m meterlib.cmd_bank smoke [--actions] [--raw] [--repeat N] [--wait S] [--json]
        在线冒烟验收: 默认只读+进厂内 电池, 传输层硬判过(0x85/应答尾/DAR),
        全 PASS=>HEALTHY(exit 0). --actions 加发会写冻结记录的瞬时冻结动作;
        --raw 直接走 ctypes RawCom(pyserial 卡死时用); --repeat N 连跑 N 轮.
    选芯(双芯寻址): 698 帧可指定发给管理芯/计量芯(只差 AF 字节, HCS/FCS 自动重算)
        python -m meterlib.cmd_bank dry 698.read.time --chip 计量芯         # 预览改发计量芯(AF=0x15)
        python -m meterlib.cmd_bank send 698.read.freeze.immed_block --chip 计量芯
        --chip 只对 698 帧有效(管理芯/计量芯 或 05/15); 645 无第二芯片, 指定即报错.
        计量芯往返 = 管理芯整帧透传、自己不应答, 计量芯回帧带 AF bit4 由管理芯桥回;
        该往返文档标"尚未实发", 首次打计量芯需实表确认收发形态.
    校时写表钟(动表钟, 需用户确认): SPECS 不再收校时写帧——老三条候选已实测全废,
        统一走 698 Set 40000200→计量芯 语义函数(set_meter_clock_set / settle_across_master);
        负知识归档(工程根 归档/, 2026-09-09 起): 归档/校时旧路_归档.md
中文别名示例: send 总电量 / send 瞬时冻结 / dry 读分钟冻结块 / show 进厂内

帧字段:
  id     稳定名(命令里引用它)
  name   中文用途
  alias  中文别名(可直接当命令参数)
  tags   对应测试子项/场景(plan/search 按此筛选)
  kind   645 | action(698动作) | read(698读/记录读) | raw
  hex    静态已验证整帧 bytes; 或 build=可调用 -> 帧 bytes(配方式, 优先)
  oad/omd/di  698读/698动作/645 的数据对象标记(检索与文档用)
  check  机器判过规则(可选, 未给按 kind 默认): {expect, param, silent_ok, needs_external}
  expect 期望应答文本(人工口径)
  evidence  串口无法单独证明时所需的外部证据(IAR 断点/回读)
  needs_factory 该动作需先 645.factory(进厂内/开盖) 才放行
  note   踩坑/依据
判读词表: PASS=串口层符合期望; TBD=串口不足以判定(需 evidence); FAIL=应答违背期望/无应答

──────────── 本文件结构索引(人/AI 导航用)────────────
分层定位(引擎/数据): 本文件 = 语义层(帧库 + 用例 + CLI + 语义动词, 属"引擎")。
  编解码底子按**协议分家**(一个协议一个文件): p698(build_* 组帧 与 decode_* 拆帧成对 + 698 对象模型/
  记录 OAD)、p645(645 组帧/校验/解码 + AA80 直读入口 + 645 标准 DI 与指令码); 串口开关与选口在
  common/portsel.py(传输层, 与协议无关)。本表机器条件放 project/CURRENT。
  加新帧/新活按下方分节落, 别往文件尾部堆长 if/函数。
分节(行号为当前快照, 会随编辑漂移, 以 def/常量名断点为准):
  [传输/选芯胶水]   _tp … send_frame          双芯 chip 换算/重定目标 + 直接发帧原语
  [帧目录 SPECS]    SPECS + overlay 加载      唯一权威帧数据(通用配方) + 合并 project/<表>.frames.json
  [检索/解析/判过]  by_id … machine_verdict    选帧/搜帧/机器判过(PASS/TBD/FAIL)
  [动作引擎]        send / smoke              发一帧(自动判过) / 在线冒烟验收
  [用例层 + CLI]    CASES … cmd_cases        用例数据 + plan/runcase + list/search/show/dry 命令
  [语义动词层]      _chip_name … aa80_vs_swd_compare  真正"干活的活"(每域自成一节, 见下)
      · 共享打印   _chip_name / _opout
      · 工厂/进厂内  enter_factory
      · 时钟        read_clock / set_meter_clock_set / settle_across_master
      · 结算日       read_billday / write_billday / next_billday_eve
      · 冻结/记录    read_freeze_row / rcsd / read_record_ud / check_freeze_snapshot
                 (judge_freeze_inc / all_passed 已于 2026-09-11 删除 —— 无调用点且是反面模板, 见其原位注释)
      · 通用读       read_oad_ud(任意 OAD 的 698 读——加"新读"不用写新代码)
      · 电能/整列     norm_energy47 / energy_slot_zero / record_energy_cols / energy_ele_of
加新活 = 在语义动词层对应域节加一个独立小函数(只 import p698/p645 的 build/decode + 标准对象号 +
  project 的机器条件)。
⚠ **白盒观察不在这里** —— AA80 直读那一簇(read_mem_aa80 / watch_vars / WatchBank / wait_change 等)
  住 `meterlib/watch.py`: 它是一条**独立的观察通路**, 与 SWD 直读、gdb 断点并列, 不与语义动词同住。
  本文件要用就 `W.xxx(...)`, 加新观察工具去 watch.py 加, 别往这里塞 —— 不为拆而拆
  (见 CLAUDE.md 目录地图)。
"""
import datetime, io, json, os, re, sys, time

# ---- 仓根(向上找含 src/ 的那一级), **只用来定位文件** ----
_p = os.path.dirname(os.path.abspath(__file__))
while not os.path.isdir(os.path.join(_p, "src")) and os.path.dirname(_p) != _p:
    _p = os.path.dirname(_p)
# ---- 传输层(零协议的一半): 串口对象 / 收发 / 选口 ----
# `open_com` 的"证明口后面是本表"那一段由 `meterlib.p698` 装配(它发的是 698 读钟帧), 见 portsel 模块头。
from common.portsel import open_com, tx_recv, send_frame
# ---- 日志那一行的字形: 协议词表 + 帧行/判定行的唯一渲法(2026-09-18) ----
# 为什么要有、以及"为什么协议由发帧函数注入而不是调用点传"见 common/loglabel 模块头。
# 上面 tx_recv 的 proto/peer/what 三格与下面 _opout 的判定行都走它 —— 别处**不许**自己拼这两种行。
from common import loglabel
from common.loglabel import opout    # 判定行的出口(字形仍只在 loglabel 一处定义)
# ---- 协议层: 一个协议一个文件。本层是它们的**调用方**, 不反过来 ----
from meterlib.p698 import (frame_698, build_read_apdu,
                      build_action_apdu, build_timetag698, build_getrecord_apdu, decode_action_ack,
                      decode_set_ack, build_set_apdu,
                      split_apdu, DAR, KNOWN_READ_FRAME, validate_698,
                      build_settime_apdu, decode_ts_698, decode_clock,
                      decode_freeze_row, decode_getrecord_dar, dar_from_ud, ud_record_count,
                      record_rows, OAD_EV_OCCUR, OAD_EV_END,
                      record_seq_at, record_time_at,
                      record_req_oad,
                      build_getrecord_apdu_oad, EVENT_RCSD,
                      crc_x25, ADDR_698,
                      REC_SEQ_OAD, REC_TIME_OAD, ENE_COMB_FULL_OAD, ENE_FWD_FULL_OAD,
                      FREEZE_SUBCLASS_NAME, EVENT_CODE_NAME, EVENT_REC_OAD)
from meterlib.p645 import (frame_645, validate_645, decode_645_reply,
                      read_time645_dt, read_time645_date, read_time645_time,
                      read_elect645_total, read_temp645_e0, read_aa80_645,
                      TABLE_ADDR, BROADCAST_ADDR,
                      BILLDAY_DI_HEX, BILLDAY_READ_DI,
                      SRAM_BASE, AA80_MAX_LEN, abs_to_aa80)
# ---- 白盒观察簇(AA80 直读管理芯 RAM): 一条独立通路, 一个文件 ----
# 它只依赖 common.* 与 meterlib.p645, **不依赖本文件** —— 所以本文件对它是使用者, 不是中转:
# 下面调用点写 `W.xxx(...)`, 脚本也直接 `from meterlib import watch as W` 调同一个面。
from meterlib import watch
# 画像经**中立层**取, 不 import project(2026-09-10 阶段二)。原先是 `from project import
# CURRENT as P` —— 共享引擎(换表不变)依赖了每表环境包(换表就换)。现在只有 common.profile
# 这一条路, 画像由组合根 project/__init__.py(卡带自己)装上, 名字收在 profile._DEFAULT_SOURCE。
# Proxy 让本文件几十处 `P.XXX`(含 412 行的模块级那两处)**一字不改**就能用。
from common import profile
P = profile.Proxy()               # 本工程画像(机器条件: 表号/双芯AF/RAM基址/变量地址/.out 等单一源)
# 判据汇总的地基现住 common/judge.py(零协议/零画像 ⇒ 属中立层, 与哪块表无关); 重导出供脚本
# `J = CB.Judge(...)` 调用点用。**判定只在那一个文件里实现** —— 本层只负责"造记录"(见 zone_slot_switch_*)。
from common import judge
Judge, rec = judge.Judge, judge.rec
# `.out` 的**程序映像**(PT_LOAD 段)与"逐字累加" —— 16-2『软件比对』要**我们自己**按固件口径
# 把应用区的累加和重算一遍(2026-09-17)。实现住中立层: 那边只实现"给定字节按 32 位小端字相加"
# 这个**纯函数**, **不知道**固件用的是这个口径 —— 口径是 16-2 段的知识, 附在那边注释里。
from swdbg import elf as elfsym

# ============================ 模块级常量(SPECS 组帧引用, 勿删) ============================
FACTORY_645 = bytes.fromhex("FE FE FE FE 68 AA AA AA AA AA AA 68 1F 03 42 88 32 EA 16")
# 698 广播瞬时冻结(4-1): OMD 0x50000300, 参数 long-unsigned(0x12) 延时0 -> 静默
FREEZE_APDU = build_action_apdu(0x03, "50000300", bytes.fromhex("12 00 00"))

# ---- 5-x 事件记录: 645 触发帧的数据域常量(源=固件 DLT645App.c, 见下 5-x 段说明) ----
CLEAR_METER_DATA = bytes.fromhex("02 00 00 00 00 00 00 00")              # [DI0]=02 判定 + 4B 操作者代码(DAT0)
CLEAR_EVENT_DIS_ALL = 0xFFFFFFFF                                        # 简单路径只认全清(DLT645App.c:3355)
CLEAR_EVENT_DATA = bytes.fromhex("02 00 00 00 00 00 00 00 FF FF FF FF")  # [DI0]判定 + 4B操作者 + [DAT4]=标识全清

# ============================ 参数化校时帧: 目标时间解析(帧仍是数据, 时间经 --param 注入) ============================
DEMO_TIME = "2099-12-31 23:59:59"   # 仅供 dry 预览组帧, 勿真发

def _tp(p, with_week=False):
    """把 'YYYY-MM-DD [HH:MM:SS]' 解析成 (y2,mo,d,h,mi,s[,week]). 校时帧的 build 参数."""
    if not (p and str(p).strip()):
        raise ValueError("校时帧需 --param \"YYYY-MM-DD [HH:MM:SS]\" 提供目标时间")
    t = str(p).strip()
    if " " not in t:
        t += " 00:00:00"
    try:
        dt = datetime.datetime.strptime(t, "%Y-%m-%d %H:%M:%S")
    except Exception as e:
        raise ValueError("时间格式错 %r(需 YYYY-MM-DD HH:MM:SS): %s" % (p, e))
    y2 = dt.year % 100
    base = (y2, dt.month, dt.day, dt.hour, dt.minute, dt.second)
    if with_week:
        base = base + (dt.isoweekday(),)
    return base




# ============================ 5-x 事件记录: 645 触发帧(电表清零/事件清零/跳合闸) ============================
# 数据域布局源 = 固件 DLT645App.c 的三个处理器: CMD_ClearMeter:3144 / CMD_ClearEvent:3288 / CMD_CtrlRelay:3428。
# 帧索引宏见该文件头 enum: STR1=0..ADR5=6, STR2=7, CMD=8, LEN=9, DI0=10..DI3=13, DAT0=14..(即 DI0=数据域首字节)。
# 整段数据域线上 +0x33 编码, 由 frame_645 统一加, 本层传【解码后】明文值。
# 时间域字节序(Platform/DateTime.c Check_DateTime→Point_Secs): [0]秒 [1]分 [2]时 [3]日 [4]月 [5]年 (645-07 标准序)。
# ⚠ 三帧均【未实测】(2026-09-10 由固件逐字节定死, 尚未上表验证): 首次发前先 dry; 清零/拉合闸为高风险动作。
RELAY_CMD_R = P.RELAY_CMD_R



RELAY_OP_CODE = {"拉": 0x1A, "拉闸": 0x1A, "合": 0x1C, "合闸": 0x1C}             # 常用两只(5-9/5-10)




def _bcd(n):
    """整数 → 1B BCD(如 25→0x25). 跳合闸执行时间域用。"""
    n = int(n)
    return ((n // 10) << 4) | (n % 10)




def _relay_frame(op, delay=0, t6=None):
    """645 0x1C 跳合闸数据域(16B 解码后) = 密码4B | 操作者代码4B | 操作字DAT4 | 延时DAT5(×5秒) | 执行时间DAT6..11(6B BCD)。
    op: '拉'/'合' 或 直接操作字 int(见 RELAY_CMD_R); t6 = (年2,月,日,时,分,秒) 或 None(占位全 0)。
    只组帧; 执行时间真值注入见 ctrl_relay()(须≥当前表钟, 固件 :3471)。"""
    code = op if isinstance(op, int) else RELAY_OP_CODE[op]
    y, mo, d, h, mi, s = t6 or (0, 0, 0, 0, 0, 0)
    data = (bytes(4) + bytes(4) + bytes([code & 0xFF, (int(delay) // 5) & 0xFF])
            + bytes([_bcd(s), _bcd(mi), _bcd(h), _bcd(d), _bcd(mo), _bcd(y)]))
    return frame_645(0x1C, data, addr=TABLE_ADDR)




def _bc645_calitime(y2, mo, d, h, mi, s):
    """645 广播校时 C=0x08 数据域 = 6B BCD[秒分时日月年](广播地址 99×6)。

    入口 `DLT645Link.c:363-368`: 地址须 ADR_699/ADR_ABS 且 LEN==0x06 → `CMD_CaliTime(&pFrame[DAT0],
    FALSE, 0)`(mode=0 广播)。645 侧要 **BCD**: `CMD_CaliTime` 的 `is698 != TRUE` 支先
    `Is_nBCD(setTime,6)` 再 `nBCD_nHEX`(固件 :598/:600)。
    ⚠ 本帧**未实测**(2026-09-16 由固件定死): 首次发前先 dry。
    """
    return frame_645(0x08, bytes([_bcd(s), _bcd(mi), _bcd(h), _bcd(d), _bcd(mo), _bcd(y2)]),
                     addr=BROADCAST_ADDR)




# ============================ 双芯选芯 / 通用发帧(底层, 见 project/knowledge/对表操作总纲.md《双芯寻址》) ============================
# 698 选芯 = 服务器地址首字节 AF 的 bit4(逻辑地址). 645 无第二芯片地址(645 只到管理芯).
#   AF=0x05 → 逻辑地址0 → 管理芯(管理芯本地应答; 此前所有帧)
#   AF=0x15 → 逻辑地址1 → 计量芯(管理芯整帧透传、自己不应答; 计量芯回帧带 AF bit4 由管理芯桥回)
# 用法: 组好/取到一帧后 send_frame(ser, frame) 或对目录帧 send <id> --chip 计量芯.
def chip_addr(chip=None):
    """按目标芯片组 698 服务器地址 8B: AF(管理芯/计量芯, 工程事实) + 表号(6) + CA(A1)."""
    return bytes([_norm_chip(chip)]) + ADDR_698[1:]




def _norm_chip(chip):
    """chip 归一成 AF 值. 记法: None/''=管理芯; 管理芯/计量芯/管理/计量; <hex AF>; manage/meter.
    AF 值(管理芯/计量芯)是工程事实, 读自 project/CURRENT.CHIP_AF."""
    _caf = {k: v for k, v in P.CHIP_AF.items()}            # 本工程: 管理芯→0x05, 计量芯→0x15
    _caf.setdefault(P.MANAGE_AF, "管理芯"); _caf.setdefault(P.METER_AF, "计量芯")  # int→名(展示用)
    afs = set(P.CHIP_AF.values())
    if chip is None:
        return P.MANAGE_AF
    if isinstance(chip, int):
        return chip if chip in afs else P.MANAGE_AF
    t = str(chip).strip(); low = t.lower()
    mp = {**{k.lower(): v for k, v in P.CHIP_AF.items()},
          "管理": P.MANAGE_AF, "计量": P.METER_AF,
          "manage": P.MANAGE_AF, "management": P.MANAGE_AF,
          "meter": P.METER_AF, "metric": P.METER_AF}
    if low in mp:
        return mp[low]
    try:
        v = int(t, 16)
    except ValueError:
        raise ValueError("chip 需为 管理芯/计量芯(或 %02X/%02X), 实为 %r" % (P.MANAGE_AF, P.METER_AF, chip))
    if v not in afs:
        raise ValueError("chip 值只能 %02X(管理芯)/%02X(计量芯), 实为 %r" % (P.MANAGE_AF, P.METER_AF, chip))
    return v




def chip_of(frame):
    """从一帧 698 里读出它当前选芯(管理芯/计量芯). 非 698 帧返回 None."""
    b = bytes(frame)
    while b[:1] == b"\xfe":
        b = b[1:]
    if len(b) < 15 or b[0] != 0x68:
        return None
    return "计量芯" if b[4] == P.METER_AF else "管理芯"




def retarget_frame(frame, chip=None):
    """把一帧 698 用户数据改成发到 chip(只改 AF 字节 05↔15, 重算 HCS/FCS). 645 帧/坏帧抛 ValueError.
    管理芯帧与计量芯帧除 AF 与 CRC 外逐字节一致(双芯寻址 §五)."""
    b = bytes(frame)
    if not b:
        raise ValueError("retarget_frame: 空帧")
    pre = b
    nfe = 0
    while pre[:1] == b"\xfe":
        pre = pre[1:]
        nfe += 1
    if len(pre) < 15 or pre[0] != 0x68:
        raise ValueError("retarget_frame 只支持 698 帧(68 开头, 可带 FE 前导), 实际开头=%s"
                         % (pre[:4].hex(" ").upper() or "(空)"))
    L = pre[1] | (pre[2] << 8)
    if len(pre) != L + 2:
        raise ValueError("retarget_frame: 698 长度 L=%d 与实际 %d 不符" % (L, len(pre)))
    head = pre[1:4] + chip_addr(chip)         # 长度(2)+控制(1)+新地址8B = 11B, HCS 范围同 frame_698
    apdu = pre[14:-3]
    hcs = crc_x25(head)
    hcs_b = bytes([hcs & 0xFF, (hcs >> 8) & 0xFF])
    fcs = crc_x25(head + hcs_b + apdu)
    fcs_b = bytes([fcs & 0xFF, (fcs >> 8) & 0xFF])
    return b"\xfe" * nfe + b"\x68" + head + hcs_b + apdu + fcs_b + b"\x16"




# 注: 原先这里有个 `send_frame` 薄壳(守卫 + `tx_recv`)。它零协议, 是**传输层**的动作不是语义动作
#   —— 已下沉到 `common/portsel.send_frame`, 与 `tx_recv` 同住(见该函数的 docstring: 两者只差
#   "没有现成串口算不算错")。本文件仍以 `send_frame` 名字用它(下面三十来处调用点一字未改)。
#   为什么非下沉不可: `meterlib/watch.py` 也要发帧, 留在这里它就只好反过来 import 本文件 —— 成环。
# ============================ 帧目录(唯一权威源) ============================
SPECS = [
    # ---- 通用/前置 ----
    dict(id="645.factory", name="进厂内(645 广播·工厂模式)",
         tags=["common", "factory", "4-1", "4-2", "4-3", "4-4", "5", "6", "10", "12", "16"],
         alias=["进厂内", "进入厂内", "工厂模式", "厂内"],
         kind="645", hex=FACTORY_645, di="0F55FF",
         check={"expect": "tail", "param": "9F00D516"},
         expect="应答尾 9F 00 D5 16 = OK(厂内常驻)。仅厂内/开盖才放行明文 698 写/动作(Chk_SafeMode)。",
         note="已验证可复现(经验总结 §4.2)。前置动作, 超时重发≤3次。"),
    dict(id="645.exit_factory", name="退厂内(645 广播·退出编程态)",
         tags=["common", "factory", "5-4"],
         alias=["退厂内", "退出厂内", "退出编程态", "退编程态"],
         kind="645", build=lambda: frame_645(0x1F, EXIT_FACTORY_645, addr=b"\xaa" * 6), di="0FAA00",
         check={"expect": "tail", "param": "9F00D516"},
         expect="应答尾 9F 00 D5 16 = 受理(已 Set_PrgTimer(0))。",
         note="2026-09-10 实测证伪旧文档『厂内态无串口退出路径』: 发前 g_PrgTimer[0]=255 → 发后 0。"
              "⚠ 发完 698 动作/0x14 写会被安全判定打回(ER_PSWD / DAR_MatchAuth) —— 收拾台面时才发。"),
    # ---- 5-x 事件记录: 645 触发帧(清零/事件清零/跳合闸; 布局源见文件头 5-x 段) ----
    dict(id="645.clear.meter", name="5-4 电表清零(645 0x1A)",
         tags=["5-4", "clear", "645"],
         alias=["电表清零", "清零电表", "清电表"],
         needs_factory=True, kind="645", di="",
         build=lambda: frame_645(0x1A, CLEAR_METER_DATA, addr=TABLE_ADDR),
         check={"expect": "tail", "param": "9A00D016"},
         expect="应答尾 9A 00 D0 16(9A=1A|0x80, LEN=0)。固件 :3148 CMD_ClearMeter→:3178 Clear_MeterData→:9249 Recd_ClrMeter 落『电表清零』永久记录。",
         note="数据域(解码后)=02 00 00 00|00 00 00 00: 首字节 0x02 过固件 DI0 判定(:3166), 后 4B=操作者代码(DAT0)。前置 enter_factory(Is_EnablePrg)。⚠ 高风险: 清电量/需量/冻结。未实测。"),
    dict(id="645.clear.event", name="5-5 事件清零(645 0x1B)",
         tags=["5-5", "clear", "event", "645"],
         alias=["事件清零", "清事件", "清事件记录"],
         needs_factory=True, kind="645", di="",
         build=lambda: frame_645(0x1B, CLEAR_EVENT_DATA, addr=TABLE_ADDR),
         check={"expect": "tail", "param": "9B00D116"},
         expect="应答尾 9B 00 D1 16(9B=1B|0x80, LEN=0)。固件 :3294 CMD_ClearEvent→:3399 Recd_ClrEvent(&DAT4标识,&DAT0操作者)落『事件清零』永久记录。",
         note="数据域(解码后)=02 00 00 00|00 00 00 00|FF FF FF FF: [DI0]=0x02 判定(:3310), [DAT0..3]=操作者, [DAT4..7]=事件标识(帧 index18-21)。⚠ 简单路径只认 0xFFFFFFFF 全清(:3355), 按标识部分清只能走远程/加密 LEN=0x1C 路。前置 enter_factory。未实测。"),
    dict(id="645.time.broadcast_sync", name="5-8 645 广播校时(C=0x08, 写表钟)",
         tags=["5-8", "clock", "645"],
         alias=["645广播校时", "广播校时"],
         kind="645", di="", param_time=True,
         build=lambda p: _bc645_calitime(*_tp(p)),
         check={"silent_ok": True},
         expect="广播不回复 ⇒ 判过靠**回读**: 698.read.time 变成目标值。固件 DLT645Link.c:363-368 → "
                "CMD_CaliTime(mode=0); 成功后 :734 Recd_TimeError(FALSE,0)(给『时钟故障』记录补结束时间)"
                " + :735 Chg_FrezStamp(TRUE)。",
         note="写表钟。判定(|Δ|/同自然日/不跨结算日/不跨年计)见 CMD_CaliTime; **当日不重复校时**"
              "(:705 读 ID_LastChTime, 成功即写 :721)⇒ **当天只能成功一次**。数据域 = BCD[秒分时日月年]+0x33。"
              "⚠ 归档文《校时旧路_归档.md》说这条『全废』的**语境是拨钟跨月**(过不了 60~300s 窗), "
              "不是清事件 —— 5-8 的 Δ 只有 120s, 正在窗内。 --param 目标时间。"),
    dict(id="645.ctrl.relay", name="5-9/5-10 跳合闸控制(645 0x1C)",
         tags=["5-9", "5-10", "relay", "645"],
         alias=["拉闸", "合闸", "跳合闸", "继电器控制"],
         needs_factory=True, kind="645", di="", param_time=True,
         build=lambda p: _relay_frame("拉", 0, _tp(p)),
         check={"expect": "tail", "param": "9C00D216"},
         expect="应答尾 9C 00 D2 16(9C=1C|0x80, LEN=0)。固件 :3428 CMD_CtrlRelay→:3504 Set_RelayCmdR→TaskRelay.c:278 Upd_RelayCmd→:335 Recd_CtrlRelay 落拉/合记录。",
         note="数据域(16B 解码后)=密码4B|操作者代码4B|操作字DAT4|延时DAT5(×5s)|执行时间DAT6..11(6B BCD 秒分时日 月年)。操作字: 0x1A 拉闸/0x1C 直接合闸(TAB_RelayCmdR)。本目录帧固定 拉闸+延时0, 仅作 dry/目录展示; 真发请用 CB.ctrl_relay(ser, op, delay, at)(执行时间须≥当前表钟 :3471)。前置 enter_factory 或密码。未实测。"),
    # ---- 4-1 瞬时冻结 ----
    dict(id="698.action.freeze.immed", name="4-1 广播瞬时冻结(698 Action)",
         tags=["4-1", "freeze"],
         alias=["瞬时冻结", "广播瞬时冻结"],
         kind="action", omd="50000300", needs_factory=True,
         build=lambda: frame_698(FREEZE_APDU),
         check={"expect": "dar0", "silent_ok": True},
         expect="广播动作通常无应答(静默)。判过= IAR 断点 Save_FrezData(r0=ID_ImmedFrez) / 回读瞬时冻结块见新时刻。",
         evidence="IAR Save_FrezData/Write_FrezData(r0=13) 断点; 或回读瞬时冻结块 50000303 见新时标",
         note="OMD 0x50000300; APDU 07 01 03 50 00 03 00 12 00 00 00(11B)。"),
    dict(id="698.read.freeze.immed_block", name="读瞬时冻结记录(4-1 落库确认, GetRequestRecord)",
         tags=["4-1", "freeze", "read"],
         alias=["读瞬时冻结", "读瞬时冻结块"],
         kind="read", oad="50000200",
         build=lambda: frame_698(build_getrecord_apdu(0x03, 0x00)),
         check={"expect": "get_rec", "needs_external": True},
         expect="GetResponseRecord(85 03) 取最新1条瞬时冻结(记录序号+冻结时间); 有行=已落库, 行时间为触发后=确认。",
         evidence="应答 85 03 带记录行且冻结时间晚于触发时刻=已落库; 科学判据另加 IAR Save_FrezData 命中",
         note="记录对象须走 GetRequestRecord(服务字节03, OAD 属性字节=02, CLAUDE 硬性规矩4)。普通 GET(0x01)对记录只回空 85 01..06 00 00。OAD=[50][子类00][02][00]。2026-09-08 实测: 广播瞬时冻结后此读回 85 03 带 1 行记录。"),
    dict(id="698.read.freeze.min_block", name="读分钟冻结记录(4-2 落库比对, GetRequestRecord)",
         tags=["4-2", "freeze", "read"],
         alias=["读分钟冻结", "读分钟冻结块"],
         kind="read", oad="50020200",
         build=lambda: frame_698(build_getrecord_apdu(0x03, 0x02)),
         check={"expect": "get_rec", "needs_external": True},
         expect="GetResponseRecord(85 03) 取最新1条分钟冻结(记录序号+冻结时间), 与固件 Write_FrezData(:374) 写库比对; 无行=未落库/通道未投运。",
         evidence="记录冻结时间落在真实整分且与固件 Write_FrezData 写库一致",
         note="记录对象须走 GetRequestRecord(服务字节03, OAD 属性字节=02)。OAD=[50][子类02][02][00]。分钟冻结为固件真实整分自然触发(MSG_MinStep), 2026-09-08 实测回 85 03 带记录行。"),
    # ---- 通用读(链路复现/电能量) ----
    dict(id="698.read.elect.total_200A0000", name="读电能量·总(698)",
         tags=["1-1", "read", "common"],
         alias=["总电量", "读总电量"],
         kind="read", oad="200A0000", hex=KNOWN_READ_FRAME,
         check={"expect": "get_resp"},
         expect="有应答即链路通; 数值按对象表解析(带时标/小数位见 1-3)。",
         note="已验证与 OOPT 逐字节一致(经验总结 §4.1), 最小链路复现帧。"),
    # ---- 读时钟/时间(只读; 校时前置比对 / 1-2 / 2-1) ----
    dict(id="698.read.time", name="读表时钟(698 日期时间对象)",
         tags=["read", "clock", "1-2", "2-1", "5", "common"],
         alias=["读表时钟", "读时钟", "当前时间", "读时间698"],
         kind="read", oad="40000200",
         build=lambda: frame_698(build_read_apdu(0x03, "40000200")),
         check={"expect": "get_resp"},
         expect="GetResponse 85 01 … 01 1C <年2B绝对> <月日时分秒>. 年=2000+2B大端(2026→07 EA). 时间编码见 审计纪要 §4.",
         note="只读. OAD 40000200=日期时间·属性2(时间值). 也可与 645 读时间交叉比对."),
    dict(id="645.read.time_dt", name="读 日期时间(BCD 7B)",
         tags=["read", "645", "clock", "1-2", "2-1", "5", "common"],
         alias=["读时间645", "645读日期时间"],
         kind="645", di="0400010C",
         build=lambda: read_time645_dt(),
         check={"expect": "rx"},
         expect="应答 0x91 回显 DI + 7B BCD [秒分时周日月年](-0x33 后). 周由固件 Generate_Week 生成.",
         note="只读. 本表地址 111111111111. 645 线时间=BCD 2 位年. 见 审计纪要 §5."),
    # ---- 冻结记录读回(结算/日) ----
    dict(id="698.read.freeze.billmonth", name="读月结算冻结记录(4-6, GetRequestRecord)",
         tags=["4-6", "freeze", "read"],
         alias=["读月结算冻结", "结算冻结记录"],
         kind="read", oad="50050200",
         build=lambda: frame_698(build_getrecord_apdu(0x03, 0x05)),
         check={"expect": "get_rec", "needs_external": True},
         expect="GetResponseRecord(85 03) 取最新1条月结算冻结(序号+冻结时间); 有行=已生成结算冻结.",
         evidence="应答 85 03 记录行的冻结时间/冻结电能量与结算时刻及计量芯值核对",
         note="子类05=月结算冻结 ID_BillFrezM(=12, FrezData.h:35). OAD=[50][05][02][00]. 默认列=序号+时间; 带电量列需扩 RCSD(审计纪要 §3)."),
    dict(id="698.read.freeze.billmonth.last8", name="读月结算冻结记录·最近8条(4-6 观测B判据)",
         tags=["4-6", "freeze", "read", "billday"],
         alias=["结算冻结最近8条", "读结算冻结8条"],
         kind="read", oad="50050200",
         build=lambda: frame_698(build_getrecord_apdu(0x03, 0x05, rsd=b"\x09\x08")),
         check={"expect": "get_rec", "needs_external": True},
         expect="GetResponseRecord(85 03) 取最近8条月结算冻结(序号+冻结时间). 观测B判据: 每次改结算日恰新增1条, 最新一条时标≈改动当刻, 序号末字节逐次+1.",
         note="实测 09 08 只回1条且内容=倒数第8条→ 方法09第2字节=从最新往回数的位置(非条数). 单行版= 698.read.freeze.billmonth."),
    dict(id="698.read.freeze.billmonth.pos2", name="读月结算冻结·倒数第2条(4-6 恰1条佐证)",
         tags=["4-6", "freeze", "read", "billday"],
         alias=["结算冻结倒数第2条"],
         kind="read", oad="50050200",
         build=lambda: frame_698(build_getrecord_apdu(0x03, 0x05, rsd=b"\x09\x02")),
         check={"expect": "get_rec", "needs_external": True},
         expect="GetResponseRecord(85 03) 取倒数第2条(改结算日前的旧顶). 观测B佐证: 改日1次→新顶进09 01, 旧顶落09 02.",
         note="方法09第2字节=位置(实测坐实). 序号末字节与 09 01 配合判每次恰1条."),
    # ---- 645 厂商读/直读(只读) ----
    dict(id="645.read.elect_total", name="读 组合有功总电能",
         tags=["read", "645", "1-1", "电能", "common"],
         alias=["读电能645", "645总电量"],
         kind="645", di="00000000",
         build=lambda: read_elect645_total(),
         check={"expect": "rx"},
         expect="应答 0x91 回显 DI + 电能数值字节(管理芯镜像值==计量芯 Watch). 数值宽/定标需实测对拍.",
         note="只读. DI 00000000=当前·总费率·组合有功. 审计纪要 §6.4 Frame B."),
    dict(id="645.aa80.read_eeprom0", name="直读 EEPROM 0x0000 长4(链路冒烟)",
         tags=["read", "645", "厂商读", "AA80"],
         alias=["读EEPROM头", "AA80读EEPROM"],
         kind="645", di="00AA8004",
         build=lambda: read_aa80_645(3, 0x0000, 4),
         check={"expect": "rx"},
         expect="应答 0x91: 数据域=4B地址回显(00000000)+4B 原样 EEPROM 内容.",
         note="只读. 区号3=外部EEPROM. 真实外部直读内存入口是 AA80 形(非 0xE0), 见 审计纪要 §6.2."),
    dict(id="645.temp_0xE0800007", name="0xE0 厂商读温度(链路存在性冒烟)",
         tags=["read", "645", "厂商读"],
         alias=["读温度", "E0温度"],
         kind="645", di="E0800007",
         build=lambda: read_temp645_e0(),
         check={"expect": "rx"},
         expect="应答 0x91 回显 DI + 2B 温度 s16 LE. 0xE0 本地读活着即证厂商读链路通.",
         note="只读. DI3=0xE0 ST_FactoryReadCMD 本地实现(温度). 审计纪要 §6.1."),
    # 校时写表钟不再收 SPECS 帧: 三条老候选(645 广播/698 Action 方法127/645 0x14)已实测全废,
    # 统一走 698 Set 40000200→计量芯(set_meter_clock_set / settle_across_master). 负知识归档在工程根: 归档/校时旧路_归档.md
]



# ============================ 表帧叠加层(每表环境帧, 不碰 .py) ============================
# 每表"已验证帧"注册在工程画像同名的 .frames.json(project/CURRENT 指到谁就合并谁的)。
# 通用规范帧留 SPECS; 这是该表实测验证帧的单一住处。CURRENT 没声明 FRAMES_FILE 时回退到引擎旁
# 同名文件(兼容旧布局/临时无画像帧), 找不到 = 无叠加层(静默)。
def _repo_root():
    """仓根 = 含 src/ 的那一级(= 帧收发基础). 2026-09-10 迁 src/ 后, "本模块上两级"会落到 src/。"""
    p = os.path.dirname(os.path.abspath(__file__))
    while not os.path.isdir(os.path.join(p, "src")) and os.path.dirname(p) != p:
        p = os.path.dirname(p)
    return p




def _overlay_path():
    """本表叠加层 .frames.json 的绝对路径: 画像所在目录 / 画像声明的 FRAMES_FILE。

    ⚠ **这是本模块唯一在模块级读画像的地方**(下面 _OVERLAY_PATH 那行), 因为叠加层是 import
    期就并进 SPECS 的。于是它读的是 **import 那一刻** 的画像 —— 之后再 configure() 换画像,
    这个路径不会自己跟着动, 要跟着动就调 reload_overlay()。
    其余几十处 `P.XXX` 都在函数体里走 Proxy, 是**每次现取**, 不受这条限制。
    """
    p = profile.current()
    f = getattr(p, "__file__", None)
    pdir = os.path.dirname(os.path.abspath(f)) if f else _repo_root()
    return os.path.join(pdir, getattr(p, "FRAMES_FILE", "user_frames.json"))




_OVERLAY_PATH = _overlay_path()


_OVERLAY_WARN = []


_OVERLAY_ERR = None


_OVERLAY_STATS = {"loaded": 0, "problems": 0}




def _clean_hex(s):
    return "".join(str(s or "").split())




def _overlay_entry(fr):
    """校验并规范化一条叠加帧. 返回 (entry|None, err|None)."""
    if not isinstance(fr, dict):
        return None, "非对象"
    fid = (fr.get("id") or "").strip()
    name = (fr.get("name") or "").strip()
    kind = (fr.get("kind") or "").strip()
    if not fid:
        return None, "缺 id"
    if not name:
        return None, "缺 name"
    if kind not in ("645", "action", "read", "raw"):
        return None, "kind 需为 645|action|read|raw, 实为 %r" % kind
    try:
        raw = bytes.fromhex(_clean_hex(fr.get("hex")))
    except Exception:
        return None, "hex 非法: %r" % (str(fr.get("hex"))[:40])
    if not raw:
        return None, "hex 为空"
    return {
        "id": fid, "name": name, "kind": kind, "hex": raw,
        "tags": list(fr.get("tags") or []),
        "alias": [str(a) for a in (fr.get("alias") or [])],
        "oad": (fr.get("oad") or "").strip(), "omd": (fr.get("omd") or "").strip(),
        "di": (fr.get("di") or "").strip(),
        "expect": fr.get("expect") or "", "note": fr.get("note") or "",
        "evidence": fr.get("evidence") or "",
        "check": fr.get("check") if isinstance(fr.get("check"), dict) else {},
        "needs_factory": bool(fr.get("needs_factory", False)),
        "_from_overlay": True,
    }, None




def _load_overlay():
    """把 user_frames.json 合并进 SPECS(静默; 坏文件只记错, import 永不抛)."""
    global _OVERLAY_ERR
    if not os.path.isfile(_OVERLAY_PATH):
        return
    try:
        with open(_OVERLAY_PATH, encoding="utf-8-sig") as f:
            data = json.load(f)
    except Exception as e:
        _OVERLAY_ERR = "user_frames.json 读取/解析失败: %s" % e
        return
    frames = (data or {}).get("frames") if isinstance(data, dict) else None
    if not isinstance(frames, list):
        _OVERLAY_ERR = "user_frames.json 顶层需为对象且含 frames 数组"
        return
    seen = set()
    for i, fr in enumerate(frames):
        entry, err = _overlay_entry(fr)
        if entry is None:
            _OVERLAY_STATS["problems"] += 1
            _OVERLAY_WARN.append("第%d条 %s: %s" % (i + 1, (fr or {}).get("id", "?"), err))
            continue
        fid = entry["id"]
        if fid in seen:
            _OVERLAY_WARN.append("overlay 内部重复 id=%s(取首条)" % fid)
            continue
        seen.add(fid)
        for j, old in enumerate(SPECS):
            if old["id"] == fid:
                _OVERLAY_WARN.append("id=%s 覆盖内置同 id 帧" % fid)
                del SPECS[j]
                break
        SPECS.append(entry)
        _OVERLAY_STATS["loaded"] += 1




_load_overlay()


def reload_overlay():
    """按**当前**画像重算叠加层路径, 卸掉上一份、再装一份。

    给两种场合: ①`profile.configure(别的表)` 之后想让帧目录也跟着换; ②测试里注入假画像,
    验"画像真的驱动着 cmd_bank"。幂等: 卸的时候认 `_from_overlay` 标记, 不碰内置 SPECS
    (被 overlay 覆盖掉的内置同 id 帧**不复活** —— 那需要整套 SPECS 的深拷贝, 代价不值;
    换画像这种动作本来就该是一次性的, 不是在同一个进程里来回切)。"""
    global _OVERLAY_PATH, _OVERLAY_WARN, _OVERLAY_ERR, _OVERLAY_STATS, _BY_ID
    SPECS[:] = [s for s in SPECS if not s.get("_from_overlay")]
    # 计数与告警**整份换新**(不是逐个清零): 原先写成 `del _OVERLAY_STATS["problems"]`,
    # 第二次调就 KeyError —— 键删掉就没了。换新字典既干净又幂等(踩过, 自检里抓到)。
    _OVERLAY_WARN = []
    _OVERLAY_STATS = {"loaded": 0, "problems": 0}
    _OVERLAY_ERR = None
    _OVERLAY_PATH = _overlay_path()
    _load_overlay()
    _BY_ID = {s["id"]: s for s in SPECS}
    return _OVERLAY_PATH




# ============================ 查询/检索 ============================
_BY_ID = {s["id"]: s for s in SPECS}




def by_id(i):
    return _BY_ID.get(i)




def specs_for(tag):
    return [s for s in SPECS if tag in s.get("tags", [])]




def _frame(s, param=None):
    if "hex" in s:
        return s["hex"]
    if s.get("param_time"):
        if param is None:
            raise ValueError("帧 %s 为参数化帧, 需 --param \"YYYY-MM-DD [HH:MM:SS]\" 提供目标时间" % s["id"])
        return s["build"](param)
    return s["build"]()




def _hex(s, param=None):
    """目录项 → 线上字节。**协议在这一刻钉上** —— 对自组帧(`frame_645`/`frame_698`)来说,
    组帧那一刻就是它们自己; 对目录帧来说, "组帧那一刻"**就是这里**, 所以协议也在这里归宿。

    `build` 出来的帧若已自带协议(它内部调了 `frame_645`/`frame_698`), 原样留着, 不覆盖;
    只有裸 `hex=` 常量那种(没有组帧函数, 协议一个字都没写)才按 id 前缀补。
    ⚠ id 前缀(`"645.factory"` / `"698.action.…"`)是**目录项自己的声明**, 不是从帧字节反推的 ——
      前缀没登记过就当场炸(`_spec_proto`), 静默标错协议比不标更坏。
    """
    b = _frame(s, param)
    if not isinstance(b, (bytes, bytearray)):
        b = bytes(b)
    if not loglabel.proto_of(b):
        b = loglabel.Frame(bytes(b), _spec_proto(s["id"]))
    return b




def _searchable(s):
    return " ".join([s["id"], s["name"], s.get("kind", ""),
                     ",".join(s.get("tags", [])), " ".join(s.get("alias", [])),
                     s.get("oad", ""), s.get("omd", ""), s.get("di", "")]).lower()




def resolve(token):
    """按 id/名/别名 精确优先, 否则子串(含 tags/kind/oad/omd/di). 返回候选列表."""
    t = (token or "").strip().lower()
    if not t:
        return []
    for s in SPECS:
        if s["id"].lower() == t:
            return [s]
    byname = [s for s in SPECS if s["name"].strip().lower() == t]
    if byname:
        return byname
    byalias = [s for s in SPECS if any(a.strip().lower() == t for a in s.get("alias", []))]
    if byalias:
        return byalias
    return [s for s in SPECS if t in _searchable(s)]




def _one(token, verb):
    m = resolve(token)
    if len(m) == 1:
        return m[0]
    if not m:
        raise KeyError("找不到帧/用例 %r, 试试: search %s" % (token, token))
    print("'%s %s' 有歧义, 匹配 %d 条:" % (verb, token, len(m)))
    for x in m:
        print("  %s | %s" % (x["id"], x["name"]))
    raise SystemExit(2)




def _snapshot(s, param=None):
    try:
        hx = _hex(s, param)
        hs, ln = hx.hex(" ").upper(), len(hx)
    except ValueError:
        hs, ln = "", 0
    return {"id": s["id"], "name": s["name"], "kind": s.get("kind", ""),
            "alias": list(s.get("alias", [])), "tags": list(s.get("tags", [])),
            "oad": s.get("oad", ""), "omd": s.get("omd", ""), "di": s.get("di", ""),
            "hex": hs, "len": ln,
            "param_time": bool(s.get("param_time", False)),
            "expect": s.get("expect", ""), "note": s.get("note", ""),
            "evidence": s.get("evidence", ""),
            "needs_factory": bool(s.get("needs_factory", False)),
            "check": s.get("check") or {},
            "from_overlay": bool(s.get("_from_overlay", False))}




# ============================ 机器判过(PASS / TBD / FAIL) ============================
def _default_rule(kind):
    if kind == "action":
        return {"expect": "dar0", "silent_ok": True}
    if kind == "read":
        return {"expect": "get_resp", "silent_ok": False}
    return {"expect": "rx", "silent_ok": False}




def _merged_check(s):
    d = _default_rule(s.get("kind"))
    d.update(s.get("check") or {})
    return d




def machine_verdict(s, rx):
    """按规则给一帧应答判 PASS/TBD/FAIL + 理由. 词表含义见模块 docstring."""
    rx = rx or b""
    c = _merged_check(s)
    if c.get("expect") == "silent":
        return ("PASS", "预期静默(无应答)") if not rx else ("FAIL", "预期静默却收到应答")
    if not rx:
        if c.get("silent_ok"):
            return ("TBD", "无应答——广播动作常静默; 需证据: " + (s.get("evidence") or "IAR 断点/回读"))
        return ("FAIL", "无应答")
    exp = c.get("expect", "rx")
    if exp == "tail":
        tail = bytes.fromhex(_clean_hex(c.get("param", "")))
        if tail and rx.endswith(tail):
            return ("PASS", "应答尾符合 " + tail.hex(" ").upper())
        return ("FAIL", "应答尾不符期望")
    if exp == "has":
        sub = bytes.fromhex(_clean_hex(c.get("param", "")))
        if sub and sub in rx:
            return ("PASS", "RX 含 " + sub.hex(" ").upper())
        return ("FAIL", "RX 不含期望字节")
    if exp == "dar0":
        d = decode_action_ack(rx)
        if d and d.get("service") == "ActionResponse" and d.get("dar") == 0:
            return ("PASS", "ActionResponse DAR=0 成功")
        if d and d.get("service") == "ErrorResponse":
            return ("FAIL", "ErrorResponse DAR=%d(%s)" % (d["dar"], DAR.get(d["dar"], "?")))
        return ("FAIL", "非预期动作应答")
    if exp == "get_resp":
        ud = split_apdu(rx)
        if ud and ud[0] == 0x85:
            msg = "GetResponse(0x85) 应答通"
            if c.get("needs_external"):
                return ("TBD", msg + "; 内容/落库需证据: " + (s.get("evidence") or "人工判读"))
            return ("PASS", msg)
        if ud and ud[0] == 0xEE:
            return ("FAIL", "ErrorResponse DAR=%d(%s)" % (252 + ud[2], DAR.get(252 + ud[2], "?")))
        return ("FAIL", "应答形态非 0x85/0xEE")
    if exp == "get_rec":
        # 冻结/事件"记录"读回: 必须 GetResponseRecord 85 03 (服务字节=03). 普通 GET(85 01)只回空 -> 硬 FAIL
        ud = split_apdu(rx)
        if ud and ud[0] == 0x85 and len(ud) > 1 and ud[1] == 0x03:
            msg = "GetResponseRecord(85 03) 记录对象可达"
            if c.get("needs_external"):
                return ("TBD", msg + "; 记录内容/时标核对需证据: " + (s.get("evidence") or "人工判读"))
            return ("PASS", msg)
        if ud and ud[0] == 0x85:
            svc = ud[1] if len(ud) > 1 else 0
            return ("FAIL", "记录对象应答服务字节=0x%02X, 需走 GetRequestRecord(应答 85 03); 普通 GET 对记录只回空" % svc)
        if ud and ud[0] == 0xEE:
            return ("FAIL", "ErrorResponse DAR=%d(%s)" % (252 + ud[2], DAR.get(252 + ud[2], "?")))
        if not rx:
            return ("FAIL", "无应答")
        return ("FAIL", "应答形态非 85 03/0xEE")
    return ("PASS", "收到应答")




def verdict_exit(verdict):
    """判过词 → 进程退出码: 全局单一契约, send / runcase / smoke / 测试脚本共用.

    PASS*  → 0   串口层符合期望
    FAIL*  → 1   应答违背期望或应答而缺席
    其余    → 2   TBD(串口不足判定) 与用法错同码, 均表示"未定论"

    ⚠ 判过词表见模块 docstring。曾出现的旧 bug: `_cli` 的 send 分支恒 `return 0`,
      把 FAIL 吞成成功 —— 任何靠退出码做检查的自动化都会被它骗过。本函数即该契约的单点。

    **也收一整个序列**(2026-09-10 加): 一份操作清单里每一次各有一个 verdict, 进程只能退一个码 ——
    取**最坏的那个**(有 FAIL→1 > 有 TBD/其它→2 > 全 PASS→0)。顺序不是"谁最后跑谁说了算":
    一次 FAIL 就整轮不判过, 后面几次全 PASS 也盖不掉它。空序列 = 没判过任何东西 → 2(未定论),
    **不是 0** —— "没证据"与"通过"是两回事。
    """
    if isinstance(verdict, (list, tuple, set)):
        codes = [verdict_exit(v) for v in verdict]
        if not codes:
            return 2
        return 1 if 1 in codes else (2 if 2 in codes else 0)
    v = (verdict or "").strip().upper()
    if v.startswith("PASS"):
        return 0
    if v.startswith("FAIL"):
        return 1
    return 2




# ============================ 发送 ============================
def _print_kind_decode(s, rx):
    if not rx or s.get("kind") != "action":
        return
    d = decode_action_ack(rx)
    if d:
        print("应答: 服务=%s DAR=%s(%s)" % (d.get("service"), d.get("dar"),
                                          DAR.get(d.get("dar"), hex(d.get("dar", -1)))))




def send(spec_id, wait=3.0, _json=False, ser_shared=None, param=None, chip=None):
    """COM3 发一帧并打印 TX/RX + 自动判过. 返回结构化 dict(供 --json / runcase).
    param: 校时类参数化帧的目标时间 'YYYY-MM-DD [HH:MM:SS]'.
    chip : 管理芯/计量芯(仅 698 帧). 指定计量芯 → 帧改 AF=0x15(管理芯整帧透传), 645 帧指定即报错."""
    s = _one(spec_id, "send")
    frame = _hex(s, param)
    chipnote = ""
    if chip is not None:
        if s["kind"] not in ("action", "read"):
            raise ValueError("--chip 只对 698 帧有效, 帧 %s 是 %s(645), 645 无第二芯片地址" % (s["id"], s["kind"]))
        frame = retarget_frame(frame, chip)
        chipnote = "  [发给 %s, AF=0x%02X]" % (chip_of(frame), _norm_chip(chip))
    ser, own = ser_shared, False
    if ser is None:
        ser = open_com()
        own = True
    what = s["name"]           # 只给功能名 —— 协议格/方向格由 loglabel 出, 帧 id 不进功能名
    try:
        rx = tx_recv(ser, frame, wait=wait, tag=s["id"],
                     peer=_chip_name(chip) if chip is not None else "", what=what)
    finally:
        if own:
            ser.close()
    verdict, reason = machine_verdict(s, rx)
    res = {"id": s["id"], "name": s["name"], "kind": s["kind"],
           "tx": frame.hex(" ").upper(), "tx_len": len(frame),
           "rx": rx.hex(" ").upper() if rx else "", "rx_len": len(rx),
           "verdict": verdict, "reason": reason,
           "expect": s.get("expect", ""), "evidence": s.get("evidence", ""),
           "apdu": split_apdu(rx).hex(" ").upper() if (rx and split_apdu(rx)) else ""}
    if chipnote:
        res["chip"] = chip_of(frame)
    if not _json:
        print("\n== send %s | %s%s" % (s["id"], s["name"], chipnote))
        _print_kind_decode(s, rx)
        print("期望:", s.get("expect", ""))
        print("VERDICT: %s   理由: %s" % (verdict, reason))
    return res




# ============================ 在线冒烟(工程健康验收) ============================
# 默认电池 = 只读 + 进厂内(覆盖 645 与 698 两条协议路径, 不写任何 EEPROM/冻结记录).
# --actions 才追加会写冻结记录的瞬时冻结动作帧(4-1 触发, 会留库, 默认不开).
SMOKE_DEFAULT = ["645.factory",
                 "698.read.elect.total_200A0000",
                 "698.read.freeze.immed_block",
                 "698.read.freeze.min_block"]


SMOKE_ACTIONS_EXTRA = ["698.action.freeze.immed"]




def smoke_verdict(s, rx):
    """冒烟专用判读: 只证"链路+组帧+应答结构"健康, 不看 needs_external/落库证据.
    与 machine_verdict 的区别: 冻结读块等 needs_external 帧在此按传输层硬判,
    结构应答(0x85)即 PASS; 0xEE/无应答/形态错 = FAIL."""
    rx = rx or b""
    kind = s.get("kind")
    if kind == "action":
        if not rx:
            return ("PASS", "广播动作静默属常态(是否真冻结看 runcase/回读/断点)")
        d = decode_action_ack(rx)
        if d and d.get("service") == "ActionResponse" and d.get("dar") == 0:
            return ("PASS", "ActionResponse DAR=0")
        if d and d.get("service") == "ErrorResponse":
            return ("FAIL", "ErrorResponse DAR=%d(%s)" % (d["dar"], DAR.get(d["dar"], "?")))
        return ("FAIL", "动作应答形态非 ActionResponse/ErrorResponse")
    if kind == "read":
        ud = split_apdu(rx)
        rec = (_merged_check(s).get("expect") == "get_rec")   # 记录读须 GetResponseRecord 85 03
        if ud and ud[0] == 0x85:
            if rec:
                if len(ud) > 1 and ud[1] == 0x03:
                    return ("PASS", "GetResponseRecord(85 03) 记录对象可读(存在性即说明可回读)")
                svc = ud[1] if len(ud) > 1 else 0
                return ("FAIL", "记录对象服务字节=0x%02X, 须走 GetRequestRecord(85 03); 普通 GET 只回空" % svc)
            return ("PASS", "GetResponse(0x85) 链路+对象可达(内容/落库不在冒烟范围)")
        if ud and ud[0] == 0xEE:
            return ("FAIL", "ErrorResponse DAR=%d(%s); 链路已通, 疑对象/状态, 查 needs_factory"
                    % (252 + ud[2], DAR.get(252 + ud[2], "?")))
        if not rx:
            return ("FAIL", "无应答")
        return ("FAIL", "应答形态非 0x85/0xEE: " + rx[:16].hex(" ").upper())
    if kind == "645":
        c = _merged_check(s)
        if c.get("expect") == "tail":
            tail = bytes.fromhex(_clean_hex(c.get("param", "")))
            if tail and rx.endswith(tail):
                return ("PASS", "应答尾 " + tail.hex(" ").upper())
            return ("FAIL", "应答尾不符" + ((", 期望 " + tail.hex(" ").upper()) if tail else ""))
        return ("PASS", "有应答") if rx else ("FAIL", "无应答")
    return ("PASS", "有应答") if rx else ("FAIL", "无应答")




def smoke(wait=3.0, actions=False, raw=False, repeat=1, _json=False):
    """在线冒烟验收: 开一次 COM3, 按电池逐帧发送并用传输层硬判过.
    全部 PASS -> HEALTHY(exit 0); 有 FAIL -> UNHEALTHY(exit 1). --actions 才发冻结动作."""
    ids = list(SMOKE_DEFAULT) + (list(SMOKE_ACTIONS_EXTRA) if actions else [])
    specs = []
    for i in ids:
        m = resolve(i)
        if len(m) != 1:
            print("冒烟: 帧 %r 在目录无唯一匹配(%d 条), 先修 SPECS" % (i, len(m)))
            return 2
        specs.append(m[0])
    try:
        ser = open_com(raw=raw)
    except Exception as e:
        reason = "open_com 失败: %s" % e
        print("\n==== SMOKE RESULT: UNHEALTHY ====")
        print(reason)
        if _json:
            _pjson({"result": "UNHEALTHY", "reason": reason, "items": []})
        return 1
    transport = "RawCom(ctypes 直连)" if getattr(ser, "raw_com", False) else "pyserial COM3 9600 8E1"
    rounds = max(1, repeat)
    print("冒烟: %d 帧 x %d 轮 | 传输: %s%s" % (len(specs), rounds, transport,
                                            "  [含写记录动作]" if actions else ""))
    items = []
    try:
        for rnd in range(1, rounds + 1):
            if rounds > 1:
                print("\n--- 第 %d 轮 ---" % rnd)
            for s in specs:
                frame = _hex(s)
                rx = tx_recv(ser, frame, wait=wait, tag=s["id"],
                             peer=s.get("peer", ""), what=s["name"])
                v, reason = smoke_verdict(s, rx)
                items.append({"round": rnd, "id": s["id"], "name": s["name"],
                              "kind": s.get("kind"), "transport": transport,
                              "tx_len": len(frame), "rx_len": len(rx),
                              "rx": rx.hex(" ").upper() if rx else "",
                              "verdict": v, "reason": reason})
                tag = str(rnd) if rounds > 1 else ""
                print("SMOKE %-3s %-38s %-5s %s" % (tag, s["id"], v, reason))
    finally:
        ser.close()

    order, byid = [], {}
    for row in items:
        if row["id"] not in byid:
            byid[row["id"]] = []
            order.append(row["id"])
        byid[row["id"]].append(row)
    print("\n--- 汇总(按帧, %d 轮) ---" % rounds)
    nfail = 0
    for fid in order:
        rows = byid[fid]
        worst = "FAIL" if any(r["verdict"] == "FAIL" for r in rows) else "PASS"
        nfail += (worst == "FAIL")
        print("  %-38s %s  (%d/%d 轮 PASS)" % (fid, worst,
                                               sum(r["verdict"] == "PASS" for r in rows), len(rows)))
    healthy = nfail == 0
    print("\n==== SMOKE RESULT: %s ====" % ("HEALTHY" if healthy else "UNHEALTHY"))
    print("说明: 硬判只证 链路+组帧+应答结构 健康; 数值/是否真落库看 runcase + IAR evidence。")
    if _json:
        _pjson({"result": "HEALTHY" if healthy else "UNHEALTHY", "transport": transport,
                "rounds": rounds, "items": items})
    return 0 if healthy else 1




# ============================ 用例层(替换旧 SEQUENCES) ============================
CASES = {
    "4-1": {
        "name": "瞬时冻结: 进厂内 -> 广播瞬时冻结 -> 落库读回",
        "pre": "需开盖或已在厂内。4-1 是唯一需发触发帧的冻结事件。",
        "steps": [
            {"send": "645.factory", "expect": "应答尾 9F 00 D5 16 = 进厂内 OK(超时重发≤3)",
             "note": "前置动作: 后续冻结动作需厂内安全判定放行"},
            {"wait": 1.0, "note": "刚开/重开串口后稍等, 防 CP210x 桥瞬时静默"},
            {"send": "698.action.freeze.immed",
             "expect": "ActionResponse DAR=0 或静默; 判过= Save_FrezData(r0=13) 命中",
             "evidence": "IAR 断点 Save_FrezData/Write_FrezData (r0=13) 命中"},
            {"wait": 3.0, "note": "广播冻结触发表写 EEPROM, 会短暂不响应; 等回落再读回(实测约几十秒内恢复)"},
            {"send": "698.read.freeze.immed_block",
             "expect": "应答 85 03 含瞬时冻结记录(序号+冻结时间); 与触发前比出现新时标=已落库",
             "note": "记录读须走 GetRequestRecord; 时标需人工/IAR 核对"},
        ],
        "pass": "所有串口步骤无 FAIL; 落库由「GetRequestRecord 回读出现新冻结时标」或「IAR Save_FrezData 命中」二者取一证明。",
        "evidence": ["IAR Save_FrezData(r0=13) 命中", "回读记录 OAD 50000200 出现新时标"],
    },
    "4-2": {
        "name": "分钟冻结: 真实整分自然触发 -> 落库读回比对",
        "pre": "已在厂内或能开盖; 触发是固件真实整分边界(MSG_MinStep), 无触发帧, 需等待。",
        "steps": [
            {"note_only": True,
             "text": "不发送触发帧: 等待真实整分边界自然到点(Run_TaskFreeze 收 MSG_MinStep)。跨 1-2 个整分以累积记录; 观察 IAR Write_FrezData(:374) 写库。"},
            {"send": "698.read.freeze.min_block",
             "expect": "应答 85 03 含分钟冻结记录; 与 :374 写库内容比对; 无行=未落库或该通道未投运",
             "evidence": "时标落在真实整分且电量与固件写库一致"},
        ],
        "pass": "GetRequestRecord 读回时标落在真实整分且电量与固件 Write_FrezData 写库一致。",
        "evidence": ["回读记录 OAD 50020200", "IAR 断点 Write_FrezData(TaskFreeze.c:374)"],
    },
}




def _print_case(cid):
    c = CASES[cid]
    print("== 用例 %s | %s" % (cid, c["name"]))
    print("前置:", c.get("pre", ""))
    for i, st in enumerate(c["steps"], 1):
        if "send" in st:
            m = resolve(st["send"])
            extra = (" | %s" % m[0]["name"]) if len(m) == 1 else ""
            print("[%d] 发送 %s%s" % (i, st["send"], extra))
            if st.get("expect"):
                print("     期望: %s" % st["expect"])
            if st.get("evidence"):
                print("     证据: %s" % st["evidence"])
            if st.get("note"):
                print("     注: %s" % st["note"])
        elif "wait" in st:
            print("[%d] 等待 %.1fs" % (i, st["wait"]))
        elif st.get("note_only"):
            print("[%d] (不发帧) %s" % (i, st.get("text", "")))
    print("判过口径:", c.get("pass", ""))
    if c.get("evidence"):
        print("证据来源:", " ; ".join(c["evidence"]))




def plan(task=None):
    """打印用例/相关帧序列(不发). task 如 '4-1'/'4-2'/'common'."""
    if task is None:
        print("== 用例 ==")
        for cid, c in CASES.items():
            print("  %-8s %s" % (cid, c["name"]))
        print("用法: plan <用例id|tag> ; 例: plan 4-1")
        return 0
    if task in CASES:
        _print_case(task)
        return 0
    matched = specs_for(task)
    print("任务 %s 无预定义用例; 该 tag 相关帧:" % task)
    if not matched:
        print("  (无)  可用: cases / list / plan 4-1 / plan 4-2")
        return 0
    for s in matched:
        print("  - %-38s %s" % (s["id"], s["name"]))
        print("      期望: %s" % s.get("expect", ""))
    return 0




def runcase(case_id, wait=3.0, dry=False, _json=False):
    """按序执行一个用例的帧步骤(整个用例只开一次串口). --dry 全程不碰 COM3."""
    if case_id not in CASES:
        raise KeyError("未知用例 %r; 可用: %s" % (case_id, ", ".join(CASES)))
    case = CASES[case_id]
    print("== runcase %s | %s%s" % (case_id, case["name"], "  [DRY]" if dry else ""))
    print("前置:", case.get("pre", ""))
    ser = None
    saw_factory = False
    any_fail = any_tbd = False
    n_send = 0
    rows = []
    try:
        if not dry:
            ser = open_com()
        for i, st in enumerate(case["steps"], 1):
            row = {"step": i}
            if "wait" in st:
                row["type"] = "wait"
                row["sec"] = st["wait"]
                print("[%d] 等待 %.1fs" % (i, st["wait"]))
                if ser:
                    time.sleep(st["wait"])
            elif st.get("note_only"):
                row["type"] = "note"
                row["text"] = st.get("text", "")
                print("[%d] (不发帧) %s" % (i, st.get("text", "")))
            else:
                row["type"] = "send"
                m = resolve(st["send"])
                if len(m) != 1:
                    row["verdict"], row["reason"] = "FAIL", "目录无/歧义帧 %r(匹配 %d)" % (st["send"], len(m))
                    any_fail = True
                    print("[%d] SEND %s -> FAIL: %s" % (i, st["send"], row["reason"]))
                    rows.append(row)
                    continue
                s = m[0]
                n_send += 1
                if s["id"] == "645.factory":
                    saw_factory = True
                frame = _hex(s)
                row["id"], row["name"] = s["id"], s["name"]
                row["tx"] = frame.hex(" ").upper()
                if dry:
                    row["verdict"] = "DRY"
                    shown = frame.hex(" ").upper()
                    print("[%d] [DRY] send %-38s (%dB) %s" % (i, s["id"], len(frame), shown))
                    print("     期望: %s" % (st.get("expect") or s.get("expect", "")))
                    rows.append(row)
                    continue
                # 步骤头(`[%d]` 那个步号是**编排上下文**, 帧行上没有)与帧行并存:
                #   步骤头说"这是第几步", 帧行说"这一帧是什么协议/发给谁/干什么".
                print("[%d] send %s | %s" % (i, s["id"], s["name"]))
                rx = tx_recv(ser, frame, wait=wait, tag=s["id"],
                             peer=s.get("peer", ""), what=s["name"])
                v, reason = machine_verdict(s, rx)
                row["rx"] = rx.hex(" ").upper() if rx else ""
                row["verdict"], row["reason"] = v, reason
                if s.get("needs_factory") and not saw_factory:
                    print("     WARN: 该帧需厂内(needs_factory); 若未先 645.factory 会 DAR=MatchAuth")
                print("     期望: %s" % (st.get("expect") or s.get("expect", "")))
                print("     VERDICT: %-4s %s" % (v, reason))
                any_fail = any_fail or v == "FAIL"
                any_tbd = any_tbd or v == "TBD"
            rows.append(row)
    finally:
        if ser:
            ser.close()

    if dry:
        overall = "DRY"
    elif any_fail:
        overall = "FAIL"
    elif any_tbd:
        overall = "TBD"
    elif n_send == 0:
        overall = "PASS(无发送步骤)"
    else:
        overall = "PASS(串口侧)"
    print("\n--- case %s 汇总: %d 个 send 步骤" % (case_id, n_send))
    print("RESULT: %s" % overall)
    print("判过口径(科学判据, 需人工核对):", case.get("pass", ""))
    if case.get("evidence"):
        print("证据来源:", " ; ".join(case["evidence"]))
    if _json:
        _pjson({"case": case_id, "name": case["name"], "result": overall, "steps": rows})
    if overall == "DRY":
        return 0          # 预演成功本身即是成功(不碰串口, 无 PASS/FAIL 语义)
    return verdict_exit(overall)   # 契约单点: PASS*→0 / FAIL*→1 / TBD 等→2




# ============================ 命令输出 ============================
def _pjson(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")




def cmd_list(tag, as_json):
    rows = specs_for(tag) if tag else SPECS
    if as_json:
        _pjson({"frames": [_snapshot(s) for s in rows]})
        return 0
    if not rows:
        print("(无帧)")
        return 0
    for s in rows:
        print("%-38s %-22s kind=%-6s tags=%s" % (s["id"], s["name"], s.get("kind", ""),
                                                 ",".join(s.get("tags", []))))
    print("共 %d 条; 叠加层: %s" % (len(rows), _OVERLAY_PATH))
    return 0




def cmd_search(kw, as_json):
    kw = (kw or "").strip()
    hits = [s for s in SPECS if not kw or kw.lower() in _searchable(s)]
    if as_json:
        _pjson({"query": kw, "matches": [_snapshot(s) for s in hits]})
        return 0
    if not hits:
        print("search %r: 无匹配" % kw)
        return 1
    print("search %r: %d 条" % (kw, len(hits)))
    for s in hits:
        print("  %-38s %-22s kind=%-6s oad=%-9s omd=%-9s tags=%s"
              % (s["id"], s["name"], s.get("kind", ""), s.get("oad", ""),
                 s.get("omd", ""), ",".join(s.get("tags", []))))
    return 0




def cmd_show(token, as_json):
    s = _one(token, "show")
    if as_json:
        _pjson(_snapshot(s))
        return 0
    print("%s | %s" % (s["id"], s["name"]))
    print("kind=%s tags=%s alias=%s" % (s["kind"], ",".join(s.get("tags", [])),
                                        ",".join(s.get("alias", []))))
    if s.get("oad"):
        print("oad=%s" % s["oad"])
    if s.get("omd"):
        print("omd=%s" % s["omd"])
    hx = _hex(s)
    print("hex(%d B): %s" % (len(hx), hx.hex(" ").upper()))
    print("expect:", s.get("expect", ""))
    if s.get("evidence"):
        print("evidence:", s["evidence"])
    if s.get("needs_factory"):
        print("needs_factory: True")
    if s.get("check"):
        print("check:", s["check"])
    if s.get("note"):
        print("note:", s["note"])
    return 0




def cmd_dry(token, as_json, param=None, chip=None):
    s = _one(token, "dry")
    try:
        hx = _hex(s, param)
    except ValueError as e:
        print("DRY %s 无法组帧: %s" % (s["id"], e))
        return 2
    note = ""
    if chip is not None:
        if s["kind"] not in ("action", "read"):
            print("DRY %s: --chip 只对 698 帧有效, 该帧是 %s(645), 645 无第二芯片地址" % (s["id"], s["kind"]))
            return 2
        hx = retarget_frame(hx, chip)
        note = "  [改发 %s, AF=0x%02X]" % (chip_of(hx), _norm_chip(chip))
    if as_json:
        snap = _snapshot(s, param)
        snap["hex"], snap["len"] = hx.hex(" ").upper(), len(hx)
        if note:
            snap["chip"] = chip_of(hx)
        _pjson(snap)
        return 0
    print("DRY %s (%dB): %s%s" % (s["id"], len(hx), hx.hex(" ").upper(), note))
    print("kind=%s expect: %s" % (s["kind"], s.get("expect", "")))
    return 0




def cmd_cases(as_json):
    if as_json:
        _pjson({"cases": [{"id": cid, "name": c["name"]} for cid, c in CASES.items()]})
        return 0
    print("== 用例 ==")
    for cid, c in CASES.items():
        print("  %-8s %s" % (cid, c["name"]))
    print("执行: runcase <id> [--dry]")
    return 0




# ============================ 对表操作(语义层: main/脚本直接调, 不拼帧) ============================
# 底层(chip_addr/retarget_frame/send_frame)管"帧+选芯", 本层管"一个对表操作=发什么+怎么判".
# 通用约定: 都需外部开好的 ser; 默认管理芯, 要打计量芯就传 chip="计量芯"(698 才有 chip 维度, 645 无).
# 判过 = 结构层判定(PASS/TBD/FAIL); 数值/真落库靠回读或 IAR evidence(见判读词表).


_FREEZE_SUBCLASS_NAME = FREEZE_SUBCLASS_NAME   # 子类号→名字, 来自标准对象模型 p698(通用)


_EVENT_CODE_NAME = EVENT_CODE_NAME             # 事件编码→名(698 事件类型码); 编码即 OAD 记录 byte1


_EVENT_REC_OAD = EVENT_REC_OAD                 # 事件编码 → 事件记录对象 OAD(30<码>0B<属性>)



# 事件记录**请求属性字节**: 只有 Class 24(A/B/C 类事件)与别不同, 其余一律 0x02。
# 源 = 固件 `DLT698App.c:2951+` `TAB_RecordObj[]` 的 Class/evenum 两列, 规则在 `CMD_GetRequestRecord`
#      (:4806-4832): Class 9/7 ⇒ 必须 ==2; Class 24 ⇒ 必须 ∈ [10-evenum, 9], 且
#      `id = 表项.id + pOAD[2] + evenum - 10` ⇒ **属性字节选的是事件级别**, `10-evenum` = 表里那一项的基级。
#    2026-09-17 实表 A/B 证实(进厂内后): 过载/失压 02·06 ⇒ DAR=4, 07·08·09 ⇒ 规范 85 03;
#    功率反向 06·07·08·09 ⇒ 规范 85 03 —— 边界恰随 evenum 3→4 左移一格, 与 10-evenum 吻合。
# ⚠ **不在本表里的编码一律按 0x02 发**(Class 9 冻结与 Class 7 普通事件都吃这个值 —— 它们才是多数)。
#    判"该不该进本表"的唯一凭据是固件那张表的 Class 列, **不是**"发 02 被拒了就试别的":
#    被拒的现象是 `DAR=4(DAR_Undefined)`, 与"这个事件根本没登记/OAD 写错"长得不一样才怪(都可能是 4),
#    所以宁可来这儿查表。0x00-0x04 未登记进 EVENT_REC_OAD(读不了), 属性先记着, 补登记时直接取用。
EVENT_REQ_ATTR = {
    0x00: 0x07,   # 失压 30000B0A Class24 evenum3 ⇒ 基级=A相 ⇒ 7
    0x01: 0x07,   # 欠压 30010B0A Class24 evenum3
    0x02: 0x07,   # 过压 30020B0A Class24 evenum3
    0x03: 0x07,   # 断相 30030B0A Class24 evenum3
    0x04: 0x07,   # 失流 30040B0A Class24 evenum3
    0x05: 0x07,   # 过流 30050B0A Class24 evenum3
    0x06: 0x07,   # 断流 30060B0A Class24 evenum3
    0x07: 0x06,   # 功率反向 30070B0A Class24 **evenum4**(VER_20Edit 取 #else 支) ⇒ 基级=总 ⇒ 6
    0x08: 0x07,   # 过载 30080B0A Class24 evenum3 ⇒ 基级=A相(ID_OverLoadA=21) ⇒ 7
    0x0B: 0x06,   # 反向无功需量超限 300B0B0A Class24 evenum4 ⇒ 6
}




def _event_req_attr(code):
    """事件编码 → 请求属性字节(不在 `EVENT_REQ_ATTR` 里的一律 0x02)。见该表上方说明。"""
    return EVENT_REQ_ATTR.get(_event_code(code), 0x02)




def _rec_none_reason(ud, what="记录"):
    """读记录**拿不到行**时的一句原因 —— 四种必须分得开(读得出 ud 与没读到是两回事): 静默 /
    被 DAR 打回 / **记录区为空** / 解不出行。**判据只这一份**: 各读回函数各写一遍的话,
    同一个现象会在不同子项里叫不同名字, 而"基线本来就没有记录"与"我们解码器不认"最容易被混成一句。

    `what` 只进文案(如 '过载')。返回 str; 调用方拿去做 `rec(...)` 的 why, **不参与判判定**。
    """
    if not ud:
        return "静默(ud 空)"
    _dar = dar_from_ud(ud)
    if _dar is not None:
        return "读回被拒 DAR=%d(%s)" % (_dar, DAR.get(_dar, "?"))
    _n = ud_record_count(ud)
    if _n == 0:
        return "记录区为空(%s 0 条)" % what
    if _n is not None:
        return "应答里有 %d 条记录却解不出行(ud=%s)" % (_n, ud.hex(" "))
    return "解不出记录行(ud=%s)" % ud.hex(" ")




def _event_code(code):
    """把 事件名(中文/别名) 或 事件编码(int/hex-str) 归一成 事件编码 int. 例 '编程'/0x12/'12'/'0x12'."""
    if not isinstance(code, str):
        return int(code) & 0xFF
    s = code.strip().lower()
    # ① 中文名(取括号前基础名; 容忍 时钟故障(VER_20Edit) 这类带后缀名)
    for k, n in _EVENT_CODE_NAME.items():
        if n.split('(')[0] == s or n == s:
            return k
    # ② 十六进制文本: '12' / '0x12' 或 补零 '12'
    return int(s, 16)




def _chip_name(chip):
    """chip 参数 → 中文芯片名(0x15=计量芯, 否则管理芯). 语义操作打印头用."""
    return "计量芯" if _norm_chip(chip) == 0x15 else "管理芯"




# 脚本入口参数守卫: 实现已迁 common/cli.py(2026-09-10) —— 它是**机制**(argv 认不认), 零协议/零画像成分,
# 长在 L2 语义层的后果是"不认表"的入口脚本(_init_meter.py)想用它就得 import 本模块、连带拽进 project 画像。
# 仍以 CB.guard_argv 的名字可用(9 个 _test_*.py 与 CLAUDE.md 的写法不变); 详见 common/cli.py 的模块 docstring。
from common.cli import guard_argv  # noqa: E402  (重导出, 供 CB.guard_argv 调用点)


# 注: 原先这里有个 `_opout` —— 判定行的打印出口。字形定义本来就在 common/loglabel, 它只是
#   `if quiet: return` + 一次 print, 已一并下沉为 `common.loglabel.opout`(见该函数 docstring)。
#   本文件仍以 `_opout` 别名用它(下面三十来处调用点一字未改), 与 `guard_argv` 同一套做法。
def enter_factory(ser, wait=3.0):
    """发送 → 管理芯: 进厂内(645 广播 0x1F 工厂模式) → 返回 verdict('PASS'/'FAIL'/'TBD').
    发出的帧 = SPECS '645.factory'(广播 AA 通配), 逐字节:
      FE FE FE FE 68 AA AA AA AA AA AA 68 1F 03 42 88 32 EA 16
    应答应答尾 9F 00 D5 16 = OK(厂内常驻, 安全判定 Chk_SafeMode 放行 0x14 写/698 动作)."""
    return send("645.factory", wait=wait, ser_shared=ser)["verdict"]




# 645 退厂内/退编程态: 0x1F / LEN=3 / DI=[0F AA 00], 体 `42 DD 33`(= 明文 0F AA 00 加 0x33)。
# 通路的**证伪历史**: 旧文档写"厂内态无串口退出路径, 只能断电/复位"(本仓 CLAUDE.md/总纲 §10.2/
# _restore_all.py 文件头各一份), 2026-09-10 实测推翻 —— 见 exit_factory 的 docstring。
EXIT_FACTORY_645 = bytes.fromhex("0F AA 00")




def exit_factory(ser, wait=3.0):
    """发送 → 管理芯: **退出**厂内/编程态(645 0x1F 0F AA 00) → 返回 verdict('PASS'/'FAIL'/'TBD').

    发出帧 = SPECS '645.exit_factory'(广播 AA 通配):
      FE FE FE FE 68 AA AA AA AA AA AA 68 1F 03 42 DD 33 40 16
    应答应答尾 9F 00 D5 16 = 受理。

    通路(DLT645Link.c:476 `case 0x1F:` → CMD_ReadPLCAddr(须 LEN==0x02&&DI0==0xAF, 否则 ER_FRAME;
    本帧 LEN=3 故它回 ER_FRAME 被忽略) → 落到 CMD_ExtendIns0x1F_FDW → `case 0x0f: FDW_FacMode(pFrame)`):
      DLT645App.c:3566 `FDW_FacMode`: `pFrame[LEN]==3 && pFrame[DI1]==0xaa` 那一支 → `Set_PrgTimer(0)`。
      **这一支没有任何判定**(进厂内那支 `DI1==0x55` 才要合盖/已在编程态) ⇒ 只要发得出就退得了。
    实测(2026-09-10): 发前 g_PrgTimer[0]=255 → 发后 =0; 回读是 SWD 直读画像 `swdbg.resolve.resolve("g_PrgTimer")`。

    ⚠ 用它的时机: 它一发, 后续 698 动作/0x14 写全会被安全判定打回 ER_PSWD / DAR_MatchAuth ——
      凡"跑完测试收拾台面"要排在所有受控步骤**之后**(见 scripts/_restore_all.py 第 [5a] 步)。
    """
    return send("645.exit_factory", wait=wait, ser_shared=ser)["verdict"]




def read_clock(ser, chip=None, wait=3.0, quiet=False):
    """发送 → <管理芯/计量芯>: 读表钟(698 GetRequest OAD 40000200) → 时间串或 None(本函数自打印).
    发出的帧(管理芯, AF=0x05), 逐字节:
      68 17 00 43 05 11 11 11 11 11 11 A1 68 92 05 01 03 40 00 02 00 00 2B 13 16
      APDU = 05 01 03 GetRequest PIID=03 40 00 02 00 时钟OAD 00 无时标标志.
    chip='计量芯' → 同帧只把 AF 0x05 改 0x15(管理芯整帧透传, 应答由 计量芯 出), 逐字节:
      68 17 00 43 15 11 11 11 11 11 11 A1 10 C9 05 01 03 40 00 02 00 00 2B 13 16
    (本帧字节 == SPECS '698.read.time'; chip='计量芯' 时的帧 == 同一帧改 AF 后之帧.)"""
    head, peer = "读表钟", _chip_name(chip)
    frame = frame_698(build_read_apdu(0x03, "40000200"), addr=chip_addr(chip))
    rx = send_frame(ser, frame, wait=wait, tag="read_clock", peer=peer, what=head)
    ts = decode_clock(rx)
    opout(head, frame, (ts if ts else "读钟无应答(非 85 01 带 1C 时标)"),
           ok=bool(ts), quiet=quiet)
    return ts




# ============================ 参量读写通用积木(写参量能力 · 2026-09-09) ============================
# 给"调节/配置写"(阶梯·费率·结算日等)用的通用 645 载体: 任意 DI 都能 0x11 读 / 0x14 受控写。
# 域结构(受控字节/值排布)随 DI 家族各异 → 由上层按语义组好 domain_hex 传入, 本载体只管发+判 0x94;
# 具体 DI 的语义仍落 p698 / 各类型化的高层动词(如 write_billday), 脚本不拼域。费控风格 style 无
# 645/698 写入口(出厂烙死, 见 TaskFreeze.c:875 只读当 TAB_DispPara[style] 下标), 不在本载体覆盖范围。
def _di_wire(di_hex):
    """645 DI 人类串(高组先, 如 '04000B01') → 线上字节(低组先, 反序 01 0B 00 04).
    p645 里 BILLDAY_DI_HEX=04000B01(显示) 与 BILLDAY_READ_DI=010B0004(线上) 的差别即此。
    通用载体统一吃人类串、内部反转, 反转只落这一处(协议单点)。"""
    return bytes.fromhex(di_hex)[::-1]




def read_param_di(ser, di_hex, wait=2.0, head=None, quiet=False):
    """发送 → 管理芯: 645 0x11 读任意 DI → 值字节(自 DI 回显 4B 后起)或 None(本函数自打印).
    di_hex: 人类串(高组先, 如 '04000B01'), 内部反转为线上序。协议知识: 0x11 读 / 应答 0x91 回显 DI;
    组帧自动 +0x33。值结构随 DI 家族各异(结算日=时/日), 由调用方按语义解; 本载体只取「DI 之后的值字节」,
    不猜格式(协议单点)。"""
    # 功能名**不带协议** —— 协议那一格是帧自己的属性(`frame_645` 组帧那一刻钉上的), 别在这儿再写一遍
    head = head or ("读 DI %s" % di_hex.upper())
    frame = frame_645(0x11, _di_wire(di_hex), addr=TABLE_ADDR)
    rx = send_frame(ser, frame, wait=wait, tag="rd_" + di_hex, peer="管理芯", what=head)
    cmd, seg, note = decode_645_reply(rx)
    if cmd != 0x91 or len(seg) < 4:
        opout(head, frame,
               "应答非 0x91(实 0x%02X) 或无 DI 回显" % (cmd if cmd is not None else 0), ok=False,
               quiet=quiet)
        return None
    val = seg[4:]          # 跳过 DI 回显 4B(线上序)
    opout(head, frame,
           "值[%dB]=%s" % (len(val), val.hex(" ").upper()), quiet=quiet)
    return val




def write_param_di(ser, di_hex, value_hex, wait=2.0, tag="wr", head=None, quiet=False):
    """发送 → 管理芯: 645 0x14 受控写任意 DI(需先 enter_factory) → (verdict, note). 本函数自打印.
    di_hex: 人类串(高组先, 如 '04000B01'), 内部反转为线上序作帧头; value_hex: 该 DI 数据域【DI 之后】的
    值明文 hex(受控字节 + 值排布随 DI 家族各异, 结算日 = 02 + 00×8 + 日, 见 _billday_value), 由上层按语义
    组好传入, 本载体只发 + 判 0x94, 不猜值结构(协议单点)。协议知识: 0x14 写 / 应答 0x94=成功 /
    0xD4=拒(带错误码); 组帧自动 +0x33。"""
    head = head or ("0x14 写 DI %s 值=%s%s" % (
        di_hex.upper(), value_hex[:8].upper(), "…" if len(value_hex) > 8 else ""))
    frame = frame_645(0x14, _di_wire(di_hex) + bytes.fromhex(value_hex), addr=TABLE_ADDR)
    rx = send_frame(ser, frame, wait=wait, tag=tag, peer="管理芯", what=head)
    cmd, seg, note = decode_645_reply(rx)
    if cmd == 0x94:
        opout(head, frame, "0x14 写成功(94=14|0x80)", quiet=quiet)
        return "PASS", "0x14 写成功"
    if cmd == 0xD4:
        note = "0x14 被拒 D4 " + (note or seg.hex(" "))
        opout(head, frame, note, ok=False, quiet=quiet)
        return "FAIL", note
    opout(head, frame, "写无 0x94 应答" + (("(命令 0x%02X)" % cmd) if cmd is not None else ""),
           ok=False, quiet=quiet)
    return "FAIL", "无 0x94 应答"




def read_billday(ser, wait=2.0):
    """发送 → 管理芯: 读第1结算日(645 0x11 读 DI 04000B01) → (时, 日) 或 None(本函数自打印).
    当前应为 (0,5)=每月5号0点. 发出的帧(与 overlay 'user.rd.billday.d1' 同字节), 逐字节:
      FE FE FE FE 68 11 11 11 11 11 11 68 11 04 34 3E 33 37 27 16
      数据域 -0x33 = 01 0B 00 04(DI) | 00 05(值: 时0/每月5号0点; 两个值字节都是 BCD)."""
    head = "读第1结算日"
    frame = frame_645(0x11, BILLDAY_READ_DI, addr=TABLE_ADDR)   # 645 结算日 DI 来自标准对象模型 p645
    rx = send_frame(ser, frame, wait=wait, tag="read_billday", peer="管理芯", what=head)
    cmd, seg, _ = decode_645_reply(rx)
    if cmd != 0x91 or len(seg) < 6:
        opout(head, frame, "应答非 0x91(实 0x%02X) 或无值" % (cmd if cmd is not None else 0),
               ok=False)
        return None
    try:
        h, d = unbcd8(seg[-2]), unbcd8(seg[-1])       # 线上是 BCD: 固件读侧 DLT645App.c:5781 用 HEX_BCD 编出去
    except ValueError as e:
        opout(head, frame, "回读值不是 BCD: %s" % e, ok=False)
        return None
    opout(head, frame, "时=%d 日=%d → 每月%d号0点" % (h, d, d))
    return (h, d)




def _billday_value(day):
    """0x14 写第1结算日 DI=04000B01 的【DI 之后】值明文(与 overlay v05/v06 解密一致, DI 由 write_param_di
    从人类串反序生成), 逐字节:
    02(DAT0=受控写, 需厂内) | 00×7(空) | <BCD(时0)> <BCD(day)>(值: 时0/每月<day>号0点)."""
    day = int(day)
    if not (1 <= day <= 31):
        raise ValueError("结算日 day 需 1..31, 实为 %r" % day)
    return b"\x02" + b"\x00" * 7 + bytes([bcd8(0), bcd8(day)])    # 时/日须 BCD: 固件 DLT645App.c:2224 `Is_nBCD` 不过就整条跳出(日==28 发 0x28, 发 0x1C 会被当非BCD拒掉)




def write_billday(ser, day, wait=2.0):
    """发送 → 管理芯: 写第1结算日=每月 <day> 号0点(645 0x14 受控写, 需先 enter_factory)
    → (verdict, 说明). 本函数自打印 TX. 发出的帧(day=6, 与 overlay 'user.wr.billday.d1.v06' 同字节), 逐字节:
      FE FE FE FE 68 11 11 11 11 11 11 68 14 0E 34 3E 33 37 35 33 33 33 33 33 33 33 33 39 3A 16
      day=5 与 overlay 'user.wr.billday.d1.v05' 同字节:
      FE FE FE FE 68 11 11 11 11 11 11 68 14 0E 34 3E 33 37 35 33 33 33 33 33 33 33 33 38 39 16
      数据域 -0x33 = 01 0B 00 04(DI 线上序) | 02 | 00×7 | 00 <day>(两帧只差末值字节与重算的 CS); 其它 day 同理.
    判过: 应答命令 0x94(94=14|0x80, 写成功); 0xD4=被拒(带错误码). 组帧/判过经通用载体
    write_param_di 单点(DI 反序 + _billday_value), 本函数只给 DI 人类串 + 值 + 头标."""
    head = "写第1结算日=每月%d号0点(0x14 DI 04000B01)" % day
    return write_param_di(ser, "04000B01", _billday_value(day).hex(), wait=wait,
                          tag="wr_billday_%02d" % day, head=head)




def billday_range_evidence(ser, day, want=None, settle=1.0, wait=2.0, tag=""):
    """写第1结算日 = `day` 并回读 → `(ok, detail)`; 读不到 → `ok=None`(**没做成**, 不是 FAIL)。

    `want=True` 期望这次写被收下(回读 == day); `want=False` 期望被拒(回读 != day);
    `want=None` 不预设, 只如实报"回读等于/不等于所写值"。
    规范那条界是「1 日至 28 日内的整点」, 固件的界在 `DLT645App.c:2227`(只收 `时<=23 && 日 1..28`)。
    """
    before = read_billday(ser)
    if not before:
        return None, "写前读结算日无应答 ⇒ 这一条没做成(%s)" % (tag or "")
    _v, note = write_billday(ser, day, wait=wait)
    time.sleep(settle)
    after = read_billday(ser)
    if not after:
        return None, "写后读结算日无应答 ⇒ 这一条没做成(%s)" % (tag or "")
    hit = after[1] == day
    detail = "%s写 %d 号: 写前 %d → 写后 %d(应答 %s)" % (
        ("%s " % tag) if tag else "", day, before[1], after[1], note)
    if want is None:
        return hit, detail
    return hit == bool(want), detail + " ← 期望%s" % ("收下" if want else "被拒")






def billday_rw_roundtrip(ser, settle=1.0, wait=2.0):
    """【写参量能力自证】用第1结算日(唯一本台可写的费控 DI 04000B01)证通用 0x14 写 + 0x11 读载体真能读写
    并恢复原样: 读现值 → 写一个与原值不同、且落在 1..31 内的日期 → 读回验等于所写值(据此分辨写生效还是卡住没写动) → 写回原值 → 读回验等于原值。
    判据(库内单点, 脚本不留): ①写应答 0x94 ②读回值字节==刚写 ③写回后==原值。逐步骤自打印 PASS/FAIL。
    返回 (all_ok, d0)。只动结算日参数, 需先 enter_factory; 不改表钟/其它参数, 跑完结算日恢复 d0(表无净变)。

    ⚠ **自恢复(try/finally, 2026-09-10 加)**: 本函数自己把结算日改成了 alt。若中途异常、或"写回 d0"
      那次没确认成功, 表会**留在 alt 号**上 —— 而 `scripts/_restore_all.py` 明文"不动结算日"
      (依据是"测试脚本跑完已自恢复"), 那个假设的兑现点就在这里。`d0` 只存在于本次调用的内存里,
      事后没人知道原值 ⇒ 只能由**发过帧的这一方**兜。恢复是 housekeeping, 与判过无关:
      res 该 False 还是 False, 兜底**不把失败吞成成功**(见本函数末尾)。
    """
    bd = read_billday(ser, wait=wait)
    if not bd:
        print("   !! 读结算日无应答(d0 不可得), 中止")
        return (False, None)
    d0 = bd[1]
    alt = d0 + 1 if d0 < 31 else d0 - 1
    res, back_ok = True, False      # back_ok = "写回 d0 那次确认成功了吗" = 兜底是否该启动
    try:
        print("\n== 结算日读写闭环: 现值 d0=%d → alt=%d → 恢复 d0=%d (判过全在库) ==" % (d0, alt, d0))
        for step, day, want in (("写 alt=%d" % alt, alt, alt), ("写回恢复 d0=%d" % d0, d0, d0)):
            v, note = write_billday(ser, day, wait=wait)      # 0x14(库内打印 0x94/0xD4)
            time.sleep(settle)                                # 等 EEPROM 回落
            rb = read_param_di(ser, BILLDAY_DI_HEX, wait=wait)   # 0x11 读回(库内打印值)
            got = rb[-1] if rb and len(rb) >= 2 else None
            okk = (v == "PASS" and got == want)
            print("   %s → 读回=%s(应=%d)  %s" % (step, got if got is not None else "-", want, "PASS" if okk else "FAIL"))
            res = res and okk
            back_ok = okk          # 循环末次 = 写回 d0 那次
        print("== 结算日读写闭环: %s   (净停在 d0=%d, 表无净变) ==" % ("PASS" if res else "FAIL", d0))
        return (res, d0)
    finally:
        if not back_ok:
            # 表可能停在 alt —— 不把状态恢复就出判定是**静默改参数**, 比跑失败坏。
            # ⚠ 这里**只恢复、不改判**: 走到这儿时 res 必为 False(或本就是异常退出), 失败信号已经在了;
            #   若在此把 res 抹成 True, 就正是"兜底把错误藏起来"。故本块不碰 res, 只打印。
            try:
                print("\n   !! 结算日兜底: 写回 d0 那次没确认成功, 表可能停在 %d 号 —— 再写一次每月%d号" % (alt, d0))
                write_billday(ser, d0, wait=wait)
                rb = read_param_di(ser, BILLDAY_DI_HEX, wait=wait)
                got = rb[-1] if rb and len(rb) >= 2 else None
                if got == d0:
                    print("   兜底结果: 表已恢复每月%d号(状态 OK, 但本轮判过不受影响)" % d0)
                else:
                    print("   !! 兜底回读未命中(实为 %s) —— 表结算日可能仍非 %d 号, 请人工核" % (got, d0))
            except Exception as exc:
                print("   !! 结算日兜底失败: %s —— 表结算日可能已非 %d 号, 请人工处理" % (exc, d0))




def rate_no_decode(raw):
    """`g_RateNo` 那一次 AA80 读回的**原始字节** → 费率号(1..C_RateNum)或 None. 本函数自打印.

    读由调用方做(裸 `watch.watch_vars(ser, ["g_RateNo"], tag="读当前费率号")`), 这里只解码 ——
    与 3-1 的 `rate_trace_decode` 同一条分家法。
    固件 g_RateNo=INT8U[1+2]: [0]=当前费率号值、[1][2]=CRC(TaskRate.c); 合法 1..C_RateNum(C_RateNum=4)。
    ⚠ 画像 g_RateNo size 已按固件数组 3B 核对; 只取 [0] 当费率号, 不把 CRC/邻居当值。"""
    if not raw or len(raw) < 1 or raw[0] == 0 or raw[0] > 4:
        print("   → 当前费率号读不出/g_RateNo[0] 非法(%r)" % (raw.hex(" ") if raw else None))
        return None
    print("   → 当前费率号 = 费率%d (g_RateNo[0], 合法 1..4)" % raw[0])
    return raw[0]




# ==================== 3-x 两套表切换设定(时区/时段 · 2026-09-10) ====================
# 为什么 3-2 与 11-1/11-2 都可建(同处一个 switch, 判定不一样, 但**两道判定在本台都放行**):
#   固件 DLT645App.c:1661 写「两套时区表切换时间」DI 000106、:1672 写「时段表切换时间」DI 000107,
#   **二者无 style 判定**; 同段 :1669 的费率/阶梯切换(000108/000109)写着
#   `if (TAB_MeterSty.style != TP_Local) return ER_D0D1`。
#   ⚠ **2026-09-16 订正**: 本节原写「本台非本地表, 故 11-1/11-2 死、3-2 活」——**那句是错的**。
#   本台 `TAB_MeterSty.style == TP_Local`(证据: `Config/MengXi/UserCfg.h:102` 走 `#define Local_Meter`
#   活动分支, `:344-345` 定义 `TP_Local 1`; `.out` 直读该字段得 1)。⇒ 两道判定**都放行**,
#   11-1/11-2 与 3-2 一样可测。同一条订正见本文件 4-7 段(`Check_BillFrezY` 的风格判定同理)。
# 整条链(改这段前先照这四条):
#   ① 645 0x14 写 → :1663 Is_nBCD(5) → nBCD_nHEX(5) → Set_ZoneSlotSw(id, &DAT8)
#   ② Set_ZoneSlotSw(TaskRate.c:407): Check_YYMMDDhhmm → Write_ParaData 落库 →
#        :429 若「当前表钟 >= 设定」→ Post_Message(MSG_MinStep) 立即发分节拍 + g_*SwNo = NO_1(FALSE=85);
#        :441 否则(设定在未来) → g_*SwNo = NO_2(TRUE=170), **不切**。
#   ③ 分节拍 → Run_TaskRate(:82-83) → Check_Switch(:302): 到点 → :323 Save_FrezData(切换冻结)
#        → :324-325 **把设定清零** → :326-353 备用套覆盖当前套; :319 未到点则 NO_2 直接返回不切。
#   ④ ⇒ **"写一个已过去的时刻" = 当场切套, 不必拨表钟**(与 4-6 的 settle_across_master 不同, 零钟残留);
#        "写一个未来时刻" = 只置设定不切 —— 正是判据⑤「未到点不误切」的对照半支。
# 帧字节口径(enum 见 DLT645App.c:41-88, 索引以 STR1=0 起算): LEN=9, DI0..DI3=10..13, DAT0=14。
#   写侧分派 = `datLen | DI0<<8 | DI1<<16 | DI2<<24`, 而 `datLen = pFrame[LEN] - 12`, 又 LEN = 4(DI)+值长
#   ⇒ **datLen = 值长 - 8**, 即「值」= 8B 受控前缀 + 真值, 处理函数一律读 **&pFrame[DAT8]**(=值偏移 8)。
#   旁证: 已跑通的结算日 `_billday_value` = `02 | 00×7` + 2B 真值(=10B), datLen=2; 费率数 case 0x00020401
#   读 pFrame[DAT8] 且 datLen=1 ⇒ 值 9B。**本族一律沿用 `02 | 00×7` 这个 8B 前缀**(受控写, 需厂内)。
#   ⚠ 读写偏移不对称: **读**侧把值放 `&pFrame[DAT0]`(:5358, 紧跟 DI), **写**侧取 `&pFrame[DAT8]`。
#     故读回 5B、写要 13B, 别把两侧的值长度搞混。
# 值格式: DateTime.c:112 明写「数据入口(HEX码,分时日月年)」, 线上经 Is_nBCD/nBCD_nHEX 走 **BCD**;
#   故 5B = 分 时 日 月 年, 每字节 BCD(两 nibble 各 ≤9), 年取 2 位(2000 基)。
# 观测三条(全串口, 免 IAR):
#   · `g_ZoneSwNo`/`g_SlotSwNo`(AA80 watch_vars, 画像 0x200090D7/D8): 85=FALSE=第1套 / 170=TRUE=第2套。
#     三态可辨: 未设定→85; 写未来(待切)→170; 写过去(已切)→85。⚠ 前后两个 85 不同因, 要结合设定/冻结一起看。
#   · 切换冻结记录 OAD `0x50080302`(时区)/`0x50090302`(时段)(DLT698App.c:3038-3039; 645 侧 6410-6411 同源,
#     645 DI 50080200/50090200)。**只由 Check_Switch 切换体 :323 产生** ⇒ 它新增 = 切套体真跑了。
#   · 设定读回: 切换发生后被固件清零(:324-325), 且读入口对"非待切"态一律回 00×5(:5362-5366)
#     ⇒ 读到全 0 = 未设定或已切; 读到非 0 = 有待切设定(此时 g_*SwNo 必为 170)。
_SWSET_KIND = {"zone": ("04000106", "时区表"), "slot": ("04000107", "时段表")}


_SWSET_FREZ_OAD = {"zone": "50080302", "slot": "50090302"}


_SWSET_PREFIX = b"\x02" + b"\x00" * 7          # 8B 受控前缀, 与 _billday_value 同一约定




def _swset_value(when):
    """切换设定时刻 → 645 写帧的「值」 = 8B 受控前缀 + 5B BCD(分 时 日 月 年)。共 13B。
    when: 'YYYY-MM-DD HH:MM[:SS]' 或 datetime。逐字节 BCD(固件 Is_nBCD 会拒非 BCD)。
    字节序依据 Platform/DateTime.c:112 与该处 Check_YYMMDDhhmm(:118)。"""
    if isinstance(when, str):
        s = when.strip()
        when = datetime.datetime.strptime(s, "%Y-%m-%d %H:%M" if len(s) == 16 else "%Y-%m-%d %H:%M:%S")
    fields = (when.minute, when.hour, when.day, when.month, when.year % 100)
    return _SWSET_PREFIX + bytes(((f // 10) << 4) | (f % 10) for f in fields)




def _swset_str(when):
    """datetime/串 → 回显用统一格式。**只到分** —— 切换设定线上只带 分时日月年(无秒),
    打印带秒会让人以为发了秒级精度(2026-09-10 实踩: 头打 14:16:58 而线上是 14:16)。"""
    if isinstance(when, str):
        s = when.strip()
        return s[:16] if len(s) >= 16 else s
    return when.strftime("%Y-%m-%d %H:%M")




def set_zone_slot_switch(ser, kind, when, wait=2.0):
    """发送 → 管理芯: 645 0x14 写「两套时区表/时段表切换时间」→ (verdict, note). 本函数自打印.
    kind: 'zone'=时区表(DI 04000106) / 'slot'=时段表(04000107); when: 'YYYY-MM-DD HH:MM[:SS]' 或 datetime。
    **设成已过去的时刻 = 当场切套**(固件 TaskRate.c:429-431 立刻发分节拍 → Check_Switch), 不必拨表钟 ——
    本动词因此是本仓唯一「零钟残留」的切换触发法。需先 enter_factory(0x14 受控写)。
    判过只证"写入被受理"(应答 0x94); **"切了没"必须另看** g_*SwNo(85/170)与切换冻结记录(read_switch_frez)。
    固定格式理由见本节头注。"""
    di, name = _SWSET_KIND[kind]
    head = "0x14 写%s切换时间 = %s(过去=当场切/未来=待切)" % (name, _swset_str(when))
    return write_param_di(ser, di, _swset_value(when).hex(), wait=wait,
                          tag="wr_swset_" + kind, head=head)




def read_zone_slot_switch(ser, kind, wait=2.0):
    """发送 → 管理芯: 645 0x11 读切换设定 → (分,时,日,月,年) 或 None(本函数自打印). 纯读, 无副作用.
    ⚠ 读入口对「非待切」态一律回 00×5(DLT645App.c:5362-5366: 第1套且值非全99 → 清零返回), 故:
      全 0  = 未设定(Init 装入的编译期表 UserCfg.c:322-323 本就全零) **或** 切换已发生被固件清零(:324-325);
      非 0  = 确有一条待切设定(此时 g_*SwNo 必为 170=第2套)。两种"全 0"靠切换冻结记录区分, 别只看这一条。"""
    di, name = _SWSET_KIND[kind]
    val = read_param_di(ser, di, wait=wait, head="读%s切换设定(DI %s)" % (name, di))
    if val is None or len(val) < 5:
        return None
    bcd = val[:5]
    if bcd == b"\x00" * 5:
        print("   → 设定为空(未设定 / 已切后被固件清零) —— 看切换冻结记录区分")
    else:
        try:
            t = tuple(((int(b) >> 4) & 0xF) * 10 + (int(b) & 0xF) for b in bcd)
            print("   → 待切设定 = %02d-%02d-%02d %02d:%02d(分时日月年 BCE 解码)" % (t[4], t[3], t[2], t[1], t[0]))
        except Exception:
            t = None
            print("   → 设定 %s 非 BCD, 不猜解码" % bcd.hex(" ").upper())
        return t
    return (0, 0, 0, 0, 0)




def read_switch_frez(ser, kind, pos=1, chip=None, wait=3.0):
    """发送 → 管理芯: 698 GetRequestRecord 读「时区表/时段表切换冻结」第 pos 条 → {verdict,reason,seq,ts}.
    kind: 'zone'/'slot'; OAD 0x50080302 / 0x50090302(DLT698App.c:3038-3039)。行布局同冻结, 复用 decode_freeze_row。
    这是 3-2 判据③的**直接证据**: 该记录只由 Check_Switch 切换体 TaskRate.c:323 Save_FrezData 产生 ⇒
    它新增 = 切套体真跑了; 对照跑(写未来时刻)里它必须**不新增**。本函数自打印。"""
    oad = _SWSET_FREZ_OAD[kind]
    name = _SWSET_KIND[kind][1]
    head = "读%s切换冻结 pos%d(%s) OAD=%s" % (name, pos, "最新" if pos == 1 else "第%d条" % pos, oad)
    rsd = bytes([0x09, int(pos) & 0xFF])
    apdu = build_getrecord_apdu_oad(0x03, oad, rsd=rsd)      # rcsd 用默认 FREEZE_RCSD(序号+时标)
    frame = frame_698(apdu, addr=chip_addr(chip))
    rx = send_frame(ser, frame, wait=wait, tag="swfrez_%s_pos%d" % (kind, pos),
                    peer="管理芯", what=head)
    r = decode_freeze_row(rx)
    if r is None:
        dar = decode_getrecord_dar(rx)
        reason = _rec_none_reason(split_apdu(rx or b""), name) if dar is None \
            else "记录读回被拒 DAR=%d(%s)" % (dar, DAR.get(dar, "?"))
        opout(head, frame, reason, ok=False)
        return {"verdict": "FAIL", "reason": reason, "seq": None, "ts": None, "dar": dar}
    line = "序号=%s 切换时标=%s" % (r[0], r[1] if r[1] else "无1C时标")
    opout(head, frame, line)
    return {"verdict": "PASS", "reason": line, "seq": r[0], "ts": r[1]}




# ==================== 3-2 前置: 两套时区表/时段表 的**内容**读写(2026-09-10 建)====================
# 为什么要有这一节: 3-2 判据②b"切后的当前套内容 == 原备用套内容"、④"切后费率归属按新套" —— 编译期
#   `TaskRate.c:125-126` 把**同一个** TAB_ZoneTab 同时装进 Zone1Tab/Zone2Tab, 两套内容同形 ⇒ 切与不切
#   数值上一样, 判据不可分辨(旧结论)。出路不是"证不了", 而是**先把备用套写成不一样**(备用套此刻不在用,
#   改它不影响表的现行行为)。本节的积木就是那个前置动作, 2026-09-10 在真表上实测走通(见 log/
#   probe_zone_tab_write_*.log): 两处写 DAR 均 = 0, 读回确为改后内容, 恢复读回 == 原值。
# 固件依据(改本节前先照这四条):
#   ① 写检查: 当前套 401402/401602 = DAR_RefuseOp(拒); **备用套 401502/401702 放行**(DLT698App.c:10566-10638);
#      时段表**整表**(索引 0)也拒, 只收单项。
#   ② 单项**索引字节就是条目号**(1 起): 时区表条目 1..14(NUM_ZoneDiv), 时段表 1..8(NUM_SlotTab)
#      (读侧 DLT698App.c:7862-7884 同口径)。
#   ③ 切套体 `TaskRate.c:326-353` = `Read_ParaData(备用套) → Write_ParaData(当前套)`(时段表 8 张全拷)
#      ⇒ **切后当前套 == 切前备用套**, 判据②b 于是可直接对拍。同一分节拍内 `Calculate_RateNo()`
#      (`TaskRate.c:85-94`) 会用换过之后的两套表重算 g_RateNo ⇒ 判据④也可直接观察。
#   ④ 数据域字节口径(实测坐实, 与固件 Sort 校验互证):
#      · 应答 ud = `85 01 <PIID> <OAD4> <1B> <数据域> 00 00` ⇒ **数据域 = ud[8:-2]**(电能整列同此约定)
#      · 时区表条目 8B = `02 03 11 <月> 11 <日> 11 <时段表号>`; Sort 在 reverse 后读到 (表号,日,月)
#        ⇒ 数据域顺序 = 月/日/表号。月 1..12, 日 ≤ TAB_DayOfMonth[月], 表号 1..8(TaskRate.c:562-572)
#      · 时段表 单项 = `01 <n>` + n×`02 03 11 <时> 11 <分> 11 <费率号>`; Sort 在 reverse 后读到
#        (费率号,分,时) ⇒ 数据域顺序 = 时/分/费率号。费率号 1..C_RateNum(UserCfg.h:288 = 4), 分 ≤59, 时 ≤23
#        ⚠ 时段表**必须 Sort 得过**(升序 + 时刻不重复), 否则固件静默 `break` 而 DAR 停在入口的
#          DAR_Success ⇒ **写坏了也回成功**(DLT698App.c:10070 与 :10626-10629)—— 所以写完一律**读回对拍**。
_TAB_SET_OAD = {"zone": {"cur": "401402", "bak": "401502"},     # 当前套 / 备用套 时区表
                "slot": {"cur": "401602", "bak": "401702"}}     # 当前套 / 备用套 时段表


RATE_NUM = 4                                                   # C_RateNum(UserCfg.h:288); 换编译档要跟着改




def oad_ud_data(ud):
    """698 普通 GET 应答 ud → **数据域**(ud[8:-2]: ud[7]=结果字节, 末 2B = 应答尾). 太短回 b''。
    同一约定电能整列早就在用(energy_ele_of 取 ud[8:] 再截 47)。"""
    return bytes(ud[8:-2]) if len(ud) >= 12 else b""




def zone_tab_item_data(month, day, no):
    """时区表条目 → 数据域 8B = `02 03 11 <月> 11 <日> 11 <时段表号>`(顺序依据见本节头注④)。"""
    return b"\x02\x03" + bytes([0x11, month, 0x11, day, 0x11, no])




def zone_tab_item_parse(data):
    """数据域 → (月, 日, 时段表号); 形态不符回 None(不猜)。"""
    if len(data) != 8 or data[0:2] != b"\x02\x03":
        return None
    return (data[3], data[5], data[7])




def slot_tab_data(entries):
    """[(时,分,费率号), ...] → 时段表 单项 数据域 = `01 <n>` + n×`02 03 11 <时> 11 <分> 11 <费率号>`。"""
    body = b"".join(b"\x02\x03" + bytes([0x11, h, 0x11, mi, 0x11, r]) for h, mi, r in entries)
    return bytes([0x01, len(entries)]) + body




def slot_tab_parse(data):
    """时段表 单项 数据域 → [(时,分,费率号), ...]; 形态不符回 None(不猜)。"""
    if len(data) < 2 or data[0] != 0x01:
        return None
    n = data[1]
    if len(data) != 2 + n * 8:
        return None
    out = []
    for i in range(n):
        e = data[2 + i * 8:10 + i * 8]
        if e[0:2] != b"\x02\x03":
            return None
        out.append((e[3], e[5], e[7]))
    return out




def rate_of(entries, hhmm):
    """纯函数: 该时刻落在哪个时段 → 费率号。entries=升序 [(时,分,费率号)...], hhmm=(时,分)。
    规则同固件 Calculate_RateNo: 取**时刻 ≤ 当刻的最后一个**条目(无则回 None)。"""
    hit = None
    for h, mi, r in entries:
        if (h, mi) <= tuple(hhmm):
            hit = r
        else:
            break
    return hit




def read_tab_whole(ser, kind, set_="cur", chip=None, wait=3.0):
    """发送 → 读 <当前套/备用套> <时区表/时段表> **整表** → 数据域 bytes(b'' 表示读不到). 静默。
    拿它做**整表对拍**(判据②b: 切后当前套整表 == 切前备用套整表), 比只比单项强。"""
    oad = _TAB_SET_OAD[kind][set_] + "00"
    return oad_ud_data(read_oad_ud(ser, oad, chip=chip, wait=wait))




def zone_tab_whole_parse(data):
    """时区表整表数据域 → [(月, 日, 时段表号), ...]; 形态不符回 None(不猜)。"""
    if len(data) < 2 or data[0] != 0x01:
        return None
    n = data[1]
    if len(data) != 2 + n * 8:
        return None
    out = []
    for i in range(n):
        e = data[2 + i * 8:10 + i * 8]
        if e[0:2] != b"\x02\x03":
            return None
        out.append((e[3], e[5], e[7]))
    return out




def which_slot_at(zone_entries, month, day):
    """时区表条目(升序 [(月,日,时段表号)]) + 当日(月,日) → **生效的时段表号**。
    规则同固件: 取 (月,日) ≤ 当日的**最后一条**; 一条都不 ≤ 则取第一条。"""
    if not zone_entries:
        return None
    hit = zone_entries[0][2]
    for m, d, no in zone_entries:
        if (m, d) <= (month, day):
            hit = no
    return hit




def read_zone_tab_item(ser, set_="cur", item=1, chip=None, wait=2.0):
    """发送 → 读 <当前套/备用套> 时区表第 item 项 → (月, 日, 时段表号) 或 None。本函数自打印。"""
    kind, name = "zone", ("当前套" if set_ == "cur" else "备用套")
    oad = _TAB_SET_OAD[kind][set_] + "%02X" % int(item)
    d = oad_ud_data(read_oad_ud(ser, oad, chip=chip, wait=wait))
    got = zone_tab_item_parse(d)
    # 方向/对象/协议三格**不在这里写** —— 上面那两行帧行由 loglabel 出(见其模块头)。
    print("== 读%s时区表第%d项 OAD=%s → %s" % (
        name, item, oad,
        ("月=%d 日=%d 时段表号=%d" % got) if got else "读回形态不符(%s)" % d.hex(" ")))
    return got




def write_zone_tab_item(ser, set_, item, month, day, no, chip=None, wait=3.0):
    """发送 → 写 <当前套/备用套> 时区表第 item 项(月/日/时段表号) → (verdict, note, dar). 本函数自打印。
    **当前套会被固件拒(DAR=3 拒绝操作)** —— 判据②b/④ 的预置只能落在备用套。需先 enter_factory。"""
    kind, name = "zone", ("当前套" if set_ == "cur" else "备用套")
    oad = _TAB_SET_OAD[kind][set_] + "%02X" % int(item)
    v, note, dar = write_oad_ud(ser, oad, zone_tab_item_data(month, day, no), chip=chip, wait=wait,
                                tag="[写%s时区表第%d项 月%d日%d表号%d]" % (name, item, month, day, no))
    return v, note, dar




def read_slot_tab(ser, set_="cur", which=1, chip=None, wait=3.0):
    """发送 → 读 <当前套/备用套> 第 which 张时段表 → [(时,分,费率号), ...] 或 None。本函数自打印。"""
    kind, name = "slot", ("当前套" if set_ == "cur" else "备用套")
    oad = _TAB_SET_OAD[kind][set_] + "%02X" % int(which)
    got = slot_tab_parse(oad_ud_data(read_oad_ud(ser, oad, chip=chip, wait=wait)))
    print("== 读%s第%d张时段表 OAD=%s → %s" % (
        name, which, oad,
        ("%d 段: %s" % (len(got), " ".join("%02d:%02d=费率%d" % e for e in got))) if got
        else "读回形态不符"))
    return got




def write_slot_tab(ser, set_, which, entries, chip=None, wait=3.0):
    """发送 → 写 <当前套/备用套> 第 which 张时段表(整张替换) → (verdict, note, dar). 本函数自打印。
    ⚠ 固件 Sort 不过时**静默 break 而 DAR 仍= 成功**(见本节头注④) ⇒ 调用方写完**必须读回对拍**。
    **当前套被拒(DAR=3)**; 整表(索引0)也被拒, 只能逐张写。需先 enter_factory。"""
    kind, name = "slot", ("当前套" if set_ == "cur" else "备用套")
    oad = _TAB_SET_OAD[kind][set_] + "%02X" % int(which)
    v, note, dar = write_oad_ud(ser, oad, slot_tab_data(entries), chip=chip, wait=wait,
                                tag="[写%s第%d张时段表 %d段]" % (name, which, len(entries)))
    return v, note, dar




def plant_bak_tabs(ser, kind, which=1, chip=None, wait=3.0):
    """3-2 前置(单点): 把**备用套**写成与当前套**不同**的内容, 并读回坐实。
    kind='zone' → 改时区表第1项的**月**(+1 回绕, 今天在 09 月 ⇒ 行为不受影响, 只当"内容不同"的标记);
    kind='slot' → 改第 which 张时段表里**每一段**的费率号(r → r%4+1) —— 逐段都改是为了让
      "切后费率归属"这一条**不受当刻落在哪一段**影响(判据④)。
    返回 `(ok, 说明, 原值)`; 原值是恢复用的(哪个 kind 给哪个)。写不进(非 0 DAR)⇒ ok=False。
    ⚠ 备用套此刻不在用, 改它不动表的现行行为; 但**必须恢复**(用 restore_bak_tabs)。"""
    if kind == "zone":
        orig = read_zone_tab_item(ser, "bak", 1, chip=chip, wait=wait)
        if orig is None:
            return False, "备用套时区表第1项读不出, 没法在此基础上改", None
        want = (orig[0] % 12 + 1, orig[1], orig[2])
        v, note, _ = write_zone_tab_item(ser, "bak", 1, *want, chip=chip, wait=wait)
        back = read_zone_tab_item(ser, "bak", 1, chip=chip, wait=wait)
        ok = v == "PASS" and back == want
        return ok, "备用套时区表第1项 月 %d→%d; 写=%s 读回=%s(期望月=%d)  %s" % (
            orig[0], want[0], v, back, want[0], "PASS" if ok else "FAIL"), orig
    orig = read_slot_tab(ser, "bak", which, chip=chip, wait=wait)
    if not orig:
        return False, "备用套第%d张时段表读不出, 没法在此基础上改" % which, None
    want = [(h, mi, r % RATE_NUM + 1) for h, mi, r in orig]
    v, note, _ = write_slot_tab(ser, "bak", which, want, chip=chip, wait=wait)
    back = read_slot_tab(ser, "bak", which, chip=chip, wait=wait)
    ok = v == "PASS" and back == want
    return ok, "备用套第%d张时段表 费率逐段+1; 写=%s 读回%s(期望 %s)  %s" % (
        which, v, "==所写" if back == want else "!=所写 %s" % (back,), want,
        "PASS" if ok else "FAIL"), orig




def restore_bak_tabs(ser, kind, orig, which=1, chip=None, wait=3.0):
    """把备用套写回 `plant_bak_tabs` 拿到的原值, 并读回。返回 (ok, 说明)。"""
    if orig is None:
        return False, "没有原值可恢复"
    if kind == "zone":
        v, _, _ = write_zone_tab_item(ser, "bak", 1, *orig, chip=chip, wait=wait)
        back = read_zone_tab_item(ser, "bak", 1, chip=chip, wait=wait)
        ok = v == "PASS" and back == orig
    else:
        v, _, _ = write_slot_tab(ser, "bak", which, orig, chip=chip, wait=wait)
        back = read_slot_tab(ser, "bak", which, chip=chip, wait=wait)
        ok = v == "PASS" and back == orig
    return ok, "备用套恢复 写=%s 读回%s原值  %s" % (v, "==" if ok else "!=", "PASS" if ok else "FAIL")




# BOOL 的**内存值**(不是 DWARF 显示名): Config/TypeDef.h:26 `FALSE = (INT8U)0x55` ⇒ TRUE=0xAA。
# 判据直接认这两个字节; 见别的值一律报"未登记值, 不猜"(AA80 读到的是原始 RAM, 没有 DWARF 帮你翻译)。
_SW_BOOL = {0x55: "第1套(NO_1=FALSE)", 0xAA: "第2套(NO_2=TRUE)"}




def swset_sw_no_decode(kind, raw):
    """g_ZoneSwNo/g_SlotSwNo 的**原始字节** → (字节|None, 说明)。**只解码不读**。

    读是脚本的事(`W.watch_vars`), 解码是库的事 —— 与 `scripts/_check_aa80_vs_swd.py` 是同一分工。
    `raw` = AA80 读回的那条字节串, 读不到给 None。判据直接认**内存里的 BOOL 字节**(0x55/0xAA),
    别的值一律报"未登记值, 不猜"(见 `_SW_BOOL` 上方那段)。
    """
    var = "g_ZoneSwNo" if kind == "zone" else "g_SlotSwNo"
    if not raw:
        return None, "%s 读不出(AA80 无应答)" % var
    return raw[0], "%s=0x%02X(%s)" % (var, raw[0], _SW_BOOL.get(raw[0], "未登记值, 不猜"))






def swset_tuple(when):
    """时刻 → 与 read_zone_slot_switch 同序的 (分,时,日,月,年), 供对拍。"""
    return (when.minute, when.hour, when.day, when.month, when.year % 100)




# 切换冻结的类型号 —— FrezData.h:20-42 的 ID_FREZ 枚举(首项 ID_ErrFrez=0 起数):
#   ... ID_BillFrezM=12, ID_ImmedFrez=13, ID_CycleFrez=14, **ID_ZoneSwFrez=15, ID_SlotSwFrez=16** ...
# 它就是 TaskRate.c:323 `Save_FrezData(TAB_Switch[id].idFrez, &swTime[0])` 的实参来源。
_ID_SW_FREZ = {"zone": 15, "slot": 16}




def swset_name(kind):
    """kind('zone'/'slot') → 这一种切换的表名(『时区表』/『时段表』)。"""
    return _SWSET_KIND[kind][1]




def swset_frez_id(kind):
    """kind('zone'/'slot') → 该切换冻结的类型号(ID_ZoneSwFrez=15 / ID_SlotSwFrez=16)。

    脚本拿它对拍断点读到的 `TAB_Switch[id].idFrez` —— 期望值按**符号名**比对, 不硬编码数字(见 :2314)。
    """
    return _ID_SW_FREZ[kind]




# 断[A]/断[B] 各自"要读哪些量" = **脚本的数据**, 不在本层:
# `project/tests/_test_3_2_zone_slot_switch.py` 的 `VARS_A`/`VARS_B`(命名约定 `BP_<X>` ↔ `VARS_<X>`),
# 由 `帧收发基础/scripts/_check_anchors.py` 抠出来逐条对源码核对断点(变量在断点那一行赋过值没有)。
# **为什么不放在这里**: 它是"这块表这个子项的断点在哪儿、要读什么" —— 子项数据, 与"断点观测怎么跑"
# 无关; 放库里会让 `_check_anchors.py` 抠不出配对(它只认脚本里的字面量), 于是那种观测静默地没人核过。
# 本层只管两件事: 怎么把 gdb 的打印解成值(`gdb_ints`/`gdb_sym`)、以及该等于什么(`_ID_SW_FREZ`)。
#
# ⚠⚠ 写断点的人照办这两条(2026-09-10 断点观测实测得出):
#   ① `swTime` **逐元素读, 不整条读** —— 它是 `INT8U[5]`(实为 char), gdb 对 char 数组**按字符串打印**,
#      整条读回是 `"0\016\n\t\032"` 这种转义串, 又难解又不稳。逐元素读的是标量, 打印必为整数。
#      (同理: `id` 会打成 `1 '\001'` = 十进制数 + 字符字面量, 解析要先剥字符字面量。)
#   ② **固件内部的 swTime 是二进制, 不是线上的 BCD** —— 写路上 DLT645App.c:1664
#      `Is_nBCD(&pFrame[DAT8],5)` + `nBCD_nHEX(...)` 把线上 BCD **转成二进制**才交给 Set_ZoneSlotSw;
#      :311 读回来的自然也是二进制; :319 `Comp_Data(pGet_Time(EM_Min), &swTime[0], 5)` 拿它跟 RTC 的
#      二进制时刻直接比。读回路上 :5365/:5382 `nHEX_nBCD` 再转回 BCD 上线。
#      ⇒ 对拍值 = `swset_tuple(二进制 (分,时,日,月,年))`, **不是** `_swset_value`(线上的 BCD 字节)。


def gdb_ints(text):
    """gdb 打印出来的整型文本 → int 列表。

    `{48, 20, 16, 9, 38}`(整型数组)、`{0x30, 0x14}`、裸标量 `15` 都能吃。
    读不到(None / 含 `optimized out`)→ 空列表, 由调用方判。

    ⚠ **先剥掉字符字面量** —— 2026-09-10 实跑踩到: gdb 打 `INT8U` 形参会写成 `1 '\\001'`
    (十进制数 + 该值的字符写法), 不剥的话 `\\001` 会被当成数字 `1`, 于是 `id` 解析成 `[1, 1]`,
    "id == 1" 这条断言**假 FAIL**(固件没错, 是解析错)。
    """
    if not text or "optimized out" in text or "No symbol" in text:
        return []
    body = re.sub(r"'(\\.|[^'])*'", "", str(text))      # 剥 '\\001' 这类字符字面量
    out = []
    for tok in re.findall(r"0x[0-9a-fA-F]+|\d+", body):
        out.append(int(tok, 16) if tok.lower().startswith("0x") else int(tok))
    return out




def gb1(text):
    """gdb 打印出来的**单个**标量(`17 '\\021'` / `0x11`) → int; 不是单个就 None。

    为什么要一个"单个"的版: `gdb_ints` 是给数组/列表用的, 对单个标量它照样返回列表 ——
    而调用方(守卫行的 `buff[3]` 这类)**读不到时必须是 None**, 不能是 `[]` 也不是 0:
    守卫那两个字节组 `0x00`/`0xFF` 都是**有意义的值**(表示"空"), 把"读不到"当 0 会让
    『有头无尾』的判定凭空成立 —— 那看起来就是"固件没落库", 而其实是这次没读到。
    """
    v = gdb_ints(text)
    return v[0] if len(v) == 1 else None




def gdb_sym(text):
    """gdb 打印出来的**枚举量/符号名** → 名字字符串; 不是名字就原样返回。

    为什么单列一个: DWARF 里枚举是强类型的, gdb 打 `TAB_Switch[id].idFrez` 回的是
    `ID_SlotSwFrez` **不是数字** —— 硬编码数字去比会恒 FAIL(CLAUDE.md 调试链纪律 4:
    "判据请直接断言枚举名, 勿硬编码数字")。数字形态也认, 免得换个 gdb 版本就红。
    """
    if not text or "optimized out" in text or "No symbol" in text:
        return None
    m = re.search(r"[A-Za-z_]\w*", str(text).strip())
    return m.group(0) if m else str(text).strip()




_GDB_ESC = {"a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11,
            "\\": 92, "'": 39, '"': 34, "?": 63}



# `'\000' <repeats 80 times>` / `"\000" <repeats 80 times>` —— gdb 对长数组省着印时用的写法。
# 单元是**一个引号段**(单引号或双引号), 后面紧跟 `<repeats N times>`。
_REP_QUOTED = re.compile(
    r"('(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")\s*<repeats\s+(\d+)\s+times>")




def _expand_quoted_repeats(m):
    """把 `'\\000' <repeats 80 times>` 摊成 80 个 `'\\000'`(以 `, ` 相接), 供逐段解析。"""
    unit, n = m.group(1), int(m.group(2))
    return ", ".join([unit] * n)




def _gdb_lit_bytes(seg):
    """**一段**(不含外层引号)字面量正文 → 字节列表: 处理 `\\ooo` 八进制、`\\xhh` 与常规转义。

    从 `gdb_bytes` 的形态① 里抽出来 —— 现在要按**段**解析(见 `_REP_QUOTED` 那段 ⚠)。
    """
    out = []
    i, n = 0, len(seg)
    while i < n:
        c = seg[i]
        if c != "\\":
            out.append(ord(c) & 0xFF)              # 可打印字符原样(按 Latin-1 取低字节)
            i += 1
            continue
        i += 1
        if i >= n:
            break
        c = seg[i]
        if c in "01234567":                        # \ooo 最多三位八进制
            j, k = i, i
            while k < n and k < i + 3 and seg[k] in "01234567":
                k += 1
            out.append(int(seg[j:k], 8) & 0xFF)
            i = k
        elif c == "x":                             # \xhh(有的 gdb 对高位字节用它)
            j, k = i + 1, i + 1
            while k < n and k < i + 3 and seg[k] in "0123456789abcdefABCDEF":
                k += 1
            out.append(int(seg[j:k], 16) & 0xFF if k > j else ord("x"))
            i = k
        else:
            out.append(_GDB_ESC.get(c, ord(c)) & 0xFF)
            i += 1
    return out




def gdb_bytes(text):
    """gdb 打印出来的 **`unsigned char`(`INT8U`) 数组** → 字节列表; 取不到 / 不是数组 → `[]`。

    ⚠ **gdb 把 `INT8U` 数组按字符串字面量印, 不是 `{1, 2, 3}`** —— 2026-09-17 对着本表 `.out`
    离线实测: `print (unsigned char[3]) {1,2,3}` 回的是 `"\\001\\002\\003"`(不可打印字节印成
    三位八进制转义, 可打印字符原样写)。拿 `gdb_ints` 去抠那种文本会**静默得到一个错的序列**:
    它只认十进制/`0x`, 于是 `"\\012\\015"` 被读成 `[12, 15]`(真值 `[10, 13]` —— 把八进制当十进制),
    而 `"AB"` 直接读成 `[]`(字母里没有数字)。后果不是"报错", 是"**读到的不是要读的东西**":
    「写库那一刻记录正文与固件那份电量数据逐字节相同」这类断言会**看着算过**, 其实比的是碎片。
    这就是单列一个解析器的全部理由(与 `gdb_ints` 先剥字符字面量同一类坑)。

    吃三种形态: ① gdb 的字符串字面量(含 `\\ooo` 八进制转义与常规转义);
    ② `{...}` 整型数组(别的 gdb 版本 / `char` 没被当字符串时); ③ `{... <repeats N times>}`(零填充)。
    读不到(`None` / `optimized out` / `No symbol`)一律 `[]`, 由调用方判三态。
    """
    s = str(text or "")
    if "optimized out" in s or "No symbol" in s:
        return []
    s = s.strip()
    if not s:
        return []
    # ---- `<repeats N times>` 的**引号段**形态 ----
    # ⚠ 2026-09-18 实踩(守卫探针第一次把 95 字节的 `buff` 整条读回来):
    #   gdb 对长数组会印成 `"\0318\021\021\t\032", '\000' <repeats 80 times>, "\377…"` ——
    #   中间那一段是**引号段 + repeats**, 而形态① 原先从第一个 `"` 抠到**最后一个** `"`,
    #   于是 `' <repeats 80 times>, ` 这 27 个字符被当作**正文字节**逐个收下:
    #   实测 94 字节的数组读成 **42 字节**, 且从第 7 个字节起整个错位
    #   (读回 `[25,56,17,17,9,26, 34,44,32,39,0,39,…,34, 255,…]` —— 中间那串是 `", '\0', <repeat` 的 ASCII)。
    #   它是**静默**的: 长度会变、字节会错位, 但两样都"像样地打印" ——
    #   在判据里只表现为"两边不同", 于是「写库那一刻 buff 与 g_EngyData 逐字节相同」这类
    #   对拍会**看着算过 / 看着不同**, 而其实比的根本不是要读的东西。
    #   故**先展开重复段再解析**(形态②③ 那个 `{0 <repeats 80 times>}` 是同一件事的另一种写法)。
    s = _REP_QUOTED.sub(_expand_quoted_repeats, s)
    out = []
    if s.startswith('"'):
        # ---- 形态①: 字符串字面量(展开后是**多段**, 逐段解析再首尾相接) ----
        # ⚠ 2026-09-18 第二踩: 同一行里 gdb **两种引号混着用** —— 常规段用 `"…"`, 零填充段用 `'…'`。
        #   只 findall 双引号那一路, 展开出来的 80 个 `'\000'` **一个都收不到**(实测仍读成 14 字节,
        #   头 6 + 尾 8, 中间 80 个凭空消失 —— 而它不报错, 只表现为"两边不同")。
        #   故**两种引号一次扫、按出现次序**收: 分两次 findall 会把段落次序打乱(尾部那段双引号会
        #   跑到前头去), 读回来的仍然是错的字节序。
        for _m in re.finditer(r'"((?:[^"\\]|\\.)*)"|\'((?:[^\'\\]|\\.)*)\'', s):
            out.extend(_gdb_lit_bytes(_m.group(1) if _m.group(1) is not None else _m.group(2)))
        return out
    if "{" in s and "}" in s:
        # ---- 形态②③: `{...}` 整型数组(先把 `<repeats N times>` 展开, 再按 `gdb_ints` 抠数) ----
        body = s[s.index("{") + 1:s.rindex("}")]

        def _expand(m):
            # ⚠ 整个匹配(值 + `<repeats …>`)一起换掉 —— 只删 `<repeats …>` 的话那个值会留下来,
            #   于是 `{0 <repeats 80 times>}` 变成 **81** 个 0(静默多一个, 对拍时按"不同"处理)。
            _v = gdb_ints(m.group(1))
            return ", ".join([str(_v[-1] & 0xFF) if _v else "0"] * int(m.group(2)))

        body = re.sub(r"([^,{}]*?)\s*<repeats\s+(\d+)\s+times>", _expand, body)
        # `{…}` 里混进**引号段**的情形(展开后成一片 `'\000'`) ⇒ 先把每段字面量换成等价的
        # 十进制序列, 再交给 `gdb_ints` —— 它不认引号, 会**静默**丢掉那些段。
        if '"' in body or "'" in body:
            body = re.sub(r'"((?:[^"\\]|\\.)*)"',
                          lambda m: ", ".join(str(v) for v in _gdb_lit_bytes(m.group(1))), body)
            body = re.sub(r"'((?:[^'\\]|\\.)*)'",
                          lambda m: ", ".join(str(v) for v in _gdb_lit_bytes(m.group(1))), body)
        out.extend(v & 0xFF for v in gdb_ints(body))
        return out
    return []




def _direct_trigger(bpno, fn, *a, **kw):
    """**没有调试会话**时的 `trig` 形状 —— 与 `swdbg.breakpoint.trigger(sess=None, …)` 同形同义。

    为什么库里要备一份: `cmd_bank` 属 meterlib, **不许 import swdbg**(它是与 meterlib **平行**的另一条
    通路的可选重依赖, 见 CLAUDE.md「工程1」)。所以会话由**脚本**持有, 库只收一个
    `trig(bpno, fn, *a, **kw) -> {hit, vars, result, error, trigger_alive}` 回调 ——
    台面接了 J-Link, 脚本传绑好会话的那支; 没接, 传本函数。**两种观测因此走同一段判据代码, 不会分叉。**

    控制参数(`timeout` 与所有 `_` 前缀)必须先摘干净再直呼 —— 不摘会一路漏进串口动词的签名里。
    (4-6 实踩: 漏摘 `_drop` → `write_billday()` 收到意外关键字 → TypeError 被吞进 `error` 字段 →
    **写回那一次静默失败**, 表被留在错误号上而没人知道。)
    """
    kw.pop("timeout", None)
    for k in [k for k in kw if k.startswith("_")]:
        kw.pop(k)
    try:
        return {"hit": None, "vars": {}, "result": fn(*a, **kw), "error": None, "trigger_alive": False}
    except Exception as exc:
        return {"hit": None, "vars": {}, "result": None, "error": exc, "trigger_alive": False}




def _wbline(tag, r, hit_expected=True):
    """把 `trig()` 的返回打成**一行取证** → (hit|None, {量: 文本})。与 swdbg.breakpoint.report 同形,
    只是库内不 import 它(见 `_direct_trigger` 的说明)。打印完不改判, 判由调用方做。"""
    hit, vals = r.get("hit"), r.get("vars") or {}
    if r.get("error") is not None:
        print("   == 断点取证 %s: FAIL(触发动作自己报错: %s)" % (tag, r["error"]))
        return None, vals
    if hit is None:
        print("   == 断点取证 %s: %s%s" % (tag, "TBD(没命中)" if hit_expected else "未命中(期望如此)",
                                       "(触发线程仍在跑)" if r.get("trigger_alive") else ""))
        return None, vals
    body = "  ".join("%s=%s" % (k, v if v is not None else "(该行读不到)") for k, v in vals.items())
    print("   == 断点取证 %s: 命中 %s bkpt=%s  |  %s" % (tag, hit.where(), hit.bkptno, body))
    return hit, vals




def _bpok(x):
    """`x` 是不是**断点写法**——四种之一, 判别字与 `swdbg.breakpoint.normalize` 同一套。

    为什么库里要备一份: 同 `_direct_trigger` —— `cmd_bank` 属 meterlib, 不许 import swdbg。
    用途只有一个: 脚本把断点写法传进来时**当场拦住写错的字面量**。不拦就得等下游抛,
    而那时往往已经开过口、进过厂内。
    """
    if not isinstance(x, (tuple, list)):
        return False
    if len(x) == 2:
        return True                       # ("func", 函数名) 或 (文件, 行号)
    if len(x) == 3:
        return x[0] == "line"
    if len(x) == 4:
        return x[0] in ("call", "prev")
    return False




def _bptxt(spec):
    """断点写法 → 人读的那串(与 `swdbg.breakpoint.text` 同形同义, 库内不 import 它, 见 `_bpok`)。

    认不出的照 `repr` 出来、**不抛**: 这几处都在打提醒/取证的行上, 抛了会把一次已经跑起来的
    观测变成未定论; 写法收不收由 `_bpok` 与 `break_at_anchor` 各在自己的入口上管。
    """
    if isinstance(spec, (tuple, list)):
        if len(spec) == 3 and spec[0] == "line":
            return "%s:%d" % (spec[1], spec[2])
        if len(spec) == 2 and spec[0] == "func":
            return '("func", %s)' % (spec[1],)
        if len(spec) == 4 and spec[0] in ("call", "prev"):
            return '("%s", %s, %s, %d)' % (spec[0], spec[1], spec[2], spec[3])
        if len(spec) == 2:
            return "%s:%d" % (spec[0], spec[1])
    return str(spec)




def read_freeze_row(ser, subclass=0x05, pos=1, chip=None, wait=3.0, empty_ok=False):
    """发送 → <管理芯/计量芯>: 698 GetRequestRecord 读记录第 pos 条(1=最新) → {verdict,reason,seq,ts}.
    subclass: 见 p698.FREEZE_SUBCLASS_NAME(0x00瞬时/0x02分钟/0x03小时/0x04日/0x05月结算/
    0x06月冻结/0x08时区切换/0x09时段切换/0x0A费率切换/0x0B阶梯切换/0x11阶梯结算);
    OAD = 50 <子类> 02 00. 本函数自打印.
    empty_ok=False(默认): 应答 85 01 空数组 ⇒ 判 FAIL("该记录对象无内容") —— 适用于"该有却没有"的场合.
    empty_ok=True: 空数组 ⇒ 判 TBD 并回报 empty=True —— 适用于"按设计就不该产生"的**否定期望**半支
      (如 4-7: 没跨结算边界那趟本就不该落记录), 那时空记录是**达成**不是失败, 由调用方按判据定性.
    ⚠ 两种"读不到"必须分得开(2026-09-16 修, 返回值里由 `answered` 承载): `answered=True`+`empty=True`
      = **收到了应答且它说是空数组**(该记录对象确实没内容); `answered=False` = **这一趟没收到任何字节**
      (没读到, 与"该对象有内容"与否无关)。原先两者都落进"空数组"支 ⇒ 断链/干跑会被否定期望半支
      读成达成。**用 `empty` 之前先看 `answered`**。
    发出的帧(结算冻结 subclass=0x05, pos=1, 管理芯), 逐字节:
      68 24 00 43 05 11 11 11 11 11 11 A1 14 FF 05 03 03 50 05 02 00 09 01 02 00 20 23 02 00 00 20 21 02 00 00 59 8D 16
      APDU = 05 03 03 GetRequestRecord PIID=03 | 50 05 02 00(结算冻结OAD) | 09 01(RSD: 方法09取第1条=最新)
             | 02 00 20 23 02 00 00 20 21 02 00 00(RCSD: 回2列=记录序号OAD+冻结时间OAD) | 00
    pos=2(倒数第2条) 只改 RSD 成 09 02, 逐字节:
      68 24 00 43 05 11 11 11 11 11 11 A1 14 FF 05 03 03 50 05 02 00 09 02 02 00 20 23 02 00 00 20 21 02 00 00 AE 83 16
    (最新一条/倒数第 2 条 字节 == SPECS '698.read.freeze.billmonth' / '.pos2'.)
    应答应为 85 03(GetResponseRecord) 带记录行; 应答只回 85 01 空数组 = 该记录对象无内容(判 FAIL)."""
    cls = _FREEZE_SUBCLASS_NAME.get(subclass, "sub%02X" % subclass)
    peer = _chip_name(chip)
    head = "读%s冻结 pos%d(%s)" % (cls, pos, "最新" if pos == 1 else "第%d条" % pos)
    rsd = bytes([0x09, int(pos) & 0xFF])
    apdu = build_getrecord_apdu(0x03, subclass, rsd=rsd)
    frame = frame_698(apdu, addr=chip_addr(chip))
    rx = send_frame(ser, frame, wait=wait, tag="rec_sub%02x_pos%d" % (subclass, pos),
                    peer=peer, what=head)
    r = decode_freeze_row(rx)
    if r is None:
        dar = decode_getrecord_dar(rx)
        # ⚠ **没应答 ≠ 该记录对象无内容**(2026-09-16 修): 判据是**对象本身**(这一趟到底收没收到字节),
        #   不是"解码器没解出 DAR" —— 原先两者都落 `dar is None`, 于是"对端一个字都没回"被读成
        #   "空记录", 在**否定期望**半支里静默变成达成(干跑/断链都会那样绿)。`answered` 把两件事分开。
        answered = bool(rx)
        reason = ("记录读回被拒 DAR=%d(%s)" % (dar, DAR.get(dar, "?"))) if dar is not None \
            else "无 85 03 记录行(或该记录对象无内容)"
        if not answered:
            opout(head, frame, "无任何应答 ⇒ 这一次**没读到**(不是『该记录对象无内容』)", ok=None)
            return {"verdict": "TBD", "reason": "无应答: 没读到", "seq": None, "ts": None,
                    "dar": None, "empty": False, "answered": False}
        if empty_ok and dar is None:
            # 否定期望半支: 该对象按设计就不该有记录 ⇒ 空数组是达成, 不是失败; 定性交给调用方.
            opout(head, frame, reason + " —— 本次按『不该产生』口径收, 是否为达成由判据定")
            return {"verdict": "TBD", "reason": reason, "seq": None, "ts": None, "dar": None,
                    "empty": True, "answered": True}
        opout(head, frame, reason, ok=False)
        return {"verdict": "FAIL", "reason": reason, "seq": None, "ts": None, "dar": dar,
                "empty": dar is None, "answered": True}
    line = "序号=%s 冻结时标=%s" % (r[0], r[1] if r[1] else "无1C时标")
    opout(head, frame, line)
    return {"verdict": "PASS", "reason": line, "seq": r[0], "ts": r[1], "dar": None,
            "empty": False, "answered": True}




def frez_area_count(ser, subclass=0x05, chip=None, wait=3.0):
    """该**冻结记录区**有几条(698 GetRequestRecord 应答里的记录条数) → int; 读不出 → None。

    与 `read_freeze_row` 分工: 那一个取"第 pos 条那一行"的内容, 这一个只发**一帧**问条数, 用来判
    "某个动作之后条数增了几条"; `immed_frez_count` 又是另一件事(逐条读 pos=1.. 直到读空, 判"第 N 条
    还读不读得出来"), 三者不可互替。
    条数由 `p698.ud_record_count` 从 `85 03` 里解(1B / 81+nB / 82+nB 三种写法都认), 与固件
    `CMD_GetRequestRecord` 收尾那处回填同一判据。
    ⚠ 无应答 / DAR 打回 ⇒ None(**没读成**, 不是"0 条"); 拿它做减法前先判 None。
    """
    ud = read_record_ud(ser, subclass, 1, rcsd(_REC_SEQ_OAD, _REC_TIME_OAD), chip=chip, wait=wait)
    n = ud_record_count(ud)
    print("   记录区条数(子类 0x%02X): %s" % (int(subclass), n if n is not None else "**读不出**"))
    return n




def read_event_row(ser, code, pos=1, rcsd=None, chip=None, wait=3.0, col=None):
    """发送 → 698 GetRequestRecord 读 事件记录 第 pos 条(1=最新) → {verdict,reason,seq,ts} 或 raw.
    code = 事件名(如 '编程'/'拉闸') 或 事件编码 int(如 0x12); OAD 书写形 = 30<编码>0B<属性>(p698 EVENT_REC_OAD),
    发前经 record_req_oad 归一化成 30<编码><属性>00 —— **属性**按该事件表项的类别取(`_event_req_attr`):
    Class 7/9 ⇒ 2, Class 24(A/B/C 类事件: 过载/功率反向/失压…) ⇒ 10-evenum, 取错会被回 DAR=4(见 p698 该段说明).
    应答应为 85 03(GetResponseRecord); 默认 RCSD 只选 记录序号 20220200 + 发生时间 201E0200 两列.
    行布局与冻结一致(TAB_Program: 0x20220200 T_DoubleLongUn + 0x201E0200 T_DateTimeS), 故复用 decode_freeze_row。
    DAR!=0 判 FAIL(不再是 TBD); 无 85 03 才回 TBD 并打印原始 RX 供校准. 本函数自打印."""
    code = _event_code(code)
    oad = _EVENT_REC_OAD.get(code)
    # `col` 只改**打印标签**: 同一段解码换个 RCSD 读的就是另一列(如结束时间列),
    # 标签照旧写"发生时刻"会让人把两列读串(日志里两行长得一样)。默认不变。
    name = _EVENT_CODE_NAME.get(code, "未知编码0x%02X" % code)
    peer = _chip_name(chip)
    if oad is None:
        # `frame=None`: 这一趟**根本没发帧**(连 OAD 都没登记), 判定行只能自己站着 —— 所以不传 proto
        opout("事件编码0x%02X(%s) 未登记读回 OAD" % (code, name), None, "FAIL", ok=False)
        return {"verdict": "FAIL", "reason": "未登记事件OAD", "seq": None, "ts": None}
    attr = _event_req_attr(code)
    head = "读%s事件 pos%d(%s) OAD=%s(发 %s)" % (
        name, pos, "最新" if pos == 1 else "第%d条" % pos, oad,
        record_req_oad(oad, attr=attr).hex(" ").upper())
    rsd = bytes([0x09, int(pos) & 0xFF])
    apdu = build_getrecord_apdu_oad(0x03, oad, rsd=rsd, rcsd=rcsd or EVENT_RCSD, attr=attr)
    frame = frame_698(apdu, addr=chip_addr(chip))
    rx = send_frame(ser, frame, wait=wait, tag="event_%02x_pos%d" % (code, pos),
                    peer=peer, what=head)
    r = decode_freeze_row(rx)
    if r is None:
        dar = decode_getrecord_dar(rx)
        if dar is not None:
            reason = "记录读回被拒 DAR=%d(%s)" % (dar, DAR.get(dar, "?"))
            opout(head, frame, reason, ok=False)
            return {"verdict": "FAIL", "reason": reason, "seq": None, "ts": None, "dar": dar,
                    "rx": rx.hex(" ")}
        # 不是 DAR 打回: 分清**记录区为空**(台面本来就没有这条记录)与**行解码对不上**(协议侧),
        # 两者都要打印完整原始应答(空的那种也留着, 复核时能自证)。见 `_rec_none_reason`。
        why = _rec_none_reason(split_apdu(rx or b""), name)
        # `ok=None`(印 `[TBD]`)与下面 return 的 verdict 对齐 —— 这一支是**没做成**(行没解出来),
        # 印成 `[FAIL]` 会让读日志的人把它当成一条"固件坏了"的结论(5-8 实踩)。
        opout(head, frame, "%s(见原始 RX: %s)" % (why, rx.hex(" ")), ok=None)
        return {"verdict": "TBD", "reason": why, "seq": None, "ts": None, "rx": rx.hex(" ")}
    # `r[1] is None` ⟺ **选中的那一列回的是 D_NULL**。行解不出来时 `decode_freeze_row` 交回 None,
    # 上面那一支已经接走了 ⇒ 能走到这里而时标是空的, 只可能是"固件按设计没写这一格"
    # (最新一条事件尚未结束: DLT698App.c:5788-5798 给结束时间列写 NULL), 不是"没读到"。
    line = "序号=%s %s=%s" % (r[0], col or "发生时刻", r[1] if r[1] else "空(固件按设计没写这一格)")
    opout(head, frame, line)
    return {"verdict": "PASS", "reason": line, "seq": r[0], "ts": r[1], "rx": rx.hex(" ")}




def event_advanced(rec, pre=None, not_before=None):
    """判『这条记录是本次触发新落的』→ (ok, 说明)。5-x 各子项共用的纯数据比较(不带协议知识)。

    **比较口径: 序号优先, 序号比不出来才比时刻**(2026-09-16 修, 起因是 5-6 实跑)。
      记录序号由固件递增(与 `rec_advanced` 同一句事实), 它是**与表钟无关**的推进证据;
      时刻则会被表钟本身带偏 —— 5-6 首跑(2026-09-16 14:03)那台表钟被上一轮留在 2026-09-10,
      写结算日**确实新增了记录**(序号 3→5), 而新记录盖的是当时那台表的钟 ⇒ 后时刻反而更小
      ⇒ 旧口径读成"未推进"。那是**与事实相反**的读数: 表钟被拨过之后, 比时刻量的是钟, 不是记录。
      序号相同则**不**直接判"没推进", 仍退回比时刻 —— 两种情形要分开: ①同一条没被改过
      (如 5-6 的合并语义就地改写) ⇒ 时刻也不动 ⇒ False; ②记录被清了重建/序号回绕, 恰好又是同一个
      号 ⇒ 时刻是新的 ⇒ True。混作一条会把②读成"没推进"。
      ⚠ `not_before`(本次触发时刻)仍在**退回比时刻**那一路生效; 序号能给出推进证据时不再拿钟去否它
      —— 那正是这一处要修的东西。

    **`ok` 是三态**(2026-09-16 修, 与 5-8 判据③ 那个假 FAIL 同源):
      · `True`  —— 记录解出了发生时刻, 且比 `not_before`/`pre` 都新 ⇒ 本次触发落了库;
      · `False` —— **读到了**记录, 但它是库里的旧记录(时刻早于本次触发 / 与触发前一样) ⇒ 真结论;
      · `None`  —— **一个字都没读到**。那既可能是命令被拒, 也可能是串口没应答 —— **没做成**。

    改这一处的由来: 原先"读不到"返 `False`(记 FAIL, 理由"报代码侧"), 而干跑整轮的表象正是
    "什么都读不到" ⇒ 一次干跑就把 5-5 判成「失败」, 而它的 `why` 自己就列着"命令被拒 / 未落库 /
    读回被拒"三种可能 —— 那是**分不清**, 不是**判得出错**。5-8 判据③ 上真发生过同类假 FAIL
    (拿旧记录去比注入窗口), 当时已定为库侧缺陷。⚠ 调用点必须显式认 `None`(`if ok is None:`),
    写成 `if ok:` 会把"没做成"并进"失败"那一支 —— 那正是这处要修掉的东西。

    `pre` 无记录(库刚被清过)不算失败 —— 只要 `rec` 足够新就说明本次触发落了库; 这比"必须前后
    两条都读到"稳(实测 5-5 事件库被清后前条即无)。"""
    ts = ((rec or {}).get("ts") or "").strip()[:19]
    pts = ((pre or {}).get("ts") or "").strip()[:19]
    seq, pseq = (rec or {}).get("seq"), (pre or {}).get("seq")
    if seq is not None and pseq is not None and seq != pseq:
        return True, "序号推进(前=%s 后=%s)" % (pseq, seq)
    if not ts:
        return None, ("读不到记录(命令被拒 / 未落库 / 读回被拒 / 串口没应答) —— 没做成, "
                      "不据此判固件")
    # ⚠ 先于 `not_before` 判这一支: 序号相同且时刻也没动 = **同一条记录**, 直接说"还是同一条"。
    #   放到 `not_before` 之后就会被写成"是旧记录" —— 结论一样(都是 False), 但那是另一件事:
    #   5-6 的合并语义就是"同一条被就地改写", 而"旧记录"听起来像"读错了对象"。
    if seq is not None and seq == pseq and pts and ts <= pts:
        return False, "序号一动没动(同为 %s)且时刻未推进(前=%s 后=%s) ⇒ 还是同一条记录" % (seq, pts, ts)
    if not_before:
        nb = str(not_before).strip()[:19]
        if ts < nb:
            return False, "最新记录 %s 早于本次触发 %s → 是旧记录(未新增)" % (ts, nb)
    if pts and ts <= pts:
        return False, "时刻未推进(前=%s 后=%s)" % (pts, ts)
    return True, ("前=(无记录) 后=%s" % ts) if not pts else ("前=%s 后=%s" % (pts, ts))




# ==================== 3-1『最多12费率』: 费率参数读写 + 三条取表路径(2026-09-10 建) ====================
# ②各费率时段归属=所设费率号、无错位;
#   ③不同日期类型取表正确(节假日/周休日/普通日); ④nRateNum>12 被 :184 拦→兜底、12 上限生效。
#
# ---- 判据④的实测结论(2026-09-10 探针 log/probe_rate_num_*.log; 一处静态推断被推翻) ----
#   写 12 → 645 回 0x94 且读回 12(受理); 写 13 → 645 回 0xD4 错误标志 **0x40**、698 回 DAR=19(DAR_OverRate)。
#   ⇒ 两道写入口各自先把 >C_RateNum 拒了(DLT645App.c:1750 / DLT698App.c:10458-10473),
#     于是 `g_RatePara[nRateNum] > 12` 这个**状态协议侧不可达** ⇒ 判据④拆两半:
#       ④a「12 上限生效 / 13 被拒」= 帧路可测(rate_num_limit_evidence 直接证);
#       ④b「:184 拦 → :188 兜底」= **帧路造不出**那个状态(不是"证不了") —— 绕开写入口用**注入**
#          造它: rate_fallback_evidence() 走 `Session.with_inject`(停着把 g_RatePara[3] 写成 13),
#          判据断点取兜底支与正常支都会走到的 :190, 读回整 8 字段 == TAB_RatePara 默认即证兜底执行过。
#          ⚠ 2026-09-11 校正: 这里原先写着『声明 unprovable … swdbg 有意不提供写内存』—— 那是把
#          **本库自己的收窄设计说成了台面事实**(只读只是 `probe.py` 自己的边界, 从不是全库规矩)。
#          纪律「先证能力再改判据」在这里被用反了: 该先问"库能不能给这条通道", 而不是拿库的现状
#          去宣布台面不可证。**"帧路造不出" ≠ "证不了"**。
#   🔴 **645 错误标志是位图, 不是枚举值**: DLT645Link.c:519 `pFrame[DAT0] = 0x01 << comSta`
#     ⇒ ER_RATE(=6) 线上是 **0x40**。拿线上字节去比 ER_* 常量会恒判错。
#   ⚠ 645 写值 = **8B 受控前缀 `02 | 00×7` + 真值**(LEN = 4B DI + 值 ⇒ `datLen = LEN-12` = 真值字节数);
#     而**读侧值紧接 DI 回显之后**(&pFrame[DAT0]) ⇒ 读写偏移**不对称**, 别搞混。
#
# ---- 字节序(逐条核定过源码, 改本节前先照这四条) ----
#   ① 公共假日单条 值 4B = `[时段表号, 日, 月, 年]`(全 00 / 全 FF = **擦除**): 写侧 `Check_Date(&pFrame[DAT9])`,
#      而 Platform/DateTime.c 的 Check_Date 读 pDate[0]=日 / pDate[1]=月 / pDate[2]=年;
#      计算侧 TaskRate.c:201-203 用 temp[1]↔EM_Day / temp[2]↔EM_Month / temp[3]↔EM_Year 对上 —— 两侧一致。
#   ② 公共假日 DI = `040300` + `%02X`%条目号: 内层 key 0x0300 取 `DI1|DI2<<8`, **条目号落在 DI0**(最低组)
#      ⇒ 人类串的**末字节**才是条目号(写侧 :2847 `pFrame[DI0]`、读侧 :6295 同为证)。
#   ③ 时段表条目 数据域 = 时/分/费率号(见 3-2 段头注④); 费率号必须 1..C_RateNum, 校验在
#      `Sort_ZoneSlotTab` TaskRate.c:555, 且 `num>14` 直接 FALSE ⇒ **12 段可种、每段费率可到 12**。
#   ④ C_RateNum = **12**(UserCfg.h:290, VER_20Edit 分支在 :15 打开)。⚠ 3-2 段头注引的 ":288 = 4" 是
#      `#ifndef VER_20Edit` 那一支 —— 行号错、值也错(本项实测: 写 12 受理、写 13 被拒)。那份
#      `RATE_NUM = 4` 只当"预置时换个有效费率号"的模数用, 行为无害, 此处按真值 12 记。
#
# ---- 判据②③**为什么不切套预置**(2026-09-10 实读本表后有意这么选) ----
#   ② 要的是「算出来的」对上「配下去的」。当前套的时段表**读得到**(698 401602xx), 本表 8 段、
#   费率 1-4 循环 ⇒ **逐段拨钟对拍就够** —— 不改表、不切套, 破坏面最小(切套那套 3-2 已覆盖)。
#   注: 本表 8 张时段表内容全同 ⇒ "取表正确"在 ③ 只能从 `g_ListNo`(取到第几号表)观察 ——
#   而那正是规格点名要 Watch 的量, 也正是该判据的可观测面。
#   ③ 要分辨三条取表路径, 只需**直接写**这三个参量(写侧直落 RAM/EEPROM, **不受套限制**):
#   公共假日条目与假日数、周休日特征字、周休使用时段表表号 —— 写完都 `Post_Message(ID_TaskRate,MSG_MinStep)`
#   ⇒ **立即重算**。三步互斥地只留一条路能给"表号2":
#     ③a 特征字=0x7F(无周休) + 假日数=1(条目表号=2)   ⇒ 只有**节假日**路径能给 2
#     ③b 假日数=0 + 特征字=0x00(天天周休) + 周休表号=2 ⇒ 只有**周休**路径能给 2
#     ③c 假日数=0 + 特征字=0x7F                        ⇒ 只剩**时区表**路径(本表 [(1,1,1)] ⇒ 1)
#   ⚠ 本表**周休日特征字出厂 = 0x7F ⇒ 周休路径永不触发**; 不种特征字, ③ 会假通过(以为测了, 该分支一次没走)。
#     同一个坑: 公共假日数出厂 = 0 ⇒ 节假日路径同样从不执行。
#
# ---- 触发重算(②逐段拨钟的动作) ----
#   Run_TaskRate 只在 `Is_Message(msg,MSG_MinStep)` 且 `Check_DateTime(pGet_Time(EM_Sec))` 时重算
#   (TaskRate.c:73)⇒ **秒必须有效**; 而 645 每个费率参量写入口写完都 `Post_Message(ID_TaskRate,MSG_MinStep)`
#   ⇒ **等值写费率数 = 一个确定性的"立刻重算"按钮**, 不必等自然分节拍(约 1 次/分)。
#   `g_ListNo`/`g_SoltNo` 在 Calculate_RateNo 里**无条件**赋值(:258/:264) ⇒ 重算过就一定是最新的。
#   拨钟: 698 Set 40000200 只认 →计量芯, 管理芯 **<1.5s 跟上**(2026-09-10 实测) ⇒ 每段=拨钟→等→重算→读。
#
# ---- 断点观测:**规格里原来的断点 :178 是不成立的断点, 已后移**(核对断点依据 gdb `info line` / `info scope`) ----
#   :178 → `Calculate_RateNo+4` = 函数**首条可执行语句**(Get_MeterTime 调用), 那时 curTime 还没填
#     ⇒ 与 3-2 的 :307、4-6 的 :625/:842/:119 同一类"停得住、变量也是栈垃圾"的假通过。**弃用**。
#   :274 → 注释行, gdb 说 "contains no code"。**弃用**。
#   ⇒ 改用这一对(同函数相邻两句, 只占 2 个断点槽; Cortex-M0 共 4 槽):
#     断[A] TaskRate.c:85 = `rateNo = Calculate_RateNo()` 调用点(+96) ⇒ 读 `backup[4]`
#        = 重算**前**的 [g_SlotSwNo, g_ListNo, g_SoltNo, g_RateNo[0]](:75-78 填的)。
#     断[B] TaskRate.c:86 = `if (rateNo != g_RateNo[0])`(+98) ⇒ 读 `rateNo` = **计算体的返回值**
#        (上面那条注释说"只占 2 项"是按 3-2 的写法; 这一对互相印证: 前=旧、后=新)。
#   ⚠ `msg`(:62) 不能读: `info scope` 实测它只在 0x21e6e-0x21e72 活, 到 :85(0x21eba) 早已出区间。
#   ⚠ `listNo`(:176) 也不能在一次里读: 它最后活区间 0x2227e-0x2228a, 与 `rateNo` 的 0x222ac+
#     **不相交** ⇒ 想同时看"取了哪张表"与"算出哪个费率"**必须**走全局镜像 `g_ListNo`/`g_SoltNo`
#     (AA80 路) —— 这正说明两种观测读的是同一个值的两条通道, 不是两套判据。
#   断[A]/断[B] 都**只在重算那一拍**命中(等值写费率数触发), 不占自然分节拍 —— 每段拨钟后开一次。

C_RATENUM_MAX = P.C_RATENUM_MAX



ERRFLAG_NAME = {0: "其他错误", 1: "无请求数据", 2: "密码错/未授权", 3: "通信速率不能更改",
                4: "年时区数超限", 5: "日时段数超限", 6: "费率数超限", 7: "保留"}




def errflag_of(note):
    """645 0xD4 应答 note → 错误标志 int(**位图**) 或 None。"""
    m = re.search(r"err=0x([0-9A-Fa-f]{2})", note or "")
    return int(m.group(1), 16) if m else None




def errflag_name(fl):
    """错误标志位图 → 人话。**多位同时置位不猜**(那种值本仓没见过, 编不出名字)。"""
    if fl is None:
        return "(未解出)"
    if fl == 0:
        return "无标志"
    if fl & (fl - 1):
        return "多位同置=0x%02X, 不猜" % fl
    b = fl.bit_length() - 1
    return "ER_%d(%s)" % (b, ERRFLAG_NAME.get(b, "保留"))




# 8 个费率参量: key → (645 DI 人类串, 写值真值字节数, 范围, 名称)。范围取自**写入口自己的判定**
# (DLT645App.c:1695-1800 / :2087-2117)。
# ⚠ **写入口域 ≠ 计算体守卫域** —— 别再把这两者当同一套口径(旧注释就是这么写的, 已按实测改):
#   `noWeekDay` 两个写入口(645:2100 / 698:10550)**都明写 `|| (值==0xFF)` 收 0xFF**, 而计算体
#   `TaskRate.c:186` 的守卫是 `(==0) || (>8)` ⇒ **拒 0xFF**。两者不合 ⇒ 见 `_RATE_PARA_EXTRA`。
RATE_PARA_FIELDS = [
    ("zone",      "04000201", 1, (1, 14),   "年时区数"),
    ("list",      "04000202", 1, (1, 8),    "日时段表数"),
    ("slot",      "04000203", 1, (1, 14),   "日时段数"),
    ("rate",      "04000204", 1, (1, 12),   "费率数(上限 C_RateNum=12)"),
    ("holiday",   "04000205", 2, (0, 9),    "公共假日数"),
    ("step",      "04000207", 1, (0, 7),    "阶梯数(非本地表 ⇒ ER_D0D1, 本表非本地 ⇒ 死)"),
    ("zWeekDay",  "04000801", 1, (0, 0xFF), "周休日特征字(**位图**: 置位=工作日, 清位=周休日)"),
    ("noWeekDay", "04000802", 1, (1, 8),    "周休使用时段表表号(1..8; **0xFF=无, 写入口收而守卫拒** —— 见 _RATE_PARA_EXTRA)"),
]


RATE_PARA_DI = {k: di for k, di, _nb, _rg, _nm in RATE_PARA_FIELDS}


_RATE_PARA_NB = {k: nb for k, _di, nb, _rg, _nm in RATE_PARA_FIELDS}


_RATE_PARA_RANGE = {k: rg for k, _di, _nb, rg, _nm in RATE_PARA_FIELDS}


_RATE_PARA_NAME = {k: nm for k, _di, _nb, _rg, nm in RATE_PARA_FIELDS}


# 例外: 编/解码**不走 BCD** 的字段。其余数值字段写侧收 BCD、读回也是 BCD。
#   · `zWeekDay` = 位图, 本就不该 BCD(0x7F 曾被编成 0x27, 见 rate_val 的 ⚠); 写读两侧都原样。
#   · `noWeekDay` = **写侧原样、读侧 BCD** —— 固件两侧不对称(2026-09-10 探针实测):
#       写 `DLT645App.c:2099-2101` 直接拿 `pFrame[DAT8]` 比 `1..8 || ==0xFF`、`pFrame[DAT16]=pFrame[DAT8]`
#       原样搬(对照同处 `case 0x00020401` 费率数走的是 `BCD_HEX`) ⇒ **0xFF 存得进去**;
#       读 `DLT645App.c:5685-5690` 却是 `pFrame[DAT0] = HEX_BCD(pFrame[DAT7])` ⇒ **按十进制转换**,
#       而 `HEX_BCD` 是 `Common.c:35` 那个 `hex %= 100` 的**静默截位**版 ⇒ **写 0xFF、读回 0x55**。
#     归 RAW 仅为让 0xFF **编得出**(bcd8 会抛); 解码侧两法同值 —— 1..8 时原样与 BCD 同形,
#     0xFF 时 RAW 给 85、BCD 解 0x55 也给 85 ⇒ **读回数值不受此归类影响**(实测 85 就是表报的)。
RATE_PARA_RAW = ("zWeekDay", "noWeekDay")


# 例外: **写入口受理但不在"主域"里的散值**。`noWeekDay` 的 0xFF 是标准里"周休日不使用时段表"义,
# 645:2100 / 698:10550 两个写入口都专门写了 `|| (值==0xFF)` 收它 ⇒ 工具必须发得出去(旧 range=(1,8)
# 把它挡在判定外, 于是"这条固件缺陷从我的工具里根本发不出来", 3-1 的 ④b 就被误记成"协议侧造不出")。
# ⚠ 发 0xFF 之后**别指望读回 0xFF**: 计算体守卫每轮把它判越界、`:188` 把整 8 字段 `Copy_Data` 成
#   `TAB_RatePara` 默认 ⇒ 镜像(g_RatePara / Get_RatePara 给的数组长度)变默认, 而 EEPROM(对外读)
#   仍是 0xFF —— **读写分叉**(2026-09-11 实探)。
_RATE_PARA_EXTRA = {"noWeekDay": (0xFF,)}


# ⚠ 公共假日数范围写 (0,9) 而非规格说的 0..50: 写入口的判定是
#   `(0x00 == pFrame[DAT9]) && ((pFrame[DAT8]&0x0F) <= 0x09)` ⇒ **高位字节必须为 0**, 线上只认个位。
#   0..50 是**表内容量**(LEN_Holiday/4 = 50 条), 不是"假日数"字段能取的数。本表只证到 9;
#   要往 10 以上写, 先回源码核那个判定再说 —— 别按 0..50 硬发(会白花一帧还被拒)。
# `g_RatePara` 镜像是**二进制/HEX 形态**(不是 BCD): TaskRate.c:180-186 直接拿它与 14/8/12 这些
# **十进制常数**比大小, 中间不带 BCD 转换。实测 `01 02 08 04 00 00 7F 01` 对上
# 年时区1/日时段表2/日时段8/费率4/假日0/阶梯0/特征字0x7F/周休表号1 —— 与 645 读回的 BCD 值互证。
_RP_ORDER = ("zone", "list", "slot", "rate", "holiday", "step", "zWeekDay", "noWeekDay")




def bcd8(n):
    """n(0..99) → 1B BCD。固件写侧 `Is_nBCD` 拒非 BCD、用 `BCD_HEX` 解。"""
    if not (0 <= n <= 99):
        raise ValueError("bcd8 只吃 0..99, 实为 %r(超了就是**十进制位数超一个字节**, 别静默截)" % (n,))
    return ((n // 10) << 4) | (n % 10)


def unbcd8(b):
    """1B BCD → 整数. `bcd8` 的逆, 读侧用(固件读侧是 `Platform/Common.c:HEX_BCD`, 与 `bcd8` 同式)。
    非 BCD 字节一律**抛**不猜 —— 静默当二进制解正是"写 28 读回 40"那种假读数的来源。"""
    b = int(b)
    if (b >> 4) > 0x09 or (b & 0x0F) > 0x09:
        raise ValueError("0x%02X 不是 BCD 字节(固件 `Is_nBCD` 也不认它)" % (b & 0xFF,))
    return (b >> 4) * 10 + (b & 0x0F)




def rate_val(n, nb=1, key=None):
    """费率参量值 → 645 写值 hex = 8B 受控前缀 + nb B 真值(**低位在前**)。

    **位图字段**(`RATE_PARA_RAW`, 如周休日特征字)**原样直出**, 其余数值字段按 BCD 编。
    ⚠ 2026-09-10 实踩(这颗雷很贵): 写侧原先**一律 BCD**, 于是想写 0x7F 的位图被
    `bcd8((0x7F // 1) % 100)` = `bcd8(27)` 编成 **0x27**(0b00100111) —— 把"七天全是工作日"改成了
    "周日/周一/周二/周五工作日"。而**读侧 `dec_rate_val` 本来就有 RAW 分支**、读回 0x27 也自洽,
    于是脚本一路跑到 ③c 才以「期望表号 1 实得 2」的形式暴露(周四被当成周休日 ⇒ 走了周休表),
    归因极难: `bcd8` 的 `% 100` 把一个越界值**静默截位**, 而 0x7F 恰好在范围判定 (0,0xFF) 之内。
    修法: 写侧认同一个 `RATE_PARA_RAW`, 且越界一律**抛**不截(见 `bcd8` 的新判定)。
    """
    if key in RATE_PARA_RAW:
        if not (0 <= int(n) <= 0xFF):
            raise ValueError("%s 是位图, 值须 0..0xFF, 实为 %r" % (key, n))
        return (_SWSET_PREFIX + bytes([int(n) & 0xFF])).hex()
    if not (0 <= int(n) < 100 ** nb):
        raise ValueError("%s=%r 超出 %d 字节 BCD 能表示的范围(0..%d)" % (key, n, nb, 100 ** nb - 1))
    return (_SWSET_PREFIX + bytes(bcd8((n // (100 ** i)) % 100) for i in range(nb))).hex()




def dec_rate_val(key, val, nb):
    """费率参量 645 读回值 → int; 非 BCD 或长度不够回 None(**不猜**)。特征字位图原样解。"""
    if not val or len(val) < nb:
        return None
    b = val[:nb]
    if key in RATE_PARA_RAW:
        return b[0]
    n = 0
    for i in range(nb):
        hi, lo = b[i] >> 4, b[i] & 0x0F
        if hi > 9 or lo > 9:
            return None          # 非 BCD ⇒ 不猜(拿它当数用会把 0x7F 读成 7)
        n += (hi * 10 + lo) * (100 ** i)
    return n




def read_rate_param(ser, key, wait=2.0, quiet=False):
    """645 读**一个**费率参量 → int 或 None。本函数自打印(quiet=True 只静默)。"""
    di, nb = RATE_PARA_DI[key], _RATE_PARA_NB[key]
    v = read_param_di(ser, di, wait=wait, quiet=quiet,
                      head="读费率参量 %s(%s, DI %s)" % (_RATE_PARA_NAME[key], key, di))
    return dec_rate_val(key, v, nb)




def read_rate_para(ser, wait=2.0, quiet=False):
    """645 读**全部 8 个**费率参量 → {key: int|None}。本函数自打印(逐条)。"""
    return {k: read_rate_param(ser, k, wait=wait, quiet=quiet) for k, _di, _nb, _rg, _nm in RATE_PARA_FIELDS}




def write_rate_param(ser, key, n, wait=2.5, quiet=False):
    """645 受控写一个费率参量(需 enter_factory) → (verdict, note)。本函数自打印。
    ⚠ 每个费率写入口**成功后都 Post_Message(ID_TaskRate,MSG_MinStep)** ⇒ 本调用顺带 = 确定性重算触发。
    越界**不下发**(写入口自己也会拒, 但别为此白花一帧且多落一条记录)。
    ⚠ 判定的**唯一来源是写入口**, 不是计算体守卫 —— 两者在 `noWeekDay` 上不合(`_RATE_PARA_EXTRA`)。"""
    lo, hi = _RATE_PARA_RANGE[key]
    extra = _RATE_PARA_EXTRA.get(key, ())
    if not (lo <= n <= hi or n in extra):
        return "FAIL", "越界不下发: %s=%d 不在 %d..%d%s" % (
            key, n, lo, hi, (" ∪ %s" % (list(extra),)) if extra else "")
    di, nb = RATE_PARA_DI[key], _RATE_PARA_NB[key]
    return write_param_di(ser, di, rate_val(n, nb, key=key), wait=wait, quiet=quiet, tag="wr_rate_" + key,
                          head="写费率参量 %s(%s) = %d" % (_RATE_PARA_NAME[key], key, n))




def holiday_di(item):
    """公共假日第 item 条(1..LEN_Holiday/4) → 645 DI 人类串。**条目号在最低组** ⇒ 人类串的末字节。"""
    return "040300%02X" % int(item)




def read_holiday(ser, item, wait=2.0, quiet=False):
    """645 读公共假日第 item 条 → {"raw":…, "val":(表号,日,月,年)|None, "empty":bool}。
    读侧 `nHEX_nBCD` 把表内 HEX 转回 BCD(DLT645App.c:6301-6306) ⇒ **线上是 BCD**。
    非 BCD 就 val=None(不猜); 全 00/全 FF = 空条目(empty=True)。"""
    v = read_param_di(ser, holiday_di(item), wait=wait, quiet=quiet,
                      head="读公共假日第%d条" % item)
    b = (v or b"")[:4]
    out = {"raw": b.hex(" ").upper() if b else "", "val": None, "empty": False}
    if len(b) < 4:
        return out
    if b == b"\x00" * 4 or b == b"\xff" * 4:
        out["empty"] = True
        return out
    if any((x >> 4) > 9 or (x & 0x0F) > 9 for x in b):
        return out               # 非 BCD ⇒ val 留 None
    out["val"] = (b[0], b[1], b[2], b[3])        # (表号, 日, 月, 年) —— 顺序依据见段头注①
    return out




def write_holiday(ser, item, tno, day, month, year, wait=2.5, quiet=False):
    """645 写公共假日第 item 条 = (时段表号, 日, 月, 年) BCD → (verdict, note)。写后固件自动重算。
    ⚠ 副作用: 写侧 `Recd_PrgHoliday` 会落一条**编程记录**(与 3-2 写切换设定同性质)。"""
    return write_param_di(ser, holiday_di(item),
                          (_SWSET_PREFIX + bytes(bcd8(x) for x in (tno, day, month, year))).hex(),
                          wait=wait, quiet=quiet, tag="wr_holiday_%d" % item,
                          head="写公共假日第%d条 = 表号%d 日%d 月%d 年%d"
                               % (item, tno, day, month, year))




def erase_holiday(ser, item, wait=2.5, quiet=False):
    """645 擦除公共假日第 item 条(值写全 00 —— 固件 :2853 `Comp_Value(...,0x00,4)` 即擦除支)。"""
    return write_param_di(ser, holiday_di(item), (_SWSET_PREFIX + b"\x00" * 4).hex(),
                          wait=wait, quiet=quiet, tag="erase_holiday_%d" % item,
                          head="擦除公共假日第%d条(写全00)" % item)




def rate_trace_decode(rv):
    """AA80 那次读回的**原始字节快照** → dict。**读由调用方做**(脚本里那几行裸 `watch.watch_vars`),
    这里只解码; 传进来的快照缺项/为 None, 对应的键就是 None(不拿 0 冒充, 免与"真值就是 0"混)。
    键: rate(g_RateNo[0]) / list(g_ListNo) / solt(g_SoltNo) / para(8 字段 dict) / zone_sw / slot_sw。
    为什么读**全局**而不是在一次里读 `listNo` 局部量: 见段头「断点观测」那两条 ⚠ —— `listNo` 与
    `rateNo` 的 DWARF 活跃区间**不相交**, 一次读不到两者; 而这两个全局就是 :258/:264 无条件赋的镜像。"""
    rv = rv or {}
    out = {"rate": None, "list": None, "solt": None, "para": None, "zone_sw": None, "slot_sw": None}
    b = rv.get("g_RateNo")
    if b:
        out["rate"] = b[0]           # [0]=费率号, [1][2]=Fetch_CRC(不是费率的一部分)
    for src, dst in (("g_ListNo", "list"), ("g_SoltNo", "solt"),
                     ("g_ZoneSwNo", "zone_sw"), ("g_SlotSwNo", "slot_sw")):
        b = rv.get(src)
        if b:
            out[dst] = b[0]
    p = rv.get("g_RatePara")
    if p and len(p) >= 8:
        out["para"] = dict(zip(_RP_ORDER, p[:8]))
    return out




def force_rate_recalc(ser, rate_n, wait=2.5, quiet=False):
    """确定性触发一次费率重算: **等值写费率数** ⇒ 固件 `Post_Message(ID_TaskRate, MSG_MinStep)`。
    为什么不用自然分节拍: Run_TaskRate 约 1 次/分才进一次(TaskRate.c:74) ⇒ 8 段要等 ~8 分钟;
    而写入口自带的那条 Post_Message 是**同一条消息**, 只是时机由我们掌握。"""
    return write_rate_param(ser, "rate", rate_n, wait=wait, quiet=quiet)




def rate_at(ser, when, rate_n, settle=1.6, wait=2.5, trig=None, bp=None, *, read_trace):
    """拨钟到 when → 等管理芯跟钟 → 强制重算 → 读全局镜像 → dict(trace)。
    带会话时: 那一次"重算"**走断点动作**(`trig`), 于是同一拍里既拿到串口的写应答、又拿到固件内
    `rateNo`/`backup` 的读数 —— 两种观测共用这一拍, 不是跑两遍。

    `bp` 的两种写法(breakpoint 的 `with_trigger` 两种都收, 差别在断点**活多久**):
      · `{"at": <断点字面量, 四种写法见 _bpok>, "vars": (…)}` —— **②③ 这种要连打 8 次以上的一律用这种**:
        breakpoint **当场挂、用完必撤**(命中撤、没命中补撤), 断点一次只活一次。
      · `{"no": bpno, "vars": (…)}` —— 调用方**自己**预先挂好的断点(为跨次复用)。
        ⚠ 断点横跨"没有轮询在管"的那几秒时, 它**自己会命中**并把核心撂停, 此后每条 645/698 帧
        都收不到回(2026-09-10 实测 `TaskRate.c:85` 高频行: 挂上什么都不干, 第 5 秒就停;
        3-1 首跑整轮哑掉即此)。**能用 `at` 就别用 `no`。**

    `read_trace` = **调用方给的 AA80 读原语**(`(ser, tag=…)` → 那次读回的原始字节快照): 读在脚本
    (裸 `watch.watch_vars`), 解码在 `rate_trace_decode`。
    """
    set_meter_clock_set(ser, when, chip="计量芯", wait=wait)
    time.sleep(settle)                     # 管理芯跟主钟实测 <1.5s; 给 1.6s 余量
    b = bp or {}
    at = b.get("at") or b.get("no")        # `at`=(文件,行号) → 由 breakpoint 当场挂/用完撤
    r = (trig or _direct_trigger)(at, force_rate_recalc, ser, rate_n,
                                  wait=wait, timeout=(wait * 4 + 10), _vars=b.get("vars") or (),
                                  _drop=bool(b.get("at")))
    return rate_trace_decode(read_trace(ser, tag="拨钟到 %s 后" % when)), r




def seg_midpoints(entries):
    """时段表(升序 [(时,分,费率号)]) → [(段号(1起), 'HH:MM:SS', 该段费率号)] —— 每段取**中点**时刻。
    取中点而非段首: 段首与上一段边界同刻, 边界归属规则(:267 用 `>=`)会让"算哪一段"变成对实现的
    猜测; 取中点则**任何**合理实现都落在本段内 ⇒ 判据测的是归属, 不夹带边界约定。"""
    out = []
    for i, (h, mi, r) in enumerate(entries):
        start = h * 60 + mi
        end = (entries[i + 1][0] * 60 + entries[i + 1][1]) if i + 1 < len(entries) else 24 * 60
        mid = (start + end) // 2 if end > start else start
        out.append((i + 1, "%02d:%02d:00" % (mid // 60, mid % 60), r))
    return out




def active_slot_no(ser, month, day, chip=None, wait=3.0):
    """本表当前生效的**时段表号** = 时区表(当前套)按 (月,日) 选出的那条 → (表号|None, 说明)。
    同时**就是"普通日路径"的期望值**(判据③c) —— 所以它不从常量来, 从表上读。"""
    zt = zone_tab_whole_parse(read_tab_whole(ser, "zone", "cur", chip=chip, wait=wait))
    if zt is None:
        return None, "当前套时区表读回形态不符, 无法判定生效表号"
    no = which_slot_at(zt, month, day)
    return no, "当前套时区表 %s ⇒ (%d,%d) 生效表号=%s" % (zt, month, day, no)




def ymd_of(date_str):
    """'YYYY-MM-DD' → (日, 月, 年%100)。**顺序与公共假日值的字节序一致**(段头注①)。"""
    y, m, d = (int(x) for x in date_str.split("-"))
    return d, m, y % 100




# ---- 继电器动作许可(固件判定, 决定 5-9/5-10 能不能落事件) ----
# 定址(FW TaskRelay.c, 2026-09-10 源码+实表坐实): Run_TaskRelay 每条动作路径都要求
#   (g_PlcState==0xFFFFFFFF 载波未接 || (g_PlcState&0xF)==0 停通讯) 且 Get_CompFlag(CMP_075Un,4)==0xFF。
# 不满足 → g_RelayBlk=TRUE(闭锁): 继电器不动作、Recd_CtrlRelay 不调用 → 5-9/5-10 事件【不产生】。
# 这是 DL/T698 的防误跳要求(低于 75%Un 不允许跳闸), 属【固件正确行为】, 不是缺陷。
# 台面含义: 给表加的电压须 ≥75%Un(本台 C_Un=220V → ≥165V), 否则 5-9/5-10 只能用 IAR 证"被闭锁"这半支。
CMP_075UN_IDX = P.CMP_075UN_IDX





def relay_gate_decode(body):
    """管理芯 `g_CompFlg` 的**读回字节** → (允许动作?, 说明)。**只解码不读**。

    判据 = `g_CompFlg[CMP_075Un]` 低 4 位(连续 4 个比较周期)全 1 → 电压≥75%Un。
    读由调用点自己发: 脚本走 `W.watch_vars(ser, ["g_CompFlg"])`, `relay_precheck` 走 `W.read_mem_aa80`
    —— 这里只认字节, 故两条通路共用同一份判据文字。
    `body=None`(本次没读到)与"读到了但没到 75%Un"(固件按防误跳闭锁)**都返 `False`**, 说明里分得开。
    """
    if body is None:
        return False, "读不到 g_CompFlg(画像未登记 / AA80 无应答)"
    flag = body[CMP_075UN_IDX] if len(body) > CMP_075UN_IDX else 0
    txt = " ".join("%02X" % b for b in body)
    if (flag & 0x0F) == 0x0F:
        return True, "电压≥75%%Un, 允许动作(g_CompFlg=%s)" % txt
    return False, ("电压<75%%Un → 固件闭锁(g_RelayBlk=TRUE), 继电器不动作、5-9/5-10 事件不产生 "
                   "(g_CompFlg=%s; 本台需 ≥75%%Un≈165V 才放行)" % txt)




def relay_precheck(ser, wait=2.0):
    """读 → 管理芯: 继电器动作许可(AA80 直读 g_CompFlg, Watch 等价) → (ok, 说明). 本函数自打印.
    判据文字与解码在 `relay_gate_decode`, 本函数只管把那一读发出去。
    只有 ok=True 时 ctrl_relay 才可能真动作并落 5-9/5-10 事件; 否则固件按防误跳闭锁(见上段)。"""
    head = "继电器动作许可(AA80 g_CompFlg[%d]=75%%Un)" % CMP_075UN_IDX
    rec = watch._pvar_addr("g_CompFlg")
    if not rec:
        opout(head, None, "画像未登记 g_CompFlg, 无法判前置", ok=False)
        return False, "画像未登记 g_CompFlg"
    verdict, data = watch.read_mem_aa80(ser, 1, rec[0] - watch.RAM_BASE, rec[1], wait=wait)
    if verdict != "PASS":
        return False, "AA80 读 g_CompFlg 失败"
    ok, note = relay_gate_decode(bytes.fromhex(data.replace(" ", "")))
    opout(head, None, note, ok=ok)
    return ok, note




def _relay_at_now(ser, plus=5):
    """读表钟 → (年2,月,日,时,分,秒) 并推后 plus 秒(固件要求执行时间≥当前表钟, DLT645App.c:3471)。"""
    ct = read_clock(ser, quiet=True)
    if not ct:
        return None
    dt = datetime.datetime.strptime(ct.strip(), "%Y-%m-%d %H:%M:%S") + datetime.timedelta(seconds=plus)
    return (dt.year % 100, dt.month, dt.day, dt.hour, dt.minute, dt.second)




def _relay_head(op, delay):
    """645 0x1C 跳合闸那一族的**功能名**。帧行与判定行共用这一份 —— 别在两处各拼一遍
    (原先 `ctrl_relay_reply` 的"读不到表钟"那条自己拼了个短名 `645 0x1C(拉)`, 而 `ctrl_relay`
    的判定行拼的是长名, 同一次操作在日志里两个长相)。"""
    code = op if isinstance(op, int) else RELAY_OP_CODE.get(op, 0x1A)
    return "0x1C 跳合闸=%s(操作字0x%02X %s) 延时%ds" % (op, code, RELAY_CMD_R.get(code, "?"), delay)




def ctrl_relay_reply(ser, op="拉", delay=0, at=None, wait=3.0):
    """发送 → 管理芯: 645 0x1C **原样**(跳合闸/保电/解除/预跳闸/报警) → `(操作字, 应答命令字节, 应答数据域, 帧)`。

    与 `ctrl_relay` 的分工: 那个把应答**收成**一个 verdict 串(PASS/FAIL/TBD, 给"发一发看看"用);
    这个把应答**原样交出来** —— 判据要区分"受理(0x9C)"与"被拒(0xDC)与为什么拒"时, 一个 FAIL
    不够: 无应答也是 FAIL, 而"无应答"与"被拒"是两件不同的事。判读一律由调用方做, 本函数不判。

    应答形状(源码依据 `DLT645Link.c:515-544`): 受理 ⇒ `pFrame[CMD] |= 0x80` → **0x9C**;
    被拒 ⇒ `|= 0xC0` → **0xDC**, 数据域首字节 = `1<<comSta`(错误位)。`comSta` 是 `Set_RelayCmdR`
    的返回值, 拦截那三条路**都**回 `ER_PSWD`(TaskRelay.c:885) ⇒ 错误位恒 `0x04` ——
    「具体被谁拦的」装不进这一字节, 只在 `g_CtrlStat[1]` 的位上(见 10-1 段头注)。
    ⚠ `back`(LEN==0x1C 那种帧才取)本帧恒 0 ⇒ 应答**不带**控制状态字, 数据域就 1 字节。

    返回 `cmd is None` = 没收到应答(超时/串口哑), `seg = b""`。
    ⚠ 副作用与前置同 `ctrl_relay`(继电器真动作 / 需 `enter_factory`)。"""
    head = _relay_head(op, delay)
    if at is None:
        at = _relay_at_now(ser)
        if at is None:
            opout(head, None, "读不到表钟, 无法定执行时间", ok=False)
            return (op if isinstance(op, int) else RELAY_OP_CODE.get(op, 0x1A)), None, b"", None
    code = op if isinstance(op, int) else RELAY_OP_CODE.get(op, 0x1A)
    frame = _relay_frame(op, delay, at)
    rx = send_frame(ser, frame, wait=wait, tag="relay", peer="管理芯", what=head)
    cmd, seg, _note = decode_645_reply(rx)
    return code, cmd, bytes(seg or b""), frame




def ctrl_relay(ser, op="拉", delay=0, at=None, wait=3.0):
    """发送 → 管理芯: 645 0x1C 跳合闸控制(触发 5-9 拉闸 / 5-10 合闸 事件) → verdict. 本函数自打印.
    op: '拉'/'拉闸'(操作字 0x1A) 或 '合'/'合闸'(0x1C 直接合闸), 亦可直接给操作字(见 RELAY_CMD_R)。
    delay: 延时秒(固件 DAT5×5)。at: (年2,月,日,时,分,秒) 执行时间; None=读表钟+5s(须≥当前钟 :3471)。
    ⚠ 副作用: 继电器真动作(拉闸断负载/合闸通负载)。前置 enter_factory 或密码(:3456)。
    ⚠ 另需台面 TAB_MeterSty.relay 配成内置/外置继电器, 否则 :3492 回 ER_OTHER。"""
    code, cmd, seg, frame = ctrl_relay_reply(ser, op, delay=delay, at=at, wait=wait)
    head = _relay_head(op, delay)          # 与发帧那一行**同一份**功能名, 见 _relay_head 的 docstring
    if frame is None:
        return "TBD"
    if cmd == 0x9C:
        opout(head, frame, "0x1C 已受理(9C=1C|0x80); 动作→TaskRelay.c:278 Upd_RelayCmd→:335 Recd_CtrlRelay")
        return "PASS"
    if cmd == 0xDC:
        note = "0x1C 被拒 DC " + (seg.hex(" ").upper() or "无数据域")
    else:
        note = "无 0x9C 应答" + (("(命令 0x%02X)" % cmd) if cmd is not None else "")
    opout(head, frame, note, ok=False)
    return "FAIL"




# ============================ 记录行/电能整列判据(通用: 各冻结/事件记录做「电量快照==当前」字节对拍) ============================
# 记录默认列(OAD 见对表操作总纲 §1/审计纪要 §3): 序号 20230200 / 时间 20210200 / 组合整列 00000400 / 正向整列 00100400.
# 4位小数电能「整列」元素规范形态 = 01 05 + 5 个 9 字节的电能(每项 1 字节首码 + 8 字节数值) = 47B; 应答行/GET 在整行或列尾带 2B 外壳 00 00,
# 故对拍 = 截到规范 47B 再比, 避开列尾噪音。整列 OAD 读的是满集合元素, 首个字节是对象位: 组合 0x14 / 正向 0x15(2026-09-09 探针坐实)。
_REC_SEQ_OAD = REC_SEQ_OAD        # 冻结记录·记录序号列 (p698 标准对象模型)


_REC_TIME_OAD = REC_TIME_OAD      # 冻结记录·冻结时间列


_ENE_COMB_FULL_OAD = ENE_COMB_FULL_OAD  # 组合有功(4位小数)整列


_ENE_FWD_FULL_OAD = ENE_FWD_FULL_OAD    # 正向有功(4位小数)整列




def rcsd(*oad_hex):
    """GetRequestRecord 列选 RCSD = 列数1B + 每列 [00][4B 列OAD]. oad_hex 例 '20230200'/'00000400'."""
    out = bytearray([len(oad_hex)])
    for o in oad_hex:
        out += b"\x00" + bytes.fromhex(o)
    return bytes(out)




def read_record_ud(ser, subclass, pos, rcsd, chip=None, wait=3.0):
    """发送 → 698 GetRequestRecord(RSD 09 pos 单行, 自定义 RCSD 列选) → ud(APDU) 或 b''.
    subclass: 0x00瞬时/0x02分钟/0x03小时/0x05结算, OAD=50 <子类> 02 00. 静默(判读由上层做)."""
    apdu = build_getrecord_apdu(0x03, subclass, rsd=bytes([0x09, int(pos) & 0xFF]), rcsd=bytes(rcsd))
    rx = send_frame(ser, frame_698(apdu, addr=chip_addr(chip)), wait=wait,
                    tag="rec_ud_r%02x" % int(subclass), peer=_chip_name(chip),
                    what="GetRequestRecord 子类0x%02X 第%d条 (原始 ud, 上层判读)" % (int(subclass), int(pos)))
    return split_apdu(rx or b"")




def read_oad_ud(ser, oad, chip=None, wait=2.0):
    """发送 → 698 普通 GET 读一个 OAD → ud(APDU) 或 b''. 静默(判读由上层做)."""
    rx = send_frame(ser, frame_698(build_read_apdu(0x05, oad), addr=chip_addr(chip)), wait=wait,
                    tag="get_" + oad, peer=_chip_name(chip),
                    what="GET 读 OAD %s (原始 ud, 上层判读)" % oad)
    return split_apdu(rx or b"")




def norm_energy47(b):
    """电能整列元素规范到 47B(01 05 + 5 个 9 字节的电能), 截掉应答行/GET 列尾常带的 2B 00 00 外壳. 短于47按原样(异常由上层判)."""
    return bytes(b)[:47]




def energy_slot_zero(b):
    """规范47B整列载荷是否全 0(=0.0000, 4位小数): 5 个 9 字节电能各 = 对象位(14/15) + 8 字节零. → True/False/None(形态不规)."""
    if len(b) != 47 or b[0:2] != b"\x01\x05":
        return None
    leads = [b[i] for i in range(2, 47, 9)]
    vals = b"".join(b[i + 1:i + 9] for i in range(2, 47, 9))
    return bool(leads and all(x in (0x14, 0x15) for x in leads)) and vals == b"\x00" * 40




def record_energy_cols(ud, n=2):
    """从 GetRequestRecord 应答行 ud 抽 n 个电能整列(默认 组合+正向), 各规范 47B → [47B,...] 或 None.
    定位: 序号元素由 `p698.record_seq_at` 定位, 冻结时标(1C+7B)由 `p698.record_time_at`
    从序号之后取, 再往后找 n 个 '01 05' 整列数据头(载荷不含 01/05, 可作列界);
    段长不定(两列间夹下一列 OAD), 故各段截 47B 即得该列完整元素.
    ⚠ 时标不许从整条应答的头 `find(b"\\x1c")` —— 序号低字节自己就可能是 0x1C(序号 28、284 …),
      那样 `tail` 从序号里起头, 后面的列界全跟着错位(理由见 `p698.record_time_at`)."""
    if not ud:
        return None
    _i = record_seq_at(ud)
    t = record_time_at(ud, _i) if _i is not None else -1
    if t < 0:
        return None
    tail = ud[t + 8:]
    marks = []
    i = tail.find(b"\x01\x05")
    while i >= 0 and len(marks) < n:
        marks.append(i)
        i = tail.find(b"\x01\x05", i + 2)
    if len(marks) < n:
        return None
    out = []
    for k in range(n):
        end = marks[k + 1] if k + 1 < n else len(tail)
        out.append(norm_energy47(tail[marks[k]:end]))
    return out




def record_cols_chained(ud, n):
    """GetRequestRecord 应答里**序号列/时间列之后的 n 个单项电量列**的 9B 元素 → `[bytes,…]` 或 None。

    应答数据段的应有形态(按 698 记录行的通行形态定, 不按某一次实测字节定):
      `85 03` <OAD4> <RCSD 回显> 之后 = `01`(SEQUENCE OF 行) + 行数1B + 每行;
      行 = 各列值**按 RCSD 顺序背靠背**(RCSD 只在应答头回显一次, 不逐列夹在数据里, DLT698App.c:5624)。
      列值: 序号列 = `06`+4B / 时间列 = `1C`+7B / 电量列 = **1B 对象位(0x14 或 0x15) + 8B 4位小数数值**。
    故本函数只切"单项电量列"这一支: 自时间列末字节起每 9B 一列, 共 n 列。
    整列多项(总+费率 5 项)时外面再套 `01 05` 头 + 5×9B —— 那是 `record_energy_cols` 那一支。

    本函数只认形态, **不判对象位该是哪一个** —— 那个字节是判据的料(有符号该 0x14 / 无符号该 0x15,
    `DLT698App.c:143-144`), 交给 `minfrez_energy_match` 逐列比。放在这里比会把"符号性翻了"记成
    "形态不认识"(= 未证), 与"这一列不符"(= 失败) 混成一样(CLAUDE.md 第 30 条)。

    ⚠ 早先按"每列 `01 xx` 头 + xx×9B"链式切, 而那个头在单项列上**不存在**(实测 12 列一个都没有),
      于是那一版恒返回 None(4-2 ⑪ 记未证的真因)。现在按定长切, 并用**列后余量**自检: 切完 n 列
      剩下的必须是行尾那 ≤2B 的 `00` 外壳, 否则算形态不认(返回 None, 不硬解, 也不往前挪一格再试)。
    """
    if not ud:
        return None
    _i = record_seq_at(ud)
    t = record_time_at(ud, _i) if _i is not None else -1
    if t < 0:
        return None
    p, out = t + 8, []
    for _ in range(int(n)):
        if p + 9 > len(ud) or ud[p] not in (0x14, 0x15):
            return None
        out.append(bytes(ud[p:p + 9]))
        p += 9
    rest = bytes(ud[p:])
    if len(rest) > 2 or rest.strip(b"\x00"):
        return None
    return out




def energy_ele_of(ud):
    """普通 GET 电能对象应答 ud 里的整列值元素(规范 47B). 应答: 85 01 <PIID> <OAD4> 01 <01 05 ...>; 值元素自 ud[8:] 起."""
    return norm_energy47(ud[8:]) if len(ud) >= 8 else None




def check_freeze_snapshot(ser, tag="", subclass=0x05, chip=None, pos=1,
                          comb_oad=_ENE_COMB_FULL_OAD, fwd_oad=_ENE_FWD_FULL_OAD, wait=3.0):
    """判据: 冻结记录内「电量快照」整列(组合/正向) 与 当前电能量对象整列 规范化 47B 逐字节对拍 → (ok, 说明).
    ok: True=字节一致+lead 对象位对 / False=不一致 / None=无法对拍(记录无行或 GET 无元素). 本函数自打印判定.
    内部: GetRequestRecord RCSD 扩列选(序号+时间+组合+正向整列) 读记录 pos 条 → 抽两整列;
          普通 GET 同 OAD 当前整列 → 各自截 47B(_norm47) 逐字节比. 字节同构由 probe(2026-09-09) 坐实。
    ⚠ 0 负载台面「真0」与「空快照(全0写坏)」不可分——判定=字节一致+列存在+lead 对象位对, 见返回说明。"""
    cls = _FREEZE_SUBCLASS_NAME.get(subclass, "sub%02X" % subclass)
    print("\n   数值判据(%s冻结 pos%d 记录电量快照 == 当前) [%s] ..." % (cls, pos, tag or "untagged"))
    rec = read_record_ud(ser, subclass, pos, rcsd(_REC_SEQ_OAD, _REC_TIME_OAD, comb_oad, fwd_oad),
                         chip=chip, wait=wait)
    pair = record_energy_cols(rec, 2) if rec else None
    cc = energy_ele_of(read_oad_ud(ser, comb_oad, chip=chip, wait=wait))
    cf = energy_ele_of(read_oad_ud(ser, fwd_oad, chip=chip, wait=wait))
    if not pair:
        print("   !! 记录%d列读回无行(ud空/无1C/无 01 05 双列界), 无法对拍" % pos)
        return None, "记录读回无行"
    if cc is None or cf is None:
        print("   !! 当前整列电能 GET 无元素")
        return None, "当前整列GET无元素"
    ok_c = (pair[0] == cc and pair[0][2] == 0x14)
    ok_f = (pair[1] == cf and pair[1][2] == 0x15)
    shape_ok = (len(pair[0]) == 47 and len(pair[1]) == 47
                and pair[0][0:2] == b"\x01\x05" and pair[1][0:2] == b"\x01\x05")
    zc, zf = energy_slot_zero(pair[0]), energy_slot_zero(pair[1])
    zero_payload = (zc is True and zf is True)
    print("   记录组合整列[%dB]=%s.. | 当前=%s..  -> %s" % (
        len(pair[0]), pair[0][:6].hex(" ").upper(), cc[:6].hex(" ").upper() if cc else "(无)",
        "一致" if ok_c else "不一致"))
    print("   记录正向整列[%dB]=%s.. | 当前=%s..  -> %s" % (
        len(pair[1]), pair[1][:6].hex(" ").upper(), cf[:6].hex(" ").upper() if cf else "(无)",
        "一致" if ok_f else "不一致"))
    print("   判定: %s (字节一致=%s, lead位=%s; 载荷=%s -> 4位小数对象 %s)" % (
        "PASS" if (ok_c and ok_f and shape_ok) else "FAIL/TBD",
        ok_c and ok_f,
        "组合14/正向15" if (shape_ok and pair[0][2] == 0x14 and pair[1][2] == 0x15) else "异常",
        "全0" if zero_payload else ("非0" if shape_ok else "形态异常"),
        "0.0000kWh" if zero_payload else "见上"))
    if not shape_ok:
        print("   ⚠ 记录电能整列形态不符(非47B/无01 05)——可能列错位, 对上面原始字节人工核")
        return False, "记录电能整列形态不符"
    return (ok_c and ok_f), ("组合/正向快照==当前%s" % ("(0.0000)" if ok_c and ok_f else "不一致"))





def inject_assigns(delta):
    """把 `objtime` 造成『比 `g_MeterTime` 快 `delta` 秒』的一串赋值 —— `delta` 可 0、可负。

    只动第 0 字节(秒), 其余五字节照抄 `g_MeterTime`(依据见上面那段布局实证)。
    ⚠ `delta` 为负时 `g_MeterTime[0] + (-1)` 在秒 = 0 处会**绕成 255**(字段是 `unsigned char`)
      —— 那不是"差 1 秒"而是"差 255 秒" ⇒ 会**误跟随**, 把"不该动"读成"动了"。
      调用方必须先 `wait_second_at_least()` 把秒抬到安全区(见 `clock_sync_evidence` 的 ③e)。
    """
    head = (("objtime[0]", "g_MeterTime[0] + (%d)" % delta),) if delta else \
           (("objtime[0]", "g_MeterTime[0]"),)
    return head + tuple(("objtime[%d]" % i, "g_MeterTime[%d]" % i) for i in range(1, 6))





def clock_dt(s):
    """读回的钟串 → datetime; 解析不了给 None(**不抛** —— 与两种观测同律: 读不到记「没做成」)。"""
    try:
        return datetime.datetime.strptime(str(s).strip()[:19], "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None




def clock_add(clock_str, secs):
    """钟串 + N 秒 → 钟串; **基准读不出就返回 `None`** —— 不拿 `datetime.now()` 兜底。

    ⚠ 这里**有意不**沿用探针那套"算不出就从现在起算"。本函数的返回值会被
      `set_meter_clock_set(..., chip="计量芯")` **写进真表**: 基准读失败时兜底成"本机当前时刻",
      造出来的是一个**看着完全合理的假目标**(2-1 首跑 ③ 实测: `m3` 读失败 → 目标被算成
      `2026-09-11 10:48:06`, 比刚对齐好的 10:49:01 还早, 与表上那颗钟毫无关系)。写进去不但
      测不出东西, 还**主动把表钟拨到一个错的时刻** —— 静默错误里最坏的一类。
      宁可让调用方拿到 `None` 自己决定"这一半不做"。
    """
    base = clock_dt(clock_str)
    if base is None:
        return None
    return (base + datetime.timedelta(seconds=secs)).strftime("%Y-%m-%d %H:%M:%S")




def clock_add_months(clock_str, months, day, tod="12:00:00"):
    """钟串跨 months 个月，指定日和时刻；基准或目标无效返回 None。"""
    base = clock_dt(clock_str)
    if base is None or day is None:
        return None
    try:
        m = base.month - 1 + int(months)
        target = "%04d-%02d-%02d %s" % (base.year + m // 12, m % 12 + 1, day, tod)
        datetime.datetime.strptime(target, "%Y-%m-%d %H:%M:%S")  # 写入表钟前验证完整日期和时刻。
    except (TypeError, ValueError, OverflowError):
        return None
    return target


def _spec_proto(frame_id):
    """目录帧 id → `common.loglabel` 里那个协议常量。id 一律写成 `<协议>.<名>`。

    ⚠ 没登记过的前缀**当场抛** —— 这条是钉子, 不是防御: 加了一条新前缀的目录项, 就该停下来想一下
      "这一族在日志上该标什么", 而不是让它悄悄出一行没有协议格的日志。
    """
    pre = frame_id.split(".", 1)[0]
    if pre not in _SPEC_PROTO:
        raise ValueError("帧目录 id 前缀 %r 未登记协议 —— 请在 _SPEC_PROTO 里补一条(见 common/loglabel)"
                         % pre)
    return _SPEC_PROTO[pre]




# 目录 id 前缀 → 协议。全 18 条目录项只有这两种前缀; 加新一族时**必须**在这儿加一行(见 _spec_proto)。
_SPEC_PROTO = {"645": loglabel.PROTO_645, "698": loglabel.PROTO_698}




def send_frame_id(ser, token, wait=3.0, quiet=False):
    """发**目录里已有**的帧: 按 id/别名解析 → 组帧 → 发 → 与 CLI `send` **同一套**机器判过。

    → `{verdict, reason, tx, rx, id}`; 本函数自打印(`quiet=True` 只静默返回)。

    为什么要有它: 脚本要点目录里某条帧(如 `698.action.freeze.immed` 广播瞬时冻结)时, 原先只有两条
    路 —— 在脚本里现拼帧(组帧是库的事), 或者在脚本里摸 `SPECS`(解析也是库的事)。
    本函数把 `resolve → _hex → tx_recv → machine_verdict` 这条链收成一个动词。**与 CLI `send`
    共用同一份 `SPECS` 与同一个 `machine_verdict`** —— 改判过规则只改一处, 不会两边分叉。
    """
    s = _one(token, "send")
    frame = _hex(s)          # 协议在 `_hex` 里就钉在帧上了, 这里不必也不再自己判断
    # ⚠ 功能名**只用 `name`**, 不带 `id` —— 原先写的是 `"645.factory | 进厂内(…)"`, 于是 `645`
    #   在帧行上出现两遍(协议格一次、名字里一次)。id 归事件流的 `tag`, 不进人读的那一行。
    what = s["name"]
    # ⚠ `peer` 按目录项声明取, **没声明就不写** —— 目录帧里有广播帧(698 瞬时冻结走 0xAA/0x99 地址),
    #   不声明时那一格空着出 `[发]`, 好过一律瞎填"管理芯"。要补就在 SPECS 那条上加 `peer="广播"`.
    rx = tx_recv(ser, frame, wait=wait, tag=s["id"],
                 peer=s.get("peer", ""), what=what)
    v, reason = machine_verdict(s, rx)
    if not quiet:
        opout(what, frame, "%s: %s" % (v, reason), ok=(v != "FAIL"))
    return {"verdict": v, "reason": reason, "tx": frame, "rx": rx, "id": s["id"]}




def next_billday_eve(clock_str, billday, force=None):
    """算链A目标 → (前夜 'YYYY-MM-DD 23:59:40', 结算日 'YYYY-MM-DD').
    force 给定时把 force 直接当"结算日前夜"、只补结算日=次日(脚本 TARGET_FORCE 手写覆盖用, clock_str 可 None);
    否则按表钟 clock_str 取"严格晚于现在"的下一个 d0 号结算日(跨月/跨年含 billday=1 eve 落月末, 交给 datetime)。
    纯函数, 不碰串口。"""
    if force:
        ev = datetime.datetime.strptime(force, "%Y-%m-%d %H:%M:%S")
        return force, (ev + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    cur = datetime.datetime.strptime(clock_str, "%Y-%m-%d %H:%M:%S")
    y, m = cur.year, cur.month

    def bill_dt(yy, mm):
        import calendar
        dd = min(billday, calendar.monthrange(yy, mm)[1])
        return datetime.datetime(yy, mm, dd)

    cand = bill_dt(y, m)
    if cand <= cur:
        m += 1
        if m > 12:
            m, y = 1, y + 1
        cand = bill_dt(y, m)
    eve = cand - datetime.timedelta(days=1)
    return eve.replace(hour=23, minute=59, second=40).strftime("%Y-%m-%d %H:%M:%S"), cand.strftime("%Y-%m-%d")




# ⚠ 2026-09-11 **删掉**了两个死函数 `judge_freeze_inc` 与 `all_passed`(无任何调用点)。
#   删它们的理由不是"占地方", 是**它们会当模板**: 两个都紧挨着已修好的 `bill_freeze_evidence`,
#   下一个写冻结判据的人最容易照抄隔壁那个"看着挺像"的:
#     · `judge_freeze_inc` 返回**裸 bool 无三态** —— "最新一条 无读回"记成 `False`(固件不对),
#       而"无基线"直接 `ok = True`(凭空判过)。两处正是 `judge.py` 模块头点名批的折法。
#     · `all_passed` 写着 `bool(hard) and all(hard)`: **空表判 FAIL**, 而 `None` 被 `hard` 筛掉、
#       **不进分母** ⇒ "读不回来"这一档在计数里直接蒸发, 只剩"全过/没过"两态。
#       这正是 `judge.tri_all` 那个函数的立身之因(见其 docstring: "空表判 FAIL、有项没读到也判 FAIL,
#       两者都把'没做成'说成了'固件不对'")。
#   要判"读回来的值对不对"走 `common.judge.tri_eq` / 汇总走 `tri_all`, 别再长出第三个。


def set_meter_clock_set(ser, target, chip="计量芯", wait=3.0):
    """发送 → <管理芯/计量芯>: 698 Set 写表钟 OAD 40000200 → (verdict, reason, dar|None). 本函数自打印.
    这是 OOPT 校钟用的命令形(实测日志 TestResult2609081735, 目标=计量芯 AF=0x15 才 DAR=0;
    管理芯 AF=0x05 同帧回 DAR=0xFF——该对象写已注释禁用)。APDU 逐字节:
      06 01 07 40 00 02 00 1C <年2B大端 2000+y2> <mo> <da> <h> <mi> <s> 00
    判过: 应答 SetResponse(86) DAR=0。回读是否真停住由调用方 read_clock 证实。"""
    peer = _chip_name(chip)
    head = "Set 写表钟 40000200 -> %s" % target
    t = _tp(target)                          # (y2,mo,d,h,mi,s)
    apdu = build_settime_apdu(0x07, *t)
    frame = frame_698(apdu, addr=chip_addr(chip))
    rx = send_frame(ser, frame, wait=wait, tag="set_clock_" + target, peer=peer, what=head)
    d = decode_set_ack(rx)
    if d is None:
        opout(head, frame, "无 SetResponse(86) 应答", ok=False)
        return "FAIL", "无 SetResponse(86) 应答", None
    if d["service"] == "ErrorResponse":
        opout(head, frame, "ErrorResponse DAR=%d(%s)" % (d["dar"], DAR.get(d["dar"], "?")),
               ok=False)
        return "FAIL", "ErrorResponse DAR=%d" % d["dar"], d["dar"]
    ok = d["dar"] == 0
    note = "SetResponse DAR=%s(%s)" % (d["dar"], DAR.get(d["dar"], "?"))
    opout(head, frame, note, ok=ok)
    return ("PASS" if ok else "FAIL"), note, d["dar"]




def write_oad_ud(ser, oad, data, chip=None, wait=3.0, tag=""):
    """发送 → <管理芯/计量芯>: 698 Set 写**任意** OAD(通用; 与 set_meter_clock_set 同一个 build_set_apdu)
    → (verdict, note, dar|None). 本函数自打印。
    oad: **必须 4 字节**(OI2+属性1+索引1, 如 `40150201`=备用套时区表第1项); 给 3 字节会组出长度不足的 APDU,
         固件 `DLT698App.c:16270` 回 DAR=253 错误APDU —— 那时是"帧没组对", 不是"这对象写不了"。
    data: 已编码好的**数据域**字节(bytes 或 hex 串, 类型外壳由调用方按对象给)。最省事的用法 = 先
         `read_oad_ud` 同一 OAD, 取应答 `ud[8:]` 原样回写 → **等值写**(状态零变化) —— 这是探
         "这对象能不能写"的标准手段, 不必先搞懂数据域语义。
    判过: 应答 SetResponse(86) DAR=0。**写没真落库由调用方回读证实**(本函数只证固件收下了)。
    常见非 0 DAR: 3 拒绝操作(该对象写被注释禁用) / 6 对象不存在 / 0x0B·20 需厂内(先 645.factory) /
         253 错误APDU(多半是 OAD 少给了一字节) / 254 服务不支持。"""
    o = oad.replace(" ", "")
    if len(o) != 8:
        print("   !! write_oad_ud 需 4 字节 OAD(8 hex), 收到 %r → 组出的 APDU 必被固件回 253 错误APDU" % oad)
    body = bytes.fromhex(data) if isinstance(data, str) else bytes(data)
    apdu = build_set_apdu(0x07, o, body)
    frame = frame_698(apdu, addr=chip_addr(chip))
    peer = _chip_name(chip)
    head = "Set 写 %s +%dB%s" % (o, len(body), ("  " + tag) if tag else "")
    rx = send_frame(ser, frame, wait=wait, tag="set_" + o, peer=peer, what=head)
    d = decode_set_ack(rx)
    if d is None:
        opout(head, frame, "无 SetResponse(86) 应答", ok=False)
        return "FAIL", "无 SetResponse(86) 应答", None
    if d["service"] == "ErrorResponse":
        note = "ErrorResponse DAR=%d(%s)" % (d["dar"], DAR.get(d["dar"], "?"))
        opout(head, frame, note, ok=False)
        return "FAIL", note, d["dar"]
    ok = d["dar"] == 0
    note = "SetResponse DAR=%s(%s)" % (d["dar"], DAR.get(d["dar"], "?"))
    opout(head, frame, note, ok=ok)
    return ("PASS" if ok else "FAIL"), note, d["dar"]




def read_write_equal(ser, oad, chip=None, wait=3.0, tag=""):
    """探"这个 OAD 到底能不能写"的**标准手段**: 读该 OAD → 把应答数据域原样回写(等值写, 状态零变化)
    → (verdict, note, dar, data). 本函数自打印。data = 读回的数据域(bytes)或 b''。
    为什么等值: 不必先搞懂数据域语义就能证"写通路通不通", 且**不改变表上任何值**。
    ⚠ 读回为空(对象不存在/读被拒)→ 直接 FAIL, 没东西可回写。"""
    ud = read_oad_ud(ser, oad, chip=chip, wait=wait)
    if len(ud) < 8:
        print("== [等值写探针] %s: 读回空(ud=%s) → 无法回写" % (oad, ud.hex() if ud else ""))
        return "FAIL", "读回空, 无数据域可回写", None, b""
    data = bytes(ud[8:])
    v, note, dar = write_oad_ud(ser, oad, data, chip=chip, wait=wait,
                                tag="[等值写探针 %s]" % (tag or oad))
    print("   读回数据域 %s(%dB) 原样回写" % (data.hex(" "), len(data)))
    return v, note, dar, data





# 强类型枚举在 DWARF 里印成**枚举名**, 数字一个都不给(实测: `normal=TRUE`)。固件的
# `enum {FALSE = 85, TRUE = 170}` 只有这两个名字当值用过, 所以这里就只认这两个。
# ⚠ 别的枚举名(如 `ID_ImmedFrez`)照样读不懂 → None; 要判它们的判据请**直接断言名字**,
#   别往这张表里堆 —— 堆下去它就成了枚举字典的第二份, 与源码里的那份迟早对不上。
_ENUM_NUM = {"TRUE": 170, "FALSE": 85}




# ============================ 白盒观察簇已搬到 meterlib/watch.py ============================
# 判据: "只往表发只读帧、拿回内存字节"这一簇不再与语义动词同住 —— 它是一条**独立的观察通路**
#   (AA80 直读管理芯 RAM, CPU 全程不停), 与 SWD 直读、gdb 断点并列。一条通道一个文件。
#
# ⚠ 老写法里说"它不依赖本文件其余部分, 所以合在这里不成环" —— 那句是**错的**: `read_mem_aa80`
#   要 `send_frame`, `WatchBank._read` 要 `tx_recv`, 三处判定行要判定行的出口。同住一个文件时
#   看不出这一点, 一旦分家立刻成环。所以那两样**零协议**的薄壳已下沉到 common/ ——
#   `common.portsel.send_frame`(现成串口才发, 否则抛)与 `common.loglabel.opout`(判定行的出口)。
#   于是本文件对那一簇是**使用者**不是中转: 上面三十来处调用点写 `W.xxx(...)`, 脚本直接
#   `from meterlib import watch as W` —— `CB.watch_vars` / `CB.WatchBank` 这些名字**不再存在**。

def verbs(keyword=None):
    """【活查询】列当下语义动词积木(拼脚本用, 不写死清单): 返回首参为 `ser` 的函数
    (即"发操作给表、可在脚本 main 里一行调用一个"的积木) → [(name, sig, doc首行)].
    积木增删/改名/加参都不用改这里 —— 它现查函数表, 随库长大自动变多.
    查两处: 本模块(语义动作)与 `meterlib.watch`(AA80 只读观察)—— 两处都发帧给表, 都算积木.
    keyword: 在 名字+文档 里做子串过滤(可给 域/功能中文词), None=全列."""
    import inspect
    rows = {}
    for me in (sys.modules[__name__], watch):
        for n, f in inspect.getmembers(me, inspect.isfunction):
            if n.startswith("_"):
                continue
            try:
                params = list(inspect.signature(f).parameters.values())
            except (ValueError, TypeError):
                continue
            if not params or params[0].name != "ser":   # 语义动词 = 首参 ser(发给表的操作)
                continue
            doc = (f.__doc__ or "").strip().splitlines()[0] if (f.__doc__ or "").strip() else ""
            row = (n, str(inspect.signature(f)), doc)
            if keyword is None or keyword.lower() in n.lower() or keyword in doc:
                rows.setdefault(n, row)      # 按名去重: 两个模块共用的名字(如 send_frame)只列一次
    return sorted(rows.values(), key=lambda r: r[0])




def cmd_verbs(keyword=None, as_json=False):
    """列语义动词积木(活查询) → 0. keyword 子串过滤."""
    rows = verbs(keyword)
    if as_json:
        _pjson([{"name": n, "sig": s, "doc": d} for n, s, d in rows])
        return 0
    if not rows:
        print("(无动词匹配%s) 用 verbs 无参列全部" % ((" " + keyword) if keyword else ""))
        return 0
    print("语义动词积木(首参 ser, 一行一个在脚本 main 拼; 活查询, 随库长大自动增): %d 个%s"
          % (len(rows), " 含[%s]" % keyword if keyword else ""))
    for n, s, d in rows:
        print("  %-32s %s\n        %s" % (n, s, d))
    return 0




# ============================ 控制台 UTF-8(仅命令行; import 时不碰 stdout) ============================
# 控制台 UTF-8 单点(原先本文件内联一份, 2026-09-10 收敛到 common/console.py;
# 别名保原调用点 `_ensure_utf8_stdout()` 一字不改)
from common.console import ensure_utf8_stdout


# ============================ 命令行 ============================
def _strip_flags(argv):
    fl = {"json": False, "dry": False, "actions": False, "raw": False,
          "repeat": 1, "wait": 3.0, "param": None, "chip": None}
    out = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--json":
            fl["json"] = True
        elif a == "--dry":
            fl["dry"] = True
        elif a == "--actions":
            fl["actions"] = True
        elif a == "--raw":
            fl["raw"] = True
        elif a == "--repeat":
            i += 1
            if i < len(argv):
                try:
                    fl["repeat"] = max(1, int(argv[i]))
                except ValueError:
                    pass
        elif a.startswith("--repeat="):
            try:
                fl["repeat"] = max(1, int(a.split("=", 1)[1]))
            except ValueError:
                pass
        elif a == "--wait":
            i += 1
            if i < len(argv):
                try:
                    fl["wait"] = float(argv[i])
                except ValueError:
                    pass
        elif a.startswith("--wait="):
            try:
                fl["wait"] = float(a.split("=", 1)[1])
            except ValueError:
                pass
        elif a == "--param":
            i += 1
            if i < len(argv):
                fl["param"] = argv[i]
        elif a.startswith("--param="):
            fl["param"] = a.split("=", 1)[1]
        elif a == "--chip":
            i += 1
            if i < len(argv):
                fl["chip"] = argv[i]
        elif a.startswith("--chip="):
            fl["chip"] = a.split("=", 1)[1]
        else:
            out.append(a)
        i += 1
    return out, fl




def _cli(argv):
    ensure_utf8_stdout()
    args, fl = _strip_flags(argv)
    if not args:
        print(__doc__)
        cmd_cases(False)
        return 0
    cmd = args[0]
    try:
        if cmd == "list":
            return cmd_list(args[1] if len(args) > 1 else None, fl["json"])
        if cmd == "search":
            return cmd_search(args[1] if len(args) > 1 else "", fl["json"])
        if cmd == "show":
            if len(args) < 2:
                print("show 需帧 id/别名"); return 2
            return cmd_show(args[1], fl["json"])
        if cmd == "dry":
            if len(args) < 2:
                print("dry 需帧 id/别名"); return 2
            return cmd_dry(args[1], fl["json"], param=fl["param"], chip=fl["chip"])
        if cmd == "send":
            if len(args) < 2:
                print("send 需帧 id/别名"); return 2
            res = send(args[1], wait=fl["wait"], _json=fl["json"], param=fl["param"],
                       chip=fl["chip"])
            if fl["json"]:
                _pjson(res)
            return verdict_exit(res.get("verdict"))   # 守住契约: FAIL 必须非 0
        if cmd == "smoke":
            return smoke(wait=fl["wait"], actions=fl["actions"], raw=fl["raw"],
                         repeat=fl["repeat"], _json=fl["json"])
        if cmd == "cases":
            return cmd_cases(fl["json"])
        if cmd == "verbs":
            return cmd_verbs(args[1] if len(args) > 1 else None, fl["json"])
        if cmd == "plan":
            return plan(args[1] if len(args) > 1 else None)
        if cmd == "runcase":
            if len(args) < 2:
                print("runcase 需用例 id; 可用: cases"); return 2
            return runcase(args[1], wait=fl["wait"], dry=fl["dry"], _json=fl["json"])
        print("未知命令 %r" % cmd)
        print(__doc__)
        return 2
    except KeyError as e:
        print("错误:", e)
        return 2




def main():
    try:
        return _cli(sys.argv[1:])
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 2



# ======================== 应用层惰性再导出 ========================
# 上面这些名字已经搬到 application/ 了。这里用 PEP 562 的模块级 __getattr__
# 兜住老调用点: `cmd_bank.xxx` 一字不用改, 用到才 import 对应模块。
# 反过来本模块绝不 import application, 所以不会成环。
