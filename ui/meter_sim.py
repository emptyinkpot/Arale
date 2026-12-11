"""抽象电表教学演示仿真引擎：单芯/双芯原型、模块内部微流程、698/645 深度逐字节与 AXDR 树解剖、6 套教学剧本。"""
from __future__ import annotations

from datetime import datetime, timedelta
import threading
from typing import Any, Dict, List, Optional, Tuple

from meterlib import p645, p698

MODULE_WORKFLOWS: Dict[str, List[Dict[str, str]]] = {
    "ports": [
        {"id": "p1", "title": "物理口收字节流", "cond": "RS485 / 红外 / 载波 / BLE 串口中断入队"},
        {"id": "p2", "title": "帧定界与超时判别", "cond": "捕获 0x68 起始与字节间隔超时"},
        {"id": "p3", "title": "提交协议分发器", "cond": "置位收帧标志交给协议层解析"},
        {"id": "p4", "title": "上行主动上报轮询", "cond": "载波/无线口空闲时发送 0x88 上报帧"},
    ],
    "comm_bus": [
        {"id": "c1", "title": "同口双协议识别", "cond": "区分 DL/T645 与 DL/T698.45 帧结构"},
        {"id": "c2", "title": "链路校验 HCS/FCS", "cond": "核对 CRC-16/X.25 或 645 累加和 CS"},
        {"id": "c3", "title": "地址与逻辑路由", "cond": "核对表号并按逻辑地址(0/1/扩展)分派"},
        {"id": "c4", "title": "提取服务与 OAD/RSD", "cond": "拆出 GET/SET/ACTION、选行 RSD 与选列 RCSD"},
        {"id": "c5", "title": "AXDR 编码组帧应答", "cond": "附加 FollowReport、TimeTag 与 FCS 回传"},
    ],
    "esam": [
        {"id": "e1", "title": "识别 SECURITY 安全壳", "cond": "判断外层是否为 0x10 安全传输封装"},
        {"id": "e2", "title": "核验权限模式", "cond": "公开读明文放行；写/动作检查厂内态或 ESAM MAC"},
        {"id": "e3", "title": "校验 TimeTag 超时", "cond": "核对主站发送时刻与允许延时窗口"},
        {"id": "e4", "title": "门禁放行或拒答", "cond": "授权通过进入业务层，否则直接返回 DAR=33"},
    ],
    "clock_rate": [
        {"id": "r1", "title": "读取实时 RTC 时钟", "cond": "获取年-月-日-时-分-秒与星期"},
        {"id": "r2", "title": "1级：判公共假日 (4011)", "cond": "命中假日则优先引用假日时段表"},
        {"id": "r3", "title": "2级：判周休日 (4012/4013)", "cond": "命中周休日特征字则采用周休日时段表"},
        {"id": "r4", "title": "3级：查年时区表 (4014)", "cond": "按月日区间定位当前生效日时段表号"},
        {"id": "r5", "title": "查日时段表 (4016)", "cond": "按时分落点输出当前费率号 T1~T4/T12"},
        {"id": "r6", "title": "约定切换点自动切套", "cond": "到达 4008/4009 切换时刻自动启用备用套"},
    ],
    "freeze_mgr": [
        {"id": "f1", "title": "检测周期/切套/动作边界", "cond": "分钟/整点/日/结算/月/96区间/瞬时动作"},
        {"id": "f2", "title": "查冻结关联配置 (50xx0300)", "cond": "读取本类冻结需要抓取的全部 OAD 与深度"},
        {"id": "f3", "title": "抓取瞬时快照打包", "cond": "锁定序号、冻结时标与全部关联对象值"},
        {"id": "f4", "title": "写循环队列指针", "cond": "满存储深度自动覆盖最旧记录"},
        {"id": "f5", "title": "异步落盘与停电补冻", "cond": "EEPROM 缓冲异步同步 Flash，上电补齐缺口"},
    ],
    "event_mgr": [
        {"id": "v1", "title": "监测越限或状态翻转", "cond": "端子超温/过流/掉电/开盖/拉合闸"},
        {"id": "v2", "title": "防抖延时判定", "cond": "持续满足延时阈值才确认事件发生，防毛刺误报"},
        {"id": "v3", "title": "锁存发生时刻与关联电量", "cond": "记录事件序号、发生/结束时间及冻结电量"},
        {"id": "v4", "title": "写入事件循环区", "cond": "更新累计次数并持久化保存"},
        {"id": "v5", "title": "触发 698 主动上报 (0x88)", "cond": "查上报允许字，未收到主站确认最多重试 3 次"},
    ],
    "storage": [
        {"id": "s1", "title": "RAM 关键区周期 CRC 校验", "cond": "防干扰篡改，异常时从非易失区自动恢复"},
        {"id": "s2", "title": "热数据与电量写 EEPROM", "cond": "高频变动电量、参数实时入 EEPROM"},
        {"id": "s3", "title": "大批量记录同步至 Flash", "cond": "冻结曲线与事件台账异步块写 Flash"},
        {"id": "s4", "title": "掉电瞬间抢存尾数", "cond": "检测到欠压掉电立即保存未落盘 RAM 电量"},
    ],
    "metering": [
        {"id": "m1", "title": "采样电网瞬时 U / I / PF", "cond": "计量前端高频采集有效值与有功/无功功率"},
        {"id": "m2", "title": "功率积分输出能量脉冲", "cond": "按 P·Δt 积分累加微电量尾数"},
        {"id": "m3", "title": "按当前费率号分槽累计", "cond": "同步累加总槽 (01) 与对应费率槽 (T1~T4)"},
        {"id": "m4", "title": "满 1kWh 触发度电赋码", "cond": "生成绿码计数并记入 3087 事件"},
        {"id": "m5", "title": "周期校表寄存器自检", "cond": "校验增益/相位寄存器一致性，防计量失准"},
    ],
    "temp_adc": [
        {"id": "t1", "title": "采样端子传感器与电池 ADC", "cond": "经 I2C/NTC 读端子温度及外置电池电压"},
        {"id": "t2", "title": "查温补修正系数", "cond": "按出厂校准参数补偿真实端子温度"},
        {"id": "t3", "title": "判别超温门限 (≥75℃)", "cond": "触发限值 75℃ / 恢复回差 65℃ 防抖动"},
        {"id": "t4", "title": "置位告警并通知事件中心", "cond": "驱动 LCD 超温符号并触发 3032 报警事件"},
    ],
    "relay_lcd": [
        {"id": "l1", "title": "接收跳合闸或保电指令", "cond": "来自通信层已授权的 8000/8001 动作"},
        {"id": "l2", "title": "校验保电与允许条件", "cond": "保电状态禁止拉闸，防止误断重要负荷"},
        {"id": "l3", "title": "输出磁保持继电器脉冲", "cond": "驱动开关动作并切换供电回路"},
        {"id": "l4", "title": "延时回检触点实际状态", "cond": "状态与命令不符时记入 302B 误动作事件"},
        {"id": "l5", "title": "驱动 LCD 循显与告警符", "cond": "响应按键翻页、开盖检测并刷新图标"},
    ],
}

