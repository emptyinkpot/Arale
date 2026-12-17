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
        {"id": "p4", "title": "上行主动上报轮询", "cond": "载波/无线口发送 0x88 上报并等待 0x08 确认"},
    ],
    "comm_bus": [
        {"id": "c1", "title": "同口双协议识别", "cond": "区分 DL/T645 与 DL/T698.45 帧结构"},
        {"id": "c2", "title": "链路校验 HCS/FCS", "cond": "核对 CRC-16/X.25 或 645 累加和 CS"},
        {"id": "c3", "title": "地址与逻辑/会话路由", "cond": "核对表号、逻辑地址、01链路/02应用连接与09代理"},
        {"id": "c4", "title": "解析服务与 OAD/RSD", "cond": "拆出 05/06/07/08/09/10 服务及 RSD/RCSD/分帧块号"},
        {"id": "c5", "title": "AXDR 编码组帧应答", "cond": "封装 FollowReport、TimeTag、FCS 或 EE 异常回传"},
    ],
    "esam": [
        {"id": "e1", "title": "识别 SECURITY 安全壳", "cond": "判断外层是否为 0x10 明文/密文安全传输封装"},
        {"id": "e2", "title": "核验会话与权限模式", "cond": "公开读放行；写/动作/密文需厂内态或 ESAM MAC"},
        {"id": "e3", "title": "校验 TimeTag 超时", "cond": "核对主站发送时刻与允许延时窗口"},
        {"id": "e4", "title": "门禁放行或拒答", "cond": "授权通过进入业务层，否则返回 DAR=33 / 90 02"},
    ],
    "clock_rate": [
        {"id": "r1", "title": "读取实时 RTC 时钟", "cond": "获取年-月-日-时-分-秒与星期"},
        {"id": "r2", "title": "1级：判公共假日 (4011)", "cond": "命中假日则优先引用假日时段表"},
        {"id": "r3", "title": "2级：判周休日 (4012/4013)", "cond": "命中周休日特征字则采用周休日时段表"},
        {"id": "r4", "title": "3级：查年时区表 (4014)", "cond": "按月日区间定位当前生效日时段表号"},
        {"id": "r5", "title": "查日时段表 (4016)", "cond": "按时分落点输出当前费率号 T1~T4"},
        {"id": "r6", "title": "约定切换点自动切套", "cond": "到达 4008/4009 切换时刻自动启用备用套"},
    ],
    "freeze_mgr": [
        {"id": "f1", "title": "检测周期/切套/动作边界", "cond": "瞬时/分钟/整点/日/结算/月/96区间"},
        {"id": "f2", "title": "查冻结关联配置 (50xx0300)", "cond": "读取本类冻结关联 OAD 清单与深度"},
        {"id": "f3", "title": "抓取瞬时快照打包", "cond": "锁定序号、冻结时标与全部关联对象值"},
        {"id": "f4", "title": "写循环队列指针", "cond": "满存储深度自动覆盖最旧记录"},
        {"id": "f5", "title": "异步落盘与分帧检索", "cond": "支持 05 03/04/05 按 RSD+RCSD 过滤与分块回传"},
    ],
    "event_mgr": [
        {"id": "v1", "title": "监测越限或状态翻转", "cond": "端子超温/过流/掉电/开盖/拉合闸"},
        {"id": "v2", "title": "防抖延时判定", "cond": "持续满足延时阈值才确认事件发生"},
        {"id": "v3", "title": "锁存发生时刻与关联电量", "cond": "记录事件序号、时刻及冻结电量"},
        {"id": "v4", "title": "写入事件循环区", "cond": "更新累计次数并持久化保存"},
        {"id": "v5", "title": "触发 0x88 上报与 0x08 消队", "cond": "入待确认队列，收到主站 08 01 后清除队列"},
    ],
    "storage": [
        {"id": "s1", "title": "RAM 关键区周期 CRC 校验", "cond": "异常时从非易失区自动恢复"},
        {"id": "s2", "title": "热数据与电量写 EEPROM", "cond": "高频变动电量、参数与阈值实时落盘"},
        {"id": "s3", "title": "大批量记录同步至 Flash", "cond": "冻结曲线与事件台账异步块写 Flash"},
        {"id": "s4", "title": "掉电瞬间抢存尾数", "cond": "检测到欠压掉电立即抢存 RAM 电量"},
    ],
    "metering": [
        {"id": "m1", "title": "采样电网瞬时 U / I / PF", "cond": "高频采集有效值与有功/无功功率"},
        {"id": "m2", "title": "功率积分输出能量脉冲", "cond": "按 P·Δt 积分累加微电量尾数"},
        {"id": "m3", "title": "按当前费率号分槽累计", "cond": "同步累加总槽 (01) 与费率槽 (T1~T4)"},
        {"id": "m4", "title": "满 1kWh 触发度电赋码", "cond": "生成绿码计数并记入 3087 事件"},
        {"id": "m5", "title": "周期校表寄存器自检", "cond": "校验增益/相位寄存器一致性"},
    ],
    "temp_adc": [
        {"id": "t1", "title": "采样端子传感器与电池 ADC", "cond": "经 I2C/NTC 读端子温度及电池电压"},
        {"id": "t2", "title": "查温补修正系数", "cond": "按出厂校准参数补偿真实端子温度"},
        {"id": "t3", "title": "判别超温门限", "cond": "对比可配置触发/恢复双门限防抖动"},
        {"id": "t4", "title": "置位告警并通知事件中心", "cond": "驱动 LCD 超温符号并触发 3032 上报"},
    ],
    "relay_lcd": [
        {"id": "l1", "title": "接收跳合闸或保电指令", "cond": "来自通信层已授权的 8000/8001 动作"},
        {"id": "l2", "title": "校验保电与允许条件", "cond": "保电态禁止拉闸，拒答返回 DAR=3"},
        {"id": "l3", "title": "输出磁保持继电器脉冲", "cond": "驱动开关动作并切换供电回路"},
        {"id": "l4", "title": "延时回检触点实际状态", "cond": "状态不符记入 302B 误动作事件"},
        {"id": "l5", "title": "驱动 LCD 循显与告警符", "cond": "刷新保电/拉闸/超温/开盖等状态图标"},
    ],
}

PROTOTYPES: Dict[str, Dict[str, Any]] = {
    "single_chip": {
        "id": "single_chip",
        "name": "单芯远程费控智能电表（含端子测温）",
        "tagline": "单主控 MCU + 独立计量芯片 + 端子测温/双存储/三路通信经典架构",
        "channels": [
            {"id": "CH485", "label": "RS485", "desc": "主力本地抄表与参数配置口（9600bps 8E1）"},
            {"id": "CHHW", "label": "红外", "desc": "近距离非接触维护口（1200bps）"},
            {"id": "CHZB", "label": "载波/无线", "desc": "上行集中器通信与 0x88 主动上报通道"},
        ],
        "nodes": [
            {"id": "ports", "layer": 4, "title": "三路物理通信口", "sub": "红外 · RS485 · 载波", "role": "接收物理链路字节流、帧定界与超时判别；载波口负责 0x88 上行主动上报。", "objects": ["F201 RS485", "F202 红外", "F209 载波"], "x": 40, "y": 24, "w": 250, "h": 72},
            {"id": "comm_bus", "layer": 4, "title": "698 / 645 协议引擎", "sub": "01~10 全服务 · 645 同口", "role": "自动识别 645 与 698 帧，校验 HCS/FCS/CS，处理 01链路/02连接/05读/06写/07动作/08上报/09代理/10安全/EE异常。", "objects": ["01/02/03 会话", "05/06/07 读写动", "08/09/10/EE"], "x": 340, "y": 24, "w": 270, "h": 72},
            {"id": "esam", "layer": 3, "title": "ESAM 安全与权限门禁", "sub": "安全壳 10/90 · 厂内/MAC", "role": "管理明文/密文安全传输(10/90)、TimeTag 校验与写/控权限门禁，未授权拒答 DAR=33。", "objects": ["F100 ESAM", "10/90 安全壳", "TimeTag"], "x": 660, "y": 24, "w": 240, "h": 72},
            {"id": "clock_rate", "layer": 2, "title": "时钟与两套费率引擎", "sub": "RTC · 三级费率判定", "role": "按「假日 → 周休日 → 年时区 → 日时段」输出当前费率号并执行约定切套。", "objects": ["4000 表钟", "4011/4012", "4014/4016"], "x": 40, "y": 134, "w": 250, "h": 78},
            {"id": "freeze_mgr", "layer": 2, "title": "冻结与负荷记录中心", "sub": "瞬时/分钟/日/月/96区", "role": "按周期或动作抓取关联快照，支持 05 03/04 记录抄读与 05 05 分帧续传。", "objects": ["5000 瞬时", "5004 日冻", "500C 96区"], "x": 340, "y": 134, "w": 270, "h": 78},
            {"id": "event_mgr", "layer": 2, "title": "事件记录与上报中心", "sub": "防抖 · 88上报 · 08消队", "role": "监测越限事件并记录台账，经 88 01/02 主动上报，收到主站 08 01 确认后清除队列。", "objects": ["3005 过流", "301F/3020", "3032 超温", "3087 绿码"], "x": 660, "y": 134, "w": 240, "h": 78},
            {"id": "storage", "layer": 3, "title": "双级非易失存储", "sub": "RAM 校验 · EEPROM · Flash", "role": "RAM 周期校验；实时电量/阈值写 EEPROM，冻结与事件记录异步同步至 Flash。", "objects": ["电量台账", "参数阈值", "冻结/事件区"], "x": 340, "y": 248, "w": 270, "h": 74},
            {"id": "metering", "layer": 1, "title": "独立计量前端", "sub": "U/I/P 采样 · 脉冲累计", "role": "高频采集电网瞬时量并分槽累加正/反向有功，满 1kWh 触发度电赋码。", "objects": ["0010 正向", "0020 反向", "2000/2001/2004"], "x": 40, "y": 356, "w": 250, "h": 78},
            {"id": "temp_adc", "layer": 1, "title": "端子测温与电池监测", "sub": "I2C/NTC · 可配门限", "role": "实时采集端子温度与电池电压，越过可配置门限后触发 3032 报警与 0x88 上报。", "objects": ["2010 温度", "30320600 阈值", "电池监测"], "x": 340, "y": 356, "w": 270, "h": 78},
            {"id": "relay_lcd", "layer": 1, "title": "继电器与人机交互", "sub": "拉合闸 · 保电 · LCD", "role": "执行 8000 拉合闸与 8001 保电联锁；驱动段码 LCD 与开盖微动开关检测。", "objects": ["80008100 拉闸", "80008200 合闸", "8001 保电"], "x": 660, "y": 356, "w": 240, "h": 78},
        ],
        "edges": [
            ["ports", "comm_bus", "UART"],
            ["comm_bus", "esam", "安全门禁"],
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
            {"id": "adc", "title": "1. 模拟量与测温采样", "nodes": ["temp_adc"], "desc": "采集端子温度与电池电压，核对超温门限与防抖计时。"},
            {"id": "vector", "title": "2. 定时业务调度", "nodes": ["clock_rate", "freeze_mgr", "event_mgr", "relay_lcd"], "desc": "执行费率判定、冻结/结算触发、LCD 刷新与继电器/开盖巡检。"},
            {"id": "comm1", "title": "3. 通信与电量高优穿插", "nodes": ["ports", "comm_bus", "esam", "storage"], "desc": "处理电量积分、645/698 全服务应答、EEPROM/Flash 同步及 0x88 上报轮询。"},
        ],
    },
    "dual_chip": {
        "id": "dual_chip",
        "name": "双芯物联智能电表（管理芯 + 计量芯）",
        "tagline": "法制计量芯(逻辑1) 与 管理芯(逻辑0) 硬件隔离 + 蓝牙/扩展模组/09代理",
        "channels": [
            {"id": "CH485", "label": "RS485", "desc": "管理芯主抄读口，按逻辑地址路由"},
            {"id": "BLE", "label": "BLE 蓝牙", "desc": "本地蓝牙维护与掌机调试口"},
            {"id": "CHZB", "label": "HPLC/双模", "desc": "上行集中器高速载波与代理透传通道"},
        ],
        "nodes": [
            {"id": "ports", "layer": 4, "title": "多模通信与蓝牙口", "sub": "RS485 · BLE · HPLC", "role": "汇聚多物理通道帧，支持 BLE 本地运维与 HPLC 高速上行上报。", "objects": ["F201 RS485", "F20B BLE", "F209 HPLC"], "x": 40, "y": 24, "w": 250, "h": 72},
            {"id": "comm_bus", "layer": 4, "title": "管理芯 698 协议与代理", "sub": "逻辑0本地 / 逻辑1&09代理", "role": "处理 01~10 全套 698 服务，支持按逻辑地址与 09 代理透传至计量芯/扩展模组。", "objects": ["AF 逻辑路由", "09 代理透传", "10 安全壳"], "x": 340, "y": 24, "w": 270, "h": 72},
            {"id": "esam", "layer": 3, "title": "国网 ESAM 与会话安全", "sub": "02协商 · 10/90 加解密", "role": "管理应用连接会话密钥、明文/密文安全壳加解密与 TimeTag 校验。", "objects": ["02/03 会话", "10/90 安全壳", "F100 ESAM"], "x": 660, "y": 24, "w": 240, "h": 72},
            {"id": "clock_rate", "layer": 2, "title": "双芯时钟同步与费率", "sub": "管理芯RTC ↔ 计量芯校时", "role": "维护双芯表钟一致性并按三级优先级计算当前费率时段。", "objects": ["4000 管理钟", "逻辑1 计量钟", "4014/4016"], "x": 40, "y": 134, "w": 250, "h": 78},
            {"id": "freeze_mgr", "layer": 2, "title": "管理芯冻结与曲线中心", "sub": "11类冻结 · 05 03/04/05", "role": "基于计量芯同步电量生成冻结记录，支持多记录批读与分帧块续传。", "objects": ["5000~5011", "05 04 批记录", "05 05 分帧"], "x": 340, "y": 134, "w": 270, "h": 78},
            {"id": "event_mgr", "layer": 2, "title": "事件与主动上报中心", "sub": "88 01/02 上报 · 08 确认", "role": "聚合计量/模组/开关事件并管理主动上报重试与主站确认消队。", "objects": ["3005/3011", "3032 测温", "88/08 闭环"], "x": 660, "y": 134, "w": 240, "h": 78},
            {"id": "storage", "layer": 3, "title": "内部桥接镜像与 Flash", "sub": "双芯镜像 · 参数 · 台账", "role": "缓存计量芯 6 位高精度镜像、参数配置及海量冻结事件台账。", "objects": ["双芯镜像", "冻结循环区", "事件循环区"], "x": 340, "y": 248, "w": 270, "h": 74},
            {"id": "metering", "layer": 1, "title": "法制计量芯 (逻辑1)", "sub": "独立 MCU · 6位精度", "role": "与管理芯物理隔离，独立完成电能量计量并响应内部桥接/代理抄读。", "objects": ["0010 计量芯", "2000/2001", "AF=0x15"], "x": 40, "y": 356, "w": 250, "h": 78},
            {"id": "temp_adc", "layer": 1, "title": "扩展模组 (测温/感知)", "sub": "4031 模组管理 · 09代理", "role": "可插拔扩展测温模组，支持主站经 09 代理直读端子温度与阈值。", "objects": ["4031 模组", "2010 测温", "09 代理"], "x": 340, "y": 356, "w": 270, "h": 78},
            {"id": "relay_lcd", "layer": 1, "title": "负荷开关与本地人机", "sub": "8000 拉合闸 · 8001 保电", "role": "执行保电联锁与负荷通断控制，驱动段码屏显示与开盖检测。", "objects": ["8000 拉合闸", "8001 保电", "301B 开盖"], "x": 660, "y": 356, "w": 240, "h": 78},
        ],
        "edges": [
            ["ports", "comm_bus", "多口帧"],
            ["comm_bus", "esam", "会话/安全"],
            ["comm_bus", "clock_rate", "双芯校时"],
            ["comm_bus", "freeze_mgr", "冻结服务"],
            ["comm_bus", "event_mgr", "上报闭环"],
            ["comm_bus", "storage", "桥接/代理"],
            ["metering", "storage", "高精度同步"],
            ["temp_adc", "storage", "模组总线"],
            ["temp_adc", "event_mgr", "超温事件"],
            ["freeze_mgr", "storage", "曲线存储"],
            ["event_mgr", "storage", "事件落盘"],
            ["relay_lcd", "event_mgr", "开关事件"],
            ["comm_bus", "relay_lcd", "控制/保电"],
        ],
        "loop_stages": [
            {"id": "bridge", "title": "1. 双芯桥接同步", "nodes": ["metering", "storage", "clock_rate"], "desc": "管理芯读取计量芯高精度电量与表钟，刷新本地镜像。"},
            {"id": "biz", "title": "2. 管理芯业务调度", "nodes": ["clock_rate", "freeze_mgr", "event_mgr", "relay_lcd"], "desc": "执行费率切换、冻结触发、事件防抖与保电/触点巡检。"},
            {"id": "route", "title": "3. 协议路由与代理", "nodes": ["ports", "comm_bus", "esam"], "desc": "响应 01~10 全服务与 09 代理透传，处理 0x88 上报队列。"},
            {"id": "mod", "title": "4. 扩展模组巡检", "nodes": ["temp_adc", "event_mgr", "ports"], "desc": "轮询扩展测温模组，越限时触发 3032 主动上报。"},
            {"id": "metro", "title": "5. 计量芯独立计量", "nodes": ["metering"], "desc": "计量芯隔离持续采样并累加高精度电量。"},
        ],
    },
}

