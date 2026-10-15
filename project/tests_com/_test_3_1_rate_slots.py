"""3-1：12费率槽纯串口采集，输出配置及各槽电量增量。"""
import csv
import sys
import time
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from application.meter import Meter
from application.configs import (configure_day_table, snapshot_rate_config,
    restore_rate_config, write_rate_config, activate_day_tables)
from common import runlog
from common.console import ensure_utf8_stdout

MEASURE_SECONDS = 60
ENERGY = '00100400'
SLOT_KEYS = [f'001004{i:02X}' for i in range(1, 14)]
SLOT_NAMES = ['总槽'] + [f'T{i}' for i in range(1, 13)]


def capture(meter):
    requested = datetime.now().isoformat(timespec='milliseconds')
    values = meter.read_values((ENERGY,), chip='管理芯', slots='all')
    result = dict(requested=requested,
        answered=datetime.now().isoformat(timespec='milliseconds'),
        manage_clock=meter.read_clock('管理芯'),
        meter_clock=meter.read_clock('计量芯'), values=values)
    print('电量采集：', result, flush=True)
    return result


def difference(before, after):
    if isinstance(before, Exception) or isinstance(after, Exception):
        return ''
    if before is None or after is None:
        return ''
    try:
        return Decimal(str(after)) - Decimal(str(before))
    except (ValueError, ArithmeticError):
        return ''


def wait_measurement():
    deadline = time.monotonic() + MEASURE_SECONDS
    while (remaining := deadline - time.monotonic()) > 0:
        print(f'计量等待：剩余{remaining:.0f}秒', flush=True)
        time.sleep(min(10, remaining))


def main():
    ensure_utf8_stdout()
    logdir = Path(__file__).resolve().parent / 'log'
    logdir.mkdir(parents=True, exist_ok=True)
    with runlog.run('3_1_rate_slots_com', logdir=str(logdir)) as log:
        csvpath = Path(log).with_suffix('.csv')
        print('详细日志：', log, '槽位数据表：', csvpath, flush=True)
        with csvpath.open('w', encoding='utf-8-sig', newline='') as file:
            writer = csv.writer(file)
            writer.writerow(['计划费率', '槽位', 'OAD', '起始电量_kWh',
                '结束电量_kWh', '增量_kWh', '起始管理芯表钟', '结束管理芯表钟',
                '起始计量芯表钟', '结束计量芯表钟', '起始采集时间', '结束采集时间'])
            with Meter() as meter:
                state, entered = None, False
                try:
                    print('进入厂内：', meter.enter_factory(), flush=True)
                    entered = True
                    state = snapshot_rate_config(meter)
                    print('原启用费率数：', meter.rate_count(), flush=True)
                    print('原正向有功及费率槽：', capture(meter), flush=True)
                    write_rate_config(meter, '400C0204', (0x11, 12))
                    write_rate_config(meter, '400C0203', (0x11, 12))
                    entries = [(2 * i, 0, i + 1) for i in range(12)]
                    for number in range(1, 9):
                        configure_day_table(meter, number, entries)
                    activate_day_tables(meter)
                    now = datetime.strptime(meter.read_clock('管理芯'), '%Y-%m-%d %H:%M:%S')
                    day = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0)
                    for rate in range(1, 13):
                        print(f'开始采集计划费率T{rate}', flush=True)
                        trace = meter.cross_time(day + timedelta(hours=2 * rate - 1),
                            before=5, after=5, chip='计量芯',
                            read_chips=('计量芯', '管理芯'))
                        print('本段拨钟及实际表钟：', trace, flush=True)
                        before = capture(meter)
                        wait_measurement()
                        after = capture(meter)
                        for name, key in zip(SLOT_NAMES, SLOT_KEYS):
                            first, last = before['values'].get(key), after['values'].get(key)
                            row = [f'T{rate}', name, key, first, last, difference(first, last),
                                before['manage_clock'], after['manage_clock'],
                                before['meter_clock'], after['meter_clock'],
                                before['requested'], after['requested']]
                            writer.writerow(row)
                            print('槽位数据：', row, flush=True)
                        file.flush()
                finally:
                    try:
                        if state is not None:
                            restore_rate_config(meter, state)
                    finally:
                        if entered:
                            print('退出厂内：', meter.exit_factory(), flush=True)


if __name__ == '__main__':
    main()