PROTOTYPES: Dict[str, Dict[str, Any]] = {
    "single_chip": {
        "id": "single_chip",
        "name": "单芯远程费控智能电表（含端子测温）",
        "tagline": "单主控 MCU + 独立计量芯片 + 端子测温/双存储/三路通信经典架构",
        "channels": [
            {"id": "CH485", "label": "RS485 通道", "desc": "主力本地抄表与参数配置口（9600bps 8E1）"},
            {"id": "CHHW", "label": "红外通道", "desc": "近距离非接触维护与掌机抄读口（1200bps）"},
            {"id": "CHZB", "label": "载波/无线通道", "desc": "上行集中器通信与事件主动上报通道"},
        ],
        "nodes": [
            {"id": "ports", "layer": 4, "title": "三路物理通信口", "sub": "红外 · RS485 · 载波", "role": "接收物理链路字节流、检测帧定界并维护接收缓存与发送超时；载波口支持事件主动上报。", "objects": ["F201 RS485", "F202 红外", "F209 载波"], "x": 40, "y": 24, "w": 250, "h": 72},
            {"id": "comm_bus", "layer": 4, "title": "698 / 645 协议分发器", "sub": "同口双协议识别与路由", "role": "同一串口自动识别 645 帧与 698 帧，校验 HCS/FCS/CS，解析 OAD/RSD/RCSD 并分发业务模块。", "objects": ["05 01/02/03 GET", "06 SET / 07 ACTION", "10 SECURITY"], "x": 340, "y": 24, "w": 270, "h": 72},
            {"id": "esam", "layer": 3, "title": "ESAM 安全与权限门禁", "sub": "安全壳 10/90 · 厂内门禁", "role": "管理对象读写权限：公开信息可明文读取，敏感校时/拉合闸需通过安全认证或厂内模式授权。", "objects": ["F100 安全模块", "10/90 安全传输", "TimeTag 校验"], "x": 660, "y": 24, "w": 240, "h": 72},
            {"id": "clock_rate", "layer": 2, "title": "时钟与两套费率引擎", "sub": "RTC · 三级费率优先级判定", "role": "按「公共假日 → 周休日 → 年时区 → 日时段」三级优先级输出当前费率号，并执行约定切套。", "objects": ["4000 表钟", "4011/4012 特殊日", "4014/4016 时区时段"], "x": 40, "y": 134, "w": 250, "h": 78},
            {"id": "freeze_mgr", "layer": 2, "title": "冻结与负荷记录中心", "sub": "瞬时/分钟/整点/日/月/96区间", "role": "按周期或约定切套时刻抓取关联对象快照，维护 96 区间电量及各类冻结循环台账。", "objects": ["5000 瞬时", "5002 分钟", "5004 日冻结", "500C 96区间"], "x": 340, "y": 134, "w": 270, "h": 78},
            {"id": "event_mgr", "layer": 2, "title": "事件记录与赋码中心", "sub": "防抖判定 · 主动上报 0x88", "role": "监测异常状态持续防抖延时，生成带发生/结束时刻与冻结电量的事件记录，并触发上行上报。", "objects": ["3005 过流", "301F/3020 拉合闸", "3032 端子超温", "3087 度电赋码"], "x": 660, "y": 134, "w": 240, "h": 78},
            {"id": "storage", "layer": 3, "title": "双级非易失存储", "sub": "RAM 校验 · EEPROM · Flash", "role": "RAM 关键数据定期校验防篡改；实时电量写 EEPROM，批量冻结与事件异步同步落盘至 Flash。", "objects": ["电量台账", "冻结循环区", "事件循环区"], "x": 340, "y": 248, "w": 270, "h": 74},
            {"id": "metering", "layer": 1, "title": "独立计量前端", "sub": "电压/电流/功率采样 · 电量脉冲", "role": "高频采集电网电压、电流、功率因数与功率，持续输出能量脉冲分槽累加并周期校验校表寄存器。", "objects": ["0010 正向有功", "2000 电压", "2001 电流", "2004 功率"], "x": 40, "y": 356, "w": 250, "h": 78},
            {"id": "temp_adc", "layer": 1, "title": "端子测温与电池监测", "sub": "I2C/NTC 端子温度 · ADC", "role": "实时采集进出线端子温度与电池电压，超过超温限值（75℃）经防抖延时后上报端子超温告警。", "objects": ["2010 端子温度", "3032 超温阈值/延时", "电池欠压监测"], "x": 340, "y": 356, "w": 270, "h": 78},
            {"id": "relay_lcd", "layer": 1, "title": "继电器与人机交互", "sub": "磁保持拉合闸 · LCD · 按键/开盖", "role": "执行拉合闸动作并周期回检触点防误动；驱动段码屏循显/键显，实时检测开盖与按键。", "objects": ["80008100 拉闸", "80008200 合闸", "301B 开盖检测"], "x": 660, "y": 356, "w": 240, "h": 78},
        ],
        "edges": [
            ["ports", "comm_bus", "UART 帧"],
            ["comm_bus", "esam", "权限校验"],
            ["comm_bus", "clock_rate", "校时/费率"],
            ["comm_bus", "freeze_mgr", "冻结读写"],
            ["comm_bus", "event_mgr", "事件/上报"],
            ["clock_rate", "freeze_mgr", "时标触发"],
            ["freeze_mgr", "storage", "异步落盘"],
            ["event_mgr", "storage", "事件存储"],
            ["metering", "storage", "电量累计"],
            ["metering", "event_mgr", "过流/失压"],
            ["temp_adc", "event_mgr", "超温判定"],
            ["relay_lcd", "event_mgr", "开盖/拉合闸"],
            ["comm_bus", "relay_lcd", "控制动作"],
        ],
        "loop_stages": [
            {"id": "adc", "title": "1. 模拟量与测温采样", "nodes": ["temp_adc"], "desc": "采集端子温度、芯片温度与电池电压，刷新告警标志与防抖计时。"},
            {"id": "vector", "title": "2. 定时业务调度", "nodes": ["clock_rate", "freeze_mgr", "event_mgr", "relay_lcd"], "desc": "依次执行报警判定、三级费率切换判定、冻结/结算判定、LCD 刷新与继电器/开盖巡检。"},
            {"id": "comm1", "title": "3. 通信与电量高优穿插", "nodes": ["ports", "comm_bus", "esam", "storage"], "desc": "穿插处理电量累计、645/698 报文收发、EEPROM/Flash 异步同步及载波主动上报，保证串口响应不卡顿。"},
            {"id": "selfchk", "title": "4. 周期自检与防篡改", "nodes": ["storage", "clock_rate"], "desc": "秒级核对 RAM 电量、特征字、通信地址与温度系数 CRC，发现异常自动从非易失存储恢复。"},
            {"id": "energy", "title": "5. 计量前端读数与越限判断", "nodes": ["metering", "event_mgr"], "desc": "校验计量芯片校表寄存器，读取瞬时 U/I/P 数值并判别过流、欠压与掉电休眠。"},
        ],
    },
    "dual_chip": {
        "id": "dual_chip",
        "name": "双芯物联智能电表（管理芯 + 计量芯）",
        "tagline": "法制计量芯与物联管理芯硬件隔离，经内部串口桥接同步与扩展模组协作",
        "channels": [
            {"id": "CH485", "label": "RS485 通道", "desc": "管理芯外部主通信口，可按逻辑地址路由至计量芯"},
            {"id": "CHZB", "label": "载波/无线通道", "desc": "通信模组上行与事件主动上报通道"},
            {"id": "BLE", "label": "BLE 蓝牙通道", "desc": "近场无线抄表、参数调试与检定脉冲通道"},
        ],
        "nodes": [
            {"id": "ports", "layer": 4, "title": "外部多模通信口", "sub": "RS485 · 载波 · BLE 蓝牙", "role": "面向外部主站与手持终端的通信入口，支持蓝牙广播、多速率 485 与载波接入。", "objects": ["F201 RS485", "F209 载波", "F20B 蓝牙"], "x": 40, "y": 24, "w": 250, "h": 72},
            {"id": "comm_bus", "layer": 4, "title": "管理芯协议与路由桥", "sub": "698/645 解析 · 逻辑地址转发", "role": "按 AF 逻辑地址区分本地管理芯（逻辑 0）、内部计量芯（逻辑 1）与扩展模组，实现透明路由转发。", "objects": ["逻辑0 管理芯", "逻辑1 计量芯", "4400 对象目录"], "x": 340, "y": 24, "w": 270, "h": 72},
            {"id": "esam", "layer": 3, "title": "安全认证与厂内门禁", "sub": "ESAM 安全壳 · 645 厂内态", "role": "统一保护管理芯敏感参数修改、清零与费控拉合闸，区分厂内调试态与运行加密态。", "objects": ["F100 ESAM", "10/90 安全壳", "645 0x1F 厂内"], "x": 660, "y": 24, "w": 240, "h": 72},
            {"id": "clock_rate", "layer": 2, "title": "双芯校时与 12 费率", "sub": "管理芯↔计量芯同步 · T1~T12", "role": "管理芯与计量芯各自维护表钟并周期同步，支持最多 12 费率槽与两套年时区/日时段切换。", "objects": ["4000 双芯表钟", "4014/4016 费率表"], "x": 40, "y": 134, "w": 250, "h": 78},
            {"id": "freeze_mgr", "layer": 2, "title": "管理芯 11 类冻结中心", "sub": "全量冻结配置与补冻", "role": "维护瞬时/分钟/小时/日/结算/月/切换/阶梯等 11 类冻结配置（50xx0300）与历史记录。", "objects": ["5000~5011 冻结", "50xx0300 关联配置"], "x": 340, "y": 134, "w": 270, "h": 78},
            {"id": "event_mgr", "layer": 2, "title": "事件记录与清零管理", "sub": "过流/零线异常/拉合闸/清零", "role": "记录保护类与普通类事件，支持分项清零、事件总清及电表清零后的全量状态审计。", "objects": ["3005 过流", "3040 零线异常", "430003/05 清零"], "x": 660, "y": 134, "w": 240, "h": 78},
            {"id": "storage", "layer": 3, "title": "管理芯外存与双芯镜像", "sub": "电量镜像 · 历史曲线库", "role": "管理芯周期从计量芯拉取 4 位电量 + 尾数合成 6 位高精度电量镜像并落盘外存。", "objects": ["4位+尾数=6位", "双芯一致性比对"], "x": 340, "y": 248, "w": 270, "h": 74},
            {"id": "metering", "layer": 1, "title": "独立法制计量芯", "sub": "逻辑地址 1 · 6 位高精度电量", "role": "固件独立运行与法制固化，专注高精度计量、独立表钟与分钟冻结基准，不参与复杂通信业务。", "objects": ["00100801 6位电量", "独立 RTC", "UARTM 桥接"], "x": 40, "y": 356, "w": 250, "h": 78},
            {"id": "temp_adc", "layer": 1, "title": "扩展模组总线", "sub": "4031 模组管理 · 测温/物联扩展", "role": "通过标准化模组总线挂载端子测温、拓扑识别、光伏控制等扩展功能模组，支持热插拔变更上报。", "objects": ["4031 模组清单", "3030 模组变更事件"], "x": 340, "y": 356, "w": 270, "h": 78},
            {"id": "relay_lcd", "layer": 1, "title": "继电器与人机交互", "sub": "拉合闸 · 误动监测 · LCD", "role": "接收管理芯跳合闸与保电指令，监测负荷开关误动作（302B）并驱动液晶显示。", "objects": ["800081/82 跳合闸", "8001 保电", "302B 误动作"], "x": 660, "y": 356, "w": 240, "h": 78},
        ],
        "edges": [
            ["ports", "comm_bus", "698/BLE 帧"],
            ["comm_bus", "esam", "安全门禁"],
            ["comm_bus", "clock_rate", "双芯校时"],
            ["comm_bus", "freeze_mgr", "冻结服务"],
            ["comm_bus", "event_mgr", "事件/清零"],
            ["comm_bus", "metering", "逻辑1路由"],
            ["metering", "storage", "电量镜像"],
            ["metering", "clock_rate", "表钟同步"],
            ["temp_adc", "comm_bus", "模组总线"],
            ["temp_adc", "event_mgr", "模组变更/告警"],
            ["freeze_mgr", "storage", "历史落盘"],
            ["event_mgr", "storage", "事件存储"],
            ["comm_bus", "relay_lcd", "费控动作"],
        ],
        "loop_stages": [
            {"id": "bridge", "title": "1. 双芯内部桥接同步", "nodes": ["metering", "storage", "clock_rate"], "desc": "管理芯通过内部串行桥读取计量芯 6 位高精度电量与表钟，更新本地镜像并检查双芯时间偏差。"},
            {"id": "biz", "title": "2. 管理芯定时业务调度", "nodes": ["clock_rate", "freeze_mgr", "event_mgr", "relay_lcd"], "desc": "执行费率时段切套、11 类冻结触发、事件判定、LCD 刷新与继电器误动作检测。"},
            {"id": "route", "title": "3. 多口协议解析与路由转发", "nodes": ["ports", "comm_bus", "esam"], "desc": "响应 RS485 / 载波 / BLE 请求，通过安全校验后按逻辑地址本地应答或透传给计量芯/扩展模组。"},
            {"id": "mod", "title": "4. 扩展模组巡检与上报", "nodes": ["temp_adc", "event_mgr", "ports"], "desc": "轮询扩展模组在线状态（如测温模组），发生变更或超温时产生事件并通过上行口主动上报。"},
            {"id": "metro", "title": "5. 计量芯独立高精度计量", "nodes": ["metering"], "desc": "计量芯不受管理芯业务干扰，持续独立采样并累加 6 位小数高精度分项电量。"},
        ],
    },
}

COMMAND_PRESETS: List[Dict[str, Any]] = [
    {"id": "get_energy", "label": "05 01 读全槽电量", "proto": "698", "op": "GET", "oad": "00100400", "desc": "GET-Request-Normal：索引 00 返回总+T1~T4 完整数组"},
    {"id": "get_energy_slot1", "label": "05 01 仅读总槽(01)", "proto": "698", "op": "GET", "oad": "00100401", "desc": "对照索引 01：只返回总槽单个数值，节省流量"},
    {"id": "get_list_0502", "label": "05 02 批量读 3 项", "proto": "698", "op": "GET_LIST", "oad": "40000200", "desc": "GET-Request-NormalList：一帧并发读表钟+电压+总电量"},
    {"id": "get_record_0503", "label": "05 03 记录读(RSD+RCSD)", "proto": "698", "op": "GET_RECORD", "oad": "50040200", "desc": "GET-Request-Record：用 Selector9(最近1条) + RCSD(3列) 精准抄冻结"},
    {"id": "get_uip", "label": "05 01 读电压电流", "proto": "698", "op": "GET", "oad": "20000200", "desc": "读取计量前端瞬时电压、电流与有功功率"},
    {"id": "get_temp", "label": "05 01 读端子温度", "proto": "698", "op": "GET", "oad": "20100200", "desc": "读取端子测温传感值及超温限值"},
    {"id": "get_clock", "label": "05 01 读表钟", "proto": "698", "op": "GET", "oad": "40000200", "desc": "读取电表 7 字节 date_time_s 时钟与费率号"},
    {"id": "set_clock", "label": "06 01 写表钟(带时标)", "proto": "698", "op": "SET", "oad": "40000200", "desc": "SET-Request-Normal + TimeTag（需厂内或 ESAM 权限）"},
    {"id": "action_freeze", "label": "07 01 瞬时冻结", "proto": "698", "op": "ACTION", "oad": "50000300", "desc": "ACTION-Request-Normal 触发瞬时冻结并落盘"},
    {"id": "get_event_temp", "label": "05 01 读超温事件", "proto": "698", "op": "GET", "oad": "30320200", "desc": "读取端子超温报警事件 3032 累计次数与记录"},
    {"id": "factory_645", "label": "645 切厂内模式", "proto": "645", "op": "CMD", "oad": "0x1F", "desc": "DL/T645 扩展命令 0x1F 进出厂内态（对比 +0x33 编码）"},
    {"id": "relay_off", "label": "07 01 明文拉闸", "proto": "698", "op": "ACTION", "oad": "80008100", "desc": "未授权发拉闸将触发门禁返回 DAR=33"},
    {"id": "security_relay_10", "label": "10 安全壳拉闸", "proto": "698", "op": "SECURITY", "oad": "80008100", "desc": "SECURITY-Request(0x10) 包裹内层 07 01 80008100 + SID_MAC"},
    {"id": "relay_on", "label": "07 01 远程合闸", "proto": "698", "op": "ACTION", "oad": "80008200", "desc": "闭合继电器恢复供电并记入 3020 合闸事件"},
]

