"""3-1：12费率槽纯串口采集，输出配置及各槽电量增量。"""
import csv
import sys
import time
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from application import operations as app_ops, meter as app_clocks, energy as app_energy, meter as app_rates
from application import services as app_flows
from application.meter import Meter
from common import runlog

MEASURE_SECONDS = 60
BACKUP_PERIOD_COUNT = 14  # 本型号原脚本保存全部14个表项；与本项测试的12时段区分。
ENERGY = '00100400'
SLOT_KEYS = [f'001004{i:02X}' for i in range(1, 14)]
SLOT_NAMES = ['总槽'] + [f'T{i}' for i in range(1, 13)]


def capture(meter):
    requested = datetime.now().isoformat(timespec='milliseconds')
    values = app_ops.value_map(app_flows.observe(app_energy.read_slots(meter, (ENERGY,), chip='管理芯', slots='all')))
    result = dict(requested=requested,
        answered=datetime.now().isoformat(timespec='milliseconds'),
        manage_clock=app_ops.decoded(app_flows.observe(app_clocks.read_clock(meter, chip='管理芯'))),
        meter_clock=app_ops.decoded(app_flows.observe(app_clocks.read_clock(meter, chip='计量芯'))), values=values)
    runlog.emit("text", '电量采集：', result, flush=True, channel='B')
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
        runlog.emit("text", f'计量等待：剩余{remaining:.0f}秒', flush=True, channel='B')
        time.sleep(min(10, remaining))


