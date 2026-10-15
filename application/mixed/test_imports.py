# -*- coding: utf-8 -*-
"""白盒测试脚本共用的导入表，导出当前库接口。"""
from application.meter import Meter
from meterlib.transport import exchange_bytes
import datetime                      # 时标/等待窗的算术
import os                            # 路径/环境(套件驱动用)
import subprocess                    # 拉起子进程跑单个脚本(套件驱动用)
import sys                           # 少数脚本要改 stdout/退出码
import time                          # 等待与采样间隔
from functools import partial        # 回调绑定: 库动词要"带参数的可调用"的地方

from common import faultlog          # 失败就地记账(第 22 条): 铺满段卡住时先落一笔再停
from common import judge             # 观测种类 / 触发通道常量(黑盒标 SERIAL, 白盒标 DEBUG)
from common import runlog            # 日志点名(套件驱动用)
from application.mixed import trial             # 运行外壳: argv/日志/账本/串口/会话/收尾三连/退出码
from common.cli import guard_argv    # argv 守卫: 参数不合规当场退(套件驱动用)
from common.console import ensure_utf8_stdout, show_step, show_result  # 控制台输出
  # 发帧原语 —— 前置自证那一帧要自己发(它不是判据的一步)
from meterlib import ble             # 蓝牙透传通道(与 transport.RawCom 同形; 只有 7-x 用)
from application.mixed import commands        # 帧目录 + 语义动词积木箱(每步自带打印/判 PASS·TBD·FAIL)
from meterlib import p698            # 协议活: 组帧 / 切 APDU / 校验(与 645 无关的那一半)
from meterlib import watch           # AA80 只读观察簇(串口白盒通路: 按名读管理芯 RAM)
from project import CURRENT          # 本工程画像: 表号/子类/等待窗/.out/喂狗点(库不认表, 只有脚本认)
from swdbg import breakpoint         # 断点级白盒(停核 + 注入 + 读函数内局部量); 没接探针 → None
from swdbg import gdbinit            # 整片 .out 地图: 开会话后解一次, 之后断点/注入点只查它
from swdbg.probe import Probe        # SWD 直读(读 FLASH 常量表; 不停核)

# 混测模块统一导入，供混测脚本的公开导入表使用。
import application.mixed.aa80_swd
import application.mixed.auto_off
import application.mixed.auto_report
import application.mixed.billfrez
import application.mixed.clear_event
import application.mixed.clear_meter
import application.mixed.clock_error
import application.mixed.clock_sync
import application.mixed.display_digit
import application.mixed.energy
import application.mixed.event_rows
import application.mixed.events
import application.mixed.frame_dispatch
import application.mixed.frez_common
import application.mixed.frez_day
import application.mixed.frez_hour
import application.mixed.frez_immed
import application.mixed.frez_minute
import application.mixed.frez_monthstep
import application.mixed.frez_obj
import application.mixed.frez_ping
import application.mixed.frez_year
import application.mixed.frez_yearstep
import application.mixed.keep
import application.mixed.keep_698
import application.mixed.lamp
import application.mixed.lcd
import application.mixed.lostpower
import application.mixed.plc_relay
import application.mixed.program
import application.mixed.rate
import application.mixed.relay
import application.mixed.rs485
import application.mixed.softver
import application.mixed.spi_link

# 上面每一个名字都要在这里点名 —— 有 `__all__` 时 `import *` 只认它,
# 漏一个那个名字就不进脚本的命名空间, 而脚本正文照写不误(要到运行时才炸)。
__all__ = [
    "datetime", "os", "subprocess", "sys", "time", "partial",
    "faultlog", "judge", "runlog", "trial", "guard_argv", "ensure_utf8_stdout", "show_step", "show_result", "Meter", "exchange_bytes",
    "ble", "commands", "p698", "watch",
    "CURRENT", "breakpoint", "gdbinit", "Probe",
    "application",]