SCENARIOS: List[Dict[str, Any]] = [
    {
        "id": "sec_relay",
        "title": "剧本 1：安全门禁与 698 SECURITY (10/90) 拉闸全流程",
        "desc": "亲历“无权限被拒 DAR=33 → 开启 ESAM 用安全壳 0x10 加密拉闸 → 恢复合闸”完整链路。",
        "steps": [
            {"title": "重置为未认证运行态", "explain": "先确保电表处于非厂内、未认证的正常挂网状态，准备发送敏感控制指令。", "action": {"type": "reset", "proto_id": "single_chip"}, "focus": "esam"},
            {"title": "直接发送明文拉闸 (07 01 80008100)", "explain": "观察数据流走到「ESAM 安全门禁」即被拦截，不驱动继电器，返回 DAR=33（安全认证错）。", "action": {"type": "send", "cmd_id": "relay_off", "channel": "CH485"}, "focus": "esam"},
            {"title": "开启 ESAM 认证并发送 0x10 安全壳拉闸", "explain": "外层 0x10 SECURITY-Request 包裹内层 07 01 80008100 与 SID_MAC，电表解壳验签通过 → 驱动继电器拉闸 → 记 301F → 刷新 LCD！", "action": {"type": "combo", "env": {"esam_authed": True}, "cmd_id": "security_relay_10", "channel": "CH485"}, "focus": "relay_lcd"},
            {"title": "发送合闸命令 (80008200) 恢复供电", "explain": "观察继电器重新闭合、恢复功率计量并记入 3020 合闸事件。", "action": {"type": "send", "cmd_id": "relay_on", "channel": "CH485"}, "focus": "relay_lcd"},
        ],
    },
    {
        "id": "rsd_rcsd",
        "title": "剧本 2：吃透 698 核心 — 索引/批量读(05 02)/记录读(05 03 RSD+RCSD)",
        "desc": "逐帧对比 698 四种读取方式的字节结构与 AXDR 数据树。",
        "steps": [
            {"title": "05 01 读全槽电量 (0010 04 00)", "explain": "注意 OAD 末字节索引=00：响应 AXDR 树返回 array(5项)，包含总槽和 T1~T4 全部费率。", "action": {"type": "send", "cmd_id": "get_energy", "channel": "CH485"}, "focus": "comm_bus"},
            {"title": "05 01 仅读总槽 (0010 04 01)", "explain": "对比末字节索引=01：只返回单个 double-long-unsigned（4字节），帧长大幅缩减。", "action": {"type": "send", "cmd_id": "get_energy_slot1", "channel": "CH485"}, "focus": "comm_bus"},
            {"title": "05 02 批量读 3 个不同 OAD", "explain": "GET-Request-NormalList 在一帧内塞入 表钟+电压+总电量 3 个 OAD，主站抄表效率提升 3 倍。", "action": {"type": "send", "cmd_id": "get_list_0502", "channel": "CH485"}, "focus": "comm_bus"},
            {"title": "05 03 记录读：RSD 选行 + RCSD 选列", "explain": "重点看解剖树：RSD=Selector 9（选最近第1条日冻结）+ RCSD=3列（只取序号2023/时标2021/正向有功0010），这是 698 冻结和事件抄读的灵魂！", "action": {"type": "send", "cmd_id": "get_record_0503", "channel": "CH485"}, "focus": "freeze_mgr"},
        ],
    },
    {
        "id": "overtemp_report",
        "title": "剧本 3：端子超温 → 防抖记事件(3032) → 载波主动上报(0x88)",
        "desc": "体验传感器越限到主站收到 698 ReportNotification 主动上报的完整事件闭环。",
        "steps": [
            {"title": "抄读正常端子温度 (20100200)", "explain": "当前端子温度 32.5℃，远低于超温门限 75℃，模块处于正常采样循环。", "action": {"type": "send", "cmd_id": "get_temp", "channel": "CH485"}, "focus": "temp_adc"},
            {"title": "注入异常高温 82.5℃（触发 3032 报警与 0x88 上报）", "explain": "温度越过 75℃ 限值：端子测温模块置位告警 → LCD 亮「端子超温」→ 事件中心记 3032 → 载波口自动发出一帧 698 ReportNotification (0x88)！", "action": {"type": "env", "env": {"term_temp_c": 82.5}}, "focus": "event_mgr"},
            {"title": "主站回读 3032 端子超温事件台账", "explain": "主站收到上报后发 GET 30320200 核对累计次数与最新发生时刻。", "action": {"type": "send", "cmd_id": "get_event_temp", "channel": "CHZB"}, "focus": "event_mgr"},
            {"title": "降温至 60℃（低于回差恢复限值 65℃）", "explain": "注意滞回设计（75℃ 触发 / 65℃ 恢复）防止临界温度抖动导致反复误报，告警自动解除。", "action": {"type": "env", "env": {"term_temp_c": 60.0}}, "focus": "temp_adc"},
        ],
    },
    {
        "id": "rate_freeze",
        "title": "剧本 4：三级费率切换与跨零点日冻结全过程",
        "desc": "观察时钟推进如何驱动费率判定树切槽，并在 15 分/整点/零点自动触发多级冻结。",
        "steps": [
            {"title": "读取初始表钟 (14:25 · 峰时段 T1)", "explain": "14:25 落在 10:00~18:00 峰时段，当前累计电量全部计入总槽与 T1 槽。", "action": {"type": "send", "cmd_id": "get_clock", "channel": "CH485"}, "focus": "clock_rate"},
            {"title": "快进切换费率时段（跳至 18:00 尖时段 T3）", "explain": "时钟模块按「假日→周休日→年时区→日时段」重算费率号，实时切入 T3 尖时段，同时产生整点冻结。", "action": {"type": "env", "env": {"advance": "rate"}}, "focus": "clock_rate"},
            {"title": "推进 15 分钟观察 T3 电量累加与 96 区间冻结", "explain": "15 分钟内功率积分计入 T3 槽，且满 15 分钟自动生成分钟冻结 5002 与 96 区间冻结 500C。", "action": {"type": "env", "env": {"advance": "min15"}}, "focus": "metering"},
            {"title": "跨零点触发日冻结 (5004) 并用 05 03 捞取新记录", "explain": "跨过 00:00 自动执行日冻结快照，随后用 RSD+RCSD 立即读出最新一条日冻结记录。", "action": {"type": "combo", "env": {"advance": "day"}, "cmd_id": "get_record_0503", "channel": "CH485"}, "focus": "freeze_mgr"},
        ],
    },
    {
        "id": "power_loss",
        "title": "剧本 5：突发掉电保护与上电恢复",
        "desc": "观察电压骤降如何触发欠压去抖、抢存 RAM 电量、记 3011 掉电事件并上报。",
        "steps": [
            {"title": "正常供电态读取电压电流功率", "explain": "当前 220V / 10A 正常运行，有功功率约 2156W。", "action": {"type": "send", "cmd_id": "get_uip", "channel": "CH485"}, "focus": "metering"},
            {"title": "电压骤降至 80V（触发掉电保护与 3011 上报）", "explain": "检测电压低于 130V：瞬时功率归零、RAM 电量抢存至 EEPROM、记入 3011 掉电事件并经载波口上报。", "action": {"type": "env", "env": {"voltage_v": 80.0}}, "focus": "storage"},
            {"title": "恢复 220V 供电并快进跨月观察结算/月冻结", "explain": "上电唤醒恢复计量，跨过月初零点同时生成 5005 结算日冻结与 5006 月冻结。", "action": {"type": "env", "env": {"voltage_v": 220.0, "advance": "month"}}, "focus": "freeze_mgr"},
        ],
    },
    {
        "id": "single_vs_dual",
        "title": "剧本 6：单芯表 vs 双芯物联表架构对照",
        "desc": "用同一条抄表指令对比单芯内部采样与双芯跨逻辑地址桥接的区别。",
        "steps": [
            {"title": "在「单芯远程费控表」下抄读正向有功", "explain": "单主控直接读取计量前端脉冲累计台账与双级 EEPROM/Flash 存储。", "action": {"type": "reset_and_send", "proto_id": "single_chip", "cmd_id": "get_energy", "channel": "CH485"}, "focus": "metering"},
            {"title": "切换为「双芯物联表」并通过 BLE 通道抄读", "explain": "观察架构变化：法制计量芯(逻辑1)与管理芯(逻辑0)硬件隔离，管理芯通过内部桥维护双芯电量镜像并支持 BLE 蓝牙与 4031 扩展模组。", "action": {"type": "reset_and_send", "proto_id": "dual_chip", "cmd_id": "get_energy", "channel": "BLE"}, "focus": "comm_bus"},
        ],
    },
]

_OAD_NAMES = {
    "0010": "正向有功电能", "0020": "反向有功电能", "2000": "电压", "2001": "电流",
    "2004": "有功功率", "2010": "端子温度", "2021": "冻结时间", "2023": "冻结记录序号",
    "3005": "过流事件", "3011": "掉电事件", "3016": "校时事件", "301B": "开盖事件",
    "301F": "拉闸事件", "3020": "合闸事件", "3032": "端子温度报警", "3087": "度电赋码事件",
    "4000": "电表时钟", "4001": "通信地址", "5000": "瞬时冻结", "5002": "分钟冻结",
    "5003": "小时冻结", "5004": "日冻结", "5005": "结算日冻结", "5006": "月冻结",
    "500C": "96区间冻结", "8000": "远程控制", "F100": "ESAM安全模块",
}

_TAG_NAMES = {
    0x00: "NULL (空)", 0x01: "array (数组)", 0x02: "structure (结构体)", 0x03: "bool (布尔)",
    0x04: "bit-string (位串)", 0x05: "double-long (int32)", 0x06: "double-long-unsigned (uint32)",
    0x09: "octet-string (字节串)", 0x0A: "visible-string (ASCII串)", 0x10: "long (int16)",
    0x11: "unsigned (uint8)", 0x12: "long-unsigned (uint16)", 0x16: "enum (枚举)",
    0x1C: "date_time_s (7字节时间)", 0x51: "OAD (4字节对象标识)", 0x55: "TI (时间间隔)",
}

_DAR_CN = {0: "成功", 1: "硬件失效", 3: "拒绝读写", 4: "对象未定义", 6: "对象不存在", 8: "越界", 33: "安全认证错(未授权)"}


def _rate_for_hour(hour: int) -> Tuple[int, str]:
    if 10 <= hour < 18:
        return 1, "峰"
    if 6 <= hour < 10:
        return 2, "平"
    if 18 <= hour < 22:
        return 3, "尖"
    return 4, "谷"


def _oad_explain(oad_hex: str) -> str:
    oi, attr_b, idx = oad_hex[:4], int(oad_hex[4:6], 16), int(oad_hex[6:8], 16)
    name = _OAD_NAMES.get(oi, f"对象 {oi}")
    attr_id, feat = attr_b & 0x1F, (attr_b >> 5) & 0x07
    idx_txt = "全部元素(数组)" if idx == 0 else f"第 {idx} 项" + ("(总槽)" if oi.startswith("00") and idx == 1 else "")
    return f"OI={oi}({name}) · 属性={attr_id}(特征{feat}) · 索引={idx:02X}({idx_txt})"


def _parse_axdr_node(buf: bytes, pos: int, depth: int = 0) -> Tuple[Dict[str, Any], int]:
    if pos >= len(buf) or depth > 6:
        return {"tag": "-", "type": "截断", "hex": "", "value": "", "children": []}, len(buf)
    start = pos
    tag = buf[pos]
    pos += 1
    tname = _TAG_NAMES.get(tag, f"Tag 0x{tag:02X}")
    children: List[Dict[str, Any]] = []
    val_txt = ""
    if tag == 0x00:
        val_txt = "null"
    elif tag in (0x01, 0x02):
        cnt = buf[pos] if pos < len(buf) else 0
        pos += 1
        for i in range(cnt):
            if pos >= len(buf):
                break
            ch, pos = _parse_axdr_node(buf, pos, depth + 1)
            ch["index"] = f"[{i}]"
            children.append(ch)
        val_txt = f"共 {cnt} 项"
    elif tag == 0x03 and pos < len(buf):
        val_txt = "True" if buf[pos] else "False"
        pos += 1
    elif tag == 0x05 and pos + 4 <= len(buf):
        v = int.from_bytes(buf[pos:pos + 4], "big", signed=True)
        val_txt = str(v)
        pos += 4
    elif tag == 0x06 and pos + 4 <= len(buf):
        v = int.from_bytes(buf[pos:pos + 4], "big", signed=False)
        val_txt = f"{v} (若×10⁻⁴ = {v / 10000:.4f})"
        pos += 4
    elif tag == 0x09 and pos < len(buf):
        ln = buf[pos]
        pos += 1
        raw = buf[pos:pos + ln]
        pos += ln
        val_txt = raw.hex().upper()
    elif tag == 0x0A and pos < len(buf):
        ln = buf[pos]
        pos += 1
        raw = buf[pos:pos + ln]
        pos += ln
        val_txt = raw.decode("ascii", errors="replace")
    elif tag == 0x10 and pos + 2 <= len(buf):
        v = int.from_bytes(buf[pos:pos + 2], "big", signed=True)
        val_txt = f"{v} (若×0.1 = {v / 10:.1f})"
        pos += 2
    elif tag in (0x11, 0x16) and pos < len(buf):
        val_txt = str(buf[pos])
        pos += 1
    elif tag == 0x12 and pos + 2 <= len(buf):
        v = int.from_bytes(buf[pos:pos + 2], "big", signed=False)
        val_txt = f"{v} (若×0.1 = {v / 10:.1f})"
        pos += 2
    elif tag == 0x1C and pos + 7 <= len(buf):
        yr = int.from_bytes(buf[pos:pos + 2], "big")
        mo, dy, hr, mi, sc = buf[pos + 2:pos + 7]
        val_txt = f"{yr:04d}-{mo:02d}-{dy:02d} {hr:02d}:{mi:02d}:{sc:02d}"
        pos += 7
    elif tag == 0x51 and pos + 4 <= len(buf):
        oh = buf[pos:pos + 4].hex().upper()
        val_txt = f"{oh} ({_oad_explain(oh)})"
        pos += 4
    else:
        val_txt = buf[pos:].hex(" ").upper()
        pos = len(buf)
    return {
        "tag": f"0x{tag:02X}",
        "type": tname,
        "hex": buf[start:pos].hex(" ").upper(),
        "value": val_txt,
        "children": children,
    }, pos


