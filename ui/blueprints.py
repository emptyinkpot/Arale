"""Arale 实验步骤蓝图与预留格式化数据表引擎。"""
from __future__ import annotations

import ast
from copy import deepcopy
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple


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


def _row(row_id: str, cells: Dict[str, Any], detail: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {"id": row_id, "cells": dict(cells), "status": "pending", "updated_seq": 0, "detail": detail}


def _table(tid: str, title: str, columns: List[Dict[str, Any]], rows: List[Dict[str, Any]], subtitle: str = "") -> Dict[str, Any]:
    return {
        "id": tid,
        "title": title,
        "subtitle": subtitle,
        "columns": columns,
        "rows": rows,
    }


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
        steps.append(_step("restore", "恢复电表原态", "恢复表钟与参数并回读", ["恢复电表原态", "恢复费率配置", "恢复 RS485 原波特率"]))
    if include_factory:
        steps.append(_step("exit_factory", "退出厂内模式", "安全退出厂内状态", ["退出厂内模式"]))
    steps.append(_step("done", "执行完成", "汇总结果与日志", ["执行完成"]))
    return steps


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
                [_col("idx", "序号", "64px", True, "center"), _col("clock", "时刻", "84px", True, "left"), _col("oad", "OAD", "100px", True, "left"), _col("val", "正向有功总电能", "", True, "right"), _col("extra", "原始 / 耗时", "150px", True, "left")],
                [_row(f"r{i}", {"idx": f"第 {i} 次", "oad": "00100401"}) for i in range(1, 6)],
                "按顺序填入最近抄读值，超出 5 次自动追加",
            ),
        ],
    }


def _bp_1_1() -> Dict[str, Any]:
    base_items = [
        ("0010", "正向有功"), ("0020", "反向有功"), ("0050", "一象限无功"),
        ("0060", "二象限无功"), ("0070", "三象限无功"), ("0080", "四象限无功"),
        ("0110", "正向基波有功"), ("0120", "反向基波有功"), ("0210", "正向谐波有功"), ("0220", "反向谐波有功"),
    ]
    combo_items = [
        ("0000", "组合有功", "41120200", "0x05 / 0x09"),
        ("0030", "组合无功1", "41130200", "0x55 / 0x99"),
        ("0040", "组合无功2", "41140200", "0x55 / 0x99"),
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
                "组合电量特征字切换对照表",
                [_col("name", "组合电类", "110px"), _col("param", "特征字 OAD", "105px", True), _col("modes", "测试模式", "110px", True), _col("val1", "模式1 组合电量", "", True, "right"), _col("val2", "模式2 组合电量", "", True, "right"), _col("status", "写入/状态", "110px")],
                [_row(oi, {"name": cn, "param": param, "modes": modes}) for oi, cn, param, modes in combo_items],
            ),
            _table(
                "base",
                "10 项基础电量基线表",
                [_col("name", "电类", "120px"), _col("oad", "OAD", "105px", True), _col("val", "基线电量", "", True, "right"), _col("raw", "原始值 / 倍率", "165px", True)],
                [_row(oi, {"name": cn, "oad": f"{oi}0401"}) for oi, cn in base_items],
            ),
        ],
    }


def _bp_1_2() -> Dict[str, Any]:
    ois = [
        ("0000", "组合有功"), ("0010", "正向有功"), ("0020", "反向有功"),
        ("0030", "组合无功1"), ("0040", "组合无功2"), ("0050", "一象限无功"),
        ("0060", "二象限无功"), ("0070", "三象限无功"), ("0080", "四象限无功"),
        ("0110", "正向基波有功"), ("0120", "反向基波有功"), ("0210", "正向谐波有功"), ("0220", "反向谐波有功"),
    ]
    return {
        "kind": "1_2",
        "steps": [
            *_common_head(True, False),
            _step("cur", "读取组合规则与双芯当前电量", "管理芯 + 计量芯", ["读取组合规则与双芯当前电量"]),
            _step("cfg", "读取双芯分钟冻结配置", "50020300", ["读取双芯分钟冻结配置"]),
            _step("snapshot", "保存计量芯表钟", "原态快照", ["保存电表原态"]),
            _step("freeze", "拨钟触发分钟冻结并等待记录", "采集双芯 50020200 全量数据", ["拨钟触发分钟冻结并等待记录"]),
            *_common_tail(True, True),
        ],
        "tables": [
            _table(
                "mirror",
                "双芯当前电量镜像对照表",
                [_col("name", "电类", "115px"), _col("oi", "OI", "70px", True), _col("manage", "管理芯 (4位)", "", True, "right"), _col("meter", "计量芯 (4位)", "", True, "right"), _col("meter6", "计量芯 (6位)", "", True, "right")],
                [_row(oi, {"name": cn, "oi": oi}) for oi, cn in ois],
            ),
            _table(
                "freeze_chips",
                "双芯分钟冻结触发核对表",
                [_col("chip", "芯片", "90px"), _col("seq", "冻结序号", "82px", True, "center"), _col("stamp", "冻结时标", "160px", True), _col("summary", "冻结数据摘要", "")],
                [_row("管理芯", {"chip": "管理芯"}), _row("计量芯", {"chip": "计量芯"})],
            ),
        ],
    }


def _bp_1_3() -> Dict[str, Any]:
    freezes = [
        ("5000", "瞬时"), ("5002", "分钟"), ("5003", "小时"), ("5004", "日"),
        ("5005", "结算日"), ("5006", "月"), ("5008", "约定时区"), ("5009", "约定时段"),
        ("500A", "约定费率"), ("500B", "约定阶梯"), ("5011", "阶梯结算"),
    ]
    ois = [
        ("0010", "正向有功"), ("0020", "反向有功"), ("0050", "一象限无功"), ("0060", "二象限无功"),
        ("0070", "三象限无功"), ("0080", "四象限无功"), ("0110", "正向基波"), ("0120", "反向基波"),
        ("0210", "正向谐波"), ("0220", "反向谐波"),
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
                "双芯 6 位高精度电量对照表",
                [_col("name", "电类", "110px"), _col("oi", "OI", "70px", True), _col("manage", "管理芯组合6位", "", True, "right"), _col("meter", "计量芯6位", "", True, "right"), _col("diff", "双芯差值", "120px", True, "right")],
                [_row(oi, {"name": cn, "oi": oi}) for oi, cn in ois],
            ),
            _table(
                "freezes",
                "11 类管理芯冻结采集进度表",
                [_col("name", "冻结类型", "84px"), _col("oad", "记录 OAD", "92px", True), _col("cfg", "关联配置 (项/深)", "185px"), _col("stamp", "冻结时标", "155px", True), _col("result", "实测冻结数据", "")],
                [_row(code, {"name": cn, "oad": f"{code}0200"}) for code, cn in freezes],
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
                "7 组时间偏移双芯校时同步对照表",
                [_col("offset", "偏移量", "80px", True, "right"), _col("before", "校时前 (管理芯 / 计量芯)", "", True), _col("after", "校时后 (管理芯 / 计量芯)", "", True), _col("status", "状态", "90px")],
                [_row(off, {"offset": f"{off}s"}) for off in offsets],
            ),
        ],
    }