def main():
    logdir = Path(__file__).resolve().parent / 'log'
    logdir.mkdir(parents=True, exist_ok=True)
    with runlog.execute('3_1_rate_slots_com', logdir=str(logdir)) as log:
        csvpath = Path(log).with_suffix('.csv')
        runlog.emit("text", '详细日志：', log, '槽位数据表：', csvpath, flush=True, channel='B')
        with csvpath.open('w', encoding='utf-8-sig', newline='') as file:
            writer = csv.writer(file)
            writer.writerow(['计划费率', '槽位', 'OAD', '起始电量_kWh',
                '结束电量_kWh', '增量_kWh', '起始管理芯表钟', '结束管理芯表钟',
                '起始计量芯表钟', '结束计量芯表钟', '起始采集时间', '结束采集时间'])
            with Meter() as meter:
                state, entered = None, False
                try:
                    entered = app_ops.decoded(app_flows.observe(meter.enter_factory())) is True
                    runlog.emit("text", '进入厂内：', entered, flush=True, channel='B')
                    if not entered:
                        raise RuntimeError('未确认进入厂内模式，停止后续修改')
                    snapshot = app_flows.observe(app_flows.snapshot_rate_config(
                        meter, full_slots=True, full_period_count=BACKUP_PERIOD_COUNT))
                    state = app_ops.require(snapshot)['data']
                    runlog.emit("text", '原启用费率数：', app_ops.decoded(app_flows.observe(app_rates.read_rate_count(meter))), flush=True, channel='B')
                    runlog.emit("text", '原正向有功及费率槽：', capture(meter), flush=True, channel='B')
                    runlog.step('配置 12 费率槽与 8 张备用日时段表', '400C0204/03 = 12')
                    app_ops.require(app_flows.observe(app_flows.write_parameter(meter, '400C0204', (0x11, 12))))
                    app_ops.require(app_flows.observe(app_flows.write_parameter(meter, '400C0203', (0x11, 12))))
                    entries = [(2 * i, 0, i + 1) for i in range(12)]
                    for number in range(1, 9):
                        write = app_flows.observe(app_rates.write_day_table(meter, number, entries))
                        app_ops.require(write)
                        read = app_flows.observe(app_rates.read_day_table(meter, number, backup=True))
                        app_ops.require(read)
                        expected = (1, [(2, [(0x11, hour), (0x11, minute), (0x11, rate)])
                                        for hour, minute, rate in entries])
                        if read['raw'] != expected:
                            raise RuntimeError(f'备用日时段表{number}回读与请求不一致，停止后续修改')
                    runlog.step('配置 12 费率槽与 8 张备用日时段表', '8 张表写入并回读一致', status='ok')
                    clock = app_flows.observe(app_clocks.read_clock(meter, chip='管理芯'))
                    boundary = datetime.strptime(app_ops.decoded(clock), '%Y-%m-%d %H:%M:%S').replace(second=0) + timedelta(minutes=2)
                    activated = app_ops.require(app_flows.observe(app_flows.activate_day_tables(meter, boundary)))
                    if any(row['raw'] != expected for row in activated['data']['current']['data'].values()):
                        raise RuntimeError('生效后的日时段表与请求不一致，停止采集')
                    now = datetime.strptime(app_ops.decoded(app_flows.observe(app_clocks.read_clock(meter, chip='管理芯'))), '%Y-%m-%d %H:%M:%S')
                    day = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0)
                    for rate in range(1, 13):
                        runlog.step('逐费率槽采集电量增量', f'T{rate}/T12 (等待 {MEASURE_SECONDS}s)')
                        runlog.emit("text", f'开始采集计划费率T{rate}', flush=True, channel='B')
                        trace = app_ops.require(app_flows.observe(app_flows.cross_time(meter, day + timedelta(hours=2 * rate - 1), before=5, after=5, chip='计量芯', read_chips=('计量芯', '管理芯'))))["data"]
                        runlog.emit("text", '本段拨钟及实际表钟：', trace, flush=True, channel='B')
                        before = capture(meter)
                        wait_measurement()
                        after = capture(meter)
                        slot_rows = []
                        slot_deltas = {}
                        for name, key in zip(SLOT_NAMES, SLOT_KEYS):
                            first, last = before['values'].get(key), after['values'].get(key)
                            delta = difference(first, last)
                            slot_deltas[name] = delta
                            slot_rows.append({'slot': name, 'oad': key, 'start': str(first), 'end': str(last), 'delta': str(delta)})
                            row = [f'T{rate}', name, key, first, last, delta,
                                before['manage_clock'], after['manage_clock'],
                                before['meter_clock'], after['meter_clock'],
                                before['requested'], after['requested']]
                            writer.writerow(row)
                            runlog.emit("text", '槽位数据：', row, flush=True, channel='B')
                        tot_d = slot_deltas.get('总槽')
                        tgt_d = slot_deltas.get(f'T{rate}')
                        other_ds = [abs(v) for k, v in slot_deltas.items() if k not in ('总槽', f'T{rate}') and isinstance(v, Decimal)]
                        other_max = max(other_ds) if other_ds else Decimal('0')
                        diff_tt = (tot_d - tgt_d) if isinstance(tot_d, Decimal) and isinstance(tgt_d, Decimal) else None
                        ok_slot = isinstance(tgt_d, Decimal) and other_max == Decimal('0') and (diff_tt is None or abs(diff_tt) <= Decimal('0.0002'))
                        runlog.sheet('slots', f'T{rate}', {
                            'clock': f"{str(before['manage_clock'])[5:16]} → {str(after['manage_clock'])[11:19]}",
                            'total_d': f'{tot_d:.4f}' if isinstance(tot_d, Decimal) else '-',
                            'target_d': f'{tgt_d:.4f}' if isinstance(tgt_d, Decimal) else '-',
                            'other_max': f'{other_max:.4f}',
                            'diff': f'{diff_tt:+.4f}' if diff_tt is not None else '-',
                        }, status='ok' if ok_slot else 'warn', detail={
                            'kind': 'table', 'oad': f'T{rate}', 'title': f'T{rate} 时段全 13 槽增量明细',
                            'columns': [
                                {'key': 'slot', 'label': '槽位', 'align': 'center', 'mono': True},
                                {'key': 'oad', 'label': 'OAD', 'align': 'left', 'mono': True},
                                {'key': 'start', 'label': '起始(kWh)', 'align': 'right', 'mono': True},
                                {'key': 'end', 'label': '结束(kWh)', 'align': 'right', 'mono': True},
                                {'key': 'delta', 'label': '增量(kWh)', 'align': 'right', 'mono': True},
                            ], 'rows': slot_rows,
                        })
                        file.flush()
                    runlog.step('逐费率槽采集电量增量', 'T1～T12 全部采集完成', status='ok')
                finally:
                    try:
                        if state is not None:
                            app_flows.observe(app_flows.restore_rate_config(meter, state))
                    finally:
                        if entered:
                            runlog.emit("text", '退出厂内：', app_ops.decoded(app_flows.observe(meter.exit_factory())), flush=True, channel='B')


if __name__ == '__main__':
    main()