def _parse_timetag_tail(buf: bytes, pos: int) -> List[Dict[str, str]]:
    segs: List[Dict[str, str]] = []
    if pos >= len(buf):
        return segs
    flag = buf[pos]
    if flag == 0x00:
        segs.append({"label": "时间标签", "hex": "00", "desc": "TimeTag=00 (无时间标签)", "cls": "seg-head"})
    elif flag == 0x01 and pos + 11 <= len(buf):
        dt_b = buf[pos + 1:pos + 8]
        ti_b = buf[pos + 8:pos + 11]
        yr = int.from_bytes(dt_b[:2], "big")
        unit_cn = {0: "秒", 1: "分", 2: "时", 3: "日"}.get(ti_b[0], f"单位{ti_b[0]}")
        iv = int.from_bytes(ti_b[1:3], "big")
        dt_s = f"{yr:04d}-{dt_b[2]:02d}-{dt_b[3]:02d} {dt_b[4]:02d}:{dt_b[5]:02d}:{dt_b[6]:02d}"
        segs.append({"label": "时间标签 TimeTag", "hex": buf[pos:pos + 11].hex(" ").upper(),
                     "desc": f"发送时刻 {dt_s} · 允许传输延时 {iv}{unit_cn}", "cls": "seg-ctrl"})
    else:
        segs.append({"label": "尾部附加", "hex": buf[pos:].hex(" ").upper(), "desc": "FollowReport / TimeTag 附加字段", "cls": "seg-head"})
    return segs


def _dissect_apdu_deep(apdu: bytes, depth: int = 0) -> Tuple[List[Dict[str, str]], List[Dict[str, Any]]]:
    segs: List[Dict[str, str]] = []
    tree: List[Dict[str, Any]] = []
    if len(apdu) < 3:
        return [{"label": "APDU", "hex": apdu.hex(" ").upper(), "desc": "过短 APDU", "cls": "seg-data"}], []

    svc, sub = apdu[0], apdu[1]
    if svc in (0x10, 0x90) and depth == 0:
        is_req = svc == 0x10
        mode_cn = {0: "明文应用单元", 1: "密文应用单元"}.get(sub, f"模式 {sub}")
        segs.append({"label": "安全壳服务", "hex": f"{svc:02X} {sub:02X}",
                     "desc": f"{'SECURITY-Request (0x10)' if is_req else 'SECURITY-Response (0x90)'} · {mode_cn}", "cls": "seg-crc"})
        ln = apdu[2]
        inner = apdu[3:3 + ln]
        segs.append({"label": f"内层长度 ({ln}B)", "hex": f"{ln:02X}", "desc": f"被安全壳包裹的内部 APDU 共 {ln} 字节", "cls": "seg-len"})
        in_segs, in_tree = _dissect_apdu_deep(inner, depth + 1)
        segs.extend(in_segs)
        mac_tail = apdu[3 + ln:]
        if mac_tail:
            mac_kind = {0: "SID_MAC", 1: "RN (随机数)", 2: "RN_MAC", 3: "SID"}.get(mac_tail[0], f"验证类型{mac_tail[0]}")
            segs.append({"label": f"安全验证 ({mac_kind})", "hex": mac_tail.hex(" ").upper(),
                         "desc": f"ESAM 认证校验域 ({mac_kind})，防报文伪造与重放", "cls": "seg-crc"})
        tree.append({"tag": f"0x{svc:02X}", "type": "SECURITY 外层安全壳", "hex": f"{svc:02X} {sub:02X} {ln:02X}",
                     "value": f"{mode_cn} + 认证域 ({len(mac_tail)}B)", "children": in_tree})
        return segs, tree

    piid = apdu[2]
    svc_names = {
        (0x05, 0x01): "GET-Request-Normal (读单个对象)",
        (0x05, 0x02): "GET-Request-NormalList (批量读多个对象)",
        (0x05, 0x03): "GET-Request-Record (记录型读取 RSD+RCSD)",
        (0x06, 0x01): "SET-Request-Normal (写单个对象)",
        (0x07, 0x01): "ACTION-Request-Normal (执行单个动作)",
        (0x85, 0x01): "GET-Response-Normal (单项读应答)",
        (0x85, 0x02): "GET-Response-NormalList (批量读应答)",
        (0x85, 0x03): "GET-Response-Record (记录读应答)",
        (0x86, 0x01): "SET-Response-Normal (写应答)",
        (0x87, 0x01): "ACTION-Response-Normal (动作应答)",
        (0x88, 0x01): "REPORT-Notification-List (事件主动上报)",
    }
    sname = svc_names.get((svc, sub), f"服务 0x{svc:02X}.{sub:02X}")
    segs.append({"label": "服务/PIID", "hex": apdu[:3].hex(" ").upper(),
                 "desc": f"{sname} · 事务序号 PIID=0x{piid:02X}", "cls": "seg-svc"})
    pos = 3

    if (svc, sub) == (0x05, 0x02) and pos < len(apdu):
        cnt = apdu[pos]
        segs.append({"label": "OAD 个数", "hex": f"{cnt:02X}", "desc": f"本帧批量读取 {cnt} 个 OAD", "cls": "seg-len"})
        pos += 1
        oad_children = []
        for i in range(cnt):
            if pos + 4 <= len(apdu):
                oh = apdu[pos:pos + 4].hex().upper()
                exp = _oad_explain(oh)
                segs.append({"label": f"OAD[{i+1}]", "hex": apdu[pos:pos + 4].hex(" ").upper(), "desc": exp, "cls": "seg-oad"})
                oad_children.append({"tag": "OAD", "type": f"第 {i+1} 项对象", "hex": oh, "value": exp, "children": []})
                pos += 4
        tree.append({"tag": "05 02", "type": "批量读取清单 (NormalList)", "hex": "", "value": f"共 {cnt} 项", "children": oad_children})
        segs.extend(_parse_timetag_tail(apdu, pos))
        return segs, tree

    if (svc, sub) == (0x05, 0x03) and pos + 4 <= len(apdu):
        oh = apdu[pos:pos + 4].hex().upper()
        segs.append({"label": "主记录 OAD", "hex": apdu[pos:pos + 4].hex(" ").upper(), "desc": _oad_explain(oh), "cls": "seg-oad"})
        pos += 4
        if pos + 2 <= len(apdu) and apdu[pos] == 0x09:
            n_last = apdu[pos + 1]
            segs.append({"label": "RSD 选行器", "hex": f"09 {n_last:02X}", "desc": f"Selector 9：读取上第 {n_last} 条记录（最近第 {n_last} 条）", "cls": "seg-ctrl"})
            rsd_node = {"tag": "RSD 09", "type": "Selector 9 (按最新序选行)", "hex": f"09 {n_last:02X}", "value": f"读取最近第 {n_last} 条", "children": []}
            pos += 2
        else:
            rsd_node = {"tag": "RSD", "type": "选行器", "hex": apdu[pos:pos + 2].hex(" ").upper(), "value": "自定义选行", "children": []}
            pos += min(2, len(apdu) - pos)
        rcsd_children = []
        if pos < len(apdu):
            col_n = apdu[pos]
            segs.append({"label": f"RCSD 选列 ({col_n}列)", "hex": f"{col_n:02X}", "desc": f"只请求返回以下 {col_n} 列字段，避免传输冗余数据", "cls": "seg-len"})
            pos += 1
            for ci in range(col_n):
                if pos + 5 <= len(apdu) and apdu[pos] == 0x00:
                    coh = apdu[pos + 1:pos + 5].hex().upper()
                    cexp = _oad_explain(coh)
                    segs.append({"label": f"列[{ci+1}]", "hex": apdu[pos:pos + 5].hex(" ").upper(), "desc": f"CSD类型=00(OAD) · {cexp}", "cls": "seg-oad"})
                    rcsd_children.append({"tag": "CSD", "type": f"第 {ci+1} 列", "hex": coh, "value": cexp, "children": []})
                    pos += 5
        tree.append({"tag": "05 03", "type": f"记录读取 ({oh})", "hex": oh, "value": _oad_explain(oh), "children": [rsd_node, {"tag": "RCSD", "type": "选列清单", "hex": "", "value": f"共 {len(rcsd_children)} 列", "children": rcsd_children}]})
        segs.extend(_parse_timetag_tail(apdu, pos))
        return segs, tree

    if (svc, sub) == (0x85, 0x02) and pos < len(apdu):
        cnt = apdu[pos]
        segs.append({"label": "结果项数", "hex": f"{cnt:02X}", "desc": f"批量返回 {cnt} 项结果", "cls": "seg-len"})
        pos += 1
        res_children = []
        for i in range(cnt):
            if pos + 5 > len(apdu):
                break
            oh = apdu[pos:pos + 4].hex().upper()
            choice = apdu[pos + 4]
            segs.append({"label": f"OAD[{i+1}]", "hex": apdu[pos:pos + 4].hex(" ").upper(), "desc": _oad_explain(oh), "cls": "seg-oad"})
            pos += 5
            if choice == 0x01:
                dnode, pos = _parse_axdr_node(apdu, pos)
                segs.append({"label": f"值[{i+1}]", "hex": dnode["hex"], "desc": f"{dnode['type']} = {dnode['value']}", "cls": "seg-data"})
                res_children.append({"tag": oh, "type": _OAD_NAMES.get(oh[:4], oh), "hex": dnode["hex"], "value": dnode["value"], "children": dnode["children"]})
            elif pos < len(apdu):
                dar = apdu[pos]
                pos += 1
                segs.append({"label": f"DAR[{i+1}]", "hex": f"00 {dar:02X}", "desc": f"DAR={dar} ({_DAR_CN.get(dar, '')})", "cls": "seg-crc"})
        tree.append({"tag": "85 02", "type": "批量读取应答 (NormalList)", "hex": "", "value": f"共 {cnt} 项", "children": res_children})
        if pos < len(apdu):
            segs.append({"label": "跟随上报/时标", "hex": apdu[pos:].hex(" ").upper(), "desc": "FollowReport(00=无) + TimeTag(00=无)", "cls": "seg-head"})
        return segs, tree

    if (svc, sub) == (0x85, 0x03) and pos + 4 <= len(apdu):
        oh = apdu[pos:pos + 4].hex().upper()
        segs.append({"label": "主记录 OAD", "hex": apdu[pos:pos + 4].hex(" ").upper(), "desc": _oad_explain(oh), "cls": "seg-oad"})
        pos += 4
        col_oads: List[str] = []
        if pos < len(apdu):
            col_n = apdu[pos]
            pos += 1
            for ci in range(col_n):
                if pos + 5 <= len(apdu) and apdu[pos] == 0x00:
                    coh = apdu[pos + 1:pos + 5].hex().upper()
                    col_oads.append(coh)
                    segs.append({"label": f"返回列[{ci+1}]", "hex": apdu[pos:pos + 5].hex(" ").upper(), "desc": _oad_explain(coh), "cls": "seg-oad"})
                    pos += 5
        row_children = []
        if pos + 2 <= len(apdu) and apdu[pos] == 0x01:
            rcnt = apdu[pos + 1]
            segs.append({"label": "记录行数", "hex": f"01 {rcnt:02X}", "desc": f"Choice=01(记录表) · 共返回 {rcnt} 条记录", "cls": "seg-len"})
            pos += 2
            for ri in range(rcnt):
                cols_nodes = []
                for ci, coh in enumerate(col_oads):
                    if pos >= len(apdu):
                        break
                    dn, pos = _parse_axdr_node(apdu, pos)
                    segs.append({"label": f"行{ri+1}·{_OAD_NAMES.get(coh[:4], coh[:4])}", "hex": dn["hex"], "desc": f"{dn['type']} = {dn['value']}", "cls": "seg-data"})
                    cols_nodes.append({"tag": coh, "type": _OAD_NAMES.get(coh[:4], coh), "hex": dn["hex"], "value": dn["value"], "children": dn["children"]})
                row_children.append({"tag": f"Row {ri+1}", "type": f"第 {ri+1} 条记录", "hex": "", "value": f"{len(cols_nodes)} 列", "children": cols_nodes})
        tree.append({"tag": "85 03", "type": f"记录读取应答 ({oh})", "hex": oh, "value": f"共 {len(row_children)} 条记录", "children": row_children})
        if pos < len(apdu):
            segs.append({"label": "跟随上报/时标", "hex": apdu[pos:].hex(" ").upper(), "desc": "FollowReport + TimeTag", "cls": "seg-head"})
        return segs, tree

    if (svc, sub) == (0x88, 0x01) and pos + 5 <= len(apdu):
        cnt = apdu[pos]
        pos += 1
        oh = apdu[pos:pos + 4].hex().upper()
        segs.append({"label": "上报对象 OAD", "hex": apdu[pos:pos + 4].hex(" ").upper(), "desc": _oad_explain(oh), "cls": "seg-oad"})
        pos += 4
        if pos < len(apdu) and apdu[pos] == 0x01:
            pos += 1
            dn, pos = _parse_axdr_node(apdu, pos)
            segs.append({"label": "上报数据", "hex": dn["hex"], "desc": f"{dn['type']} = {dn['value']}", "cls": "seg-data"})
            tree.append({"tag": oh, "type": f"主动上报数据 ({_OAD_NAMES.get(oh[:4], oh)})", "hex": dn["hex"], "value": dn["value"], "children": dn["children"]})
        if pos < len(apdu):
            segs.append({"label": "跟随/时标", "hex": apdu[pos:].hex(" ").upper(), "desc": "FollowReport + TimeTag", "cls": "seg-head"})
        return segs, tree

    if pos + 4 <= len(apdu):
        oh = apdu[pos:pos + 4].hex().upper()
        segs.append({"label": "对象 OAD/OMD", "hex": apdu[pos:pos + 4].hex(" ").upper(), "desc": _oad_explain(oh), "cls": "seg-oad"})
        pos += 4
        if svc == 0x85 and pos < len(apdu):
            choice = apdu[pos]
            pos += 1
            if choice == 0x01:
                dn, pos = _parse_axdr_node(apdu, pos)
                segs.append({"label": "结果 Data", "hex": f"01 {dn['hex']}", "desc": f"Choice=01(Data) · {dn['type']} = {dn['value']}", "cls": "seg-data"})
                tree.append({"tag": oh, "type": _OAD_NAMES.get(oh[:4], oh), "hex": dn["hex"], "value": dn["value"], "children": dn["children"]})
            elif pos < len(apdu):
                dar = apdu[pos]
                pos += 1
                segs.append({"label": f"错误 DAR={dar}", "hex": f"00 {dar:02X}", "desc": f"Choice=00(DAR) · {dar} = {_DAR_CN.get(dar, '错误')}", "cls": "seg-crc"})
                tree.append({"tag": f"DAR={dar}", "type": "拒绝/异常应答", "hex": f"00 {dar:02X}", "value": _DAR_CN.get(dar, str(dar)), "children": []})
        elif svc in (0x86, 0x87) and pos < len(apdu):
            dar = apdu[pos]
            pos += 1
            segs.append({"label": f"应答 DAR={dar}", "hex": f"{dar:02X}", "desc": f"DAR={dar} ({_DAR_CN.get(dar, '未知')})", "cls": "seg-svc" if dar == 0 else "seg-crc"})
            tree.append({"tag": f"DAR={dar}", "type": "写/动作执行结果", "hex": f"{dar:02X}", "value": _DAR_CN.get(dar, str(dar)), "children": []})
        elif svc == 0x06 and pos < len(apdu):
            dn, pos = _parse_axdr_node(apdu, pos)
            segs.append({"label": "写入数据", "hex": dn["hex"], "desc": f"{dn['type']} = {dn['value']}", "cls": "seg-data"})
            tree.append({"tag": oh, "type": "SET 写入载荷", "hex": dn["hex"], "value": dn["value"], "children": dn["children"]})
        elif svc == 0x07 and pos < len(apdu):
            dn, pos = _parse_axdr_node(apdu, pos)
            segs.append({"label": "动作参数", "hex": dn["hex"], "desc": f"{dn['type']} = {dn['value']}", "cls": "seg-data"})
            tree.append({"tag": oh, "type": "ACTION 参数", "hex": dn["hex"], "value": dn["value"], "children": dn["children"]})
        if pos < len(apdu):
            if svc in (0x05, 0x06, 0x07):
                segs.extend(_parse_timetag_tail(apdu, pos))
            else:
                segs.append({"label": "跟随/时标", "hex": apdu[pos:].hex(" ").upper(), "desc": "FollowReport + TimeTag", "cls": "seg-head"})
    return segs, tree


