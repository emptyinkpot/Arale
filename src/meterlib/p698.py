# -*- coding: utf-8 -*-
"""DL/T 698.45通用链路、AXDR、APDU及安全适配；业务对象目录位于application。"""
from datetime import datetime
from decimal import Decimal, localcontext
import struct
import secrets
import threading
import json
import os
import subprocess
import sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from common import profile, loglabel

# 对象符号和工程量换算规则。通用组帧接受任意合法OAD/OMD。
EVENT_CODE_NAME = {0: '失压',
 1: '欠压',
 2: '过压',
 3: '断相',
 4: '失流',
 5: '过流',
 6: '断流',
 7: '功率反向',
 8: '过载',
 9: '正向有功需量超限',
 10: '反向有功需量超限',
 11: '象限无功需量超限',
 13: '全失压',
 14: '辅助电源掉电',
 15: '电压逆相序',
 16: '电流逆相序',
 17: '掉电',
 18: '编程',
 19: '电表清零',
 20: '需量清零',
 21: '事件清零',
 22: '校时',
 23: '时段表编程',
 24: '时区表编程',
 25: '周休日编程',
 26: '结算日编程',
 27: '开表盖',
 28: '开端钮盖',
 29: '电压不平衡',
 30: '电流不平衡',
 31: '拉闸',
 32: '合闸',
 33: '节假日编程',
 34: '有功组合编程',
 35: '无功组合编程',
 36: '费率表编程',
 37: '阶梯表编程',
 38: '密钥更新',
 39: '异常插卡',
 40: '购电记录',
 41: '退费记录',
 42: '磁干扰',
 43: '负荷开关误动作',
 44: '电源异常',
 45: '潮流负载不平衡',
 46: '时钟故障',
 47: '计量芯片故障',
 54: '软件升级',
 59: '功率因数超限',
 60: '广播校时',
 64: '零线电流异常',
 72: '端子座过热报警',
 90: '存储器异常',
 91: '时钟电池欠压',
 92: '停电抄表电池欠压',
 93: 'ESAM异常',
 101: '电能量跳变',
 102: '电表异常复位',
 103: '晶振异常',
 135: '绿电赋码'}  # 协议对象编码/换算规则
OAD_CLOCK = '40000200'  # 协议对象编码/换算规则
OAD_COMMUNICATION_ADDRESS = '40010200'  # DL/T 698.45：电能表通信地址，octet-string
OAD_RATE_COUNT = '400C0204'  # 协议对象编码/换算规则
OAD_DAY_PERIOD_COUNT = '400C0203'  # 协议对象编码/换算规则
OAD_TIME_SWITCH_DATE = '40090200'  # 协议对象编码/换算规则
OAD_CURRENT = '20010200'  # 协议对象编码/换算规则
OAD_PLC_PORTS = 'F2090200'  # 698载波/微功率无线接口：设备对象列表，只读
OAD_PLC_PORT = 'F2090201'  # 698载波/微功率无线接口：第1个端口，只读
OAD_PLC_NEGOTIATION = 'F20902FD'  # Q/ND 10902 41-2023 §4.1：当前通信口速率协商参数
OMD_PLC_CONFIGURE_PORT = 'F2098000'  # Q/ND 10902 41-2023 §4.1/表28：配置端口参数
OAD_BLE_MODULES = 'F20B0200'  # Q/ND 10902 41-2023 表28：蓝牙模块列表，只读
OAD_BLE_PORT = 'F20B0201'  # Q/ND 10902 41-2023 表28：蓝牙端口1
OAD_BLE_SLAVES = 'F20B0400'  # Q/ND 10902 41-2023 表28：从设备列表
OAD_BLE_CONNECTIONS = 'F20B0500'  # Q/ND 10902 41-2023 表28：连接信息，只读
OAD_BLE_PARAMETERS = 'F20B0600'  # Q/ND 10902 41-2023 表28：工作参数
OAD_BLE_LOCKS = 'F20B0700'  # Q/ND 10902 41-2023 表28：锁具列表
OMD_BLE_RESET = 'F20B0100'  # Q/ND 10902 41-2023 表28：端口复位
OMD_BLE_ENABLE = 'F20B0300'  # Q/ND 10902 41-2023 表28：端口授权开启
OMD_BLE_CONFIGURE_PORT = 'F20B7F00'  # Q/ND 10902 41-2023 表28：配置端口；电表暂不支持
OMD_BLE_CALIBRATION = 'F20B8000'  # Q/ND 10902 41-2023 表28：误差检定
OMD_BLE_PASSWORD = 'F20B8100'  # Q/ND 10902 41-2023 表28：更新配对密码
BLE_PAIR_NUMERIC_COMPARISON = 0  # Q/ND 10902 41-2023：数值比较
BLE_PAIR_JUST_WORKS = 1  # Q/ND 10902 41-2023：电表采用Just Works
BLE_PAIR_PASSKEY_ENTRY = 2  # Q/ND 10902 41-2023：口令输入
BLE_PAIR_OUT_OF_BAND = 3  # Q/ND 10902 41-2023：带外配对
BLE_ENABLE_UNLIMITED = 255  # Q/ND 10902 41-2023：无限时长开启；0关闭
BLE_PULSE_SECOND = 0  # Q/ND 10902 41-2023：秒脉冲
BLE_PULSE_DEMAND = 1  # Q/ND 10902 41-2023：需量周期
BLE_PULSE_RATE_SWITCH = 2  # Q/ND 10902 41-2023：时段投切
BLE_PULSE_FORWARD_HARMONIC = 3  # Q/ND 10902 41-2023：正向谐波脉冲
BLE_PULSE_REVERSE_HARMONIC = 4  # Q/ND 10902 41-2023：反向谐波脉冲
BLE_PULSE_REACTIVE = 5  # Q/ND 10902 41-2023：无功脉冲
BLE_PULSE_ACTIVE = 6  # Q/ND 10902 41-2023：有功脉冲
BLE_PULSE_EXIT = 255  # Q/ND 10902 41-2023：退出检定模式
BLE_POWER_4_DBM = 0  # Q/ND 10902 41-2023：4dBm档
BLE_POWER_0_DBM = 1  # Q/ND 10902 41-2023：0dBm档
BLE_POWER_MINUS_4_DBM = 2  # Q/ND 10902 41-2023：-4dBm档
BLE_POWER_MINUS_8_DBM = 3  # Q/ND 10902 41-2023：-8dBm档
BLE_POWER_MINUS_20_DBM = 4  # Q/ND 10902 41-2023：-20dBm档
OAD_ENERGY_FORWARD_TOTAL_2 = '00100200'  # 协议对象编码/换算规则
OAD_ENERGY_FORWARD_TOTAL_4 = '00100400'  # 协议对象编码/换算规则
OAD_ENERGY_REVERSE_TOTAL_2 = '00200200'  # 协议对象编码/换算规则
OAD_ENERGY_REVERSE_TOTAL_4 = '00200400'  # 协议对象编码/换算规则
OAD_ENERGY_FORWARD_HARMONIC_TOTAL_2 = '02100200'  # 协议对象编码/换算规则
OAD_ENERGY_FORWARD_HARMONIC_TOTAL_4 = '02100400'  # 协议对象编码/换算规则
OAD_ENERGY_REVERSE_HARMONIC_TOTAL_2 = '02200200'  # 协议对象编码/换算规则
OAD_ENERGY_REVERSE_HARMONIC_TOTAL_4 = '02200400'  # 协议对象编码/换算规则
OMD_METER_CLEAR = '43000300'  # 协议对象编码/换算规则
OMD_EVENT_CLEAR_ALL = '43000500'  # 协议对象编码/换算规则
OMD_IMMEDIATE_FREEZE = '50000300'  # 协议对象编码/换算规则
OMD_RELAY_OFF = '80008100'  # 协议对象编码/换算规则
OMD_RELAY_ON = '80008200'  # 协议对象编码/换算规则
EVENT_CODE_OVER_CURRENT = 5  # 协议对象编码/换算规则
EVENT_CODE_OVERLOAD = 8  # 协议对象编码/换算规则
EVENT_CODE_POWER_LOSS = 17  # 协议对象编码/换算规则
EVENT_CODE_METER_CLEAR = 19  # 协议对象编码/换算规则
EVENT_CODE_EVENT_CLEAR = 21  # 协议对象编码/换算规则
EVENT_CODE_PROGRAMMING = 18  # 协议对象编码/换算规则
EVENT_CODE_METERING_CHIP_FAULT = 47  # 协议对象编码/换算规则
EVENT_CODE_CLOCK_ERROR = 46  # 协议对象编码/换算规则
EVENT_CODE_RELAY_OFF = 31  # 协议对象编码/换算规则
EVENT_CODE_RELAY_ON = 32  # 协议对象编码/换算规则
EVENT_CODE_RELAY_MALFUNCTION = 43  # 协议对象编码/换算规则
FREEZE_SUBCLASS_IMMEDIATE = 0  # 协议对象编码/换算规则
FREEZE_SUBCLASS_MINUTE = 2  # 协议对象编码/换算规则
FREEZE_SUBCLASS_HOUR = 3  # 协议对象编码/换算规则
FREEZE_SUBCLASS_DAY = 4  # 协议对象编码/换算规则
FREEZE_SUBCLASS_SETTLEMENT = 5  # 协议对象编码/换算规则
FREEZE_SUBCLASS_MONTH = 6  # 协议对象编码/换算规则
FREEZE_SUBCLASS_LADDER_SETTLEMENT = 17  # 协议对象编码/换算规则
DEMAND_STATISTICS_OIS = (1552, 1568, 1616, 1632, 1648, 1664)  # 协议对象编码/换算规则
MEASUREMENT_SCALER_OIS = frozenset({8192,
           8193,
           8196,
           8197,
           8198,
           8199,
           8200,
           8201,
           8202,
           8207,
           8208,
           8209,
           8210,
           8211,
           8218,
           8219,
           8220,
           8236,
           8237,
           8238,
           8241,
           8242,
           10252,
           16640,
           16641,
           16642,
           16649,
           16650})  # 协议对象编码/换算规则
FIXED_CONVERSION_RULES = (((16408, 16409), (2, 3), -4),
 ((16410, 16411), (2, 3), (-2, -4, None)),
 ((16414, 16415), (2, 3), -2),
 ((16432,), (2, 3), -1))  # 协议对象编码/换算规则

OI_ENERGY_FORWARD = 0x0010  # 电能量对象标识
OI_ENERGY_REVERSE = 0x0020  # 电能量对象标识
OI_ENERGY_QUADRANT_1 = 0x0050  # 电能量对象标识
OI_ENERGY_QUADRANT_2 = 0x0060  # 电能量对象标识
OI_ENERGY_QUADRANT_3 = 0x0070  # 电能量对象标识
OI_ENERGY_QUADRANT_4 = 0x0080  # 电能量对象标识
OI_ENERGY_FORWARD_FUNDAMENTAL = 0x0110  # 电能量对象标识
OI_ENERGY_REVERSE_FUNDAMENTAL = 0x0120  # 电能量对象标识
OI_ENERGY_FORWARD_HARMONIC = 0x0210  # 电能量对象标识
OI_ENERGY_REVERSE_HARMONIC = 0x0220  # 电能量对象标识
ATTR_ENERGY_2 = 2  # 2位小数属性
ATTR_ENERGY_4 = 4  # 4位小数属性
ATTR_ENERGY_REMAINDER = 6  # 尾数属性
ATTR_ENERGY_6 = 8  # 完整6位小数属性

# 1. 链路、服务、数据类型与单位。C_/D_/U_名称对应DLT698App.c的枚举。
# 帧解析始终校验HCS/FCS；不沿用固件调试版本跳过CRC的开关。
# 地址支持协议范围；本表Check_ComAddr另有限制：6字节地址、逻辑地址0。
FRAME_START = 0x68
FRAME_END = 0x16
CTRL_DIRECTION = 0x80
CTRL_PRM_ACD = 0x40
CTRL_SEGMENT = 0x20
CTRL_RESERVED = 0x10
CTRL_SCRAMBLED = 0x08
CTRL_FUNCTION_MASK = 0x07
CTRL_FUNCTIONS = (1, 3)
CTRL_REQUEST = 0x43
CTRL_RESPONSE = 0xC3
LENGTH_RESERVED = 0x8000
LENGTH_KILOBYTES = 0x4000
LENGTH_MASK = 0x3FFF
ADDRESS_SIZE_MASK = 0x0F
# DLT698Link.h/c中的名称。ADR_ERR和DIV_Singel为固件内部状态，不能编码为地址/分帧类型。
ADR_ABS, ADR_xAA, ADR_GRP, ADR_BRD, ADR_ERR = range(5)  # 绝对、通配、组、广播、错误地址类型
CLT_Terminal, CLT_Master = range(2)  # 终端客户、主站客户；CA仍是独立的地址字节
DIV_First, DIV_Final, DIV_Confirm, DIV_Middle, DIV_Singel = range(5)  # 首、末、确认、中间、单帧
DIV_FIRST, DIV_FINAL = DIV_First, DIV_Final  # 对外兼容名称：分帧首段、末段
DIV_CONFIRM, DIV_MIDDLE = DIV_Confirm, DIV_Middle  # 对外兼容名称：确认段、中间段
LEN_ApduFrame = 2048  # 固件APDU缓冲区上限，仅供查询；实际分帧由session协商
LEN_ApduAdd = 200  # 固件附加帧缓冲区容量
SEGMENT_NUMBER_MASK = 0x0FFF  # 分帧序号低12位
SEGMENT_RESERVED = 0x3000  # 分帧控制字保留位掩码
SCRAMBLE_OFFSET = 0x33  # 链路扰码偏移量

# APDU服务及服务子类型，来源Application/DLT698App.c:38-241。
C_LinkRequest = 0x01  # 链路请求服务
C_ConnectRequest = 0x02  # 应用连接请求
C_ReleaseRequest = 0x03  # 应用连接释放请求
C_GetRequest = 0x05  # 读请求
C_SetRequest = 0x06  # 写请求
C_ActionRequest = 0x07  # 动作请求
C_ReportResponse = 0x08  # 上报确认响应
C_ProxyRequest = 0x09  # 代理请求
C_SecurityRequest = 0x10  # 安全请求
C_LinkResponse = 0x81  # 链路响应
C_ConnectResponse = 0x82  # 应用连接响应
C_ReleaseResponse = 0x83  # 应用连接释放响应
C_ReleaseNotification = 0x84  # 释放通知
C_GetResponse = 0x85  # 读响应
C_SetResponse = 0x86  # 写响应
C_ActionResponse = 0x87  # 动作响应
C_ReportNotification = 0x88  # 上报通知
C_ProxyResponse = 0x89  # 代理响应
C_SecurityResponse = 0x90  # 安全响应
C_ErrorResponse = 0xEE  # 通用错误响应
C_GetRequestNormal = 0x01  # 读单对象
C_GetRequestNormalList = 0x02  # 读对象列表
C_GetRequestRecord = 0x03  # 读记录
C_GetRequestRecordList = 0x04  # 读记录列表
C_GetRequestNext = 0x05  # 读后续分帧
C_GetResponseNormal = 0x01  # 单对象读响应
C_GetResponseNormalList = 0x02  # 对象列表读响应
C_GetResponseRecord = 0x03  # 记录读响应
C_GetResponseRecordList = 0x04  # 记录列表读响应
C_GetResponseNext = 0x05  # 后续分帧响应
C_SetRequestNormal = 0x01  # 单对象写
C_SetRequestNormalList = 0x02  # 对象列表写
C_SetThenGetRequestNormalList = 0x03  # 写后读
C_SetResponseNormal = 0x01  # 单对象写响应
C_SetResponseNormalList = 0x02  # 对象列表写响应
C_SetThenGetResponseNormalList = 0x03  # 写后读响应
C_ActionRequestNormal = 0x01  # 单动作
C_ActionRequestNormalList = 0x02  # 动作列表
C_ActionThenGetRequestNormalList = 0x03  # 动作后读
C_ActionResponseNormal = 0x01  # 单动作响应
C_ActionResponseNormalList = 0x02  # 动作列表响应
C_ActionThenGetResponseNormalList = 0x03  # 动作后读响应
C_ReportNotificationList = 0x01  # 上报对象列表
C_ReportNotificationRecordList = 0x02  # 上报记录列表
C_ReportResponseList = 0x01  # 上报列表确认
C_ReportResponseRecordList = 0x02  # 上报记录确认
C_SecurityRequestClear = 0x00  # 明文安全请求
C_SecurityRequestCipher = 0x01  # 密文安全请求
C_SecurityResponseClear = 0x00  # 明文安全响应
C_SecurityResponseCipher = 0x01  # 密文安全响应
C_SecurityResponseAbnormal = 0x02  # 安全异常响应