COMMAND_PRESETS: List[Dict[str, Any]] = [
    # 01/02/03 链路与应用连接管理
    {"id": "link_login", "group": "sess", "label": "01 00 链路登录 (LOGIN)", "proto": "698", "op": "LINK", "oad": "0100", "desc": "LINK-Request 登录预连接，协商心跳周期并返回三时标 81"},
    {"id": "link_hb", "group": "sess", "label": "01 01 链路心跳 (HB)", "proto": "698", "op": "LINK", "oad": "0101", "desc": "LINK-Request 心跳保活帧，电表回传 81 接收/响应时间戳"},
    {"id": "connect_02", "group": "sess", "label": "02 00 建立应用连接", "proto": "698", "op": "CONNECT", "oad": "0200", "desc": "CONNECT-Request 协商版本 0x0017、一致性块与最大帧长，开启应用会话"},
    {"id": "release_03", "group": "sess", "label": "03 00 断开应用连接", "proto": "698", "op": "RELEASE", "oad": "0300", "desc": "RELEASE-Request 释放应用连接并清除当前 ESAM 会话授权"},
    # 05 读取服务 (05 01 ~ 05 05)
    {"id": "get_energy", "group": "get", "label": "05 01 读全槽电量 (00)", "proto": "698", "op": "GET", "oad": "00100400", "desc": "GET-Request-Normal：索引 00 返回总+T1~T4 完整数组"},
    {"id": "get_energy_slot1", "group": "get", "label": "05 01 仅读总槽 (01)", "proto": "698", "op": "GET", "oad": "00100401", "desc": "索引 01 仅返回总槽 uint32，对比索引 00 帧长差异"},
    {"id": "get_uip", "group": "get", "label": "05 01 读电压电流功率", "proto": "698", "op": "GET", "oad": "20000200", "desc": "读取计量前端瞬时 U / I / P 结构体"},
    {"id": "get_temp", "group": "get", "label": "05 01 读端子温度", "proto": "698", "op": "GET", "oad": "20100200", "desc": "读取端子测温值与当前超温门限"},
    {"id": "get_clock", "group": "get", "label": "05 01 读表钟与费率", "proto": "698", "op": "GET", "oad": "40000200", "desc": "读取 7 字节 date_time_s 与当前生效费率号"},
    {"id": "get_event_temp", "group": "get", "label": "05 01 读超温事件", "proto": "698", "op": "GET", "oad": "30320200", "desc": "读取 3032 端子超温事件累计次数与最新详情"},
    {"id": "get_list_0502", "group": "get", "label": "05 02 批量读 3 项", "proto": "698", "op": "GET_LIST", "oad": "40000200", "desc": "GET-Request-NormalList：一帧并发读表钟+电压+总电量"},
    {"id": "get_record_0503", "group": "get", "label": "05 03 记录读日冻结", "proto": "698", "op": "GET_RECORD", "oad": "50040200", "desc": "GET-Request-Record：Selector9(最近1条) + RCSD(3列)"},
    {"id": "get_reclist_0504", "group": "get", "label": "05 04 批量记录读 (2表)", "proto": "698", "op": "GET_RECLIST", "oad": "50040200", "desc": "GET-Request-RecordList：一帧同时抄日冻结 5004 + 96 区间 500C"},
    {"id": "get_next_0505", "group": "get", "label": "05 05 分帧续传下一块", "proto": "698", "op": "GET_NEXT", "oad": "500C0200", "desc": "GET-Request-Next：按块号拉取大记录分帧响应 (85 05 末块标识)"},
    # 06 设置服务 (06 01 ~ 06 03)
    {"id": "set_clock", "group": "set", "label": "06 01 写表钟 (+TimeTag)", "proto": "698", "op": "SET", "oad": "40000200", "desc": "SET-Request-Normal：推进表钟 +30s 并带 TimeTag（需授权）"},
    {"id": "set_list_0602", "group": "set", "label": "06 02 批量设超温阈值", "proto": "698", "op": "SET_LIST", "oad": "30320600", "desc": "SET-Request-NormalList：同时设置触发/恢复温度门限并更新状态"},
    {"id": "set_then_get_0603", "group": "set", "label": "06 03 写后立即回读", "proto": "698", "op": "SET_GET", "oad": "40000200", "desc": "SET-Then-Get：写表钟并在同一帧 86 03 返回写入 DAR 与读回新值"},
    # 07 动作控制服务 (07 01 ~ 07 03)
    {"id": "action_freeze", "group": "act", "label": "07 01 触发瞬时冻结", "proto": "698", "op": "ACTION", "oad": "50000300", "desc": "ACTION-Request-Normal 触发 5000 瞬时冻结落盘"},
    {"id": "relay_off", "group": "act", "label": "07 01 明文拉闸 (8000)", "proto": "698", "op": "ACTION", "oad": "80008100", "desc": "未授权返 DAR=33；已保电返 DAR=3；通过则断电并记 301F"},
    {"id": "relay_on", "group": "act", "label": "07 01 远程合闸 (8000)", "proto": "698", "op": "ACTION", "oad": "80008200", "desc": "闭合继电器恢复供电并记入 3020 合闸事件"},
    {"id": "keep_power_toggle", "group": "act", "label": "07 01 保电投入/解除", "proto": "698", "op": "ACTION", "oad": "80017F00", "desc": "切换 8001 保电状态（保电中拉闸将被继电器模块联锁拒绝）"},
    {"id": "action_list_0702", "group": "act", "label": "07 02 批量动作 (冻+清)", "proto": "698", "op": "ACT_LIST", "oad": "50000300", "desc": "ACTION-Request-NormalList：一帧执行瞬时冻结 + 清除历史超温计数"},
    {"id": "action_then_get_0703", "group": "act", "label": "07 03 冻结后立即回读", "proto": "698", "op": "ACT_GET", "oad": "50000300", "desc": "ACTION-Then-Get：触发瞬时冻结并在 87 03 同帧带回新快照序号与电量"},
    # 08 上报闭环 & 09 代理服务
    {"id": "report_record_8802", "group": "rpt", "label": "88 02 记录型主动上报", "proto": "698", "op": "RPT_REC", "oad": "30320200", "desc": "电表主动发起 REPORT-Notification-RecordList 并压入待确认队列"},
    {"id": "report_ack_0801", "group": "rpt", "label": "08 01 主站确认上报", "proto": "698", "op": "RPT_ACK", "oad": "30320200", "desc": "主站发送 REPORT-Response 确认收悉，清除电表待上报队列"},
    {"id": "proxy_get_0901", "group": "rpt", "label": "09 01 代理读下挂/模组", "proto": "698", "op": "PROXY_GET", "oad": "20100200", "desc": "PROXY-GetRequestList：含目标 TSA 与超时，代理抄读计量芯/测温模组"},
    {"id": "proxy_trans_0907", "group": "rpt", "label": "09 07 透明转发 645 帧", "proto": "698", "op": "PROXY_TRANS", "oad": "F2010201", "desc": "PROXY-TransCommandRequest：经指定端口 OAD 透传原生 645 帧并回传"},
    # 10/90 安全壳 & EE 异常
    {"id": "security_relay_10", "group": "sec", "label": "10 00 安全壳明文+MAC拉闸", "proto": "698", "op": "SECURITY", "oad": "80008100", "desc": "SECURITY-Request(明文+SID_MAC) 包裹内层 07 01 80008100；未认证返 90 02"},
    {"id": "security_cipher_1001", "group": "sec", "label": "10 01 安全壳密文读电量", "proto": "698", "op": "SEC_CIPHER", "oad": "00100401", "desc": "SECURITY-Request(密文+RN_MAC) 演示加密传输与 90 01 密文应答"},
    {"id": "error_ee", "group": "sec", "label": "EE 通用错误应答", "proto": "698", "op": "ERR_EE", "oad": "00000000", "desc": "发送非法服务号 0x3F，触发电表返回 EE Error-Response"},
    # 645-07 同口兼容
    {"id": "read_energy_645", "group": "p645", "label": "645 0x11 读正向总电量", "proto": "645", "op": "CMD645", "oad": "00010000", "desc": "DL/T645-07 读 DI=00010000，对比 BCD 小端与逐字节 +0x33 编码"},
    {"id": "factory_645", "group": "p645", "label": "645 0x1F 切厂内模式", "proto": "645", "op": "CMD645", "oad": "0x1F", "desc": "DL/T645 扩展命令 0x1F 进出厂内编程态（应答 0x9F）"},
]

SCENARIOS: List[Dict[str, Any]] = [
    {
        "id": "full_session",
        "title": "剧本 1：698 完整会话生命周期 (01→02→06 03→07 03→03)",
        "desc": "完整走通链路登录、应用连接协商、写后读、动作后读与释放连接。",
        "steps": [
            {"title": "01 00 链路登录", "explain": "终端/主站先发 LINK-Request 建立链路心跳并校对三时间戳。", "action": {"type": "send", "cmd_id": "link_login", "channel": "CH485"}, "focus": "comm_bus"},
            {"title": "02 00 建立应用连接", "explain": "协商协议版本 0x0017、一致性块与 512B 帧长，会话状态置为已连接。", "action": {"type": "send", "cmd_id": "connect_02", "channel": "CH485"}, "focus": "esam"},
            {"title": "06 03 写后立即回读", "explain": "开启授权后一帧内完成表钟写入 + 回读确认，观察 86 03 双结果结构。", "action": {"type": "combo", "env": {"esam_authed": True}, "cmd_id": "set_then_get_0603", "channel": "CH485"}, "focus": "clock_rate"},
            {"title": "07 03 瞬时冻结并回读", "explain": "一帧触发 5000 瞬时冻结并立即带回最新快照序号和电量。", "action": {"type": "send", "cmd_id": "action_then_get_0703", "channel": "CH485"}, "focus": "freeze_mgr"},
            {"title": "03 00 断开应用连接", "explain": "显式释放应用连接，会话标志和 ESAM 认证同步复位。", "action": {"type": "send", "cmd_id": "release_03", "channel": "CH485"}, "focus": "esam"},
        ],
    },
    {
        "id": "sec_relay",
        "title": "剧本 2：安全门禁、保电联锁与 10/90 安全壳拉闸",
        "desc": "亲历未授权拒答(90 02/DAR=33) → 保电拦截(DAR=3) → 解除保电安全壳拉闸 → 合闸。",
        "steps": [
            {"title": "重置为未认证运行态", "explain": "确保非厂内、未认证、非保电初始状态。", "action": {"type": "reset", "proto_id": "single_chip"}, "focus": "esam"},
            {"title": "未认证发 10 00 安全壳拉闸", "explain": "ESAM 验签失败，直接返回 90 02 安全异常响应 (DAR=33)。", "action": {"type": "send", "cmd_id": "security_relay_10", "channel": "CH485"}, "focus": "esam"},
            {"title": "认证后先投入保电再尝试拉闸", "explain": "开启 ESAM 认证并投入保电，观察继电器模块保电联锁拒绝拉闸 (DAR=3)。", "action": {"type": "combo", "env": {"esam_authed": True, "keep_power": True}, "cmd_id": "relay_off", "channel": "CH485"}, "focus": "relay_lcd"},
            {"title": "解除保电并安全壳拉闸成功", "explain": "解除保电后发送 10 00 安全壳拉闸：验签通过 → 继电器断电 → 记 301F。", "action": {"type": "combo", "env": {"keep_power": False}, "cmd_id": "security_relay_10", "channel": "CH485"}, "focus": "relay_lcd"},
            {"title": "发送合闸 (80008200) 恢复供电", "explain": "重新闭合继电器并记入 3020 合闸事件。", "action": {"type": "send", "cmd_id": "relay_on", "channel": "CH485"}, "focus": "relay_lcd"},
        ],
    },
    {
        "id": "rsd_rcsd",
        "title": "剧本 3：吃透 05 全系读取 (01/02/03/04/05 分帧)",
        "desc": "逐帧对比单对象、批量读、单记录、批量记录与分帧续传的 AXDR 结构。",
        "steps": [
            {"title": "05 01 读全槽 (00) vs 总槽 (01)", "explain": "索引 00 返回 5 元素数组，包含总与 T1~T4。", "action": {"type": "send", "cmd_id": "get_energy", "channel": "CH485"}, "focus": "comm_bus"},
            {"title": "05 02 批量读 3 个对象", "explain": "一帧并发抄读表钟 + 电压 + 总电量。", "action": {"type": "send", "cmd_id": "get_list_0502", "channel": "CH485"}, "focus": "comm_bus"},
            {"title": "05 03 单记录读 (RSD+RCSD)", "explain": "Selector 9 选最近 1 条日冻结 + RCSD 选 3 列。", "action": {"type": "send", "cmd_id": "get_record_0503", "channel": "CH485"}, "focus": "freeze_mgr"},
            {"title": "05 04 批量记录读 (日冻+96区)", "explain": "一帧内同时抄两张冻结记录表，观察 85 04 多表嵌套树。", "action": {"type": "send", "cmd_id": "get_reclist_0504", "channel": "CH485"}, "focus": "freeze_mgr"},
            {"title": "05 05 分帧拉取后续数据块", "explain": "大记录分块传输：主站带块号发 05 05，电表回传 85 05 末块。", "action": {"type": "send", "cmd_id": "get_next_0505", "channel": "CH485"}, "focus": "freeze_mgr"},
        ],
    },
    {
        "id": "overtemp_report",
        "title": "剧本 4：端子超温 → 88 主动上报 → 08 确认消队",
        "desc": "完整演练传感器越限、记录型上报与主站确认消队的闭环。",
        "steps": [
            {"title": "注入高温 82.5℃ 触发 3032 与 88 01 上报", "explain": "越过 75℃ 限值触发超温事件并压入待确认上报队列。", "action": {"type": "env", "env": {"term_temp_c": 82.5}}, "focus": "event_mgr"},
            {"title": "发送 88 02 记录型主动上报", "explain": "观察带 RCSD 选列的记录型上报帧结构。", "action": {"type": "send", "cmd_id": "report_record_8802", "channel": "CHZB"}, "focus": "event_mgr"},
            {"title": "主站回发 08 01 确认上报并清队列", "explain": "主站应答确认后，电表待确认队列归零，停止重传。", "action": {"type": "send", "cmd_id": "report_ack_0801", "channel": "CHZB"}, "focus": "ports"},
            {"title": "降温至 60℃ 恢复正常", "explain": "低于滞回恢复阈值 65℃，超温告警自动解除。", "action": {"type": "env", "env": {"term_temp_c": 60.0}}, "focus": "temp_adc"},
        ],
    },
    {
        "id": "proxy_dual",
        "title": "剧本 5：双芯物联表 09 代理抄读与透明转发",
        "desc": "演示双芯架构下经管理芯 09 01 代理抄读测温模组及 09 07 透传 645 帧。",
        "steps": [
            {"title": "切换至双芯物联表并经 09 01 代理抄读", "explain": "管理芯解析 TSA 与超时后代理抄读扩展测温模组与计量芯。", "action": {"type": "reset_and_send", "proto_id": "dual_chip", "cmd_id": "proxy_get_0901", "channel": "CHZB"}, "focus": "comm_bus"},
            {"title": "经 09 07 透明转发 645 读电量帧", "explain": "698 外壳携带端口 OAD 与原生 645 字节流，透传并返回下挂应答。", "action": {"type": "send", "cmd_id": "proxy_trans_0907", "channel": "CHZB"}, "focus": "ports"},
            {"title": "645 0x11 本地直抄对比", "explain": "对比同口原生 645 帧的 BCD 与 +0x33 编码方式。", "action": {"type": "send", "cmd_id": "read_energy_645", "channel": "CH485"}, "focus": "comm_bus"},
        ],
    },
    {
        "id": "rate_freeze",
        "title": "剧本 6：费率切套、掉电抢存与跨日/跨月冻结",
        "desc": "观察时钟快进与欠压如何自动驱动多级冻结、事件与 RAM 抢存。",
        "steps": [
            {"title": "快进切费率时段 (T1峰 → T3尖)", "explain": "按三级优先级重算费率并触发整点冻结。", "action": {"type": "env", "env": {"advance": "rate"}}, "focus": "clock_rate"},
            {"title": "跨零点触发日冻结并用 05 03 回读", "explain": "零点自动落盘日冻结 5004，随后用 RSD+RCSD 捞取新记录。", "action": {"type": "combo", "env": {"advance": "day"}, "cmd_id": "get_record_0503", "channel": "CH485"}, "focus": "freeze_mgr"},
            {"title": "电压骤降至 80V 触发掉电抢存与 3011", "explain": "瞬时功率归零、抢存 RAM 尾数至 EEPROM 并主动上报 3011。", "action": {"type": "env", "env": {"voltage_v": 80.0}}, "focus": "storage"},
            {"title": "恢复 220V 并跨月生成结算/月冻结", "explain": "恢复计量并生成 5005 结算日冻结与 5006 月冻结。", "action": {"type": "env", "env": {"voltage_v": 220.0, "advance": "month"}}, "focus": "freeze_mgr"},
        ],
    },
]

_OAD_NAMES = {
    "0010": "正向有功电能", "0020": "反向有功电能", "2000": "电压", "2001": "电流",
    "2004": "有功功率", "2010": "端子温度", "2021": "冻结时间", "2023": "冻结序号",
    "3005": "过流事件", "3011": "掉电事件", "3016": "校时事件", "301B": "开盖事件",
    "301F": "拉闸事件", "3020": "合闸事件", "3032": "端子超温报警", "3087": "度电赋码事件",
    "4000": "电表时钟", "4001": "通信地址", "4002": "表号", "4014": "年时区表", "4016": "日时段表",
    "4300": "电气设备", "4400": "应用连接", "5000": "瞬时冻结", "5002": "分钟冻结",
    "5003": "小时冻结", "5004": "日冻结", "5005": "结算日冻结", "5006": "月冻结",
    "500C": "96区间冻结", "8000": "远程控制", "8001": "保电控制", "F100": "ESAM安全模块",
    "F201": "RS485口", "F209": "载波口",
}

_TAG_NAMES = {
    0x00: "NULL", 0x01: "array", 0x02: "structure", 0x03: "bool", 0x04: "bit-string",
    0x05: "double-long (i32)", 0x06: "double-long-unsigned (u32)", 0x09: "octet-string",
    0x0A: "visible-string", 0x10: "long (i16)", 0x11: "unsigned (u8)", 0x12: "long-unsigned (u16)",
    0x16: "enum", 0x19: "date_time (10B)", 0x1C: "date_time_s (7B)", 0x51: "OAD", 0x54: "TI", 0x55: "TSA",
}

_DAR_CN = {0: "成功", 1: "硬件失效", 3: "拒绝读写/保电拦截", 4: "对象未定义", 6: "对象不存在", 8: "越界", 33: "安全认证错(未授权)"}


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
    idx_txt = "全部(00)" if idx == 0 else f"第{idx}项" + ("(总槽)" if oi.startswith("00") and idx == 1 else "")
    return f"OI={oi}({name}) · 属性={attr_id}(特征{feat}) · 索引={idx:02X}({idx_txt})"


def _encode_dt_s(dt: datetime) -> bytes:
    return p698.encode_data(p698.D_DateTimeS, dt.strftime("%Y-%m-%d %H:%M:%S"))


def _encode_dt10(dt: datetime) -> bytes:
    # 10字节 date_time: year(2) month day dow hour min sec ms(2)
    dow = (dt.weekday() + 1) % 7
    return dt.year.to_bytes(2, "big") + bytes([dt.month, dt.day, dow, dt.hour, dt.minute, dt.second, 0x00, 0x00])