def dissect_698_deep(frame: bytes) -> Dict[str, Any]:
    """对 DL/T698.45 帧进行位级链路拆解、CRC 核验及 AXDR 递归树解析。"""
    if len(frame) < 12 or frame[0] != 0x68 or frame[-1] != 0x16:
        return {"ok": False, "protocol": "UNKNOWN", "error": "非合法 698 帧（需以 68 开头、16 结尾）", "segments": [], "tree": [], "bits": []}
    length = int.from_bytes(frame[1:3], "little") & 0x3FFF
    ctrl = frame[3]
    af = frame[4]
    sa_len = (af & 0x0F) + 1
    ca_pos = 5 + sa_len
    hcs_pos = ca_pos + 1
    apdu_pos = hcs_pos + 2
    fcs_pos = len(frame) - 3
    if apdu_pos > fcs_pos:
        return {"ok": False, "protocol": "698", "error": "帧长度域或地址域异常", "segments": [], "tree": [], "bits": []}

    sa_wire = frame[5:ca_pos]
    sa_human = bytes(reversed(sa_wire)).hex().upper()
    ca = frame[ca_pos]
    hcs_calc = p698.crc_x25(frame[1:hcs_pos])
    hcs_wire = int.from_bytes(frame[hcs_pos:apdu_pos], "little")
    fcs_calc = p698.crc_x25(frame[1:fcs_pos])
    fcs_wire = int.from_bytes(frame[fcs_pos:fcs_pos + 2], "little")
    hcs_ok = hcs_calc == hcs_wire
    fcs_ok = fcs_calc == fcs_wire

    dir_bit = (ctrl >> 7) & 1
    prm_bit = (ctrl >> 6) & 1
    sc_bit = (ctrl >> 5) & 1
    func = ctrl & 0x07
    addr_type = (af >> 6) & 0x03
    logic_addr = (af >> 4) & 0x03
    addr_type_cn = {0: "单地址", 1: "通配地址", 2: "组地址", 3: "广播地址"}[addr_type]
    logic_cn = {0: "管理芯(0)", 1: "计量芯(1)"}.get(logic_addr, f"扩展逻辑({logic_addr})")

    bits = [
        {"title": f"控制域 C = 0x{ctrl:02X} ({ctrl:08b})", "items": [
            f"bit7 DIR={dir_bit} ({'电表→主站' if dir_bit else '主站→电表'})",
            f"bit6 PRM={prm_bit} ({'启动站' if prm_bit else '从动站'})",
            f"bit5 分帧={sc_bit} ({'分帧' if sc_bit else '完整帧'})",
            f"bit2..0 功能码={func} ({'用户数据' if func == 3 else '链路管理'})",
        ]},
        {"title": f"地址标志 AF = 0x{af:02X} ({af:08b})", "items": [
            f"bit7..6 类型={addr_type} ({addr_type_cn})",
            f"bit5..4 逻辑地址={logic_addr} ({logic_cn})",
            f"bit3..0 地址长={af & 0x0F} → 表号 {sa_len}B (线序 {sa_wire.hex().upper()} 倒序 = 表号 {sa_human})",
            f"客户机地址 CA=0x{ca:02X}",
        ]},
        {"title": "双级 CRC-16/X.25 校验", "items": [
            f"HCS 帧头校验: 0x{hcs_wire:04X} {'✔ 正确' if hcs_ok else f'✖ 应为 0x{hcs_calc:04X}'}",
            f"FCS 整帧校验: 0x{fcs_wire:04X} {'✔ 正确' if fcs_ok else f'✖ 应为 0x{fcs_calc:04X}'}",
        ]},
    ]

    apdu_segs, apdu_tree = _dissect_apdu_deep(frame[apdu_pos:fcs_pos])
    segs = [
        {"label": "帧头", "hex": "68", "desc": "DL/T698.45 起始定界符 0x68", "cls": "seg-head"},
        {"label": "长度 L", "hex": frame[1:3].hex(" ").upper(), "desc": f"小端长度域 = {length} 字节（不含首尾 68/16）", "cls": "seg-len"},
        {"label": "控制域 C", "hex": f"{ctrl:02X}", "desc": f"{'电表→主站' if dir_bit else '主站→电表'} · PRM={prm_bit} · 功能码={func}", "cls": "seg-ctrl"},
        {"label": "地址标志 AF", "hex": f"{af:02X}", "desc": f"{addr_type_cn} · 逻辑={logic_cn} · SA={sa_len}B", "cls": "seg-addr"},
        {"label": "表号 SA(倒序)", "hex": sa_wire.hex(" ").upper(), "desc": f"小端倒序线序，反序还原表号为 {sa_human}", "cls": "seg-addr"},
        {"label": "客户机 CA", "hex": f"{ca:02X}", "desc": f"客户机地址 0x{ca:02X}", "cls": "seg-addr"},
        {"label": "帧头校验 HCS", "hex": frame[hcs_pos:apdu_pos].hex(" ").upper(), "desc": f"CRC-16/X.25 {'✔ 通过' if hcs_ok else '✖ 失败'}", "cls": "seg-crc"},
        *apdu_segs,
        {"label": "整帧校验 FCS", "hex": frame[fcs_pos:fcs_pos + 2].hex(" ").upper(), "desc": f"CRC-16/X.25 {'✔ 通过' if fcs_ok else '✖ 失败'}", "cls": "seg-crc"},
        {"label": "帧尾", "hex": "16", "desc": "结束定界符 0x16", "cls": "seg-head"},
    ]
    return {"ok": True, "protocol": "698", "crc_ok": hcs_ok and fcs_ok, "segments": segs, "tree": apdu_tree, "bits": bits}


def dissect_645_deep(frame: bytes) -> Dict[str, Any]:
    """对 DL/T645-07 帧进行逐字节拆解、+0x33 还原与 CS 校验核验。"""
    start = 0
    while start < len(frame) and frame[start] == 0xFE:
        start += 1
    body = frame[start:]
    if len(body) < 12 or body[0] != 0x68 or body[7] != 0x68 or body[-1] != 0x16:
        return {"ok": False, "protocol": "645", "error": "非合法 645 帧", "segments": [], "tree": [], "bits": []}
    data_len = body[9]
    ctrl = body[8]
    raw_data = body[10:10 + data_len]
    decoded_data = bytes((b - 0x33) & 0xFF for b in raw_data)
    cs_wire = body[10 + data_len]
    cs_calc = sum(body[:10 + data_len]) & 0xFF
    cs_ok = cs_wire == cs_calc
    addr_human = bytes(reversed(body[1:7])).hex().upper()
    segs: List[Dict[str, str]] = []
    if start > 0:
        segs.append({"label": "前导码", "hex": frame[:start].hex(" ").upper(), "desc": f"{start} 个 0xFE 唤醒字节", "cls": "seg-len"})
    segs.extend([
        {"label": "帧头", "hex": "68", "desc": "DL/T645 起始符", "cls": "seg-head"},
        {"label": "表地址(倒序)", "hex": body[1:7].hex(" ").upper(), "desc": f"6B BCD 倒序，还原表号 {addr_human}", "cls": "seg-addr"},
        {"label": "第二帧头", "hex": "68", "desc": "控制与数据区起始符", "cls": "seg-head"},
        {"label": "控制码 C", "hex": f"{ctrl:02X}", "desc": f"{'从站应答' if ctrl & 0x80 else '主站请求'} · 功能码 0x{ctrl & 0x1F:02X}", "cls": "seg-ctrl"},
        {"label": "长度 L", "hex": f"{data_len:02X}", "desc": f"数据域长度 {data_len} 字节", "cls": "seg-len"},
    ])
    if data_len > 0:
        segs.append({"label": "数据域(+0x33)", "hex": raw_data.hex(" ").upper(),
                     "desc": f"传输值已逐字节 +0x33；减 0x33 还原为 {decoded_data.hex(' ').upper()}", "cls": "seg-data"})
    segs.extend([
        {"label": "校验和 CS", "hex": f"{cs_wire:02X}", "desc": f"模 256 累加和 {'✔ 通过' if cs_ok else f'✖ 应为 {cs_calc:02X}'}", "cls": "seg-crc"},
        {"label": "帧尾", "hex": "16", "desc": "结束符 0x16", "cls": "seg-head"},
    ])
    bits = [
        {"title": f"645 控制码 C = 0x{ctrl:02X} ({ctrl:08b})", "items": [
            f"bit7 方向={'从站→主站' if ctrl & 0x80 else '主站→从站'}",
            f"bit6 异常={'异常应答' if ctrl & 0x40 else '正常'}",
            f"bit5 后续帧={'有后续' if ctrl & 0x20 else '无后续'}",
            f"bit4..0 功能码=0x{ctrl & 0x1F:02X}",
        ]},
        {"title": "645 数据域 +0x33 还原", "items": [
            f"线序原始: {raw_data.hex(' ').upper() or '(空)'}",
            f"减 0x33 还原: {decoded_data.hex(' ').upper() or '(空)'}",
            f"校验和 CS: 0x{cs_wire:02X} {'✔ 正确' if cs_ok else f'✖ 应为 0x{cs_calc:02X}'}",
        ]},
    ]
    tree = [{"tag": f"C=0x{ctrl:02X}", "type": "645 数据域还原 (-0x33)", "hex": decoded_data.hex(" ").upper(),
             "value": f"表号 {addr_human} · {len(decoded_data)} 字节", "children": []}]
    return {"ok": True, "protocol": "645", "crc_ok": cs_ok, "segments": segs, "tree": tree, "bits": bits}