# AXDR类型；内部存储标识在INTERNAL_STORAGE_TYPES中单列，来源Application/DLT698App.c:38-241。
D_NULL = 0x00  # 空数据
D_Array = 0x01  # 数组
D_Struct = 0x02  # 结构
D_Bool = 0x03  # 布尔
D_BitString = 0x04  # 位串
D_DoubleLong = 0x05  # 4字节有符号整数
D_DoubleLongUn = 0x06  # 4字节无符号整数
D_OctetString = 0x09  # 字节串
D_VisibleString = 0x0A  # 可见字符串
D_UTF8_string = 0x0C  # UTF-8字符串
D_Integer = 0x0F  # 1字节有符号整数
D_Long = 0x10  # 2字节有符号整数
D_Unsigned = 0x11  # 1字节无符号整数
D_LongUnsigned = 0x12  # 2字节无符号整数
D_Long64 = 0x14  # 8字节有符号整数
D_Long64Un = 0x15  # 8字节无符号整数
D_Enum = 0x16  # 枚举
D_Float32 = 0x17  # 4字节浮点
D_Float64 = 0x18  # 8字节浮点
D_DateTime = 0x19  # 完整日期时间
D_Date = 0x1A  # 日期
D_Time = 0x1B  # 时间
D_DateTimeS = 0x1C  # 7字节日期时间
D_DoubleLong24 = 0x25  # 固件内部3字节有符号整数标识
D_DoubleLongUn24 = 0x26  # 固件内部3字节无符号整数标识
D_DateTime5 = 0x27  # 固件内部5字节时间标识
D_OI = 0x50  # 对象标识
D_OAD = 0x51  # 属性标识
D_ROAD = 0x52  # 记录属性标识
D_OMD = 0x53  # 方法标识
D_TI = 0x54  # 时间间隔
D_TSA = 0x55  # 终端地址
D_MAC = 0x56  # MAC
D_RN = 0x57  # 随机数
D_Region = 0x58  # 区域
D_Scaler_Unit = 0x59  # 量程和单位
D_RSD = 0x5A  # 选择范围描述
D_CSD = 0x5B  # 选择列描述
D_MS = 0x5C  # 时间标签
D_SID = 0x5D  # 安全标识
D_SID_MAC = 0x5E  # 带MAC的安全标识
D_COMDCB = 0x5F  # 通信参数
D_RCSD = 0x60  # 记录选择列描述
D_OAMD = 0xC8  # 固件内部OAD/OMD联合标识

# COMDCB的线上枚举；与UART驱动内部的波特率索引无关。
COMDCB_BAUD_300 = 0  # 300bps
COMDCB_BAUD_600 = 1  # 600bps
COMDCB_BAUD_1200 = 2  # 1200bps
COMDCB_BAUD_2400 = 3  # 2400bps
COMDCB_BAUD_4800 = 4  # 4800bps
COMDCB_BAUD_7200 = 5  # 7200bps
COMDCB_BAUD_9600 = 6  # 9600bps
COMDCB_BAUD_19200 = 7  # 19200bps
COMDCB_BAUD_38400 = 8  # 38400bps
COMDCB_BAUD_57600 = 9  # 57600bps
COMDCB_BAUD_115200 = 10  # 115200bps
COMDCB_BAUD_230400 = 11  # 230400bps
COMDCB_BAUD_460800 = 12  # 460800bps
COMDCB_BAUD_ADAPTIVE = 255  # 自适应；没有固定的本地串口速率
COMDCB_BAUD_RATES = dict(enumerate((300, 600, 1200, 2400, 4800, 7200, 9600,
                                  19200, 38400, 57600, 115200, 230400, 460800)))  # 枚举→bps
COMDCB_PARITY_NONE = 0  # 无校验
COMDCB_PARITY_ODD = 1  # 奇校验
COMDCB_PARITY_EVEN = 2  # 偶校验
COMDCB_DATA_BITS_5 = 5  # 5数据位
COMDCB_DATA_BITS_6 = 6  # 6数据位
COMDCB_DATA_BITS_7 = 7  # 7数据位
COMDCB_DATA_BITS_8 = 8  # 8数据位
COMDCB_STOP_BITS_1 = 1  # 1停止位
COMDCB_STOP_BITS_2 = 2  # 2停止位
COMDCB_FLOW_NONE = 0  # 无流控
COMDCB_FLOW_HARDWARE = 1  # 硬件流控
COMDCB_FLOW_SOFTWARE = 2  # 软件流控

# 单位枚举，来源Application/DLT698App.c:38-241。
# U_*只描述Scaler_Unit中的单位编号，例如U_kWh是电能、U_V是电压、U_A是电流；
# 它们不参与AXDR类型解析，工程值换算时由元数据单独使用。
U_a = 0x01
U_mo = 0x02
U_wk = 0x03
U_d = 0x04
U_h = 0x05
U_min = 0x06
U_s = 0x07
U_degA = 0x08
U_degC = 0x09
U_Yuan = 0x0A
U_meter = 0x0B
U_meterPs = 0x0C
U_m3 = 0x0D
U_m3_T = 0x0E
U_m3Ph = 0x0F
U_m3Ph_T = 0x10
U_m3Pd = 0x11
U_m3Pd_T = 0x12
U_L = 0x13
U_kg = 0x14
U_N = 0x15
U_Nm = 0x16
U_P = 0x17
U_bar = 0x18
U_J = 0x19
U_JPh = 0x1A
U_W = 0x1B
U_kW = 0x1C
U_VA = 0x1D
U_kVA = 0x1E
U_var = 0x1F
U_kvar = 0x20
U_kWh = 0x21
U_kVAh = 0x22
U_kvarh = 0x23
U_A = 0x24
U_C = 0x25
U_V = 0x26
U_VPm = 0x27
U_F = 0x28
U_ohm = 0x29
U_ohmPm = 0x2A
U_Wb = 0x2B
U_T = 0x2C
U_APm = 0x2D
U_H = 0x2E
U_Hz = 0x2F
U_1PWh = 0x30
U_1Pvarh = 0x31
U_1PVAh = 0x32
U_Percent = 0x33
U_Byte = 0x34
U_dBm = 0x35
U_Price = 0x36
U_Ah = 0x37
U_ms = 0x38
U_dBuV = 0x39
U_Other = 0xFE
U_None = 0xFF

# 协议已有支持的紧凑服务及扩展：本固件枚举未列出这些服务。
# 这些编号供通用698报文解码器识别，当前蒙西固件目录没有据此声明业务支持。
C_GetRequestMD5 = 6
C_GetResponseMD5 = 6
C_ReportResponseTransparent = 3
C_ReportNotificationTransparent = 3
C_ErrorRequest = 0x6E
C_CompactGetRequest = 0x45
C_CompactSetRequest = 0x46
C_CompactProxyRequest = 0x49
C_CompactGetResponse = 0xC5
C_CompactSetResponse = 0xC6
C_CompactProxyResponse = 0xC9
D_CompactArray = 0x61

SERVICE_NAMES = {
    C_LinkResponse: 'LinkResponse', C_ConnectResponse: 'ConnectResponse',
    C_ReleaseResponse: 'ReleaseResponse', C_ReleaseNotification: 'ReleaseNotification',
    C_GetResponse: 'GetResponse', C_SetResponse: 'SetResponse',
    C_ActionResponse: 'ActionResponse', C_ReportNotification: 'ReportNotification',
    C_ProxyResponse: 'ProxyResponse', C_SecurityResponse: 'SecurityResponse',
    C_CompactGetResponse: 'CompactGetResponse', C_CompactSetResponse: 'CompactSetResponse',
    C_CompactProxyResponse: 'CompactProxyResponse', C_ErrorResponse: 'ErrorResponse',
}
INTERNAL_STORAGE_TYPES = {
    D_DoubleLong24: {'wire_tags': (D_DoubleLong,), 'storage_bytes': 3, 'source': 'Spread_Long24Data'},
    D_DoubleLongUn24: {'wire_tags': (D_DoubleLongUn,), 'storage_bytes': 3, 'source': 'Spread_Long24Data'},
    D_DateTime5: {'wire_tags': (D_DateTimeS,), 'storage_bytes': 5, 'source': 'Spread_DateTime'},
    D_OAMD: {'wire_tags': (D_OAD, D_OMD), 'storage_bytes': 4, 'source': 'Spread_NormalData'},
}
DATA_TYPES = {
    'D_NULL': D_NULL,
    'D_Array': D_Array,
    'D_Struct': D_Struct,
    'D_Bool': D_Bool,
    'D_BitString': D_BitString,
    'D_DoubleLong': D_DoubleLong,
    'D_DoubleLongUn': D_DoubleLongUn,
    'D_OctetString': D_OctetString,
    'D_VisibleString': D_VisibleString,
    'D_UTF8_string': D_UTF8_string,
    'D_Integer': D_Integer,
    'D_Long': D_Long,
    'D_Unsigned': D_Unsigned,
    'D_LongUnsigned': D_LongUnsigned,
    'D_Long64': D_Long64,
    'D_Long64Un': D_Long64Un,
    'D_Enum': D_Enum,
    'D_Float32': D_Float32,
    'D_Float64': D_Float64,
    'D_DateTime': D_DateTime,
    'D_Date': D_Date,
    'D_Time': D_Time,
    'D_DateTimeS': D_DateTimeS,
    'D_OI': D_OI,
    'D_OAD': D_OAD,
    'D_ROAD': D_ROAD,
    'D_OMD': D_OMD,
    'D_TI': D_TI,
    'D_TSA': D_TSA,
    'D_MAC': D_MAC,
    'D_RN': D_RN,
    'D_Region': D_Region,
    'D_Scaler_Unit': D_Scaler_Unit,
    'D_RSD': D_RSD,
    'D_CSD': D_CSD,
    'D_MS': D_MS,
    'D_SID': D_SID,
    'D_SID_MAC': D_SID_MAC,
    'D_COMDCB': D_COMDCB,
    'D_RCSD': D_RCSD,
    'D_CompactArray': D_CompactArray,
}
UNITS = {
    U_a: 'a',
    U_mo: 'mo',
    U_wk: 'wk',
    U_d: 'd',
    U_h: 'h',
    U_min: 'min',
    U_s: 's',
    U_degA: 'degA',
    U_degC: 'degC',
    U_Yuan: 'Yuan',
    U_meter: 'meter',
    U_meterPs: 'meterPs',
    U_m3: 'm3',
    U_m3_T: 'm3_T',
    U_m3Ph: 'm3Ph',
    U_m3Ph_T: 'm3Ph_T',
    U_m3Pd: 'm3Pd',
    U_m3Pd_T: 'm3Pd_T',
    U_L: 'L',
    U_kg: 'kg',
    U_N: 'N',
    U_Nm: 'Nm',
    U_P: 'P',
    U_bar: 'bar',
    U_J: 'J',
    U_JPh: 'JPh',
    U_W: 'W',
    U_kW: 'kW',
    U_VA: 'VA',
    U_kVA: 'kVA',
    U_var: 'var',
    U_kvar: 'kvar',
    U_kWh: 'kWh',
    U_kVAh: 'kVAh',
    U_kvarh: 'kvarh',
    U_A: 'A',
    U_C: 'C',
    U_V: 'V',
    U_VPm: 'VPm',
    U_F: 'F',
    U_ohm: 'ohm',
    U_ohmPm: 'ohmPm',
    U_Wb: 'Wb',
    U_T: 'T',
    U_APm: 'APm',
    U_H: 'H',
    U_Hz: 'Hz',
    U_1PWh: '1PWh',
    U_1Pvarh: '1Pvarh',
    U_1PVAh: '1PVAh',
    U_Percent: 'Percent',
    U_Byte: 'Byte',
    U_dBm: 'dBm',
    U_Price: 'Price',
    U_Ah: 'Ah',
    U_ms: 'ms',
    U_dBuV: 'dBuV',
    U_Other: 'Other',
    U_None: 'None',
}

DAR = dict(enumerate(('成功', '硬件失效', '暂时失效', '拒绝读写', '对象未定义', '对象接口类不符合',
       '对象不存在', '类型不匹配', '越界', '数据块不可用', '分帧传输已取消', '不处于分帧传输状态',
       '块写取消', '不存在块写状态', '数据块序号无效', '密码错或未授权', '通信速率不能更改',
       '年时区数超', '日时段数超', '费率数超', '安全认证不匹配', '重复充值', 'ESAM验证失败',
       '安全认证失败', '客户编号不匹配', '充值次数错误', '购电超囤积', '地址异常', '对称解密错误',
       '非对称解密错误', '签名错误', '电能表挂起', '时间标签无效', '请求超时', 'ESAM的P1P2不正确',
       'ESAM的LC错误', '比对失败')))
DAR.update({252:'不应答', 253:'错误APDU', 254:'服务不支持', 255:'其它错误'})

_INTS = {
    D_DoubleLong: (4, True), D_DoubleLongUn: (4, False),
    D_Integer: (1, True), D_Long: (2, True),
    D_Unsigned: (1, False), D_LongUnsigned: (2, False),
    D_Long64: (8, True), D_Long64Un: (8, False),
    D_Enum: (1, False), D_OI: (2, False), D_OAD: (4, False), D_OMD: (4, False),
}

_PROXY_OPERATIONS = ('proxy_read', 'proxy_record', 'proxy_write', 'proxy_write_then_read',
                     'proxy_action', 'proxy_action_then_read', 'proxy_transparent', 'proxy_internal')

# 4. 异常与定义查询。
class ProtocolError(ValueError):
    """已收字节的帧、APDU 或数据元素不符合协议。"""

class ReadError(ValueError):
    """设备明确拒读；dar 保留设备返回码。"""
    def __init__(self, message, dar=None):
        super().__init__(message)
        self.dar = dar

