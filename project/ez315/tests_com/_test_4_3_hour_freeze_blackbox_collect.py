# -*- coding: utf-8 -*-
"""4-3 小时冻结：采集配置、整点记录及当前值，不生成测试结论。"""
import datetime
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from application import operations as app_ops, meter as app_clocks, freezes as app_freezes
from application import services as app_flows
from application.meter import Meter
from application.freezes import configured_boundary
from application.objects import FREEZE_SUBCLASS_HOUR
from common import runlog

CROSSINGS = 2  # 本次连续采集的整点数
BATCH_SIZE = 3  # 每次请求的数据列数，序号和时标由Meter自动补齐
CAPACITY_POSITIONS = (254, 255)  # 容量边界探读，空记录及拒绝均保留
ITEMS = (('00100401', '正向有功'), ('00200401', '反向有功'))


def total_value(value):
    return value[0] if isinstance(value, list) and value else value


def capture(label, func, *args, **kwargs):
    """保存实际返回值、电脑时间和异常；不把异常或null改成零。"""
    result = dict(label=label, requested_at=datetime.datetime.now().isoformat(
        timespec="milliseconds"))
    try:
        result["value"] = func(*args, **kwargs)
    except Exception as exc:
        result.update(exception=type(exc).__name__, detail=str(exc))
        if getattr(exc, 'dar', None) is not None:
            result['dar'] = exc.dar
    result["answered_at"] = datetime.datetime.now().isoformat(timespec="milliseconds")
    runlog.emit("text", result, flush=True, channel='B')
    return result


def read_records(meter, oads, stage, positions=(1, 2)):
    batches = []
    for pos in positions:
        # 即使配置为空，也读序号和时标；每批分别保存，避免错拼记录。
        for start in range(0, max(1, len(oads)), BATCH_SIZE):
            result = capture(f"{stage} 小时冻结位置{pos} 列{start + 1}起", lambda: app_ops.record_value_rows(app_flows.observe(app_freezes.read_record_values(meter, FREEZE_SUBCLASS_HOUR, oads[start:start + BATCH_SIZE], pos=pos, chip="管理芯"))))
            batches.append((pos, result))
    return batches


def read_current(meter, oads, stage):
    readings = {}
    for start in range(0, len(oads), BATCH_SIZE):
        result = capture(f"{stage} 当前值 列{start + 1}起", lambda: app_ops.value_map(app_flows.observe(app_ops.read_values(meter, oads[start:start + BATCH_SIZE], chip="管理芯"))))
        readings.update((oad, result) for oad in oads[start:start + BATCH_SIZE])
    return readings


def emit_rows(index, boundary, crossed, current, batches):
    """每个请求列输出一行；空记录和失败附原始应答，缺失字段不造值。"""
    for pos, batch in batches:
        if pos != 1:
            continue
        records = batch.get('value')
        for oad in batch['requested_oads']:
            row = dict(label='冻结采集数据', trigger=index,
                       boundary=boundary.strftime('%Y-%m-%d %H:%M:%S'),
                       oad=oad, name=dict(ITEMS).get(oad, oad), slot='总槽',
                       unit='kWh',
                       clock_evidence=crossed,
                       current_requested_at=current[oad]['requested_at'],
                       current_answered_at=current[oad]['answered_at'],
                       frozen_requested_at=batch['requested_at'],
                       frozen_answered_at=batch['answered_at'])
            values = current[oad].get('value')
            if isinstance(values, dict) and oad in values:
                row['current'] = total_value(values[oad])
            else:
                row['current_response'] = current[oad]
            if isinstance(records, list) and records:
                record = records[0]
                row.update(seq=record['seq'], stamp=record['stamp'])
                if oad in record['values']:
                    row['frozen'] = total_value(record['values'][oad])
                else:
                    row['frozen_response'] = batch
            else:
                row['frozen_response'] = batch
            runlog.emit("text", row, flush=True, channel='B')