def _bp_3_1() -> Dict[str, Any]:
    slots = [("总槽", "00100401")] + [(f"T{i}", f"001004{i+1:02X}") for i in range(1, 13)]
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
                "slots",
                "12 费率槽电量与增量采集表",
                [_col("slot", "槽位", "68px", True, "center"), _col("oad", "OAD", "100px", True), _col("start", "起始电量 (kWh)", "", True, "right"), _col("end", "结束电量 (kWh)", "", True, "right"), _col("delta", "增量 (kWh)", "115px", True, "right"), _col("clock", "表钟", "160px", True)],
                [_row(oad, {"slot": name, "oad": oad}) for name, oad in slots],
            ),
        ],
    }


def _bp_3_2() -> Dict[str, Any]:
    stages = [
        ("init_cfg", "初始配置与写保护探测", "读取当前/备用表及当前表写入响应"),
        ("backup_cfg", "备用套配置与异常输入", "8张日表 + 8时区 + 4组异常输入"),
        ("zone_switch", "年时区表独立切换", "设置切换时间并跨点生效"),
        ("day_switch", "日时段表独立切换", "设置切换时间并跨点生效"),
        ("day_tables", "8 张日时段表交界计量", "8×14 段分界前后窗口"),
        ("zone_bounds", "8 个年时区边界计量", "1～8 月时区切换边界"),
        ("special_days", "公共假日与周休日优先级", "单启用 / 重合 / 停用全场景"),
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
                "phases",
                "3-2 两套费率与特殊日场景进度表",
                [_col("phase", "测试阶段", "185px"), _col("desc", "测试内容", ""), _col("clock", "最新表钟", "160px", True), _col("status", "阶段状态", "130px")],
                [_row(rid, {"phase": name, "desc": desc}) for rid, name, desc in stages],
            ),
        ],
    }


def _bp_4_1() -> Dict[str, Any]:
    rows = [_row("before", {"stage": "触发前基线", "pos": "pos 1..4"})] + [
        _row(f"t{i}", {"stage": f"第 {i} 次瞬时触发", "pos": "50000100"}) for i in range(1, 5)
    ]
    return {
        "kind": "4_1",
        "steps": [
            *_common_head(True, False),
            _step("cfg", "读取瞬时冻结关联配置", "50000300", ["读取瞬时冻结关联配置"]),
            _step("before", "读取触发前表钟与历史瞬时冻结", "位置 1..4", ["读取触发前表钟与历史瞬时冻结"]),
            _step("t1", "执行瞬时冻结触发 (1/4)", "50000100", ["执行瞬时冻结触发 (1/4)"]),
            _step("t2", "执行瞬时冻结触发 (2/4)", "间隔 ≥60s", ["执行瞬时冻结触发 (2/4)", "等待第 2/4 次触发间隔"]),
            _step("t3", "执行瞬时冻结触发 (3/4)", "间隔 ≥60s", ["执行瞬时冻结触发 (3/4)", "等待第 3/4 次触发间隔"]),
            _step("t4", "执行瞬时冻结触发 (4/4)", "验证最近 3 条轮换", ["执行瞬时冻结触发 (4/4)", "等待第 4/4 次触发间隔"]),
            *_common_tail(False, True),
        ],
        "tables": [
            _table(
                "triggers",
                "瞬时冻结 4 次触发记录表 (50000200)",
                [_col("stage", "阶段", "130px"), _col("pos", "对象 / 位置", "95px", True), _col("dar", "触发应答", "95px", True), _col("seq", "最新序号", "78px", True, "center"), _col("stamp", "冻结时标", "158px", True), _col("summary", "冻结数据摘要", "")],
                rows,
            ),
        ],
    }


def _bp_4_2() -> Dict[str, Any]:
    periods = [("1", "1 分钟周期 (2次跨点)"), ("60", "60 分钟周期 (2次跨点)"), ("15", "15 分钟周期 (2次跨点)"), ("0", "异常边界 0 分钟"), ("61", "异常边界 61 分钟")]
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
                "分钟冻结多周期与异常边界采集表 (50020200)",
                [_col("period", "周期项", "165px"), _col("cfg", "配置应答", "110px", True), _col("stamp", "最新跨点时标", "160px", True), _col("detail", "冻结结果 / 说明", "", True)],
                [_row(p, {"period": lbl}) for p, lbl in periods],
            ),
        ],
    }


def _bp_4_3() -> Dict[str, Any]:
    rows = [
        _row("before", {"stage": "触发前基线", "target": "位置 1..3 + 254/255"}),
        _row("h1", {"stage": "第 1 次整点冻结", "target": "下一整点"}),
        _row("h2", {"stage": "第 2 次整点冻结", "target": "下二整点"}),
        _row("cap", {"stage": "触发后容量边界探读", "target": "位置 254 / 255"}),
    ]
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
                "小时冻结跨整点采集表 (50030200)",
                [_col("stage", "采集阶段", "150px"), _col("target", "目标边界", "155px", True), _col("clock", "实际表钟", "160px", True), _col("detail", "冻结值 / 摘要", "", True)],
                rows,
            ),
        ],
    }


def _bp_4_4() -> Dict[str, Any]:
    targets = [
        ("before", "触发前基线", "位置 1..3"),
        ("普通跨日", "普通跨日", "2027-03-16 00:00:00"),
        ("跨月", "跨月零点", "2027-04-01 00:00:00"),
        ("跨年", "跨年零点", "2028-01-01 00:00:00"),
    ]
    return {
        "kind": "4_4",
        "steps": [
            *_common_head(True, True),
            _step("base", "读取日冻结配置与历史记录", "50040300 · 位置 1..3", ["读取日冻结配置与历史记录"]),
            _step("d1", "日冻结跨界 (1/3): 普通跨日", "2027-03-16 00:00:00", ["普通跨日"]),
            _step("d2", "日冻结跨界 (2/3): 跨月", "2027-04-01 00:00:00", ["跨月"]),
            _step("d3", "日冻结跨界 (3/3): 跨年", "2028-01-01 00:00:00", ["跨年"]),
            *_common_tail(True, True),
        ],
        "tables": [
            _table(
                "days",
                "日冻结跨零点采集表 (50040200)",
                [_col("scene", "场景", "110px"), _col("target", "目标时标", "158px", True), _col("seq", "冻结序号", "78px", True, "center"), _col("stamp", "实读时标", "158px", True), _col("summary", "冻结数据摘要", "")],
                [_row(rid, {"scene": scn, "target": tgt}) for rid, scn, tgt in targets],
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
                "时区/时段切换冻结记录表 (50080200 / 50090200)",
                [_col("kind", "冻结场景", "150px"), _col("oad", "记录 OAD", "100px", True), _col("seq", "冻结序号", "78px", True, "center"), _col("stamp", "冻结时标", "158px", True), _col("summary", "冻结数据摘要", "")],
                rows,
            ),
        ],
    }


