import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from common import runlog
from application import objects, operations as app_ops, meter as app_clocks, freezes as app_freezes
from application import services as app_flows
from application.meter import Meter

CHIPS = ('管理芯', '计量芯')
BASE = ('0010', '0020', '0050', '0060', '0070', '0080', '0110', '0120', '0210', '0220')


def current_values(meter):
    for chip in CHIPS:
        attrs = ('0401', '0601') if chip == '管理芯' else ('0401', '0801')
        oads = [oi + attr for oi in BASE + ('0000', '0030', '0040') for attr in attrs]
        try:
            runlog.emit("text", '当前电量：', chip, app_ops.value_map(app_flows.observe(app_ops.read_values(meter, oads, chip=chip))), flush=True, channel='B')
        except (ValueError, TimeoutError, RuntimeError) as exc:
            runlog.emit("text", '当前电量读取异常：', chip, type(exc).__name__, str(exc), flush=True, channel='B')


def freeze_values(meter, name, subclass, stamp=None):
    configs = {}
    for chip in CHIPS:
        config = None
        try:
            config = app_ops.decoded(app_flows.observe(app_freezes.read_config(meter, subclass, chip=chip)))
            configs[chip] = [item for item in config if item[1][:4] in BASE + ('0000', '0030', '0040')]
            runlog.emit("text", '冻结配置：', name, chip, config, flush=True, channel='B')
        except (ValueError, TimeoutError, RuntimeError) as exc:
            runlog.emit("text", '冻结配置读取异常：', name, chip, type(exc).__name__, str(exc), flush=True, channel='B')
    return configs


def wait_records(meter, name, subclass, stamp, configs):
    pending = set(configs)
    deadline = time.monotonic() + 110
    while pending and time.monotonic() < deadline:
        for chip in tuple(pending):
            try:
                if app_ops.decoded(app_flows.observe(app_clocks.read_clock(meter, chip=chip))) < stamp:
                    continue
                rows = app_ops.decoded(app_flows.observe(app_freezes.read_record(meter, subclass, (), chip=chip, stamp=stamp)))
                if rows:
                    runlog.emit("text", '冻结记录：', name, chip, rows, flush=True, channel='B')
                    runlog.emit("text", '全部冻结数据：', chip, app_flows.observe(app_flows.read_freeze_all_data(
                        meter, subclass, stamp=stamp, chip=chip))['data'], flush=True, channel='B')
                    pending.remove(chip)
            except (ValueError, TimeoutError, RuntimeError) as exc:
                runlog.emit("text", '冻结记录读取异常：', name, chip, type(exc).__name__, str(exc), flush=True, channel='B')
                pending.remove(chip)
        if pending:
            time.sleep(3)
    if pending:
        runlog.emit("text", '冻结记录读取等待超时：', name, stamp, sorted(pending), flush=True, channel='B')


def collect_minutes(meter):
    runlog.step('读取双芯分钟冻结配置', '管理芯 + 计量芯')
    configs = freeze_values(meter, '分钟', objects.FREEZE_SUBCLASS_MINUTE)
    runlog.step('读取双芯分钟冻结配置', f'已读取 {len(configs)} 芯配置', status='ok')
    state = app_ops.require(app_flows.observe(app_flows.snapshot_state(meter, chips=('计量芯',))))["data"]
    try:
        now = datetime.strptime(app_ops.decoded(app_flows.observe(app_clocks.read_clock(meter))), '%Y-%m-%d %H:%M:%S')
        periods = [period for config in configs.values() for period, _, _ in config if period > 0]
        boundary = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
        while any(boundary.minute % period for period in periods):
            boundary += timedelta(minutes=1)
        stamp = boundary.strftime('%Y-%m-%d %H:%M:%S')
        target = (boundary - timedelta(seconds=25)).strftime('%Y-%m-%d %H:%M:%S')
        runlog.step('拨钟触发分钟冻结并等待记录', f'目标 {stamp}')
        runlog.emit("text", '分钟冻结拨钟目标：', target, 'DAR=', app_ops.dar_value(app_flows.observe(app_clocks.set_clock(meter, target))), flush=True, channel='B')
        wait_records(meter, '分钟', objects.FREEZE_SUBCLASS_MINUTE, stamp, configs)
        runlog.step('拨钟触发分钟冻结并等待记录', f'已采集 {stamp}', status='ok')
    finally:
        for row in app_flows.observe(app_flows.restore_state(meter, state, chips=('计量芯',)))["data"]:
            runlog.emit("text", '恢复回读：', row, flush=True, channel='B')


def main():
    had_error = False
    with Meter() as meter:
        try:
            entered = app_ops.decoded(app_flows.observe(meter.enter_factory())) is True
            runlog.emit("text", '进入厂内：', entered, flush=True, channel='B')
            if not entered:
                raise RuntimeError('未确认进入厂内模式，停止后续修改')
            runlog.step('读取组合规则与双芯当前电量', '管理芯 + 计量芯')
            runlog.emit("text", '组合规则原始值：', app_flows.observe(app_ops.read_raw_values(meter, ('41120200', '41130200', '41140200')))['data'], flush=True, channel='B')
            current_values(meter)
            runlog.step('读取组合规则与双芯当前电量', '完成', status='ok')
            try:
                collect_minutes(meter)
            except (ValueError, TimeoutError, RuntimeError) as exc:
                had_error = True
                runlog.step('分钟冻结采集', f'异常: {exc}', status='fail')
                runlog.emit("text", '分钟冻结采集异常：', type(exc).__name__, str(exc), flush=True, channel='B')
        finally:
            runlog.emit("text", '退出厂内：', app_ops.decoded(app_flows.observe(meter.exit_factory())), flush=True, channel='B')
    return 1 if had_error else 0


def _run(log):
    runlog.emit("text", '详细日志：', log, channel='B')
    return main()


if __name__ == '__main__':
    raise SystemExit(runlog.execute(
        '1_2_energy_mirror_com', _run,
        logdir=str(Path(__file__).resolve().parent / 'log')) or 0)