def dissect_raw_hex(hex_text: str) -> Dict[str, Any]:
    """接收用户粘贴的任意 698 或 645 HEX 报文并自动识别逆向拆解。"""
    cleaned = "".join(c for c in (hex_text or "") if c in "0123456789abcdefABCDEF")
    if len(cleaned) < 20 or len(cleaned) % 2 != 0:
        return {"ok": False, "error": "请输入偶数位且长度足够的十六进制报文（例如以 68 开头、16 结尾）"}
    raw = bytes.fromhex(cleaned)
    idx = 0
    while idx < len(raw) and raw[idx] == 0xFE:
        idx += 1
    body = raw[idx:]
    if len(body) >= 12 and body[0] == 0x68 and body[7] == 0x68 and body[-1] == 0x16 and (10 + body[9] + 2 == len(body)):
        return dissect_645_deep(raw)
    if len(body) >= 12 and body[0] == 0x68 and body[-1] == 0x16:
        return dissect_698_deep(body)
    return {"ok": False, "error": "未识别为标准 698 或 645 帧，请检查帧头 68 与帧尾 16"}


def _encode_dt_s(dt: datetime) -> bytes:
    return p698.encode_data(p698.D_DateTimeS, dt.strftime("%Y-%m-%d %H:%M:%S"))


def _encode_timetag(dt: datetime, seconds: int = 60) -> bytes:
    dt_raw = _encode_dt_s(dt)[1:]  # 去掉 0x1C 标签取纯 7 字节 date_time_s
    return bytes([0x01]) + dt_raw + bytes([0x00]) + seconds.to_bytes(2, "big")