def _bp_4_6() -> Dict[str, Any]:
    rows = [
        _row("param_probe", {"stage": "结算日参数边界探测", "target": "1日 / 28日 / 29日"}),
        _row("h1", {"stage": "结算跨界 1", "target": "2028-02-28 13:00:00"}),
        _row("h2", {"stage": "结算跨界 2", "target": "2028-03-01 23:00:00"}),
        _row("poweroff", {"stage": "断电前基线与等待", "target": "2031-01-01 ~ 2032-01-01"}),
        _row("poweron", {"stage": "上电后 12 次补冻采集", "target": "最新 13 条记录"}),
    ]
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
                "settlements",
                "结算日冻结与断电补冻采集表 (50050200)",
                [_col("stage", "测试阶段", "165px"), _col("target", "目标配置 / 时标", "175px", True), _col("seq", "最新序号", "78px", True, "center"), _col("stamp", "实读时标", "158px", True), _col("summary", "冻结结果摘要", "")],
                rows,
            ),
        ],
    }


def _bp_4_7() -> Dict[str, Any]:
    rows = [
        _row("base", {"mode": "测试前基线", "oad": "50110200"}),
        _row("single", {"mode": "指定日期一次模式", "oad": "401A0200 -> 50110200"}),
        _row("monthly", {"mode": "每月固定日期模式", "oad": "401A0200(99) -> 50110200"}),
    ]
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
                "阶梯结算冻结双模式采集表 (50110200)",
                [_col("mode", "测试模式", "155px"), _col("oad", "相关对象", "165px", True), _col("target", "目标结算时刻", "160px", True), _col("detail", "参数/冻结结果", "", True)],
                rows,
            ),
        ],
    }


def _bp_4_8() -> Dict[str, Any]:
    rows = [
        _row("base", {"round": "测试前基线", "target": "位置 1..3"}),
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
                "月冻结跨月末采集表 (50060200)",
                [_col("round", "轮次", "110px"), _col("target", "目标月末零点", "158px", True), _col("seq", "冻结序号", "78px", True, "center"), _col("stamp", "实读时标", "158px", True), _col("summary", "冻结数据摘要", "")],
                rows,
            ),
        ],
    }


