"""抽象电表教学演示仿真引擎：支持单芯/双芯原型切换、环境注入、主循环节拍与真实 698/645 模拟收发。"""
from __future__ import annotations

from datetime import datetime, timedelta
import threading
from typing import Any, Dict, List, Optional, Tuple

from meterlib import p645, p698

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
            {"id": "comm_bus", "layer": 4, "title": "698 / 645 协议分发器", "sub": "同口双协议识别与路由", "role": "同一串口自动识别 645 帧与 698 帧，校验 FCS/CS，提取 OAD/DI 并分发到业务模块后组帧应答。", "objects": ["698 GET/SET/ACTION", "645 扩展控制码"], "x": 340, "y": 24, "w": 270, "h": 72},
            {"id": "esam", "layer": 3, "title": "ESAM 安全与权限门禁", "sub": "密文校验 · 厂内编程开关", "role": "管理对象读写权限：公开信息可明文读取，敏感写参/校时/拉合闸需通过安全认证或厂内模式授权。", "objects": ["F100 安全模块", "8000 远程控制权限"], "x": 660, "y": 24, "w": 240, "h": 72},
            {"id": "clock_rate", "layer": 2, "title": "时钟与两套费率引擎", "sub": "RTC · 时区/时段/费率切换", "role": "维护精准日历时钟，按年时区表、日时段表、周休日与假日规则实时判定当前费率号与切套时机。", "objects": ["4000 表钟", "4014/4016 时区时段", "400C 费率数"], "x": 40, "y": 134, "w": 250, "h": 78},
            {"id": "freeze_mgr", "layer": 2, "title": "冻结与负荷记录中心", "sub": "瞬时/分钟/整点/日/月/96区间", "role": "按周期或约定切套时刻抓取关联对象快照，维护 96 区间电量及各类冻结循环台账。", "objects": ["5000 瞬时", "5002 分钟", "5004 日冻结", "500C 96区间"], "x": 340, "y": 134, "w": 270, "h": 78},
            {"id": "event_mgr", "layer": 2, "title": "事件记录与赋码中心", "sub": "超温/过流/开盖/拉合闸/绿码", "role": "监测异常状态持续延时，生成带发生/结束时刻与冻结电量的事件记录，并触发上行主动上报。", "objects": ["3005 过流", "301F/3020 拉合闸", "3032 端子超温", "3087 度电赋码"], "x": 660, "y": 134, "w": 240, "h": 78},
            {"id": "storage", "layer": 3, "title": "双级非易失存储", "sub": "RAM 校验 · EEPROM · Flash", "role": "RAM 关键数据定期校验防篡改；实时电量与参数写 EEPROM，大批量冻结与事件异步同步落盘至 Flash。", "objects": ["电量台账", "冻结循环区", "事件循环区"], "x": 340, "y": 248, "w": 270, "h": 74},
            {"id": "metering", "layer": 1, "title": "独立计量前端", "sub": "电压/电流/功率采样 · 电量脉冲", "role": "高频采集电网电压、电流、功率因数与有功/无功功率，持续向主控输出电量脉冲并定期校验校表寄存器。", "objects": ["0010 正向有功", "2000 电压", "2001 电流", "2004 功率"], "x": 40, "y": 356, "w": 250, "h": 78},
            {"id": "temp_adc", "layer": 1, "title": "端子测温与电池监测", "sub": "I2C/NTC 端子温度 · ADC", "role": "实时采集进出线端子温度与时钟电池电压，超过超温限值并满足防抖延时后上报端子超温告警。", "objects": ["2010 端子温度", "3032 超温阈值/延时", "电池欠压监测"], "x": 340, "y": 356, "w": 270, "h": 78},
            {"id": "relay_lcd", "layer": 1, "title": "继电器与人机交互", "sub": "磁保持拉合闸 · LCD · 按键/开盖", "role": "执行拉合闸动作并周期回检继电器实际状态防误动；驱动段码屏循显/键显，实时检测开盖与按键。", "objects": ["80008100 拉闸", "80008200 合闸", "301B 开盖检测"], "x": 660, "y": 356, "w": 240, "h": 78},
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
            {"id": "vector", "title": "2. 定时业务调度", "nodes": ["clock_rate", "freeze_mgr", "event_mgr", "relay_lcd"], "desc": "依次执行报警判定、费率/时区切换判定、冻结/结算判定、LCD 刷新与继电器/开盖巡检。"},
            {"id": "comm1", "title": "3. 通信与电量高优穿插", "nodes": ["ports", "comm_bus", "esam", "storage"], "desc": "穿插处理电量脉冲累计、645/698 报文收发、EEPROM/Flash 异步同步及载波主动上报，保证串口响应不卡顿。"},
            {"id": "selfchk", "title": "4. 周期自检与防篡改", "nodes": ["storage", "clock_rate"], "desc": "秒级核对 RAM 电量、特征字、通信地址、显示参数与温度系数 CRC，发现异常自动从非易失存储恢复。"},
            {"id": "energy", "title": "5. 计量前端读数与越限判断", "nodes": ["metering", "event_mgr"], "desc": "校验计量芯片校表寄存器，读取瞬时 U/I/P 数值并判别过流、过压、欠压与掉电休眠。"},
        ],
    },
    "dual_chip": {
        "id": "dual_chip",
        "name": "双芯物联智能电表（管理芯 + 计量芯）",
        "tagline": "法制计量芯与物联管理芯硬件隔离，经内部串口桥接同步与扩展模组协作",
        "channels": [
            {"id": "CH485", "label": "RS485 通道", "desc": "管理芯外部主通信口，可透明路由至计量芯"},
            {"id": "CHZB", "label": "载波/无线通道", "desc": "通信模组上行与事件主动上报通道"},
            {"id": "BLE", "label": "BLE 蓝牙通道", "desc": "近场无线抄表、参数调试与检定脉冲通道"},
        ],
        "nodes": [
            {"id": "ports", "layer": 4, "title": "外部多模通信口", "sub": "RS485 · 载波 · BLE 蓝牙", "role": "面向外部主站与手持终端的通信入口，支持蓝牙广播、多速率 485 与载波接入。", "objects": ["F201 RS485", "F209 载波", "F20B 蓝牙"], "x": 40, "y": 24, "w": 250, "h": 72},
            {"id": "comm_bus", "layer": 4, "title": "管理芯协议与路由桥", "sub": "698/645 解析 · 逻辑地址转发", "role": "按逻辑地址区分本地管理芯（逻辑 0）、内部计量芯（逻辑 1）与扩展模组，实现透明路由转发。", "objects": ["逻辑0 管理芯", "逻辑1 计量芯", "4400 对象目录"], "x": 340, "y": 24, "w": 270, "h": 72},
            {"id": "esam", "layer": 3, "title": "安全认证与厂内门禁", "sub": "ESAM 密文 · 645 厂内态", "role": "统一保护管理芯敏感参数修改、清零与费控拉合闸，区分厂内调试态与运行加密态。", "objects": ["F100 ESAM", "645 0x1F 厂内"], "x": 660, "y": 24, "w": 240, "h": 72},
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
    {"id": "get_energy", "label": "读正向有功电量", "proto": "698", "op": "GET", "oad": "00100400", "desc": "读取总槽及当前分费率正向有功电量"},
    {"id": "get_uip", "label": "读电压/电流/功率", "proto": "698", "op": "GET", "oad": "20000200", "desc": "读取计量前端瞬时电压、电流与有功功率"},
    {"id": "get_temp", "label": "读端子温度", "proto": "698", "op": "GET", "oad": "20100200", "desc": "读取当前端子测温传感器温度及超温限值"},
    {"id": "get_clock", "label": "读表钟时间", "proto": "698", "op": "GET", "oad": "40000200", "desc": "读取电表实时日历时钟与当前费率号"},
    {"id": "set_clock", "label": "写表钟校时", "proto": "698", "op": "SET", "oad": "40000200", "desc": "校时写入当前时间（需厂内或 ESAM 权限）"},
    {"id": "action_freeze", "label": "触发瞬时冻结", "proto": "698", "op": "ACTION", "oad": "50000300", "desc": "执行瞬时冻结动作并落盘至冻结存储区"},
    {"id": "get_freeze", "label": "读最新日冻结", "proto": "698", "op": "GET", "oad": "50040200", "desc": "读取日冻结最新一条记录（序号、时标、电量）"},
    {"id": "get_event_temp", "label": "读端子超温事件", "proto": "698", "op": "GET", "oad": "30320200", "desc": "读取端子温度报警事件次数与最新发生记录"},
    {"id": "factory_645", "label": "645 切换厂内模式", "proto": "645", "op": "CMD", "oad": "0x1F", "desc": "通过 DL/T645 扩展命令进入或退出厂内编程模式"},
    {"id": "relay_off", "label": "698 远程拉闸", "proto": "698", "op": "ACTION", "oad": "80008100", "desc": "断开继电器（需厂内或 ESAM 权限，否则返回 DAR=33）"},
    {"id": "relay_on", "label": "698 远程合闸", "proto": "698", "op": "ACTION", "oad": "80008200", "desc": "闭合继电器恢复供电并记入合闸事件"},
]

_DAR_CN = {0: "成功", 3: "拒绝读写", 6: "对象不存在", 33: "安全认证错(未授权)"}


def _rate_for_hour(hour: int) -> Tuple[int, str]:
    if 10 <= hour < 18:
        return 1, "峰"
    if 6 <= hour < 10:
        return 2, "平"
    if 18 <= hour < 22:
        return 3, "尖"
    return 4, "谷"


def _dissect_698(frame: bytes) -> List[Dict[str, str]]:
    if len(frame) < 12 or frame[0] != 0x68 or frame[-1] != 0x16:
        return [{"label": "原始帧", "hex": frame.hex(" ").upper(), "desc": "未识别帧格式", "cls": "seg-apdu"}]
    length = int.from_bytes(frame[1:3], "little") & 0x3FFF
    ctrl = frame[3]
    af = frame[4]
    sa_len = (af & 0x0F) + 1
    ca_pos = 5 + sa_len
    hcs_pos = ca_pos + 1
    apdu_pos = hcs_pos + 2
    fcs_pos = len(frame) - 3
    dir_txt = "客户机→电表" if (ctrl & 0x80) == 0 else "电表→客户机"
    apdu = frame[apdu_pos:fcs_pos]
    svc_map = {
        0x05: "GET-Request (读取请求)",
        0x06: "SET-Request (设置请求)",
        0x07: "ACTION-Request (操作请求)",
        0x85: "GET-Response (读取应答)",
        0x86: "SET-Response (设置应答)",
        0x87: "ACTION-Response (操作应答)",
        0x88: "REPORT-Notification (主动上报)",
    }
    segs = [
        {"label": "帧头", "hex": f"{frame[0]:02X}", "desc": "DL/T698.45 起始定界符 0x68", "cls": "seg-head"},
        {"label": "长度 L", "hex": frame[1:3].hex(" ").upper(), "desc": f"小端长度域，共 {length} 字节（不含首尾 68/16）", "cls": "seg-len"},
        {"label": "控制域 C", "hex": f"{ctrl:02X}", "desc": f"{dir_txt} · 功能码 {ctrl & 0x07}", "cls": "seg-ctrl"},
        {"label": "地址域 SA+CA", "hex": frame[4:hcs_pos].hex(" ").upper(), "desc": f"AF=0x{af:02X} (表号 {sa_len}B) + 客户机地址 CA=0x{frame[ca_pos]:02X}", "cls": "seg-addr"},
        {"label": "帧头校验 HCS", "hex": frame[hcs_pos:apdu_pos].hex(" ").upper(), "desc": "CRC-16/X.25，校验长度域至地址域", "cls": "seg-crc"},
    ]
    if len(apdu) >= 7 and apdu[0] in svc_map:
        svc = svc_map[apdu[0]]
        oad_hex = apdu[3:7].hex().upper()
        segs.append({"label": "服务/PIID", "hex": apdu[:3].hex(" ").upper(), "desc": f"{svc} · 序号 PIID=0x{apdu[2]:02X}", "cls": "seg-svc"})
        segs.append({"label": "对象 OAD/OMD", "hex": apdu[3:7].hex(" ").upper(), "desc": f"目标对象标识 {oad_hex}", "cls": "seg-oad"})
        if len(apdu) > 7:
            segs.append({"label": "数据/DAR/时标", "hex": apdu[7:].hex(" ").upper(), "desc": f"应用载荷共 {len(apdu) - 7} 字节（含数据编码、DAR 或时间标签）", "cls": "seg-data"})
    else:
        segs.append({"label": "APDU", "hex": apdu.hex(" ").upper(), "desc": f"应用层协议数据单元（{len(apdu)} 字节）", "cls": "seg-data"})
    segs.append({"label": "整帧校验 FCS", "hex": frame[fcs_pos:fcs_pos + 2].hex(" ").upper(), "desc": "CRC-16/X.25，校验整帧内容", "cls": "seg-crc"})
    segs.append({"label": "帧尾", "hex": f"{frame[-1]:02X}", "desc": "结束定界符 0x16", "cls": "seg-head"})
    return segs


def _dissect_645(frame: bytes) -> List[Dict[str, str]]:
    start = 0
    while start < len(frame) and frame[start] == 0xFE:
        start += 1
    segs: List[Dict[str, str]] = []
    if start > 0:
        segs.append({"label": "前导码", "hex": frame[:start].hex(" ").upper(), "desc": f"{start} 个唤醒字节 0xFE", "cls": "seg-len"})
    body = frame[start:]
    if len(body) < 12 or body[0] != 0x68 or body[7] != 0x68 or body[-1] != 0x16:
        segs.append({"label": "原始帧", "hex": body.hex(" ").upper(), "desc": "DL/T645 帧数据", "cls": "seg-data"})
        return segs
    data_len = body[9]
    ctrl = body[8]
    segs.extend([
        {"label": "帧头", "hex": "68", "desc": "DL/T645 起始符", "cls": "seg-head"},
        {"label": "表地址 A0..A5", "hex": body[1:7].hex(" ").upper(), "desc": "6 字节 BCD 地址域（低字节在前）", "cls": "seg-addr"},
        {"label": "第二帧头", "hex": "68", "desc": "数据区起始符", "cls": "seg-head"},
        {"label": "控制码 C", "hex": f"{ctrl:02X}", "desc": "请求控制码" if (ctrl & 0x80) == 0 else "从站正常应答控制码", "cls": "seg-ctrl"},
        {"label": "数据长 L", "hex": f"{data_len:02X}", "desc": f"数据域长度 {data_len} 字节", "cls": "seg-len"},
    ])
    if data_len > 0:
        segs.append({"label": "数据域 (+0x33)", "hex": body[10:10 + data_len].hex(" ").upper(), "desc": "传输时每字节已做 +0x33 加密偏移", "cls": "seg-data"})
    segs.append({"label": "校验和 CS", "hex": f"{body[10 + data_len]:02X}", "desc": "从首 68 至数据域末字节的模 256 累加和", "cls": "seg-crc"})
    segs.append({"label": "帧尾", "hex": "16", "desc": "结束符 0x16", "cls": "seg-head"})
    return segs


def _encode_dt_s(dt: datetime) -> bytes:
    return p698.encode_data(p698.D_DateTimeS, dt.strftime("%Y-%m-%d %H:%M:%S"))


class VirtualMeterLab:
    """纯内存教学演示电表状态机与真实协议收发器。"""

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
            self.zone_no = 1
            self.day_table_no = 1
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
                "3005": [],
                "3011": [],
                "3016": [],
                "301B": [],
                "301F": [],
                "3020": [],
                "3032": [],
                "3087": [{"seq": 1, "stamp": "2026-06-15 14:00:00", "detail": "绿码累计 128 个"}],
            }
            self.history: List[Dict[str, Any]] = []
            self.last_trace: Optional[Dict[str, Any]] = None
            return self.state_dict()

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
        if auto_report:
            self._emit_auto_report(oi, name, detail, seq)

    def _emit_auto_report(self, oi: str, name: str, detail: str, seq: int) -> None:
        oad = f"{oi}0200"
        piid = self._next_piid()
        apdu = bytes([0x88, 0x01, piid, 0x01]) + p698.oad_bytes(oad) + bytes([0x01]) + p698.encode_data(p698.D_DoubleLongUnsigned, seq) + bytes([0x00, 0x00])
        frame = p698.encode_frame(apdu, ctrl=0xC3)
        self.report_count += 1
        self.rx_count += 1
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
            "tx_segments": [],
            "rx_segments": _dissect_698(frame),
            "path": ["temp_adc" if oi == "3032" else ("relay_lcd" if oi == "301B" else "metering"), "event_mgr", "storage", "comm_bus", "ports"],
            "hops": [
                f"感知前端触发 {name} 越限条件",
                f"事件中心生成 {oi} 第 {seq} 条记录并写入非易失存储",
                "协议层封装 698 ReportNotification (0x88) 经载波口主动上报",
            ],
        })

    def _record_freeze(self, code: str, stamp: str) -> None:
        rows = self.freezes.setdefault(code, [])
        seq = (rows[0]["seq"] + 1) if rows else 1
        rows.insert(0, {"seq": seq, "stamp": stamp, "energy": round(self.forward_total, 4)})
        if len(rows) > 12:
            rows[:] = rows[:12]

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
            if int(self.forward_total) > prev_int:
                gained = int(self.forward_total) - prev_int
                self.green_codes += gained
                self._record_event("3087", "度电赋码", f"新增 {gained} 个绿码（累计 {self.green_codes}）")
        self.clock_dt = new_dt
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
                    self._record_event("3011", "掉电/欠压", f"电压跌落至 {self.voltage_v:.1f}V，进入休眠保护", auto_report=True)
                    notes.append("触发掉电事件 3011")
            if "current_a" in params:
                self.current_a = max(0.0, min(120.0, float(params["current_a"])))
                if not self.overcurrent_active and self.current_a >= 60.0 and self.relay_closed and self.voltage_v >= 130.0:
                    self.overcurrent_active = True
                    self._record_event("3005", "过流", f"电流达到 {self.current_a:.1f}A (≥60A 限值)", auto_report=True)
                    notes.append("触发过流事件 3005 并主动上报")
                elif self.overcurrent_active and self.current_a < 55.0:
                    self.overcurrent_active = False
            if "pf" in params:
                self.pf = max(0.5, min(1.0, float(params["pf"])))
            if "term_temp_c" in params:
                self.term_temp_c = max(-20.0, min(120.0, float(params["term_temp_c"])))
                if not self.overtemp_active and self.term_temp_c >= self.temp_limit_h:
                    self.overtemp_active = True
                    self._record_event("3032", "端子温度报警", f"端子温度 {self.term_temp_c:.1f}℃ ≥ 限值 {self.temp_limit_h:.0f}℃", auto_report=True)
                    notes.append("触发端子超温 3032 并经载波口主动上报")
                elif self.overtemp_active and self.term_temp_c <= self.temp_limit_l:
                    self.overtemp_active = False
                    notes.append("端子温度恢复正常")
            if "cover_open" in params:
                new_cov = bool(params["cover_open"])
                if not self.cover_open and new_cov:
                    self.cover_open = True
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
            if "tick_seconds" in params:
                trigs = self._integrate_seconds(int(params["tick_seconds"]))
                notes.extend(trigs)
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
                    # 跳到下一个费率分界点（6/10/18/22 点）
                    cur_h = self.clock_dt.hour
                    targets = [h for h in (6, 10, 18, 22) if h > cur_h]
                    nxt = self.clock_dt.replace(hour=targets[0], minute=0, second=0) if targets else (self.clock_dt + timedelta(days=1)).replace(hour=6, minute=0, second=0)
                    notes.extend(self._integrate_seconds(int((nxt - self.clock_dt).total_seconds())))
            return {"state": self.state_dict(), "notes": notes}

    def step_loop(self) -> Dict[str, Any]:
        with self._lock:
            stages = PROTOTYPES[self.proto_id]["loop_stages"]
            self.loop_idx = (self.loop_idx + 1) % len(stages)
            self._integrate_seconds(5)  # 模拟一次节拍推进 5 秒以观察电量微增
            return self.state_dict()

    def send_command(self, cmd_id: str, *, channel: str = "CH485", custom_oad: str = "") -> Dict[str, Any]:
        with self._lock:
            piid = self._next_piid()
            if cmd_id == "factory_645":
                entering = not self.in_factory
                payload = bytes.fromhex("0F55FF" if entering else "0FAA00")
                tx = p645.frame_645(0x1F, payload, addr=bytes.fromhex("AA" * 6))
                rx = p645.frame_645(0x9F, b"", addr=bytes.fromhex(self.addr_hex))
                self.in_factory = entering
                self.tx_count += 1
                self.rx_count += 1
                item = {
                    "id": f"cmd_{self.tx_count}",
                    "clock": self.clock_dt.strftime("%H:%M:%S"),
                    "channel": channel,
                    "protocol": "645",
                    "title": "645 进入厂内模式" if entering else "645 退出厂内模式",
                    "summary": f"645 0x1F 应答 0x9F · 当前厂内状态: {'已进入' if entering else '已退出'}",
                    "dar": 0,
                    "tx_hex": tx.hex(" ").upper(),
                    "rx_hex": rx.hex(" ").upper(),
                    "tx_segments": _dissect_645(tx),
                    "rx_segments": _dissect_645(rx),
                    "path": ["ports", "comm_bus", "esam", "comm_bus", "ports"],
                    "hops": [
                        f"主站经 {channel} 发送 DL/T645 扩展帧 (C=0x1F)",
                        "协议分发器识别为 645 帧并完成 CS 校验",
                        f"权限门禁更新厂内标志为 {'开启' if entering else '关闭'} 并返回 0x9F 确认",
                    ],
                }
                self._push_history(item)
                return {"item": item, "state": self.state_dict()}

            oad = (custom_oad.strip().upper() if cmd_id == "custom_get" else "").replace(" ", "")
            preset = next((p for p in COMMAND_PRESETS if p["id"] == cmd_id), None)
            if not oad and preset:
                oad = preset["oad"]
            if len(oad) != 8 or any(c not in "0123456789ABCDEF" for c in oad):
                oad = "00100400"
            oad_b = p698.oad_bytes(oad)
            op_kind = preset["op"] if preset else "GET"

            if op_kind == "GET":
                tx_apdu = bytes([0x05, 0x01, piid]) + oad_b + bytes([0x00])
                tx = p698.encode_frame(tx_apdu, ctrl=0x43)
                dar, data_bytes, summary, path, hops = self._handle_698_get(oad, channel)
                if dar == 0:
                    rx_apdu = bytes([0x85, 0x01, piid]) + oad_b + bytes([0x01]) + data_bytes + bytes([0x00, 0x00])
                else:
                    rx_apdu = bytes([0x85, 0x01, piid]) + oad_b + bytes([0x00, dar, 0x00, 0x00])
            elif op_kind == "SET":
                target_dt = self.clock_dt + timedelta(seconds=30)
                val_bytes = _encode_dt_s(target_dt)
                tx_apdu = bytes([0x06, 0x01, piid]) + oad_b + val_bytes + bytes([0x00])
                tx = p698.encode_frame(tx_apdu, ctrl=0x43)
                if self.in_factory or self.esam_authed:
                    self.clock_dt = target_dt
                    self._record_event("3016", "校时事件", f"表钟校至 {target_dt.strftime('%Y-%m-%d %H:%M:%S')}")
                    dar = 0
                    summary = f"校时成功 (DAR=0) · 新表钟 {target_dt.strftime('%Y-%m-%d %H:%M:%S')}"
                    path = ["ports", "comm_bus", "esam", "clock_rate", "event_mgr", "storage", "comm_bus", "ports"]
                    hops = [
                        f"经 {channel} 收到 698 SET-Request ({oad})",
                        "ESAM/厂内权限校验通过",
                        "时钟模块更新 RTC，事件中心记入 3016 校时记录并落盘",
                        "返回 SET-Response (DAR=0)",
                    ]
                else:
                    dar = 33
                    summary = "拒绝校时 (DAR=33 安全认证错) — 请先开启厂内模式或 ESAM 认证"
                    path = ["ports", "comm_bus", "esam", "comm_bus", "ports"]
                    hops = [
                        f"经 {channel} 收到 698 SET-Request ({oad})",
                        "ESAM/厂内权限门禁拦截：当前未认证且不在厂内态",
                        "直接返回 SET-Response (DAR=33)",
                    ]
                rx_apdu = bytes([0x86, 0x01, piid]) + oad_b + bytes([dar, 0x00, 0x00])
            else:
                tx_apdu = bytes([0x07, 0x01, piid]) + oad_b + bytes([0x00, 0x00])
                tx = p698.encode_frame(tx_apdu, ctrl=0x43)
                dar, summary, path, hops = self._handle_698_action(oad, channel)
                rx_apdu = bytes([0x87, 0x01, piid]) + oad_b + bytes([dar, 0x00, 0x00, 0x00])

            rx = p698.encode_frame(rx_apdu, ctrl=0xC3)
            self.tx_count += 1
            self.rx_count += 1
            item = {
                "id": f"cmd_{self.tx_count}",
                "clock": self.clock_dt.strftime("%H:%M:%S"),
                "channel": channel,
                "protocol": "698",
                "title": preset["label"] if preset else f"自定义读取 {oad}",
                "summary": summary,
                "dar": dar,
                "tx_hex": tx.hex(" ").upper(),
                "rx_hex": rx.hex(" ").upper(),
                "tx_segments": _dissect_698(tx),
                "rx_segments": _dissect_698(rx),
                "path": path,
                "hops": hops,
            }
            self._push_history(item)
            return {"item": item, "state": self.state_dict()}

    def _handle_698_get(self, oad: str, channel: str) -> Tuple[int, bytes, str, List[str], List[str]]:
        if oad.startswith("0010"):
            vals = [self.forward_total, *self.forward_rates]
            raw = p698.encode_data(p698.D_Array, [(p698.D_DoubleLongUnsigned, int(round(v * 10000))) for v in vals])
            summary = f"正向有功 总={self.forward_total:.4f} kWh · T1={self.forward_rates[0]:.2f} T2={self.forward_rates[1]:.2f} T3={self.forward_rates[2]:.2f} T4={self.forward_rates[3]:.2f}"
            path = ["ports", "comm_bus", "metering", "storage", "comm_bus", "ports"]
            hops = [f"经 {channel} 收到 698 GET {oad}", "从计量/电量台账读取总槽与 T1~T4 分费率电量", "按 4 位小数编码 array(double-long-unsigned) 应答"]
            return 0, raw, summary, path, hops
        if oad.startswith("2000") or oad.startswith("2001"):
            raw = p698.encode_data(p698.D_Struct, [
                (p698.D_LongUnsigned, int(round(self.voltage_v * 10))),
                (p698.D_DoubleLong, int(round(self.current_a * 1000))),
                (p698.D_DoubleLong, int(round(self._power_w() * 10))),
            ])
            summary = f"电压={self.voltage_v:.1f}V · 电流={self.current_a:.2f}A · 有功功率={self._power_w():.1f}W · PF={self.pf:.2f}"
            path = ["ports", "comm_bus", "metering", "comm_bus", "ports"]
            hops = [f"经 {channel} 收到 698 GET {oad}", "读取计量前端瞬时 U/I/P 寄存器", "封装工程量结构返回"]
            return 0, raw, summary, path, hops
        if oad.startswith("2010"):
            raw = p698.encode_data(p698.D_Array, [(p698.D_Long, int(round(self.term_temp_c * 10)))])
            st = "超温报警中!" if self.overtemp_active else "正常"
            summary = f"端子温度={self.term_temp_c:.1f}℃ (触发限值 {self.temp_limit_h:.0f}℃ / 恢复 {self.temp_limit_l:.0f}℃ · {st})"
            path = ["ports", "comm_bus", "temp_adc", "comm_bus", "ports"]
            hops = [f"经 {channel} 收到 698 GET {oad}", "读取端子测温传感数据与超温门限", "返回带符号 0.1℃ 精度温度值"]
            return 0, raw, summary, path, hops
        if oad == "40000200":
            raw = _encode_dt_s(self.clock_dt)
            rno, rname = _rate_for_hour(self.clock_dt.hour)
            summary = f"表钟={self.clock_dt.strftime('%Y-%m-%d %H:%M:%S')} · 当前费率 T{rno}({rname})"
            path = ["ports", "comm_bus", "clock_rate", "comm_bus", "ports"]
            hops = [f"经 {channel} 收到 698 GET 40000200", "读取 RTC 实时日历时钟", "编码 date_time_s (7字节) 返回"]
            return 0, raw, summary, path, hops
        if oad == "40010200":
            raw = p698.encode_data(p698.D_OctetString, bytes.fromhex(self.addr_hex))
            return 0, raw, f"通信地址={self.addr_hex}", ["ports", "comm_bus", "storage", "comm_bus", "ports"], [f"读取通信地址 {self.addr_hex}"]
        if oad.startswith("50"):
            code = oad[:4]
            recs = self.freezes.get(code)
            if recs is None:
                return 6, b"", f"冻结对象 {oad} 不存在 (DAR=6)", ["ports", "comm_bus", "freeze_mgr", "comm_bus", "ports"], ["查询冻结台账未命中，返回 DAR=6"]
            latest = recs[0] if recs else {"seq": 0, "stamp": "-", "energy": 0.0}
            raw = p698.encode_data(p698.D_Struct, [
                (p698.D_DoubleLongUnsigned, int(latest["seq"])),
                (p698.D_DoubleLongUnsigned, int(round(latest["energy"] * 10000))),
            ])
            summary = f"冻结 {code} 最新记录 #{latest['seq']} · 时标 {latest['stamp']} · 电量 {latest['energy']:.4f} kWh（共 {len(recs)} 条）"
            path = ["ports", "comm_bus", "freeze_mgr", "storage", "comm_bus", "ports"]
            hops = [f"经 {channel} 收到 698 GET {oad}", f"冻结中心从存储区读取 {code} 最新记录 #{latest['seq']}", "组装冻结记录结构应答"]
            return 0, raw, summary, path, hops
        if oad.startswith("30"):
            oi = oad[:4]
            recs = self.events.get(oi)
            if recs is None:
                return 6, b"", f"事件对象 {oad} 不存在 (DAR=6)", ["ports", "comm_bus", "event_mgr", "comm_bus", "ports"], ["事件目录未找到，返回 DAR=6"]
            cnt = len(recs)
            raw = p698.encode_data(p698.D_DoubleLongUnsigned, cnt)
            latest_txt = f"最近一次 @ {recs[0]['stamp']} ({recs[0]['detail']})" if recs else "暂无发生记录"
            summary = f"事件 {oi} 累计 {cnt} 次 · {latest_txt}"
            path = ["ports", "comm_bus", "event_mgr", "storage", "comm_bus", "ports"]
            hops = [f"经 {channel} 收到 698 GET {oad}", f"事件中心从存储区读取 {oi} 累计次数与记录", "返回事件计数"]
            return 0, raw, summary, path, hops
        if oad.startswith("F100"):
            raw = p698.encode_data(p698.D_OctetString, bytes.fromhex("0102030405060708"))
            return 0, raw, "ESAM 序列号 0102030405060708（允许明文读取）", ["ports", "comm_bus", "esam", "comm_bus", "ports"], ["读取 ESAM 公开信息（明文放行）"]
        return 6, b"", f"未模拟对象 {oad} (DAR=6 对象不存在)", ["ports", "comm_bus", "comm_bus", "ports"], [f"协议分发器未找到对象 {oad}，返回 DAR=6"]

    def _handle_698_action(self, oad: str, channel: str) -> Tuple[int, str, List[str], List[str]]:
        if oad == "50000300":
            stamp = self.clock_dt.strftime("%Y-%m-%d %H:%M:%S")
            self._record_freeze("5000", stamp)
            seq = self.freezes["5000"][0]["seq"]
            return (
                0,
                f"瞬时冻结成功 (DAR=0) · 新记录 #{seq} @ {stamp} ({self.forward_total:.4f} kWh)",
                ["ports", "comm_bus", "freeze_mgr", "metering", "storage", "comm_bus", "ports"],
                [f"经 {channel} 收到瞬时冻结 ACTION 50000300", "冻结中心抓取当前表钟与计量电量快照", f"写入瞬时冻结记录 #{seq} 至存储区并返回 DAR=0"],
            )
        if oad in ("80008100", "80008200"):
            is_off = oad == "80008100"
            act_cn = "拉闸" if is_off else "合闸"
            if not (self.in_factory or self.esam_authed):
                return (
                    33,
                    f"拒绝{act_cn} (DAR=33 安全认证错) — 请先进入厂内模式或开启 ESAM 认证",
                    ["ports", "comm_bus", "esam", "comm_bus", "ports"],
                    [f"经 {channel} 收到远程{act_cn} ACTION {oad}", "ESAM/厂内权限门禁拒绝未认证控制命令", "返回 DAR=33"],
                )
            self.relay_closed = not is_off
            ev_oi = "301F" if is_off else "3020"
            self._record_event(ev_oi, f"远程{act_cn}", f"命令 {oad} 执行完成，电量 {self.forward_total:.4f} kWh")
            return (
                0,
                f"远程{act_cn}成功 (DAR=0) · 继电器当前状态: {'合闸供电' if self.relay_closed else '拉闸断电'}",
                ["ports", "comm_bus", "esam", "relay_lcd", "event_mgr", "storage", "comm_bus", "ports"],
                [f"经 {channel} 收到远程{act_cn} ACTION {oad}", "安全/厂内校验通过", f"驱动磁保持继电器{act_cn}并刷新 LCD 图标", f"事件中心记入 {ev_oi} 并落盘，返回 DAR=0"],
            )
        return 6, f"不支持动作 {oad} (DAR=6)", ["ports", "comm_bus", "comm_bus", "ports"], ["未知动作 OMD，返回 DAR=6"]

    def _lcd_screens(self) -> List[Dict[str, str]]:
        rno, rname = _rate_for_hour(self.clock_dt.hour)
        alarms = []
        if self.overtemp_active:
            alarms.append("端子超温")
        if self.overcurrent_active:
            alarms.append("过流")
        if self.cover_open:
            alarms.append("开盖")
        if self.voltage_v < 130.0:
            alarms.append("欠压")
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
                "presets": COMMAND_PRESETS,
                "env": {
                    "voltage_v": self.voltage_v,
                    "current_a": self.current_a,
                    "pf": self.pf,
                    "power_w": self._power_w(),
                    "term_temp_c": self.term_temp_c,
                    "temp_limit_h": self.temp_limit_h,
                    "temp_limit_l": self.temp_limit_l,
                    "overtemp_active": self.overtemp_active,
                    "overcurrent_active": self.overcurrent_active,
                    "battery_v": self.battery_v,
                    "relay_closed": self.relay_closed,
                    "cover_open": self.cover_open,
                    "in_factory": self.in_factory,
                    "esam_authed": self.esam_authed,
                    "clock": self.clock_dt.strftime("%Y-%m-%d %H:%M:%S"),
                    "rate_no": rno,
                    "rate_name": rname,
                    "forward_total": self.forward_total,
                    "forward_rates": list(self.forward_rates),
                    "reverse_total": self.reverse_total,
                    "green_codes": self.green_codes,
                },
                "lcd": {
                    "page": self.lcd_page,
                    "total": len(screens),
                    "current": screens[self.lcd_page % len(screens)],
                    "alarms": {
                        "overtemp": self.overtemp_active,
                        "overcurrent": self.overcurrent_active,
                        "cover": self.cover_open,
                        "factory": self.in_factory,
                        "esam": self.esam_authed,
                        "relay_off": not self.relay_closed,
                    },
                },
                "loop": {"index": self.loop_idx, "stage": cur_loop, "stages": proto["loop_stages"]},
                "counters": {
                    "tx": self.tx_count,
                    "rx": self.rx_count,
                    "reports": self.report_count,
                    "freezes": {k: len(v) for k, v in self.freezes.items()},
                    "events": {k: len(v) for k, v in self.events.items()},
                },
                "freezes": self.freezes,
                "events": self.events,
                "last_trace": self.last_trace,
                "history": self.history[:15],
            }
