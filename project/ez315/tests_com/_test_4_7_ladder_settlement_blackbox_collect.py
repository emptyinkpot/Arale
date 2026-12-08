# -*- coding: utf-8 -*-
"""4-7 阶梯结算冻结：指定日期和每月日期两个模式的黑盒数据采集。"""
import argparse
import datetime
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from application import freezes as app_freezes
from application import meter as app_clocks
from application import operations as app_ops
from application import services as app_flows
from application.meter import Meter
from application.objects import FREEZE_SUBCLASS_LADDER_SETTLEMENT, SETTLEMENT_ENERGY_OAD
from common import runlog


CHIP = "管理芯"
DEFAULT_WAIT_SECONDS = 60.0
MAX_POSITION = 255
LADDER_PARAMETER_OAD = "401A0200"


def capture(label, func, *args, **kwargs):
    """保存调用时间、返回值和原始异常，不生成通过或失败结论。"""
    result = {
        "label": label,
        "requested_at": datetime.datetime.now().isoformat(timespec="milliseconds"),
    }
    try:
        result["value"] = func(*args, **kwargs)
    except Exception as exc:
        result.update(
            exception=type(exc).__name__,
            detail=str(exc),
            dar=getattr(exc, "dar", None),
        )
    result["answered_at"] = datetime.datetime.now().isoformat(timespec="milliseconds")
    runlog.emit("text", result, flush=True, channel='B')
    return result


def read_configuration(meter, stage):
    return capture(
        f"{stage}阶梯结算冻结配置",
        lambda: app_ops.decoded(
            app_flows.observe(
                app_freezes.read_config(
                    meter,
                    FREEZE_SUBCLASS_LADDER_SETTLEMENT,
                    chip=CHIP,
                )
            )
        ),
    )


def configuration_rows(result):
    value = result.get("value")
    if not isinstance(value, list):
        return []
    return [
        {"period": row[0], "oad": row[1], "depth": row[2]}
        for row in value
        if isinstance(row, (list, tuple)) and len(row) == 3
    ]


def read_record(meter, position, stage):
    return capture(
        f"{stage}第{position}条阶梯结算冻结记录",
        lambda: app_ops.decoded(
            app_flows.observe(
                app_freezes.read_record(
                    meter,
                    FREEZE_SUBCLASS_LADDER_SETTLEMENT,
                    (SETTLEMENT_ENERGY_OAD,),
                    pos=position,
                    chip=CHIP,
                )
            )
        ),
    )


def read_records(meter, stage, depth):
    """从最新记录向前读取配置深度，并额外探读下一条位置。"""
    positions = tuple(range(1, min(depth, MAX_POSITION) + 2))
    runlog.emit("text",
        {
            "label": f"{stage}读取范围",
            "subclass": FREEZE_SUBCLASS_LADDER_SETTLEMENT,
            "record_oad": "50110200",
            "value_oad": SETTLEMENT_ENERGY_OAD,
            "positions": positions,
        },
        flush=True, channel='B',
    )
    return [read_record(meter, position, stage) for position in positions]


def read_ladder_parameter(meter, stage):
    return capture(
        f"{stage}阶梯参数",
        lambda: app_ops.decoded(app_flows.observe(
            app_flows.read_ladder_parameter(meter, chip=CHIP)
        )),
    )


def read_energy(meter, stage):
    return capture(
        f"{stage}阶梯结算用电量",
        lambda: app_ops.decoded(app_flows.observe(
            app_ops.operation(meter, 'read', SETTLEMENT_ENERGY_OAD, chip=CHIP)
        )),
    )


def run_mode(meter, mode, groups, original_parameter, depth):
    """执行单种阶梯结算模式采集。"""
    stage = f"{mode}模式"
    runlog.step(f'阶梯结算采集: {stage}', f'写 401A0200 并跨界')
    parameter_result = read_ladder_parameter(meter, f"{stage}写入前")
    raw = parameter_result.get("value")
    if not isinstance(raw, tuple):
        runlog.step(f'阶梯结算采集: {stage}', '无法取得参数', status='fail')
        runlog.emit("text", {"label": f"{stage}无法取得参数，跳过配置和拨钟"}, flush=True, channel='B')
        return False
    configured = capture(
        f"{stage}写入阶梯结算日期",
        lambda: app_ops.decoded(app_flows.observe(
            app_flows.configure_ladder_dates(meter, raw, groups, chip=CHIP)
        )),
    )
    read_ladder_parameter(meter, f"{stage}写入后")
    boundary = capture(
        f"{stage}计算下一个结算时间",
        lambda: app_ops.require(app_flows.observe(
            app_flows.next_ladder_boundary(meter, chip=CHIP)
        ))['data'],
    )
    target = boundary.get("value")
    if not isinstance(target, str):
        runlog.step(f'阶梯结算采集: {stage}', '未取得未来结算时间', status='fail')
        runlog.emit("text", {"label": f"{stage}没有取得未来结算时间，跳过拨钟"}, flush=True, channel='B')
        return False
    read_energy(meter, f"{stage}结算前")
    crossed = capture(
        f"{stage}拨钟跨过结算时间",
        lambda: app_ops.require(app_flows.observe(app_flows.cross_time(
            meter, target, before=10, after=5, chip=CHIP,
            read_chips=(CHIP,)
        )))['data'],
    )
    read_energy(meter, f"{stage}结算后")
    read_records(meter, f"{stage}结算后", depth)
    capture(
        f"{stage}恢复原阶梯参数",
        lambda: app_ops.decoded(app_flows.observe(
            app_flows.write_parameter(meter, LADDER_PARAMETER_OAD,
                                       original_parameter, chip=CHIP)
        )),
    )
    read_ladder_parameter(meter, f"{stage}恢复后")
    ok = "exception" not in configured and "exception" not in crossed
    runlog.step(f'阶梯结算采集: {stage}', f'目标 {target}', status='ok' if ok else 'fail')
    return ok