def _encode_timetag(dt: datetime, seconds: int = 60) -> bytes:
    dt_raw = _encode_dt_s(dt)[1:]
    return bytes([0x01]) + dt_raw + bytes([0x00]) + seconds.to_bytes(2, "big")


def _encode_bcd_energy_645(kwh: float) -> bytes:
    val = int(round(max(0.0, kwh) * 100))  # 0.01 kWh
    s = f"{val:08d}"[-8:]
    pairs = [s[i:i + 2] for i in range(0, 8, 2)]
    return bytes(int(p, 16) for p in reversed(pairs))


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
    elif tag == 0x04 and pos < len(buf):
        bits = buf[pos]
        pos += 1
        nbytes = (bits + 7) // 8
        raw = buf[pos:pos + nbytes]
        pos += nbytes
        val_txt = f"{bits}b ({raw.hex().upper()})"
    elif tag == 0x05 and pos + 4 <= len(buf):
        val_txt = str(int.from_bytes(buf[pos:pos + 4], "big", signed=True))
        pos += 4
    elif tag == 0x06 and pos + 4 <= len(buf):
        v = int.from_bytes(buf[pos:pos + 4], "big", signed=False)
        val_txt = f"{v} (×10⁻⁴={v / 10000:.4f})"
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
        val_txt = f"{v} (×0.1={v / 10:.1f})"
        pos += 2
    elif tag in (0x11, 0x16) and pos < len(buf):
        val_txt = f"{buf[pos]} (0x{buf[pos]:02X})"
        pos += 1
    elif tag == 0x12 and pos + 2 <= len(buf):
        v = int.from_bytes(buf[pos:pos + 2], "big", signed=False)
        val_txt = f"{v} (×0.1={v / 10:.1f})"
        pos += 2
    elif tag == 0x19 and pos + 10 <= len(buf):
        b = buf[pos:pos + 10]
        yr = int.from_bytes(b[0:2], "big")
        val_txt = f"{yr:04d}-{b[2]:02d}-{b[3]:02d} {b[5]:02d}:{b[6]:02d}:{b[7]:02d}"
        pos += 10
    elif tag == 0x1C and pos + 7 <= len(buf):
        b = buf[pos:pos + 7]
        yr = int.from_bytes(b[0:2], "big")
        val_txt = f"{yr:04d}-{b[2]:02d}-{b[3]:02d} {b[4]:02d}:{b[5]:02d}:{b[6]:02d}"
        pos += 7
    elif tag == 0x51 and pos + 4 <= len(buf):
        oh = buf[pos:pos + 4].hex().upper()
        val_txt = f"{oh} ({_OAD_NAMES.get(oh[:4], oh)})"
        pos += 4
    else:
        val_txt = buf[pos:].hex(" ").upper()
        pos = len(buf)
    return {"tag": f"0x{tag:02X}", "type": tname, "hex": buf[start:pos].hex(" ").upper(), "value": val_txt, "children": children}, pos


def _parse_timetag_tail(buf: bytes, pos: int) -> List[Dict[str, str]]:
    segs: List[Dict[str, str]] = []
    if pos >= len(buf):
        return segs
    flag = buf[pos]
    if flag == 0x00:
        segs.append({"label": "TimeTag", "hex": "00", "desc": "无时间标签 (00)", "cls": "seg-head"})
    elif flag == 0x01 and pos + 11 <= len(buf):
        dt_b = buf[pos + 1:pos + 8]
        ti_b = buf[pos + 8:pos + 11]
        yr = int.from_bytes(dt_b[0:2], "big")
        unit_cn = {0: "秒", 1: "分", 2: "时", 3: "日"}.get(ti_b[0], f"u{ti_b[0]}")
        iv = int.from_bytes(ti_b[1:3], "big")
        dt_s = f"{yr:04d}-{dt_b[2]:02d}-{dt_b[3]:02d} {dt_b[4]:02d}:{dt_b[5]:02d}:{dt_b[6]:02d}"
        segs.append({"label": "TimeTag", "hex": buf[pos:pos + 11].hex(" ").upper(), "desc": f"发送 {dt_s} · 允许延时 {iv}{unit_cn}", "cls": "seg-ctrl"})
    else:
        segs.append({"label": "尾部附加", "hex": buf[pos:].hex(" ").upper(), "desc": "FollowReport / TimeTag", "cls": "seg-head"})
    return segs


def _fmt_dt10(b: bytes) -> str:
    if len(b) < 10:
        return b.hex().upper()
    yr = int.from_bytes(b[0:2], "big")
    return f"{yr:04d}-{b[2]:02d}-{b[3]:02d} {b[5]:02d}:{b[6]:02d}:{b[7]:02d}"