def _bp_5_1() -> Dict[str, Any]:
    return {
        "kind": "5_1",
        "steps": [
            *_common_head(True, False),
            _step("cfg", "读取过流事件配置与当前电流", "3005 配置 + 20010200", ["读取过流事件配置与当前电流"]),
            _step("recs", "读取过流事件历史记录", "最近 10 条", ["读取过流事件历史记录"]),
            *_common_tail(False, True),
        ],
        "tables": [
            _table(
                "overview",
                "过流事件 (3005) 监测与历史概要表",
                [_col("item", "采集项", "150px"), _col("oad", "OAD", "105px", True), _col("val", "采集结果", "", True), _col("extra", "耗时 / 备注", "140px", True)],
                [
                    _row("cfg", {"item": "过流阈值与延时配置", "oad": "30050600"}),
                    _row("cur", {"item": "当前相电流", "oad": "20010200"}),
                    _row("cnt", {"item": "过流事件累计次数", "oad": "30050400"}),
                    _row("recs", {"item": "过流历史记录 (最近10条)", "oad": "30050200"}),
                ],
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
    return {
        "kind": "5_9" if is_off else "5_10",
        "steps": steps,
        "tables": [
            _table(
                "relay",
                f"{act_cn}前后状态与事件对照表 ({act_oad})",
                [_col("stage", "阶段", "120px"), _col("volt", "A相电压", "110px", True, "right"), _col("e_off", "跳闸(301F)", "120px", True), _col("e_on", "合闸(3020)", "120px", True), _col("e_mal", "误动(302B)", "120px", True), _col("dar", "命令应答", "")],
                [
                    _row("before", {"stage": f"{act_cn}前"}),
                    _row("action", {"stage": f"发送{act_cn}命令"}),
                    _row("after", {"stage": f"{act_cn}后"}),
                ],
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
                "负荷开关误动作事件对照表 (302B)",
                [_col("stage", "阶段", "130px"), _col("oad", "事件对象", "100px", True), _col("val", "次数与记录数", "", True), _col("extra", "耗时 / 等待", "130px", True)],
                [
                    _row("before", {"stage": "误动作前", "oad": "302B0200"}),
                    _row("wait", {"stage": "外部触发等待", "oad": "-"}),
                    _row("after", {"stage": "误动作后", "oad": "302B0200"}),
                ],
            ),
        ],
    }


def _bp_5_16() -> Dict[str, Any]:
    return {
        "kind": "5_16",
        "steps": [
            *_common_head(True, False),
            _step("before", "异常电流前读取", "零线电流 + 3040 快照", ["异常电流前读取", "读取零线电流异常证据"]),
            _step("wait", "等待外部零线电流异常", "默认等待 30s", ["等待外部零线电流异常"]),
            _step("after", "异常电流后读取", "核对 3040 事件增量", ["异常电流后读取"]),
            *_common_tail(False, True),
        ],
        "tables": [
            _table(
                "neutral",
                "零线电流异常前后对照表 (2001 / 3040)",
                [_col("stage", "阶段", "130px"), _col("cur", "零线电流监测", "160px", True), _col("ev", "3040 异常事件", "", True), _col("extra", "耗时 / 等待", "130px", True)],
                [
                    _row("before", {"stage": "异常电流前"}),
                    _row("wait", {"stage": "外部触发等待"}),
                    _row("after", {"stage": "异常电流后"}),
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
                "clear",
                "电表清零前后证据对照表 (43000300)",
                [_col("stage", "阶段", "130px"), _col("energy", "电量项", "130px", True), _col("events", "事件项", "130px", True), _col("freezes", "冻结项", "130px", True), _col("result", "命令应答 / 备注", "", True)],
                [
                    _row("before", {"stage": "清零前基线"}),
                    _row("cmd", {"stage": "698 清零命令"}),
                    _row("after", {"stage": "清零后复读"}),
                ],
            ),
        ],
    }


def _bp_6_2() -> Dict[str, Any]:
    return {
        "kind": "6_2",
        "steps": [
            *_common_head(True, False),
            _step("base", "读取清零前全量事件快照", "全量事件次数与记录", ["读取清零前全量事件快照"]),
            _step("exec", "执行事件清零场景", "按 --mode (read/single/total/suite)", ["执行事件清零场景:", "只读采集完成"]),
            *_common_tail(False, True),
        ],
        "tables": [
            _table(
                "stages",
                "事件清零各场景应答表",
                [_col("scene", "清零场景", "185px"), _col("target", "目标事件", "110px", True), _col("dar", "清零应答", "110px", True), _col("detail", "前后变化 / 备注", "", True)],
                [
                    _row("base", {"scene": "清零前基线快照", "target": "全量事件"}),
                    _row("s1", {"scene": "普通事件分项清零", "target": "0x05(默认)"}),
                    _row("s2", {"scene": "事件总清", "target": "43000500"}),
                ],
            ),
        ],
    }


def _bp_7_1() -> Dict[str, Any]:
    ctrl_rows = [
        ("F20B0200", "蓝牙模块列表"), ("F20B0400", "蓝牙从机列表"), ("F20B0500", "蓝牙连接信息"),
        ("F20B0600", "蓝牙工作参数"), ("F20B0700", "蓝牙锁具列表"), ("40010200", "电表通信地址"), ("40000200", "控制串口表钟"),
    ]
    ble_rows = [
        ("scan", "BLE 广播扫描"), ("first_connection", "BLE 首次通信"),
        ("reconnection", "BLE 重连通信"), ("idle", "BLE 空闲断开观察"),
        ("disable", "关闭蓝牙验证 (F20B0300)"), ("enable", "开启蓝牙验证 (F20B0300)"),
        ("pulse", "蓝牙检定脉冲 (F20B8000)"),
    ]
    return {
        "kind": "7_1",
        "steps": [
            *_common_head(True, False),
            _step("read_state", "读取蓝牙控制口全量状态", "F20B02/04/05/06/07 + 地址/表钟", ["读取蓝牙状态", "阶段1: 读取控制串口蓝牙对象"]),
            _step("ble_scan", "BLE 广播扫描与目标匹配", "按表号匹配广播地址", ["蓝牙广播扫描", "阶段2: BLE 扫描与链路通信"]),
            _step("ble_first", "BLE 首次连接与 698 通信", "验证 GATT 与 698 透传", ["BLE 首次连接"]),
            _step("ble_reconn", "BLE 重连通信验证", "断开重连与读钟", ["BLE 重连"]),
            _step("ble_idle", "BLE 空闲断开观察", "观察空闲超时机制", ["BLE 空闲"]),
            _step("ble_switch", "蓝牙开关控制验证", "F20B0300 关/开与广播核对", ["蓝牙开关控制", "阶段3: 蓝牙授权开关"]),
            _step("ble_pulse", "蓝牙检定脉冲验证", "F20B8000 启动与退出", ["蓝牙检定脉冲", "阶段4: 蓝牙检定脉冲"]),
            *_common_tail(False, True),
        ],
        "tables": [
            _table(
                "ctrl",
                "表 1：控制串口蓝牙对象状态 (F20B)",
                [_col("oad", "OAD", "100px", True), _col("name", "对象名称", "130px"), _col("val", "读回值 / DAR 状态", ""), _col("extra", "耗时", "80px", True, "right")],
                [_row(oad, {"oad": oad, "name": cn}) for oad, cn in ctrl_rows],
            ),
            _table(
                "ble",
                "表 2：BLE 空中链路与控制功能验证",
                [_col("stage", "验证阶段", "175px"), _col("val", "观测结果", "", True), _col("extra", "MTU / 详情", "155px", True)],
                [_row(rid, {"stage": cn}) for rid, cn in ble_rows],
            ),
        ],
    }


def _bp_7_2() -> Dict[str, Any]:
    return {
        "kind": "7_2",
        "steps": [
            *_common_head(False, False),
            _step("poll", "轮询载波端口与 698 通信", "F2090200 / F2090201 / 表钟 / 电量", ["轮询载波端口与 698 通信"]),
            *_common_tail(False, False),
        ],
        "tables": [
            _table(
                "rounds",
                "载波端口与 698 轮询应答表 (F209)",
                [_col("round", "轮次", "72px", True, "center"), _col("ports", "端口列表 (F2090200)", ""), _col("cfg", "端口配置 (F2090201)", ""), _col("clock", "表钟 (40000200)", "155px", True), _col("energy", "正向有功 (00100400)", "130px", True, "right")],
                [_row(f"r{i}", {"round": f"第 {i} 轮"}) for i in range(1, 4)],
            ),
        ],
    }


def _bp_7_3() -> Dict[str, Any]:
    bauds = [("base", "当前基准速率"), ("1200", "1200 bps"), ("2400", "2400 bps"), ("4800", "4800 bps"), ("9600", "9600 bps"), ("19200", "19200 bps"), ("reverse", "反接通信采集")]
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
                "RS485 五档速率与正反接采集表 (F201)",
                [_col("rate", "测试档位", "125px", True), _col("cfg", "配置应答", "105px", True), _col("clock", "表钟读回", "160px", True), _col("detail", "电流 / 电量摘要", "", True)],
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
                "模组逻辑地址清单与权限采集表 (4031 / 4300 / 4400)",
                [_col("logic", "逻辑地址", "110px", True), _col("list", "模组列表 (40310200)", "", True), _col("ver", "版本信息 (403103/430003)", "", True), _col("perm", "对象权限 (44000200)", "155px", True)],
                [
                    _row("logic_0", {"logic": "逻辑 0 (管理芯)"}),
                    _row("logic_1", {"logic": "逻辑 1 (计量芯)"}),
                    _row("reports", {"logic": "主动上报观察"}),
                ],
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
    """根据方案文件名生成预定义步骤蓝图与格式化预留表；未注册方案走自动兜底。"""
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
                [_col("clock", "时刻", "80px", True), _col("chip", "芯片/端", "72px"), _col("oad", "OAD / 项", "105px", True), _col("label", "含义", "140px"), _col("val", "数值 / 结果", "", True), _col("extra", "原始 / 耗时", "150px", True)],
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
    out.update(
        total_rows=total,
        applicable_rows=applicable,
        filled_rows=filled,
        unsupported_rows=unsupported,
        na_rows=na,
        issue_rows=issues,
    )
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
            r = _row(f"cfg_{i}", {
                "idx": f"#{i}",
                "oad": e.get("oad", "-"),
                "period": str(e.get("period", "-")),
                "depth": str(e.get("depth", "-")),
                "note": "实表已配置",
            })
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
    """将实时探明的表能力画像叠加到蓝图预留表，标注不支持与未配置项。"""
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
                oad = r["id"]
                info = ble_cap.get(oad)
                if info is None:
                    continue
                if not info.get("supported"):
                    r["status"] = "unsupported"
                    r["cells"]["val"] = f"表端不支持 ({_dar_text(info.get('dar'))})"
                    r["cells"]["extra"] = "探明跳过"
                elif info.get("summary"):
                    r["cells"]["extra"] = f"探明可用 · {info['summary']}"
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
                        r["detail"] = {
                            "sections": {
                                "config": {
                                    "title": f"冻结关联配置 ({info.get('config_oad', r['id'] + '0300')})",
                                    "kind": "freeze_config",
                                    "columns": [
                                        {"key": "idx", "label": "#", "align": "center", "mono": True},
                                        {"key": "oad", "label": "关联 OAD", "align": "left", "mono": True},
                                        {"key": "period", "label": "周期", "align": "right", "mono": True},
                                        {"key": "depth", "label": "深度", "align": "right", "mono": True},
                                    ],
                                    "rows": [
                                        {"idx": f"#{i}", "oad": str(e.get("oad", "-")), "period": str(e.get("period", "-")), "depth": str(e.get("depth", "-"))}
                                        for i, e in enumerate(entries, 1)
                                    ],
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
                    last_k = tables[0]["columns"][-1]["key"]
                    r["cells"][last_k] = f"表端不支持 {code} ({_dar_text(info.get('dar'))})"
            elif info.get("count", 0) == 0:
                for r in tables[0]["rows"]:
                    r["status"] = "na"
                    last_k = tables[0]["columns"][-1]["key"]
                    r["cells"][last_k] = f"{code}0300 未配置任何关联对象"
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
        parts = []
        for k, cn in (("zone_count", "时区"), ("day_table_count", "日表"), ("day_period_count", "时段"), ("rate_count", "费率"), ("holiday_count", "假日")):
            v = (rates_cap.get(k) or {}).get("value")
            if v is not None:
                parts.append(f"{cn}={v}")
        if parts and tables:
            tables[0]["subtitle"] = "实表当前费率参数：" + " · ".join(parts)
    elif kind in ("1_2", "2_1"):
        if not meter_ok and tables:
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
                    if r["id"] != "cur":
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
                        r["cells"]["val"] = f"表端不支持 302B ({_dar_text(ev.get('dar'))})"
            else:
                tables[0]["subtitle"] = f"实表探明 302B 已支持 · 当前累计次数={ev.get('count')}"
    elif kind == "5_16":
        ev = events_cap.get("3040")
        if ev and tables:
            if not ev.get("supported"):
                for r in tables[0]["rows"]:
                    if r["id"] in ("before", "after"):
                        r["status"] = "unsupported"
                        r["cells"]["ev"] = f"表端不支持 3040 ({_dar_text(ev.get('dar'))})"
            else:
                tables[0]["subtitle"] = f"实表探明 3040 已支持 · 当前累计次数={ev.get('count')}"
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
                    r["cells"]["cfg"] = f"表端不支持 F201 ({_dar_text(p_info.get('dar'))})"
            else:
                tables[0]["subtitle"] = f"实表探明 F201 RS485 口共 {p_info.get('count', 0)} 个"
    elif kind == "7_4":
        if mods_cap and tables:
            if mods_cap.get("supported"):
                tables[0]["subtitle"] = f"实表探明 4031 模组 {mods_cap.get('count', 0)} 个 · 逻辑地址 {mods_cap.get('logics') or []}"
                existing = {r["id"] for r in tables[0]["rows"]}
                for item in mods_cap.get("items") or []:
                    lg = item.get("logic")
                    if lg is None or lg in (0, 1):
                        continue
                    rid = f"logic_{lg}"
                    if rid not in existing:
                        tables[0]["rows"].insert(len(tables[0]["rows"]) - 1, _row(rid, {"logic": f"逻辑 {lg} ({item.get('description') or '扩展模组'})"}))
                        existing.add(rid)
            else:
                tables[0]["subtitle"] = f"4031 模组列表探明返回 {_dar_text(mods_cap.get('dar'))}"
    elif kind in ("1_1",) and dir_ois:
        t_base = tbl_by_id("base")
        if t_base:
            for r in t_base["rows"]:
                if r["id"] not in dir_ois:
                    r["status"] = "unsupported"
                    r["cells"]["val"] = "不在 4400 对象目录中"

    bp["tables"] = [enrich_table_stats(t) for t in tables]
    return bp


class SheetTracker:
    """将实时遥测事件原地填入蓝图预留表格并追踪步骤匹配。"""

    def __init__(self, blueprint: Dict[str, Any], capabilities: Optional[Dict[str, Any]] = None):
        bp = apply_capabilities_to_blueprint(blueprint, capabilities)
        self.kind: str = str(bp.get("kind") or "generic")
        self.planned_steps: List[Dict[str, Any]] = list(bp.get("steps") or [])
        self.tables: List[Dict[str, Any]] = list(bp.get("tables") or [])
        self._stage_hint: str = "before"  # 供 5-9/5-10/5-11/5-16/6-1/4-x 区分前后阶段
        self._round_idx: int = 0
        self._combo_seen: Dict[str, int] = {}
        self._offset_idx: int = 0
        self._baud_hint: str = "base"
        self._read50_count: int = 0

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
        kind = str(detail.get("kind") or "data")
        sec_key = "config" if kind == "freeze_config" else ("record" if kind == "freeze_record" else kind)
        title_map = {"freeze_config": f"关联配置 ({detail.get('oad') or ''})", "freeze_record": f"实测冻结明细 ({detail.get('oad') or ''})"}
        sec = dict(detail)
        sec.setdefault("title", title_map.get(kind, f"详细数据 ({detail.get('oad') or 'DATA'})"))
        cur["sections"][sec_key] = sec
        target["detail"] = cur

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
    ) -> None:
        tbl = self._find_table(tid)
        if tbl is None:
            return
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
        target["updated_seq"] = seq

    def on_step(self, title: str, detail: str, status: str, seq: int) -> None:
        st = "fail" if status == "fail" else ("running" if status == "running" else "ok")
        if "后" in title and any(k in title for k in ("拉闸", "合闸", "误动作", "异常电流", "清零")):
            self._stage_hint = "after"
        elif "前" in title and any(k in title for k in ("拉闸", "合闸", "误动作", "异常电流", "清零")):
            self._stage_hint = "before"
        elif "发送" in title and any(k in title for k in ("拉闸", "合闸", "清零")):
            self._stage_hint = "action"

        if self.kind == "3_2":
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
                if detail:
                    self._update_row("triggers", self._stage_hint, {"dar": detail}, seq, st)
            elif "触发前" in title:
                self._stage_hint = "before"
        elif self.kind == "4_2":
            m = re.search(r"(\d+)min", title)
            if m:
                self._stage_hint = m.group(1)
                self._update_row("periods", m.group(1), {"detail": detail or ("完成" if st == "ok" else "采集中")}, seq, st)
        elif self.kind == "4_3":
            m = re.search(r"\((\d+)/2\)", title)
            if m:
                self._stage_hint = f"h{m.group(1)}"
                self._update_row("hours", self._stage_hint, {"target": detail if "20" in detail else None, "detail": detail or ("完成" if st == "ok" else "采集中")}, seq, st)
            elif "容量边界" in title and "后" in title:
                self._stage_hint = "cap"
                self._update_row("hours", "cap", {"detail": detail or ("完成" if st == "ok" else "探读中")}, seq, st)
            elif "触发前" in title:
                self._stage_hint = "before"
                self._update_row("hours", "before", {"detail": detail or ("完成" if st == "ok" else "读取中")}, seq, st)
        elif self.kind == "4_4":
            for scn in ("普通跨日", "跨月", "跨年"):
                if scn in title:
                    self._stage_hint = scn
                    self._update_row("days", scn, {"summary": "跨界完成" if st == "ok" else (detail or "进行中")}, seq, st)
        elif self.kind == "4_5":
            m = re.search(r"第\s*(\d+)/", title)
            if m:
                self._round_idx = int(m.group(1))
            if "年时区切换冻结" in title:
                rid = f"zone_r{max(1, self._round_idx)}"
                self._stage_hint = rid
                self._update_row("switches", rid, {"kind": f"第 {max(1, self._round_idx)} 轮年时区切换", "oad": "50080200", "stamp": detail if "20" in detail else None}, seq, st, create_if_missing=True)
            elif "日时段切换冻结" in title:
                rid = f"period_r{max(1, self._round_idx)}"
                self._stage_hint = rid
                self._update_row("switches", rid, {"kind": f"第 {max(1, self._round_idx)} 轮日时段切换", "oad": "50090200", "stamp": detail if "20" in detail else None}, seq, st, create_if_missing=True)
        elif self.kind == "4_6":
            if "参数探测" in title:
                self._stage_hint = "param_probe"
                self._update_row("settlements", "param_probe", {"summary": detail or "完成"}, seq, st)
            elif "28日13时" in title:
                self._stage_hint = "h1"
                self._update_row("settlements", "h1", {"summary": detail or "采集中"}, seq, st)
            elif "1日23时" in title:
                self._stage_hint = "h2"
                self._update_row("settlements", "h2", {"summary": detail or "采集中"}, seq, st)
            elif "断电" in title:
                self._stage_hint = "poweroff"
                self._update_row("settlements", "poweroff", {"summary": detail or "等待断电"}, seq, st)
            elif "补冻" in title:
                self._stage_hint = "poweron"
                self._update_row("settlements", "poweron", {"summary": detail or "采集中"}, seq, st)
        elif self.kind == "4_7":
            if "指定日期一次" in title:
                self._stage_hint = "single"
                self._update_row("ladder", "single", {"target": detail.replace("目标 ", "") if "目标 " in detail else None, "detail": detail or "采集中"}, seq, st)
            elif "每月固定日期" in title:
                self._stage_hint = "monthly"
                self._update_row("ladder", "monthly", {"target": detail.replace("目标 ", "") if "目标 " in detail else None, "detail": detail or "采集中"}, seq, st)
            elif "基准" in title:
                self._stage_hint = "base"
                self._update_row("ladder", "base", {"detail": detail or "读取中"}, seq, st)
        elif self.kind == "4_8":
            m = re.search(r"\((\d+)/", title)
            if m:
                idx = int(m.group(1))
                rid = f"r{idx}"
                self._stage_hint = rid
                self._update_row("months", rid, {"round": f"第 {idx} 轮跨月", "target": detail if "20" in detail else None}, seq, st, create_if_missing=True)
            elif "基线" in title or "历史记录" in title:
                self._stage_hint = "base"
        elif self.kind == "5_11" and "等待" in title:
            self._update_row("mal", "wait", {"val": "等待外部触发", "extra": detail or "30s"}, seq, st)
        elif self.kind == "5_16" and "等待" in title:
            self._update_row("neutral", "wait", {"cur": "等待外部触发", "extra": detail or "30s"}, seq, st)
        elif self.kind == "6_2" and "执行事件清零场景:" in title:
            scn = title.split(":", 1)[1].strip()
            rid = "s1" if "普通事件" in scn else ("s2" if "总清" in scn and "厂外" not in scn else scn)
            self._update_row("stages", rid, {"scene": scn, "dar": detail if "DAR" in detail else None, "detail": detail if "DAR" not in detail else "已完成"}, seq, st, create_if_missing=True)
        elif self.kind == "7_2":
            m = re.search(r"第\s*(\d+)/", title)
            if m:
                self._round_idx = int(m.group(1))
                rid = f"r{self._round_idx}"
                self._update_row("rounds", rid, {"round": f"第 {self._round_idx} 轮"}, seq, st, create_if_missing=True)
        elif self.kind == "7_3":
            m = re.search(r"(\d{4,5})bps", detail or title)
            if m:
                self._baud_hint = m.group(1)
                self._update_row("bauds", self._baud_hint, {"cfg": "切换中" if st == "running" else "已完成"}, seq, st)
            elif "反接通信" in title:
                self._baud_hint = "reverse"
                self._update_row("bauds", "reverse", {"cfg": "反接采集"}, seq, st)
            elif "基准" in title:
                self._baud_hint = "base"
                self._update_row("bauds", "base", {"cfg": detail or "基准采集"}, seq, st)
        elif self.kind == "7_4" and "主动上报" in title:
            self._update_row("mods", "reports", {"list": detail or "监听中"}, seq, st)
        elif self.kind == "1_3" and "冻结精度采集:" in title:
            name = title.split(":", 1)[1].strip()
            for r in self._find_table("freezes")["rows"]:
                if r["cells"].get("name") == name:
                    self._update_row("freezes", r["id"], {"result": detail or ("采集中" if st == "running" else "完成")}, seq, st)
                    break

    def on_data_row(self, row: Any, seq: int) -> None:
        oad = str(getattr(row, "oad", "") or "").upper()
        val = str(getattr(row, "value", "") or "")
        extra = str(getattr(row, "extra", "") or "")
        chip = str(getattr(row, "chip", "") or "")
        label = str(getattr(row, "label", "") or "")
        clock = str(getattr(row, "clock", "") or "")
        style = str(getattr(row, "style", "") or "")
        detail = getattr(row, "detail", None)
        st = "fail" if "red" in style else ("warn" if "yellow" in style else "ok")
        oad_base = oad.split("#", 1)[0]
        attr_hex = oad_base[4:6] if len(oad_base) >= 6 else ""

        if self.kind == "generic":
            self._update_row(
                "generic",
                f"g{seq}_{len(self._find_table('generic')['rows'])}",
                {"clock": clock, "chip": chip, "oad": oad, "label": label, "val": val, "extra": extra},
                seq,
                st,
                create_if_missing=True,
                detail=detail,
            )
            return

        if self.kind == "read_energy_50" and oad.startswith("0010"):
            self._read50_count += 1
            rid = f"r{self._read50_count}"
            self._update_row("samples", rid, {"idx": f"第 {self._read50_count} 次", "clock": clock, "oad": oad, "val": val, "extra": extra}, seq, st, create_if_missing=True, detail=detail)
            return

        if self.kind == "1_1":
            oi = oad[:4]
            if oi in ("0000", "0030", "0040"):
                cnt = self._combo_seen.get(oi, 0) + 1
                self._combo_seen[oi] = cnt
                col = "val1" if cnt <= 2 else "val2"
                self._update_row("combo", oi, {col: val}, seq, st, detail=detail)
            elif oad in ("41120200", "41130200", "41140200"):
                mp = {"41120200": "0000", "41130200": "0030", "41140200": "0040"}
                self._update_row("combo", mp[oad], {"status": val}, seq, st, detail=detail)
            elif self._find_row("base", oi) is not None:
                self._update_row("base", oi, {"val": val, "raw": extra}, seq, st, detail=detail)
            return

        if self.kind == "1_2":
            oi = oad[:4]
            if self._find_row("mirror", oi) is not None:
                if "计量" in chip:
                    col = "meter6" if attr_hex in ("08", "28") else "meter"
                else:
                    col = "manage"
                self._update_row("mirror", oi, {col: val}, seq, st, detail=detail)
            elif oad.startswith("5002") and "#" in oad:
                seq_s = oad.split("#", 1)[1]
                self._update_row("freeze_chips", "计量芯" if "计量" in chip else "管理芯", {"seq": seq_s, "stamp": label.replace("时标 ", ""), "summary": val}, seq, st, detail=detail)
            return

        if self.kind == "1_3":
            oi = oad[:4]
            if self._find_row("digits", oi) is not None and "管=" in val:
                parts = val.split("/")
                m1 = parts[0].replace("管=", "").strip() if parts else val
                m2 = parts[1].replace("计=", "").strip() if len(parts) > 1 else ""
                self._update_row("digits", oi, {"manage": m1, "meter": m2, "diff": extra.replace("差=", "")}, seq, st, detail=detail)
            elif oad.startswith("50") and len(oad_base) >= 6:
                code = oad_base[:4]
                if self._find_row("freezes", code) is not None:
                    if attr_hex == "03":  # 50xx0300 只填关联配置列，不提前判定合格
                        self._update_row("freezes", code, {"cfg": val}, seq, st, detail=detail, preserve_status=True)
                    elif attr_hex == "02" or "#" in oad:
                        stamp_s = label.replace("时标 ", "") if "时标 " in label else None
                        self._update_row("freezes", code, {"stamp": stamp_s, "result": val}, seq, st, detail=detail)
            return

        if self.kind == "2_1" and oad == "40000200":
            tbl = self._find_table("offsets")
            if tbl and "校时前" in label:
                if self._offset_idx < len(tbl["rows"]):
                    rid = tbl["rows"][self._offset_idx]["id"]
                    self._update_row("offsets", rid, {"before": val, "status": "校时中"}, seq, "running", detail=detail)
            elif tbl and "校时后" in label:
                if self._offset_idx < len(tbl["rows"]):
                    rid = tbl["rows"][self._offset_idx]["id"]
                    self._update_row("offsets", rid, {"after": val, "status": "已采集"}, seq, st, detail=detail)
                    self._offset_idx += 1
            return

        if self.kind == "3_1" and oad.startswith("001004"):
            r = self._find_row("slots", oad)
            if r is not None:
                if not r["cells"].get("start"):
                    self._update_row("slots", oad, {"start": val, "clock": clock}, seq, "running", detail=detail)
                else:
                    self._update_row("slots", oad, {"end": val, "clock": clock}, seq, st, detail=detail)
            return

        if self.kind == "3_2" and oad == "40000200":
            tbl = self._find_table("phases")
            if tbl:
                for r in tbl["rows"]:
                    if r["status"] == "running":
                        self._update_row("phases", r["id"], {"clock": val}, seq, "running", detail=detail)
                        break
            return

        if self.kind == "4_1":
            rid = self._stage_hint if self._find_row("triggers", self._stage_hint) else "before"
            if oad.startswith("5000") and "#" in oad:
                self._update_row("triggers", rid, {"seq": oad.split("#", 1)[1], "stamp": label.replace("时标 ", ""), "summary": val}, seq, st, detail=detail)
            elif oad_base == "50000100" or ("5000" in oad and "动作" in label):
                self._update_row("triggers", rid, {"dar": val}, seq, st, detail=detail)
            return

        if self.kind == "4_2":
            if self._find_row("periods", self._stage_hint):
                if oad_base.startswith("500203"):
                    is_boundary = self._stage_hint in ("0", "61")
                    self._update_row("periods", self._stage_hint, {"cfg": val}, seq, st if is_boundary else "running", detail=detail, preserve_status=not is_boundary and self._find_row("periods", self._stage_hint)["status"] == "ok")
                elif oad.startswith("5002") and "#" in oad:
                    self._update_row("periods", self._stage_hint, {"stamp": label.replace("时标 ", "") if "时标 " in label else None, "detail": val}, seq, st, detail=detail)
                elif "跨点" in label:
                    self._update_row("periods", self._stage_hint, {"stamp": label.replace("跨点 ", ""), "detail": val}, seq, st, detail=detail)
            return

        if self.kind == "4_3":
            if self._find_row("hours", self._stage_hint):
                if "跨点" in label:
                    self._update_row("hours", self._stage_hint, {"target": label.replace("跨点 ", ""), "clock": val}, seq, st, detail=detail)
                elif oad.startswith("5003") and (attr_hex == "02" or "#" in oad):
                    self._update_row("hours", self._stage_hint, {"detail": val}, seq, st, detail=detail)
            return

        if self.kind == "4_4":
            rid = self._stage_hint if self._find_row("days", self._stage_hint) else "before"
            if oad.startswith("5004") and "#" in oad:
                self._update_row("days", rid, {"seq": oad.split("#", 1)[1], "stamp": label.replace("时标 ", ""), "summary": val}, seq, st, detail=detail)
            return

        if self.kind == "4_5":
            if oad.startswith("5008") and "#" in oad:
                rid = self._stage_hint if self._stage_hint.startswith("zone_") else "zone_base"
                self._update_row("switches", rid, {"seq": oad.split("#", 1)[1], "stamp": label.replace("时标 ", ""), "summary": val}, seq, st, create_if_missing=True, detail=detail)
            elif oad.startswith("5009") and "#" in oad:
                rid = self._stage_hint if self._stage_hint.startswith("period_") else "period_base"
                self._update_row("switches", rid, {"seq": oad.split("#", 1)[1], "stamp": label.replace("时标 ", ""), "summary": val}, seq, st, create_if_missing=True, detail=detail)
            return

        if self.kind == "4_6":
            rid = self._stage_hint if self._find_row("settlements", self._stage_hint) else "param_probe"
            if oad.startswith("5005") and "#" in oad:
                self._update_row("settlements", rid, {"seq": oad.split("#", 1)[1], "stamp": label.replace("时标 ", ""), "summary": val}, seq, st, detail=detail)
            elif oad == "41160200":
                self._update_row("settlements", rid, {"summary": f"结算日 {val}"}, seq, st, detail=detail)
            return

        if self.kind == "4_7":
            rid = self._stage_hint if self._find_row("ladder", self._stage_hint) else "base"
            if oad_base.startswith("501103"):
                self._update_row("ladder", "base", {"detail": f"关联配置: {val}"}, seq, st, detail=detail, preserve_status=True)
            elif oad_base.startswith("401A") or (oad.startswith("5011") and (attr_hex == "02" or "#" in oad)) or "跨点" in label:
                self._update_row("ladder", rid, {"detail": f"{label}: {val}"}, seq, st, detail=detail)
            return

        if self.kind == "4_8":
            rid = self._stage_hint if self._find_row("months", self._stage_hint) else "base"
            if oad.startswith("5006") and "#" in oad:
                self._update_row("months", rid, {"seq": oad.split("#", 1)[1], "stamp": label.replace("时标 ", ""), "summary": val}, seq, st, detail=detail)
            return

        if self.kind == "5_1":
            if oad.startswith("2001"):
                self._update_row("overview", "cur", {"val": val, "extra": extra}, seq, st, detail=detail)
            elif oad == "30050400" or "次数" in label:
                self._update_row("overview", "cnt", {"val": val, "extra": extra}, seq, st, detail=detail)
            elif oad.startswith("300506") or "配置" in label:
                self._update_row("overview", "cfg", {"val": val, "extra": extra}, seq, st, detail=detail)
            elif oad_base.startswith("300502") or "#" in oad:
                self._update_row("overview", "recs", {"val": val, "extra": extra}, seq, st, detail=detail)
            return

        if self.kind in ("5_9", "5_10"):
            rid = self._stage_hint if self._stage_hint in ("before", "action", "after") else "before"
            if oad.startswith("2000"):
                self._update_row("relay", rid, {"volt": val}, seq, st, detail=detail)
            elif oad.startswith("301F"):
                self._update_row("relay", rid, {"e_off": val}, seq, st, detail=detail)
            elif oad.startswith("3020"):
                self._update_row("relay", rid, {"e_on": val}, seq, st, detail=detail)
            elif oad.startswith("302B"):
                self._update_row("relay", rid, {"e_mal": val}, seq, st, detail=detail)
            elif oad.startswith("8000"):
                self._update_row("relay", "action", {"dar": val}, seq, st, detail=detail)
            return

        if self.kind == "5_11" and oad.startswith("302B"):
            rid = "after" if self._stage_hint == "after" else "before"
            self._update_row("mal", rid, {"val": val, "extra": extra}, seq, st, detail=detail)
            return

        if self.kind == "5_16":
            rid = "after" if self._stage_hint == "after" else "before"
            if oad.startswith("2001"):
                self._update_row("neutral", rid, {"cur": val, "extra": extra}, seq, st, detail=detail)
            elif oad.startswith("3040"):
                self._update_row("neutral", rid, {"ev": val, "extra": extra}, seq, st, detail=detail)
            return

        if self.kind == "6_1":
            rid = "after" if self._stage_hint == "after" else ("cmd" if self._stage_hint == "action" else "before")
            if oad == "ENERGY":
                self._update_row("clear", rid, {"energy": val}, seq, st, detail=detail)
            elif oad == "EVENTS":
                self._update_row("clear", rid, {"events": val}, seq, st, detail=detail)
            elif oad == "FREEZES":
                self._update_row("clear", rid, {"freezes": val}, seq, st, detail=detail)
            elif oad == "43000300":
                self._update_row("clear", "cmd", {"result": val}, seq, st, detail=detail)
            return

        if self.kind == "7_1":
            if self._find_row("ctrl", oad) is not None:
                self._update_row("ctrl", oad, {"val": val, "extra": extra}, seq, st, detail=detail)
            elif label == "蓝牙广播扫描":
                self._update_row("ble", "scan", {"val": val, "extra": extra}, seq, st, detail=detail)
            elif label == "BLE首次通信":
                self._update_row("ble", "first_connection", {"val": val, "extra": extra}, seq, st, detail=detail)
            elif label == "BLE重连通信":
                self._update_row("ble", "reconnection", {"val": val, "extra": extra}, seq, st, detail=detail)
            elif label == "BLE空闲观察":
                self._update_row("ble", "idle", {"val": val, "extra": extra}, seq, st, detail=detail)
            elif label == "关闭蓝牙验证":
                self._update_row("ble", "disable", {"val": val, "extra": extra}, seq, st, detail=detail)
            elif label == "开启蓝牙验证":
                self._update_row("ble", "enable", {"val": val, "extra": extra}, seq, st, detail=detail)
            elif label == "蓝牙检定脉冲":
                self._update_row("ble", "pulse", {"val": val, "extra": extra}, seq, st, detail=detail)
            return

        if self.kind == "7_2":
            rid = f"r{max(1, self._round_idx)}"
            if oad == "F2090200":
                self._update_row("rounds", rid, {"ports": val}, seq, st, create_if_missing=True, detail=detail)
            elif oad.startswith("F209"):
                self._update_row("rounds", rid, {"cfg": val}, seq, st, create_if_missing=True, detail=detail)
            elif oad == "40000200":
                self._update_row("rounds", rid, {"clock": val}, seq, st, create_if_missing=True, detail=detail)
            elif oad.startswith("0010"):
                self._update_row("rounds", rid, {"energy": val}, seq, st, create_if_missing=True, detail=detail)
            return

        if self.kind == "7_3":
            rid = self._baud_hint if self._find_row("bauds", self._baud_hint) else "base"
            if oad.startswith("F201"):
                self._update_row("bauds", rid, {"cfg": val}, seq, st, detail=detail)
            elif oad == "40000200":
                self._update_row("bauds", rid, {"clock": val}, seq, st, detail=detail)
            elif oad.startswith(("2001", "0010")):
                self._update_row("bauds", rid, {"detail": f"{label}={val}"}, seq, st, detail=detail)
            return

        if self.kind == "7_4":
            rid = "logic_1" if "计量" in chip else "logic_0"
            if oad == "40310200":
                self._update_row("mods", rid, {"list": val}, seq, st, detail=detail)
            elif oad in ("40310300", "43000300"):
                self._update_row("mods", rid, {"ver": val}, seq, st, detail=detail)
            elif oad == "44000200":
                self._update_row("mods", rid, {"perm": val}, seq, st, detail=detail)
            return

    def tables_dict(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for t in self.tables:
            item = enrich_table_stats({
                "id": t["id"],
                "title": t["title"],
                "subtitle": t.get("subtitle") or "",
                "columns": t["columns"],
                "rows": [deepcopy(r) for r in t["rows"]],
            })
            out.append(item)
        return out
