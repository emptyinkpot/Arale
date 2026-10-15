import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

import machine
from common import runlog
from common.console import ensure_utf8_stdout
from application.meter import Meter
from application.freezes import configured_records

CHIPS = ('管理芯', '计量芯')
BASE = ('0010', '0020', '0050', '0060', '0070', '0080', '0110', '0120', '0210', '0220')


def current_values(meter):
    for chip in CHIPS:
        attrs = ('0401', '0601') if chip == '管理芯' else ('0401', '0801')
        oads = [oi + attr for oi in BASE + ('0000', '0030', '0040') for attr in attrs]
        try:
            print('当前电量：', chip, meter.read_values(oads, chip=chip), flush=True)
        except (ValueError, TimeoutError, RuntimeError) as exc:
            print('当前电量读取异常：', chip, type(exc).__name__, str(exc), flush=True)


def freeze_values(meter, name, subclass, stamp=None):
    configs = {}
    for chip in CHIPS:
        config = None
        try:
            config = meter.freeze_config(subclass, chip)
            configs[chip] = [item for item in config if item[1][:4] in BASE + ('0000', '0030', '0040')]
            print('冻结配置：', name, chip, config, flush=True)
        except (ValueError, TimeoutError, RuntimeError) as exc:
            print('冻结配置读取异常：', name, chip, type(exc).__name__, str(exc), flush=True)
    return configs


def wait_records(meter, name, subclass, stamp, configs):
    pending = set(configs)
    deadline = time.monotonic() + 110
    while pending and time.monotonic() < deadline:
        for chip in tuple(pending):
            try:
                if meter.read_clock(chip=chip) < stamp:
                    continue
                rows = meter.read_record(subclass, (), chip=chip, stamp=stamp)
                if rows:
                    print('冻结记录：', name, chip, rows, flush=True)
                    configured_records(meter, chip, subclass, configs[chip], stamp)
                    pending.remove(chip)
            except (ValueError, TimeoutError, RuntimeError) as exc:
                print('冻结记录读取异常：', name, chip, type(exc).__name__, str(exc), flush=True)
                pending.remove(chip)
        if pending:
            time.sleep(3)
    if pending:
        print('冻结记录读取等待超时：', name, stamp, sorted(pending), flush=True)


def collect_minutes(meter):
    configs = freeze_values(meter, '分钟', 2)
    state = meter.snapshot(chips=('计量芯',))
    try:
        now = datetime.strptime(meter.read_clock(), '%Y-%m-%d %H:%M:%S')
        periods = [period for config in configs.values() for period, _, _ in config if period > 0]
        boundary = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
        while any(boundary.minute % period for period in periods):
            boundary += timedelta(minutes=1)
        stamp = boundary.strftime('%Y-%m-%d %H:%M:%S')
        target = (boundary - timedelta(seconds=25)).strftime('%Y-%m-%d %H:%M:%S')
        print('分钟冻结拨钟目标：', target, 'DAR=', meter.set_clock(target), flush=True)
        wait_records(meter, '分钟', 2, stamp, configs)
    finally:
        for label, _, detail in meter.restore(state, chips=('计量芯',)):
            print('恢复回读：', label, detail, flush=True)


def main():
    with Meter() as meter:
        try:
            print('进入厂内：', meter.enter_factory(), flush=True)
            print('组合规则原始值：', meter.read_batch(('41120200', '41130200', '41140200')), flush=True)
            current_values(meter)
            try:
                collect_minutes(meter)
            except (ValueError, TimeoutError, RuntimeError) as exc:
                print('分钟冻结采集异常：', type(exc).__name__, str(exc), flush=True)
        finally:
            print('退出厂内：', meter.exit_factory(), flush=True)


if __name__ == '__main__':
    ensure_utf8_stdout()
    with runlog.run('1_2_energy_mirror_com', logdir=str(Path(__file__).resolve().parent / 'log')) as log:
        print('详细日志：', log)
        main()