def _dissect_apdu_deep(apdu: bytes, depth: int = 0) -> Tuple[List[Dict[str, str]], List[Dict[str, Any]]]:
    segs: List[Dict[str, str]] = []
    tree: List[Dict[str, Any]] = []
    if len(apdu) < 2:
        return [{"label": "APDU", "hex": apdu.hex(" ").upper(), "desc": "过短 APDU", "cls": "seg-data"}], []

    svc = apdu[0]

    # 10 / 90 安全传输安全壳
    if svc in (0x10, 0x90) and depth == 0 and len(apdu) >= 3:
        sub = apdu[1]
        is_req = svc == 0x10
        mode_cn = {0: "明文应用单元", 1: "密文应用单元", 2: "安全异常 DAR"}.get(sub, f"模式 {sub}")
        segs.append({"label": "安全壳服务", "hex": f"{svc:02X} {sub:02X}", "desc": f"{'SECURITY-Request (0x10)' if is_req else 'SECURITY-Response (0x90)'} · {mode_cn}", "cls": "seg-crc"})
        if svc == 0x90 and sub == 0x02:
            dar = apdu[2]
            segs.append({"label": f"安全异常 DAR={dar}", "hex": f"{dar:02X}", "desc": f"安全认证失败：DAR={dar} ({_DAR_CN.get(dar, '异常')})", "cls": "seg-crc"})
            tree.append({"tag": "90 02", "type": "SECURITY-Response 异常", "hex": f"{dar:02X}", "value": f"DAR={dar} ({_DAR_CN.get(dar, '')})", "children": []})
            return segs, tree
        ln = apdu[2]
        inner = apdu[3:3 + ln]
        segs.append({"label": f"载荷长 ({ln}B)", "hex": f"{ln:02X}", "desc": f"安全壳内层载荷 {ln} 字节", "cls": "seg-len"})
        if sub == 0x00:
            in_segs, in_tree = _dissect_apdu_deep(inner, depth + 1)
            segs.extend(in_segs)
        else:
            segs.append({"label": "密文单元", "hex": inner.hex(" ").upper(), "desc": "对称加密后的内层 APDU 密文（需会话密钥解密）", "cls": "seg-data"})
            in_tree = [{"tag": "CIPHER", "type": "加密应用单元", "hex": inner.hex(" ").upper(), "value": f"{len(inner)} 字节密文", "children": []}]
        mac_tail = apdu[3 + ln:]
        if mac_tail:
            mac_kind = {0: "SID_MAC", 1: "RN", 2: "RN_MAC", 3: "SID"}.get(mac_tail[0], f"校验{mac_tail[0]}")
            segs.append({"label": f"认证域 ({mac_kind})", "hex": mac_tail.hex(" ").upper(), "desc": f"ESAM {mac_kind} 完整性/防重放校验域", "cls": "seg-crc"})
        tree.append({"tag": f"0x{svc:02X}", "type": f"SECURITY ({mode_cn})", "hex": f"{svc:02X} {sub:02X}", "value": f"载荷 {ln}B + 校验 {len(mac_tail)}B", "children": in_tree})
        return segs, tree

    # EE 通用错误响应
    if svc == 0xEE and len(apdu) >= 3:
        piid, err_type = apdu[1], apdu[2]
        err_cn = {1: "APDU无法解析", 2: "服务不支持", 255: "其它错误"}.get(err_type, f"错误码 {err_type}")
        segs.append({"label": "EE 异常", "hex": apdu[:2].hex(" ").upper(), "desc": f"ERROR-Response · PIID=0x{piid:02X}", "cls": "seg-crc"})
        segs.append({"label": "错误类型", "hex": f"{err_type:02X}", "desc": err_cn, "cls": "seg-crc"})
        tree.append({"tag": "0xEE", "type": "ERROR-Response", "hex": apdu.hex(" ").upper(), "value": err_cn, "children": []})
        return segs, tree

    # 01 / 81 预连接链路管理
    if svc in (0x01, 0x81) and len(apdu) >= 3:
        piid = apdu[1]
        segs.append({"label": "链路服务/PIID", "hex": apdu[:2].hex(" ").upper(), "desc": f"{'LINK-Request (0x01)' if svc == 0x01 else 'LINK-Response (0x81)'} · PIID=0x{piid:02X}", "cls": "seg-svc"})
        if svc == 0x01 and len(apdu) >= 15:
            lt = apdu[2]
            lt_cn = {0: "登录 LOGIN", 1: "心跳 HEARTBEAT", 2: "退出 LOGOUT"}.get(lt, f"类型{lt}")
            hb = int.from_bytes(apdu[3:5], "big")
            dt_s = _fmt_dt10(apdu[5:15])
            segs.append({"label": "请求类型", "hex": f"{lt:02X}", "desc": lt_cn, "cls": "seg-ctrl"})
            segs.append({"label": "心跳周期", "hex": apdu[3:5].hex(" ").upper(), "desc": f"{hb} 秒", "cls": "seg-len"})
            segs.append({"label": "请求时标", "hex": apdu[5:15].hex(" ").upper(), "desc": dt_s, "cls": "seg-data"})
            tree.append({"tag": "01", "type": f"LINK-Request ({lt_cn})", "hex": "", "value": f"心跳={hb}s · {dt_s}", "children": []})
        elif svc == 0x81 and len(apdu) >= 33:
            res = apdu[2]
            t1, t2, t3 = _fmt_dt10(apdu[3:13]), _fmt_dt10(apdu[13:23]), _fmt_dt10(apdu[23:33])
            segs.append({"label": "结果码", "hex": f"{res:02X}", "desc": f"bit7时钟可信={res >> 7} · 结果={res & 0x07} (0=成功)", "cls": "seg-svc"})
            segs.append({"label": "请求时标", "hex": apdu[3:13].hex(" ").upper(), "desc": t1, "cls": "seg-data"})
            segs.append({"label": "收到时标", "hex": apdu[13:23].hex(" ").upper(), "desc": t2, "cls": "seg-data"})
            segs.append({"label": "响应时标", "hex": apdu[23:33].hex(" ").upper(), "desc": t3, "cls": "seg-data"})
            tree.append({"tag": "81", "type": "LINK-Response (三时标)", "hex": f"{res:02X}", "value": f"成功 · 响应 {t3}", "children": [
                {"tag": "T1", "type": "请求时刻", "hex": "", "value": t1, "children": []},
                {"tag": "T2", "type": "收到时刻", "hex": "", "value": t2, "children": []},
                {"tag": "T3", "type": "响应时刻", "hex": "", "value": t3, "children": []},
            ]})
        return segs, tree

    # 02 / 82 应用连接管理
    if svc in (0x02, 0x82) and len(apdu) >= 4:
        piid = apdu[1]
        segs.append({"label": "连接服务/PIID", "hex": apdu[:2].hex(" ").upper(), "desc": f"{'CONNECT-Request (0x02)' if svc == 0x02 else 'CONNECT-Response (0x82)'} · PIID=0x{piid:02X}", "cls": "seg-svc"})
        if svc == 0x02 and len(apdu) >= 36:
            ver = int.from_bytes(apdu[2:4], "big")
            tx_max = int.from_bytes(apdu[28:30], "big")
            rx_max = int.from_bytes(apdu[30:32], "big")
            win = apdu[32]
            proc_max = int.from_bytes(apdu[33:35], "big")
            timeout = int.from_bytes(apdu[35:39], "big") if len(apdu) >= 39 else 0
            segs.append({"label": "协议版本", "hex": apdu[2:4].hex(" ").upper(), "desc": f"v0x{ver:04X}", "cls": "seg-ctrl"})
            segs.append({"label": "协议一致性(8B)", "hex": apdu[4:12].hex(" ").upper(), "desc": "64-bit ProtocolConformance", "cls": "seg-oad"})
            segs.append({"label": "功能一致性(16B)", "hex": apdu[12:28].hex(" ").upper(), "desc": "128-bit FunctionConformance", "cls": "seg-oad"})
            segs.append({"label": "帧长/窗口/超时", "hex": apdu[28:39].hex(" ").upper(), "desc": f"发{tx_max}B · 收{rx_max}B · 窗{win} · 处理{proc_max}B · 超时{timeout}s", "cls": "seg-len"})
            if len(apdu) > 39:
                segs.append({"label": "认证机制", "hex": apdu[39:].hex(" ").upper(), "desc": "ConnectMechanismInfo (00=公共连接)", "cls": "seg-crc"})
            tree.append({"tag": "02", "type": "CONNECT-Request 协商参数", "hex": f"0x{ver:04X}", "value": f"帧长 {tx_max}/{rx_max}B · 窗口 {win} · 超时 {timeout}s", "children": []})
        elif svc == 0x82 and len(apdu) >= 40:
            fac = apdu[2:6].decode("ascii", errors="replace")
            ver = int.from_bytes(apdu[6:8], "big")
            tx_max = int.from_bytes(apdu[32:34], "big")
            rx_max = int.from_bytes(apdu[34:36], "big")
            res_code = apdu[-3] if len(apdu) >= 43 else 0
            segs.append({"label": "厂商信息", "hex": apdu[2:6].hex(" ").upper(), "desc": f"厂商代码 {fac}", "cls": "seg-addr"})
            segs.append({"label": "协商版本", "hex": apdu[6:8].hex(" ").upper(), "desc": f"v0x{ver:04X}", "cls": "seg-ctrl"})
            segs.append({"label": "一致性块(24B)", "hex": apdu[8:32].hex(" ").upper(), "desc": "服务器协议+功能一致性块", "cls": "seg-oad"})
            segs.append({"label": "帧长与窗口", "hex": apdu[32:40].hex(" ").upper(), "desc": f"发{tx_max}B / 收{rx_max}B", "cls": "seg-len"})
            segs.append({"label": "连接结果", "hex": apdu[40:].hex(" ").upper(), "desc": f"ConnectResult={res_code} ({'允许建立连接' if res_code == 0 else '拒绝'})", "cls": "seg-svc"})
            tree.append({"tag": "82", "type": "CONNECT-Response 协商达成", "hex": fac, "value": f"允许连接 · v0x{ver:04X} · {tx_max}B", "children": []})
        return segs, tree

    # 03 / 83 断开应用连接
    if svc in (0x03, 0x83):
        piid = apdu[1]
        segs.append({"label": "释放连接/PIID", "hex": apdu[:2].hex(" ").upper(), "desc": f"{'RELEASE-Request (0x03)' if svc == 0x03 else 'RELEASE-Response (0x83)'} · PIID=0x{piid:02X}", "cls": "seg-svc"})
        if svc == 0x83 and len(apdu) >= 3:
            segs.append({"label": "结果", "hex": f"{apdu[2]:02X}", "desc": "00=断开成功", "cls": "seg-svc"})
        if len(apdu) > (3 if svc == 0x83 else 2):
            segs.extend(_parse_timetag_tail(apdu, 3 if svc == 0x83 else 2))
        tree.append({"tag": f"{svc:02X}", "type": "释放应用连接", "hex": apdu.hex(" ").upper(), "value": "OK", "children": []})
        return segs, tree

    if len(apdu) < 3:
        return [{"label": "APDU", "hex": apdu.hex(" ").upper(), "desc": "短 APDU", "cls": "seg-data"}], []

    sub, piid = apdu[1], apdu[2]
    svc_names = {
        (0x05, 0x01): "GET-Request-Normal", (0x05, 0x02): "GET-Request-NormalList",
        (0x05, 0x03): "GET-Request-Record", (0x05, 0x04): "GET-Request-RecordList",
        (0x05, 0x05): "GET-Request-Next",
        (0x85, 0x01): "GET-Response-Normal", (0x85, 0x02): "GET-Response-NormalList",
        (0x85, 0x03): "GET-Response-Record", (0x85, 0x04): "GET-Response-RecordList",
        (0x85, 0x05): "GET-Response-Next",
        (0x06, 0x01): "SET-Request-Normal", (0x06, 0x02): "SET-Request-NormalList",
        (0x06, 0x03): "SET-Then-Get-Request",
        (0x86, 0x01): "SET-Response-Normal", (0x86, 0x02): "SET-Response-NormalList",
        (0x86, 0x03): "SET-Then-Get-Response",
        (0x07, 0x01): "ACTION-Request-Normal", (0x07, 0x02): "ACTION-Request-NormalList",
        (0x07, 0x03): "ACTION-Then-Get-Request",
        (0x87, 0x01): "ACTION-Response-Normal", (0x87, 0x02): "ACTION-Response-NormalList",
        (0x87, 0x03): "ACTION-Then-Get-Response",
        (0x08, 0x01): "REPORT-Response-List", (0x88, 0x01): "REPORT-Notification-List",
        (0x88, 0x02): "REPORT-Notification-RecordList",
        (0x09, 0x01): "PROXY-GetRequestList", (0x89, 0x01): "PROXY-GetResponseList",
        (0x09, 0x07): "PROXY-TransCommandRequest", (0x89, 0x07): "PROXY-TransCommandResponse",
    }
    sname = svc_names.get((svc, sub), f"SVC 0x{svc:02X}.{sub:02X}")
    segs.append({"label": "服务/PIID", "hex": apdu[:3].hex(" ").upper(), "desc": f"{sname} · PIID=0x{piid:02X}", "cls": "seg-svc"})
    pos = 3

    # 05 02 批量读请求
    if (svc, sub) == (0x05, 0x02) and pos < len(apdu):
        cnt = apdu[pos]
        segs.append({"label": "OAD数", "hex": f"{cnt:02X}", "desc": f"批量读取 {cnt} 项", "cls": "seg-len"})
        pos += 1
        ch = []
        for i in range(cnt):
            if pos + 4 <= len(apdu):
                oh = apdu[pos:pos + 4].hex().upper()
                segs.append({"label": f"OAD[{i+1}]", "hex": apdu[pos:pos + 4].hex(" ").upper(), "desc": _oad_explain(oh), "cls": "seg-oad"})
                ch.append({"tag": "OAD", "type": f"#{i+1}", "hex": oh, "value": _oad_explain(oh), "children": []})
                pos += 4
        tree.append({"tag": "05 02", "type": "NormalList", "hex": "", "value": f"{cnt} 项", "children": ch})
        segs.extend(_parse_timetag_tail(apdu, pos))
        return segs, tree

    # 05 03 / 05 04 记录型读请求
    if (svc, sub) in ((0x05, 0x03), (0x05, 0x04)) and pos < len(apdu):
        rec_cnt = 1 if sub == 0x03 else apdu[pos]
        if sub == 0x04:
            segs.append({"label": "记录表数", "hex": f"{rec_cnt:02X}", "desc": f"同时查询 {rec_cnt} 个记录对象", "cls": "seg-len"})
            pos += 1
        tables_ch = []
        for ri in range(rec_cnt):
            if pos + 4 > len(apdu):
                break
            oh = apdu[pos:pos + 4].hex().upper()
            segs.append({"label": f"记录OAD[{ri+1}]" if rec_cnt > 1 else "主记录OAD", "hex": apdu[pos:pos + 4].hex(" ").upper(), "desc": _oad_explain(oh), "cls": "seg-oad"})
            pos += 4
            if pos + 2 <= len(apdu) and apdu[pos] == 0x09:
                nl = apdu[pos + 1]
                segs.append({"label": "RSD选行", "hex": f"09 {nl:02X}", "desc": f"Selector 9：上第 {nl} 条记录", "cls": "seg-ctrl"})
                rsd_n = {"tag": "RSD 09", "type": "Selector 9", "hex": f"09 {nl:02X}", "value": f"最近第 {nl} 条", "children": []}
                pos += 2
            else:
                rsd_n = {"tag": "RSD", "type": "选行器", "hex": apdu[pos:pos + 2].hex(" ").upper(), "value": "RSD", "children": []}
                pos += min(2, len(apdu) - pos)
            rcsd_ch = []
            if pos < len(apdu):
                col_n = apdu[pos]
                segs.append({"label": f"RCSD({col_n}列)", "hex": f"{col_n:02X}", "desc": f"选列 {col_n} 列", "cls": "seg-len"})
                pos += 1
                for ci in range(col_n):
                    if pos + 5 <= len(apdu) and apdu[pos] == 0x00:
                        coh = apdu[pos + 1:pos + 5].hex().upper()
                        segs.append({"label": f"列[{ci+1}]", "hex": apdu[pos:pos + 5].hex(" ").upper(), "desc": _oad_explain(coh), "cls": "seg-oad"})
                        rcsd_ch.append({"tag": "CSD", "type": f"列{ci+1}", "hex": coh, "value": _oad_explain(coh), "children": []})
                        pos += 5
            tables_ch.append({"tag": oh, "type": _OAD_NAMES.get(oh[:4], oh), "hex": oh, "value": f"{len(rcsd_ch)} 列", "children": [rsd_n, *rcsd_ch]})
        tree.append({"tag": f"05 {sub:02X}", "type": sname, "hex": "", "value": f"{len(tables_ch)} 个记录查询", "children": tables_ch})
        segs.extend(_parse_timetag_tail(apdu, pos))
        return segs, tree

    # 05 05 / 85 05 分帧续传
    if (svc, sub) == (0x05, 0x05) and pos + 2 <= len(apdu):
        blk = int.from_bytes(apdu[pos:pos + 2], "big")
        segs.append({"label": "请求块序号", "hex": apdu[pos:pos + 2].hex(" ").upper(), "desc": f"请求第 {blk} 分帧数据块", "cls": "seg-ctrl"})
        pos += 2
        segs.extend(_parse_timetag_tail(apdu, pos))
        tree.append({"tag": "05 05", "type": "GET-Request-Next", "hex": f"{blk:04X}", "value": f"拉取 Block #{blk}", "children": []})
        return segs, tree
    if (svc, sub) == (0x85, 0x05) and pos + 4 <= len(apdu):
        last_f = apdu[pos]
        blk = int.from_bytes(apdu[pos + 1:pos + 3], "big")
        choice = apdu[pos + 3]
        segs.append({"label": "末帧标志", "hex": f"{last_f:02X}", "desc": "01=最后一块 / 00=仍有后续块", "cls": "seg-ctrl"})
        segs.append({"label": "块序号", "hex": apdu[pos + 1:pos + 3].hex(" ").upper(), "desc": f"当前分帧块 #{blk}", "cls": "seg-len"})
        segs.append({"label": "数据域类型", "hex": f"{choice:02X}", "desc": "01=普通对象 / 02=记录块", "cls": "seg-svc"})
        pos += 4
        ch = []
        if pos < len(apdu):
            cnt = apdu[pos]
            pos += 1
            for i in range(cnt):
                if pos + 5 > len(apdu):
                    break
                oh = apdu[pos:pos + 4].hex().upper()
                pos += 5
                dn, pos = _parse_axdr_node(apdu, pos)
                segs.append({"label": f"块项[{i+1}]", "hex": f"{oh} {dn['hex']}", "desc": f"{_OAD_NAMES.get(oh[:4], oh)} = {dn['value']}", "cls": "seg-data"})
                ch.append({"tag": oh, "type": _OAD_NAMES.get(oh[:4], oh), "hex": dn["hex"], "value": dn["value"], "children": dn["children"]})
        tree.append({"tag": "85 05", "type": f"分帧块 #{blk} ({'末块' if last_f else '有后续'})", "hex": "", "value": f"{len(ch)} 项", "children": ch})
        if pos < len(apdu):
            segs.append({"label": "跟随/时标", "hex": apdu[pos:].hex(" ").upper(), "desc": "FollowReport + TimeTag", "cls": "seg-head"})
        return segs, tree

    # 85 02 批量读应答
    if (svc, sub) == (0x85, 0x02) and pos < len(apdu):
        cnt = apdu[pos]
        segs.append({"label": "项数", "hex": f"{cnt:02X}", "desc": f"返回 {cnt} 项", "cls": "seg-len"})
        pos += 1
        ch = []
        for i in range(cnt):
            if pos + 5 > len(apdu):
                break
            oh, choice = apdu[pos:pos + 4].hex().upper(), apdu[pos + 4]
            segs.append({"label": f"OAD[{i+1}]", "hex": apdu[pos:pos + 4].hex(" ").upper(), "desc": _oad_explain(oh), "cls": "seg-oad"})
            pos += 5
            if choice == 0x01:
                dn, pos = _parse_axdr_node(apdu, pos)
                segs.append({"label": f"值[{i+1}]", "hex": dn["hex"], "desc": f"{dn['type']} = {dn['value']}", "cls": "seg-data"})
                ch.append({"tag": oh, "type": _OAD_NAMES.get(oh[:4], oh), "hex": dn["hex"], "value": dn["value"], "children": dn["children"]})
            elif pos < len(apdu):
                dar = apdu[pos]
                pos += 1
                segs.append({"label": f"DAR[{i+1}]", "hex": f"00 {dar:02X}", "desc": f"DAR={dar} ({_DAR_CN.get(dar, '')})", "cls": "seg-crc"})
        tree.append({"tag": "85 02", "type": "NormalList 应答", "hex": "", "value": f"{cnt} 项", "children": ch})
        if pos < len(apdu):
            segs.append({"label": "跟随/时标", "hex": apdu[pos:].hex(" ").upper(), "desc": "FollowReport + TimeTag", "cls": "seg-head"})
        return segs, tree

    # 85 03 / 85 04 / 88 02 记录表应答或记录型上报
    if (svc, sub) in ((0x85, 0x03), (0x85, 0x04), (0x88, 0x02)) and pos < len(apdu):
        tcnt = 1 if sub == 0x03 else apdu[pos]
        if sub != 0x03:
            segs.append({"label": "记录表数", "hex": f"{tcnt:02X}", "desc": f"包含 {tcnt} 张记录表", "cls": "seg-len"})
            pos += 1
        t_nodes = []
        for ti in range(tcnt):
            if pos + 4 > len(apdu):
                break
            oh = apdu[pos:pos + 4].hex().upper()
            segs.append({"label": f"记录OAD[{ti+1}]" if tcnt > 1 else "主记录OAD", "hex": apdu[pos:pos + 4].hex(" ").upper(), "desc": _oad_explain(oh), "cls": "seg-oad"})
            pos += 4
            col_oads: List[str] = []
            if pos < len(apdu):
                col_n = apdu[pos]
                pos += 1
                for ci in range(col_n):
                    if pos + 5 <= len(apdu) and apdu[pos] == 0x00:
                        coh = apdu[pos + 1:pos + 5].hex().upper()
                        col_oads.append(coh)
                        segs.append({"label": f"列[{ci+1}]", "hex": apdu[pos:pos + 5].hex(" ").upper(), "desc": _oad_explain(coh), "cls": "seg-oad"})
                        pos += 5
            row_ch = []
            if pos + 2 <= len(apdu) and apdu[pos] == 0x01:
                rcnt = apdu[pos + 1]
                segs.append({"label": "行数", "hex": f"01 {rcnt:02X}", "desc": f"返回 {rcnt} 行", "cls": "seg-len"})
                pos += 2
                for ri in range(rcnt):
                    c_nodes = []
                    for coh in col_oads:
                        if pos >= len(apdu):
                            break
                        dn, pos = _parse_axdr_node(apdu, pos)
                        segs.append({"label": f"行{ri+1}·{_OAD_NAMES.get(coh[:4], coh[:4])}", "hex": dn["hex"], "desc": f"{dn['type']} = {dn['value']}", "cls": "seg-data"})
                        c_nodes.append({"tag": coh, "type": _OAD_NAMES.get(coh[:4], coh), "hex": dn["hex"], "value": dn["value"], "children": dn["children"]})
                    row_ch.append({"tag": f"Row {ri+1}", "type": f"第 {ri+1} 条", "hex": "", "value": f"{len(c_nodes)} 列", "children": c_nodes})
            t_nodes.append({"tag": oh, "type": _OAD_NAMES.get(oh[:4], oh), "hex": oh, "value": f"{len(row_ch)} 行", "children": row_ch})
        tree.append({"tag": f"{svc:02X} {sub:02X}", "type": sname, "hex": "", "value": f"{len(t_nodes)} 表", "children": t_nodes})
        if pos < len(apdu):
            segs.append({"label": "跟随/时标", "hex": apdu[pos:].hex(" ").upper(), "desc": "FollowReport + TimeTag", "cls": "seg-head"})
        return segs, tree

    # 06 02 / 06 03 批量写 & 写后读请求
    if (svc, sub) in ((0x06, 0x02), (0x06, 0x03)) and pos < len(apdu):
        cnt = apdu[pos]
        segs.append({"label": "项数", "hex": f"{cnt:02X}", "desc": f"{'批量写' if sub == 0x02 else '写后读'} {cnt} 组", "cls": "seg-len"})
        pos += 1
        ch = []
        for i in range(cnt):
            if pos + 4 > len(apdu):
                break
            oh = apdu[pos:pos + 4].hex().upper()
            segs.append({"label": f"写OAD[{i+1}]", "hex": apdu[pos:pos + 4].hex(" ").upper(), "desc": _oad_explain(oh), "cls": "seg-oad"})
            pos += 4
            dn, pos = _parse_axdr_node(apdu, pos)
            segs.append({"label": f"写值[{i+1}]", "hex": dn["hex"], "desc": f"{dn['type']} = {dn['value']}", "cls": "seg-data"})
            rd_txt = ""
            if sub == 0x03 and pos + 5 <= len(apdu):
                roh = apdu[pos:pos + 4].hex().upper()
                delay = apdu[pos + 4]
                segs.append({"label": f"回读OAD[{i+1}]", "hex": apdu[pos:pos + 5].hex(" ").upper(), "desc": f"延时{delay}s回读 {_oad_explain(roh)}", "cls": "seg-ctrl"})
                rd_txt = f" → 读 {roh}"
                pos += 5
            ch.append({"tag": oh, "type": _OAD_NAMES.get(oh[:4], oh), "hex": dn["hex"], "value": dn["value"] + rd_txt, "children": dn["children"]})
        tree.append({"tag": f"06 {sub:02X}", "type": sname, "hex": "", "value": f"{cnt} 组", "children": ch})
        segs.extend(_parse_timetag_tail(apdu, pos))
        return segs, tree

    # 86 02 / 86 03 批量写 & 写后读应答
    if (svc, sub) in ((0x86, 0x02), (0x86, 0x03)) and pos < len(apdu):
        cnt = apdu[pos]
        segs.append({"label": "结果数", "hex": f"{cnt:02X}", "desc": f"共 {cnt} 项应答", "cls": "seg-len"})
        pos += 1
        ch = []
        for i in range(cnt):
            if pos + 5 > len(apdu):
                break
            oh, dar = apdu[pos:pos + 4].hex().upper(), apdu[pos + 4]
            segs.append({"label": f"写DAR[{i+1}]", "hex": apdu[pos:pos + 5].hex(" ").upper(), "desc": f"{oh} DAR={dar} ({_DAR_CN.get(dar, '')})", "cls": "seg-svc" if dar == 0 else "seg-crc"})
            pos += 5
            sub_ch = []
            if sub == 0x03 and pos + 5 <= len(apdu):
                roh, choice = apdu[pos:pos + 4].hex().upper(), apdu[pos + 4]
                pos += 5
                if choice == 0x01:
                    dn, pos = _parse_axdr_node(apdu, pos)
                    segs.append({"label": f"回读值[{i+1}]", "hex": dn["hex"], "desc": f"读回 {roh} = {dn['value']}", "cls": "seg-data"})
                    sub_ch.append({"tag": roh, "type": "回读结果", "hex": dn["hex"], "value": dn["value"], "children": dn["children"]})
            ch.append({"tag": oh, "type": f"DAR={dar}", "hex": f"{dar:02X}", "value": _DAR_CN.get(dar, str(dar)), "children": sub_ch})
        tree.append({"tag": f"86 {sub:02X}", "type": sname, "hex": "", "value": f"{cnt} 项", "children": ch})
        if pos < len(apdu):
            segs.append({"label": "跟随/时标", "hex": apdu[pos:].hex(" ").upper(), "desc": "FollowReport + TimeTag", "cls": "seg-head"})
        return segs, tree

    # 07 02 / 07 03 批量动作 & 动作后读请求
    if (svc, sub) in ((0x07, 0x02), (0x07, 0x03)) and pos < len(apdu):
        cnt = apdu[pos]
        segs.append({"label": "动作数", "hex": f"{cnt:02X}", "desc": f"执行 {cnt} 组动作", "cls": "seg-len"})
        pos += 1
        ch = []
        for i in range(cnt):
            if pos + 4 > len(apdu):
                break
            omd = apdu[pos:pos + 4].hex().upper()
            segs.append({"label": f"OMD[{i+1}]", "hex": apdu[pos:pos + 4].hex(" ").upper(), "desc": _oad_explain(omd), "cls": "seg-oad"})
            pos += 4
            dn, pos = _parse_axdr_node(apdu, pos)
            segs.append({"label": f"参数[{i+1}]", "hex": dn["hex"], "desc": f"{dn['type']} = {dn['value']}", "cls": "seg-data"})
            rd_txt = ""
            if sub == 0x03 and pos + 5 <= len(apdu):
                roh, delay = apdu[pos:pos + 4].hex().upper(), apdu[pos + 4]
                segs.append({"label": f"回读OAD[{i+1}]", "hex": apdu[pos:pos + 5].hex(" ").upper(), "desc": f"延时{delay}s回读 {roh}", "cls": "seg-ctrl"})
                rd_txt = f" → 读 {roh}"
                pos += 5
            ch.append({"tag": omd, "type": _OAD_NAMES.get(omd[:4], omd), "hex": dn["hex"], "value": dn["value"] + rd_txt, "children": []})
        tree.append({"tag": f"07 {sub:02X}", "type": sname, "hex": "", "value": f"{cnt} 组", "children": ch})
        segs.extend(_parse_timetag_tail(apdu, pos))
        return segs, tree

    # 87 02 / 87 03 批量动作 & 动作后读应答
    if (svc, sub) in ((0x87, 0x02), (0x87, 0x03)) and pos < len(apdu):
        cnt = apdu[pos]
        segs.append({"label": "结果数", "hex": f"{cnt:02X}", "desc": f"共 {cnt} 组结果", "cls": "seg-len"})
        pos += 1
        ch = []
        for i in range(cnt):
            if pos + 6 > len(apdu):
                break
            omd, dar, has_d = apdu[pos:pos + 4].hex().upper(), apdu[pos + 4], apdu[pos + 5]
            segs.append({"label": f"动作DAR[{i+1}]", "hex": apdu[pos:pos + 6].hex(" ").upper(), "desc": f"{omd} DAR={dar} ({_DAR_CN.get(dar, '')})", "cls": "seg-svc" if dar == 0 else "seg-crc"})
            pos += 6
            if has_d == 0x01:
                _, pos = _parse_axdr_node(apdu, pos)
            sub_ch = []
            if sub == 0x03 and pos + 5 <= len(apdu):
                roh, choice = apdu[pos:pos + 4].hex().upper(), apdu[pos + 4]
                pos += 5
                if choice == 0x01:
                    dn, pos = _parse_axdr_node(apdu, pos)
                    segs.append({"label": f"回读值[{i+1}]", "hex": dn["hex"], "desc": f"{roh} = {dn['value']}", "cls": "seg-data"})
                    sub_ch.append({"tag": roh, "type": "动作后回读", "hex": dn["hex"], "value": dn["value"], "children": dn["children"]})
            ch.append({"tag": omd, "type": f"DAR={dar}", "hex": f"{dar:02X}", "value": _DAR_CN.get(dar, str(dar)), "children": sub_ch})
        tree.append({"tag": f"87 {sub:02X}", "type": sname, "hex": "", "value": f"{cnt} 组", "children": ch})
        if pos < len(apdu):
            segs.append({"label": "跟随/时标", "hex": apdu[pos:].hex(" ").upper(), "desc": "FollowReport + TimeTag", "cls": "seg-head"})
        return segs, tree

    # 08 01 主站确认主动上报 / 88 01 列表型上报
    if (svc, sub) == (0x08, 0x01) and pos < len(apdu):
        cnt = apdu[pos]
        pos += 1
        ch = []
        for i in range(cnt):
            if pos + 4 <= len(apdu):
                oh = apdu[pos:pos + 4].hex().upper()
                segs.append({"label": f"确认OAD[{i+1}]", "hex": apdu[pos:pos + 4].hex(" ").upper(), "desc": f"主站确认已收悉 {_oad_explain(oh)}", "cls": "seg-oad"})
                ch.append({"tag": oh, "type": "已确认上报对象", "hex": oh, "value": _OAD_NAMES.get(oh[:4], oh), "children": []})
                pos += 4
        segs.extend(_parse_timetag_tail(apdu, pos))
        tree.append({"tag": "08 01", "type": "REPORT-Response-List", "hex": "", "value": f"确认 {len(ch)} 项", "children": ch})
        return segs, tree

    if (svc, sub) == (0x88, 0x01) and pos + 5 <= len(apdu):
        pos += 1
        oh = apdu[pos:pos + 4].hex().upper()
        segs.append({"label": "上报OAD", "hex": apdu[pos:pos + 4].hex(" ").upper(), "desc": _oad_explain(oh), "cls": "seg-oad"})
        pos += 4
        if pos < len(apdu) and apdu[pos] == 0x01:
            pos += 1
            dn, pos = _parse_axdr_node(apdu, pos)
            segs.append({"label": "上报值", "hex": dn["hex"], "desc": f"{dn['type']} = {dn['value']}", "cls": "seg-data"})
            tree.append({"tag": oh, "type": f"88 01 上报 ({_OAD_NAMES.get(oh[:4], oh)})", "hex": dn["hex"], "value": dn["value"], "children": dn["children"]})
        if pos < len(apdu):
            segs.append({"label": "跟随/时标", "hex": apdu[pos:].hex(" ").upper(), "desc": "FollowReport + TimeTag", "cls": "seg-head"})
        return segs, tree

    # 09 01 / 89 01 代理抄读列表
    if (svc, sub) == (0x09, 0x01) and pos + 4 <= len(apdu):
        tot_to = int.from_bytes(apdu[pos:pos + 2], "big")
        segs.append({"label": "总超时", "hex": apdu[pos:pos + 2].hex(" ").upper(), "desc": f"代理总超时 {tot_to}s", "cls": "seg-ctrl"})
        pos += 2
        dev_cnt = apdu[pos]
        pos += 1
        ch = []
        for di in range(dev_cnt):
            if pos + 2 > len(apdu):
                break
            tsa_len = apdu[pos]
            tsa = apdu[pos + 1:pos + 1 + tsa_len].hex().upper()
            segs.append({"label": f"目标TSA[{di+1}]", "hex": apdu[pos:pos + 1 + tsa_len].hex(" ").upper(), "desc": f"被代理设备地址 {tsa}", "cls": "seg-addr"})
            pos += 1 + tsa_len
            sub_to = int.from_bytes(apdu[pos:pos + 2], "big")
            pos += 2
            ocnt = apdu[pos]
            pos += 1
            oads_ch = []
            for oi in range(ocnt):
                if pos + 4 <= len(apdu):
                    oh = apdu[pos:pos + 4].hex().upper()
                    segs.append({"label": f"代理OAD[{oi+1}]", "hex": apdu[pos:pos + 4].hex(" ").upper(), "desc": _oad_explain(oh), "cls": "seg-oad"})
                    oads_ch.append({"tag": oh, "type": _OAD_NAMES.get(oh[:4], oh), "hex": oh, "value": f"超时{sub_to}s", "children": []})
                    pos += 4
            ch.append({"tag": "TSA", "type": f"目标 {tsa}", "hex": tsa, "value": f"{len(oads_ch)} 项", "children": oads_ch})
        tree.append({"tag": "09 01", "type": "PROXY-GetRequestList", "hex": "", "value": f"总超时 {tot_to}s", "children": ch})
        segs.extend(_parse_timetag_tail(apdu, pos))
        return segs, tree

    if (svc, sub) == (0x89, 0x01) and pos < len(apdu):
        dev_cnt = apdu[pos]
        pos += 1
        ch = []
        for di in range(dev_cnt):
            if pos + 2 > len(apdu):
                break
            tsa_len = apdu[pos]
            tsa = apdu[pos + 1:pos + 1 + tsa_len].hex().upper()
            segs.append({"label": f"源TSA[{di+1}]", "hex": apdu[pos:pos + 1 + tsa_len].hex(" ").upper(), "desc": f"代理返回源设备 {tsa}", "cls": "seg-addr"})
            pos += 1 + tsa_len
            rcnt = apdu[pos]
            pos += 1
            res_ch = []
            for ri in range(rcnt):
                if pos + 5 > len(apdu):
                    break
                oh, choice = apdu[pos:pos + 4].hex().upper(), apdu[pos + 4]
                pos += 5
                if choice == 0x01:
                    dn, pos = _parse_axdr_node(apdu, pos)
                    segs.append({"label": f"代理值[{ri+1}]", "hex": dn["hex"], "desc": f"{oh} = {dn['value']}", "cls": "seg-data"})
                    res_ch.append({"tag": oh, "type": _OAD_NAMES.get(oh[:4], oh), "hex": dn["hex"], "value": dn["value"], "children": dn["children"]})
            ch.append({"tag": "TSA", "type": f"返回 {tsa}", "hex": tsa, "value": f"{len(res_ch)} 项", "children": res_ch})
        tree.append({"tag": "89 01", "type": "PROXY-GetResponseList", "hex": "", "value": f"{len(ch)} 设备", "children": ch})
        if pos < len(apdu):
            segs.append({"label": "跟随/时标", "hex": apdu[pos:].hex(" ").upper(), "desc": "FollowReport + TimeTag", "cls": "seg-head"})
        return segs, tree

    # 09 07 / 89 07 透明转发
    if (svc, sub) == (0x09, 0x07) and pos + 13 <= len(apdu):
        port_oad = apdu[pos:pos + 4].hex().upper()
        segs.append({"label": "转发端口OAD", "hex": apdu[pos:pos + 4].hex(" ").upper(), "desc": _oad_explain(port_oad), "cls": "seg-oad"})
        pos += 4
        segs.append({"label": "串口DCB", "hex": apdu[pos:pos + 5].hex(" ").upper(), "desc": "波特率/校验/数据位/停止位/流控", "cls": "seg-ctrl"})
        pos += 5
        f_to, b_to = int.from_bytes(apdu[pos:pos + 2], "big"), int.from_bytes(apdu[pos + 2:pos + 4], "big")
        segs.append({"label": "帧/字超时", "hex": apdu[pos:pos + 4].hex(" ").upper(), "desc": f"帧超时 {f_to}s · 字节超时 {b_to}×10ms", "cls": "seg-len"})
        pos += 4
        ln = apdu[pos]
        raw_t = apdu[pos + 1:pos + 1 + ln]
        segs.append({"label": f"透传载荷({ln}B)", "hex": raw_t.hex(" ").upper(), "desc": "内嵌待透传的原生 645 / 下挂报文", "cls": "seg-data"})
        pos += 1 + ln
        segs.extend(_parse_timetag_tail(apdu, pos))
        tree.append({"tag": "09 07", "type": "PROXY-TransCommandRequest", "hex": port_oad, "value": f"透传 {ln}B 帧", "children": [
            {"tag": "RAW", "type": "透传原生帧", "hex": raw_t.hex(" ").upper(), "value": f"{ln} 字节", "children": []}
        ]})
        return segs, tree

    if (svc, sub) == (0x89, 0x07) and pos + 6 <= len(apdu):
        port_oad = apdu[pos:pos + 4].hex().upper()
        choice = apdu[pos + 4]
        segs.append({"label": "源端口OAD", "hex": apdu[pos:pos + 4].hex(" ").upper(), "desc": _oad_explain(port_oad), "cls": "seg-oad"})
        pos += 5
        if choice == 0x01 and pos < len(apdu):
            ln = apdu[pos]
            raw_r = apdu[pos + 1:pos + 1 + ln]
            segs.append({"label": f"透传回包({ln}B)", "hex": raw_r.hex(" ").upper(), "desc": "下挂设备返回的原生 645 应答帧", "cls": "seg-data"})
            pos += 1 + ln
            tree.append({"tag": "89 07", "type": "PROXY-TransCommandResponse", "hex": port_oad, "value": f"回包 {ln}B", "children": [
                {"tag": "RAW", "type": "下挂应答帧", "hex": raw_r.hex(" ").upper(), "value": f"{ln} 字节", "children": []}
            ]})
        if pos < len(apdu):
            segs.append({"label": "跟随/时标", "hex": apdu[pos:].hex(" ").upper(), "desc": "FollowReport + TimeTag", "cls": "seg-head"})
        return segs, tree

    # 通用单项 05 01 / 85 01 / 06 01 / 86 01 / 07 01 / 87 01
    if pos + 4 <= len(apdu):
        oh = apdu[pos:pos + 4].hex().upper()
        segs.append({"label": "OAD/OMD", "hex": apdu[pos:pos + 4].hex(" ").upper(), "desc": _oad_explain(oh), "cls": "seg-oad"})
        pos += 4
        if svc == 0x85 and pos < len(apdu):
            choice = apdu[pos]
            pos += 1
            if choice == 0x01:
                dn, pos = _parse_axdr_node(apdu, pos)
                segs.append({"label": "Data", "hex": f"01 {dn['hex']}", "desc": f"{dn['type']} = {dn['value']}", "cls": "seg-data"})
                tree.append({"tag": oh, "type": _OAD_NAMES.get(oh[:4], oh), "hex": dn["hex"], "value": dn["value"], "children": dn["children"]})
            elif pos < len(apdu):
                dar = apdu[pos]
                pos += 1
                segs.append({"label": f"DAR={dar}", "hex": f"00 {dar:02X}", "desc": f"DAR={dar} ({_DAR_CN.get(dar, '错误')})", "cls": "seg-crc"})
                tree.append({"tag": f"DAR={dar}", "type": "拒绝/异常", "hex": f"00 {dar:02X}", "value": _DAR_CN.get(dar, str(dar)), "children": []})
        elif svc in (0x86, 0x87) and pos < len(apdu):
            dar = apdu[pos]
            pos += 1
            segs.append({"label": f"DAR={dar}", "hex": f"{dar:02X}", "desc": f"DAR={dar} ({_DAR_CN.get(dar, '未知')})", "cls": "seg-svc" if dar == 0 else "seg-crc"})
            tree.append({"tag": f"DAR={dar}", "type": "执行结果", "hex": f"{dar:02X}", "value": _DAR_CN.get(dar, str(dar)), "children": []})
        elif svc == 0x06 and pos < len(apdu):
            dn, pos = _parse_axdr_node(apdu, pos)
            segs.append({"label": "写入Data", "hex": dn["hex"], "desc": f"{dn['type']} = {dn['value']}", "cls": "seg-data"})
            tree.append({"tag": oh, "type": "SET 写入值", "hex": dn["hex"], "value": dn["value"], "children": dn["children"]})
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
    if len(frame) < 12 or frame[0] != 0x68 or frame[-1] != 0x16:
        return {"ok": False, "protocol": "UNKNOWN", "error": "非合法 698 帧（需 68 开头、16 结尾）", "segments": [], "tree": [], "bits": []}
    length = int.from_bytes(frame[1:3], "little") & 0x3FFF
    ctrl, af = frame[3], frame[4]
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
    hcs_ok, fcs_ok = hcs_calc == hcs_wire, fcs_calc == fcs_wire

    dir_bit, prm_bit, sc_bit, func = (ctrl >> 7) & 1, (ctrl >> 6) & 1, (ctrl >> 5) & 1, ctrl & 0x07
    addr_type, logic_addr = (af >> 6) & 0x03, (af >> 4) & 0x03
    addr_type_cn = {0: "单地址", 1: "通配地址", 2: "组地址", 3: "广播地址"}[addr_type]
    logic_cn = {0: "管理芯(0)", 1: "计量芯(1)"}.get(logic_addr, f"扩展({logic_addr})")

    bits = [
        {"title": f"C=0x{ctrl:02X} ({ctrl:08b})", "items": [
            f"DIR={dir_bit}({'表→主' if dir_bit else '主→表'})",
            f"PRM={prm_bit}", f"SC={sc_bit}", f"FUNC={func}",
        ]},
        {"title": f"AF=0x{af:02X} ({af:08b})", "items": [
            f"类型={addr_type_cn}", f"逻辑={logic_cn}", f"SA={sa_human}({sa_len}B)", f"CA=0x{ca:02X}",
        ]},
        {"title": "CRC-16/X.25", "items": [
            f"HCS=0x{hcs_wire:04X}({'OK' if hcs_ok else f'ERR!=0x{hcs_calc:04X}'})",
            f"FCS=0x{fcs_wire:04X}({'OK' if fcs_ok else f'ERR!=0x{fcs_calc:04X}'})",
        ]},
    ]
    apdu_segs, apdu_tree = _dissect_apdu_deep(frame[apdu_pos:fcs_pos])
    segs = [
        {"label": "帧头", "hex": "68", "desc": "DL/T698.45 起始符", "cls": "seg-head"},
        {"label": "长度L", "hex": frame[1:3].hex(" ").upper(), "desc": f"帧长 {length}B（不含首尾）", "cls": "seg-len"},
        {"label": "控制C", "hex": f"{ctrl:02X}", "desc": f"{'表→主' if dir_bit else '主→表'} · PRM={prm_bit} · FUNC={func}", "cls": "seg-ctrl"},
        {"label": "AF", "hex": f"{af:02X}", "desc": f"{addr_type_cn} · {logic_cn} · SA={sa_len}B", "cls": "seg-addr"},
        {"label": "SA(倒序)", "hex": sa_wire.hex(" ").upper(), "desc": f"反序还原表号 {sa_human}", "cls": "seg-addr"},
        {"label": "CA", "hex": f"{ca:02X}", "desc": f"客户机地址 0x{ca:02X}", "cls": "seg-addr"},
        {"label": "HCS", "hex": frame[hcs_pos:apdu_pos].hex(" ").upper(), "desc": f"帧头 CRC {'OK' if hcs_ok else 'ERR'}", "cls": "seg-crc"},
        *apdu_segs,
        {"label": "FCS", "hex": frame[fcs_pos:fcs_pos + 2].hex(" ").upper(), "desc": f"整帧 CRC {'OK' if fcs_ok else 'ERR'}", "cls": "seg-crc"},
        {"label": "帧尾", "hex": "16", "desc": "结束符 0x16", "cls": "seg-head"},
    ]
    return {"ok": True, "protocol": "698", "crc_ok": hcs_ok and fcs_ok, "segments": segs, "tree": apdu_tree, "bits": bits}