class CommunicationError(TimeoutError):
    """截止时间内没有匹配的合法应答。"""


class SecurityError(ProtocolError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status

def energy_oad(oi, attribute=4, slot=1):
    """由OI、属性号和索引组合OAD；不限制型号对象目录。"""
    return compose_oad(oi, attribute, slot)


def compose_oad(oi, attribute, index=0):
    for value, limit in ((oi, 0xFFFF), (attribute, 0xFF), (index, 0xFF)):
        if type(value) is not int or not 0 <= value <= limit:
            raise ValueError('OI、属性/方法、索引应为范围内整数')
    return f'{oi:04X}{attribute:02X}{index:02X}'


def make_comdcb(baud, parity, data_bits, stop_bits, flow_control):
    """由标准枚举生成5字节COMDCB；不附加Data类型标签，不限制具体表的速率上限。"""
    fields = ((baud, (*COMDCB_BAUD_RATES, COMDCB_BAUD_ADAPTIVE), '波特率'),
              (parity, (COMDCB_PARITY_NONE, COMDCB_PARITY_ODD, COMDCB_PARITY_EVEN), '校验位'),
              (data_bits, (5, 6, 7, 8), '数据位'), (stop_bits, (1, 2), '停止位'),
              (flow_control, (COMDCB_FLOW_NONE, COMDCB_FLOW_HARDWARE, COMDCB_FLOW_SOFTWARE), '流控'))
    for value, allowed, name in fields:
        if type(value) is not int or value not in allowed:
            raise ProtocolError(f'COMDCB{name}应使用标准枚举，收到{value!r}')
    return bytes((baud, parity, data_bits, stop_bits, flow_control))


def default_address():
    """每次组帧时取当前环境地址，环境切换即时生效。"""
    af = profile.get('MANAGE_AF')
    tail = profile.get('SERVER_TAIL')
    return bytes([af]) + tail if af is not None and tail is not None else None


def __getattr__(name):
    if name == 'ADDR_698':
        return default_address()
    raise AttributeError(name)


# 5. 链路帧与字节流。
def crc_x25(data):
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return (crc ^ 0xFFFF) & 0xFFFF

def _address_end(address):
    if not address:
        raise ProtocolError('缺少服务器地址')
    # 地址特征低四位为地址字节数减一，随后为客户地址。
    size = (address[0] & ADDRESS_SIZE_MASK) + 3
    if len(address) != size:
        raise ProtocolError(f'地址特征与地址长度不符: {len(address)} / {size}')
    return size


def encode_address(server, logic=0, client=0xA1, address_type=ADR_ABS):
    if address_type == ADR_BRD:
        server = b'\xAA'
    if isinstance(server, str):
        text = server.upper()
        allowed = '0123456789A' if address_type == ADR_xAA else '0123456789'
        if not text or any(char not in allowed for char in text):
            raise ProtocolError('服务器地址应为BCD数字，通配地址允许A')
        server = bytes.fromhex(text + ('F' if len(text) % 2 else ''))[::-1]  # 字符串传显示地址，字节参数传线上的地址。
    else:
        server = bytes(server)
    if not 0 <= logic <= 255 or not 0 <= client <= 255 or address_type not in (ADR_ABS, ADR_xAA, ADR_GRP, ADR_BRD):
        raise ProtocolError('逻辑地址、客户地址或地址类型无效')
    extended = bytes([logic]) if logic >= 2 else b''
    size = len(extended) + len(server)
    if not 1 <= size <= 16:
        raise ProtocolError('服务器地址长度应为1～16字节，包含扩展逻辑地址')
    feature = address_type << 6 | (0x20 if extended else logic << 4) | size - 1
    return bytes([feature]) + extended + server + bytes([client])


def decode_address(address):
    address = bytes(address)
    _address_end(address)
    feature = address[0]
    extended = bool(feature & 0x20)
    if extended and (feature & 0x10 or len(address) < 4 or address[1] < 2):
        raise ProtocolError('扩展逻辑地址或保留位无效')
    return dict(server=address[2:-1] if extended else address[1:-1],
                logic=address[1] if extended else (feature >> 4) & 1,
                client=address[-1], address_type=feature >> 6)


def address_matches(request, response):
    expected, actual = decode_address(request), decode_address(response)
    if expected['logic'] != actual['logic'] or expected['client'] not in (0, actual['client']):
        return False
    if expected['address_type'] == ADR_BRD:
        return True
    if len(expected['server']) != len(actual['server']):
        return False
    if expected['address_type'] == ADR_xAA:
        return all(want == 10 or want == got for left, right in zip(expected['server'], actual['server'])
                   for want, got in ((left >> 4, right >> 4), (left & 15, right & 15)))
    return expected['server'] == actual['server']

def frame_length(word):
    if word & LENGTH_RESERVED:
        raise ProtocolError('长度域保留位置位')
    return (word & LENGTH_MASK) * (1000 if word & LENGTH_KILOBYTES else 1)


def encode_frame(apdu, address=None, ctrl=CTRL_REQUEST, length_unit=None):
    if not 0 <= ctrl <= 255 or ctrl & CTRL_RESERVED or ctrl & CTRL_FUNCTION_MASK not in CTRL_FUNCTIONS:
        raise ProtocolError('698控制域含保留位或无效功能码')
    address = bytes(address if address is not None else default_address() or b'')
    decode_address(address)
    apdu = bytes((b + SCRAMBLE_OFFSET) & 255 for b in apdu) if ctrl & CTRL_SCRAMBLED else bytes(apdu)
    length = len(address) + len(apdu) + 7
    unit = (1000 if length > LENGTH_MASK else 1) if length_unit is None else length_unit
    if unit not in (1, 1000) or length % unit or length // unit > LENGTH_MASK:
        raise ProtocolError('帧长度无法按选定单位表示；使用链路分帧传输')
    word = length // unit | (LENGTH_KILOBYTES if unit == 1000 else 0)
    header = word.to_bytes(2, 'little') + bytes([ctrl]) + address
    body = header + crc_x25(header).to_bytes(2, 'little') + bytes(apdu)
    return loglabel.Frame(bytes([FRAME_START]) + body + crc_x25(body).to_bytes(2, 'little') + bytes([FRAME_END]), loglabel.PROTO_698)

def decode_frame(frame):
    frame = bytes(frame)
    if len(frame) < 12 or frame[0] != FRAME_START or frame[-1] != FRAME_END:
        raise ProtocolError('698 帧头、帧尾或最小长度错误')
    word = int.from_bytes(frame[1:3], 'little')
    if frame_length(word) + 2 != len(frame):
        raise ProtocolError('698 长度域与实际长度不符')
    if frame[3] & CTRL_RESERVED or frame[3] & CTRL_FUNCTION_MASK not in CTRL_FUNCTIONS:
        raise ProtocolError('698控制域含保留位或无效功能码')
    end = 4 + (frame[4] & ADDRESS_SIZE_MASK) + 3
    if end + 5 > len(frame):
        raise ProtocolError('698 地址或校验域截断')
    if crc_x25(frame[1:end]) != int.from_bytes(frame[end:end+2], 'little'):
        raise ProtocolError('698 HCS 错误')
    if crc_x25(frame[1:-3]) != int.from_bytes(frame[-3:-1], 'little'):
        raise ProtocolError('698 FCS 错误')
    apdu = frame[end+2:-3]
    if frame[3] & CTRL_SCRAMBLED:
        apdu = bytes((b - SCRAMBLE_OFFSET) & 255 for b in apdu)
    result = {'ctrl': frame[3], 'address': frame[4:end], 'apdu': apdu, 'raw': frame}
    decode_address(result['address'])
    if frame[3] & CTRL_SEGMENT:
        block = int.from_bytes(_take(apdu, 0, 2), 'little')
        if block & SEGMENT_RESERVED:
            raise ProtocolError('链路分帧格式保留位置位')
        result.update(segment=(block >> 14, block & SEGMENT_NUMBER_MASK), apdu=apdu[2:])
    return result

def encode_segment(payload, address, mode, number, ctrl=CTRL_RESPONSE):
    if mode not in (DIV_First, DIV_Final, DIV_Confirm, DIV_Middle) or not 0 <= number <= SEGMENT_NUMBER_MASK:
        raise ProtocolError('链路分帧类型或序号无效')
    return encode_frame(((mode << 14) | number).to_bytes(2, 'little') + bytes(payload), address, ctrl | CTRL_SEGMENT)

def extract_frame(buffer, errors=None):
    """从 bytearray 提取一帧；保留未完整到达的帧，跳过噪声和损坏帧。"""
    incomplete = None
    for start, byte in enumerate(buffer):
        if byte != FRAME_START:
            continue
        if start + 3 > len(buffer):
            incomplete = start if incomplete is None else incomplete
            continue
        word = int.from_bytes(buffer[start+1:start+3], 'little')
        if word & LENGTH_RESERVED or frame_length(word) < 10:
            continue
        end = start + frame_length(word) + 2
        if end > len(buffer):
            incomplete = start if incomplete is None else incomplete
            continue
        try:
            decode_frame(buffer[start:end])
        except ProtocolError as exc:
            if errors is not None:
                errors.append(exc)
            continue
        frame = bytes(buffer[start:end])
        del buffer[:end]
        return frame
    if incomplete is None:
        buffer.clear()
    elif incomplete:
        del buffer[:incomplete]
    return None

def _take(data, offset, size):
    if offset < 0 or size < 0 or offset + size > len(data):
        error = ProtocolError(f'数据截断: 位置{offset}，需要{size}字节')
        error.offset, error.required_size = offset, size
        error.available_size = max(0, len(data) - offset)
        raise error
    return bytes(data[offset:offset+size])

def _length(value):
    if value < 0:
        raise ProtocolError('长度不能为负数')
    if value < 128:
        return bytes([value])
    raw = value.to_bytes((value.bit_length()+7)//8, 'big')
    return bytes([0x80 | len(raw)]) + raw

def _read_length(data, offset):
    first = _take(data, offset, 1)[0]
    if first < 128:
        return first, offset + 1
    width = first & 127
    if not 1 <= width <= 4:
        raise ProtocolError('AXDR 长度编码错误')
    raw = _take(data, offset+1, width)
    value = int.from_bytes(raw, 'big')
    if value < 128 or raw[0] == 0:
        raise ProtocolError('AXDR 长度编码不规范')
    return value, offset+1+width


# 6. AXDR基本类型、复合类型。
def encode_data(type_tag, value):
    """数组/结构的 value 为 [(类型, 值), ...]；保留类型，不推测量纲。"""
    lead = bytes([type_tag])
    if type_tag == D_NULL:
        if value is not None:
            raise ProtocolError('NULL 的值应为 None')
        body = b''
    elif type_tag in (D_Array, D_Struct):
        body = _length(len(value)) + b''.join(encode_data(*item) for item in value)
    elif type_tag in _INTS:
        size, signed = _INTS[type_tag]
        number = int(value, 16) if isinstance(value,str) and type_tag in (D_OI,D_OAD,D_OMD) else int(value)
        if not isinstance(value,str) and number != value:
            raise ProtocolError('整数类型无法无损编码小数')
        try:
            body = number.to_bytes(size,'big',signed=signed)
        except OverflowError as exc:
            raise ProtocolError(f'数值超出类型0x{type_tag:02X}范围') from exc
    elif type_tag == D_Bool:
        if value not in (True, False):
            raise ProtocolError('boolean 值无效')
        body = bytes([int(value)])
    elif type_tag == D_BitString:
        bits, raw = value
        raw = bytes(raw)
        if len(raw) != (bits+7)//8:
            raise ProtocolError('bit-string 位数与字节数不符')
        body = _length(bits) + raw
    elif type_tag in (D_OctetString, D_VisibleString, D_UTF8_string, D_TSA, D_MAC, D_RN):
        raw = value.encode('ascii' if type_tag == D_VisibleString else 'utf-8') if isinstance(value,str) else bytes(value)
        body = _length(len(raw)) + raw
    elif type_tag == D_DateTimeS:
        if isinstance(value,str):
            dt = datetime.strptime(value, '%Y-%m-%d %H:%M:%S')
            body = dt.year.to_bytes(2,'big') + bytes([dt.month,dt.day,dt.hour,dt.minute,dt.second])
        else:
            body = bytes(value)
        if len(body) != 7:
            raise ProtocolError('date_time_s 必须为7字节')
    elif type_tag == D_Scaler_Unit:
        scale, unit = value
        body = int(scale).to_bytes(1,'big',signed=True) + bytes([unit])
    elif type_tag == D_TI:
        unit, interval = value
        body = bytes([unit]) + int(interval).to_bytes(2,'big')
    elif type_tag in (D_Float32,D_Float64):
        body = struct.pack('>f' if type_tag == D_Float32 else '>d', value)
    elif type_tag in (D_DateTime,D_Date,D_Time):
        body = bytes(value)
        if len(body) != {D_DateTime:10,D_Date:5,D_Time:3}[type_tag]:
            raise ProtocolError('日期/时间长度错误')
    elif type_tag in (D_ROAD, D_Region, D_RSD, D_CSD, D_MS, D_SID, D_SID_MAC, D_COMDCB, D_RCSD, D_CompactArray):
        body = _encode_complex(type_tag, value)
    else:
        raise ProtocolError(f'698未定义数据类型0x{type_tag:02X}')
    return lead + body

def decode_data(data, offset=0):
    """解码一个Data；异常保留最内层元素位置、类型及实际输入字节。"""
    try:
        return _decode_data(data, offset)
    except (ProtocolError, UnicodeDecodeError) as exc:
        error = exc if isinstance(exc, ProtocolError) else ProtocolError(f'字符串编码错误: {exc}')
        if not hasattr(error, 'data_offset'):
            error.data_offset = offset
            error.type_tag = data[offset] if 0 <= offset < len(data) else None
            error.input_bytes = bytes(data)
        if error is exc:
            raise
        raise error from exc


def _decode_data(data, offset=0):
    tag = _take(data, offset, 1)[0]
    cursor = offset + 1
    if tag in (D_Array,D_Struct):
        count, cursor = _read_length(data,cursor)
        if count > len(data)-cursor:
            raise ProtocolError('数组元素数超过剩余字节数')
        value = []
        for _ in range(count):
            item,cursor = decode_data(data,cursor)
            value.append(item)
    elif tag in (D_BitString,D_OctetString,D_VisibleString,D_UTF8_string,D_TSA,D_MAC,D_RN):
        count,cursor = _read_length(data,cursor)
        size = (count+7)//8 if tag == D_BitString else count
        raw = _take(data,cursor,size)
        cursor += size
        value = (count,raw) if tag == D_BitString else raw.decode('ascii' if tag == D_VisibleString else 'utf-8') if tag in (D_VisibleString,D_UTF8_string) else raw
    elif tag in _INTS:
        size,signed = _INTS[tag]
        value = int.from_bytes(_take(data,cursor,size),'big',signed=signed)
        cursor += size
    elif tag in (D_ROAD, D_Region, D_RSD, D_CSD, D_MS, D_SID, D_SID_MAC, D_COMDCB, D_RCSD, D_CompactArray):
        reader = _Reader(data, cursor)
        value = _decode_complex(tag, reader)
        cursor = reader.pos
    else:
        size = {D_NULL:0,D_Bool:1,D_Float32:4,D_Float64:8,D_DateTime:10,D_Date:5,D_Time:3,D_DateTimeS:7,D_TI:3,D_Scaler_Unit:2}.get(tag)
        if size is None:
            raise ProtocolError(f'698未定义数据类型0x{tag:02X}，位置{offset}')
        raw = _take(data,cursor,size)
        cursor += size
        if tag == D_NULL:
            value = None
        elif tag == D_Bool:
            if raw[0] > 1:
                raise ProtocolError('boolean 编码错误')
            value = bool(raw[0])
        elif tag == D_DateTimeS:
            try:
                value = datetime(int.from_bytes(raw[:2],'big'),*raw[2:]).strftime('%Y-%m-%d %H:%M:%S')
            except ValueError:
                value = tuple(raw) # 未配置时间含00/FF，原样保存，禁止当作有效表钟。
        elif tag == D_Scaler_Unit:
            value = (int.from_bytes(raw[:1],'big',signed=True),raw[1])
        elif tag == D_TI:
            value = (raw[0],int.from_bytes(raw[1:],'big'))
        elif tag in (D_Float32,D_Float64):
            value = struct.unpack('>f' if tag == D_Float32 else '>d',raw)[0]
        else:
            value = tuple(raw)
    return (tag,value),cursor

class _Reader:
    def __init__(self, data, pos=0):
        self.data, self.pos = bytes(data), pos

    def take(self, size):
        raw = _take(self.data, self.pos, size)
        self.pos += size
        return raw

    def uint(self, size=1):
        return int.from_bytes(self.take(size), 'big')

    def count(self):
        count, self.pos = _read_length(self.data, self.pos)
        return count

    def blob(self):
        return self.take(self.count())

    def data_value(self):
        value, self.pos = decode_data(self.data, self.pos)
        return value

    def body(self, tag):
        if tag in _INTS:
            size, signed = _INTS[tag]
            return int.from_bytes(self.take(size), 'big', signed=signed)
        if tag in (D_OctetString, D_VisibleString, D_UTF8_string, D_TSA, D_MAC, D_RN):
            raw = self.blob()
            return raw.decode('ascii' if tag == D_VisibleString else 'utf-8') if tag in (D_VisibleString, D_UTF8_string) else raw
        if tag in (D_DateTime, D_Date, D_Time, D_DateTimeS, D_TI, D_Scaler_Unit):
            size = {D_DateTime:10, D_Date:5, D_Time:3, D_DateTimeS:7, D_TI:3, D_Scaler_Unit:2}[tag]
            return decode_data(bytes([tag]) + self.take(size))[0][1]
        return _decode_complex(tag, self)

    def optional(self, read):
        flag = self.uint()
        if flag not in (0, 1):
            raise ProtocolError('可选字段标志必须为0或1')
        return read() if flag else None

    def finish(self):
        if self.pos != len(self.data):
            raise ProtocolError(f'尾部有未解析字节: {self.data[self.pos:].hex()}')


def _body(tag, value):
    return encode_data(tag, value)[1:]


def _sequence(values, encode):
    return _length(len(values)) + b''.join(encode(value) for value in values)


def _encode_complex(tag, value):
    if tag == D_CompactArray:
        item, quality = value
        return encode_data(*item) + _body(D_BitString, (8, bytes([quality])))
    if tag == D_ROAD:
        oad, related = value
        return oad_bytes(oad) + _sequence(related, oad_bytes)
    if tag == D_Region:
        choice, lower, upper = value
        if choice not in range(4):
            raise ProtocolError('Region边界类型无效')
        return bytes([choice]) + encode_data(*lower) + encode_data(*upper)
    if tag == D_CSD:
        choice, column = value
        if choice not in (0, 1):
            raise ProtocolError('CSD列选类型无效')
        return bytes([choice]) + (oad_bytes(column) if choice == 0 else _body(D_ROAD, column))
    if tag == D_RCSD:
        return _sequence(value, lambda column: _body(D_CSD, column))
    if tag == D_SID:
        identifier, attributes = value
        return int(identifier).to_bytes(4, 'big') + _body(D_OctetString, attributes)
    if tag == D_SID_MAC:
        sid, mac = value
        return _body(D_SID, sid) + _body(D_MAC, mac)
    if tag == D_COMDCB:
        raw = bytes(value)
        if len(raw) != 5:
            raise ProtocolError('COMDCB必须为波特率、校验、数据位、停止位、流控五个枚举')
        return raw
    if tag == D_MS:
        choice, members = value
        if choice in (0, 1):
            return bytes([choice])
        kind = {2:0x11, 3:0x55, 4:0x12, 5:0x58, 6:0x58, 7:0x58}.get(choice)
        if kind is None:
            raise ProtocolError('MS选择类型无效')
        return bytes([choice]) + _sequence(members, lambda member: _body(kind, member))
    if tag == D_RSD:
        choice, args = value
        if choice == 0:
            body = b''
        elif choice == 1:
            oad, item = args
            body = oad_bytes(oad) + encode_data(*item)
        elif choice == 2:
            oad, start, end, interval = args
            body = oad_bytes(oad) + b''.join(encode_data(*item) for item in (start, end, interval))
        elif choice == 3:
            body = _sequence(args, lambda item: _body(D_RSD, (2, item))[1:])
        elif choice in (4, 5):
            stamp, members = args
            body = _body(D_DateTimeS, stamp) + _body(D_MS, members)
        elif choice in (6, 7, 8):
            start, end, interval, members = args
            body = _body(D_DateTimeS, start) + _body(D_DateTimeS, end) + _body(D_TI, interval) + _body(D_MS, members)
        elif choice == 9:
            body = int(args).to_bytes(1, 'big')
        elif choice == 10:
            count, members = args
            body = int(count).to_bytes(1, 'big') + _body(D_MS, members)
        else:
            raise ProtocolError('RSD记录选择类型无效')
        return bytes([choice]) + body
    raise ProtocolError(f'复合类型未知: {tag:02X}')


def _decode_complex(tag, reader):
    if tag == D_CompactArray:
        item = reader.data_value()
        if reader.uint() != 8:
            raise ProtocolError('VQDS品质标志必须为8位')
        return item, reader.uint()
    if tag == D_ROAD:
        return reader.uint(4), [reader.uint(4) for _ in range(reader.count())]
    if tag == D_Region:
        choice = reader.uint()
        if choice not in range(4):
            raise ProtocolError('Region边界类型无效')
        return choice, reader.data_value(), reader.data_value()
    if tag == D_CSD:
        choice = reader.uint()
        if choice not in (0, 1):
            raise ProtocolError('CSD列选类型无效')
        return choice, reader.uint(4) if choice == 0 else reader.body(D_ROAD)
    if tag == D_RCSD:
        return [reader.body(D_CSD) for _ in range(reader.count())]
    if tag == D_SID:
        return reader.uint(4), reader.blob()
    if tag == D_SID_MAC:
        return reader.body(D_SID), reader.blob()
    if tag == D_COMDCB:
        return tuple(reader.take(5))
    if tag == D_MS:
        choice = reader.uint()
        if choice in (0, 1):
            return choice, []
        kind = {2:0x11, 3:0x55, 4:0x12, 5:0x58, 6:0x58, 7:0x58}.get(choice)
        if kind is None:
            raise ProtocolError('MS选择类型无效')
        return choice, [reader.body(kind) for _ in range(reader.count())]
    if tag == D_RSD:
        choice = reader.uint()
        if choice == 0:
            args = None
        elif choice == 1:
            args = reader.uint(4), reader.data_value()
        elif choice == 2:
            args = reader.uint(4), reader.data_value(), reader.data_value(), reader.data_value()
        elif choice == 3:
            args = [(reader.uint(4), reader.data_value(), reader.data_value(), reader.data_value()) for _ in range(reader.count())]
        elif choice in (4, 5):
            args = reader.body(D_DateTimeS), reader.body(D_MS)
        elif choice in (6, 7, 8):
            args = reader.body(D_DateTimeS), reader.body(D_DateTimeS), reader.body(D_TI), reader.body(D_MS)
        elif choice == 9:
            args = reader.uint()
        elif choice == 10:
            args = reader.uint(), reader.body(D_MS)
        else:
            raise ProtocolError('RSD记录选择类型无效')
        return choice, args
    raise ProtocolError(f'复合类型未知: {tag:02X}')


# 7. APDU请求、应答与记录结构。
def oad_bytes(oad):
    raw = bytes.fromhex(oad) if isinstance(oad,str) else int(oad).to_bytes(4,'big') if isinstance(oad,int) else bytes(oad)
    if len(raw) != 4:
        raise ProtocolError('OAD/OMD 必须为4字节')
    return raw

def record_req_oad(oad4, attr=2, index=0):
    raw = oad_bytes(oad4)
    return raw[:2] + bytes([attr,index])

def build_timetag698(y2, mo, d, h, mi, s, ti=1, gap=1):
    return b'\x01' + (2000+y2).to_bytes(2,'big') + bytes([mo,d,h,mi,s,ti]) + gap.to_bytes(2,'big')

def _time_tag(value):
    if value is None:
        return b'\x00'
    if isinstance(value, (bytes, bytearray)):
        r = _Reader(value)
        _read_time_tag(r)
        r.finish()
        return bytes(value)
    stamp, interval = value
    return b'\x01' + _body(D_DateTimeS, stamp) + _body(D_TI, interval)


def _read_time_tag(r):
    return r.optional(lambda: (r.body(D_DateTimeS), r.body(D_TI)))


def _connection_fields(value):
    return (int(value.get('version', 0x0016)).to_bytes(2, 'big')
            + _fixed(value.get('protocol', b'\xff'*8), 8)
            + _fixed(value.get('function', b'\xff'*16), 16)
            + int(value.get('send_max', 1024)).to_bytes(2, 'big')
            + int(value.get('receive_max', 1024)).to_bytes(2, 'big')
            + bytes([value.get('window', 1)])
            + int(value.get('apdu_max', 4096)).to_bytes(2, 'big')
            + int(value.get('timeout', 120)).to_bytes(4, 'big'))


def _fixed(value, size):
    value = bytes(value)
    if len(value) != size:
        raise ProtocolError(f'固定字段长度应为{size}')
    return value


def _read_connection(r):
    return dict(version=r.uint(2), protocol=r.take(8), function=r.take(16),
                send_max=r.uint(2), receive_max=r.uint(2), window=r.uint(),
                apdu_max=r.uint(2), timeout=r.uint(4))


def _security_encode(service, value):
    choice = value.get('choice', 0)
    if choice not in ((0, 1, 2) if service == C_SecurityResponse else (0, 1)):
        raise ProtocolError('安全数据选择类型无效')
    body = bytes([service, choice]) + (bytes([value['dar']]) if choice == 2 else _body(D_OctetString, value['payload']))
    verification = value.get('verification')
    if service == C_SecurityResponse:
        return body + (b'\x00' if verification is None else b'\x01\x00' + _body(D_MAC, verification))
    if verification is None:
        raise ProtocolError('安全请求必须提供验证字段')
    kind, args = verification
    if kind in (0, 3):
        body += bytes([kind]) + _body(D_SID_MAC if kind == 0 else D_SID, args)
    elif kind == 1:
        body += b'\x01' + _body(D_RN, args)
    elif kind == 2:
        rn, mac = args
        body += b'\x02' + _body(D_RN, rn) + _body(D_MAC, mac)
    else:
        raise ProtocolError('安全验证选择类型无效')
    return body


def _security_decode(r, service):
    choice = r.uint()
    result = dict(service='SecurityResponse' if service == C_SecurityResponse else 'SecurityRequest',
                  service_code=service, choice=choice, kind=None, piid=None)
    if choice == 2 and service == C_SecurityResponse:
        result['dar'] = r.uint()
    else:
        if choice not in (0, 1):
            raise ProtocolError('安全数据选择类型无效')
        result['payload'] = r.blob()
        if service != C_SecurityResponse:
            kind = r.uint()
            if kind in (0, 3):
                args = r.body(D_SID_MAC if kind == 0 else D_SID)
            elif kind == 1:
                args = r.blob()
            elif kind == 2:
                args = r.blob(), r.blob()
            else:
                raise ProtocolError('安全验证选择类型无效')
            result['verification'] = kind, args
    if service == C_SecurityResponse:
        def mac():
            if r.uint() != 0:
                raise ProtocolError('安全应答验证字段必须为MAC')
            return r.blob()
        result['verification'] = r.optional(mac)
    r.finish()
    return result

def _proxy_encode(kind, value, response=False, compact=False):
    if kind not in range(1, 9):
        raise ProtocolError('代理服务选择类型无效')
    if kind == 8:
        def command(item):
            body = bytes([item['logic']])
            if response:
                return body + (bytes([0, item['dar']]) if 'dar' in item else b'\x01' + _body(D_OctetString, item['data']))
            return (body + int(item['frame_timeout']).to_bytes(2, 'big')
                    + int(item['byte_timeout']).to_bytes(2, 'big') + _body(D_OctetString, item['data']))
        return _sequence(value['commands'], command)
    if kind == 7:
        body = oad_bytes(value['oad'])
        if response:
            return body + (bytes([0, value['dar']]) if 'dar' in value else b'\x01' + _body(D_OctetString, value['data']))
        return (body + _body(D_COMDCB, value['comdcb']) + int(value['frame_timeout']).to_bytes(2, 'big')
                + int(value['byte_timeout']).to_bytes(2, 'big') + _body(D_OctetString, value['data']))
    lead = b'' if response else int(value['timeout']).to_bytes(2, 'big')
    if kind == 2:
        body = _body(D_TSA, value['tsa'])
        if response:
            return body + _encode_record_result(value['record'])
        return lead + body + oad_bytes(value['oad']) + _body(D_RSD, value['rsd']) + _body(D_RCSD, value['rcsd'])
    def server(item):
        body = _body(D_TSA, item['tsa'])
        if not response and not compact:
            body += int(item['timeout']).to_bytes(2, 'big')
        def entry(entry):
            if kind == 1:
                return (oad_bytes(entry[0]) + _encode_get_result(entry[1])) if response else oad_bytes(entry)
            key = 'omd' if response and kind in (5, 6) else 'oad'
            payload = oad_bytes(entry[key])
            if response:
                payload += bytes([entry['dar']])
                if kind in (5, 6):
                    payload += b'\x00' if entry.get('data') is None else b'\x01' + encode_data(*entry['data'])
            else:
                payload += encode_data(*entry['value'])
            if kind in (4, 6):
                payload += oad_bytes(entry['read_oad'])
                payload += _encode_get_result(entry['value']) if response else bytes([entry['delay']])
            return payload
        return body + _sequence(item['items'], entry)
    return lead + (server(value) if compact else _sequence(value['servers'], server))


def _proxy_decode(r, kind, response=False, compact=False):
    if kind not in range(1, 9):
        raise ProtocolError('代理服务选择类型无效')
    if kind == 8:
        commands = []
        for _ in range(r.count()):
            item = dict(logic=r.uint())
            if response:
                choice = r.uint()
                if choice == 0:
                    item['dar'] = r.uint()
                elif choice == 1:
                    item['data'] = r.blob()
                else:
                    raise ProtocolError('内部转发结果选择类型无效')
            else:
                item.update(frame_timeout=r.uint(2), byte_timeout=r.uint(2), data=r.blob())
            commands.append(item)
        return dict(commands=commands)
    if kind == 7:
        result = dict(oad=r.take(4).hex().upper())
        if response:
            choice = r.uint()
            if choice == 0:
                result['dar'] = r.uint()
            elif choice == 1:
                result['data'] = r.blob()
            else:
                raise ProtocolError('透明转发结果选择类型无效')
        else:
            result.update(comdcb=r.body(D_COMDCB), frame_timeout=r.uint(2), byte_timeout=r.uint(2), data=r.blob())
        return result
    result = {} if response else dict(timeout=r.uint(2))
    if kind == 2:
        result['tsa'] = r.blob()
        if response:
            result['record'] = _read_record_result(r)
        else:
            result.update(oad=r.take(4).hex().upper(), rsd=r.body(D_RSD), rcsd=r.body(D_RCSD))
        return result
    result['servers'] = []
    for _ in range(1 if compact else r.count()):
        server = dict(tsa=r.blob())
        if not response and not compact:
            server['timeout'] = r.uint(2)
        if kind == 1:
            server['items'] = _read_values(r, r.count()) if response else [r.take(4).hex().upper() for _ in range(r.count())]
        else:
            server['items'] = []
            for _ in range(r.count()):
                entry = {('omd' if response and kind in (5, 6) else 'oad'):r.take(4).hex().upper()}
                if response:
                    entry['dar'] = r.uint()
                    if kind in (5, 6):
                        entry['data'] = r.optional(r.data_value)
                else:
                    entry['value'] = r.data_value()
                if kind in (4, 6):
                    entry['read_oad'] = r.take(4).hex().upper()
                    entry.update(value=_get_result(r)) if response else entry.update(delay=r.uint())
                server['items'].append(entry)
        result['servers'].append(server)
    if compact:
        return dict(timeout=result['timeout'], **result['servers'][0])
    return result


def _compact_proxy_encode(kind, value):
    if kind not in range(1, 7):
        raise ProtocolError('紧凑代理选择类型无效')
    return _proxy_encode(kind, value, compact=True)


def _compact_result_encode(service, kind, result):
    allowed = {0xC5: (1, 2, 3), 0xC6: (1, 2), 0xC9: range(1, 7)}
    if service not in allowed or kind not in allowed[service]:
        raise ProtocolError('紧凑响应服务选择类型无效')
    if (service == C_CompactGetResponse and kind == 3) or (service == C_CompactProxyResponse and kind == 2):
        if 'dar' in result:
            return bytes([0, result['dar']])
        return b'\x01' + _sequence(result['rows'], lambda row: b''.join(encode_data(*item) for item in (row.values() if isinstance(row, dict) else row)))
    if service == C_CompactGetResponse:
        if kind == 1 and len(result['items']) != 1:
            raise ProtocolError('紧凑单项GET必须含一个结果')
        return (_encode_get_result(result['items'][0]) if kind == 1
                else _sequence(result['items'], _encode_get_result))
    if service == C_CompactSetResponse:
        if kind == 1 and len(result['dars']) != 1:
            raise ProtocolError('紧凑单项SET必须含一个结果')
        return bytes(result['dars']) if kind == 1 else _sequence(result['dars'], lambda dar: bytes([dar]))
    if service != C_CompactProxyResponse or kind not in range(1, 7):
        raise ProtocolError('紧凑响应服务选择类型无效')
    if kind == 1:
        return _sequence(result['items'], _encode_get_result)
    if kind == 3:
        return _sequence(result['dars'], lambda dar: bytes([dar]))
    def entry(item):
        payload = bytes([item['dar']])
        if kind in (5, 6):
            payload += b'\x00' if item.get('data') is None else b'\x01' + encode_data(*item['data'])
        if kind in (4, 6):
            payload += _encode_get_result(item['value'])
        return payload
    return _sequence(result['results'], entry)


def _compact_result_decode(r, service, kind, columns):
    allowed = {0xC5: (1, 2, 3), 0xC6: (1, 2), 0xC9: range(1, 7)}
    if kind not in allowed[service]:
        raise ProtocolError('紧凑响应服务选择类型无效')
    if (service == C_CompactGetResponse and kind == 3) or (service == C_CompactProxyResponse and kind == 2):
        choice = r.uint()
        if choice == 0:
            return dict(dar=r.uint(), rows=[])
        if choice != 1:
            raise ProtocolError('紧凑记录结果选择类型无效')
        count = r.count()
        if count and columns is None:
            raise ProtocolError('紧凑记录省略列选，需要传入请求RCSD的列数')
        return dict(rows=[[r.data_value() for _ in range(columns or 0)] for _ in range(count)])
    if service == C_CompactGetResponse or (service == C_CompactProxyResponse and kind == 1):
        return dict(items=[_get_result(r) for _ in range(1 if service == C_CompactGetResponse and kind == 1 else r.count())])
    if service == C_CompactSetResponse or kind == 3:
        return dict(dars=[r.uint() for _ in range(1 if service == C_CompactSetResponse and kind == 1 else r.count())])
    results = []
    for _ in range(r.count()):
        item = dict(dar=r.uint())
        if kind in (5, 6):
            item['data'] = r.optional(r.data_value)
        if kind in (4, 6):
            item['value'] = _get_result(r)
        results.append(item)
    return dict(results=results)


def encode_request(operation, piid, oad=None, *, oads=(), value=None, data=None,
                   rsd=None, rcsd=None, pos=1, stamp=None, timetag=None,
                   items=(), block=0, connection=None, security=None, link=None, proxy=None, error=None):
    if not 0 <= piid <= 255 or (operation != 'link' and piid & 0x40):
        raise ProtocolError('请求PIID含保留位或超出字节范围')
    tail = _time_tag(timetag)
    if operation == 'error':
        if error not in (1, 2, 255):
            raise ProtocolError('异常类型枚举无效')
        return bytes([C_ErrorRequest, piid, error]) + tail
    if operation.startswith('compact_'):
        ordinary = operation[8:]
        if ordinary in _PROXY_OPERATIONS[:6]:
            kind = _PROXY_OPERATIONS.index(ordinary) + 1
            return bytes([C_CompactProxyRequest, kind, piid]) + _compact_proxy_encode(kind, proxy) + tail
        if ordinary not in ('read', 'read_batch', 'read_record', 'write', 'write_batch'):
            raise ProtocolError('紧凑服务操作无效')
        request = encode_request(ordinary, piid, oad, oads=oads, value=value, data=data,
                                 rsd=rsd, rcsd=rcsd, pos=pos, stamp=stamp, timetag=timetag, items=items)
        return bytes([request[0] | 0x40]) + request[1:]
    if operation in _PROXY_OPERATIONS:
        kind = _PROXY_OPERATIONS.index(operation) + 1
        return bytes([C_ProxyRequest, kind, piid]) + _proxy_encode(kind, proxy) + tail
    if operation == 'link':
        return (bytes([C_LinkRequest, piid, link['type']]) + int(link['heartbeat']).to_bytes(2, 'big')
                + _body(D_DateTime, link['stamp']))
    if operation == 'security':
        return _security_encode(C_SecurityRequest, security)
    if operation == 'connect':
        connection = connection or {}
        auth, args = connection.get('authentication', (0, None))
        if auth == 0:
            authentication = b'\x00'
        elif auth == 1:
            authentication = b'\x01' + _body(D_VisibleString, args)
        elif auth in (2, 3):
            authentication = bytes([auth]) + _body(D_OctetString, args[0]) + _body(D_OctetString, args[1])
        else:
            raise ProtocolError('连接认证方式无效')
        return bytes([C_ConnectRequest, piid]) + _connection_fields(connection) + authentication + tail
    if operation == 'release':
        return bytes([C_ReleaseRequest, piid]) + tail
    if operation == 'read':
        return bytes([C_GetRequest, C_GetRequestNormal, piid]) + oad_bytes(oad) + tail
    if operation == 'read_md5':
        return bytes([C_GetRequest, C_GetRequestMD5, piid]) + oad_bytes(oad) + tail
    if operation == 'read_batch':
        return bytes([C_GetRequest, C_GetRequestNormalList, piid]) + _sequence(oads, oad_bytes) + tail
    if operation == 'read_next':
        return bytes([C_GetRequest, C_GetRequestNext, piid]) + int(block).to_bytes(2, 'big') + tail
    if operation in ('write', 'action'):
        payload = bytes(data) if data is not None else encode_data(*(value if value is not None else (D_NULL, None)))
        service, kind = ((C_SetRequest, C_SetRequestNormal) if operation == 'write'
                         else (C_ActionRequest, C_ActionRequestNormal))
        return bytes([service, kind, piid]) + oad_bytes(oad) + payload + tail
    if operation in ('write_batch', 'action_batch', 'write_then_read', 'action_then_read'):
        action = operation.startswith('action')
        then = operation.endswith('then_read')
        service = C_ActionRequest if action else C_SetRequest
        if action:
            kind = C_ActionThenGetRequestNormalList if then else C_ActionRequestNormalList
        else:
            kind = C_SetThenGetRequestNormalList if then else C_SetRequestNormalList
        def entry(item):
            key, val, *rest = item
            payload = oad_bytes(key) + encode_data(*val)
            if then:
                read_oad, delay = rest
                payload += oad_bytes(read_oad) + bytes([delay])
            return payload
        return bytes([service, kind, piid]) + _sequence(items, entry) + tail
    if operation in ('read_record', 'read_record_batch'):
        def record(key, selection, columns):
            if selection is None:
                selection = (1, ('20210200', (0x1C, stamp))) if stamp is not None else (9, pos)
            if columns is None:
                columns = [(0, column) for column in oads]
            select_bytes = bytes(selection) if isinstance(selection, (bytes, bytearray)) else _body(D_RSD, selection)
            col_bytes = bytes(columns) if isinstance(columns, (bytes, bytearray)) else _body(D_RCSD, columns)
            return oad_bytes(key) + select_bytes + col_bytes
        if operation == 'read_record':
            return bytes([C_GetRequest, C_GetRequestRecord, piid]) + record(oad, rsd, rcsd) + tail
        return bytes([C_GetRequest, C_GetRequestRecordList, piid]) + _sequence(items, lambda item: record(*item)) + tail
    if operation in ('report_ack', 'report_record_ack'):
        return bytes([C_ReportResponse, C_ReportResponseList if operation == 'report_ack' else C_ReportResponseRecordList, piid]) + _sequence(oads, oad_bytes) + tail
    if operation == 'report_transparent_ack':
        return bytes([C_ReportResponse, C_ReportResponseTransparent, piid]) + tail
    raise ProtocolError(f'未知请求操作: {operation}')


def build_get_request(oad, piid=0, *, timetag=None):
    """按给定OAD生成698 GET-Request APDU。"""
    return encode_request('read', piid, oad=oad, timetag=timetag)


def build_set_request(oad, value=None, piid=0, *, data=None, timetag=None):
    """按给定OAD和值生成698 SET-Request APDU。"""
    return encode_request('write', piid, oad=oad, value=value, data=data, timetag=timetag)


def build_action_request(omd, parameter=None, piid=0, *, data=None, timetag=None):
    """按给定OMD和参数生成698 ACTION-Request APDU。"""
    return encode_request('action', piid, oad=omd, value=parameter, data=data, timetag=timetag)


def build_record_request(record_oad, rcsd, piid=0, *, pos=1, rsd=None, timetag=None):
    """按记录对象和RCSD生成698记录读取APDU。"""
    return encode_request('read_record', piid, oad=record_oad, rcsd=rcsd,
                          pos=pos, rsd=rsd, timetag=timetag)


def decode_request(apdu):
    r = _Reader(apdu)
    service = r.uint()
    if service in (C_CompactGetRequest, C_CompactSetRequest):
        result = decode_request(bytes([service & ~0x40]) + bytes(apdu[1:]))
        if result['operation'] not in ('read', 'read_batch', 'read_record', 'write', 'write_batch'):
            raise ProtocolError('紧凑服务操作无效')
        result.update(service_code=service, operation='compact_' + result['operation'], apdu=bytes(apdu))
        return result
    if service == C_SecurityRequest:
        result = _security_decode(r, service)
        result['apdu'] = bytes(apdu)
        return result
    single = service in (C_LinkRequest, C_ConnectRequest, C_ReleaseRequest, C_ErrorRequest)
    kind, piid_acd = (None, r.uint()) if single else (r.uint(), r.uint())
    if service != C_LinkRequest and piid_acd & 0x40:
        raise ProtocolError('请求PIID保留位置位')
    result = dict(service_code=service, kind=kind, piid=piid_acd & 63, piid_raw=piid_acd, apdu=bytes(apdu))
    if service == C_LinkRequest:
        result.update(operation='link', link_type=r.uint(), heartbeat=r.uint(2), stamp=r.body(D_DateTime))
        r.finish()
        return result
    if service == C_ConnectRequest:
        connection = _read_connection(r)
        auth = r.uint()
        if auth == 0:
            args = None
        elif auth == 1:
            args = r.body(D_VisibleString)
        elif auth in (2, 3):
            args = r.blob(), r.blob()
        else:
            raise ProtocolError('连接认证方式无效')
        connection['authentication'] = auth, args
        result.update(operation='connect', connection=connection)
    elif service == C_ReleaseRequest:
        result['operation'] = 'release'
    elif service == C_ErrorRequest:
        error = r.uint()
        if error not in (1, 2, 255):
            raise ProtocolError('异常类型枚举无效')
        result.update(operation='error', error=error)
    elif service == C_CompactProxyRequest:
        if kind not in range(1, 7):
            raise ProtocolError('紧凑代理选择类型无效')
        result.update(operation='compact_' + _PROXY_OPERATIONS[kind-1], proxy=_proxy_decode(r, kind, compact=True))
    elif service == C_GetRequest and kind == C_GetRequestMD5:
        result.update(operation='read_md5', oad=r.take(4).hex().upper())
    elif service == C_ProxyRequest:
        result.update(operation=_PROXY_OPERATIONS[kind-1] if kind in range(1, 9) else None,
                      proxy=_proxy_decode(r, kind))
    elif service == C_GetRequest and kind in (C_GetRequestNormal, C_GetRequestNormalList):
        keys = [r.take(4).hex().upper() for _ in range(1 if kind == 1 else r.count())]
        result.update(operation='read' if kind == 1 else 'read_batch', oads=keys)
        if kind == 1:
            result['oad'] = keys[0]
    elif service == C_GetRequest and kind in (C_GetRequestRecord, C_GetRequestRecordList):
        records = []
        for _ in range(1 if kind == 3 else r.count()):
            records.append(dict(oad=r.take(4).hex().upper(), rsd=r.body(D_RSD), rcsd=r.body(D_RCSD)))
        result.update(operation='read_record' if kind == 3 else 'read_record_batch', records=records)
        if kind == 3:
            result.update(records[0])
    elif service == C_GetRequest and kind == C_GetRequestNext:
        result.update(operation='read_next', block=r.uint(2))
    elif service in (C_SetRequest, C_ActionRequest) and kind in (1, 2, 3):
        entries = []
        for _ in range(1 if kind == 1 else r.count()):
            item = dict(oad=r.take(4).hex().upper(), value=r.data_value())
            if kind == 3:
                item.update(read_oad=r.take(4).hex().upper(), delay=r.uint())
            entries.append(item)
        prefix = 'write' if service == C_SetRequest else 'action'
        result.update(operation=prefix + {1:'', 2:'_batch', 3:'_then_read'}[kind], items=entries,
                      oads=[item['oad'] for item in entries])
        if kind == 1:
            result.update(entries[0])
    elif service == C_ReportResponse and kind in (1, 2):
        result.update(operation='report_ack' if kind == 1 else 'report_record_ack',
                      oads=[r.take(4).hex().upper() for _ in range(r.count())])
    elif service == C_ReportResponse and kind == 3:
        result['operation'] = 'report_transparent_ack'
    else:
        raise ProtocolError(f'未知请求服务: {service:02X}/{kind}')
    result['time_tag'] = _read_time_tag(r)
    r.finish()
    return result


def _get_result(r):
    choice = r.uint()
    if choice == 0:
        dar = r.uint()
        return ReadError(f'DAR={dar}({dar_reason(dar)})', dar)
    if choice == 1:
        return r.data_value()
    raise ProtocolError('GetResult选择类型错误')


def _encode_get_result(item):
    if isinstance(item, ReadError):
        return bytes([0, item.dar])
    return b'\x01' + encode_data(*item)


def _read_values(r, count):
    entries = []
    for _ in range(count):
        key = r.take(4).hex().upper()
        entries.append((key, _get_result(r)))
    return entries


def _value_results(r, count):
    entries = _read_values(r, count)
    return dict(value_items=entries, values=dict(entries))


def _column_key(csd):
    return f'{csd[1] if csd[0] == 0 else csd[1][0]:08X}'


def _read_record_result(r):
    key = r.take(4).hex().upper()
    csds = r.body(D_RCSD)
    columns = [_column_key(csd) for csd in csds]
    if len(set(columns)) != len(columns):
        raise ProtocolError('记录应答含重复列')
    result = dict(oad=key, csds=csds, columns=columns, rows=[])
    choice = r.uint()
    if choice == 0:
        result['dar'] = r.uint()
    elif choice == 1:
        count = r.count()
        result['row_offset'] = r.pos
        for _ in range(count):
            result['rows'].append({column:r.data_value() for column in columns})
    else:
        raise ProtocolError('记录结果选择类型错误')
    return result


def _encode_record_result(result):
    csds = result['csds'] if 'csds' in result else [(0, int(oad, 16)) for oad in result['columns']]
    payload = oad_bytes(result['oad']) + _body(D_RCSD, csds)
    if 'dar' in result:
        return payload + bytes([0, result['dar']])
    columns = [_column_key(csd) for csd in csds]
    return payload + b'\x01' + _sequence(result['rows'], lambda row: b''.join(encode_data(*row[key]) for key in columns))


def _read_follow(r):
    def read():
        choice = r.uint()
        count = r.count()
        if choice == 1:
            return [{'oad':key, 'value':val} for key, val in _read_values(r, count)]
        if choice == 2:
            return [_read_record_result(r) for _ in range(count)]
        raise ProtocolError('跟随上报选择类型错误')
    return r.optional(read) or []


def _encode_follow(values):
    if not values:
        return b'\x00'
    records = 'rows' in values[0] or 'columns' in values[0]
    if records:
        return b'\x01\x02' + _sequence(values, _encode_record_result)
    return b'\x01\x01' + _sequence(values, lambda item: oad_bytes(item['oad']) + _encode_get_result(item['value']))


def decode_response(apdu, *, columns=None):
    r = _Reader(apdu)
    service = r.uint()
    if service == C_SecurityResponse:
        result = _security_decode(r, service)
        result['apdu'] = bytes(apdu)
        return result
    single = service in (C_LinkResponse, C_ConnectResponse, C_ReleaseResponse, C_ReleaseNotification, C_ErrorResponse)
    kind, piid_raw = (None, r.uint()) if single else (r.uint(), r.uint())
    piid = piid_raw & 63
    result = dict(service=SERVICE_NAMES.get(service), service_code=service, kind=kind, piid=piid, piid_raw=piid_raw, apdu=bytes(apdu))
    if service == C_LinkResponse:
        if piid_raw & 0x40:
            raise ProtocolError('LINK响应PIID保留位置位')
        result.update(result=r.uint(), request_time=r.body(D_DateTime), receive_time=r.body(D_DateTime), response_time=r.body(D_DateTime))
        r.finish()
        return result
    if service == C_ConnectResponse:
        result.update(factory=r.take(32), connection=_read_connection(r), result=r.uint())
        result['authentication'] = r.optional(lambda: (r.blob(), r.blob()))
    elif service == C_ReleaseResponse:
        result['result'] = r.uint()
    elif service == C_ReleaseNotification:
        result.update(connect_time=r.body(D_DateTimeS), release_time=r.body(D_DateTimeS))
    elif service == C_ErrorResponse:
        code = r.uint()
        if code not in (1, 2, 255):
            raise ProtocolError('ErrorResponse枚举无效')
        result.update(error=code, dar={1:253, 2:254, 255:255}[code])
    elif service in (C_CompactGetResponse, C_CompactSetResponse, C_CompactProxyResponse):
        result.update(_compact_result_decode(r, service, kind, columns))
    elif service == C_GetResponse and kind in (C_GetResponseNormal, C_GetResponseNormalList):
        result.update(_value_results(r, 1 if kind == 1 else r.count()))
    elif service == C_GetResponse and kind == C_GetResponseMD5:
        result['oad'] = r.take(4).hex().upper()
        choice = r.uint()
        if choice == 0:
            result['dar'] = r.uint()
        elif choice == 1:
            result['md5'] = r.blob()
        else:
            raise ProtocolError('MD5结果选择类型无效')
    elif service == C_ProxyResponse:
        result['proxy'] = _proxy_decode(r, kind, True)
    elif service == C_GetResponse and kind in (C_GetResponseRecord, C_GetResponseRecordList):
        if kind == 3:
            result.update(_read_record_result(r))
        else:
            result['records'] = [_read_record_result(r) for _ in range(r.count())]
    elif service == C_GetResponse and kind == C_GetResponseNext:
        last = r.uint()
        if last not in (0, 1):
            raise ProtocolError('续读末帧标志无效')
        result.update(last=bool(last), block=r.uint(2))
        choice = r.uint()
        result['choice'] = choice
        if choice == 0:
            result['dar'] = r.uint()
        elif choice == 1:
            result.update(_value_results(r, r.count()))
        elif choice == 2:
            result['records'] = [_read_record_result(r) for _ in range(r.count())]
        else:
            raise ProtocolError('续读结果选择类型错误')
    elif service in (C_SetResponse, C_ActionResponse) and kind in (1, 2, 3):
        entries = []
        for _ in range(1 if kind == 1 else r.count()):
            item = {('oad' if service == C_SetResponse else 'omd'):r.take(4).hex().upper(), 'dar':r.uint()}
            if service == C_ActionResponse:
                item['data'] = r.optional(r.data_value)
                item['dataflag'] = int(item['data'] is not None)
            if kind == 3:
                item.update(read_oad=r.take(4).hex().upper(), value=_get_result(r))
            entries.append(item)
        if kind == 1:
            result.update(entries[0])
        else:
            result['results'] = entries
    elif service == C_ReportNotification and kind == 3:
        result.update(oad=r.take(4).hex().upper(), data=[r.blob() for _ in range(r.count())])
    elif service == C_ReportNotification and kind in (1, 2):
        if kind == 1:
            result.update(_value_results(r, r.count()))
        else:
            result['records'] = [_read_record_result(r) for _ in range(r.count())]
        result['follow_report'] = _read_follow(r)
        result['time_tag'] = _read_time_tag(r)
        r.finish()
        return result
    else:
        raise ProtocolError(f'未知应答服务: {service:02X}/{kind}')
    result['follow_report'] = _read_follow(r)
    result['time_tag'] = _read_time_tag(r)
    r.finish()
    return result


def encode_response(result):
    service, piid, kind = result['service_code'], result.get('piid_raw', result.get('piid', 0)), result.get('kind')
    if service == C_SecurityResponse:
        return _security_encode(service, result)
    if not 0 <= piid <= 255 or service == C_LinkResponse and piid & 0x40:
        raise ProtocolError('应答PIID含保留位或超出字节范围')
    single = service in (C_LinkResponse, C_ConnectResponse, C_ReleaseResponse, C_ReleaseNotification, C_ErrorResponse)
    lead = bytes([service, piid]) if single else bytes([service, kind, piid])
    if service == C_LinkResponse:
        return lead + bytes([result['result']]) + b''.join(_body(D_DateTime, result[key]) for key in ('request_time', 'receive_time', 'response_time'))
    if service == C_ConnectResponse:
        body = _fixed(result['factory'], 32) + _connection_fields(result['connection']) + bytes([result['result']])
        auth = result.get('authentication')
        body += b'\x00' if auth is None else b'\x01' + _body(D_OctetString, auth[0]) + _body(D_OctetString, auth[1])
    elif service == C_ReleaseResponse:
        body = bytes([result['result']])
    elif service == C_ReleaseNotification:
        body = _body(D_DateTimeS, result['connect_time']) + _body(D_DateTimeS, result['release_time'])
    elif service == C_ErrorResponse:
        code = result['error']
        if code not in (1, 2, 255):
            raise ProtocolError('ErrorResponse拒绝码无效')
        body = bytes([code])
    elif service in (C_CompactGetResponse, C_CompactSetResponse, C_CompactProxyResponse):
        body = _compact_result_encode(service, kind, result)
    elif service == C_GetResponse and kind in (C_GetResponseNormal, C_GetResponseNormalList):
        values = result.get('value_items', list(result.get('values', {}).items()))
        if kind == 1 and len(values) != 1:
            raise ProtocolError('单项GET必须含一个结果')
        body = (b'' if kind == 1 else _length(len(values))) + b''.join(oad_bytes(key) + _encode_get_result(value) for key, value in values)
    elif service == C_GetResponse and kind == C_GetResponseMD5:
        body = oad_bytes(result['oad']) + (bytes([0, result['dar']]) if 'dar' in result else b'\x01' + _body(D_OctetString, result['md5']))
    elif service == C_ProxyResponse:
        body = _proxy_encode(kind, result['proxy'], True)
    elif service == C_GetResponse and kind in (C_GetResponseRecord, C_GetResponseRecordList):
        body = _encode_record_result(result) if kind == 3 else _sequence(result['records'], _encode_record_result)
    elif service == C_GetResponse and kind == C_GetResponseNext:
        choice = result['choice']
        body = bytes([int(result['last'])]) + int(result['block']).to_bytes(2, 'big') + bytes([choice])
        if choice == 0:
            body += bytes([result['dar']])
        elif choice == 1:
            body += _sequence(result.get('value_items', list(result.get('values', {}).items())), lambda item: oad_bytes(item[0]) + _encode_get_result(item[1]))
        elif choice == 2:
            body += _sequence(result['records'], _encode_record_result)
        else:
            raise ProtocolError('续读结果选择类型错误')
    elif service in (C_SetResponse, C_ActionResponse) and kind in (1, 2, 3):
        def entry(item):
            payload = oad_bytes(item['oad' if service == C_SetResponse else 'omd']) + bytes([item['dar']])
            if service == C_ActionResponse:
                payload += b'\x00' if item.get('data') is None else b'\x01' + encode_data(*item['data'])
            if kind == 3:
                payload += oad_bytes(item['read_oad']) + _encode_get_result(item['value'])
            return payload
        body = entry(result) if kind == 1 else _sequence(result['results'], entry)
    elif service == C_ReportNotification and kind == 3:
        body = oad_bytes(result['oad']) + _sequence(result['data'], lambda blob: _body(D_OctetString, blob))
    elif service == C_ReportNotification and kind in (1, 2):
        body = (_sequence(result.get('value_items', list(result.get('values', {}).items())), lambda item: oad_bytes(item[0]) + _encode_get_result(item[1]))
                if kind == 1 else _sequence(result['records'], _encode_record_result))
        return lead + body + _encode_follow(result.get('follow_report', [])) + _time_tag(result.get('time_tag'))
    else:
        raise ProtocolError(f'未知698应答服务: {service:02X}/{kind}')
    return lead + body + _encode_follow(result.get('follow_report', [])) + _time_tag(result.get('time_tag'))


# 8. 元数据、倍率及工程量换算。
def metadata_oad(oad):
    raw = oad_bytes(oad)
    oi, attr, index = int.from_bytes(raw[:2], 'big'), raw[2] & 31, raw[3]
    if attr in (30, 31):
        attr = (2 if attr == 30 else 4) if oi < 0x0300 else 2
    if oi < 0x0300 and attr in (2, 4, 6, 8) or oi in DEMAND_STATISTICS_OIS and attr in (2, 4, 6):
        return (raw[:2] + bytes([attr + 1, 0])).hex().upper()
    if 0x1000 <= oi < 0x2000 and attr == 2:
        return (raw[:2] + b'\x03\x00').hex().upper()
    if oi in MEASUREMENT_SCALER_OIS and (attr == 2 or oi == 0x2001 and attr == 4):
        return (raw[:2] + bytes([3, index if oi == 0x202C else 0])).hex().upper()
    if oi == 0x2010 and attr == 4:
        return (raw[:2] + b'\x05\x00').hex().upper()
    return None


def conversion_plan(oad):
    raw = oad_bytes(oad)
    oi, attr, index = int.from_bytes(raw[:2], 'big'), raw[2] & 31, raw[3]
    if oi == 0x202C and attr == 2 and index == 0:
        return ('202C0301', '202C0302')
    if oi in DEMAND_STATISTICS_OIS and attr == 8:
        return (-2, -4, -4) if index == 0 else {1:-2, 2:-4, 3:-4}.get(index)
    for objects, attributes, plan in FIXED_CONVERSION_RULES:
        if oi in objects and attr in attributes:
            if isinstance(plan, tuple):
                return plan if index == 0 else (plan[index - 1] if 1 <= index <= len(plan) else None)
            return plan
    return metadata_oad(oad)


def metadata_keys(plan):
    if isinstance(plan, str):
        return [plan]
    if isinstance(plan, tuple):
        return list(dict.fromkeys(key for child in plan for key in metadata_keys(child)))
    return []


def convert_object(oad, item, metadata=None, scale=None):
    metadata = metadata or {}
    def convert(value, plan):
        if isinstance(value, Exception):
            raise value
        if value[0] == 0:
            return None
        if isinstance(plan, tuple):
            if value[0] != 2 or len(value[1]) != len(plan):
                raise ProtocolError(f'{oad}复合对象字段数量或类型不符')
            return [convert(child, child_plan) for child, child_plan in zip(value[1], plan)]
        if isinstance(plan, str):
            if plan not in metadata:
                raise ProtocolError(f'{oad}缺少倍率{plan}')
            return engineering_value(value, metadata[plan])
        return engineering_value(value, scale=plan)
    return convert(item, conversion_plan(oad) if scale is None else scale)


def encode_object(oad, value, template, metadata=None, scale=None):
    metadata = metadata or {}
    def convert(number, typed, plan):
        tag = typed[0]
        if tag == D_CompactArray:
            if not isinstance(number, dict) or set(number) != {'value', 'quality'}:
                raise ProtocolError('带品质写入需要value和quality')
            result = tag, (convert(number['value'], typed[1][0], plan), number['quality'])
            encode_data(*result)
            return result
        if tag == D_NULL:
            return wire_value(number, tag)
        if isinstance(plan, str):
            meta = metadata.get(plan)
            if isinstance(meta, Exception):
                raise meta
            if not meta or meta[0] != 0x59:
                raise ProtocolError(f'{oad}缺少Scaler_Unit {plan}')
            plan = meta[1][0]
        if tag in (D_Array, D_Struct):
            children = typed[1]
            if len(number) != len(children):
                raise ProtocolError(f'{oad}写入字段数量不符')
            plans = plan if isinstance(plan, tuple) else [plan] * len(children)
            if len(plans) != len(children):
                raise ProtocolError(f'{oad}写入倍率数量不符')
            return tag, [convert(v, child, p) for v, child, p in zip(number, children, plans)]
        return wire_value(number, tag, plan)
    return convert(value, template, conversion_plan(oad) if scale is None else scale)


def engineering_value(item, metadata=None, scale=None):
    if isinstance(item, Exception):
        raise item
    if isinstance(metadata, Exception):
        raise metadata
    if metadata is not None:
        if metadata[0] != 0x59:
            raise ProtocolError('倍率对象应返回Scaler_Unit')
        scale = metadata[1][0]
    tag, value = item
    if tag == D_CompactArray:
        inner, quality = value
        return dict(value=engineering_value(inner, scale=scale), quality=quality)
    if tag in (D_Array, D_Struct):
        return [engineering_value(child, scale=scale) for child in value]
    if scale is not None and tag in (D_DoubleLong, D_DoubleLongUn, D_Integer, D_Long, D_Unsigned, D_LongUnsigned, D_Long64, D_Long64Un, D_Float32, D_Float64):
        with localcontext() as context:
            context.prec = max(40, len(str(value)) + abs(int(scale)) + 8)
            return Decimal(str(value)).scaleb(int(scale))
    return value


def wire_value(value, type_tag, scale=None):
    if type_tag in (D_Array, D_Struct):
        raise ProtocolError('复合写入应逐项指定类型和值')
    if scale is not None:
        with localcontext() as context:
            context.prec = 80
            number = Decimal(str(value)).scaleb(-int(scale))
        if type_tag in _INTS:
            if number != number.to_integral_value():
                raise ProtocolError('数值无法按指定倍率无损编码')
            value = int(number)
        else:
            value = float(number)
    encode_data(type_tag, value)
    return type_tag, value


def dar_reason(dar):
    return DAR.get(dar, f'未定义拒绝码{dar}')

# 下列为记录结果的字段投影，APDU 解码统一由 decode_response 完成。
def record_head(ud):
    result = decode_response(ud)
    if result.get('kind') != 3 or result.get('dar') is not None:
        return None
    return [int(oad,16) for oad in result['columns']],len(result['rows']),result['row_offset']

def record_rows(ud):
    result = decode_response(ud)
    if result.get('kind') != 3 or result.get('dar') is not None:
        return None
    return [{int(oad,16):item[1] for oad,item in row.items()} for row in result['rows']]

def dar_from_ud(ud):
    return decode_response(ud).get('dar')

def ud_record_count(ud):
    result = decode_response(ud)
    return len(result['rows']) if 'rows' in result and 'dar' not in result else None


# 9. ESAM指令与HSM适配；不内置密钥，不绕过认证。
_HSM_SIGNATURES = {
    'ConnectDevice': ('ttt', ()),
    'CloseDevice': ('', ()),
    'Obj_Meter_GetRandHost': ('', (32,)),
    'Obj_Meter_InitSession': ('isss', (64, 2000, 20)),
    'Obj_Meter_VerifySession': ('issss', (354,)),
    'Obj_Meter_GetSessionData': ('issis', (8, 100, 4000, 8)),
    'Obj_Meter_VerifyReadData': ('iissss', (2000,)),
    'Obj_Meter_VerifyMeterData': ('iissss', (4000,)),
    'Obj_Meter_VerifyReportData': ('iissss', (4000, 100)),
    'Obj_Meter_GetResponseData': ('iisss', (8, 100, 4000, 8)),
    'Obj_Meter_GetGrpBrdCstData': ('iissss', (8, 100, 4000, 8)),
    'Obj_Meter_SetESAMData': ('iisssss', (8, 100, 4000, 8)),
    'Obj_Meter_GetPurseData': ('issis', (8, 200, 4000, 8)),
    'Obj_Meter_GetTrmKeyData': ('issss', (8, 200, 4000, 8)),
    'Obj_Meter_EncForCompare': ('isssss', (4000,)),
    'Obj_Meter_InfraredRand': ('', (16,)),
    'Obj_Meter_InfraredAuth': ('isssss', (16,)),
    'Obj_Meter_InitTrmKeyData': ('issss', (8, 200, 4000, 8)),
    'Obj_Meter_GetMeterSetData': ('isss', (8, 100, 4000, 8)),
    'Obj_Terminal_InitSession': ('issss', (32, 64, 128)),
    'Obj_Terminal_VerifySession': ('isssss', (354,)),
    'Obj_Terminal_VerifyReadData': ('iissss', (4000,)),
    'Obj_Terminal_VerifyReportData': ('iissss', (4000, 128)),
    'Obj_Terminal_GetResponseData': ('iisss', (8, 100, 4000, 8)),
    'Obj_Terminal_GetSessionData': ('issis', (8, 100, 8000, 8)),
    'Obj_Terminal_VerifyTerminalData': ('iissss', (6000,)),
    'Obj_Terminal_GetGrpBrdCstData': ('iissss', (8, 100, 1000, 8)),
    'Obj_Terminal_GetTrmKeyData': ('issss', (8, 100, 4000, 8)),
    'Obj_Terminal_InitTrmKeyData': ('issss', (8, 100, 4000, 8)),
    'Obj_Terminal_GetCACertificateData': ('isss', (8, 100, 4000, 8)),
}
_HSM_WORKER = r'''
import ctypes, json, os, sys
try:
    directory = os.add_dll_directory(os.path.dirname(sys.argv[1]))
    library = ctypes.WinDLL(sys.argv[1])
    signatures = json.loads(sys.argv[2])
    print(json.dumps({'ready': True, 'exports': [name for name in signatures if hasattr(library, name)]}), flush=True)
    for line in sys.stdin:
        try:
            message = json.loads(line)
            name, values = message['name'], message['args']
            kinds, sizes = signatures[name]
            if len(values) != len(kinds):
                raise ValueError('SDK input count')
            function = getattr(library, name)
            function.argtypes = [ctypes.c_int if kind == 'i' else ctypes.c_char_p for kind in kinds] + [ctypes.POINTER(ctypes.c_char)] * len(sizes)
            function.restype = ctypes.c_int
            inputs = [int(value) if kind == 'i' else value.encode('ascii') for kind, value in zip(kinds, values)]
            outputs = [ctypes.create_string_buffer(size + 1) for size in sizes]
            status = function(*inputs, *outputs)
            result = {'status': status, 'outputs': [buffer.raw.rstrip(b'\0').decode('ascii') for buffer in outputs] if status == 0 else []}
        except Exception as error:
            result = {'error': str(error)}
        print(json.dumps(result), flush=True)
except Exception as error:
    print(json.dumps({'error': str(error)}), flush=True)
'''

def esam_lrc(data):
    result = 0xFF
    for byte in data:
        result ^= byte
    return result


def encode_esam_command(cla, ins, p1=0, p2=0, data=b''):
    data = bytes(data)
    body = bytes([cla, ins, p1, p2]) + len(data).to_bytes(2, 'big') + data
    return b'\x55' + body + bytes([esam_lrc(body)])


def decode_esam_response(raw):
    raw = bytes(raw)
    if len(raw) < 6 or raw[0] != 0x55:
        raise ProtocolError('ESAM应答帧头或长度错误')
    size = int.from_bytes(raw[3:5], 'big')
    if len(raw) != size + 6 or esam_lrc(raw[1:]) != 0:
        raise ProtocolError('ESAM应答长度或LRC错误')
    status = int.from_bytes(raw[1:3], 'big')
    if status != 0x9000:
        raise SecurityError(f'ESAM拒绝执行，SW={status:04X}', status)
    return raw[5:-1]


class Esam:
    def __init__(self, exchange):
        if not callable(exchange):
            raise TypeError('ESAM需要实际硬件收发函数')
        self.exchange = exchange
        self._lock = threading.RLock()

    def command(self, cla, ins, p1=0, p2=0, data=b''):
        with self._lock:
            return decode_esam_response(self.exchange(encode_esam_command(cla, ins, p1, p2, data)))

    def random(self, size=16):
        if size not in (4, 8, 16):
            raise ProtocolError('ESAM随机数长度应为4、8、16')
        return _fixed(self.command(0x80, 4, p2=size), size)

    def external_authenticate(self, key, cipher):
        result = self.command(0x80, 6, p2=key, data=_fixed(cipher, 8))
        if result:
            raise ProtocolError('ESAM外部认证返回多余数据')
        return True

    def internal_authenticate(self, key, random, factors=b''):
        factors = self._factors(factors)
        if len(random) not in (4, 8, 16):
            raise ProtocolError('内部认证随机数长度应为4、8、16')
        return _fixed(self.command(0x80, 8, len(factors), key, factors + bytes(random)), 8)

    @staticmethod
    def _factors(value):
        value = bytes(value)
        if len(value) % 8 or len(value) > 56:
            raise ProtocolError('ESAM分散因子须为0～7组8字节')
        return value

    def _crypt(self, ins, key, data, factors, iv):
        factors = self._factors(factors)
        external = not isinstance(iv, int)
        iv_data = _fixed(iv, 16) if external else bytes([iv])
        return self.command(0x80, ins, len(factors) | (0x80 if external else 0), key, factors + iv_data + bytes(data))

    def encrypt(self, key, data, factors=b'', iv=0):
        return self._crypt(0x0A, key, data, factors, iv)

    def decrypt(self, key, data, factors=b'', iv=0):
        return self._crypt(0x0C, key, data, factors, iv)

    def mac(self, key, data, factors=b'', iv=0):
        if not 0 <= key < 128:
            raise ProtocolError('MAC计算密钥ID应小于128')
        return _fixed(self._crypt(0x0E, key, data, factors, iv), 4)

    def verify(self, key, data, mac, factors=b'', iv=0):
        if not 0 <= key < 128:
            raise ProtocolError('MAC验证密钥ID应小于128')
        result = self._crypt(0x0E, key | 0x80, bytes(data) + _fixed(mac, 4), factors, iv)
        if result:
            raise ProtocolError('ESAM验证MAC返回多余数据')
        return True

    def decrypt_verify(self, key, data, mac, factors=b'', iv=0):
        return self._crypt(0x12, key, bytes(data) + _fixed(mac, 4), factors, iv)

    def negotiate(self, cipher, mac, terminal=False, *, authentication='symmetric'):
        if authentication == 'signature':
            result = self.command(0x80, 2, data=bytes(cipher) + bytes(mac))
            if len(result) <= 48:
                raise ProtocolError('签名认证应答缺少48字节服务器随机数或签名')
            return result[:48], result[48:]
        if authentication != 'symmetric':
            raise ValueError('ESAM认证方式应为symmetric或signature')
        return _fixed(self.command(0x82 if terminal else 0x81, 2, data=_fixed(cipher, 32) + _fixed(mac, 4)), 68)

    def session_data(self, data, input_format, output_format, terminal=False):
        return self.command(0x82 if terminal else 0x81, 0x24 if terminal else 0x1C,
                            input_format, output_format, data)

    def report_mac(self, data):
        result = _fixed(self.command(0x80, 0x14, 1, 3, data), 16)
        return result[:12], result[12:]


class SecurityContext:
    def __init__(self, provider=None, *, mode='plain', verification='rn', sid=None, random_size=16):
        if mode not in ('plain', 'plain_mac', 'cipher', 'cipher_mac'):
            raise ValueError('安全模式应为plain、plain_mac、cipher、cipher_mac')
        if verification not in ('rn', 'rn_mac', 'sid', 'sid_mac'):
            raise ValueError('安全验证方式应为rn、rn_mac、sid、sid_mac')
        if random_size not in (4, 8, 16):
            raise ValueError('随机数长度应为4、8、16')
        self.provider, self.mode, self.verification, self.sid = provider, mode, verification, sid
        self.random_size, self.authenticated = random_size, False
        self._factor = None
        self._lock = threading.RLock()

    def _call(self, name, *args):
        method = getattr(self.provider, name, None)
        if not callable(method):
            raise SecurityError(f'安全后端缺少{name}，无法执行{self.mode}/{self.verification}')
        return method(*args)

    def connect_request(self, connection):
        self.reset()
        return self._call('connect_request', dict(connection))

    def reset(self):
        self.authenticated, self._factor = False, None
        reset = getattr(self.provider, 'reset', None)
        if callable(reset):
            reset()

    def connect_response(self, response):
        if response['result']:
            raise SecurityError(f'连接认证被拒绝，结果={response["result"]}', response['result'])
        if self._call('connect_response', response) is not True:
            raise SecurityError('安全后端未确认服务器认证')
        self.authenticated = True

    def protect(self, apdu, address=None):
        method = getattr(self.provider, 'protect', None)
        if callable(method):
            return method(bytes(apdu), self.mode, self.verification, self.authenticated, address=address)
        if address is not None and decode_address(address)['address_type'] in (2, 3):
            # 组播使用地址分散因子和广播序列号，普通会话MAC不能替代。
            return self._call('protect_group', bytes(apdu), self.mode, self.verification, address)
        sid_mode = self.verification.startswith('sid')
        if sid_mode and not self.authenticated:
            raise SecurityError('SID安全传输需要先完成连接认证')
        self._factor = self.sid if sid_mode else secrets.token_bytes(self.random_size)
        if self._factor is None:
            raise SecurityError('SID验证需要安全标识')
        payload = bytes(apdu)
        if self.mode.startswith('cipher'):
            payload = bytes(self._call('encrypt', payload, self._factor))
        if self.verification.endswith('mac'):
            mac = bytes(self._call('mac', payload, self._factor))
            verification = (0 if sid_mode else 2, (self._factor, mac))
        else:
            verification = (3 if sid_mode else 1, self._factor)
        if self.mode.endswith('mac') and not self.verification.endswith('mac'):
            raise SecurityError('带MAC的安全模式需要请求MAC验证字段')
        return _security_encode(0x10, dict(choice=int(self.mode.startswith('cipher')), payload=payload, verification=verification))

    def unprotect(self, result):
        if result['service_code'] != 0x90:
            raise SecurityError('安全事务收到明文服务应答')
        if 'dar' in result:
            raise ReadError(dar_reason(result['dar']), result['dar'])
        method = getattr(self.provider, 'unprotect', None)
        if callable(method):
            return method(result, self.mode, self.verification, self.authenticated)
        payload, mac = result['payload'], result.get('verification')
        if self.mode.endswith('mac') and mac is None:
            raise SecurityError('安全应答缺少MAC')
        if mac is not None and self._call('verify', payload, mac, self._factor) is not True:
            raise SecurityError('安全应答MAC验证失败')
        if result['choice'] == 1:
            payload = bytes(self._call('decrypt', payload, self._factor))
        return payload

    def unprotect_report(self, request):
        if request['service_code'] != 0x10:
            raise SecurityError('受保护上报需要SecurityRequest')
        method = getattr(self.provider, 'unprotect_report', None)
        if callable(method):
            return method(request)
        kind, args = request['verification']
        if kind != 2:
            raise SecurityError('主动上报验证需要RN_MAC')
        factor, mac = args
        payload = request['payload']
        if self._call('verify', payload, mac, factor) is not True:
            raise SecurityError('主动上报MAC验证失败')
        if request['choice']:
            payload = bytes(self._call('decrypt', payload, factor))
        return payload, dict(random=factor)

    def protect_ack(self, apdu, report):
        method = getattr(self.provider, 'protect_ack', None)
        if callable(method):
            return method(bytes(apdu), report)
        mac = self._call('mac', bytes(apdu), report['security_factor']['random'])
        return _security_encode(0x90, dict(choice=0, payload=bytes(apdu), verification=mac))


# SDK参数类型和输出缓冲区长度来自本机DL69845Pro的P/Invoke接口。

class Hsm:
    def __init__(self, dll, esam_id, *, key_state=0, counter=0, broadcast_counter=0, flag=1, python=None,
                 timeout=30, authentication='symmetric', master_certificate=b'', server_certificate=b'',
                 meter_number=None, task_type=3, endpoint=None):
        self.dll = str(Path(dll).resolve())
        self.esam_id = _fixed(bytes.fromhex(esam_id) if isinstance(esam_id, str) else esam_id, 8)
        self.key_state, self.counter, self.flag = key_state, counter, flag
        self.broadcast_counter = broadcast_counter
        if authentication not in ('symmetric', 'signature'):
            raise ValueError('HSM认证方式应为symmetric或signature')
        self.authentication = authentication
        self.master_certificate, self.server_certificate = (
            bytes.fromhex(item) if isinstance(item, str) else bytes(item)
            for item in (master_certificate, server_certificate))
        self.meter_number = (bytes.fromhex(meter_number) if isinstance(meter_number, str)
                             else bytes(meter_number) if meter_number is not None else None)
        self.task_type = task_type
        if (not 0 <= counter < 1 << 32 or not 0 <= broadcast_counter < 1 << 32
                or not 0 <= flag <= 255 or timeout <= 0):
            raise ValueError('HSM计数器、标志或超时无效')
        self.python = str(python or os.environ.get('P698_HSM_PYTHON') or self._python_for_dll())
        self.timeout, self._process, self._reader = timeout, None, None
        # 网络加密机的地址、端口、连接超时按SDK文本参数传入；本地USB后端可省略。
        if endpoint is not None and (len(endpoint) != 3 or not str(endpoint[0])
                                    or not 1 <= int(endpoint[1]) <= 65535 or float(endpoint[2]) <= 0):
            raise ValueError('加密机endpoint应为(地址, 端口, 连接超时)')
        self.endpoint = tuple(str(item) for item in endpoint) if endpoint is not None else None
        self._device_connected = False
        self._lock = threading.RLock()
        self.session_key = self.host_random = None
        self._read_random = None
        self.exports = ()

    def _python_for_dll(self):
        path = Path(self.dll)
        if path.is_file():
            with path.open('rb') as file:
                header = file.read(64)
                if header[:2] == b'MZ' and len(header) == 64:
                    file.seek(int.from_bytes(header[60:64], 'little'))
                    pe = file.read(6)
                    if pe[:4] == b'PE\0\0' and pe[4:] == b'\x4C\x01' and struct.calcsize('P') == 8:
                        runtime = Path(sys.prefix) / 'hsm-win32' / 'python.exe'
                        if runtime.is_file():
                            return runtime
                        raise SecurityError('32位SDK需要32位Python运行时；当前环境未安装')
        return sys.executable

    def open(self):
        with self._lock:
            if self._process is not None:
                return self
            if not Path(self.dll).is_file():
                raise SecurityError('加密机SDK DLL不存在')
            self._reader = ThreadPoolExecutor(max_workers=1)
            try:
                self._process = subprocess.Popen(
                    [self.python, '-u', '-c', _HSM_WORKER, self.dll, json.dumps(_HSM_SIGNATURES)],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, encoding='utf-8', creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                result = self._receive()
                if result.get('ready') is not True:
                    raise SecurityError(f'加密机SDK加载失败: {result.get("error", "无应答")}')
                self.exports = tuple(result['exports'])
                if self.endpoint is not None:
                    self.call('ConnectDevice', *self.endpoint)
                    self._device_connected = True
            except BaseException as error:
                try:
                    self.close()
                except Exception as cleanup_error:
                    error.add_note(f'加密机清理失败: {cleanup_error}')
                raise
            return self

    def _receive(self):
        future = self._reader.submit(self._process.stdout.readline)
        try:
            line = future.result(timeout=self.timeout)
            if not line:
                raise SecurityError('加密机进程已退出；检查Python和SDK位数及依赖')
            result = json.loads(line)
            if not isinstance(result, dict):
                raise ValueError('SDK结果应为对象')
            return result
        except FutureTimeout:
            error = SecurityError('加密机调用超时')
        except ValueError:
            error = SecurityError('加密机进程返回格式错误')
        except (SecurityError, OSError) as failure:
            error = failure
        self._device_connected = False  # 通道已失效，退出时跳过再次调用SDK。
        try:
            self.close()
        except Exception as cleanup_error:
            error.add_note(f'加密机清理失败: {cleanup_error}')
        raise error from None

    def close(self):
        with self._lock:
            errors = []
            if self._device_connected:
                self._device_connected = False
                try:
                    self.call('CloseDevice')
                except Exception as error:
                    errors.append(error)
            process, self._process = self._process, None
            reader, self._reader = self._reader, None
            self.exports = ()
            if process is not None:
                for operation in (process.kill, lambda: process.wait(timeout=5)):
                    try:
                        operation()
                    except Exception as error:
                        errors.append(error)
            if reader is not None:
                try:
                    reader.shutdown(wait=False, cancel_futures=True)
                except Exception as error:
                    errors.append(error)
            if process is not None:
                for pipe in (process.stdin, process.stdout):
                    if pipe is not None:
                        try:
                            pipe.close()
                        except Exception as error:
                            errors.append(error)
            self.reset()
            if errors:
                for error in errors[1:]:
                    errors[0].add_note(str(error))
                raise errors[0]

    def reset(self):
        self.session_key = self.host_random = self._read_random = None

    def _name(self, operation):
        return ('Obj_Terminal_' if self.authentication == 'signature' else 'Obj_Meter_') + operation

    def __enter__(self):
        return self.open()

    def __exit__(self, exc_type, error, traceback):
        try:
            self.close()
        except Exception as cleanup_error:
            if error is None:
                raise
            error.add_note(f'加密机清理失败: {cleanup_error}')

    def call(self, name, *args):
        kinds, buffers = _HSM_SIGNATURES[name]
        if len(args) != len(kinds):
            raise TypeError(f'{name}参数数量错误')
        values = []
        for kind, value in zip(kinds, args):
            if kind == 'i':
                if not isinstance(value, int) or not -(1 << 31) <= value < 1 << 31:
                    raise ProtocolError('SDK整数参数超出32位范围')
                values.append(value)
            elif kind == 't':
                text = str(value)
                if '\x00' in text:
                    raise ProtocolError('SDK文本参数含NUL')
                text.encode('ascii')
                values.append(text)
            else:
                data = bytes.fromhex(value) if isinstance(value, str) else bytes(value)
                # 仅限制会扩展到输出缓冲区的数据参数；证书、密钥和表号各有独立格式。
                operation = name.split('_', 2)[-1]
                payload_index = {'GetSessionData':4, 'GetResponseData':4, 'GetGrpBrdCstData':5,
                                 'SetESAMData':6, 'GetPurseData':4, 'GetMeterSetData':3,
                                 'VerifyReadData':4, 'VerifyMeterData':4,
                                 'VerifyTerminalData':4, 'VerifyReportData':4}.get(operation)
                if len(values) == payload_index:
                    overhead = 32 if operation.startswith('Get') or operation == 'SetESAMData' else 0
                    if len(data) > max(buffers) // 2 - overhead:
                        raise ProtocolError(f'{name}数据超过SDK单次缓冲区容量')
                values.append(data.hex().upper())
        with self._lock:
            self.open()
            if name not in self.exports:
                raise SecurityError(f'当前SDK未导出{name}')
            self._process.stdin.write(json.dumps(dict(name=name, args=values)) + '\n')
            self._process.stdin.flush()
            result = self._receive()
            if 'error' in result:
                raise SecurityError(f'{name}调用失败: {result["error"]}')
            status = result.get('status')
            if not isinstance(status, int):
                raise SecurityError(f'{name}缺少SDK返回码')
            if status:
                raise SecurityError(f'{name}加密机返回错误={status}', status)
            try:
                outputs = result['outputs']
                if len(outputs) != len(buffers):
                    raise ValueError('SDK输出数量错误')
                values = tuple(bytes.fromhex(value) for value in outputs)
                if any(len(value) * 2 > size for value, size in zip(values, buffers)):
                    raise ValueError('SDK输出超过缓冲区容量')
                return values
            except (KeyError, TypeError, ValueError):
                raise SecurityError(f'{name}返回的输出数量、长度或十六进制无效') from None

    def connect_request(self, connection):
        self.session_key = None
        args = (self.key_state, self.esam_id, self.counter.to_bytes(4, 'big'), bytes([self.flag]))
        if self.authentication == 'signature':
            args += (self.master_certificate,)
        random, cipher, mac = self.call(self._name('InitSession'), *args)
        self.host_random = random
        connection['authentication'] = (3 if self.authentication == 'signature' else 2, (cipher, mac))
        return connection

    def connect_response(self, response):
        auth = response.get('authentication')
        if response.get('result') != 0 or auth is None or self.host_random is None:
            raise SecurityError('连接认证应答缺少服务器认证数据')
        args = (self.key_state, self.esam_id, self.host_random, auth[0], auth[1])
        if self.authentication == 'signature':
            args += (self.server_certificate,)
        key, = self.call(self._name('VerifySession'), *args)
        if not key:
            raise SecurityError('加密机没有返回会话密钥')
        self.session_key = key
        return True

    def protect(self, apdu, mode, verification, authenticated, address=None):
        if address is not None and decode_address(address)['address_type'] in (2, 3):
            return self.protect_group(apdu, mode, verification, address)
        if mode == 'plain' and verification == 'rn':
            random = secrets.token_bytes(16) if self.authentication == 'signature' else self.call('Obj_Meter_GetRandHost')[0]
            self._read_random = _fixed(random, 16)
            return _security_encode(0x10, dict(choice=0, payload=apdu, verification=(1, random)))
        if not authenticated or self.session_key is None:
            raise SecurityError('加密机安全传输需要先完成连接认证')
        if verification == 'rn':
            raise SecurityError('RN请求用于明文读取；密文请求使用SID或SID_MAC')
        operation = {'rn_mac': 1, 'sid': 2, 'sid_mac': 3}[verification]
        # SDK对普通GET/SET/ACTION的明文请求使用模式1，SID字段仍按调用方选择编码。
        if not mode.startswith('cipher') and apdu[0] in (5, 6, 7):
            operation = 1
        sid, attach, cipher, mac = self.call(self._name('GetSessionData'), operation,
            self.esam_id, self.session_key, self.task_type, apdu)
        self._read_random = None
        factor = (int.from_bytes(_fixed(sid, 4), 'big'), attach)
        if verification == 'rn_mac':
            if not self.host_random:
                raise SecurityError('RN_MAC请求缺少认证时生成的主站随机数')
            verified = (2, (self.host_random, _fixed(mac, 4)))
        else:
            verified = (0, (factor, _fixed(mac, 4))) if verification == 'sid_mac' else (3, factor)
        return _security_encode(0x10, dict(choice=int(mode.startswith('cipher')),
            payload=cipher if mode.startswith('cipher') else apdu, verification=verified))

    def protect_group(self, apdu, mode, verification, address):
        """使用SDK的地址分散算法和广播序列号生成组播/广播安全APDU。"""
        target = decode_address(address)
        if target['address_type'] not in (2, 3) or verification != 'sid_mac':
            raise SecurityError('组播、广播安全传输使用SID_MAC和组地址或广播地址')
        server = target['server'][::-1]  # SDK地址分散因子使用显示顺序，链路地址为低字节在前。
        if len(server) > 8:
            raise SecurityError('SDK组播地址分散因子最长8字节')
        with self._lock:
            if self.broadcast_counter == 0xFFFFFFFF:
                raise SecurityError('广播通信序列号已耗尽')
            sequence = self.broadcast_counter + 1
            operation = 3 if mode.startswith('cipher') else 1
            sid, attach, data, mac = self.call(self._name('GetGrpBrdCstData'),
                self.key_state, operation, self.esam_id, server.rjust(8, b'\x00'),
                sequence.to_bytes(4, 'big'), bytes(apdu))
            result = _security_encode(0x10, dict(choice=int(mode.startswith('cipher')),
                payload=data, verification=(0, ((int.from_bytes(_fixed(sid, 4), 'big'), attach), _fixed(mac, 4)))))
            # 已生成的序列号不复用，发送失败同样保留，避免重放同一安全报文。
            self.broadcast_counter = sequence
            return result

    def unprotect(self, result, mode, verification, authenticated):
        choice, mac = result['choice'], result.get('verification')
        # 应答保护方式由服务器按对象权限决定，按实际CHOICE选择验签/解密操作。
        if mode.endswith('mac') and mac is None:
            raise SecurityError('安全应答缺少MAC')
        if choice == 0 and mac is None:
            return result['payload']
        operation = 3 if choice == 1 and mac is not None else 2 if choice == 1 else 1
        read = self._read_random is not None
        if not read and (not authenticated or self.session_key is None):
            raise SecurityError('安全应答缺少有效会话密钥')
        name = 'VerifyReadData' if read else 'VerifyTerminalData' if self.authentication == 'signature' else 'VerifyMeterData'
        data, = self.call(self._name(name),
            self.key_state, operation, self.esam_id,
            self._read_random if read else self.session_key, result['payload'], mac or b'')
        return result['payload'] if choice == 0 else data

    def unprotect_report(self, request):
        kind, factor = request['verification']
        if kind != 2:
            raise SecurityError('SDK主动上报验证需要RN_MAC')
        if self.meter_number is None:
            raise SecurityError('主动上报验证需要电能表编号')
        random, mac = factor
        mode = 3 if request['choice'] else 1
        data, counter = self.call(self._name('VerifyReportData'), self.key_state, mode,
                                 self.meter_number, random, request['payload'], mac)
        return (data if request['choice'] else request['payload']), dict(random=random, counter=counter)

    def protect_ack(self, apdu, report):
        factor = report['security_factor']
        if self.meter_number is None:
            raise SecurityError('上报确认需要认证会话中的电能表编号')
        sid, attach, data, mac = self.call(self._name('GetResponseData'), self.key_state,
                                         1, self.meter_number, factor['random'], apdu)
        return _security_encode(0x90, dict(choice=0, payload=apdu, verification=_fixed(mac, 4)))

