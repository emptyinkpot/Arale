# -*- coding: utf-8 -*-
"""本机调试环境：工具路径、探针、工作区与能力声明。串口参数由meterlib.transport管理。"""
from . import win11_c07751 as CURRENT      # 当前活动装机画像(唯一换机器点)

from common import machspec   # 中立层; 本包是它唯一的装配方
machspec.configure(CURRENT)
