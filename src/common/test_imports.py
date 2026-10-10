# -*- coding: utf-8 -*-
"""测试脚本的**公共 import 表** —— `project/tests/_test_*.py` 的头部只写这一行:

    from common.test_imports import *

正文里的 `cmd_bank.xxx` / `watch.xxx` / `judge.xxx` / `CURRENT.xxx` / `breakpoint.xxx`
一字不用改 —— `import *` 把这些名字原样放进脚本自己的命名空间。

为什么要有这张表: 三十几个脚本的头部本来各写一份、内容几乎相同。库这侧一调整
(2026-09-30 把 cmd_bank 的应用层拆去仓根 `application/` 就是一次), 要么改三十几处,
要么保证旧名字全都在。表在这儿, 以后只改这一处。

⚠ 这张表是**应用层之上的再一层**, 住 `common/` 是**破例**: `common/__init__.py` 里写着
  "common 不 import meterlib / swdbg / project / machine 中的任何一个"。本文件把它们
  全拉进来了 —— 因为它的定位不是中立积木, 而是"测试台把台面上所有东西一次摆好"。
  真要守那条规矩, 该搬去 `project/tests/`(那边本来就认表认机器)。搬的话只需改下面
  这一行 import 路径 × 三十几处 —— 也就是这张表要消掉的那种改动。
"""
import datetime                      # 时标/等待窗的算术
import os                            # 路径/环境(套件驱动用)
import subprocess                    # 拉起子进程跑单个脚本(套件驱动用)
import sys                           # 少数脚本要改 stdout/退出码
import time                          # 等待与采样间隔
from functools import partial        # 回调绑定: 库动词要"带参数的可调用"的地方

from common import faultlog          # 失败就地记账(第 22 条): 铺满段卡住时先落一笔再停
from common import judge             # 观测种类 / 触发通道常量(黑盒标 SERIAL, 白盒标 DEBUG)
from common import runlog            # 日志点名(套件驱动用)
from common import trial             # 运行外壳: argv/日志/账本/串口/会话/收尾三连/退出码
from common.cli import guard_argv    # argv 守卫: 参数不合规当场退(套件驱动用)
from common.console import ensure_utf8_stdout, show_step, show_result  # 控制台输出
from common.meter_session import MeterSession
from common.portsel import send_frame  # 发帧原语 —— 前置自证那一帧要自己发(它不是判据的一步)
from meterlib import ble             # 蓝牙透传通道(与 portsel.RawCom 同形; 只有 7-x 用)
from meterlib import cmd_bank        # 帧目录 + 语义动词积木箱(每步自带打印/判 PASS·TBD·FAIL)
from meterlib import p698            # 协议活: 组帧 / 切 APDU / 校验(与 645 无关的那一半)
from meterlib import watch           # AA80 只读观察簇(串口白盒通路: 按名读管理芯 RAM)
from project import CURRENT          # 本工程画像: 表号/子类/等待窗/.out/喂狗点(库不认表, 只有脚本认)
from swdbg import breakpoint         # 断点级白盒(停核 + 注入 + 读函数内局部量); 没接探针 → None
from swdbg import gdbinit            # 整片 .out 地图: 开会话后解一次, 之后断点/注入点只查它
from swdbg.probe import Probe        # SWD 直读(读 FLASH 常量表; 不停核)

# ---- 应用层: application/ 下各个 py, 一个一个 import ----
import application.aa80_swd
import application.auto_off
import application.auto_report
import application.billfrez
import application.clear_event
import application.clear_meter
import application.clock_error
import application.clock_sync
import application.display_digit
import application.energy
import application.event_rows
import application.events
import application.frame_dispatch
import application.frez_common
import application.frez_day
import application.frez_hour
import application.frez_immed
import application.frez_minute
import application.frez_monthstep
import application.frez_obj
import application.frez_ping
import application.frez_year
import application.frez_yearstep
import application.keep
import application.keep_698
import application.lamp
import application.lcd
import application.lostpower
import application.plc_relay
import application.program
import application.rate
import application.relay
import application.rs485
import application.softver
import application.spi_link



































# 上面每一个名字都要在这里点名 —— 有 `__all__` 时 `import *` 只认它,
# 漏一个那个名字就不进脚本的命名空间, 而脚本正文照写不误(要到运行时才炸)。
__all__ = [
    "datetime", "os", "subprocess", "sys", "time", "partial",
    "faultlog", "judge", "runlog", "trial", "guard_argv", "ensure_utf8_stdout", "show_step", "show_result", "MeterSession", "send_frame",
    "ble", "cmd_bank", "p698", "watch",
    "CURRENT", "breakpoint", "gdbinit", "Probe",
    "application",]