def collect(meter, oads):
    runlog.step('读取触发前小时冻结与容量边界', f'位置 1..3 及 {CAPACITY_POSITIONS}')
    read_records(meter, oads, "触发前", positions=(1, 2, 3))
    read_records(meter, (), "触发前容量边界", positions=CAPACITY_POSITIONS)
    runlog.step('读取触发前小时冻结与容量边界', '完成', status='ok')
    for index in range(1, CROSSINGS + 1):
        stage = f"第{index}次整点"
        runlog.step(f'整点冻结跨界采集 ({index}/{CROSSINGS})', '拨钟跨整点并抄读')
        read_current(meter, oads, stage + "前")
        clock = capture(stage + "前计量芯表钟", lambda: app_ops.decoded(app_flows.observe(app_clocks.read_clock(meter, chip="计量芯"))))
        latest = capture(stage + "前最新记录", lambda: app_ops.decoded(app_flows.observe(app_freezes.read_record(meter, FREEZE_SUBCLASS_HOUR, (), chip="管理芯"))))
        if "exception" in clock or "exception" in latest:
            runlog.step(f'整点冻结跨界采集 ({index}/{CROSSINGS})', '表钟或记录读取异常', status='fail')
            runlog.emit("text", "停止拨钟：边界所需表钟或最新记录读取异常", flush=True, channel='B')
            return False
        start = datetime.datetime.strptime(clock["value"], "%Y-%m-%d %H:%M:%S")
        # 恢复表钟后可能存在未来历史记录，选其后的边界以采集新时标。
        for row in latest["value"]:
            start = max(start, datetime.datetime.strptime(
                row["stamp"], "%Y-%m-%d %H:%M:%S"))
        boundary = configured_boundary(FREEZE_SUBCLASS_HOUR, start)
        crossed = capture(stage + "跨界", lambda: app_ops.require(app_flows.observe(app_flows.cross_time(meter, boundary, before=10, after=5, chip="计量芯", read_chips=("计量芯", "管理芯"))))["data"])
        if "exception" in crossed:
            runlog.step(f'整点冻结跨界采集 ({index}/{CROSSINGS})', '跨点异常', status='fail')
            return False
        time.sleep(3)
        current = read_current(meter, oads, stage + "后")
        batches = read_records(meter, oads, stage + "后")
        # 每批请求列独立绑定其序号、时标及应答，避免跨批拼接。
        for pos in (1, 2):
            selected = [b for p, b in batches if p == pos]
            for start, batch in zip(range(0, len(oads), BATCH_SIZE), selected):
                batch['requested_oads'] = oads[start:start + BATCH_SIZE]
        emit_rows(index, boundary, crossed['value'], current, batches)
        runlog.step(f'整点冻结跨界采集 ({index}/{CROSSINGS})', f'时标 {boundary}', status='ok')
    runlog.step('触发后容量边界探读', f'位置 {CAPACITY_POSITIONS}')
    read_records(meter, (), "触发后容量边界", positions=CAPACITY_POSITIONS)
    runlog.step('触发后容量边界探读', '完成', status='ok')
    return True


def main():
    def run(log):
        runlog.emit("text", "详细日志：", log, flush=True, channel='B')
        runlog.emit("text", "沿用原小时冻结配置，采集正反向有功总槽；拨钟跨整点会新增冻结记录。", flush=True, channel='B')
        with Meter() as meter:
            state = None
            entered = False
            try:
                entry = capture("进入厂内模式", lambda: app_ops.decoded(app_flows.observe(meter.enter_factory())))
                entered = entry.get("value") is True
                if not entered:
                    return 1
                saved = capture("保存两芯表钟", lambda: app_ops.require(app_flows.observe(app_flows.snapshot_state(meter, chips=("计量芯", "管理芯"))))["data"])
                state = saved.get("value")
                if state is None:
                    return 1
                runlog.step('读取双芯小时冻结配置', '50030300')
                config = capture("原管理芯小时冻结配置", lambda: app_ops.decoded(app_flows.observe(app_freezes.read_config(meter, FREEZE_SUBCLASS_HOUR, chip="管理芯"))))
                capture("原计量芯小时冻结配置", lambda: app_ops.decoded(app_flows.observe(app_freezes.read_config(meter, FREEZE_SUBCLASS_HOUR, chip="计量芯"))))
                if "exception" in config:
                    runlog.step('读取双芯小时冻结配置', '读取异常', status='fail')
                    return 1
                oads = tuple(oad for oad, _ in ITEMS
                             if oad in {row[1] for row in config['value']})
                runlog.step('读取双芯小时冻结配置', f'匹配 {len(oads)} 项有功总槽', status='ok')
                runlog.emit("text", dict(label='原配置未包含的有功总槽',
                           value=[oad for oad, _ in ITEMS if oad not in oads]), flush=True, channel='B')
                return 0 if collect(meter, oads) else 1
            finally:
                if state is not None:
                    capture("恢复两芯表钟", lambda: app_ops.require(app_flows.observe(app_flows.restore_state(meter, state)))["data"])
                    capture("结束时管理芯小时冻结配置", lambda: app_ops.decoded(app_flows.observe(app_freezes.read_config(meter, FREEZE_SUBCLASS_HOUR, chip="管理芯"))))
                    for chip in ("计量芯", "管理芯"):
                        capture(f"{chip}恢复后表钟", lambda: app_ops.decoded(app_flows.observe(app_clocks.read_clock(meter, chip=chip))))
                if entered:
                    capture("退出厂内模式", lambda: app_ops.decoded(app_flows.observe(meter.exit_factory())))
    return runlog.execute(
        "4_3_hour_freeze_blackbox_collect", run,
        logdir=str(Path(__file__).resolve().parent / "log"))


if __name__ == "__main__":
    raise SystemExit(main() or 0)