class VirtualMeterLab:
    """纯内存教学演示电表状态机、模块微流程追踪器与真实 698/645 收发器。"""

    def __init__(self, proto_id: str = "single_chip"):
        self._lock = threading.RLock()
        self.reset(proto_id)

    def reset(self, proto_id: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            pid = proto_id if proto_id in PROTOTYPES else getattr(self, "proto_id", "single_chip")
            self.proto_id = pid
            self.addr_hex = "111111111111"
            self.voltage_v = 220.0
            self.current_a = 10.0
            self.pf = 0.98
            self.term_temp_c = 32.5
            self.temp_limit_h = 75.0
            self.temp_limit_l = 65.0
            self.overtemp_active = False
            self.overcurrent_active = False
            self.battery_v = 3.62
            self.relay_closed = True
            self.cover_open = False
            self.in_factory = False
            self.esam_authed = False
            self.clock_dt = datetime(2026, 6, 15, 14, 25, 0)
            self.forward_total = 128.4500
            self.forward_rates = [46.2000, 31.1500, 28.6000, 22.5000]
            self.reverse_total = 1.2400
            self.green_codes = 128
            self.lcd_page = 0
            self.loop_idx = 0
            self.piid = 1
            self.tx_count = 0
            self.rx_count = 0
            self.report_count = 0
            self.node_flow_state: Dict[str, Dict[str, List[str]]] = {}
            self.freezes: Dict[str, List[Dict[str, Any]]] = {
                "5000": [{"seq": 1, "stamp": "2026-06-15 12:00:00", "energy": 124.8000}],
                "5002": [{"seq": 18, "stamp": "2026-06-15 14:15:00", "energy": 128.1200}],
                "5003": [{"seq": 14, "stamp": "2026-06-15 14:00:00", "energy": 127.6000}],
                "5004": [{"seq": 15, "stamp": "2026-06-15 00:00:00", "energy": 115.2000}],
                "5005": [{"seq": 6, "stamp": "2026-06-01 00:00:00", "energy": 86.0000}],
                "5006": [{"seq": 6, "stamp": "2026-06-01 00:00:00", "energy": 86.0000}],
                "500C": [{"seq": 57, "stamp": "2026-06-15 14:15:00", "energy": 128.1200}],
            }
            self.events: Dict[str, List[Dict[str, Any]]] = {
                "3005": [], "3011": [], "3016": [], "301B": [], "301F": [], "3020": [], "3032": [],
                "3087": [{"seq": 1, "stamp": "2026-06-15 14:00:00", "detail": "绿码累计 128 个"}],
            }
            self.history: List[Dict[str, Any]] = []
            self.last_trace: Optional[Dict[str, Any]] = None
            return self.state_dict()

    def _mark_flow(self, node_id: str, ok_ids: List[str], fail_ids: Optional[List[str]] = None) -> None:
        self.node_flow_state[node_id] = {"ok": list(ok_ids), "fail": list(fail_ids or [])}

    def _next_piid(self) -> int:
        val = self.piid
        self.piid = (self.piid + 1) & 0x3F or 1
        return val

    def _power_w(self) -> float:
        if not self.relay_closed or self.voltage_v < 130.0:
            return 0.0
        return round(self.voltage_v * self.current_a * self.pf, 1)

    def _push_history(self, item: Dict[str, Any]) -> None:
        self.history.insert(0, item)
        if len(self.history) > 30:
            self.history = self.history[:30]
        self.last_trace = item

    def _record_event(self, oi: str, name: str, detail: str, *, auto_report: bool = False) -> None:
        rows = self.events.setdefault(oi, [])
        seq = len(rows) + 1
        stamp = self.clock_dt.strftime("%Y-%m-%d %H:%M:%S")
        rows.insert(0, {"seq": seq, "stamp": stamp, "detail": detail})
        if len(rows) > 10:
            rows[:] = rows[:10]
        self._mark_flow("event_mgr", ["v1", "v2", "v3", "v4"] + (["v5"] if auto_report else []))
        if auto_report:
            self._emit_auto_report(oi, name, detail, seq)

    def _emit_auto_report(self, oi: str, name: str, detail: str, seq: int) -> None:
        oad = f"{oi}0200"
        piid = self._next_piid()
        apdu = bytes([0x88, 0x01, piid, 0x01]) + p698.oad_bytes(oad) + bytes([0x01]) + p698.encode_data(p698.D_DoubleLongUnsigned, seq) + bytes([0x00, 0x00])
        frame = p698.encode_frame(apdu, ctrl=0xC3)
        rx_d = dissect_698_deep(frame)
        self.report_count += 1
        self.rx_count += 1
        self._mark_flow("ports", ["p4"])
        self._push_history({
            "id": f"rpt_{self.report_count}_{piid}",
            "clock": self.clock_dt.strftime("%H:%M:%S"),
            "channel": "CHZB",
            "protocol": "698-REPORT",
            "title": f"主动上报: {name} ({oi})",
            "summary": f"载波口自动上送 {name} 第 {seq} 次事件 — {detail}",
            "dar": 0,
            "tx_hex": "",
            "rx_hex": frame.hex(" ").upper(),
            "tx_dissect": None,
            "rx_dissect": rx_d,
            "path": ["temp_adc" if oi == "3032" else ("relay_lcd" if oi == "301B" else "metering"), "event_mgr", "storage", "comm_bus", "ports"],
            "hops": [f"感知前端触发 {name} 越限条件", f"事件中心防抖确认并写 {oi} 第 {seq} 条记录", "协议层封装 698 ReportNotification (0x88) 经载波口主动上报"],
        })

    def _record_freeze(self, code: str, stamp: str) -> None:
        rows = self.freezes.setdefault(code, [])
        seq = (rows[0]["seq"] + 1) if rows else 1
        rows.insert(0, {"seq": seq, "stamp": stamp, "energy": round(self.forward_total, 4)})
        if len(rows) > 12:
            rows[:] = rows[:12]
        self._mark_flow("freeze_mgr", ["f1", "f2", "f3", "f4", "f5"])
        self._mark_flow("storage", ["s1", "s2", "s3"])

    def _integrate_seconds(self, seconds: int) -> List[str]:
        if seconds <= 0:
            return []
        old_dt = self.clock_dt
        new_dt = old_dt + timedelta(seconds=seconds)
        pw = self._power_w()
        delta_kwh = (pw / 1000.0) * (seconds / 3600.0)
        rate_no, _ = _rate_for_hour(old_dt.hour)
        if delta_kwh > 0:
            prev_int = int(self.forward_total)
            self.forward_total = round(self.forward_total + delta_kwh, 4)
            self.forward_rates[rate_no - 1] = round(self.forward_rates[rate_no - 1] + delta_kwh, 4)
            m_ok = ["m1", "m2", "m3"]
            if int(self.forward_total) > prev_int:
                gained = int(self.forward_total) - prev_int
                self.green_codes += gained
                m_ok.append("m4")
                self._record_event("3087", "度电赋码", f"新增 {gained} 个绿码（累计 {self.green_codes}）")
            self._mark_flow("metering", m_ok)
        self.clock_dt = new_dt
        self._mark_flow("clock_rate", ["r1", "r4", "r5"])
        triggered: List[str] = []
        if (old_dt.minute // 15) != (new_dt.minute // 15) or seconds >= 900:
            st = new_dt.replace(minute=(new_dt.minute // 15) * 15, second=0).strftime("%Y-%m-%d %H:%M:%S")
            self._record_freeze("5002", st)
            self._record_freeze("500C", st)
            triggered.append("分钟/96区间冻结")
        if old_dt.hour != new_dt.hour or seconds >= 3600:
            st = new_dt.replace(minute=0, second=0).strftime("%Y-%m-%d %H:%M:%S")
            self._record_freeze("5003", st)
            triggered.append("整点冻结")
        if old_dt.date() != new_dt.date():
            st = new_dt.replace(hour=0, minute=0, second=0).strftime("%Y-%m-%d %H:%M:%S")
            self._record_freeze("5004", st)
            triggered.append("日冻结")
        if old_dt.month != new_dt.month:
            st = new_dt.replace(day=1, hour=0, minute=0, second=0).strftime("%Y-%m-%d %H:%M:%S")
            self._record_freeze("5005", st)
            self._record_freeze("5006", st)
            triggered.append("结算日/月冻结")
        return triggered

    def update_env(self, params: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            notes: List[str] = []
            if "voltage_v" in params:
                prev_v = self.voltage_v
                self.voltage_v = max(0.0, min(280.0, float(params["voltage_v"])))
                if prev_v >= 130.0 and self.voltage_v < 130.0:
                    self._mark_flow("storage", ["s1", "s4"])
                    self._record_event("3011", "掉电/欠压", f"电压跌落至 {self.voltage_v:.1f}V，RAM 抢存后休眠", auto_report=True)
                    notes.append("触发掉电抢存与 3011 事件")
            if "current_a" in params:
                self.current_a = max(0.0, min(120.0, float(params["current_a"])))
                if not self.overcurrent_active and self.current_a >= 60.0 and self.relay_closed and self.voltage_v >= 130.0:
                    self.overcurrent_active = True
                    self._record_event("3005", "过流", f"电流达到 {self.current_a:.1f}A (≥60A)", auto_report=True)
                    notes.append("触发过流事件 3005 并主动上报")
                elif self.overcurrent_active and self.current_a < 55.0:
                    self.overcurrent_active = False
            if "pf" in params:
                self.pf = max(0.5, min(1.0, float(params["pf"])))
            if "term_temp_c" in params:
                self.term_temp_c = max(-20.0, min(120.0, float(params["term_temp_c"])))
                if not self.overtemp_active and self.term_temp_c >= self.temp_limit_h:
                    self.overtemp_active = True
                    self._mark_flow("temp_adc", ["t1", "t2", "t3", "t4"])
                    self._record_event("3032", "端子温度报警", f"端子温度 {self.term_temp_c:.1f}℃ ≥ 限值 {self.temp_limit_h:.0f}℃", auto_report=True)
                    notes.append("触发端子超温 3032 并经载波口主动上报")
                elif self.overtemp_active and self.term_temp_c <= self.temp_limit_l:
                    self.overtemp_active = False
                    self._mark_flow("temp_adc", ["t1", "t2"])
                    notes.append("端子温度恢复正常")
                else:
                    self._mark_flow("temp_adc", ["t1", "t2"])
            if "cover_open" in params:
                new_cov = bool(params["cover_open"])
                if not self.cover_open and new_cov:
                    self.cover_open = True
                    self._mark_flow("relay_lcd", ["l5"])
                    self._record_event("301B", "开表盖", "检测到表盖微动开关打开", auto_report=True)
                    notes.append("触发开盖事件 301B 并主动上报")
                else:
                    self.cover_open = new_cov
            if "in_factory" in params:
                self.in_factory = bool(params["in_factory"])
            if "esam_authed" in params:
                self.esam_authed = bool(params["esam_authed"])
            if "lcd_delta" in params:
                self.lcd_page = (self.lcd_page + int(params["lcd_delta"])) % 6
            if "advance" in params:
                adv = str(params["advance"])
                if adv == "min15":
                    sec = (15 - (self.clock_dt.minute % 15)) * 60 - self.clock_dt.second
                    notes.extend(self._integrate_seconds(max(60, sec)))
                elif adv == "hour":
                    sec = (60 - self.clock_dt.minute) * 60 - self.clock_dt.second
                    notes.extend(self._integrate_seconds(max(60, sec)))
                elif adv == "day":
                    nxt = (self.clock_dt + timedelta(days=1)).replace(hour=0, minute=0, second=0)
                    notes.extend(self._integrate_seconds(int((nxt - self.clock_dt).total_seconds())))
                elif adv == "month":
                    y = self.clock_dt.year + (1 if self.clock_dt.month == 12 else 0)
                    m = 1 if self.clock_dt.month == 12 else self.clock_dt.month + 1
                    nxt = datetime(y, m, 1, 0, 0, 0)
                    notes.extend(self._integrate_seconds(int((nxt - self.clock_dt).total_seconds())))
                elif adv == "rate":
                    cur_h = self.clock_dt.hour
                    targets = [h for h in (6, 10, 18, 22) if h > cur_h]
                    nxt = self.clock_dt.replace(hour=targets[0], minute=0, second=0) if targets else (self.clock_dt + timedelta(days=1)).replace(hour=6, minute=0, second=0)
                    notes.extend(self._integrate_seconds(int((nxt - self.clock_dt).total_seconds())))
                    self._mark_flow("clock_rate", ["r1", "r2", "r3", "r4", "r5", "r6"])
            return {"state": self.state_dict(), "notes": notes}

    def step_loop(self) -> Dict[str, Any]:
        with self._lock:
            stages = PROTOTYPES[self.proto_id]["loop_stages"]
            self.loop_idx = (self.loop_idx + 1) % len(stages)
            self._integrate_seconds(5)
            return self.state_dict()

    def run_scenario_step(self, scenario_id: str, step_index: int) -> Dict[str, Any]:
        with self._lock:
            sc = next((s for s in SCENARIOS if s["id"] == scenario_id), None)
            if sc is None or not (0 <= step_index < len(sc["steps"])):
                return {"ok": False, "error": "剧本或步骤不存在"}
            step = sc["steps"][step_index]
            act = step["action"]
            atype = act["type"]
            item = None
            notes: List[str] = []
            if atype == "reset":
                self.reset(act.get("proto_id"))
            elif atype == "env":
                res = self.update_env(act.get("env") or {})
                notes = res.get("notes") or []
                item = self.last_trace if notes else None
            elif atype == "send":
                res = self.send_command(act["cmd_id"], channel=act.get("channel", "CH485"))
                item = res["item"]
            elif atype == "combo":
                res_e = self.update_env(act.get("env") or {})
                notes = res_e.get("notes") or []
                res_s = self.send_command(act["cmd_id"], channel=act.get("channel", "CH485"))
                item = res_s["item"]
            elif atype == "reset_and_send":
                self.reset(act.get("proto_id"))
                res_s = self.send_command(act["cmd_id"], channel=act.get("channel", "CH485"))
                item = res_s["item"]
            return {"ok": True, "step": step, "item": item, "notes": notes, "state": self.state_dict()}

    def send_command(self, cmd_id: str, *, channel: str = "CH485", custom_oad: str = "") -> Dict[str, Any]:
        with self._lock:
            piid = self._next_piid()
            self._mark_flow("ports", ["p1", "p2", "p3"])
            if cmd_id == "factory_645":
                entering = not self.in_factory
                payload = bytes.fromhex("0F55FF" if entering else "0FAA00")
                tx = p645.frame_645(0x1F, payload, addr=bytes.fromhex("AA" * 6))
                rx = p645.frame_645(0x9F, b"", addr=bytes.fromhex(self.addr_hex))
                self.in_factory = entering
                self.tx_count += 1
                self.rx_count += 1
                self._mark_flow("comm_bus", ["c1", "c2", "c5"])
                self._mark_flow("esam", ["e2", "e4"])
                item = {
                    "id": f"cmd_{self.tx_count}",
                    "clock": self.clock_dt.strftime("%H:%M:%S"),
                    "channel": channel,
                    "protocol": "645",
                    "title": "645 进入厂内模式" if entering else "645 退出厂内模式",
                    "summary": f"645 C=0x1F 应答 0x9F · 厂内模式已{'开启' if entering else '关闭'}",
                    "dar": 0,
                    "tx_hex": tx.hex(" ").upper(),
                    "rx_hex": rx.hex(" ").upper(),
                    "tx_dissect": dissect_645_deep(tx),
                    "rx_dissect": dissect_645_deep(rx),
                    "path": ["ports", "comm_bus", "esam", "comm_bus", "ports"],
                    "hops": [f"经 {channel} 发送 645 扩展帧 (C=0x1F, 数据已 +0x33)", "协议层核对 CS 校验和", f"切换厂内模式为{'开启' if entering else '关闭'}并返回 0x9F"],
                }
                self._push_history(item)
                return {"item": item, "state": self.state_dict()}

            preset = next((p for p in COMMAND_PRESETS if p["id"] == cmd_id), None)
            op_kind = preset["op"] if preset else "GET"

            if op_kind == "GET_LIST":
                oads = ("40000200", "20000200", "00100401")
                tx_apdu = bytes([0x05, 0x02, piid, len(oads)]) + b"".join(p698.oad_bytes(o) for o in oads) + bytes([0x00])
                tx = p698.encode_frame(tx_apdu, ctrl=0x43)
                d_clk = _encode_dt_s(self.clock_dt)
                d_u = p698.encode_data(p698.D_LongUnsigned, int(round(self.voltage_v * 10)))
                d_e = p698.encode_data(p698.D_DoubleLongUnsigned, int(round(self.forward_total * 10000)))
                rx_apdu = (
                    bytes([0x85, 0x02, piid, 3])
                    + p698.oad_bytes("40000200") + bytes([0x01]) + d_clk
                    + p698.oad_bytes("20000200") + bytes([0x01]) + d_u
                    + p698.oad_bytes("00100401") + bytes([0x01]) + d_e
                    + bytes([0x00, 0x00])
                )
                rx = p698.encode_frame(rx_apdu, ctrl=0xC3)
                self._mark_flow("comm_bus", ["c1", "c2", "c3", "c4", "c5"])
                summary = f"一帧批量读 3 项：表钟={self.clock_dt.strftime('%H:%M:%S')} · 电压={self.voltage_v:.1f}V · 正向总={self.forward_total:.4f} kWh"
                path = ["ports", "comm_bus", "clock_rate", "metering", "comm_bus", "ports"]
                hops = [f"经 {channel} 发送 05 02 NormalList (3个OAD)", "协议层一次并发汇总时钟与计量值", "一帧返回 85 02 含 3 组 AXDR 结果"]
                return self._finish_698(channel, preset["label"], tx, rx, 0, summary, path, hops)

            if op_kind == "GET_RECORD":
                cols = ("20230200", "20210200", "00100401")
                rcsd = bytes([len(cols)]) + b"".join(bytes([0x00]) + p698.oad_bytes(c) for c in cols)
                tx_apdu = bytes([0x05, 0x03, piid]) + p698.oad_bytes("50040200") + bytes([0x09, 0x01]) + rcsd + bytes([0x00])
                tx = p698.encode_frame(tx_apdu, ctrl=0x43)
                latest = self.freezes["5004"][0]
                dt_rec = datetime.strptime(latest["stamp"], "%Y-%m-%d %H:%M:%S")
                row_bytes = (
                    p698.encode_data(p698.D_DoubleLongUnsigned, int(latest["seq"]))
                    + _encode_dt_s(dt_rec)
                    + p698.encode_data(p698.D_DoubleLongUnsigned, int(round(latest["energy"] * 10000)))
                )
                rx_apdu = bytes([0x85, 0x03, piid]) + p698.oad_bytes("50040200") + rcsd + bytes([0x01, 0x01]) + row_bytes + bytes([0x00, 0x00])
                rx = p698.encode_frame(rx_apdu, ctrl=0xC3)
                self._mark_flow("comm_bus", ["c1", "c2", "c3", "c4", "c5"])
                self._mark_flow("freeze_mgr", ["f2", "f3"])
                summary = f"RSD(最近1条) + RCSD(3列) 命中日冻结 #{latest['seq']} · 时标 {latest['stamp']} · 电量 {latest['energy']:.4f} kWh"
                path = ["ports", "comm_bus", "freeze_mgr", "storage", "comm_bus", "ports"]
                hops = ["发送 05 03：RSD=09 01(最近第1条) + RCSD(序号/时标/总电量)", "冻结中心按列过滤，仅提取 3 列核心字段", "返回 85 03 记录表（1 行 × 3 列）"]
                return self._finish_698(channel, preset["label"], tx, rx, 0, summary, path, hops)

            if op_kind == "SECURITY":
                inner_tx = bytes([0x07, 0x01, piid]) + p698.oad_bytes("80008100") + bytes([0x00]) + _encode_timetag(self.clock_dt)
                sid_mac = bytes([0x00, 0x80, 0x16, 0x48, 0x00, 0x04, 0xA1, 0xB2, 0xC3, 0xD4])  # 模拟 SID_MAC 认证标签
                tx_apdu = bytes([0x10, 0x00, len(inner_tx)]) + inner_tx + sid_mac
                tx = p698.encode_frame(tx_apdu, ctrl=0x43)
                dar, summary, path, hops = self._handle_698_action("80008100", channel, with_security=True)
                inner_rx = bytes([0x87, 0x01, piid]) + p698.oad_bytes("80008100") + bytes([dar, 0x00, 0x00, 0x00])
                rx_apdu = bytes([0x90, 0x00, len(inner_rx)]) + inner_rx + bytes([0x01, 0x04, 0xDE, 0xAD, 0xBE, 0xEF])
                rx = p698.encode_frame(rx_apdu, ctrl=0xC3)
                return self._finish_698(channel, preset["label"], tx, rx, dar, summary, path, hops)

            oad = (custom_oad.strip().upper() if cmd_id == "custom_get" else "").replace(" ", "")
            if not oad and preset:
                oad = preset["oad"]
            if len(oad) != 8 or any(c not in "0123456789ABCDEF" for c in oad):
                oad = "00100400"
            oad_b = p698.oad_bytes(oad)

            if op_kind == "GET":
                tx_apdu = bytes([0x05, 0x01, piid]) + oad_b + bytes([0x00])
                tx = p698.encode_frame(tx_apdu, ctrl=0x43)
                dar, data_bytes, summary, path, hops = self._handle_698_get(oad, channel)
                rx_apdu = (bytes([0x85, 0x01, piid]) + oad_b + bytes([0x01]) + data_bytes + bytes([0x00, 0x00])) if dar == 0 else (bytes([0x85, 0x01, piid]) + oad_b + bytes([0x00, dar, 0x00, 0x00]))
            elif op_kind == "SET":
                target_dt = self.clock_dt + timedelta(seconds=30)
                val_bytes = _encode_dt_s(target_dt)
                tx_apdu = bytes([0x06, 0x01, piid]) + oad_b + val_bytes + _encode_timetag(self.clock_dt)
                tx = p698.encode_frame(tx_apdu, ctrl=0x43)
                if self.in_factory or self.esam_authed:
                    self.clock_dt = target_dt
                    self._mark_flow("esam", ["e2", "e3", "e4"])
                    self._mark_flow("clock_rate", ["r1", "r4", "r5"])
                    self._record_event("3016", "校时事件", f"表钟校至 {target_dt.strftime('%Y-%m-%d %H:%M:%S')}")
                    dar = 0
                    summary = f"校时成功 (DAR=0) · TimeTag 校验通过 · 新表钟 {target_dt.strftime('%Y-%m-%d %H:%M:%S')}"
                    path = ["ports", "comm_bus", "esam", "clock_rate", "event_mgr", "storage", "comm_bus", "ports"]
                    hops = [f"经 {channel} 收到带 TimeTag 的 06 01 SET", "ESAM/厂内权限与时间标签均校验通过", "更新 RTC 并记入 3016 校时记录，返回 DAR=0"]
                else:
                    dar = 33
                    self._mark_flow("esam", ["e2"], ["e4"])
                    summary = "拒绝校时 (DAR=33 安全认证错) — 请开启厂内模式或 ESAM 认证"
                    path = ["ports", "comm_bus", "esam", "comm_bus", "ports"]
                    hops = [f"经 {channel} 收到 06 01 SET", "安全门禁拦截：未认证且不在厂内态", "直接返回 DAR=33"]
                rx_apdu = bytes([0x86, 0x01, piid]) + oad_b + bytes([dar, 0x00, 0x00])
            else:
                tx_apdu = bytes([0x07, 0x01, piid]) + oad_b + bytes([0x00]) + _encode_timetag(self.clock_dt)
                tx = p698.encode_frame(tx_apdu, ctrl=0x43)
                dar, summary, path, hops = self._handle_698_action(oad, channel, with_security=False)
                rx_apdu = bytes([0x87, 0x01, piid]) + oad_b + bytes([dar, 0x00, 0x00, 0x00])

            rx = p698.encode_frame(rx_apdu, ctrl=0xC3)
            self._mark_flow("comm_bus", ["c1", "c2", "c3", "c4", "c5"])
            return self._finish_698(channel, preset["label"] if preset else f"自定义读取 {oad}", tx, rx, dar, summary, path, hops)

    def _finish_698(self, channel: str, title: str, tx: bytes, rx: bytes, dar: int, summary: str, path: List[str], hops: List[str]) -> Dict[str, Any]:
        self.tx_count += 1
        self.rx_count += 1
        item = {
            "id": f"cmd_{self.tx_count}",
            "clock": self.clock_dt.strftime("%H:%M:%S"),
            "channel": channel,
            "protocol": "698",
            "title": title,
            "summary": summary,
            "dar": dar,
            "tx_hex": tx.hex(" ").upper(),
            "rx_hex": rx.hex(" ").upper(),
            "tx_dissect": dissect_698_deep(tx),
            "rx_dissect": dissect_698_deep(rx),
            "path": path,
            "hops": hops,
        }
        self._push_history(item)
        return {"item": item, "state": self.state_dict()}

    def _handle_698_get(self, oad: str, channel: str) -> Tuple[int, bytes, str, List[str], List[str]]:
        if oad == "00100401":
            raw = p698.encode_data(p698.D_DoubleLongUnsigned, int(round(self.forward_total * 10000)))
            self._mark_flow("metering", ["m1", "m3"])
            return 0, raw, f"正向有功总槽 (索引01) = {self.forward_total:.4f} kWh", ["ports", "comm_bus", "metering", "storage", "comm_bus", "ports"], [f"经 {channel} 收到 05 01 00100401 (索引01=仅总槽)", "返回单个 uint32 (×10⁻⁴ kWh)，不返回费率数组"]
        if oad.startswith("0010"):
            vals = [self.forward_total, *self.forward_rates]
            raw = p698.encode_data(p698.D_Array, [(p698.D_DoubleLongUnsigned, int(round(v * 10000))) for v in vals])
            self._mark_flow("metering", ["m1", "m2", "m3"])
            summary = f"正向有功 全槽(00) 总={self.forward_total:.4f} · T1={self.forward_rates[0]:.2f} T2={self.forward_rates[1]:.2f} T3={self.forward_rates[2]:.2f} T4={self.forward_rates[3]:.2f} kWh"
            return 0, raw, summary, ["ports", "comm_bus", "metering", "storage", "comm_bus", "ports"], [f"经 {channel} 收到 05 01 {oad} (索引00=全槽数组)", "从电量台账读取总槽与 T1~T4", "编码 array(5 × double-long-unsigned) 返回"]
        if oad.startswith(("2000", "2001")):
            raw = p698.encode_data(p698.D_Struct, [
                (p698.D_LongUnsigned, int(round(self.voltage_v * 10))),
                (p698.D_DoubleLong, int(round(self.current_a * 1000))),
                (p698.D_DoubleLong, int(round(self._power_w() * 10))),
            ])
            self._mark_flow("metering", ["m1", "m5"])
            return 0, raw, f"电压={self.voltage_v:.1f}V · 电流={self.current_a:.2f}A · 功率={self._power_w():.1f}W", ["ports", "comm_bus", "metering", "comm_bus", "ports"], [f"经 {channel} 收到 05 01 {oad}", "读取计量前端瞬时 U/I/P 寄存器", "编码 structure(3字段) 返回"]
        if oad.startswith("2010"):
            raw = p698.encode_data(p698.D_Array, [(p698.D_Long, int(round(self.term_temp_c * 10)))])
            self._mark_flow("temp_adc", ["t1", "t2", "t3"] + (["t4"] if self.overtemp_active else []))
            return 0, raw, f"端子温度={self.term_temp_c:.1f}℃ (触发 {self.temp_limit_h:.0f}℃ / 恢复 {self.temp_limit_l:.0f}℃)", ["ports", "comm_bus", "temp_adc", "comm_bus", "ports"], [f"经 {channel} 收到 05 01 {oad}", "读取端子测温传感值与修正系数", "返回 0.1℃ 有符号整型数组"]
        if oad == "40000200":
            raw = _encode_dt_s(self.clock_dt)
            rno, rname = _rate_for_hour(self.clock_dt.hour)
            self._mark_flow("clock_rate", ["r1", "r2", "r3", "r4", "r5"])
            return 0, raw, f"表钟={self.clock_dt.strftime('%Y-%m-%d %H:%M:%S')} · 当前费率 T{rno}({rname})", ["ports", "comm_bus", "clock_rate", "comm_bus", "ports"], [f"经 {channel} 收到 05 01 40000200", "读取 RTC 日历并走完三级费率判定", "编码 7 字节 date_time_s 返回"]
        if oad == "40010200":
            raw = p698.encode_data(p698.D_OctetString, bytes.fromhex(self.addr_hex))
            return 0, raw, f"通信地址={self.addr_hex}", ["ports", "comm_bus", "storage", "comm_bus", "ports"], [f"读取通信地址 {self.addr_hex}"]
        if oad.startswith("50"):
            code = oad[:4]
            recs = self.freezes.get(code)
            if recs is None:
                return 6, b"", f"冻结对象 {oad} 不存在 (DAR=6)", ["ports", "comm_bus", "freeze_mgr", "comm_bus", "ports"], ["冻结台账未命中，返回 DAR=6"]
            latest = recs[0]
            raw = p698.encode_data(p698.D_Struct, [(p698.D_DoubleLongUnsigned, int(latest["seq"])), (p698.D_DoubleLongUnsigned, int(round(latest["energy"] * 10000)))])
            self._mark_flow("freeze_mgr", ["f2", "f3"])
            return 0, raw, f"冻结 {code} 最新 #{latest['seq']} · {latest['stamp']} · {latest['energy']:.4f} kWh", ["ports", "comm_bus", "freeze_mgr", "storage", "comm_bus", "ports"], [f"读取 {code} 最新冻结记录 #{latest['seq']}"]
        if oad.startswith("30"):
            oi = oad[:4]
            recs = self.events.get(oi)
            if recs is None:
                return 6, b"", f"事件对象 {oad} 不存在 (DAR=6)", ["ports", "comm_bus", "event_mgr", "comm_bus", "ports"], ["事件目录未命中，返回 DAR=6"]
            raw = p698.encode_data(p698.D_DoubleLongUnsigned, len(recs))
            latest_txt = f"最近 @ {recs[0]['stamp']} ({recs[0]['detail']})" if recs else "暂无记录"
            return 0, raw, f"事件 {oi} 累计 {len(recs)} 次 · {latest_txt}", ["ports", "comm_bus", "event_mgr", "storage", "comm_bus", "ports"], [f"从存储区读取 {oi} 事件计数与记录"]
        if oad.startswith("F100"):
            raw = p698.encode_data(p698.D_OctetString, bytes.fromhex("0102030405060708"))
            self._mark_flow("esam", ["e2", "e4"])
            return 0, raw, "ESAM 序列号 0102030405060708（公开信息允许明文读）", ["ports", "comm_bus", "esam", "comm_bus", "ports"], ["读取 ESAM 公开信息"]
        return 6, b"", f"未模拟对象 {oad} (DAR=6 对象不存在)", ["ports", "comm_bus", "comm_bus", "ports"], [f"对象 {oad} 不存在，返回 DAR=6"]

    def _handle_698_action(self, oad: str, channel: str, *, with_security: bool) -> Tuple[int, str, List[str], List[str]]:
        if oad == "50000300":
            stamp = self.clock_dt.strftime("%Y-%m-%d %H:%M:%S")
            self._record_freeze("5000", stamp)
            seq = self.freezes["5000"][0]["seq"]
            return 0, f"瞬时冻结成功 (DAR=0) · 新记录 #{seq} @ {stamp}", ["ports", "comm_bus", "freeze_mgr", "metering", "storage", "comm_bus", "ports"], ["收到瞬时冻结 50000300", "抓取当前表钟与电量快照写入冻结区", f"返回 DAR=0 (#{seq})"]
        if oad in ("80008100", "80008200"):
            is_off = oad == "80008100"
            act_cn = "拉闸" if is_off else "合闸"
            if not (self.in_factory or self.esam_authed):
                self._mark_flow("esam", ["e1", "e2"] if with_security else ["e2"], ["e4"])
                return 33, f"拒绝{act_cn} (DAR=33 安全认证错) — 请先进入厂内模式或开启 ESAM 认证", ["ports", "comm_bus", "esam", "comm_bus", "ports"], [f"经 {channel} 收到远程{act_cn} {oad}", "ESAM/厂内门禁拒绝未授权控制命令", "直接返回 DAR=33"]
            self._mark_flow("esam", ["e1", "e2", "e3", "e4"] if with_security else ["e2", "e3", "e4"])
            self._mark_flow("relay_lcd", ["l1", "l2", "l3", "l4", "l5"])
            self.relay_closed = not is_off
            ev_oi = "301F" if is_off else "3020"
            self._record_event(ev_oi, f"远程{act_cn}", f"命令 {oad} 执行完成，电量 {self.forward_total:.4f} kWh")
            prefix = "SECURITY 安全壳验签通过 · " if with_security else ""
            return 0, f"{prefix}远程{act_cn}成功 (DAR=0) · 继电器: {'合闸供电' if self.relay_closed else '拉闸断电'}", ["ports", "comm_bus", "esam", "relay_lcd", "event_mgr", "storage", "comm_bus", "ports"], [f"经 {channel} 收到{'加密安全壳 ' if with_security else ''}{act_cn} {oad}", "权限与 TimeTag 校验通过", f"驱动磁保持继电器{act_cn}并回检触点", f"记入 {ev_oi} 并刷新 LCD，返回 DAR=0"]
        return 6, f"不支持动作 {oad} (DAR=6)", ["ports", "comm_bus", "comm_bus", "ports"], ["未知动作 OMD，返回 DAR=6"]

    def _lcd_screens(self) -> List[Dict[str, str]]:
        rno, rname = _rate_for_hour(self.clock_dt.hour)
        alarms = [k for k, on in (("端子超温", self.overtemp_active), ("过流", self.overcurrent_active), ("开盖", self.cover_open), ("欠压", self.voltage_v < 130.0)) if on]
        return [
            {"code": "0010", "label": "当前正向有功总", "value": f"{self.forward_total:09.2f}", "unit": "kWh"},
            {"code": f"T{rno}", "label": f"当前费率 T{rno}({rname})", "value": f"{self.forward_rates[rno - 1]:09.2f}", "unit": "kWh"},
            {"code": "U/I", "label": "电压 / 电流 / 功率", "value": f"{self.voltage_v:.1f}V {self.current_a:.1f}A", "unit": f"{self._power_w():.0f}W"},
            {"code": "TEMP", "label": "接线端子温度", "value": f"{self.term_temp_c:.1f}", "unit": "℃"},
            {"code": "TIME", "label": "当前表钟与日期", "value": self.clock_dt.strftime("%m-%d %H:%M:%S"), "unit": self.clock_dt.strftime("%Y")},
            {"code": "STAT", "label": "负荷开关与告警", "value": "合闸供电" if self.relay_closed else "拉闸断电", "unit": " / ".join(alarms) if alarms else "运行正常"},
        ]

    def state_dict(self) -> Dict[str, Any]:
        with self._lock:
            proto = PROTOTYPES[self.proto_id]
            rno, rname = _rate_for_hour(self.clock_dt.hour)
            screens = self._lcd_screens()
            cur_loop = proto["loop_stages"][self.loop_idx % len(proto["loop_stages"])]
            return {
                "proto_id": self.proto_id,
                "prototypes": [{"id": k, "name": v["name"], "tagline": v["tagline"]} for k, v in PROTOTYPES.items()],
                "prototype": proto,
                "workflows": MODULE_WORKFLOWS,
                "node_flow_state": self.node_flow_state,
                "presets": COMMAND_PRESETS,
                "scenarios": SCENARIOS,
                "env": {
                    "voltage_v": self.voltage_v, "current_a": self.current_a, "pf": self.pf,
                    "power_w": self._power_w(), "term_temp_c": self.term_temp_c,
                    "temp_limit_h": self.temp_limit_h, "temp_limit_l": self.temp_limit_l,
                    "overtemp_active": self.overtemp_active, "overcurrent_active": self.overcurrent_active,
                    "battery_v": self.battery_v, "relay_closed": self.relay_closed,
                    "cover_open": self.cover_open, "in_factory": self.in_factory,
                    "esam_authed": self.esam_authed, "clock": self.clock_dt.strftime("%Y-%m-%d %H:%M:%S"),
                    "rate_no": rno, "rate_name": rname, "forward_total": self.forward_total,
                    "forward_rates": list(self.forward_rates), "reverse_total": self.reverse_total,
                    "green_codes": self.green_codes,
                },
                "lcd": {
                    "page": self.lcd_page, "total": len(screens), "current": screens[self.lcd_page % len(screens)],
                    "alarms": {"overtemp": self.overtemp_active, "overcurrent": self.overcurrent_active,
                               "cover": self.cover_open, "factory": self.in_factory,
                               "esam": self.esam_authed, "relay_off": not self.relay_closed},
                },
                "loop": {"index": self.loop_idx, "stage": cur_loop, "stages": proto["loop_stages"]},
                "counters": {"tx": self.tx_count, "rx": self.rx_count, "reports": self.report_count,
                             "freezes": {k: len(v) for k, v in self.freezes.items()},
                             "events": {k: len(v) for k, v in self.events.items()}},
                "freezes": self.freezes,
                "events": self.events,
                "last_trace": self.last_trace,
                "history": self.history[:15],
            }
