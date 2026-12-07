# -*- coding: utf-8 -*-
"""本机白盒调试配置。黑盒串口和蓝牙业务不读取这里。"""
import sys

MACHINE = "win11-c07751"
OS = "Windows 11 Pro 10.0.26200"
GDB = r"E:\programfile\gdb-multiarch\mingw64\bin\gdb-multiarch.exe"
GDB_SERVER = r"C:\Program Files\SEGGER\JLink_V818\JLinkGDBServerCL.exe"
JLINK = r"C:\Program Files\SEGGER\JLink_V818\JLink.exe"
ARM_TOOLCHAIN = r"E:\programfile\gcc-arm-none-eabi\bin"
JLINK_SN = 609788888
DEVICE = "Cortex-M0"
IFACE = "SWD"
SPEED = 1000
GDB_PORT = 2331
PROBE = None
DAP_UID = None
DAP_TARGET = "cortex_m"
DAP_VIDPID = (0x0D28, 0x0204)
MENGXI_ROOT = r"E:\My Work\MengXi"
MANAGE_CHIP_DIR = "EZ315-FM33A0610EV-APP"
METER_CHIP_DIR = "EZ315-8611"
HAS_JLINK = True

CONFIG = sys.modules[__name__]