def dissect_645_deep(frame: bytes) -> Dict[str, Any]:
    start = 0
    while start < len(frame) and frame[start] == 0xFE:
        start += 1
    body = frame[start:]
    if len(body) < 12 or body[0] != 0x68 or body[7] != 0x68 or body[-1] != 0x16:
        return {"ok": False, "protocol": "645", "error": "非合法 645 帧", "segments": [], "tree": [], "bits": []}
    data_len, ctrl = body[9], body[8]
    raw_data = body[10:10 + data_len]
    decoded = bytes((b - 0x33) & 0xFF for b in raw_data)
    cs_wire, cs_calc = body[10 + data_len], sum(body[:10 + data_len]) & 0xFF
    cs_ok = cs_wire == cs_calc
    addr_human = bytes(reversed(body[1:7])).hex().upper()
    segs: List[Dict[str, str]] = []
    if start > 0:
        segs.append({"label": "前导FE", "hex": frame[:start].hex(" ").upper(), "desc": f"{start}B 唤醒前导码", "cls": "seg-len"})
    segs.extend([
        {"label": "帧头", "hex": "68", "desc": "645 起始符", "cls": "seg-head"},
        {"label": "表址(倒序)", "hex": body[1:7].hex(" ").upper(), "desc": f"6B BCD 倒序 → {addr_human}", "cls": "seg-addr"},
        {"label": "帧头2", "hex": "68", "desc": "控制与数据起始符", "cls": "seg-head"},
        {"label": "控制C", "hex": f"{ctrl:02X}", "desc": f"{'从站应答' if ctrl & 0x80 else '主站请求'} · 码 0x{ctrl & 0x1F:02X}", "cls": "seg-ctrl"},
        {"label": "长度L", "hex": f"{data_len:02X}", "desc": f"{data_len} 字节", "cls": "seg-len"},
    ])
    if data_len > 0:
        segs.append({"label": "数据(+33)", "hex": raw_data.hex(" ").upper(), "desc": f"减 0x33 还原: {decoded.hex(' ').upper()}", "cls": "seg-data"})
    segs.extend([
        {"label": "校验CS", "hex": f"{cs_wire:02X}", "desc": f"模256累加和 {'OK' if cs_ok else f'ERR!=0x{cs_calc:02X}'}", "cls": "seg-crc"},
        {"label": "帧尾", "hex": "16", "desc": "结束符 0x16", "cls": "seg-head"},
    ])
    bits = [
        {"title": f"645 C=0x{ctrl:02X}", "items": [f"DIR={'表→主' if ctrl & 0x80 else '主→表'}", f"ERR={1 if ctrl & 0x40 else 0}", f"FUNC=0x{ctrl & 0x1F:02X}"]},
        {"title": "数据域 -0x33", "items": [f"原始={raw_data.hex(' ').upper() or '(空)'}", f"还原={decoded.hex(' ').upper() or '(空)'}", f"CS={'OK' if cs_ok else 'ERR'}"]},
    ]
    tree = [{"tag": f"C=0x{ctrl:02X}", "type": "645 载荷还原 (-0x33)", "hex": decoded.hex(" ").upper(), "value": f"表号 {addr_human} · {len(decoded)}B", "children": []}]
    return {"ok": True, "protocol": "645", "crc_ok": cs_ok, "segments": segs, "tree": tree, "bits": bits}


def dissect_raw_hex(hex_text: str) -> Dict[str, Any]:
    cleaned = "".join(c for c in (hex_text or "") if c in "0123456789abcdefABCDEF")
    if len(cleaned) < 20 or len(cleaned) % 2 != 0:
        return {"ok": False, "error": "请输入偶数位完整 HEX 报文（以 68 开头、16 结尾）"}
    raw = bytes.fromhex(cleaned)
    idx = 0
    while idx < len(raw) and raw[idx] == 0xFE:
        idx += 1
    body = raw[idx:]
    if len(body) >= 12 and body[0] == 0x68 and body[7] == 0x68 and body[-1] == 0x16 and (10 + body[9] + 2 == len(body)):
        return dissect_645_deep(raw)
    if len(body) >= 12 and body[0] == 0x68 and body[-1] == 0x16:
        return dissect_698_deep(body)
    return {"ok": False, "error": "未识别为标准 698 或 645 帧"}


