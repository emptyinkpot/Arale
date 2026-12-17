from __future__ import annotations

import ast
from copy import deepcopy
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
from typing import Any, Dict, List, Optional


def _step(key: str, title: str, detail: str = "", match: Optional[List[str]] = None) -> Dict[str, Any]:
    return {
        "key": key,
        "title": title,
        "detail": detail,
        "match": list(match or [title]),
        "status": "pending",
        "elapsed": None,
        "count": 0,
    }


def _col(key: str, label: str, width: str = "", mono: bool = False, align: str = "left") -> Dict[str, Any]:
    return {"key": key, "label": label, "width": width, "mono": mono, "align": align}


def _row(row_id: str, cells: Dict[str, Any], detail: Optional[Dict[str, Any]] = None, children: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    out = {"id": row_id, "cells": dict(cells), "status": "pending", "updated_seq": 0, "detail": detail}
    if children:
        out["children"] = children
    return out


def _table(
    tid: str,
    title: str,
    columns: List[Dict[str, Any]],
    rows: List[Dict[str, Any]],
    subtitle: str = "",
    detail_panel: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {"id": tid, "title": title, "subtitle": subtitle, "columns": columns, "rows": rows}
    if detail_panel:
        out["detail_panel"] = detail_panel
    return out


def _common_head(include_factory: bool = True, include_snapshot: bool = False) -> List[Dict[str, Any]]:
    steps = [
        _step("init", "启动测试进程", "初始化运行上下文", ["启动测试进程", "启动黑窗测试"]),
        _step("serial", "串口探活与连接", "自动探测串口并校核表钟", ["串口探活与连接", "打开采集串口", "连接电表"]),
    ]
    if include_factory:
        steps.append(_step("enter_factory", "进入厂内模式", "645 厂内解锁", ["进入厂内模式"]))
    if include_snapshot:
        steps.append(_step("snapshot", "保存电表原态", "快照表钟与关键参数", ["保存电表原态", "备份费率配置"]))
    return steps


def _common_tail(include_restore: bool = False, include_factory: bool = True) -> List[Dict[str, Any]]:
    steps = []
    if include_restore:
        steps.append(_step("restore", "恢复电表原态", "恢复表钟与参数并回读", ["恢复电表原态", "恢复费率配置", "恢复 RS485 原波特率", "恢复蓝牙原配置"]))
    if include_factory:
        steps.append(_step("exit_factory", "退出厂内模式", "安全退出厂内状态", ["退出厂内模式"]))
    steps.append(_step("done", "执行完成", "汇总结果与日志", ["执行完成"]))
    return steps


def _unwrap_scalar(v: Any) -> Any:
    if isinstance(v, (list, tuple)) and len(v) == 1:
        return v[0]
    if isinstance(v, str):
        m = re.match(r"^\[\s*['\"]?([^'\"\[\],]+)['\"]?\s*\]$", v.strip())  # 兜底拆包 ['247.3'] 字符串
        if m:
            return m.group(1)
    return v


def _to_dec(v: Any) -> Optional[Decimal]:
    v = _unwrap_scalar(v)
    if v is None:
        return None
    if isinstance(v, Decimal):
        return v
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return Decimal(str(v))
    s = str(v).strip()
    m = re.match(r"^[+-]?\d+(?:\.\d+)?", s)
    if not m:
        return None
    try:
        return Decimal(m.group(0))
    except InvalidOperation:
        return None


def _parse_stamp(s: Any) -> Optional[datetime]:
    if not s:
        return None
    try:
        return datetime.strptime(str(s).strip()[:19], "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None


_ITEMS_18_META = [
    ("00100401", "正向有功总"), ("00200401", "反向有功总"), ("00300401", "组合无功1总"), ("00400401", "组合无功2总"),
    ("00500401", "一象限无功总"), ("00600401", "二象限无功总"), ("00700401", "三象限无功总"), ("00800401", "四象限无功总"),
    ("01100401", "正向基波总"), ("01200401", "反向基波总"), ("02100401", "正向谐波总"), ("02200401", "反向谐波总"),
    ("20000200", "A相电压"), ("20010200", "A相电流"), ("20010400", "零线电流"), ("20040200", "有功功率"),
    ("20050200", "无功功率"), ("200A0200", "功率因数"),
]

_ITEMS_18_COLS = [
    _col("name", "对象名称", "115px"),
    _col("oad", "OAD", "95px", True),
    _col("cur", "冻结时刻当前值", "130px", True, "right"),
    _col("frz", "冻结记录值", "130px", True, "right"),
    _col("diff", "差值 / 结论", "", True, "right"),
]


_BASE_10_OIS = [
    ("0010", "正向有功"), ("0020", "反向有功"), ("0050", "一象限无功"),
    ("0060", "二象限无功"), ("0070", "三象限无功"), ("0080", "四象限无功"),
    ("0110", "正向基波有功"), ("0120", "反向基波有功"), ("0210", "正向谐波有功"), ("0220", "反向谐波有功"),
]

_ALL_13_OIS = [
    ("0000", "组合有功"), ("0010", "正向有功"), ("0020", "反向有功"),
    ("0030", "组合无功1"), ("0040", "组合无功2"), ("0050", "一象限无功"),
    ("0060", "二象限无功"), ("0070", "三象限无功"), ("0080", "四象限无功"),
    ("0110", "正向基波有功"), ("0120", "反向基波有功"), ("0210", "正向谐波有功"), ("0220", "反向谐波有功"),
]


def _bp_read_energy_50() -> Dict[str, Any]:
    return {
        "kind": "read_energy_50",
        "steps": [
            *_common_head(include_factory=False),
            _step("loop_read", "循环抄读正向有功总电能", "按设定间隔持续读取 00100401", ["循环抄读正向有功总电能"]),
            _step("done", "停止抄读", "结束采集并释放串口", ["手动停止抄读", "执行完成"]),
        ],
        "tables": [
            _table(
                "samples",
                "正向有功总电能持续抄读记录",
                [
                    _col("idx", "序号", "58px", True, "center"),
                    _col("clock", "时刻", "78px", True),
                    _col("chip", "芯片", "72px"),
                    _col("oad", "OAD", "92px", True),
                    _col("val", "正向有功总电能", "130px", True, "right"),
                    _col("extra", "原始 / 耗时", "", True),
                ],
                [_row(f"r{i}", {"idx": f"#{i}", "oad": "00100401"}) for i in range(1, 6)],
                "按顺序填入最近抄读值，超出 5 次自动追加",
            ),
        ],
    }


def _bp_1_1() -> Dict[str, Any]:
    combo_rows = [
        _row("0000_m1", {"name": "组合有功", "param": "41120200", "mode": "0x05 (正+反)"}),
        _row("0000_m2", {"name": "组合有功", "param": "41120200", "mode": "0x09 (正-反)"}),
        _row("0030_m1", {"name": "组合无功1", "param": "41130200", "mode": "0x55 (四象全加)"}),
        _row("0030_m2", {"name": "组合无功1", "param": "41130200", "mode": "0x99 (一-二+三-四)"}),
        _row("0040_m1", {"name": "组合无功2", "param": "41140200", "mode": "0x55 (四象全加)"}),
        _row("0040_m2", {"name": "组合无功2", "param": "41140200", "mode": "0x99 (一-二+三-四)"}),
    ]
    restore_rows = [
        _row("41120200", {"param": "41120200", "name": "组合有功特征字"}),
        _row("41130200", {"param": "41130200", "name": "组合无功1特征字"}),
        _row("41140200", {"param": "41140200", "name": "组合无功2特征字"}),
    ]
    return {
        "kind": "1_1",
        "steps": [
            *_common_head(True, True),
            _step("baseline", "抄读基础电量基线", "10 项基础电类 4 位精度", ["抄读基础电量基线"]),
            _step("combo_active", "切换组合特征字 组合有功", "41120200 (0x05 / 0x09)", ["切换组合特征字 组合有功"]),
            _step("combo_r1", "切换组合特征字 组合无功1", "41130200 (0x55 / 0x99)", ["切换组合特征字 组合无功1"]),
            _step("combo_r2", "切换组合特征字 组合无功2", "41140200 (0x55 / 0x99)", ["切换组合特征字 组合无功2"]),
            *_common_tail(True, True),
        ],
        "tables": [
            _table(
                "combo",
                "表 1：组合特征字切换与理论计算核对表",
                [
                    _col("name", "组合电类", "88px"),
                    _col("param", "特征字OAD", "88px", True),
                    _col("mode", "设定模式", "120px", True),
                    _col("dar", "写DAR", "78px", True),
                    _col("rb", "回读特征字", "96px", True),
                    _col("sources", "基础源电量摘要", ""),
                    _col("theory", "理论组合值", "108px", True, "right"),
                    _col("actual", "实读组合值", "108px", True, "right"),
                    _col("diff", "差值", "82px", True, "right"),
                ],
                combo_rows,
            ),
            _table(
                "base",
                "表 2：10 类基础电量基线表",
                [
                    _col("name", "电类", "115px"),
                    _col("oad", "OAD", "92px", True),
                    _col("val", "4位电量", "125px", True, "right"),
                    _col("tail", "尾数(0601)", "100px", True, "right"),
                    _col("raw", "原始值 / 倍率", "", True),
                ],
                [_row(oi, {"name": cn, "oad": f"{oi}0401"}) for oi, cn in _BASE_10_OIS],
            ),
            _table(
                "restore",
                "表 3：原态特征字恢复核对表",
                [
                    _col("param", "特征字OAD", "95px", True),
                    _col("name", "名称", "130px"),
                    _col("orig", "原态快照值", "130px", True),
                    _col("after", "恢复回读", "130px", True),
                    _col("eq", "一致性", ""),
                ],
                restore_rows,
            ),
        ],
    }


def _bp_1_2() -> Dict[str, Any]:
    return {
        "kind": "1_2",
        "steps": [
            *_common_head(True, False),
            _step("cur", "读取组合规则与双芯当前电量", "管理芯 + 计量芯 13 类", ["读取组合规则与双芯当前电量"]),
            _step("cfg", "读取双芯分钟冻结配置", "50020300", ["读取双芯分钟冻结配置"]),
            _step("snapshot", "保存计量芯表钟", "原态快照", ["保存电表原态"]),
            _step("freeze", "拨钟触发分钟冻结并等待记录", "双芯 50020200 同刻对拍", ["拨钟触发分钟冻结并等待记录"]),
            *_common_tail(True, True),
        ],
        "tables": [
            _table(
                "mirror",
                "表 1：13 类当前电量双芯对拍表",
                [
                    _col("name", "电类", "105px"),
                    _col("oi", "OI", "56px", True),
                    _col("manage4", "管理芯4位", "105px", True, "right"),
                    _col("tail", "管理芯尾数", "84px", True, "right"),
                    _col("manage6", "管理芯合成6位", "115px", True, "right"),
                    _col("meter4", "计量芯4位", "105px", True, "right"),
                    _col("meter6", "计量芯6位", "115px", True, "right"),
                    _col("diff4", "4位差", "82px", True, "right"),
                    _col("diff6", "6位差", "88px", True, "right"),
                ],
                [_row(oi, {"name": cn, "oi": oi}) for oi, cn in _ALL_13_OIS],
            ),
            _table(
                "freeze_chips",
                "表 2：双芯分钟冻结配置与触发核对表",
                [
                    _col("chip", "芯片", "82px"),
                    _col("cfg", "50020300 关联配置", "190px"),
                    _col("seq", "冻结序号", "76px", True, "center"),
                    _col("stamp", "冻结时标", "155px", True),
                    _col("summary", "冻结数据摘要", ""),
                ],
                [_row("管理芯", {"chip": "管理芯"}), _row("计量芯", {"chip": "计量芯"})],
            ),
            _table(
                "freeze_cmp",
                "表 3：同刻分钟冻结双芯逐项对拍表 (50020200)",
                [
                    _col("name", "电类", "115px"),
                    _col("oi", "OI", "64px", True),
                    _col("manage", "管理芯冻结值", "145px", True, "right"),
                    _col("meter", "计量芯冻结值", "145px", True, "right"),
                    _col("diff", "双芯差值", "", True, "right"),
                ],
                [_row(oi, {"name": cn, "oi": oi}) for oi, cn in _BASE_10_OIS],
            ),
        ],
    }


def _bp_1_3() -> Dict[str, Any]:
    freezes = [
        ("5000", "瞬时"), ("5002", "分钟"), ("5003", "小时"), ("5004", "日"),
        ("5005", "结算日"), ("5006", "月"), ("5008", "约定时区"), ("5009", "约定时段"),
        ("500A", "约定费率"), ("500B", "约定阶梯"), ("5011", "阶梯结算"),
    ]
    return {
        "kind": "1_3",
        "steps": [
            *_common_head(True, True),
            _step("cfg11", "读取 11 类冻结原关联配置", "5000~5011 配置", ["读取 11 类冻结原关联配置"]),
            _step("digits", "读取双芯 6 位高精度电量与脉冲常数", "10 类电量 + 4109/410A", ["读取双芯 6 位高精度电量与脉冲常数"]),
            _step("min_digit", "分钟冻结边界精度比对", "2027-01-02 00:00", ["分钟冻结边界精度比对"]),
            _step("all_freeze", "11 类管理芯冻结精度采集", "瞬时/分钟/小时/日/结算/月/切换/阶梯", ["冻结精度采集:"]),
            *_common_tail(True, True),
        ],
        "tables": [
            _table(
                "digits",
                "表 1：10 类当前电量 2/4/尾数/6位换算校验表",
                [
                    _col("name", "电类", "105px"),
                    _col("oi", "OI", "56px", True),
                    _col("e2", "2位(02)", "95px", True, "right"),
                    _col("e4", "4位(04)", "105px", True, "right"),
                    _col("tail", "尾数(06)", "78px", True, "right"),
                    _col("manage6", "管理芯合成6位", "120px", True, "right"),
                    _col("meter6", "计量芯6位", "115px", True, "right"),
                    _col("diff", "双芯差值", "96px", True, "right"),
                ],
                [_row(oi, {"name": cn, "oi": oi}) for oi, cn in _BASE_10_OIS],
                "运行后自动填入有功/无功脉冲常数 (4109/410A)",
            ),
            _table(
                "freezes",
                "表 2：11 类管理芯冻结精度采集进度表",
                [
                    _col("name", "冻结类型", "84px"),
                    _col("oad", "记录 OAD", "92px", True),
                    _col("cfg", "关联配置 (项/深)", "180px"),
                    _col("stamp", "冻结时标", "152px", True),
                    _col("result", "实测冻结精度摘要", ""),
                ],
                [_row(code, {"name": cn, "oad": f"{code}0200"}) for code, cn in freezes],
                detail_panel={"title": "冻结关联配置与实测明细子表", "empty_hint": "点击上方任意带底纹冻结类，切换查看该类的关联配置或实测明细"},
            ),
        ],
    }


def _bp_2_1() -> Dict[str, Any]:
    offsets = ("+90", "-90", "+0", "+1", "-1", "+2", "-2")
    return {
        "kind": "2_1",
        "steps": [
            *_common_head(True, True),
            _step("sync", "多偏移校时同步验证", "7 组时间偏移 (+90s/-90s/0s/±1s/±2s)", ["多偏移校时同步验证", "校时同步采集"]),
            *_common_tail(True, True),
        ],
        "tables": [
            _table(
                "offsets",
                "7 组时间偏移双芯校时同步核对表",
                [
                    _col("offset", "偏移量", "68px", True, "right"),
                    _col("align", "校前对齐钟", "150px", True),
                    _col("target", "目标写入钟", "150px", True),
                    _col("dar", "写DAR", "76px", True),
                    _col("d0", "首轮偏差", "78px", True, "right"),
                    _col("dn", "末轮偏差", "78px", True, "right"),
                    _col("dmax", "最大|差|", "78px", True, "right"),
                    _col("behavior", "同步行为判定", ""),
                ],
                [_row(off, {"offset": f"{off}s"}) for off in offsets],
                "规范：±90s/±2s 应跟随至 |差|≤1s，0s/±1s 保持稳态不误拉（点击行切换下方 10 轮采样表）",
                detail_panel={"title": "表 2：双芯表钟 10 轮采样轨迹表", "empty_hint": "点击上方任意已采集偏移量行，查看对应的 10 轮双芯表钟采样轨迹"},
            ),
        ],
    }


def _bp_3_1() -> Dict[str, Any]:
    return {
        "kind": "3_1",
        "steps": [
            *_common_head(True, True),
            _step("cfg", "配置 12 费率槽与 8 张备用日时段表", "400C0204/03 = 12", ["配置 12 费率槽与 8 张备用日时段表"]),
            _step("act", "激活备用日时段表", "写切换日期并跨点切套", ["激活备用日时段表"]),
            _step("measure", "逐费率槽采集电量增量", "T1～T12 各计量 60s", ["逐费率槽采集电量增量", "拨钟跨界"]),
            *_common_tail(True, True),
        ],
        "tables": [
            _table(
                "cfg",
                "表 1：12 费率参数与切套配置核对表",
                [
                    _col("item", "配置项", "145px"),
                    _col("oad", "OAD", "95px", True),
                    _col("target", "目标值", "105px", True),
                    _col("dar", "应答DAR", "88px", True),
                    _col("rb", "回读核对", ""),
                ],
                [
                    _row("400C0204", {"item": "费率数", "oad": "400C0204", "target": "12"}),
                    _row("400C0203", {"item": "日时段数", "oad": "400C0203", "target": "12"}),
                    _row("4017", {"item": "8张备用日时段表", "oad": "40170201~08", "target": "12段×2h"}),
                    _row("40090200", {"item": "切套激活与回读", "oad": "40090200", "target": "4016==4017"}),
                ],
            ),
            _table(
                "slots",
                "表 2：T1～T12 逐时段计量归属核对表",
                [
                    _col("slot", "测试时段", "72px", True, "center"),
                    _col("clock", "表钟窗口", "165px", True),
                    _col("total_d", "总槽增量(kWh)", "115px", True, "right"),
                    _col("target_d", "目标槽增量(kWh)", "120px", True, "right"),
                    _col("other_max", "非目标11槽最大增量", "130px", True, "right"),
                    _col("diff", "总-目标差(kWh)", "", True, "right"),
                ],
                [_row(f"T{i}", {"slot": f"T{i}"}) for i in range(1, 13)],
                "规范：每时段仅总槽与目标槽增长且相等，其余 11 槽增量应为 0（点击行展开下方全 13 槽明细）",
                detail_panel={"title": "表 3：所选时段全 13 槽起/止/增量对照表", "empty_hint": "点击上方任意已采集费率时段 (T1~T12)，查看全 13 槽起/止/增量"},
            ),
        ],
    }


def _bp_3_2() -> Dict[str, Any]:
    ro_rows = [_row("40140200", {"name": "当前年时区表", "oad": "40140200"})] + [
        _row(f"401602{i:02X}", {"name": f"当前日时段表 {i}", "oad": f"401602{i:02X}"}) for i in range(1, 9)
    ]
    abn_rows = [
        _row("15分钟间隔", {"scene": "15 分钟最小合法间隔", "expect": "DAR=0 且回读一致"}),
        _row("14分钟间隔", {"scene": "14 分钟非法间隔", "expect": "拒写且原值不变"}),
        _row("时段输入乱序", {"scene": "时段乱序输入", "expect": "拒写或自动重排"}),
        _row("跨零点间隔14分钟", {"scene": "跨零点 14 分钟非法间隔", "expect": "拒写且原值不变"}),
    ]
    stages = [
        ("init_cfg", "初始配置与写保护探测", "9 张当前表只读拒写"),
        ("backup_cfg", "备用套配置与异常输入", "8 日表×14段 + 8 时区 + 4 异常"),
        ("zone_switch", "年时区表独立切换", "40080200 切套 + 5008 冻结"),
        ("day_switch", "日时段表独立切换", "40090200 切套 + 5009 冻结"),
        ("day_tables", "8 张日时段表交界计量", "224 窗口 (8×14×2)"),
        ("zone_bounds", "8 个年时区边界计量", "24 窗口 (8×3)"),
        ("special_days", "公共假日与周休日优先级", "46 窗口 (假日>周休>普通)"),
    ]
    return {
        "kind": "3_2",
        "steps": [
            *_common_head(True, True),
            _step("init_cfg", "读取初始费率配置与写保护探测", "当前/备用表与参数", ["读取初始费率配置与写保护探测"]),
            _step("backup_cfg", "配置备用套并测试异常输入", "8 张日表 + 8 时区 + 4 组异常输入", ["配置备用套并测试异常输入"]),
            _step("zone_switch", "激活备用年时区表", "年时区表独立切换", ["激活备用年时区表"]),
            _step("day_switch", "激活备用日时段表", "日时段表独立切换", ["激活备用日时段表"]),
            _step("day_tables", "采集 8 张日时段表交界计量", "14 段/表分界观测", ["采集 8 张日时段表交界计量"]),
            _step("zone_bounds", "采集 8 个年时区边界计量", "8 个时区交界观测", ["采集 8 个年时区边界计量"]),
            _step("special_days", "采集公共假日与周休日优先级计量", "假日与周休日全场景", ["采集公共假日与周休日优先级计量"]),
            *_common_tail(True, True),
        ],
        "tables": [
            _table(
                "ro_protect",
                "表 1：当前套只读写保护探测表 (9 张表)",
                [_col("name", "当前套表", "130px"), _col("oad", "OAD", "95px", True), _col("dar", "尝试写应答DAR", "125px", True), _col("unchanged", "写前后内容不变", "")],
                ro_rows,
            ),
            _table(
                "abnormal",
                "表 2：备用套合法/异常输入边界核对表 (40170201)",
                [_col("scene", "边界场景", "175px"), _col("expect", "规范预期", "145px"), _col("dar", "写应答DAR", "110px", True), _col("rb", "回读结果", "")],
                abn_rows,
            ),
            _table(
                "phases",
                "表 3：两套切换与 294 窗口分阶段计量汇总表",
                [
                    _col("phase", "场景阶段", "165px"),
                    _col("desc", "验证内容", "165px"),
                    _col("windows", "窗口(正确/总)", "105px", True, "right"),
                    _col("clock", "最新表钟", "152px", True),
                    _col("status", "阶段结论", ""),
                ],
                [_row(rid, {"phase": name, "desc": desc}) for rid, name, desc in stages],
            ),
        ],
    }


def _bp_4_1() -> Dict[str, Any]:
    rows = [_row("before", {"stage": "触发前基线"})] + [_row(f"t{i}", {"stage": f"第 {i} 次瞬时触发"}) for i in range(1, 5)]
    return {
        "kind": "4_1",
        "steps": [
            *_common_head(True, False),
            _step("cfg", "读取瞬时冻结关联配置", "50000300", ["读取瞬时冻结关联配置"]),
            _step("before", "读取触发前表钟与历史瞬时冻结", "Selector9 上1~4次", ["读取触发前表钟与历史瞬时冻结"]),
            _step("t1", "执行瞬时冻结触发 (1/4)", "50000300 动作", ["执行瞬时冻结触发 (1/4)"]),
            _step("t2", "执行瞬时冻结触发 (2/4)", "间隔 ≥60s", ["执行瞬时冻结触发 (2/4)", "等待第 2/4 次触发间隔"]),
            _step("t3", "执行瞬时冻结触发 (3/4)", "间隔 ≥60s", ["执行瞬时冻结触发 (3/4)", "等待第 3/4 次触发间隔"]),
            _step("t4", "执行瞬时冻结触发 (4/4)", "验证 3 次轮换 + 上4次越界空", ["执行瞬时冻结触发 (4/4)", "等待第 4/4 次触发间隔"]),
            *_common_tail(False, True),
        ],
        "tables": [
            _table(
                "triggers",
                "瞬时冻结 4 次触发与历史队列轮换表 (50000200 · Selector9)",
                [
                    _col("stage", "阶段", "104px"),
                    _col("dar", "触发DAR", "78px", True),
                    _col("p1", "上 1 次 (最新)", "98px", True),
                    _col("p2", "上 2 次", "94px", True),
                    _col("p3", "上 3 次 (满容)", "98px", True),
                    _col("p4", "上 4 次 (越界)", "82px", True),
                    _col("cmp", "当前 vs 冻结比对", ""),
                ],
                rows,
                "规范(深度 N=3)：第 4 次触发后 上1~3次 应为第 4/3/2 次，上4次(越界) 返回空（点击行看各次冻结明细）",
                detail_panel={"title": "表 2：所选阶段瞬时冻结记录明细表", "empty_hint": "点击上方任意带底纹阶段行，并在本栏切换「上1次/上2次/上3次」查看冻结值"},
            ),
        ],
    }


def _bp_4_2() -> Dict[str, Any]:
    periods = [("1", "1 分钟周期 (2次跨点)"), ("60", "60 分钟周期 (2次跨点)"), ("15", "15 分钟周期 (2次跨点)"), ("0", "异常边界 0 分钟 (应拒)"), ("61", "异常边界 61 分钟 (应拒)")]
    return {
        "kind": "4_2",
        "steps": [
            *_common_head(True, True),
            _step("prep", "读取测试前分钟冻结记录并补齐采集项", "通道 0 补齐 18 项", ["读取测试前分钟冻结记录并补齐采集项"]),
            _step("p1", "分钟冻结周期 1min 采集", "配置间隔并跨点 2 次", ["分钟冻结周期 1min 采集"]),
            _step("p60", "分钟冻结周期 60min 采集", "配置间隔并跨点 2 次", ["分钟冻结周期 60min 采集"]),
            _step("p15", "分钟冻结周期 15min 采集", "配置间隔并跨点 2 次", ["分钟冻结周期 15min 采集"]),
            _step("b0", "探测异常分钟间隔 (0min)", "写配置并回读确认", ["探测异常分钟间隔 (0min)"]),
            _step("b61", "探测异常分钟间隔 (61min)", "写配置并回读确认", ["探测异常分钟间隔 (61min)"]),
            *_common_tail(True, True),
        ],
        "tables": [
            _table(
                "periods",
                "表 1：分钟冻结多周期与异常边界核对表 (50020200)",
                [
                    _col("period", "周期项", "168px"),
                    _col("cfg_dar", "写配置DAR", "84px", True),
                    _col("rb_period", "回读周期", "86px", True),
                    _col("c1", "跨点 1 (序号/时标)", "128px", True),
                    _col("c2", "跨点 2 (序号/时标)", "128px", True),
                    _col("gap", "时标间隔", "76px", True, "right"),
                    _col("match", "18项一致/备注", ""),
                ],
                [_row(p, {"period": lbl}) for p, lbl in periods],
                "点击带底纹周期行切换下方 18 项对照表，并在表 2 标题栏切换「跨点 1 / 跨点 2」",
                detail_panel={"title": "表 2：18 项分钟冻结 vs 当前值逐项对照表", "empty_hint": "点击上方任意带底纹周期行 (1/60/15 分钟) 查看每次跨点的 18 项逐项对照"},
            ),
        ],
    }


def _bp_4_3() -> Dict[str, Any]:
    return {
        "kind": "4_3",
        "steps": [
            *_common_head(True, True),
            _step("cfg", "读取双芯小时冻结配置", "50030300", ["读取双芯小时冻结配置"]),
            _step("before", "读取触发前小时冻结与容量边界", "位置 1..3 及 254/255", ["读取触发前小时冻结与容量边界"]),
            _step("h1", "整点冻结跨界采集 (1/2)", "拨钟跨整点并抄读", ["整点冻结跨界采集 (1/2)"]),
            _step("h2", "整点冻结跨界采集 (2/2)", "拨钟跨整点并抄读", ["整点冻结跨界采集 (2/2)"]),
            _step("cap", "触发后容量边界探读", "位置 254/255", ["触发后容量边界探读"]),
            *_common_tail(True, True),
        ],
        "tables": [
            _table(
                "hours",
                "表 1：小时冻结整点跨界与当前值对照表 (50030200)",
                [
                    _col("stage", "阶段", "110px"),
                    _col("target", "目标整点", "152px", True),
                    _col("seq", "冻结序号", "74px", True, "center"),
                    _col("stamp", "实读时标", "152px", True),
                    _col("fwd", "正向有功 (当前 / 冻结)", "", True),
                    _col("rev", "反向有功 (当前 / 冻结)", "", True),
                ],
                [
                    _row("before", {"stage": "触发前基线", "target": "上 1 次 (最新)"}),
                    _row("h1", {"stage": "第 1 次整点", "target": "下一整点"}),
                    _row("h2", {"stage": "第 2 次整点", "target": "下二整点"}),
                ],
            ),
            _table(
                "cap254",
                "表 2：254 条容量边界探读表 (Selector9 上254次 vs 上255次)",
                [
                    _col("stage", "探读阶段", "105px"),
                    _col("pos", "记录次序 (Selector9)", "135px", True),
                    _col("state", "返回状态", "115px"),
                    _col("seq", "序号", "76px", True, "center"),
                    _col("stamp", "冻结时标", "", True),
                ],
                [
                    _row("before_254", {"stage": "触发前", "pos": "上 254 次 (满容)"}),
                    _row("before_255", {"stage": "触发前", "pos": "上 255 次 (越界)"}),
                    _row("after_254", {"stage": "触发后", "pos": "上 254 次 (满容)"}),
                    _row("after_255", {"stage": "触发后", "pos": "上 255 次 (越界)"}),
                ],
            ),
        ],
    }


def _bp_4_4() -> Dict[str, Any]:
    targets = [
        ("before", "触发前基线", "上 1 次 (最新)"),
        ("普通跨日", "普通跨日", "2027-03-16 00:00:00"),
        ("跨月", "跨月零点", "2027-04-01 00:00:00"),
        ("跨年", "跨年零点", "2028-01-01 00:00:00"),
    ]
    return {
        "kind": "4_4",
        "steps": [
            *_common_head(True, True),
            _step("base", "读取日冻结配置与历史记录", "50040300 · 上1~3次", ["读取日冻结配置与历史记录"]),
            _step("d1", "日冻结跨界 (1/3): 普通跨日", "2027-03-16 00:00:00", ["普通跨日"]),
            _step("d2", "日冻结跨界 (2/3): 跨月", "2027-04-01 00:00:00", ["跨月"]),
            _step("d3", "日冻结跨界 (3/3): 跨年", "2028-01-01 00:00:00", ["跨年"]),
            *_common_tail(True, True),
        ],
        "tables": [
            _table(
                "days",
                "日冻结跨零点核对表 (50040200)",
                [
                    _col("scene", "场景", "92px"),
                    _col("target", "目标零点", "146px", True),
                    _col("seq", "实读序号", "72px", True, "center"),
                    _col("stamp", "实读时标", "146px", True),
                    _col("pos_cmp", "上1次/上2次 序号差", "150px", True),
                    _col("summary", "当前 vs 冻结摘要", ""),
                ],
                [_row(rid, {"scene": scn, "target": tgt}) for rid, scn, tgt in targets],
                detail_panel={"title": "表 2：所选日冻结记录全量电量明细表", "empty_hint": "点击上方任意已采集场景行，查看该日冻结记录的全部关联电量值"},
            ),
        ],
    }


def _bp_4_5() -> Dict[str, Any]:
    rows = [
        _row("zone_base", {"kind": "年时区切换基线", "oad": "50080200"}),
        _row("period_base", {"kind": "日时段切换基线", "oad": "50090200"}),
        _row("zone_r1", {"kind": "第 1 轮年时区切换", "oad": "50080200"}),
        _row("period_r1", {"kind": "第 1 轮日时段切换", "oad": "50090200"}),
    ]
    return {
        "kind": "4_5",
        "steps": [
            *_common_head(True, True),
            _step("base", "读取切换冻结配置与基线记录", "50080300 / 50090300", ["读取切换冻结配置与基线记录"]),
            _step("zone", "年时区切换冻结 (50080200)", "写备用表并跨切套点", ["年时区切换冻结 (50080200)", "激活备用年时区表"]),
            _step("period", "日时段切换冻结 (50090200)", "写备用表并跨切套点", ["日时段切换冻结 (50090200)", "激活备用日时段表"]),
            *_common_tail(True, True),
        ],
        "tables": [
            _table(
                "switches",
                "时区/时段切换冻结与历史队列轮换表 (50080200 / 50090200 · Selector9)",
                [
                    _col("kind", "轮次 / 场景", "124px"),
                    _col("oad", "记录OAD", "84px", True),
                    _col("dar", "切套DAR", "78px", True),
                    _col("p1", "上 1 次 (最新)", "98px", True),
                    _col("p2", "上 2 次 (满容)", "98px", True),
                    _col("p3", "上 3 次 (越界)", "82px", True),
                    _col("summary", "当前 vs 冻结摘要", ""),
                ],
                rows,
                "规范(深度 N=2)：保存最近 2 次，上 3 次(越界) 应返回空（点击行查看各次冻结明细）",
                detail_panel={"title": "表 2：所选切换冻结记录明细表", "empty_hint": "点击上方任意带底纹切换行，并在本栏切换「上1次 / 上2次」查看明细"},
            ),
        ],
    }


def _bp_4_6() -> Dict[str, Any]:
    return {
        "kind": "4_6",
        "steps": [
            *_common_head(True, True),
            _step("setup", "读取结算冻结配置与元数据", "50050300", ["读取结算冻结配置与元数据"]),
            _step("probe", "采集测试前基线与结算日参数探测", "测试日 1/28/29", ["采集测试前基线与结算日参数探测"]),
            _step("h1", "结算日跨界采集 (28日13时)", "2028-02-28 13:00:00", ["28日13时"]),
            _step("h2", "结算日跨界采集 (1日23时)", "2028-03-01 23:00:00", ["1日23时"]),
            _step("poff", "断电补冻准备与人工断电等待", "等待断电上电回车", ["断电补冻准备与人工断电等待"]),
            _step("pon", "上电后采集 12 个结算日补冻记录", "位置 1..13", ["上电后采集 12 个结算日补冻记录"]),
            *_common_tail(True, True),
        ],
        "tables": [
            _table(
                "param_probe",
                "表 1：结算日参数边界探测表 (41160200)",
                [
                    _col("param", "测试参数", "120px"),
                    _col("expect", "规范预期", "135px"),
                    _col("dar", "写应答DAR", "105px", True),
                    _col("rb", "回读值", ""),
                ],
                [
                    _row("d1", {"param": "每月 1日 00时", "expect": "合法 · DAR=0"}),
                    _row("d28", {"param": "每月 28日 00时", "expect": "合法 · DAR=0"}),
                    _row("d29", {"param": "每月 29日 00时", "expect": "非法 · 应拒写"}),
                ],
            ),
            _table(
                "settlements",
                "表 2：结算日跨界实测表 (50050200)",
                [
                    _col("stage", "跨界阶段", "130px"),
                    _col("target", "目标时标", "152px", True),
                    _col("seq", "冻结序号", "74px", True, "center"),
                    _col("stamp", "实读时标", "152px", True),
                    _col("summary", "当前 vs 冻结摘要", ""),
                ],
                [
                    _row("h1", {"stage": "结算跨界 1 (28日13时)", "target": "2028-02-28 13:00:00"}),
                    _row("h2", {"stage": "结算跨界 2 (1日23时)", "target": "2028-03-01 23:00:00"}),
                ],
            ),
            _table(
                "backfill",
                "表 3：断电补冻 12 条结算记录与容量边界表 (Selector9 上1~13次)",
                [
                    _col("pos", "记录次序", "110px", True),
                    _col("seq", "序号", "72px", True, "center"),
                    _col("stamp", "冻结时标", "150px", True),
                    _col("summary", "结算电量摘要", ""),
                    _col("cap", "容量预期", "115px"),
                ],
                [_row(f"p{i}", {"pos": f"上 {i} 次" + (" (最新)" if i == 1 else (" (满容)" if i == 12 else (" (越界)" if i == 13 else ""))), "cap": "应有效 (12次内)" if i <= 12 else "应空 (越界)"}) for i in range(1, 14)],
                detail_panel={"title": "表 4：所选结算日补冻记录全量电量明细", "empty_hint": "点击上方任意有效结算日记录，查看该结算日全部费率电量"},
            ),
        ],
    }


def _bp_4_7() -> Dict[str, Any]:
    return {
        "kind": "4_7",
        "steps": [
            *_common_head(True, False),
            _step("base", "读取阶梯结算配置与基准记录", "50110300 / 50110200", ["读取阶梯结算配置与基准记录"]),
            _step("m1", "阶梯结算采集: 指定日期一次模式", "写 401A0200 并跨界", ["指定日期一次模式"]),
            _step("m2", "阶梯结算采集: 每月固定日期模式", "写 401A0200(99) 并跨界", ["每月固定日期模式"]),
            *_common_tail(False, True),
        ],
        "tables": [
            _table(
                "ladder",
                "表 1：阶梯结算冻结双模式触发核对表 (50110200)",
                [
                    _col("mode", "测试模式", "135px"),
                    _col("dar", "401A写DAR", "88px", True),
                    _col("target", "目标结算时刻", "150px", True),
                    _col("e_before", "结前2032电量", "105px", True, "right"),
                    _col("e_after", "结后2032电量", "105px", True, "right"),
                    _col("latest", "最新冻结(序号/时标)", "165px", True),
                    _col("frz_val", "冻结2032值", "", True, "right"),
                ],
                [
                    _row("base", {"mode": "测试前基线"}),
                    _row("single", {"mode": "指定日期一次模式"}),
                    _row("monthly", {"mode": "每月固定日期模式"}),
                ],
            ),
            _table(
                "cap6",
                "表 2：6 次存储容量边界探读表 (Selector9 上1~7次)",
                [
                    _col("pos", "记录次序", "110px", True),
                    _col("seq", "序号", "72px", True, "center"),
                    _col("stamp", "冻结时标", "150px", True),
                    _col("val", "阶梯用电量 (20320200)", "150px", True, "right"),
                    _col("cap", "容量预期", ""),
                ],
                [_row(f"p{i}", {"pos": f"上 {i} 次" + (" (最新)" if i == 1 else (" (满容)" if i == 6 else (" (越界)" if i == 7 else ""))), "cap": "应有效 (6次内)" if i <= 6 else "应空 (越界)"}) for i in range(1, 8)],
            ),
        ],
    }


def _bp_4_8() -> Dict[str, Any]:
    rows = [
        _row("base", {"round": "测试前基线", "target": "上 1 次 (最新)"}),
        _row("r1", {"round": "第 1 轮跨月", "target": "2028-04-01 00:00:00"}),
        _row("r2", {"round": "第 2 轮跨月", "target": "2028-05-01 00:00:00"}),
    ]
    return {
        "kind": "4_8",
        "steps": [
            *_common_head(True, True),
            _step("base", "读取月冻结配置与历史记录", "50060300 / 50060200", ["读取月冻结配置与历史记录"]),
            _step("r1", "月冻结跨月采集 (1/2)", "2028-04-01 00:00:00", ["月冻结跨月采集 (1/"]),
            _step("r2", "月冻结跨月采集 (2/2)", "2028-05-01 00:00:00", ["月冻结跨月采集 (2/"]),
            *_common_tail(True, True),
        ],
        "tables": [
            _table(
                "months",
                "月冻结跨月末零点核对表 (50060200)",
                [
                    _col("round", "轮次", "92px"),
                    _col("target", "目标月初零点", "146px", True),
                    _col("by_stamp", "按时标实读 (Selector1)", "172px", True),
                    _col("pos1", "上 1 次最新 (Selector9)", "172px", True),
                    _col("summary", "当前 vs 冻结摘要", ""),
                ],
                rows,
                "按时标(Selector1) 与 上1次(Selector9) 分列展示，防止漏冻时被旧记录伪装合格",
                detail_panel={"title": "表 2：所选月冻结记录全量电量明细", "empty_hint": "点击上方任意已采集轮次行，查看该月冻结全部费率电量"},
            ),
        ],
    }


def _bp_5_1() -> Dict[str, Any]:
    return {
        "kind": "5_1",
        "steps": [
            *_common_head(True, False),
            _step("cfg", "读取过流事件配置与当前电流", "30050501/02 + 20010200", ["读取过流事件配置与当前电流"]),
            _step("recs", "读取过流事件历史记录", "30050300 + 30050700 最近10条", ["读取过流事件历史记录"]),
            *_common_tail(False, True),
        ],
        "tables": [
            _table(
                "overview",
                "表 1：过流事件 (3005 · Class 24) 阈值与实时状态表",
                [_col("item", "监测项", "160px"), _col("oad", "OAD", "95px", True), _col("val", "实读值", "150px", True, "right"), _col("extra", "耗时 / 备注", "")],
                [
                    _row("30050501", {"item": "过流电流触发下限", "oad": "30050501"}),
                    _row("30050502", {"item": "过流判定延时", "oad": "30050502"}),
                    _row("20010200", {"item": "当前相电流", "oad": "20010200"}),
                    _row("30050300", {"item": "过流累计总次数", "oad": "30050300"}),
                ],
            ),
            _table(
                "recs",
                "表 2：过流最近 10 次历史记录表 (30050700 · Selector9)",
                [
                    _col("pos", "记录次序", "86px", True),
                    _col("seq", "序号", "68px", True, "center"),
                    _col("start", "发生时刻", "146px", True),
                    _col("end", "结束时刻", "146px", True),
                    _col("e_start", "发生正向总", "110px", True, "right"),
                    _col("e_end", "结束正向总", "", True, "right"),
                ],
                [_row(f"p{i}", {"pos": f"上 {i} 次" + (" (最新)" if i == 1 else (" (满容)" if i == 10 else ""))}) for i in range(1, 11)],
            ),
        ],
    }


def _bp_5_9_10(is_off: bool) -> Dict[str, Any]:
    act_cn = "拉闸" if is_off else "合闸"
    act_oad = "80008100" if is_off else "80008200"
    steps = [*_common_head(True, False)]
    if is_off:
        steps.append(_step("unkeep", "发送解除保电 ACTION", "80018000", ["发送解除保电 ACTION", "读取解除保电时间标签"]))
    steps += [
        _step("before", f"{act_cn}前读取电压与事件", "20000200 + 301F/3020/302B", [f"{act_cn}前读取A相电压", f"{act_cn}前读取"]),
        _step("action", f"发送{act_cn} ACTION", act_oad, [f"发送{act_cn} ACTION", "读取ACTION时间标签"]),
        _step("after", f"{act_cn}后读取电压与事件", "核对电压与事件增量", [f"{act_cn}后读取A相电压", f"{act_cn}后读取"]),
        *_common_tail(False, True),
    ]
    cmd_rows = []
    if is_off:
        cmd_rows.append(_row("unkeep", {"act": "解除保电", "omd": "80018000"}))
    cmd_rows.append(_row("action", {"act": f"远程{act_cn}", "omd": act_oad}))
    ev_rows = [
        _row("301F", {"name": "跳闸事件 (预期+1)" if is_off else "跳闸事件 (应不变)", "oad": "301F0200"}),
        _row("3020", {"name": "合闸事件 (应不变)" if is_off else "合闸事件 (预期+1)", "oad": "30200200"}),
        _row("302B", {"name": "误动作事件 (应不变)", "oad": "302B0200"}),
    ]
    return {
        "kind": "5_9" if is_off else "5_10",
        "steps": steps,
        "tables": [
            _table(
                "cmd",
                f"表 1：{act_cn}控制命令与电压前置核对表 (门限 ≥165V)",
                [
                    _col("act", "控制动作", "96px"),
                    _col("omd", "OMD", "90px", True),
                    _col("timetag", "时间标签", "152px", True),
                    _col("v_before", "动作前A相电压", "115px", True, "right"),
                    _col("dar", "命令应答DAR", "105px", True),
                    _col("v_after", "动作后A相电压", "", True, "right"),
                ],
                cmd_rows,
            ),
            _table(
                "events",
                "表 2：三类关联事件前后增量对照表 (301F / 3020 / 302B)",
                [
                    _col("name", "事件类型", "145px"),
                    _col("oad", "记录OAD", "88px", True),
                    _col("c_before", "动作前次数", "85px", True, "right"),
                    _col("c_after", "动作后次数", "85px", True, "right"),
                    _col("delta", "增量Δ", "68px", True, "right"),
                    _col("seq", "最新序号", "72px", True, "center"),
                    _col("start", "最新发生时刻", "152px", True),
                    _col("energy", "发生时电能", "", True, "right"),
                ],
                ev_rows,
                detail_panel={"title": "表 3：所选事件最近 10 次历史记录明细 (动作前 / 动作后)", "empty_hint": "点击上方任意事件行 (301F / 3020 / 302B)，并在本栏切换「动作前 / 动作后」查看记录"},
            ),
        ],
    }


def _bp_5_11() -> Dict[str, Any]:
    return {
        "kind": "5_11",
        "steps": [
            *_common_head(True, False),
            _step("before", "误动作前读取", "302B 事件快照", ["误动作前读取"]),
            _step("wait", "等待外部负荷开关误动作", "默认等待 30s", ["等待外部负荷开关误动作"]),
            _step("after", "误动作后读取", "核对 302B 增量", ["误动作后读取"]),
            *_common_tail(False, True),
        ],
        "tables": [
            _table(
                "mal",
                "表 1：负荷开关误动作前后统计对照表 (302B)",
                [
                    _col("stage", "阶段", "105px"),
                    _col("cnt", "累计次数", "80px", True, "right"),
                    _col("delta", "增量Δ", "68px", True, "right"),
                    _col("seq", "最新序号", "72px", True, "center"),
                    _col("start", "最新发生时刻", "152px", True),
                    _col("end", "最新结束时刻", "152px", True),
                    _col("relay", "开关状态(F2052201)", "", True),
                ],
                [
                    _row("before", {"stage": "误动作前"}),
                    _row("wait", {"stage": "外部触发等待"}),
                    _row("after", {"stage": "误动作后"}),
                ],
            ),
            _table(
                "recs",
                "表 2：最近 10 次误动作记录表 (302B0200 · Selector9)",
                [
                    _col("pos", "记录次序", "86px", True),
                    _col("seq", "序号", "68px", True, "center"),
                    _col("start", "发生时刻", "146px", True),
                    _col("end", "结束时刻", "146px", True),
                    _col("relay", "开关状态", "92px", True),
                    _col("energy", "关联正向总", "", True, "right"),
                ],
                [_row(f"p{i}", {"pos": f"上 {i} 次" + (" (最新)" if i == 1 else (" (满容)" if i == 10 else ""))}) for i in range(1, 11)],
            ),
        ],
    }


def _bp_5_16() -> Dict[str, Any]:
    return {
        "kind": "5_16",
        "steps": [
            *_common_head(True, False),
            _step("before", "异常电流前读取", "零线/火线电流 + 3040 快照", ["异常电流前读取", "读取零线电流异常证据"]),
            _step("wait", "等待外部零线电流异常", "默认等待 30s", ["等待外部零线电流异常"]),
            _step("after", "异常电流后读取", "核对 3040 事件增量", ["异常电流后读取"]),
            *_common_tail(False, True),
        ],
        "tables": [
            _table(
                "cfg_cur",
                "表 1：零线电流异常阈值与相/零线电流对照表",
                [_col("item", "参数 / 阶段", "155px"), _col("oad", "OAD", "95px", True), _col("val", "实读值", "160px", True, "right"), _col("note", "不平衡率 / 备注", "")],
                [
                    _row("30400601", {"item": "电流触发下限", "oad": "30400601"}),
                    _row("30400602", {"item": "不平衡率限值", "oad": "30400602"}),
                    _row("30400603", {"item": "判定延时", "oad": "30400603"}),
                    _row("before_cur", {"item": "触发前 (火线 / 零线)", "oad": "200102/24"}),
                    _row("after_cur", {"item": "触发后 (火线 / 零线)", "oad": "200102/24"}),
                ],
            ),
            _table(
                "events",
                "表 2：3040 事件前后增量与最新记录表",
                [
                    _col("stage", "阶段", "105px"),
                    _col("cnt", "累计次数", "80px", True, "right"),
                    _col("delta", "增量Δ", "68px", True, "right"),
                    _col("seq", "最新序号", "72px", True, "center"),
                    _col("times", "发生 / 结束时刻", "235px", True),
                    _col("cur", "记录零线电流", "", True, "right"),
                ],
                [
                    _row("before", {"stage": "异常前"}),
                    _row("wait", {"stage": "外部触发等待"}),
                    _row("after", {"stage": "异常后"}),
                ],
            ),
        ],
    }


def _bp_6_1() -> Dict[str, Any]:
    return {
        "kind": "6_1",
        "steps": [
            *_common_head(True, False),
            _step("before", "采集清零前电量/事件/冻结基线", "双芯全量证据", ["采集清零前电量/事件/冻结基线", "采集清零证据"]),
            _step("clear", "发送 698 明文电表清零命令", "43000300", ["发送 698 明文电表清零命令"]),
            _step("after", "采集清零后证据并比对电量差", "重进厂内并复读双芯", ["采集清零后证据并比对电量差"]),
            *_common_tail(False, True),
        ],
        "tables": [
            _table(
                "cmd",
                "表 1：电表清零命令与重进厂内核对表",
                [_col("step", "执行步骤", "140px"), _col("cmd", "命令 / 动作", "125px", True), _col("dar", "应答 / 结果", "145px", True), _col("elapsed", "耗时", "", True, "right")],
                [
                    _row("clear", {"step": "发送 698 清零命令", "cmd": "43000300 ACTION"}),
                    _row("reenter", {"step": "清零后重进厂内", "cmd": "645-1F"}),
                ],
            ),
            _table(
                "energy",
                "表 2：10 类双芯电量清零前后对照表",
                [
                    _col("name", "电类", "110px"),
                    _col("oi", "OI", "60px", True),
                    _col("manage", "管理芯 (清前 → 清后)", "185px", True),
                    _col("meter", "计量芯 (清前 → 清后)", "185px", True),
                    _col("zeroed", "双芯归零核对", ""),
                ],
                [_row(oi, {"name": cn, "oi": oi}) for oi, cn in _BASE_10_OIS],
            ),
            _table(
                "check",
                "表 3：冻结 / 需量 / 事件清零核对表",
                [_col("cat", "核对类别", "150px"), _col("before", "清前状态", "165px"), _col("after", "清后状态", "165px"), _col("expect", "规范预期", "")],
                [
                    _row("freezes", {"cat": "8 类冻结记录", "expect": "全部清空"}),
                    _row("demand", {"cat": "6 类最大需量", "expect": "全部归零"}),
                    _row("events", {"cat": "普通事件记录", "expect": "按分区清空"}),
                    _row("e3013", {"cat": "电表清零永久记录 (3013)", "expect": "保留原有并 +1"}),
                ],
            ),
        ],
    }


def _bp_6_2() -> Dict[str, Any]:
    rows = [
        _row("base", {"scene": "清零前全量基线", "guard": "厂内", "omd": "44类事件"}),
        _row("厂外未认证总清", {"scene": "1. 厂外未认证总清", "guard": "厂外 / 有标签", "omd": "43000500"}),
        _row("厂外未认证分项清零", {"scene": "2. 厂外未认证分项清零", "guard": "厂外 / 有标签", "omd": "30xx0100"}),
        _row("厂内缺少时间标签分项清零", {"scene": "3. 厂内缺时间标签分项", "guard": "厂内 / 无标签", "omd": "30xx0100"}),
        _row("电表清零记录分项清零", {"scene": "4. 保护项 3013 分项清", "guard": "厂内 / 禁清", "omd": "30130100"}),
        _row("事件清零记录分项清零", {"scene": "5. 保护项 3015 分项清", "guard": "厂内 / 禁清", "omd": "30150100"}),
        _row("普通事件分项清零", {"scene": "6. 普通事件分项清零", "guard": "厂内 / 有标签", "omd": "30xx0100"}),
        _row("事件总清", {"scene": "7. 事件总清", "guard": "厂内 / 有标签", "omd": "43000500"}),
    ]
    return {
        "kind": "6_2",
        "steps": [
            *_common_head(True, False),
            _step("base", "读取清零前全量事件快照", "44 类事件次数与记录", ["读取清零前全量事件快照"]),
            _step("exec", "执行事件清零场景", "按 --mode (read/single/total/suite)", ["执行事件清零场景:", "只读采集完成"]),
            *_common_tail(False, True),
        ],
        "tables": [
            _table(
                "stages",
                "事件清零 7 场景权限防护与保护项核对表",
                [
                    _col("scene", "清零场景", "160px"),
                    _col("guard", "门禁 / 标签", "102px"),
                    _col("omd", "目标OMD", "86px", True),
                    _col("dar", "应答DAR", "88px", True),
                    _col("target_chg", "目标次数(前→后)", "112px", True),
                    _col("c3015", "3015 变化", "90px", True),
                    _col("changed", "变更事件数", "82px", True, "right"),
                    _col("ctrl_ok", "电量/冻结未变", ""),
                ],
                rows,
            ),
        ],
    }


def _bp_7_1() -> Dict[str, Any]:
    ctrl_rows = [
        ("F20B0200", "蓝牙模块列表"), ("F20B0400", "蓝牙从机列表"), ("F20B0500", "蓝牙连接信息"),
        ("F20B0600", "蓝牙工作参数"), ("F20B0700", "蓝牙锁具列表"), ("40010200", "电表通信地址"), ("40000200", "控制串口表钟"),
    ]
    ble_rows = [
        ("scan", "BLE 广播扫描"), ("first_connection", "BLE 首次连接与 698"),
        ("reconnection", "BLE 断线重连与 698"), ("idle", "BLE 空闲断开观察"),
        ("disable", "关闭蓝牙验证 (F20B0300)"), ("enable", "开启蓝牙验证 (F20B0300)"),
        ("pulse", "蓝牙检定脉冲 (F20B8000)"),
    ]
    return {
        "kind": "7_1",
        "steps": [
            *_common_head(True, False),
            _step("read_state", "读取蓝牙控制口全量状态", "F20B02/04/05/06/07 + 地址/表钟", ["读取蓝牙状态", "阶段1: 读取控制串口蓝牙对象"]),
            _step("cfg_ble", "配置蓝牙参数并回读核对", "F20B04/06/07", ["配置蓝牙参数", "配置蓝牙"]),
            _step("ble_scan", "BLE 广播扫描与目标匹配", "按表号匹配广播地址", ["蓝牙广播扫描", "阶段2: BLE 扫描与链路通信"]),
            _step("ble_first", "BLE 首次连接与 698 通信", "验证 GATT 与 698 透传", ["BLE 首次连接"]),
            _step("ble_reconn", "BLE 断线重连与 698 通信", "断开重连与读钟", ["BLE 断线重连", "BLE 重连"]),
            _step("ble_idle", "BLE 空闲断开观察", "观察空闲超时机制", ["BLE 空闲"]),
            _step("ble_switch", "蓝牙开关控制验证", "F20B0300 关/开与广播核对", ["蓝牙启停", "蓝牙开关控制", "阶段3: 蓝牙授权开关"]),
            _step("ble_pulse", "蓝牙检定脉冲验证", "F20B8000 启动与退出", ["蓝牙检定脉冲", "阶段4: 蓝牙检定脉冲"]),
            *_common_tail(True, True),
        ],
        "tables": [
            _table(
                "ctrl",
                "表 1：控制串口蓝牙对象原态、配置与恢复对照表 (F20B)",
                [
                    _col("oad", "OAD", "88px", True),
                    _col("name", "对象名称", "112px"),
                    _col("init", "初始读回", ""),
                    _col("cfg", "写配置 DAR / 回读", "150px"),
                    _col("restore", "收尾恢复一致", "115px"),
                ],
                [_row(oad, {"oad": oad, "name": cn}) for oad, cn in ctrl_rows],
            ),
            _table(
                "ble",
                "表 2：BLE 空中链路与控制功能验证表",
                [
                    _col("stage", "验证阶段", "155px"),
                    _col("radio", "广播 / MAC / RSSI", "165px", True),
                    _col("link", "连接 / MTU", "105px", True),
                    _col("pass_rate", "698 抄读通过率", "105px", True, "right"),
                    _col("obs", "关键观测 (表钟/空闲/启停/脉冲)", ""),
                ],
                [_row(rid, {"stage": cn}) for rid, cn in ble_rows],
                detail_panel={"title": "表 3：所选 BLE 阶段 698 抄读明细表", "empty_hint": "点击上方「BLE 首次连接 / 断线重连」行，查看该阶段每轮 698 抄读结果"},
            ),
        ],
    }


def _bp_7_2() -> Dict[str, Any]:
    return {
        "kind": "7_2",
        "steps": [
            *_common_head(False, False),
            _step("poll", "轮询载波端口与 698 通信", "F2090200 / F20902xx / 表钟 / 电量", ["轮询载波端口与 698 通信"]),
            *_common_tail(False, False),
        ],
        "tables": [
            _table(
                "rounds",
                "载波端口与 698 多轮抄读应答表 (F209)",
                [
                    _col("round", "轮次", "62px", True, "center"),
                    _col("ts", "时刻", "78px", True),
                    _col("ports", "端口列表 (F2090200)", ""),
                    _col("cfg", "端口参数 (波特率/校验)", "165px", True),
                    _col("clock", "表钟 (40000200)", "152px", True),
                    _col("energy", "正向有功总 (00100400)", "135px", True, "right"),
                ],
                [_row(f"r{i}", {"round": f"第 {i} 轮"}) for i in range(1, 4)],
            ),
        ],
    }


def _bp_7_3() -> Dict[str, Any]:
    bauds = [
        ("base", "当前基准速率"), ("1200", "1200 bps"), ("2400", "2400 bps"),
        ("4800", "4800 bps"), ("9600", "9600 bps"), ("19200", "19200 bps"),
        ("restore", "恢复原波特率"), ("reverse", "A/B 反接通信"),
    ]
    return {
        "kind": "7_3",
        "steps": [
            *_common_head(True, False),
            _step("base", "读取 RS485 原配置与基准采集", "F2010200 + 基准轮询", ["读取 RS485 原配置与基准采集"]),
            _step("speeds", "五档速率切换采集", "1200 / 2400 / 4800 / 9600 / 19200 bps", ["五档速率切换采集"]),
            _step("restore", "恢复 RS485 原波特率", "恢复表端与电脑端波特率", ["恢复 RS485 原波特率"]),
            _step("wait_rev", "等待人工换线反接", "正接完成，等待回车确认", ["等待人工换线反接"]),
            _step("rev", "反接通信采集", "验证反接链路应答", ["反接通信采集"]),
            *_common_tail(False, True),
        ],
        "tables": [
            _table(
                "bauds",
                "RS485 五档速率、恢复与正反接核对表 (F201)",
                [
                    _col("rate", "测试档位", "105px", True),
                    _col("dar", "写速率DAR", "88px", True),
                    _col("dcb", "回读 COMDCB", "145px", True),
                    _col("pass_rate", "抄读通过", "78px", True, "right"),
                    _col("clock", "最新表钟", "152px", True),
                    _col("cur", "相电流", "96px", True, "right"),
                    _col("energy", "正向有功总", "", True, "right"),
                ],
                [_row(rid, {"rate": lbl}) for rid, lbl in bauds],
            ),
        ],
    }


def _bp_7_4() -> Dict[str, Any]:
    return {
        "kind": "7_4",
        "steps": [
            *_common_head(True, False),
            _step("list", "读取通信地址与模组列表", "管理芯 40010200 + 40310200", ["读取通信地址与模组列表"]),
            _step("poll", "多轮读取模组版本与权限", "逻辑地址 0 / 1 及扩展模组", ["多轮读取模组版本与权限"]),
            _step("report", "监听模组主动上报", "默认观察 30s 并回确认", ["监听模组主动上报"]),
            _step("final", "收尾重读模组列表", "核对最终模组状态", ["收尾重读模组列表"]),
            *_common_tail(False, True),
        ],
        "tables": [
            _table(
                "mods",
                "表 1：多逻辑地址模组与路由核对表 (4031 / 4300 / 4400)",
                [
                    _col("logic", "逻辑地址", "105px", True),
                    _col("list", "模组列表 (403102)", "155px"),
                    _col("ver_list", "版本列表 (403103)", "155px"),
                    _col("self_ver", "自身版本 (430003)", "155px"),
                    _col("perm", "对象权限 (440002)", "115px"),
                    _col("routing", "路由表钟/电量", "165px", True),
                    _col("rounds", "轮次通过", "76px", True, "right"),
                ],
                [
                    _row("logic_0", {"logic": "逻辑 0 (管理芯)"}),
                    _row("logic_1", {"logic": "逻辑 1 (计量芯)"}),
                ],
            ),
            _table(
                "reports",
                "表 2：模组主动上报监听记录表",
                [
                    _col("ts", "时刻", "78px", True),
                    _col("src", "源逻辑地址", "110px", True),
                    _col("piid", "PIID", "62px", True, "center"),
                    _col("ev", "变更事件 (3030)", "150px"),
                    _col("ack", "回执 ACK", "95px", True),
                    _col("reload", "重读模组变化", ""),
                ],
                [_row("watch", {"ts": "-", "src": "监听窗口", "ev": "等待主动上报"})],
            ),
        ],
    }


_BUILDERS = {
    "_read_forward_energy_50.py": _bp_read_energy_50,
    "_test_1_1_energy.py": _bp_1_1,
    "_test_1_2_energy_mirror.py": _bp_1_2,
    "_test_1_3_energy_digits.py": _bp_1_3,
    "_test_2_1_clock_sync.py": _bp_2_1,
    "_test_3_1_rate_slots.py": _bp_3_1,
    "_test_3_2_rate_schedule_blackbox_collect.py": _bp_3_2,
    "_test_4_1_immediate_freeze.py": _bp_4_1,
    "_test_4_2_minute_freeze_blackbox_collect.py": _bp_4_2,
    "_test_4_3_hour_freeze_blackbox_collect.py": _bp_4_3,
    "_test_4_4_day_freeze_blackbox_collect.py": _bp_4_4,
    "_test_4_5_switch_freeze.py": _bp_4_5,
    "_test_4_6_settlement_freeze_blackbox_collect.py": _bp_4_6,
    "_test_4_7_ladder_settlement_blackbox_collect.py": _bp_4_7,
    "_test_4_8_month_freeze.py": _bp_4_8,
    "_test_5_1_overcurrent.py": _bp_5_1,
    "_test_5_9_relay_off.py": lambda: _bp_5_9_10(True),
    "_test_5_10_relay_on.py": lambda: _bp_5_9_10(False),
    "_test_5_11_relay_malfunction.py": _bp_5_11,
    "_test_5_16_neutral_current.py": _bp_5_16,
    "_test_6_1_clear_meter.py": _bp_6_1,
    "_test_6_2_clear_event.py": _bp_6_2,
    "_test_7_1_bluetooth.py": _bp_7_1,
    "_test_7_2_plc.py": _bp_7_2,
    "_test_7_3_rs485.py": _bp_7_3,
    "_test_7_4_modules.py": _bp_7_4,
}


def _extract_ast_steps(path: Optional[Path]) -> List[str]:
    if path is None or not path.is_file():
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8-sig", errors="replace"))
    except Exception:
        return []
    found: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            attr = fn.attr if isinstance(fn, ast.Attribute) else ""
            if attr == "step" and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                title = node.args[0].value.strip()
                if title and title not in found:
                    found.append(title)
    return found[:12]


def build_plan_blueprint(plan_name: str, path: Optional[Path] = None) -> Dict[str, Any]:
    builder = _BUILDERS.get(plan_name)
    if builder is not None:
        return builder()
    extracted = _extract_ast_steps(path)
    steps = [
        _step("init", "启动测试进程", plan_name, ["启动测试进程", "启动黑窗测试"]),
        _step("serial", "建立连接与环境准备", "串口 / 调试探针初始化", ["串口探活与连接", "打开采集串口"]),
    ]
    for i, title in enumerate(extracted, 1):
        steps.append(_step(f"ast_{i}", title, "脚本定义步骤", [title]))
    if not extracted:
        steps.append(_step("exec", "执行测试流程", "运行中实时回传步骤与数据", ["执行测试"]))
    steps.append(_step("done", "执行完成", "汇总结果与退出码", ["执行完成"]))
    return {
        "kind": "generic",
        "steps": steps,
        "tables": [
            _table(
                "generic",
                "实时采集数据表（通用模板）",
                [_col("clock", "时刻", "78px", True), _col("chip", "芯片/端", "72px"), _col("oad", "OAD / 项", "100px", True), _col("label", "含义", "140px"), _col("val", "数值 / 结果", ""), _col("extra", "原始 / 耗时", "145px", True)],
                [],
                "该方案使用通用格式表，运行后实时填入每条业务数据",
            ),
        ],
    }


def _dar_text(dar: Any) -> str:
    names = {4: "对象未定义", 5: "接口类不符", 6: "对象不存在", 3: "拒绝读写", 33: "需安全认证"}
    if dar is None:
        return "不支持/无应答"
    cn = names.get(dar)
    return f"DAR={dar}({cn})" if cn else f"DAR={dar}"


def enrich_table_stats(tbl: Dict[str, Any]) -> Dict[str, Any]:
    rows = tbl.get("rows") or []
    total = len(rows)
    unsupported = sum(1 for r in rows if r.get("status") == "unsupported")
    na = sum(1 for r in rows if r.get("status") == "na")
    applicable = max(0, total - unsupported - na)
    filled = sum(1 for r in rows if r.get("status") in ("ok", "warn", "fail"))
    issues = sum(1 for r in rows if r.get("status") in ("warn", "fail"))
    out = dict(tbl)
    out.update(total_rows=total, applicable_rows=applicable, filled_rows=filled, unsupported_rows=unsupported, na_rows=na, issue_rows=issues)
    return out


def _build_freeze_config_table(code: str, info: Dict[str, Any]) -> Dict[str, Any]:
    entries = info.get("entries") or []
    if not info.get("supported"):
        rows = [_row("unavail", {"idx": "-", "oad": info.get("config_oad") or f"{code}0300", "period": "-", "depth": "-", "note": f"表端不支持 ({_dar_text(info.get('dar'))})"})]
        rows[0]["status"] = "unsupported"
    elif not entries:
        rows = [_row("empty", {"idx": "-", "oad": info.get("config_oad") or f"{code}0300", "period": "-", "depth": "0", "note": "表端已支持但关联对象为空（未配置）"})]
        rows[0]["status"] = "na"
    else:
        rows = []
        for i, e in enumerate(entries, 1):
            r = _row(f"cfg_{i}", {"idx": f"#{i}", "oad": e.get("oad", "-"), "period": str(e.get("period", "-")), "depth": str(e.get("depth", "-")), "note": "实表已配置"})
            r["status"] = "ok"
            rows.append(r)
    return _table(
        f"probed_cfg_{code}",
        f"实表冻结关联配置 ({info.get('config_oad', code + '0300')})",
        [_col("idx", "序号", "56px", True, "center"), _col("oad", "关联 OAD", "110px", True), _col("period", "周期", "75px", True, "right"), _col("depth", "存储深度", "95px", True, "right"), _col("note", "探明状态", "")],
        rows,
        f"实表探明：共 {len(entries)} 项关联对象" + (f" · 最大深度 {info.get('max_depth')}" if info.get("max_depth") else ""),
    )


def apply_capabilities_to_blueprint(blueprint: Dict[str, Any], capabilities: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    bp = deepcopy(blueprint)
    if not capabilities or not isinstance(capabilities, dict):
        bp["tables"] = [enrich_table_stats(t) for t in (bp.get("tables") or [])]
        return bp

    kind = str(bp.get("kind") or "generic")
    tables = bp.get("tables") or []
    freezes_cap = capabilities.get("freezes") or {}
    events_cap = capabilities.get("events") or {}
    rates_cap = capabilities.get("rates") or {}
    ports_cap = capabilities.get("ports") or {}
    ble_cap = capabilities.get("bluetooth") or {}
    mods_cap = capabilities.get("modules") or {}
    dir_ois = set((capabilities.get("object_directory") or {}).get("ois") or [])
    meter_ok = bool(capabilities.get("meter_chip_reachable"))

    def tbl_by_id(tid: str) -> Optional[Dict[str, Any]]:
        return next((t for t in tables if t.get("id") == tid), None)

    if kind == "7_1":
        t_ctrl = tbl_by_id("ctrl")
        if t_ctrl:
            for r in t_ctrl["rows"]:
                info = ble_cap.get(r["id"])
                if info is None:
                    continue
                if not info.get("supported"):
                    r["status"] = "unsupported"
                    r["cells"]["init"] = f"表端不支持 ({_dar_text(info.get('dar'))})"
                elif info.get("summary"):
                    r["cells"]["init"] = f"探明可用 · {info['summary']}"
    elif kind == "1_3":
        t_frz = tbl_by_id("freezes")
        if t_frz:
            for r in t_frz["rows"]:
                info = freezes_cap.get(r["id"])
                if not info:
                    continue
                if not info.get("supported"):
                    r["status"] = "unsupported"
                    r["cells"]["cfg"] = f"不支持 ({_dar_text(info.get('dar'))})"
                elif info.get("count", 0) == 0:
                    r["status"] = "na"
                    r["cells"]["cfg"] = "未配置 (0 项)"
                else:
                    r["cells"]["cfg"] = f"已配 {info['count']} 项 · 深 {info.get('max_depth') or '-'}"
                    entries = info.get("entries") or []
                    if entries:
                        cfg_cols = [
                            _col("idx", "#", "50px", True, "center"),
                            _col("oad", "关联 OAD", "105px", True),
                            _col("period", "周期", "75px", True, "right"),
                            _col("depth", "存储深度", "", True, "right"),
                        ]
                        cfg_rows = [
                            _row(f"c{i}", {"idx": f"#{i}", "oad": str(e.get("oad", "-")), "period": str(e.get("period", "-")), "depth": str(e.get("depth", "-"))})
                            for i, e in enumerate(entries, 1)
                        ]
                        for cr in cfg_rows:
                            cr["status"] = "ok"
                        r["children"] = [{
                            "key": "config",
                            "label": f"关联配置 ({len(entries)}项)",
                            "title": f"冻结关联配置 ({info.get('config_oad', r['id'] + '0300')})",
                            "columns": cfg_cols,
                            "rows": cfg_rows,
                        }]
                        r["detail"] = {
                            "sections": {
                                "config": {
                                    "title": f"冻结关联配置 ({info.get('config_oad', r['id'] + '0300')})",
                                    "kind": "freeze_config",
                                    "columns": cfg_cols,
                                    "rows": [cr["cells"] for cr in cfg_rows],
                                    "raw": entries,
                                }
                            }
                        }
    elif kind in ("4_1", "4_2", "4_3", "4_4", "4_6", "4_7", "4_8"):
        code_map = {"4_1": "5000", "4_2": "5002", "4_3": "5003", "4_4": "5004", "4_6": "5005", "4_7": "5011", "4_8": "5006"}
        code = code_map[kind]
        info = freezes_cap.get(code)
        if info:
            if not info.get("supported"):
                for r in tables[0]["rows"]:
                    r["status"] = "unsupported"
                    r["cells"][tables[0]["columns"][-1]["key"]] = f"表端不支持 {code} ({_dar_text(info.get('dar'))})"
            elif info.get("count", 0) == 0:
                for r in tables[0]["rows"]:
                    r["status"] = "na"
                    r["cells"][tables[0]["columns"][-1]["key"]] = f"{code}0300 未配置任何关联对象"
            else:
                tables[0]["subtitle"] = f"实表探明 {code}0300 已配 {info['count']} 项 · 最大深度 {info.get('max_depth') or '-'}"
            tables.append(_build_freeze_config_table(code, info))
    elif kind == "4_5":
        for code, prefix in (("5008", "zone_"), ("5009", "period_")):
            info = freezes_cap.get(code)
            if not info:
                continue
            for r in tables[0]["rows"]:
                if not r["id"].startswith(prefix):
                    continue
                if not info.get("supported"):
                    r["status"] = "unsupported"
                    r["cells"]["summary"] = f"表端不支持 {code} ({_dar_text(info.get('dar'))})"
                elif info.get("count", 0) == 0:
                    r["status"] = "na"
                    r["cells"]["summary"] = f"{code}0300 未配置关联对象"
            tables.append(_build_freeze_config_table(code, info))
    elif kind == "3_1":
        rc = (rates_cap.get("rate_count") or {}).get("value")
        if isinstance(rc, int) and tables:
            tables[0]["subtitle"] = f"实表当前启用 {rc} 费率（运行 3-1 将临时扩展至 12 费率并自动恢复）"
    elif kind == "3_2":
        parts = [f"{cn}={v}" for k, cn in (("zone_count", "时区"), ("day_table_count", "日表"), ("day_period_count", "时段"), ("rate_count", "费率"), ("holiday_count", "假日")) if (v := (rates_cap.get(k) or {}).get("value")) is not None]
        if parts and tables:
            tables[-1]["subtitle"] = "实表当前费率参数：" + " · ".join(parts)
    elif kind in ("1_2", "2_1") and not meter_ok and tables:
        if kind == "1_2":
            t_frz = tbl_by_id("freeze_chips")
            if t_frz:
                for r in t_frz["rows"]:
                    if r["id"] == "计量芯":
                        r["status"] = "unsupported"
                        r["cells"]["summary"] = "计量芯表钟探明不可达"
        tables[0]["subtitle"] = "探明提示：计量芯 40000200 未应答，计量芯相关项可能不可达"
    elif kind == "5_1":
        ev = events_cap.get("3005")
        if ev and tables:
            if not ev.get("supported"):
                for r in tables[0]["rows"]:
                    if r["id"] != "20010200":
                        r["status"] = "unsupported"
                        r["cells"]["val"] = f"表端不支持 3005 ({_dar_text(ev.get('dar'))})"
            else:
                tables[0]["subtitle"] = f"实表探明 3005 已支持 · 当前累计次数={ev.get('count')}"
    elif kind in ("5_9", "5_10"):
        miss = [f"{oi}({_dar_text((events_cap.get(oi) or {}).get('dar'))})" for oi in ("301F", "3020", "302B") if oi in events_cap and not events_cap[oi].get("supported")]
        if miss and tables:
            tables[0]["subtitle"] = "探明不支持事件：" + "、".join(miss)
    elif kind == "5_11":
        ev = events_cap.get("302B")
        if ev and tables:
            if not ev.get("supported"):
                for r in tables[0]["rows"]:
                    if r["id"] in ("before", "after"):
                        r["status"] = "unsupported"
                        r["cells"]["cnt"] = f"不支持 ({_dar_text(ev.get('dar'))})"
            else:
                tables[0]["subtitle"] = f"实表探明 302B 已支持 · 当前累计次数={ev.get('count')}"
    elif kind == "5_16":
        ev = events_cap.get("3040")
        if ev and tables:
            if not ev.get("supported"):
                for r in tables[1]["rows"]:
                    if r["id"] in ("before", "after"):
                        r["status"] = "unsupported"
                        r["cells"]["cnt"] = f"不支持 ({_dar_text(ev.get('dar'))})"
            else:
                tables[1]["subtitle"] = f"实表探明 3040 已支持 · 当前累计次数={ev.get('count')}"
    elif kind == "7_2":
        p_info = ports_cap.get("plc")
        if p_info and tables:
            if not p_info.get("supported"):
                for r in tables[0]["rows"]:
                    r["status"] = "unsupported"
                    r["cells"]["ports"] = f"表端不支持 F209 ({_dar_text(p_info.get('dar'))})"
            else:
                tables[0]["subtitle"] = f"实表探明 F209 载波口共 {p_info.get('count', 0)} 个"
    elif kind == "7_3":
        p_info = ports_cap.get("rs485")
        if p_info and tables:
            if not p_info.get("supported"):
                for r in tables[0]["rows"]:
                    r["status"] = "unsupported"
                    r["cells"]["dcb"] = f"表端不支持 F201 ({_dar_text(p_info.get('dar'))})"
            else:
                tables[0]["subtitle"] = f"实表探明 F201 RS485 口共 {p_info.get('count', 0)} 个"
    elif kind == "7_4" and mods_cap and tables:
        if mods_cap.get("supported"):
            tables[0]["subtitle"] = f"实表探明 4031 模组 {mods_cap.get('count', 0)} 个 · 逻辑地址 {mods_cap.get('logics') or []}"
            existing = {r["id"] for r in tables[0]["rows"]}
            for item in mods_cap.get("items") or []:
                lg = item.get("logic")
                if lg is None or lg in (0, 1):
                    continue
                rid = f"logic_{lg}"
                if rid not in existing:
                    tables[0]["rows"].append(_row(rid, {"logic": f"逻辑 {lg} ({item.get('description') or '扩展模组'})"}))
                    existing.add(rid)
        else:
            tables[0]["subtitle"] = f"4031 模组列表探明返回 {_dar_text(mods_cap.get('dar'))}"
    elif kind == "1_1" and dir_ois:
        t_base = tbl_by_id("base")
        if t_base:
            for r in t_base["rows"]:
                if r["id"] not in dir_ois:
                    r["status"] = "unsupported"
                    r["cells"]["val"] = "不在 4400 对象目录中"

    bp["tables"] = [enrich_table_stats(t) for t in tables]
    return bp


class SheetTracker:
    def __init__(self, blueprint: Dict[str, Any], capabilities: Optional[Dict[str, Any]] = None):
        bp = apply_capabilities_to_blueprint(blueprint, capabilities)
        self.kind: str = str(bp.get("kind") or "generic")
        self.planned_steps: List[Dict[str, Any]] = list(bp.get("steps") or [])
        self.tables: List[Dict[str, Any]] = list(bp.get("tables") or [])
        self._stage_hint: str = "before"
        self._round_idx: int = 0
        self._read50_count: int = 0
        self._baud_hint: str = "base"
        self._mem: Dict[str, Any] = {}  # 各方案运行时跨事件对拍缓存

    def match_planned_key(self, raw_key: str, title: str) -> Optional[str]:
        for st in self.planned_steps:
            if st["key"] == raw_key:
                return st["key"]
        for st in self.planned_steps:
            for pat in st.get("match") or []:
                if pat and (pat == title or pat in title or title in pat):
                    return st["key"]
        return None

    def _find_table(self, tid: str) -> Optional[Dict[str, Any]]:
        for t in self.tables:
            if t["id"] == tid:
                return t
        return self.tables[0] if self.tables else None

    def _find_row(self, tid: str, row_id: str) -> Optional[Dict[str, Any]]:
        tbl = self._find_table(tid)
        if tbl is None:
            return None
        for r in tbl["rows"]:
            if r["id"] == row_id:
                return r
        return None

    def _merge_detail(self, target: Dict[str, Any], detail: Optional[Dict[str, Any]]) -> None:
        if not detail or not isinstance(detail, dict):
            return
        cur = target.get("detail")
        if not isinstance(cur, dict) or "sections" not in cur:
            cur = {"sections": {}}
        if "sections" in detail and isinstance(detail["sections"], dict):
            cur["sections"].update(detail["sections"])
            target["detail"] = cur
            return
        kind = str(detail.get("kind") or "data")
        sec_key = "config" if kind == "freeze_config" else ("record" if kind == "freeze_record" else f"{kind}:{detail.get('oad') or 'd'}")
        title_map = {"freeze_config": f"关联配置 ({detail.get('oad') or ''})", "freeze_record": f"实测冻结明细 ({detail.get('oad') or ''})"}
        sec = dict(detail)
        sec.setdefault("title", title_map.get(kind, f"详细数据 ({detail.get('oad') or 'DATA'})"))
        cur["sections"][sec_key] = sec
        target["detail"] = cur

    def _upsert_child_table(
        self,
        tid: str,
        row_id: str,
        child_key: str,
        label: str,
        title: str,
        columns: List[Dict[str, Any]],
        rows: List[Dict[str, Any]],
        seq: int,
        subtitle: str = "",
    ) -> Optional[Dict[str, Any]]:
        r = self._find_row(tid, row_id)
        if r is None:
            return None
        children = r.setdefault("children", [])
        norm_rows = []
        for idx, item in enumerate(rows, 1):
            if isinstance(item, dict) and "cells" in item and "id" in item:
                norm_rows.append(item)
            elif isinstance(item, dict):
                nr = _row(f"r{idx}", item)
                nr["status"] = "ok"
                nr["updated_seq"] = seq
                norm_rows.append(nr)
        entry = {
            "key": child_key,
            "label": label,
            "title": title,
            "subtitle": subtitle,
            "columns": columns,
            "rows": norm_rows,
            "updated_seq": seq,
        }
        for i, ch in enumerate(children):
            if ch.get("key") == child_key:
                children[i] = entry
                r["updated_seq"] = seq
                return entry
        children.append(entry)
        r["updated_seq"] = seq
        return entry

    def _promote_detail_to_child(self, tbl: Dict[str, Any], target: Dict[str, Any], detail: Optional[Dict[str, Any]], seq: int, *, child_key: Optional[str] = None, child_label: Optional[str] = None) -> None:
        if not tbl.get("detail_panel") or not isinstance(detail, dict):
            return
        cols = detail.get("columns")
        rows = detail.get("rows")
        if not (isinstance(cols, list) and cols and isinstance(rows, list) and rows):
            return
        kind = str(detail.get("kind") or "table")
        ck = child_key or ("config" if kind == "freeze_config" else ("record" if kind == "freeze_record" else f"{kind}_{detail.get('oad') or 'd'}"))
        lbl = child_label or ("关联配置" if kind == "freeze_config" else ("实测冻结明细" if kind == "freeze_record" else str(detail.get("title") or "明细")))
        self._upsert_child_table(tbl["id"], target["id"], ck, lbl, str(detail.get("title") or tbl["detail_panel"].get("title") or lbl), cols, rows, seq, str(detail.get("summary") or ""))

    def _update_row(
        self,
        tid: str,
        row_id: str,
        updates: Dict[str, Any],
        seq: int,
        status: str = "ok",
        *,
        create_if_missing: bool = False,
        detail: Optional[Dict[str, Any]] = None,
        preserve_status: bool = False,
        subtitle: Optional[str] = None,
        promote_child: bool = True,
        child_key: Optional[str] = None,
        child_label: Optional[str] = None,
    ) -> None:
        tbl = self._find_table(tid)
        if tbl is None:
            return
        if subtitle is not None:
            tbl["subtitle"] = subtitle
        target = None
        for r in tbl["rows"]:
            if r["id"] == row_id:
                target = r
                break
        if target is None:
            if not create_if_missing:
                return
            target = _row(row_id, {})
            tbl["rows"].append(target)
        for k, v in updates.items():
            if v is not None:
                target["cells"][k] = v
        if not preserve_status:
            target["status"] = status
        self._merge_detail(target, detail)
        if promote_child:
            self._promote_detail_to_child(tbl, target, detail, seq, child_key=child_key, child_label=child_label)
        target["updated_seq"] = seq

    def on_sheet_event(self, evt: Dict[str, Any], seq: int) -> None:
        tid = str(evt.get("table") or "")
        rid = str(evt.get("row_id") or "")
        cells = evt.get("cells") if isinstance(evt.get("cells"), dict) else {}
        if not tid or not rid:
            return
        self._update_row(
            tid, rid, cells, seq,
            status=str(evt.get("status") or "ok"),
            create_if_missing=bool(evt.get("create")),
            detail=evt.get("detail") if isinstance(evt.get("detail"), dict) else None,
            preserve_status=bool(evt.get("preserve_status")),
            subtitle=evt.get("subtitle"),
        )

    def on_step(self, title: str, detail: str, status: str, seq: int) -> None:
        st = "fail" if status == "fail" else ("running" if status == "running" else "ok")
        if "后" in title and any(k in title for k in ("拉闸", "合闸", "误动作", "异常电流", "清零")):
            self._stage_hint = "after"
        elif "前" in title and any(k in title for k in ("拉闸", "合闸", "误动作", "异常电流", "清零")):
            self._stage_hint = "before"
        elif "发送" in title and any(k in title for k in ("拉闸", "合闸", "清零")):
            self._stage_hint = "action"

        if self.kind == "1_1":
            if "组合有功" in title:
                self._stage_hint = "0000"
            elif "组合无功1" in title:
                self._stage_hint = "0030"
            elif "组合无功2" in title:
                self._stage_hint = "0040"
        elif self.kind == "1_3" and "冻结精度采集:" in title:
            name = title.split(":", 1)[1].strip()
            for r in self._find_table("freezes")["rows"]:
                if r["cells"].get("name") == name:
                    if st == "running":
                        self._update_row("freezes", r["id"], {"result": detail or "采集中"}, seq, "running")
                    elif not r["cells"].get("result"):
                        self._update_row("freezes", r["id"], {"result": detail or "完成"}, seq, st)
                    break
        elif self.kind == "3_2":
            mapping = {
                "读取初始费率配置与写保护探测": "init_cfg",
                "配置备用套并测试异常输入": "backup_cfg",
                "激活备用年时区表": "zone_switch",
                "激活备用日时段表": "day_switch",
                "采集 8 张日时段表交界计量": "day_tables",
                "采集 8 个年时区边界计量": "zone_bounds",
                "采集公共假日与周休日优先级计量": "special_days",
            }
            for pat, rid in mapping.items():
                if pat in title:
                    self._update_row("phases", rid, {"status": detail or ("完成" if st == "ok" else "进行中")}, seq, st)
        elif self.kind == "4_1":
            m = re.search(r"\((\d+)/4\)", title)
            if m:
                self._round_idx = int(m.group(1))
                self._stage_hint = f"t{self._round_idx}"
            elif "触发前" in title:
                self._stage_hint = "before"
        elif self.kind == "4_2":
            m = re.search(r"(\d+)min", title)
            if m:
                self._stage_hint = m.group(1)
                self._mem["4_2_restoring"] = False
                if st == "running":
                    self._update_row("periods", m.group(1), {"match": detail or "采集中"}, seq, "running")
        elif self.kind == "4_3":
            m = re.search(r"\((\d+)/2\)", title)
            if m:
                self._stage_hint = f"h{m.group(1)}"
                if "20" in detail:
                    self._update_row("hours", self._stage_hint, {"target": detail}, seq, "running")
            elif "容量边界" in title and "后" in title:
                self._stage_hint = "cap_after"
            elif "触发前" in title:
                self._stage_hint = "before"
        elif self.kind == "4_4":
            for scn in ("普通跨日", "跨月", "跨年"):
                if scn in title:
                    self._stage_hint = scn
                    if st == "running":
                        self._update_row("days", scn, {"summary": detail or "跨界中"}, seq, "running")
        elif self.kind == "4_5":
            m = re.search(r"第\s*(\d+)/", f"{title} {detail}")
            if m:
                self._round_idx = int(m.group(1))
            if "年时区切换冻结" in title:
                rid = f"zone_r{max(1, self._round_idx)}"
                self._stage_hint = rid
                self._update_row("switches", rid, {"kind": f"第 {max(1, self._round_idx)} 轮年时区切换", "oad": "50080200"}, seq, st, create_if_missing=True, preserve_status=st != "running")
            elif "日时段切换冻结" in title:
                rid = f"period_r{max(1, self._round_idx)}"
                self._stage_hint = rid
                self._update_row("switches", rid, {"kind": f"第 {max(1, self._round_idx)} 轮日时段切换", "oad": "50090200"}, seq, st, create_if_missing=True, preserve_status=st != "running")
        elif self.kind == "4_6":
            if "参数探测" in title:
                self._stage_hint = "param_probe"
            elif "28日13时" in title:
                self._stage_hint = "h1"
            elif "1日23时" in title:
                self._stage_hint = "h2"
            elif "断电" in title:
                self._stage_hint = "poweroff"
            elif "补冻" in title:
                self._stage_hint = "poweron"
        elif self.kind == "4_7":
            if "指定日期一次" in title:
                self._stage_hint = "single"
                self._mem["4_7_restoring"] = False
                if "目标 " in detail:
                    self._update_row("ladder", "single", {"target": detail.replace("目标 ", "")}, seq, "running")
            elif "每月固定日期" in title:
                self._stage_hint = "monthly"
                self._mem["4_7_restoring"] = False
                if "目标 " in detail:
                    self._update_row("ladder", "monthly", {"target": detail.replace("目标 ", "")}, seq, "running")
            elif "基准" in title:
                self._stage_hint = "base"
        elif self.kind == "4_8":
            m = re.search(r"\((\d+)/", f"{title} {detail}")
            if m:
                idx = int(m.group(1))
                rid = f"r{idx}"
                self._stage_hint = rid
                self._update_row("months", rid, {"round": f"第 {idx} 轮跨月", "target": detail if "20" in detail else None}, seq, st, create_if_missing=True, preserve_status=st != "running")
            elif "基线" in title or "历史记录" in title:
                self._stage_hint = "base"
        elif self.kind == "5_11" and "等待" in title:
            self._update_row("mal", "wait", {"relay": f"等待外部触发 ({detail or '30s'})"}, seq, st)
        elif self.kind == "5_16" and "等待" in title:
            self._update_row("events", "wait", {"times": f"等待外部触发 ({detail or '30s'})"}, seq, st)
        elif self.kind == "6_2" and "执行事件清零场景:" in title:
            scn = title.split(":", 1)[1].strip()
            self._stage_hint = scn
            self._update_row("stages", scn, {"scene": scn, "dar": detail if "DAR" in detail else None}, seq, st, create_if_missing=True)
        elif self.kind == "7_2":
            m = re.search(r"第\s*(\d+)/", f"{title} {detail}")  # 同时搜索 title 与 detail
            if m:
                self._round_idx = int(m.group(1))
                rid = f"r{self._round_idx}"
                self._update_row("rounds", rid, {"round": f"第 {self._round_idx} 轮"}, seq, "running", create_if_missing=True, preserve_status=st != "running")
        elif self.kind == "7_3":
            if "恢复 RS485" in title:  # 先判恢复，避免被 9600bps 正则误抢
                self._baud_hint = "restore"
                self._update_row("bauds", "restore", {"dcb": detail or "恢复中"}, seq, st)
            elif "反接通信" in title:
                self._baud_hint = "reverse"
                self._update_row("bauds", "reverse", {"dcb": "反接采集中"}, seq, st)
            elif "基准" in title:
                self._baud_hint = "base"
            else:
                m = re.search(r"(\d{4,5})bps", f"{detail} {title}")
                if m:
                    self._baud_hint = m.group(1)
                    if st == "running":
                        self._update_row("bauds", self._baud_hint, {"dcb": "切换中"}, seq, "running")
        elif self.kind == "7_4":
            if "主动上报" in title:
                self._update_row("reports", "watch", {"ev": detail or ("监听完成" if st == "ok" else "监听中")}, seq, st)

    def on_data_row(self, row: Any, seq: int) -> None:
        oad = str(getattr(row, "oad", "") or "").upper()
        val = str(getattr(row, "value", "") or "")
        extra = str(getattr(row, "extra", "") or "")
        chip = str(getattr(row, "chip", "") or "")
        label = str(getattr(row, "label", "") or "")
        clock = str(getattr(row, "clock", "") or "")
        style = str(getattr(row, "style", "") or "")
        detail = getattr(row, "detail", None)
        meta = getattr(row, "meta", None) or {}
        st = "fail" if "red" in style else ("warn" if "yellow" in style else "ok")
        oad_base = oad.split("#", 1)[0]
        attr_hex = oad_base[4:6] if len(oad_base) >= 6 else ""
        svc = str(meta.get("service") or "")
        op = str(meta.get("op") or "")

        if self.kind == "generic":
            self._update_row("generic", f"g{seq}_{len(self._find_table('generic')['rows'])}", {"clock": clock, "chip": chip, "oad": oad, "label": label, "val": val, "extra": extra}, seq, st, create_if_missing=True, detail=detail)
            return

        if self.kind == "read_energy_50" and oad.startswith("0010"):
            self._read50_count += 1
            self._update_row("samples", f"r{self._read50_count}", {"idx": f"#{self._read50_count}", "clock": clock, "chip": chip, "oad": oad, "val": val, "extra": extra}, seq, st, create_if_missing=True, detail=detail)
            return

        if self.kind == "1_1":
            self._route_1_1(oad_base, attr_hex, val, extra, style, st, svc, op, meta, detail, seq)
            return
        if self.kind == "1_2":
            self._route_1_2(oad, oad_base, attr_hex, chip, label, val, st, svc, meta, detail, seq)
            return
        if self.kind == "1_3":
            self._route_1_3(oad, oad_base, attr_hex, label, val, extra, st, svc, meta, detail, seq)
            return
        if self.kind == "2_1":
            if svc == "collect_clock_change":
                off = meta.get("offset")
                rid = f"{off:+d}" if isinstance(off, int) else str(off)
                diffs = meta.get("diffs") or []
                if isinstance(off, int) and abs(off) <= 1:
                    beh = "保持稳态 (≤1s)" if diffs and max(abs(x) for x in diffs) <= 1.5 else "异常漂移"
                else:
                    beh = "已跟随收敛 (≤1s)" if meta.get("ok") else "未收敛 (>1s)"
                self._update_row("offsets", rid, {
                    "align": str(meta.get("align_clock") or "-"),
                    "target": str(meta.get("target") or "-"),
                    "dar": f"DAR={meta['dar']}" if meta.get("dar") is not None else "OK",
                    "d0": str(meta.get("first_diff") or "-"),
                    "dn": str(meta.get("last_diff") or "-"),
                    "dmax": str(meta.get("max_abs_diff") or "-"),
                    "behavior": beh,
                }, seq, st, detail=detail)
            return
        if self.kind == "3_1":
            if oad_base in ("400C0204", "400C0203"):
                if op == "write":
                    self._update_row("cfg", oad_base, {"dar": val}, seq, st, detail=detail)
                else:
                    self._update_row("cfg", oad_base, {"rb": val}, seq, st, detail=detail)
            elif oad_base.startswith("4017"):
                self._update_row("cfg", "4017", {"dar": val if op == "write" else None, "rb": val if op != "write" else None}, seq, st, detail=detail)
            elif svc == "activate_day_tables" or oad_base == "40090200":
                self._update_row("cfg", "40090200", {"dar": f"DAR={meta.get('dar')}" if meta.get("dar") is not None else "OK", "rb": val}, seq, st, detail=detail)
            return
        if self.kind == "3_2":
            if oad_base == "40000200":
                tbl = self._find_table("phases")
                if tbl:
                    for r in tbl["rows"]:
                        if r["status"] == "running":
                            self._update_row("phases", r["id"], {"clock": val}, seq, "running")
                            break
            elif oad_base == "40140200" or oad_base.startswith("401602"):
                if op == "write":
                    self._update_row("ro_protect", oad_base, {"dar": val, "unchanged": "待回读"}, seq, "ok" if meta.get("dar") not in (0, None) else "fail", detail=detail)
            return
        if self.kind == "4_1":
            self._route_4_1(oad, oad_base, label, val, st, svc, op, meta, detail, seq)
            return
        if self.kind == "4_2":
            self._route_4_2(oad, oad_base, label, val, st, svc, meta, detail, seq)
            return
        if self.kind == "4_3":
            self._route_4_3(oad, oad_base, label, val, st, svc, meta, detail, seq)
            return
        if self.kind == "4_4":
            self._route_4_4(oad, oad_base, label, val, st, svc, meta, detail, seq)
            return
        if self.kind == "4_5":
            self._route_4_5(oad, oad_base, label, val, st, svc, meta, detail, seq)
            return
        if self.kind == "4_6":
            self._route_4_6(oad, oad_base, label, val, st, svc, op, meta, detail, seq)
            return
        if self.kind == "4_7":
            self._route_4_7(oad, oad_base, label, val, st, svc, op, meta, detail, seq)
            return
        if self.kind == "4_8":
            self._route_4_8(oad, oad_base, label, val, st, svc, meta, detail, seq)
            return
        if self.kind == "5_1":
            self._route_5_1(oad_base, val, extra, st, svc, meta, detail, seq)
            return
        if self.kind in ("5_9", "5_10"):
            self._route_5_9_10(oad_base, val, st, svc, op, meta, detail, seq)
            return
        if self.kind == "5_11":
            self._route_5_11(oad_base, val, st, svc, meta, detail, seq)
            return
        if self.kind == "5_16":
            self._route_5_16(oad_base, val, st, svc, meta, detail, seq)
            return
        if self.kind == "6_1":
            self._route_6_1(oad_base, val, extra, st, svc, op, meta, detail, seq)
            return
        if self.kind == "6_2":
            if svc == "event_snapshot":
                self._mem["6_2_snap_cnt"] = self._mem.get("6_2_snap_cnt", 0) + 1
                self._update_row("stages", "base", {"target_chg": f"已采 {self._mem['6_2_snap_cnt']} 类事件"}, seq, "ok", detail=detail)
            return
        if self.kind == "7_1":
            self._route_7_1(oad_base, chip, label, val, extra, st, svc, meta, detail, seq)
            return
        if self.kind == "7_2":
            rid = f"r{max(1, self._round_idx)}"
            if oad_base == "F2090200":
                self._update_row("rounds", rid, {"ts": clock, "ports": val}, seq, st, create_if_missing=True, detail=detail)
            elif oad_base.startswith("F20902"):
                self._update_row("rounds", rid, {"ts": clock, "cfg": val}, seq, st, create_if_missing=True, detail=detail)
            elif oad_base == "40000200":
                self._update_row("rounds", rid, {"ts": clock, "clock": val}, seq, st, create_if_missing=True, detail=detail)
            elif oad_base.startswith("0010"):
                self._update_row("rounds", rid, {"ts": clock, "energy": val}, seq, st, create_if_missing=True, detail=detail)
            return
        if self.kind == "7_3":
            self._route_7_3(oad_base, val, st, op, meta, detail, seq)
            return
        if self.kind == "7_4":
            self._route_7_4(oad_base, chip, val, st, op, meta, detail, seq)
            return

    def _route_1_1(self, oad: str, attr: str, val: str, extra: str, style: str, st: str, svc: str, op: str, meta: Dict[str, Any], detail: Any, seq: int) -> None:
        oi = oad[:4]
        if svc == "snapshot" and oad in ("41120200", "41130200", "41140200"):
            self._update_row("restore", oad, {"orig": val}, seq, "running", preserve_status=True)
            return
        if svc == "restore_state":
            for it in meta.get("items") or []:
                if isinstance(it, dict) and str(it.get("oad") or "") in ("41120200", "41130200", "41140200"):
                    ro = str(it["oad"])
                    eq = it.get("readback_equal")
                    self._update_row("restore", ro, {"after": str(it.get("readback") or "已回读"), "eq": "一致" if eq is True else "不一致"}, seq, "ok" if eq is True else "fail", detail=detail)
            return
        if oad in ("41120200", "41130200", "41140200"):
            mp = {"41120200": "0000", "41130200": "0030", "41140200": "0040"}
            c_oi = mp[oad]
            if op == "write":
                cnt = self._mem.get(f"1_1_w_{c_oi}", 0) + 1
                self._mem[f"1_1_w_{c_oi}"] = cnt
                rid = f"{c_oi}_m{1 if cnt == 1 else 2}"
                self._mem[f"1_1_cur_{c_oi}"] = rid
                self._update_row("combo", rid, {"dar": val}, seq, "running" if st == "ok" else "fail", detail=detail)
            elif op == "read":
                rid = self._mem.get(f"1_1_cur_{c_oi}", f"{c_oi}_m1")
                self._update_row("combo", rid, {"rb": val}, seq, "running", detail=detail, preserve_status=True)
            return
        if svc == "read_values":
            if attr == "04" and oi in ("0000", "0030", "0040"):
                rid = self._mem.get(f"1_1_cur_{oi}", f"{oi}_m1")
                src_map = self._mem.setdefault("1_1_src", {})
                theory = self._calc_1_1_theory(rid, src_map)
                act_d = _to_dec(meta.get("value"))
                diff_s = f"{(act_d - theory):+.4f}" if (act_d is not None and theory is not None) else "-"
                ok_d = (act_d is not None and theory is not None and abs(act_d - theory) <= Decimal("0.0002")) or theory is None
                src_keys = ("0010", "0020") if oi == "0000" else ("0050", "0060", "0070", "0080")
                src_txt = " · ".join(f"{k}={src_map[k]}" for k in src_keys if k in src_map)
                self._update_row("combo", rid, {
                    "sources": src_txt or "-",
                    "theory": f"{theory:.4f}" if theory is not None else "-",
                    "actual": val,
                    "diff": diff_s,
                }, seq, "ok" if ok_d else "fail", detail=detail)
            elif self._find_row("base", oi) is not None:
                if attr == "04":
                    d_v = _to_dec(meta.get("value"))
                    if d_v is not None:
                        self._mem.setdefault("1_1_src", {})[oi] = d_v
                    self._update_row("base", oi, {"val": val, "raw": extra}, seq, st, detail=detail)
                elif attr == "06":
                    self._update_row("base", oi, {"tail": val}, seq, st, detail=detail, preserve_status=True)

    @staticmethod
    def _calc_1_1_theory(rid: str, src: Dict[str, Decimal]) -> Optional[Decimal]:
        if rid == "0000_m1" and "0010" in src and "0020" in src:
            return src["0010"] + src["0020"]
        if rid == "0000_m2" and "0010" in src and "0020" in src:
            return src["0010"] - src["0020"]
        if rid in ("0030_m1", "0040_m1") and all(k in src for k in ("0050", "0060", "0070", "0080")):
            return src["0050"] + src["0060"] + src["0070"] + src["0080"]
        if rid in ("0030_m2", "0040_m2") and all(k in src for k in ("0050", "0060", "0070", "0080")):
            return src["0050"] - src["0060"] + src["0070"] - src["0080"]
        return None

    def _route_1_2(self, oad: str, oad_base: str, attr: str, chip: str, label: str, val: str, st: str, svc: str, meta: Dict[str, Any], detail: Any, seq: int) -> None:
        oi = oad_base[:4]
        is_meter = "计量" in chip or meta.get("logic") == 1
        if self._find_row("mirror", oi) is not None and svc == "read_values":
            rec = self._mem.setdefault("1_2_en", {}).setdefault(oi, {})
            d_v = _to_dec(meta.get("value"))
            updates: Dict[str, Any] = {}
            if is_meter:
                if attr in ("08", "28"):
                    updates["meter6"] = val
                    rec["meter6"] = d_v
                elif attr == "04":
                    updates["meter4"] = val
                    rec["meter4"] = d_v
            else:
                if attr == "04":
                    updates["manage4"] = val
                    rec["manage4"] = d_v
                elif attr == "06":
                    updates["tail"] = val
                    rec["tail"] = d_v
            if rec.get("manage4") is not None and rec.get("tail") is not None:
                c6 = rec["manage4"] + rec["tail"]
                rec["manage6"] = c6
                updates["manage6"] = f"{c6:.6f}"
            if rec.get("manage4") is not None and rec.get("meter4") is not None:
                updates["diff4"] = f"{(rec['manage4'] - rec['meter4']):+.4f}"
            if rec.get("manage6") is not None and rec.get("meter6") is not None:
                d6 = rec["manage6"] - rec["meter6"]
                updates["diff6"] = f"{d6:+.6f}"
                st = "ok" if abs(d6) <= Decimal("0.000010") else "warn"
            self._update_row("mirror", oi, updates, seq, st, detail=detail)
        elif oad_base == "50020300":
            self._update_row("freeze_chips", "计量芯" if is_meter else "管理芯", {"cfg": val}, seq, "running", detail=detail, preserve_status=True)
        elif oad.startswith("5002") and "#" in oad:
            c_key = "计量芯" if is_meter else "管理芯"
            self._update_row("freeze_chips", c_key, {"seq": oad.split("#", 1)[1], "stamp": label.replace("时标 ", ""), "summary": val}, seq, st, detail=detail)
            vals = meta.get("values") if isinstance(meta.get("values"), dict) else {}
            for k, v in vals.items():
                k_oi = str(k)[:4]
                if self._find_row("freeze_cmp", k_oi) is None:
                    continue
                vv = v.get("value") if isinstance(v, dict) else v
                f_rec = self._mem.setdefault("1_2_frz", {}).setdefault(k_oi, {})
                f_rec[c_key] = _to_dec(vv)
                upd = {"meter" if is_meter else "manage": str(vv)}
                r_st = "running"
                if f_rec.get("管理芯") is not None and f_rec.get("计量芯") is not None:
                    df = f_rec["管理芯"] - f_rec["计量芯"]
                    upd["diff"] = f"{df:+.4f}"
                    r_st = "ok" if abs(df) <= Decimal("0.0002") else "warn"
                self._update_row("freeze_cmp", k_oi, upd, seq, r_st, detail=detail)

    def _route_1_3(self, oad: str, oad_base: str, attr: str, label: str, val: str, extra: str, st: str, svc: str, meta: Dict[str, Any], detail: Any, seq: int) -> None:
        if oad_base in ("41090200", "410A0200"):
            self._mem[oad_base] = val
            p_act = self._mem.get("41090200", "-")
            p_rea = self._mem.get("410A0200", "-")
            tbl = self._find_table("digits")
            if tbl:
                tbl["subtitle"] = f"有功脉冲常数(4109)={p_act} · 无功脉冲常数(410A)={p_rea}"
            return
        if svc == "read_energy_comparison":
            slot = meta.get("slot")
            oi = oad_base[:4]
            if slot in (0, 1, None) and self._find_row("digits", oi) is not None:
                self._update_row("digits", oi, {
                    "e2": str(meta.get("energy_2") if meta.get("energy_2") is not None else "-"),
                    "e4": str(meta.get("energy_4") if meta.get("energy_4") is not None else "-"),
                    "tail": str(meta.get("tail_raw") if meta.get("tail_raw") is not None else "-"),
                    "manage6": str(meta.get("composed_6") if meta.get("composed_6") is not None else "-"),
                    "meter6": str(meta.get("meter_6") if meta.get("meter_6") is not None else "-"),
                    "diff": str(meta.get("difference") if meta.get("difference") is not None else "-"),
                }, seq, st, detail=detail)
            return
        if oad_base.startswith("50") and len(oad_base) >= 6:
            code = oad_base[:4]
            if self._find_row("freezes", code) is not None:
                if attr == "03":
                    self._update_row("freezes", code, {"cfg": val}, seq, st, detail=detail, preserve_status=True)
                elif attr == "02" or "#" in oad:
                    stamp_s = label.replace("时标 ", "") if "时标 " in label else None
                    self._update_row("freezes", code, {"stamp": stamp_s, "result": val}, seq, st, detail=detail)

    def _route_4_1(self, oad: str, oad_base: str, label: str, val: str, st: str, svc: str, op: str, meta: Dict[str, Any], detail: Any, seq: int) -> None:
        rid = self._stage_hint if self._find_row("triggers", self._stage_hint) else "before"
        if op == "action" and oad_base.startswith("5000"):
            self._update_row("triggers", rid, {"dar": val}, seq, "running" if st == "ok" else "fail", detail=detail, promote_child=False)
            return
        if oad.startswith("5000") and "#" in oad:
            pos = meta.get("position")
            if pos is None:
                c_key = f"4_1_p_{rid}"
                pos = self._mem.get(c_key, 0) + 1
                self._mem[c_key] = pos
            if pos in (1, 2, 3, 4):
                is_empty = bool(meta.get("empty"))
                cell_v = "(空)" if is_empty else f"#{meta.get('seq', '-')} {str(meta.get('stamp') or '-')[-8:]}"
                upd = {f"p{pos}": cell_v}
                if pos == 1 and not is_empty:
                    upd["cmp"] = val
                r_st = "ok" if (pos == 4 and is_empty) or (pos < 4 and not is_empty) else ("warn" if pos == 4 and not is_empty else st)
                self._update_row(
                    "triggers", rid, upd, seq, r_st if pos == 4 else "running",
                    detail=detail if pos == 1 else None,
                    preserve_status=pos < 4 and self._find_row("triggers", rid)["status"] == "ok",
                    promote_child=False,
                )
                if pos in (1, 2, 3) and not is_empty and isinstance(detail, dict) and detail.get("rows"):
                    self._upsert_child_table(
                        "triggers", rid, f"p{pos}", f"上 {pos} 次 ({cell_v})",
                        f"瞬时冻结 · 上 {pos} 次记录明细 ({cell_v})",
                        detail["columns"], detail["rows"], seq,
                    )

    def _route_4_2(self, oad: str, oad_base: str, label: str, val: str, st: str, svc: str, meta: Dict[str, Any], detail: Any, seq: int) -> None:
        if not self._find_row("periods", self._stage_hint):
            return
        is_abn = self._stage_hint in ("0", "61")
        if svc in ("write_config", "set_minute_period"):
            if is_abn and self._mem.get("4_2_restoring"):
                return
            dar_v = meta.get("dar")
            if is_abn:
                self._mem["4_2_restoring"] = True
                ok_abn = dar_v not in (0, None)
                self._update_row("periods", self._stage_hint, {"cfg_dar": f"DAR={dar_v}" if dar_v is not None else "OK", "rb_period": str(meta.get("readback_text") or "-"), "match": "已拒写(合规)" if ok_abn else "异常受理!"}, seq, "ok" if ok_abn else "fail", detail=detail, promote_child=False)
            else:
                self._update_row("periods", self._stage_hint, {"cfg_dar": f"DAR={dar_v}" if dar_v is not None else "OK", "rb_period": f"{self._stage_hint}min"}, seq, "running" if st == "ok" else "fail", detail=detail, promote_child=False)
        elif svc == "read_values":
            self._mem.setdefault("4_2_cur", {})[oad_base] = _unwrap_scalar(meta.get("value"))
        elif svc == "read_record_values" and oad.startswith("5002"):
            r_seq = meta.get("seq", "-")
            r_stamp = str(meta.get("stamp") or "-")
            if r_stamp == "-" and meta.get("empty"):
                return
            c_map = self._mem.setdefault("4_2_crossings", {}).setdefault(self._stage_hint, [])  # 按 (seq, stamp) 去重合并 6 批 18 项
            sig = (str(r_seq), r_stamp)
            c_idx = next((i for i, x in enumerate(c_map) if x["sig"] == sig), -1)
            if c_idx < 0:
                if len(c_map) >= 2:  # 超出 2 次跨点时更新最新一次，避免旧的 pos=2 干扰
                    c_idx = len(c_map) - 1
                else:
                    c_idx = len(c_map)
                    c_key = f"c{c_idx + 1}"
                    tpl_rows = [_row(o, {"name": cn, "oad": o}) for o, cn in _ITEMS_18_META]
                    c_entry = {"sig": sig, "key": c_key, "stamp": r_stamp, "seq": r_seq, "rows": tpl_rows}
                    c_map.append(c_entry)
            c_entry = c_map[c_idx]
            c_key = c_entry["key"]
            tag = f"#{c_entry['seq']} {c_entry['stamp'][-8:]}"
            vals = meta.get("values") if isinstance(meta.get("values"), dict) else {}
            cur_cache = self._mem.get("4_2_cur") or {}
            row_by_oad = {r["id"]: r for r in c_entry["rows"]}
            for k, v in vals.items():
                ko = str(k)
                tr = row_by_oad.get(ko)
                if tr is None:
                    continue
                fv_raw = v.get("value") if isinstance(v, dict) else v
                fv = _unwrap_scalar(fv_raw)
                cv = _unwrap_scalar(cur_cache.get(ko))
                df_s = "-"
                ist = "ok"
                fd, cd = _to_dec(fv), _to_dec(cv)
                if fd is not None and cd is not None:
                    df = fd - cd
                    df_s = f"{df:+.4f}"
                    ist = "ok" if abs(df) <= Decimal("0.5" if ko.startswith("2000") else "0.01") else "warn"
                tr["cells"]["cur"] = str(cv) if cv is not None else "-"
                tr["cells"]["frz"] = str(fv) if fv is not None else "-"
                tr["cells"]["diff"] = df_s
                tr["status"] = ist
                tr["updated_seq"] = seq
            self._upsert_child_table(
                "periods", self._stage_hint, c_key, f"跨点 {c_idx + 1} ({tag})",
                f"表 2：{self._stage_hint} 分钟周期 · 跨点 {c_idx + 1} ({c_entry['stamp']}) 18 项对照",
                _ITEMS_18_COLS, c_entry["rows"], seq,
            )
            ok_n = sum(1 for r in c_entry["rows"] if r["status"] == "ok")
            warn_n = sum(1 for r in c_entry["rows"] if r["status"] in ("warn", "fail"))
            upd: Dict[str, Any] = {c_key: tag, "match": f"{ok_n}/18 一致" + (f" · {warn_n} 告警" if warn_n else "")}
            if len(c_map) >= 2:
                dt1, dt2 = _parse_stamp(c_map[0]["stamp"]), _parse_stamp(c_map[1]["stamp"])
                if dt1 and dt2:
                    mins = abs((dt2 - dt1).total_seconds()) / 60.0
                    upd["gap"] = f"{mins:g}min"
                else:
                    upd["gap"] = f"{self._stage_hint}min"
            self._update_row("periods", self._stage_hint, upd, seq, "warn" if warn_n else ("ok" if len(c_map) >= 2 else "running"), detail=detail, promote_child=False)

    def _route_4_3(self, oad: str, oad_base: str, label: str, val: str, st: str, svc: str, meta: Dict[str, Any], detail: Any, seq: int) -> None:
        if svc == "cross_time" and self._stage_hint in ("h1", "h2"):
            self._update_row("hours", self._stage_hint, {"target": str(meta.get("boundary") or "-")}, seq, "running", detail=detail)
        elif svc == "read_values" and oad_base in ("00100401", "00200401"):
            self._mem.setdefault("4_3_cur", {})[oad_base] = val
        elif svc in ("read_record_values", "read_record") and oad.startswith("5003"):
            if self._stage_hint in ("before", "cap_after") and not meta.get("values"):
                prefix = "before" if self._stage_hint == "before" else "after"
                c_key = f"4_3_cap_{prefix}"
                idx = self._mem.get(c_key, 0) + 1
                self._mem[c_key] = idx
                pos_k = "254" if idx == 1 else "255"
                is_empty = bool(meta.get("empty"))
                self._update_row("cap254", f"{prefix}_{pos_k}", {
                    "state": "空记录" if is_empty else (f"DAR={meta['dar']}" if meta.get("dar") not in (0, None) else "有效记录"),
                    "seq": "-" if is_empty else str(meta.get("seq", "-")),
                    "stamp": "-" if is_empty else str(meta.get("stamp", "-")),
                }, seq, "ok", detail=detail)
            elif self._find_row("hours", self._stage_hint):
                cur = self._mem.get("4_3_cur") or {}
                vals = meta.get("values") if isinstance(meta.get("values"), dict) else {}
                f_fwd = (vals.get("00100401") or {}).get("value") if isinstance(vals.get("00100401"), dict) else vals.get("00100401")
                f_rev = (vals.get("00200401") or {}).get("value") if isinstance(vals.get("00200401"), dict) else vals.get("00200401")
                self._update_row("hours", self._stage_hint, {
                    "seq": str(meta.get("seq", "-")),
                    "stamp": str(meta.get("stamp", "-")),
                    "fwd": f"{cur.get('00100401', '-')} / {f_fwd if f_fwd is not None else '-'}",
                    "rev": f"{cur.get('00200401', '-')} / {f_rev if f_rev is not None else '-'}",
                }, seq, st, detail=detail)

    def _route_4_4(self, oad: str, oad_base: str, label: str, val: str, st: str, svc: str, meta: Dict[str, Any], detail: Any, seq: int) -> None:
        rid = self._stage_hint if self._find_row("days", self._stage_hint) else "before"
        if oad.startswith("5004") and "#" in oad:
            q_stamp = meta.get("query_stamp")
            pos = meta.get("position")
            if q_stamp or (rid == "before" and pos == 1):  # 按时标实读为主记录，绝不被 pos2 覆盖
                self._update_row("days", rid, {"seq": str(meta.get("seq", "-")), "stamp": str(meta.get("stamp", "-")), "summary": val}, seq, st, detail=detail)
            elif pos == 1:
                self._mem[f"4_4_p1_{rid}"] = meta.get("seq")
                self._update_row("days", rid, {"pos_cmp": f"上1=#{meta.get('seq', '-')}"}, seq, st, preserve_status=True)
            elif pos == 2:
                p1 = self._mem.get(f"4_4_p1_{rid}")
                p2 = meta.get("seq")
                diff_s = f" (Δ={p1 - p2})" if isinstance(p1, int) and isinstance(p2, int) else ""
                self._update_row("days", rid, {"pos_cmp": f"上1=#{p1} / 上2=#{p2}{diff_s}"}, seq, st, preserve_status=True)

    def _route_4_5(self, oad: str, oad_base: str, label: str, val: str, st: str, svc: str, meta: Dict[str, Any], detail: Any, seq: int) -> None:
        if svc in ("activate_zone_table", "activate_day_tables"):
            rid = self._stage_hint
            if self._find_row("switches", rid):
                self._update_row("switches", rid, {"dar": f"DAR={meta.get('dar')}" if meta.get("dar") is not None else "OK"}, seq, "running", detail=detail)
            return
        if oad.startswith(("5008", "5009")) and "#" in oad:
            is_zone = oad.startswith("5008")
            rid = self._stage_hint if (self._stage_hint.startswith("zone_") if is_zone else self._stage_hint.startswith("period_")) else ("zone_base" if is_zone else "period_base")
            pos = meta.get("position")
            if meta.get("query_stamp"):
                self._update_row("switches", rid, {"summary": val}, seq, st, create_if_missing=True, detail=detail)
            elif pos in (1, 2, 3):
                is_empty = bool(meta.get("empty"))
                cell_v = "(空)" if is_empty else f"#{meta.get('seq', '-')} {str(meta.get('stamp') or '-')[-8:]}"
                upd = {f"p{pos}": cell_v}
                if pos == 1 and not is_empty:
                    upd["summary"] = val
                r_st = "ok" if (pos == 3 and is_empty) or (pos < 3 and not is_empty) else "warn"
                self._update_row("switches", rid, upd, seq, r_st if pos == 3 else "running", create_if_missing=True, detail=detail if pos == 1 else None, preserve_status=pos < 3 and (self._find_row("switches", rid) or {}).get("status") == "ok", promote_child=False)
                if pos in (1, 2) and not is_empty and isinstance(detail, dict) and detail.get("rows"):
                    self._upsert_child_table("switches", rid, f"p{pos}", f"上 {pos} 次 ({cell_v})", f"切换冻结 · 上 {pos} 次明细 ({cell_v})", detail["columns"], detail["rows"], seq)

    def _route_4_6(self, oad: str, oad_base: str, label: str, val: str, st: str, svc: str, op: str, meta: Dict[str, Any], detail: Any, seq: int) -> None:
        if oad_base == "41160200" and self._stage_hint == "param_probe":
            order = ("d1", "d28", "d29")
            if op == "write":
                idx = self._mem.get("4_6_pidx", 0)
                if idx < len(order):
                    prid = order[idx]
                    self._mem["4_6_cur_p"] = prid
                    self._mem["4_6_pidx"] = idx + 1
                    ok_p = (meta.get("dar") not in (0, None)) if prid == "d29" else (meta.get("dar") in (0, None))
                    self._update_row("param_probe", prid, {"dar": val}, seq, "ok" if ok_p else "fail", detail=detail)
            elif op == "read":
                prid = self._mem.get("4_6_cur_p")
                if prid:
                    self._update_row("param_probe", prid, {"rb": val}, seq, st, preserve_status=True, detail=detail)
            return
        if oad.startswith("5005") and "#" in oad:
            pos = meta.get("position")
            if self._stage_hint in ("h1", "h2"):
                if meta.get("query_stamp") or pos == 1:
                    self._update_row("settlements", self._stage_hint, {"seq": str(meta.get("seq", "-")), "stamp": str(meta.get("stamp", "-")), "summary": val}, seq, st, detail=detail)
            elif self._stage_hint == "poweron" and isinstance(pos, int) and 1 <= pos <= 13:
                is_empty = bool(meta.get("empty"))
                ok_p = (not is_empty) if pos <= 12 else is_empty
                self._update_row("backfill", f"p{pos}", {"seq": "-" if is_empty else str(meta.get("seq", "-")), "stamp": "-" if is_empty else str(meta.get("stamp", "-")), "summary": "(空)" if is_empty else val}, seq, "ok" if ok_p else "warn", detail=detail)

    def _route_4_7(self, oad: str, oad_base: str, label: str, val: str, st: str, svc: str, op: str, meta: Dict[str, Any], detail: Any, seq: int) -> None:
        rid = self._stage_hint if self._find_row("ladder", self._stage_hint) else "base"
        if oad_base == "401A0200" and op == "write":
            if not self._mem.get(f"4_7_w_{rid}"):
                self._mem[f"4_7_w_{rid}"] = True
                self._update_row("ladder", rid, {"dar": val}, seq, "running" if st == "ok" else "fail", detail=detail)
            return
        if oad_base == "20320200":
            r = self._find_row("ladder", rid)
            col = "e_after" if (r and r["cells"].get("e_before")) else "e_before"
            self._update_row("ladder", rid, {col: val}, seq, "running", preserve_status=True, detail=detail)
            return
        if oad.startswith("5011") and "#" in oad:
            c_key = f"4_7_p_{rid}"
            pos = self._mem.get(c_key, 0) + 1
            self._mem[c_key] = pos
            is_empty = bool(meta.get("empty"))
            if pos == 1:
                vals = meta.get("values") if isinstance(meta.get("values"), dict) else {}
                v2032 = vals.get("20320200")
                self._update_row("ladder", rid, {
                    "latest": "(空)" if is_empty else f"#{meta.get('seq', '-')} {meta.get('stamp', '-')}",
                    "frz_val": str(v2032) if v2032 is not None else val,
                }, seq, "ok" if not is_empty else "warn", detail=detail)
            if 1 <= pos <= 7:
                ok_p = (not is_empty) if pos <= 6 else is_empty
                self._update_row("cap6", f"p{pos}", {"seq": "-" if is_empty else str(meta.get("seq", "-")), "stamp": "-" if is_empty else str(meta.get("stamp", "-")), "val": "(空)" if is_empty else val}, seq, "ok" if ok_p else "warn", detail=detail)

    def _route_4_8(self, oad: str, oad_base: str, label: str, val: str, st: str, svc: str, meta: Dict[str, Any], detail: Any, seq: int) -> None:
        rid = self._stage_hint if self._find_row("months", self._stage_hint) else "base"
        if oad.startswith("5006") and "#" in oad:
            tag = "(空)" if meta.get("empty") else f"#{meta.get('seq', '-')} {meta.get('stamp', '-')}"
            if meta.get("query_stamp"):
                self._update_row("months", rid, {"by_stamp": tag, "summary": val}, seq, "ok" if not meta.get("empty") else "fail", detail=detail)
            elif meta.get("position") == 1:
                upd = {"pos1": tag}
                if rid == "base":
                    upd["summary"] = val
                self._update_row("months", rid, upd, seq, st, detail=detail, preserve_status=rid != "base" and self._find_row("months", rid)["status"] == "fail")

    def _route_5_1(self, oad: str, val: str, extra: str, st: str, svc: str, meta: Dict[str, Any], detail: Any, seq: int) -> None:
        if oad in ("30050501", "30050502", "20010200", "30050300"):
            self._update_row("overview", oad, {"val": val, "extra": extra}, seq, st, detail=detail)
        elif svc == "read_event_records":
            recs = meta.get("records") or []
            for idx, r in enumerate(recs[:10], 1):
                self._update_row("recs", f"p{idx}", {"seq": r.get("seq"), "start": r.get("start"), "end": r.get("end"), "e_start": r.get("e_start"), "e_end": r.get("e_end")}, seq, "ok")

    def _route_5_9_10(self, oad: str, val: str, st: str, svc: str, op: str, meta: Dict[str, Any], detail: Any, seq: int) -> None:
        if oad == "80018000" and op == "action":
            self._update_row("cmd", "unkeep", {"dar": val}, seq, st, detail=detail)
            return
        if oad in ("80008100", "80008200") and op == "action":
            self._mem["5_9_acted"] = True
            self._update_row("cmd", "action", {"dar": val}, seq, st, detail=detail)
            return
        if oad == "40000200":
            target_r = "unkeep" if (self.kind == "5_9" and not self._mem.get("5_9_v_before")) else "action"
            self._update_row("cmd", target_r, {"timetag": val}, seq, "running", preserve_status=True)
            return
        if oad.startswith("2000"):
            is_after = bool(self._mem.get("5_9_acted"))
            if not is_after:
                self._mem["5_9_v_before"] = val
            col = "v_after" if is_after else "v_before"
            self._update_row("cmd", "action", {col: val}, seq, st, preserve_status=not is_after, detail=detail)
            return
        if svc == "event_snapshot":
            oi = str(meta.get("oi") or oad[:4])
            if self._find_row("events", oi) is None:
                return
            is_after = bool(self._mem.get("5_9_acted"))
            cnt = meta.get("count")
            lat = meta.get("latest") or {}
            if not is_after:
                self._mem[f"5_9_cb_{oi}"] = cnt
                self._update_row("events", oi, {"c_before": str(cnt if cnt is not None else "-"), "seq": lat.get("seq"), "start": lat.get("start"), "energy": lat.get("energy")}, seq, "running", detail=detail, child_key="before", child_label=f"动作前 ({len(meta.get('records') or [])}条)")
            else:
                cb = self._mem.get(f"5_9_cb_{oi}")
                delta = (cnt - cb) if isinstance(cnt, int) and isinstance(cb, int) else None
                want_inc = (oi == "301F" and self.kind == "5_9") or (oi == "3020" and self.kind == "5_10")
                ok_d = (delta == 1) if want_inc else (delta == 0)
                self._update_row("events", oi, {
                    "c_after": str(cnt if cnt is not None else "-"),
                    "delta": f"{delta:+d}" if delta is not None else "-",
                    "seq": lat.get("seq"), "start": lat.get("start"), "energy": lat.get("energy"),
                }, seq, "ok" if (delta is None or ok_d) else "warn", detail=detail, child_key="after", child_label=f"动作后 ({len(meta.get('records') or [])}条)")

    def _route_5_11(self, oad: str, val: str, st: str, svc: str, meta: Dict[str, Any], detail: Any, seq: int) -> None:
        if svc != "event_snapshot":
            return
        seen = self._mem.get("5_11_seen", 0) + 1
        self._mem["5_11_seen"] = seen
        rid = "before" if seen == 1 else "after"
        cnt = meta.get("count")
        lat = meta.get("latest") or {}
        if seen == 1:
            self._mem["5_11_cb"] = cnt
            delta_s = "-"
        else:
            cb = self._mem.get("5_11_cb")
            delta_s = f"{cnt - cb:+d}" if isinstance(cnt, int) and isinstance(cb, int) else "-"
        self._update_row("mal", rid, {"cnt": str(cnt if cnt is not None else "-"), "delta": delta_s, "seq": lat.get("seq"), "start": lat.get("start"), "end": lat.get("end"), "relay": lat.get("relay")}, seq, st, detail=detail)
        for idx, r in enumerate((meta.get("records") or [])[:10], 1):
            self._update_row("recs", f"p{idx}", {"seq": r.get("seq"), "start": r.get("start"), "end": r.get("end"), "relay": r.get("relay"), "energy": r.get("energy")}, seq, "ok")

    def _route_5_16(self, oad: str, val: str, st: str, svc: str, meta: Dict[str, Any], detail: Any, seq: int) -> None:
        if svc == "neutral_evidence":
            fld = str(meta.get("field") or "")
            if fld.startswith("cfg:") and self._find_row("cfg_cur", oad):
                self._update_row("cfg_cur", oad, {"val": val}, seq, st, detail=detail)
            elif fld in ("neutral", "phase"):
                is_after = self._mem.get("5_16_ev_seen", 0) >= 1
                crid = "after_cur" if is_after else "before_cur"
                pair = self._mem.setdefault(f"5_16_{crid}", {})
                pair[fld] = val
                self._update_row("cfg_cur", crid, {"val": f"L={pair.get('phase', '-')} / N={pair.get('neutral', '-')}"}, seq, st, detail=detail)
        elif svc == "event_snapshot":
            seen = self._mem.get("5_16_ev_seen", 0) + 1
            self._mem["5_16_ev_seen"] = seen
            rid = "before" if seen == 1 else "after"
            cnt = meta.get("count")
            lat = meta.get("latest") or {}
            cb = self._mem.get("5_16_cb")
            if seen == 1:
                self._mem["5_16_cb"] = cnt
                delta_s = "-"
            else:
                delta_s = f"{cnt - cb:+d}" if isinstance(cnt, int) and isinstance(cb, int) else "-"
            self._update_row("events", rid, {"cnt": str(cnt if cnt is not None else "-"), "delta": delta_s, "seq": lat.get("seq"), "times": f"{lat.get('start', '-')} / {lat.get('end', '-')}", "cur": lat.get("energy")}, seq, st, detail=detail)

    def _route_6_1(self, oad: str, val: str, extra: str, st: str, svc: str, op: str, meta: Dict[str, Any], detail: Any, seq: int) -> None:
        if oad == "43000300" and op == "action":
            self._mem["6_1_cleared"] = True
            self._update_row("cmd", "clear", {"dar": val, "elapsed": extra}, seq, st, detail=detail)
            return
        if op == "enter_factory" and self._mem.get("6_1_cleared"):
            self._update_row("cmd", "reenter", {"dar": val, "elapsed": extra}, seq, st, detail=detail)
            return
        if svc == "collect_clear_evidence":
            col = "after" if self._mem.get("6_1_cleared") else "before"
            self._update_row("check", "freezes", {col: f"非空 {meta.get('non_empty_frz', '-')}/{meta.get('total_frz', '-')} 类"}, seq, "ok" if col == "after" and meta.get("non_empty_frz") == 0 else ("running" if col == "before" else "warn"), detail=detail)
            self._update_row("check", "events", {col: f"普通事件非0: {meta.get('nonzero_ev', '-')} 项"}, seq, "ok" if col == "after" and meta.get("nonzero_ev") == 0 else ("running" if col == "before" else "warn"))
            c3013 = meta.get("c3013")
            if col == "before":
                self._mem["6_1_3013_b"] = c3013
                self._update_row("check", "e3013", {"before": f"次数={c3013}"}, seq, "running")
            else:
                b = self._mem.get("6_1_3013_b")
                ok3 = isinstance(b, int) and isinstance(c3013, int) and c3013 == b + 1
                self._update_row("check", "e3013", {"after": f"次数={c3013}"}, seq, "ok" if ok3 else "fail")

    def _route_7_1(self, oad: str, chip: str, label: str, val: str, extra: str, st: str, svc: str, meta: Dict[str, Any], detail: Any, seq: int) -> None:
        if svc == "configure_bluetooth":
            if self._find_row("ctrl", oad):
                self._update_row("ctrl", oad, {"cfg": val}, seq, st, detail=detail)
            return
        if svc == "restore_bluetooth":
            if self._find_row("ctrl", oad):
                self._update_row("ctrl", oad, {"restore": val}, seq, st, detail=detail)
            return
        if chip != "BLE" and self._find_row("ctrl", oad):
            self._update_row("ctrl", oad, {"init": val}, seq, st, detail=detail)
            return
        if svc == "ble_scan":
            self._update_row("ble", "scan", {"radio": f"{meta.get('mac', '-')} · RSSI={meta.get('rssi', '-')}dBm", "obs": val}, seq, st, detail=detail)
        elif svc == "ble_phase":
            ph = str(meta.get("phase") or "")
            tot = int(meta.get("total_reads") or 0)
            ok_n = int(meta.get("ok_reads") or 0)
            self._update_row("ble", ph, {
                "link": f"{'已连' if meta.get('connected') else '未连'} · MTU={meta.get('mtu') or '-'}",
                "pass_rate": f"{ok_n}/{tot}" if tot else "-",
                "obs": f"{val} · {extra}",
            }, seq, st, detail=detail)
        elif svc == "ble_switch":
            ph = str(meta.get("phase") or "")
            self._update_row("ble", ph, {"radio": f"广播可见={meta.get('visible')}", "obs": f"{val} ({extra})"}, seq, st, detail=detail)
        elif svc == "ble_pulse":
            self._update_row("ble", "pulse", {"obs": f"{val} · {extra}"}, seq, st, detail=detail)

    def _route_7_3(self, oad: str, val: str, st: str, op: str, meta: Dict[str, Any], detail: Any, seq: int) -> None:
        rid = self._baud_hint if self._find_row("bauds", self._baud_hint) else "base"
        if oad == "F2017F00" or (oad.startswith("F201") and op == "write"):
            self._update_row("bauds", rid, {"dar": val}, seq, "running" if st == "ok" else "fail", detail=detail)
        elif oad.startswith("F20102"):
            self._update_row("bauds", rid, {"dcb": val}, seq, st, detail=detail)
        elif oad == "40000200":
            c = self._mem.setdefault("7_3_cnt", {}).setdefault(rid, [0, 0])
            c[1] += 1
            if st == "ok":
                c[0] += 1
            self._update_row("bauds", rid, {"clock": val, "pass_rate": f"{c[0]}/{c[1]}"}, seq, st, detail=detail)
        elif oad.startswith("2001"):
            self._update_row("bauds", rid, {"cur": val}, seq, st, detail=detail)
        elif oad.startswith("0010"):
            self._update_row("bauds", rid, {"energy": val}, seq, st, detail=detail)

    def _route_7_4(self, oad: str, chip: str, val: str, st: str, op: str, meta: Dict[str, Any], detail: Any, seq: int) -> None:
        lg = meta.get("logic")
        if lg is None:
            lg = 1 if "计量" in chip else 0
        rid = f"logic_{lg}"
        lbl_lg = "逻辑 0 (管理芯)" if lg == 0 else ("逻辑 1 (计量芯)" if lg == 1 else f"逻辑 {lg} (扩展模组)")
        upd: Dict[str, Any] = {"logic": lbl_lg}
        if oad == "40310200":
            upd["list"] = val
        elif oad == "40310300":
            upd["ver_list"] = val
        elif oad == "43000300" and op != "action":
            upd["self_ver"] = val
        elif oad == "44000200":
            upd["perm"] = val
        elif oad in ("40000200", "00100400") and lg == 1:
            r_pair = self._mem.setdefault("7_4_rt", {})
            r_pair["clk" if oad == "40000200" else "en"] = val
            upd["routing"] = f"{r_pair.get('clk', '-')} | {r_pair.get('en', '-')}"
        else:
            return
        c = self._mem.setdefault("7_4_cnt", {}).setdefault(rid, [0, 0])
        c[1] += 1
        if st == "ok":
            c[0] += 1
        upd["rounds"] = f"{c[0]}/{c[1]}"
        self._update_row("mods", rid, upd, seq, st, create_if_missing=True, detail=detail)

    def tables_dict(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for t in self.tables:
            rows_copy = []
            for r in t["rows"]:
                rc = deepcopy(r)
                if rc.get("children"):
                    rc["children"] = [enrich_table_stats(ch) for ch in rc["children"]]
                rows_copy.append(rc)
            entry = {
                "id": t["id"],
                "title": t["title"],
                "subtitle": t.get("subtitle") or "",
                "columns": t["columns"],
                "rows": rows_copy,
            }
            if t.get("detail_panel"):
                entry["detail_panel"] = deepcopy(t["detail_panel"])
            out.append(enrich_table_stats(entry))
        return out