def main():
    parser = argparse.ArgumentParser(description="4-7阶梯结算冻结黑盒数据采集")
    parser.add_argument(
        "--wait-seconds",
        type=float,
        default=DEFAULT_WAIT_SECONDS,
        help="两次记录读取之间的等待秒数，默认60秒",
    )
    args = parser.parse_args()
    if args.wait_seconds < 0:
        parser.error("--wait-seconds不能小于0")
    with runlog.execute(
        "4_7_ladder_settlement_blackbox_collect",
        logdir=str(Path(__file__).resolve().parent / "log"),
    ) as log:
        runlog.emit("text", "详细日志：", log, flush=True, channel='B')
        runlog.emit("text", "本脚本通过698连续采集指定日期模式和每月固定日期模式；", flush=True, channel='B')
        runlog.emit("text", "脚本保存应答和读回数据，不自动输出通过或失败结论。", flush=True, channel='B')
        with Meter() as meter:
            entered = False
            try:
                entry = capture(
                    "进入厂内模式",
                    lambda: app_ops.decoded(app_flows.observe(meter.enter_factory())),
                )
                entered = entry.get("value") is True
                if not entered:
                    return 1

                runlog.step('读取阶梯结算配置与基准记录', '50110300 / 50110200')
                before_config = read_configuration(meter, "测试前")
                rows = configuration_rows(before_config)
                runlog.emit("text", {"label": "测试前配置明细", "value": rows}, flush=True, channel='B')
                if not rows:
                    runlog.step('读取阶梯结算配置与基准记录', '未取得可用配置', status='fail')
                    runlog.emit("text", "未取得可用配置，停止记录读取。", flush=True, channel='B')
                    return 1

                target = next(
                    (row for row in rows if row["oad"] == SETTLEMENT_ENERGY_OAD),
                    None,
                )
                if target is None:
                    runlog.step('读取阶梯结算配置与基准记录', '缺少阶梯结算用电量对象', status='fail')
                    runlog.emit("text",
                        {
                            "label": "配置中未发现阶梯结算用电量对象",
                            "required_oad": SETTLEMENT_ENERGY_OAD,
                        },
                        flush=True, channel='B',
                    )
                    return 1

                depth = target["depth"]
                runlog.emit("text",
                    {
                        "label": "测试前阶梯结算记录存储信息",
                        "period": target["period"],
                        "depth": depth,
                        "oad": target["oad"],
                    },
                    flush=True, channel='B',
                )
                clock_before = capture("测试前管理芯表钟", lambda: app_ops.decoded(
                    app_flows.observe(app_clocks.read_clock(meter, chip=CHIP))))
                read_records(meter, "测试前", depth)
                read_energy(meter, "测试前")
                parameter_before = read_ladder_parameter(meter, "测试前")
                original_parameter = parameter_before.get("value")
                if not isinstance(original_parameter, tuple):
                    runlog.step('读取阶梯结算配置与基准记录', '未取得当前阶梯参数', status='fail')
                    runlog.emit("text", {"label": "未取得当前阶梯参数，跳过两个模式"}, flush=True, channel='B')
                    return 1
                runlog.step('读取阶梯结算配置与基准记录', f'存储深度 {depth}', status='ok')
                now = datetime.datetime.fromisoformat(clock_before["value"])
                first = (now.month, min(now.day + 1, 28), (now.hour + 1) % 24)
                monthly = (99, min(now.day + 1, 28), (now.hour + 1) % 24)
                ok1 = run_mode(meter, "指定日期一次", [first] * 4, original_parameter, depth)
                ok2 = run_mode(meter, "每月固定日期", [monthly] * 4, original_parameter, depth)
                read_configuration(meter, "测试后")
                return 0 if (ok1 and ok2) else 1
            finally:
                if entered:
                    capture(
                        "退出厂内模式",
                        lambda: app_ops.decoded(app_flows.observe(meter.exit_factory())),
                    )


if __name__ == "__main__":
    raise SystemExit(main() or 0)