class VirtualMeterLab:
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
            self.keep_power = False  # 8001 保电状态
            self.app_connected = False  # 02 应用连接态
            self.link_logged_in = False  # 01 链路登录态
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
            self.next_block_no = 1
            self.pending_reports: List[Dict[str, str]] = []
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
        if len(self.history) > 40:
            self.history = self.history[:40]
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
        apdu = bytes([0x88, 0x01, piid, 0x01]) + p698.oad_bytes(oad) + bytes([0x01]) + p698.encode_data(p698.D_DoubleLongUn, seq) + bytes([0x00, 0x00])
        frame = p698.encode_frame(apdu, ctrl=0xC3)
        self.report_count += 1
        self.rx_count += 1
        self.pending_reports.append({"oad": oad, "name": name, "seq": str(seq)})
        self._mark_flow("ports", ["p4"])
        self._push_history({
            "id": f"rpt_{self.report_count}_{piid}",
            "clock": self.clock_dt.strftime("%H:%M:%S"),
            "channel": "CHZB",
            "protocol": "698-REPORT",
            "title": f"88 01 主动上报：{name} ({oi})",
            "summary": f"{detail} · 待主站 08 01 确认 ({len(self.pending_reports)}条)",
            "dar": 0,
            "tx_hex": "",
            "rx_hex": frame.hex(" ").upper(),
            "tx_dissect": None,
            "rx_dissect": dissect_698_deep(frame),
            "path": ["event_mgr", "storage", "comm_bus", "ports"],
            "hops": [f"事件中心生成 {oi} ({name}) #{seq}", "写入事件区并压入待确认队列", "经载波口发出 88 01 ReportNotificationList"],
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
        notes: List[str] = []
        old_dt = self.clock_dt
        new_dt = old_dt + timedelta(seconds=seconds)
        kwh = self._power_w() * seconds / 3_600_000.0
        if kwh > 0:
            old_int = int(self.forward_total)
            rno, _ = _rate_for_hour(old_dt.hour)
            self.forward_total = round(self.forward_total + kwh, 4)
            self.forward_rates[rno - 1] = round(self.forward_rates[rno - 1] + kwh, 4)
            self._mark_flow("metering", ["m1", "m2", "m3"])
            if int(self.forward_total) > old_int:
                self.green_codes += int(self.forward_total) - old_int
                self._mark_flow("metering", ["m1", "m2", "m3", "m4"])
                self._record_event("3087", "度电赋码", f"累计满度绿码 {self.green_codes} 个")
                notes.append(f"触发度电赋码 3087 (累计 {self.green_codes})")
        self.clock_dt = new_dt
        if (old_dt.hour, old_dt.minute // 15) != (new_dt.hour, new_dt.minute // 15):
            st = new_dt.strftime("%Y-%m-%d %H:%M:00")
            self._record_freeze("5002", st)
            self._record_freeze("500C", st)
            notes.append("触发分钟冻结 5002 & 96区间 500C")
        if old_dt.hour != new_dt.hour:
            self._record_freeze("5003", new_dt.strftime("%Y-%m-%d %H:00:00"))
            notes.append("触发小时冻结 5003")
        if old_dt.date() != new_dt.date():
            self._record_freeze("5004", new_dt.strftime("%Y-%m-%d 00:00:00"))
            notes.append("跨零点触发日冻结 5004")
        if (old_dt.year, old_dt.month) != (new_dt.year, new_dt.month):
            st_m = new_dt.strftime("%Y-%m-01 00:00:00")
            self._record_freeze("5005", st_m)
            self._record_freeze("5006", st_m)
            notes.append("跨月触发结算冻结 5005 & 月冻结 5006")
        return notes

    def update_env(self, params: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            notes: List[str] = []
            if "voltage_v" in params:
                old_v = self.voltage_v
                self.voltage_v = max(0.0, min(300.0, float(params["voltage_v"])))
                if old_v >= 130.0 and self.voltage_v < 130.0:
                    self._mark_flow("storage", ["s1", "s2", "s4"])
                    self._record_event("3011", "掉电事件", f"电压骤降至 {self.voltage_v:.1f}V，抢存 RAM 电量", auto_report=True)
                    notes.append("触发掉电保护 3011 并抢存电量")
                elif old_v < 130.0 and self.voltage_v >= 130.0:
                    notes.append("电网电压恢复，上电恢复计量")
            if "current_a" in params:
                self.current_a = max(0.0, min(120.0, float(params["current_a"])))
                if not self.overcurrent_active and self.current_a >= 60.0:
                    self.overcurrent_active = True
                    self._record_event("3005", "过流事件", f"负载电流 {self.current_a:.1f}A ≥ 60A", auto_report=True)
                    notes.append("触发过流事件 3005 并主动上报")
                elif self.overcurrent_active and self.current_a < 55.0:
                    self.overcurrent_active = False
                    notes.append("过流恢复正常")
            if "term_temp_c" in params:
                self.term_temp_c = max(-40.0, min(140.0, float(params["term_temp_c"])))
                if not self.overtemp_active and self.term_temp_c >= self.temp_limit_h:
                    self.overtemp_active = True
                    self._mark_flow("temp_adc", ["t1", "t2", "t3", "t4"])
                    self._record_event("3032", "端子超温", f"端子温度 {self.term_temp_c:.1f}℃ ≥ {self.temp_limit_h:.0f}℃", auto_report=True)
                    notes.append("触发端子超温 3032 并主动上报")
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
            if "keep_power" in params:
                self.keep_power = bool(params["keep_power"])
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
            item, notes = None, []
            if atype == "reset":
                self.reset(act.get("proto_id"))
            elif atype == "env":
                res = self.update_env(act.get("env") or {})
                notes = res.get("notes") or []
                item = self.last_trace if notes else None
            elif atype == "send":
                item = self.send_command(act["cmd_id"], channel=act.get("channel", "CH485"))["item"]
            elif atype == "combo":
                notes = self.update_env(act.get("env") or {}).get("notes") or []
                item = self.send_command(act["cmd_id"], channel=act.get("channel", "CH485"))["item"]
            elif atype == "reset_and_send":
                self.reset(act.get("proto_id"))
                item = self.send_command(act["cmd_id"], channel=act.get("channel", "CH485"))["item"]
            return {"ok": True, "step": step, "item": item, "notes": notes, "state": self.state_dict()}

    def send_command(self, cmd_id: str, *, channel: str = "CH485", custom_oad: str = "", custom_op: str = "GET") -> Dict[str, Any]:
        with self._lock:
            piid = self._next_piid()
            self._mark_flow("ports", ["p1", "p2", "p3"])
            preset = next((p for p in COMMAND_PRESETS if p["id"] == cmd_id), None)

            # 645-07 命令
            if cmd_id == "factory_645":
                entering = not self.in_factory
                payload = bytes.fromhex("0F55FF" if entering else "0FAA00")
                tx = p645.frame_645(0x1F, payload, addr=bytes.fromhex("AA" * 6))
                rx = p645.frame_645(0x9F, b"", addr=bytes.fromhex(self.addr_hex))
                self.in_factory = entering
                return self._finish_645(channel, "645 进厂内" if entering else "645 出厂内", tx, rx, f"厂内编程态={'开启' if entering else '关闭'}", ["ports", "comm_bus", "esam", "comm_bus", "ports"], [f"经 {channel} 发 645 C=0x1F (+0x33)", "校验 CS 通过并切换厂内态", "应答 C=0x9F"])

            if cmd_id == "read_energy_645":
                di_wire = bytes.fromhex("00000100")  # DI=00010000 小端线序
                tx = p645.frame_645(0x11, di_wire, addr=bytes.fromhex(self.addr_hex))
                rx_data = di_wire + _encode_bcd_energy_645(self.forward_total)
                rx = p645.frame_645(0x91, rx_data, addr=bytes.fromhex(self.addr_hex))
                self._mark_flow("metering", ["m1", "m3"])
                return self._finish_645(channel, "645 读正向总电量", tx, rx, f"DI=00010000 正向总={self.forward_total:.2f} kWh (BCD+0x33)", ["ports", "comm_bus", "metering", "storage", "comm_bus", "ports"], ["645 C=0x11 读 DI 00010000", "读取正向总电量转 4B BCD 小端并 +0x33", "返回 C=0x91 应答帧"])

            # 01 / 81 链路登录与心跳
            if cmd_id in ("link_login", "link_hb"):
                ltype = 0x00 if cmd_id == "link_login" else 0x01
                hb = 180
                t1 = _encode_dt10(self.clock_dt)
                tx_apdu = bytes([0x01, piid, ltype]) + hb.to_bytes(2, "big") + t1
                rx_apdu = bytes([0x81, piid, 0x80]) + t1 + t1 + _encode_dt10(self.clock_dt + timedelta(seconds=1))
                tx = p698.encode_frame(tx_apdu, ctrl=0xC1)
                rx = p698.encode_frame(rx_apdu, ctrl=0x01)
                self.link_logged_in = True
                self._mark_flow("comm_bus", ["c1", "c2", "c3", "c5"])
                title = "01 00 链路登录" if ltype == 0 else "01 01 链路心跳"
                return self._finish_698(channel, title, tx, rx, 0, f"{title}成功 · 心跳 {hb}s · 三时标同步", ["ports", "comm_bus", "clock_rate", "comm_bus", "ports"], [f"发 01 {'LOGIN' if ltype == 0 else 'HB'} (周期{hb}s)", "链路层核对帧头与时钟", "回传 81 含请求/收到/响应三时标"])

            # 02 / 82 建立应用连接
            if cmd_id == "connect_02":
                ver = (0x0017).to_bytes(2, "big")
                p_conf = bytes.fromhex("FFFFFFFFFFFFFFFF")
                f_conf = bytes.fromhex("FFFEC400000000000000000000000000")
                tx_apdu = bytes([0x02, piid]) + ver + p_conf + f_conf + (512).to_bytes(2, "big") + (512).to_bytes(2, "big") + bytes([1]) + (2048).to_bytes(2, "big") + (3600).to_bytes(4, "big") + bytes([0x00])
                rx_apdu = bytes([0x82, piid]) + b"ARAL" + ver + p_conf + f_conf + (512).to_bytes(2, "big") + (512).to_bytes(2, "big") + bytes([1]) + (2048).to_bytes(2, "big") + bytes([0x00, 0x00, 0x00])
                tx, rx = p698.encode_frame(tx_apdu, ctrl=0x43), p698.encode_frame(rx_apdu, ctrl=0xC3)
                self.app_connected = True
                self._mark_flow("comm_bus", ["c1", "c2", "c3", "c5"])
                self._mark_flow("esam", ["e2", "e4"])
                return self._finish_698(channel, "02 00 建立应用连接", tx, rx, 0, "应用连接已建立 · v0x0017 · 最大帧长 512B · 窗口 1", ["ports", "comm_bus", "esam", "comm_bus", "ports"], ["发 02 协商版本与一致性块", "ESAM/会话管理器核验连接机制", "返回 82 允许连接 (Result=0)"])

            # 03 / 83 断开应用连接
            if cmd_id == "release_03":
                tx_apdu = bytes([0x03, piid, 0x00])
                rx_apdu = bytes([0x83, piid, 0x00, 0x00, 0x00])
                tx, rx = p698.encode_frame(tx_apdu, ctrl=0x43), p698.encode_frame(rx_apdu, ctrl=0xC3)
                self.app_connected = False
                self.esam_authed = False
                self._mark_flow("comm_bus", ["c1", "c2", "c3", "c5"])
                return self._finish_698(channel, "03 00 断开应用连接", tx, rx, 0, "已释放应用连接并复位 ESAM 会话态", ["ports", "comm_bus", "esam", "comm_bus", "ports"], ["发 03 释放应用连接", "清除会话上下文与 ESAM 认证", "返回 83 Result=0"])

            # 05 02 批量读
            if cmd_id == "get_list_0502":
                oads = ("40000200", "20000200", "00100401")
                tx_apdu = bytes([0x05, 0x02, piid, len(oads)]) + b"".join(p698.oad_bytes(o) for o in oads) + bytes([0x00])
                d_clk = _encode_dt_s(self.clock_dt)
                d_u = p698.encode_data(p698.D_LongUnsigned, int(round(self.voltage_v * 10)))
                d_e = p698.encode_data(p698.D_DoubleLongUn, int(round(self.forward_total * 10000)))
                rx_apdu = (bytes([0x85, 0x02, piid, 3])
                           + p698.oad_bytes("40000200") + bytes([0x01]) + d_clk
                           + p698.oad_bytes("20000200") + bytes([0x01]) + d_u
                           + p698.oad_bytes("00100401") + bytes([0x01]) + d_e + bytes([0x00, 0x00]))
                tx, rx = p698.encode_frame(tx_apdu, ctrl=0x43), p698.encode_frame(rx_apdu, ctrl=0xC3)
                self._mark_flow("comm_bus", ["c1", "c2", "c3", "c4", "c5"])
                return self._finish_698(channel, "05 02 批量读 3 项", tx, rx, 0, f"表钟={self.clock_dt.strftime('%H:%M:%S')} · U={self.voltage_v:.1f}V · 正向={self.forward_total:.4f}kWh", ["ports", "comm_bus", "clock_rate", "metering", "comm_bus", "ports"], ["发 05 02 并发请求 3 个 OAD", "汇总时钟与计量前端实时值", "一帧返回 85 02 三组结果"])

            # 05 03 单记录读
            if cmd_id == "get_record_0503":
                cols = ("20230200", "20210200", "00100401")
                rcsd = bytes([len(cols)]) + b"".join(bytes([0x00]) + p698.oad_bytes(c) for c in cols)
                tx_apdu = bytes([0x05, 0x03, piid]) + p698.oad_bytes("50040200") + bytes([0x09, 0x01]) + rcsd + bytes([0x00])
                latest = self.freezes["5004"][0]
                dt_rec = datetime.strptime(latest["stamp"], "%Y-%m-%d %H:%M:%S")
                row_b = p698.encode_data(p698.D_DoubleLongUn, int(latest["seq"])) + _encode_dt_s(dt_rec) + p698.encode_data(p698.D_DoubleLongUn, int(round(latest["energy"] * 10000)))
                rx_apdu = bytes([0x85, 0x03, piid]) + p698.oad_bytes("50040200") + rcsd + bytes([0x01, 0x01]) + row_b + bytes([0x00, 0x00])
                tx, rx = p698.encode_frame(tx_apdu, ctrl=0x43), p698.encode_frame(rx_apdu, ctrl=0xC3)
                self._mark_flow("comm_bus", ["c1", "c2", "c3", "c4", "c5"])
                self._mark_flow("freeze_mgr", ["f2", "f3", "f5"])
                return self._finish_698(channel, "05 03 记录读日冻结", tx, rx, 0, f"日冻 #{latest['seq']} · {latest['stamp']} · {latest['energy']:.4f} kWh", ["ports", "comm_bus", "freeze_mgr", "storage", "comm_bus", "ports"], ["发 05 03 RSD=09 01 + RCSD(3列)", "冻结中心按列过滤提取快照", "返回 85 03 (1行×3列)"])

            # 05 04 批量记录读 (5004 + 500C)
            if cmd_id == "get_reclist_0504":
                cols = ("20230200", "00100401")
                rcsd = bytes([len(cols)]) + b"".join(bytes([0x00]) + p698.oad_bytes(c) for c in cols)
                tx_apdu = (bytes([0x05, 0x04, piid, 2])
                           + p698.oad_bytes("50040200") + bytes([0x09, 0x01]) + rcsd
                           + p698.oad_bytes("500C0200") + bytes([0x09, 0x01]) + rcsd + bytes([0x00]))
                r1, r2 = self.freezes["5004"][0], self.freezes["500C"][0]
                b1 = p698.encode_data(p698.D_DoubleLongUn, int(r1["seq"])) + p698.encode_data(p698.D_DoubleLongUn, int(round(r1["energy"] * 10000)))
                b2 = p698.encode_data(p698.D_DoubleLongUn, int(r2["seq"])) + p698.encode_data(p698.D_DoubleLongUn, int(round(r2["energy"] * 10000)))
                rx_apdu = (bytes([0x85, 0x04, piid, 2])
                           + p698.oad_bytes("50040200") + rcsd + bytes([0x01, 0x01]) + b1
                           + p698.oad_bytes("500C0200") + rcsd + bytes([0x01, 0x01]) + b2 + bytes([0x00, 0x00]))
                tx, rx = p698.encode_frame(tx_apdu, ctrl=0x43), p698.encode_frame(rx_apdu, ctrl=0xC3)
                self._mark_flow("freeze_mgr", ["f2", "f3", "f5"])
                return self._finish_698(channel, "05 04 批量记录读", tx, rx, 0, f"5004 #{r1['seq']}({r1['energy']:.2f}) + 500C #{r2['seq']}({r2['energy']:.2f})", ["ports", "comm_bus", "freeze_mgr", "storage", "comm_bus", "ports"], ["发 05 04 同时查询日冻与96区间", "一次捞取两张冻结记录表", "返回 85 04 嵌套双表结果"])

            # 05 05 分帧后续块
            if cmd_id == "get_next_0505":
                blk = self.next_block_no
                last_flag = 1 if blk >= 2 else 0
                self.next_block_no = 1 if last_flag else blk + 1
                tx_apdu = bytes([0x05, 0x05, piid]) + blk.to_bytes(2, "big") + bytes([0x00])
                rec = self.freezes["500C"][0]
                d_val = p698.encode_data(p698.D_DoubleLongUn, int(round(rec["energy"] * 10000)))
                rx_apdu = bytes([0x85, 0x05, piid, last_flag]) + blk.to_bytes(2, "big") + bytes([0x01, 0x01]) + p698.oad_bytes("500C0200") + bytes([0x01]) + d_val + bytes([0x00, 0x00])
                tx, rx = p698.encode_frame(tx_apdu, ctrl=0x43), p698.encode_frame(rx_apdu, ctrl=0xC3)
                self._mark_flow("freeze_mgr", ["f5"])
                return self._finish_698(channel, f"05 05 分帧续传 #{blk}", tx, rx, 0, f"Block #{blk} · {'末块结束(Last=1)' if last_flag else '仍有后续(Last=0，再点拉下块)'}", ["ports", "comm_bus", "freeze_mgr", "storage", "comm_bus", "ports"], [f"主站请求分帧块 #{blk}", "从分帧缓存提取对应数据块", f"返回 85 05 (LastFlag={last_flag})"])

            # 06 02 批量设置超温阈值
            if cmd_id == "set_list_0602":
                new_h = 80.0 if self.temp_limit_h < 78.0 else 70.0
                new_l = new_h - 10.0
                d_h = p698.encode_data(p698.D_Long, int(round(new_h * 10)))
                d_l = p698.encode_data(p698.D_Long, int(round(new_l * 10)))
                tx_apdu = (bytes([0x06, 0x02, piid, 2])
                           + p698.oad_bytes("30320601") + d_h
                           + p698.oad_bytes("30320602") + d_l + _encode_timetag(self.clock_dt))
                if self.in_factory or self.esam_authed:
                    self.temp_limit_h, self.temp_limit_l = new_h, new_l
                    dar = 0
                    self._mark_flow("esam", ["e2", "e3", "e4"])
                    self._mark_flow("temp_adc", ["t2", "t3"])
                    summary = f"批量设置成功 (DAR=0) · 新超温门限 {new_h:.0f}℃ / 恢复 {new_l:.0f}℃"
                    path = ["ports", "comm_bus", "esam", "temp_adc", "storage", "comm_bus", "ports"]
                else:
                    dar = 33
                    self._mark_flow("esam", ["e2"], ["e4"])
                    summary = "批量写被拒 (DAR=33) — 请开启厂内态或 ESAM 认证"
                    path = ["ports", "comm_bus", "esam", "comm_bus", "ports"]
                rx_apdu = bytes([0x86, 0x02, piid, 2]) + p698.oad_bytes("30320601") + bytes([dar]) + p698.oad_bytes("30320602") + bytes([dar, 0x00, 0x00])
                tx, rx = p698.encode_frame(tx_apdu, ctrl=0x43), p698.encode_frame(rx_apdu, ctrl=0xC3)
                return self._finish_698(channel, "06 02 批量设阈值", tx, rx, dar, summary, path, ["发 06 02 批量写触发/恢复温度门限", "权限与 TimeTag 校验", f"返回 86 02 逐项 DAR={dar}"])

            # 06 03 写后立即回读
            if cmd_id == "set_then_get_0603":
                target_dt = self.clock_dt + timedelta(seconds=60)
                tx_apdu = bytes([0x06, 0x03, piid, 1]) + p698.oad_bytes("40000200") + _encode_dt_s(target_dt) + p698.oad_bytes("40000200") + bytes([0x00]) + _encode_timetag(self.clock_dt)
                if self.in_factory or self.esam_authed:
                    self.clock_dt = target_dt
                    self._record_event("3016", "校时事件", f"06 03 写后读校至 {target_dt.strftime('%H:%M:%S')}")
                    dar = 0
                    self._mark_flow("esam", ["e2", "e3", "e4"])
                    self._mark_flow("clock_rate", ["r1", "r4", "r5"])
                    summary = f"写后读成功 · 新表钟 {target_dt.strftime('%Y-%m-%d %H:%M:%S')}"
                    path = ["ports", "comm_bus", "esam", "clock_rate", "event_mgr", "comm_bus", "ports"]
                else:
                    dar = 33
                    self._mark_flow("esam", ["e2"], ["e4"])
                    summary = "写被拒(DAR=33)，同帧仍读回当前表钟"
                    path = ["ports", "comm_bus", "esam", "clock_rate", "comm_bus", "ports"]
                rx_apdu = bytes([0x86, 0x03, piid, 1]) + p698.oad_bytes("40000200") + bytes([dar]) + p698.oad_bytes("40000200") + bytes([0x01]) + _encode_dt_s(self.clock_dt) + bytes([0x00, 0x00])
                tx, rx = p698.encode_frame(tx_apdu, ctrl=0x43), p698.encode_frame(rx_apdu, ctrl=0xC3)
                return self._finish_698(channel, "06 03 写后立即回读", tx, rx, dar, summary, path, ["发 06 03 写 40000200 并紧跟回读请求", "执行校时权限校验并更新 RTC", "86 03 同帧返回 DAR 与回读时钟"])

            # 07 02 批量动作 (瞬时冻结 + 清 3032 事件)
            if cmd_id == "action_list_0702":
                tx_apdu = bytes([0x07, 0x02, piid, 2]) + p698.oad_bytes("50000300") + bytes([0x00]) + p698.oad_bytes("30320100") + bytes([0x00]) + _encode_timetag(self.clock_dt)
                stamp = self.clock_dt.strftime("%Y-%m-%d %H:%M:%S")
                self._record_freeze("5000", stamp)
                dar2 = 0 if (self.in_factory or self.esam_authed) else 33
                if dar2 == 0:
                    self.events["3032"] = []
                rx_apdu = bytes([0x87, 0x02, piid, 2]) + p698.oad_bytes("50000300") + bytes([0x00, 0x00]) + p698.oad_bytes("30320100") + bytes([dar2, 0x00, 0x00, 0x00])
                tx, rx = p698.encode_frame(tx_apdu, ctrl=0x43), p698.encode_frame(rx_apdu, ctrl=0xC3)
                return self._finish_698(channel, "07 02 批量动作", tx, rx, dar2, f"瞬时冻结 OK(#{self.freezes['5000'][0]['seq']}) · 清超温事件 {'OK' if dar2 == 0 else 'DAR=33(未授权)'}", ["ports", "comm_bus", "freeze_mgr", "event_mgr", "storage", "comm_bus", "ports"], ["发 07 02 组合 2 项动作", "依次执行瞬时冻结与事件清零", f"返回 87 02 逐项结果 (0 / {dar2})"])

            # 07 03 动作后立即回读
            if cmd_id == "action_then_get_0703":
                tx_apdu = bytes([0x07, 0x03, piid, 1]) + p698.oad_bytes("50000300") + bytes([0x00]) + p698.oad_bytes("50000200") + bytes([0x00]) + _encode_timetag(self.clock_dt)
                stamp = self.clock_dt.strftime("%Y-%m-%d %H:%M:%S")
                self._record_freeze("5000", stamp)
                latest = self.freezes["5000"][0]
                d_frz = p698.encode_data(p698.D_Struct, [(p698.D_DoubleLongUn, int(latest["seq"])), (p698.D_DoubleLongUn, int(round(latest["energy"] * 10000)))])
                rx_apdu = bytes([0x87, 0x03, piid, 1]) + p698.oad_bytes("50000300") + bytes([0x00, 0x00]) + p698.oad_bytes("50000200") + bytes([0x01]) + d_frz + bytes([0x00, 0x00])
                tx, rx = p698.encode_frame(tx_apdu, ctrl=0x43), p698.encode_frame(rx_apdu, ctrl=0xC3)
                return self._finish_698(channel, "07 03 冻结后回读", tx, rx, 0, f"触发并回读瞬时冻结 #{latest['seq']} · {latest['energy']:.4f} kWh", ["ports", "comm_bus", "freeze_mgr", "storage", "comm_bus", "ports"], ["发 07 03 瞬时冻结+紧跟回读", "冻结中心立即落盘并抽取快照", "87 03 同帧返回 DAR=0 与新记录"])

            # 88 02 记录型主动上报
            if cmd_id == "report_record_8802":
                cols = ("20230200", "20210200", "20100200")
                rcsd = bytes([len(cols)]) + b"".join(bytes([0x00]) + p698.oad_bytes(c) for c in cols)
                seq = len(self.events.get("3032", [])) + 1
                row_b = p698.encode_data(p698.D_DoubleLongUn, seq) + _encode_dt_s(self.clock_dt) + p698.encode_data(p698.D_Long, int(round(self.term_temp_c * 10)))
                rx_apdu = bytes([0x88, 0x02, piid, 0x01]) + p698.oad_bytes("30320200") + rcsd + bytes([0x01, 0x01]) + row_b + bytes([0x00, 0x00])
                rx = p698.encode_frame(rx_apdu, ctrl=0xC3)
                self.report_count += 1
                self.rx_count += 1
                self.pending_reports.append({"oad": "30320200", "name": "3032记录上报", "seq": str(seq)})
                self._mark_flow("event_mgr", ["v1", "v3", "v4", "v5"])
                self._mark_flow("ports", ["p4"])
                item = {
                    "id": f"rpt_{self.report_count}_{piid}", "clock": self.clock_dt.strftime("%H:%M:%S"),
                    "channel": "CHZB", "protocol": "698-REPORT", "title": "88 02 记录型主动上报",
                    "summary": f"上报 3032 记录 #{seq} (温度 {self.term_temp_c:.1f}℃) · 待确认 {len(self.pending_reports)} 条",
                    "dar": 0, "tx_hex": "", "rx_hex": rx.hex(" ").upper(), "tx_dissect": None, "rx_dissect": dissect_698_deep(rx),
                    "path": ["temp_adc", "event_mgr", "comm_bus", "ports"],
                    "hops": ["打包 3032 事件记录表 (3列 RCSD)", "压入待确认队列等待主站 08 01", "载波口主动上送 88 02 帧"],
                }
                self._push_history(item)
                return {"item": item, "state": self.state_dict()}

            # 08 01 主站确认上报
            if cmd_id == "report_ack_0801":
                oads = [r["oad"] for r in self.pending_reports] or ["30320200"]
                tx_apdu = bytes([0x08, 0x01, piid, len(oads)]) + b"".join(p698.oad_bytes(o) for o in oads) + bytes([0x00])
                tx = p698.encode_frame(tx_apdu, ctrl=0x43)
                cleared = len(self.pending_reports)
                self.pending_reports.clear()
                self.tx_count += 1
                self._mark_flow("ports", ["p1", "p2", "p3"])
                self._mark_flow("event_mgr", ["v5"])
                item = {
                    "id": f"ack_{self.tx_count}_{piid}", "clock": self.clock_dt.strftime("%H:%M:%S"),
                    "channel": channel, "protocol": "698", "title": "08 01 主站确认上报",
                    "summary": f"已确认 {len(oads)} 项 OAD · 清除待上报队列 {cleared} 条（无需应答帧）",
                    "dar": 0, "tx_hex": tx.hex(" ").upper(), "rx_hex": "", "tx_dissect": dissect_698_deep(tx), "rx_dissect": None,
                    "path": ["ports", "comm_bus", "event_mgr"],
                    "hops": [f"主站发送 08 01 确认 {len(oads)} 个上报对象", "事件中心匹配并清空待确认队列", "协议规定 08 确认帧无需电表再回包"],
                }
                self._push_history(item)
                return {"item": item, "state": self.state_dict()}

            # 09 01 代理读下挂/扩展模组
            if cmd_id == "proxy_get_0901":
                tsa = bytes.fromhex("05" + self.addr_hex)
                tx_apdu = (bytes([0x09, 0x01, piid]) + (30).to_bytes(2, "big") + bytes([1, len(tsa)]) + tsa
                           + (10).to_bytes(2, "big") + bytes([2]) + p698.oad_bytes("20100200") + p698.oad_bytes("00100401") + bytes([0x00]))
                d_t = p698.encode_data(p698.D_Long, int(round(self.term_temp_c * 10)))
                d_e = p698.encode_data(p698.D_DoubleLongUn, int(round(self.forward_total * 10000)))
                rx_apdu = (bytes([0x89, 0x01, piid, 1, len(tsa)]) + tsa + bytes([2])
                           + p698.oad_bytes("20100200") + bytes([0x01]) + d_t
                           + p698.oad_bytes("00100401") + bytes([0x01]) + d_e + bytes([0x00, 0x00]))
                tx, rx = p698.encode_frame(tx_apdu, ctrl=0x43), p698.encode_frame(rx_apdu, ctrl=0xC3)
                self._mark_flow("comm_bus", ["c1", "c2", "c3", "c4", "c5"])
                return self._finish_698(channel, "09 01 代理抄读", tx, rx, 0, f"代理 TSA={self.addr_hex} · 温度={self.term_temp_c:.1f}℃ · 总电量={self.forward_total:.4f}kWh", ["ports", "comm_bus", "storage", "temp_adc", "metering", "comm_bus", "ports"], ["发 09 01 携带目标 TSA 与超时", "管理芯代理路由至测温模组与计量芯", "封装 89 01 返回两项代理结果"])

            # 09 07 透明转发 645 帧
            if cmd_id == "proxy_trans_0907":
                di_wire = bytes.fromhex("00000100")
                inner_tx = p645.frame_645(0x11, di_wire, addr=bytes.fromhex(self.addr_hex), preamble=False)
                inner_rx = p645.frame_645(0x91, di_wire + _encode_bcd_energy_645(self.forward_total), addr=bytes.fromhex(self.addr_hex), preamble=False)
                dcb = bytes([0x03, 0x02, 0x08, 0x01, 0x00])  # 2400 8E1
                tx_apdu = bytes([0x09, 0x07, piid]) + p698.oad_bytes("F2010201") + dcb + (5).to_bytes(2, "big") + (20).to_bytes(2, "big") + bytes([len(inner_tx)]) + bytes(inner_tx) + bytes([0x00])
                rx_apdu = bytes([0x89, 0x07, piid]) + p698.oad_bytes("F2010201") + bytes([0x01, len(inner_rx)]) + bytes(inner_rx) + bytes([0x00, 0x00])
                tx, rx = p698.encode_frame(tx_apdu, ctrl=0x43), p698.encode_frame(rx_apdu, ctrl=0xC3)
                return self._finish_698(channel, "09 07 透明转发 645", tx, rx, 0, f"经 F2010201 透传 {len(inner_tx)}B 645帧 → 收回 {len(inner_rx)}B ({self.forward_total:.2f}kWh)", ["ports", "comm_bus", "ports", "metering", "comm_bus", "ports"], ["发 09 07 携带端口 OAD/DCB/原生645帧", "从 RS485 透传发送并收集下挂回包", "封入 89 07 原样回传"])

            # 10 00 安全壳明文 + SID_MAC
            if cmd_id == "security_relay_10" or (cmd_id == "custom_get" and custom_op == "SECURITY"):
                target_oad = (custom_oad.strip().upper() if cmd_id == "custom_get" else "80008100").replace(" ", "")
                if len(target_oad) != 8 or any(c not in "0123456789ABCDEF" for c in target_oad):
                    target_oad = "80008100"
                inner_tx = bytes([0x07, 0x01, piid]) + p698.oad_bytes(target_oad) + bytes([0x00]) + _encode_timetag(self.clock_dt)
                sid_mac = bytes([0x00, 0x80, 0x16, 0x48, 0x00, 0x04, 0xA1, 0xB2, 0xC3, 0xD4])
                tx_apdu = bytes([0x10, 0x00, len(inner_tx)]) + inner_tx + sid_mac
                tx = p698.encode_frame(tx_apdu, ctrl=0x43)
                if not (self.in_factory or self.esam_authed):
                    self._mark_flow("esam", ["e1", "e2"], ["e4"])
                    rx_apdu = bytes([0x90, 0x02, 33])  # 90 02 安全异常响应 DAR=33
                    rx = p698.encode_frame(rx_apdu, ctrl=0xC3)
                    return self._finish_698(channel, "10 00 安全壳动作", tx, rx, 33, "ESAM 验签失败 → 返回 90 02 安全异常 (DAR=33)", ["ports", "comm_bus", "esam", "comm_bus", "ports"], ["发 10 00 明文安全壳 + SID_MAC", "ESAM 校验未认证，外层直接拦截", "返回 90 02 DAR=33"])
                dar, summary, path, hops = self._handle_698_action(target_oad, channel, with_security=True)
                inner_rx = bytes([0x87, 0x01, piid]) + p698.oad_bytes(target_oad) + bytes([dar, 0x00, 0x00, 0x00])
                rx_apdu = bytes([0x90, 0x00, len(inner_rx)]) + inner_rx + bytes([0x01, 0x04, 0xDE, 0xAD, 0xBE, 0xEF])
                rx = p698.encode_frame(rx_apdu, ctrl=0xC3)
                return self._finish_698(channel, "10 00 安全壳拉闸" if target_oad == "80008100" else f"10 00 安全壳 {target_oad}", tx, rx, dar, summary, path, hops)

            # 10 01 安全壳密文 + RN_MAC
            if cmd_id == "security_cipher_1001":
                plain_tx = bytes([0x05, 0x01, piid]) + p698.oad_bytes("00100401") + bytes([0x00])
                cipher_tx = bytes((b ^ 0x5A) for b in plain_tx)
                tx_apdu = bytes([0x10, 0x01, len(cipher_tx)]) + cipher_tx + bytes([0x02, 0x04, 0x11, 0x22, 0x33, 0x44, 0x04, 0x9A, 0xBC, 0xDE, 0xF0])
                tx = p698.encode_frame(tx_apdu, ctrl=0x43)
                if not (self.in_factory or self.esam_authed):
                    self._mark_flow("esam", ["e1", "e2"], ["e4"])
                    rx = p698.encode_frame(bytes([0x90, 0x02, 33]), ctrl=0xC3)
                    return self._finish_698(channel, "10 01 密文安全壳", tx, rx, 33, "未建立 ESAM 会话密钥 → 返回 90 02 (DAR=33)", ["ports", "comm_bus", "esam", "comm_bus", "ports"], ["发 10 01 密文载荷 + RN_MAC", "ESAM 无有效会话密钥无法解密", "返回 90 02 DAR=33"])
                plain_rx = bytes([0x85, 0x01, piid]) + p698.oad_bytes("00100401") + bytes([0x01]) + p698.encode_data(p698.D_DoubleLongUn, int(round(self.forward_total * 10000))) + bytes([0x00, 0x00])
                cipher_rx = bytes((b ^ 0x5A) for b in plain_rx)
                rx_apdu = bytes([0x90, 0x01, len(cipher_rx)]) + cipher_rx + bytes([0x01, 0x04, 0xCA, 0xFE, 0xBA, 0xBE])
                rx = p698.encode_frame(rx_apdu, ctrl=0xC3)
                self._mark_flow("esam", ["e1", "e2", "e3", "e4"])
                return self._finish_698(channel, "10 01 密文读电量", tx, rx, 0, f"密文解密执行通过 · 正向总={self.forward_total:.4f} kWh → 90 01 密文应答", ["ports", "comm_bus", "esam", "metering", "esam", "comm_bus", "ports"], ["发 10 01 密文 + RN_MAC", "ESAM 解密得 05 01 00100401 并读电量", "加密封装为 90 01 密文应答 + MAC"])

            # EE 通用异常帧
            if cmd_id == "error_ee":
                tx_apdu = bytes([0x3F, 0x01, piid, 0x00])
                rx_apdu = bytes([0xEE, piid, 0x02])  # 服务不支持
                tx, rx = p698.encode_frame(tx_apdu, ctrl=0x43), p698.encode_frame(rx_apdu, ctrl=0xC3)
                self._mark_flow("comm_bus", ["c1", "c2", "c4"], ["c5"])
                return self._finish_698(channel, "EE 异常服务测试", tx, rx, 2, "电表无法识别服务 0x3F → 返回 EE Error-Response (服务不支持)", ["ports", "comm_bus", "ports"], ["主站发送未定义服务号 0x3F", "协议分发器查表失败", "直接返回 0xEE 错误码 02"])

            # 单项 GET / SET / ACTION（含自定义 OAD + 自定义服务）
            op_kind = (custom_op.upper() if cmd_id == "custom_get" else (preset["op"] if preset else "GET"))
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
                val_bytes = _encode_dt_s(target_dt) if oad.startswith("4000") else p698.encode_data(p698.D_LongUnsigned, 100)
                tx_apdu = bytes([0x06, 0x01, piid]) + oad_b + val_bytes + _encode_timetag(self.clock_dt)
                tx = p698.encode_frame(tx_apdu, ctrl=0x43)
                if self.in_factory or self.esam_authed:
                    if oad.startswith("4000"):
                        self.clock_dt = target_dt
                        self._record_event("3016", "校时事件", f"表钟校至 {target_dt.strftime('%Y-%m-%d %H:%M:%S')}")
                        summary = f"校时成功 (DAR=0) · 新表钟 {target_dt.strftime('%Y-%m-%d %H:%M:%S')}"
                    else:
                        summary = f"SET {oad} 写入成功 (DAR=0)"
                    self._mark_flow("esam", ["e2", "e3", "e4"])
                    self._mark_flow("clock_rate", ["r1", "r4", "r5"])
                    dar = 0
                    path = ["ports", "comm_bus", "esam", "clock_rate", "storage", "comm_bus", "ports"]
                    hops = [f"经 {channel} 收到带 TimeTag 的 06 01 {oad}", "权限与时间标签校验通过", "更新对象并持久化，返回 DAR=0"]
                else:
                    dar = 33
                    self._mark_flow("esam", ["e2"], ["e4"])
                    summary = f"拒绝写入 {oad} (DAR=33) — 请开启厂内态或 ESAM 认证"
                    path = ["ports", "comm_bus", "esam", "comm_bus", "ports"]
                    hops = [f"经 {channel} 收到 06 01 {oad}", "安全门禁拦截：未认证且不在厂内态", "直接返回 DAR=33"]
                rx_apdu = bytes([0x86, 0x01, piid]) + oad_b + bytes([dar, 0x00, 0x00])
            else:
                tx_apdu = bytes([0x07, 0x01, piid]) + oad_b + bytes([0x00]) + _encode_timetag(self.clock_dt)
                tx = p698.encode_frame(tx_apdu, ctrl=0x43)
                dar, summary, path, hops = self._handle_698_action(oad, channel, with_security=False)
                rx_apdu = bytes([0x87, 0x01, piid]) + oad_b + bytes([dar, 0x00, 0x00, 0x00])

            rx = p698.encode_frame(rx_apdu, ctrl=0xC3)
            self._mark_flow("comm_bus", ["c1", "c2", "c3", "c4", "c5"])
            label = preset["label"] if preset else f"{op_kind} {oad}"
            return self._finish_698(channel, label, tx, rx, dar, summary, path, hops)

    def _finish_698(self, channel: str, title: str, tx: bytes, rx: bytes, dar: int, summary: str, path: List[str], hops: List[str]) -> Dict[str, Any]:
        self.tx_count += 1
        self.rx_count += 1
        item = {
            "id": f"cmd_{self.tx_count}", "clock": self.clock_dt.strftime("%H:%M:%S"),
            "channel": channel, "protocol": "698", "title": title, "summary": summary, "dar": dar,
            "tx_hex": tx.hex(" ").upper(), "rx_hex": rx.hex(" ").upper(),
            "tx_dissect": dissect_698_deep(tx), "rx_dissect": dissect_698_deep(rx),
            "path": path, "hops": hops,
        }
        self._push_history(item)
        return {"item": item, "state": self.state_dict()}

    def _finish_645(self, channel: str, title: str, tx: bytes, rx: bytes, summary: str, path: List[str], hops: List[str]) -> Dict[str, Any]:
        self.tx_count += 1
        self.rx_count += 1
        self._mark_flow("comm_bus", ["c1", "c2", "c5"])
        item = {
            "id": f"cmd_{self.tx_count}", "clock": self.clock_dt.strftime("%H:%M:%S"),
            "channel": channel, "protocol": "645", "title": title, "summary": summary, "dar": 0,
            "tx_hex": tx.hex(" ").upper(), "rx_hex": rx.hex(" ").upper(),
            "tx_dissect": dissect_645_deep(tx), "rx_dissect": dissect_645_deep(rx),
            "path": path, "hops": hops,
        }
        self._push_history(item)
        return {"item": item, "state": self.state_dict()}

    def _handle_698_get(self, oad: str, channel: str) -> Tuple[int, bytes, str, List[str], List[str]]:
        if oad == "00100401":
            raw = p698.encode_data(p698.D_DoubleLongUn, int(round(self.forward_total * 10000)))
            self._mark_flow("metering", ["m1", "m3"])
            return 0, raw, f"正向有功总槽 (01) = {self.forward_total:.4f} kWh", ["ports", "comm_bus", "metering", "storage", "comm_bus", "ports"], [f"05 01 00100401 (索引01仅总槽)", "返回单个 uint32 (×10⁻⁴ kWh)"]
        if oad.startswith("0010"):
            vals = [self.forward_total, *self.forward_rates]
            raw = p698.encode_data(p698.D_Array, [(p698.D_DoubleLongUn, int(round(v * 10000))) for v in vals])
            self._mark_flow("metering", ["m1", "m2", "m3"])
            return 0, raw, f"正向总={self.forward_total:.4f} · T1={self.forward_rates[0]:.2f} T2={self.forward_rates[1]:.2f} T3={self.forward_rates[2]:.2f} T4={self.forward_rates[3]:.2f}", ["ports", "comm_bus", "metering", "storage", "comm_bus", "ports"], [f"05 01 {oad} (索引00全槽)", "读取总与 T1~T4 编码 array(5)"]
        if oad.startswith("0020"):
            raw = p698.encode_data(p698.D_DoubleLongUn, int(round(self.reverse_total * 10000)))
            return 0, raw, f"反向有功总 = {self.reverse_total:.4f} kWh", ["ports", "comm_bus", "metering", "storage", "comm_bus", "ports"], [f"读取反向有功 {oad}"]
        if oad.startswith(("2000", "2001", "2004")):
            raw = p698.encode_data(p698.D_Struct, [
                (p698.D_LongUnsigned, int(round(self.voltage_v * 10))),
                (p698.D_DoubleLong, int(round(self.current_a * 1000))),
                (p698.D_DoubleLong, int(round(self._power_w() * 10))),
            ])
            self._mark_flow("metering", ["m1", "m5"])
            return 0, raw, f"U={self.voltage_v:.1f}V · I={self.current_a:.2f}A · P={self._power_w():.1f}W", ["ports", "comm_bus", "metering", "comm_bus", "ports"], [f"05 01 {oad} 读瞬时 U/I/P", "编码 structure(3) 返回"]
        if oad.startswith("2010"):
            raw = p698.encode_data(p698.D_Array, [(p698.D_Long, int(round(self.term_temp_c * 10)))])
            self._mark_flow("temp_adc", ["t1", "t2", "t3"] + (["t4"] if self.overtemp_active else []))
            return 0, raw, f"端子温度={self.term_temp_c:.1f}℃ (门限 {self.temp_limit_h:.0f}/{self.temp_limit_l:.0f}℃)", ["ports", "comm_bus", "temp_adc", "comm_bus", "ports"], [f"05 01 {oad} 读端子温度", "返回 0.1℃ 有符号数组"]
        if oad == "40000200":
            raw = _encode_dt_s(self.clock_dt)
            rno, rname = _rate_for_hour(self.clock_dt.hour)
            self._mark_flow("clock_rate", ["r1", "r2", "r3", "r4", "r5"])
            return 0, raw, f"表钟={self.clock_dt.strftime('%Y-%m-%d %H:%M:%S')} · T{rno}({rname})", ["ports", "comm_bus", "clock_rate", "comm_bus", "ports"], ["05 01 40000200 读 RTC", "走三级费率判定并编码 date_time_s"]
        if oad in ("40010200", "40020200"):
            raw = p698.encode_data(p698.D_OctetString, bytes.fromhex(self.addr_hex))
            return 0, raw, f"{'通信地址' if oad.startswith('4001') else '表号'}={self.addr_hex}", ["ports", "comm_bus", "storage", "comm_bus", "ports"], [f"读取 {oad} = {self.addr_hex}"]
        if oad.startswith("50"):
            code = oad[:4]
            recs = self.freezes.get(code)
            if recs is None:
                return 6, b"", f"冻结对象 {oad} 不存在 (DAR=6)", ["ports", "comm_bus", "freeze_mgr", "comm_bus", "ports"], ["冻结未配置，返 DAR=6"]
            if oad[4:6] == "03":
                raw = p698.encode_data(p698.D_Array, [(p698.D_OAD, "20230200"), (p698.D_OAD, "20210200"), (p698.D_OAD, "00100401")])
                return 0, raw, f"冻结 {code} 关联配置：3 项 OAD (2023/2021/0010)", ["ports", "comm_bus", "freeze_mgr", "comm_bus", "ports"], [f"读取 {code}0300 冻结关联对象表"]
            latest = recs[0]
            raw = p698.encode_data(p698.D_Struct, [(p698.D_DoubleLongUn, int(latest["seq"])), (p698.D_DoubleLongUn, int(round(latest["energy"] * 10000)))])
            self._mark_flow("freeze_mgr", ["f2", "f3"])
            return 0, raw, f"冻结 {code} #{latest['seq']} · {latest['stamp']} · {latest['energy']:.4f}kWh", ["ports", "comm_bus", "freeze_mgr", "storage", "comm_bus", "ports"], [f"读取 {code} 最新记录 #{latest['seq']}"]
        if oad.startswith("30"):
            oi = oad[:4]
            recs = self.events.get(oi)
            if recs is None:
                return 6, b"", f"事件对象 {oad} 不存在 (DAR=6)", ["ports", "comm_bus", "event_mgr", "comm_bus", "ports"], ["事件目录未命中，返 DAR=6"]
            raw = p698.encode_data(p698.D_DoubleLongUn, len(recs))
            latest_txt = f"最近 {recs[0]['stamp']} ({recs[0]['detail']})" if recs else "暂无记录"
            return 0, raw, f"事件 {oi} 累计 {len(recs)} 次 · {latest_txt}", ["ports", "comm_bus", "event_mgr", "storage", "comm_bus", "ports"], [f"读 {oi} 事件台账"]
        if oad.startswith("F100"):
            raw = p698.encode_data(p698.D_OctetString, bytes.fromhex("0102030405060708"))
            self._mark_flow("esam", ["e2", "e4"])
            return 0, raw, "ESAM 序列号 0102030405060708", ["ports", "comm_bus", "esam", "comm_bus", "ports"], ["读取 ESAM 公开信息"]
        if oad.startswith("8001"):
            raw = p698.encode_data(p698.D_Unsigned, 1 if self.keep_power else 0)
            return 0, raw, f"保电状态 = {'保电中(1)' if self.keep_power else '未保电(0)'}", ["ports", "comm_bus", "relay_lcd", "comm_bus", "ports"], ["读取 8001 保电状态字"]
        return 6, b"", f"未定义对象 {oad} (DAR=6)", ["ports", "comm_bus", "ports"], [f"对象 {oad} 不存在，返 DAR=6"]

    def _handle_698_action(self, oad: str, channel: str, *, with_security: bool) -> Tuple[int, str, List[str], List[str]]:
        if oad == "50000300":
            stamp = self.clock_dt.strftime("%Y-%m-%d %H:%M:%S")
            self._record_freeze("5000", stamp)
            seq = self.freezes["5000"][0]["seq"]
            return 0, f"瞬时冻结成功 (DAR=0) · #{seq} @ {stamp}", ["ports", "comm_bus", "freeze_mgr", "metering", "storage", "comm_bus", "ports"], ["收到 50000300 瞬时冻结", "抓拍电量快照写入冻结区", f"返回 DAR=0 (#{seq})"]
        if oad.startswith("8001"):
            if not (self.in_factory or self.esam_authed):
                self._mark_flow("esam", ["e2"], ["e4"])
                return 33, "保电操作被拒 (DAR=33) — 请开启厂内态或 ESAM 认证", ["ports", "comm_bus", "esam", "comm_bus", "ports"], ["保电切换需权限认证，返 DAR=33"]
            self.keep_power = not self.keep_power
            self._mark_flow("relay_lcd", ["l1", "l2", "l5"])
            return 0, f"保电已{'投入(禁止拉闸)' if self.keep_power else '解除(允许拉闸)'} (DAR=0)", ["ports", "comm_bus", "esam", "relay_lcd", "comm_bus", "ports"], ["权限校验通过", f"切换保电标志为 {int(self.keep_power)} 并刷新 LCD"]
        if oad in ("80008100", "80008200"):
            is_off = oad == "80008100"
            act_cn = "拉闸" if is_off else "合闸"
            if not (self.in_factory or self.esam_authed):
                self._mark_flow("esam", ["e1", "e2"] if with_security else ["e2"], ["e4"])
                return 33, f"拒绝{act_cn} (DAR=33) — 请开启厂内态或 ESAM 认证", ["ports", "comm_bus", "esam", "comm_bus", "ports"], [f"收到远程{act_cn} {oad}", "安全门禁拦截，返 DAR=33"]
            if is_off and self.keep_power:
                self._mark_flow("esam", ["e2", "e4"])
                self._mark_flow("relay_lcd", ["l1"], ["l2"])
                return 3, "保电态联锁拦截拉闸 (DAR=3 拒绝读写) — 请先解除保电", ["ports", "comm_bus", "esam", "relay_lcd", "comm_bus", "ports"], ["权限通过", "继电器模块检测到保电标志置位，禁止断电", "返 DAR=3 拒绝读写"]
            self._mark_flow("esam", ["e1", "e2", "e3", "e4"] if with_security else ["e2", "e3", "e4"])
            self._mark_flow("relay_lcd", ["l1", "l2", "l3", "l4", "l5"])
            self.relay_closed = not is_off
            ev_oi = "301F" if is_off else "3020"
            self._record_event(ev_oi, f"远程{act_cn}", f"{oad} 执行完成，电量 {self.forward_total:.4f} kWh")
            prefix = "SECURITY 验签通过 · " if with_security else ""
            return 0, f"{prefix}远程{act_cn}成功 (DAR=0) · {'合闸供电' if self.relay_closed else '拉闸断电'}", ["ports", "comm_bus", "esam", "relay_lcd", "event_mgr", "storage", "comm_bus", "ports"], [f"收到{'安全壳 ' if with_security else ''}{act_cn} {oad}", "权限与保电联锁均通过", f"驱动磁保持继电器{act_cn}并记入 {ev_oi}"]
        if oad == "43000300":
            if not (self.in_factory or self.esam_authed):
                return 33, "电表清零被拒 (DAR=33)", ["ports", "comm_bus", "esam", "comm_bus", "ports"], ["未授权拒绝清零"]
            self.forward_total, self.forward_rates = 0.0, [0.0, 0.0, 0.0, 0.0]
            return 0, "电表电量已清零 (DAR=0)", ["ports", "comm_bus", "esam", "storage", "comm_bus", "ports"], ["权限通过", "清零电量台账并落盘"]
        return 6, f"不支持动作 {oad} (DAR=6)", ["ports", "comm_bus", "ports"], ["未知 OMD，返 DAR=6"]

    def _lcd_screens(self) -> List[Dict[str, str]]:
        rno, rname = _rate_for_hour(self.clock_dt.hour)
        alarms = [k for k, on in (("保电", self.keep_power), ("超温", self.overtemp_active), ("过流", self.overcurrent_active), ("开盖", self.cover_open), ("欠压", self.voltage_v < 130.0)) if on]
        return [
            {"code": "0010", "label": "当前正向有功总", "value": f"{self.forward_total:09.2f}", "unit": "kWh"},
            {"code": f"T{rno}", "label": f"费率 T{rno}({rname})", "value": f"{self.forward_rates[rno - 1]:09.2f}", "unit": "kWh"},
            {"code": "U/I", "label": "电压/电流/功率", "value": f"{self.voltage_v:.1f}V {self.current_a:.1f}A", "unit": f"{self._power_w():.0f}W"},
            {"code": "TEMP", "label": "接线端子温度", "value": f"{self.term_temp_c:.1f}", "unit": "℃"},
            {"code": "TIME", "label": "表钟日期", "value": self.clock_dt.strftime("%m-%d %H:%M:%S"), "unit": self.clock_dt.strftime("%Y")},
            {"code": "STAT", "label": "开关与告警", "value": "合闸供电" if self.relay_closed else "拉闸断电", "unit": "/".join(alarms) if alarms else "正常"},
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
                    "keep_power": self.keep_power, "app_connected": self.app_connected,
                    "link_logged_in": self.link_logged_in, "pending_reports": len(self.pending_reports),
                    "cover_open": self.cover_open, "in_factory": self.in_factory,
                    "esam_authed": self.esam_authed, "clock": self.clock_dt.strftime("%Y-%m-%d %H:%M:%S"),
                    "rate_no": rno, "rate_name": rname, "forward_total": self.forward_total,
                    "forward_rates": list(self.forward_rates), "reverse_total": self.reverse_total,
                    "green_codes": self.green_codes,
                },
                "lcd": {
                    "page": self.lcd_page, "total": len(screens), "current": screens[self.lcd_page % len(screens)],
                    "alarms": {"overtemp": self.overtemp_active, "overcurrent": self.overcurrent_active,
                               "cover": self.cover_open, "factory": self.in_factory, "keep": self.keep_power,
                               "conn": self.app_connected, "esam": self.esam_authed, "relay_off": not self.relay_closed},
                },
                "loop": {"index": self.loop_idx, "stage": cur_loop, "stages": proto["loop_stages"]},
                "counters": {"tx": self.tx_count, "rx": self.rx_count, "reports": self.report_count,
                             "pending_reports": len(self.pending_reports),
                             "freezes": {k: len(v) for k, v in self.freezes.items()},
                             "events": {k: len(v) for k, v in self.events.items()}},
                "freezes": self.freezes,
                "events": self.events,
                "last_trace": self.last_trace,
                "history": self.history[:20],
            }
