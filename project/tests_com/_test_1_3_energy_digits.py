import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

import machine
from common import runlog
from common.console import ensure_utf8_stdout
from application.meter import Meter
from application.configs import configure_freeze
from application.freezes import wait_record, collect_freezes

ENERGY = {
    '0010': '正向有功', '0020': '反向有功',
    '0050': '第一象限无功', '0060': '第二象限无功',
    '0070': '第三象限无功', '0080': '第四象限无功',
    '0110': '正向基波', '0120': '反向基波',
    '0210': '正向谐波', '0220': '反向谐波',
}
MANAGEMENT_FREEZES = (
    ('瞬时', 0), ('分钟', 2), ('小时', 3), ('日', 4), ('结算日', 5), ('月', 6),
    ('约定时区', 8), ('约定时段', 9), ('约定费率', 10), ('约定阶梯', 11),
    ('阶梯结算', 17),
)


def digit_values(meter):
    from decimal import Decimal
    rows = meter.read_energy_digits(ENERGY)
    reference = meter.read_values([oi + '0801' for oi in ENERGY], chip='计量芯')
    for row in rows:
        row['电类'] = ENERGY[row['oi']]
        other = reference.get(row['oi'] + '0801') if row['slot'] == 1 else None
        row['metering_energy_6'] = other
        own = row['energy_6_composed']
        row['difference'] = own - other if isinstance(own, Decimal) and isinstance(other, Decimal) else None
        print('当前精度数据：', row, flush=True)
    return rows


def frozen_digits(meter):
    print('边界前电量：', digit_values(meter), flush=True)
    now = datetime.strptime(meter.read_clock(), '%Y-%m-%d %H:%M:%S')
    periods = []
    for chip in ('管理芯', '计量芯'):
        config = meter.freeze_config(2, chip)
        print('分钟冻结配置：', chip, config, flush=True)
        periods.extend(period for period, oad, _ in config
                       if oad[:4] in ENERGY and period > 0)
    boundary = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    while any(boundary.minute % period for period in periods):
        boundary += timedelta(minutes=1)
    stamp = boundary.strftime('%Y-%m-%d %H:%M:%S')
    print('拨钟跨界：', meter.cross_time(boundary, chip='计量芯'), flush=True)
    if wait_record(meter, '分钟', 2, stamp, ENERGY):
        print('边界后电量：', digit_values(meter), flush=True)








def main():
    with Meter() as meter:
        state = None
        try:
            print('进入厂内：', meter.enter_factory(), flush=True)
            state = meter.snapshot(chips=('计量芯',))
            for name, sub in MANAGEMENT_FREEZES:
                try:
                    print('冻结原关联配置：', name, meter.freeze_config(sub), flush=True)
                    desired = [oi + attr + '00' for oi in ENERGY for attr in ('04', '06')]
                    try:
                        print('冻结配置回读：', name,
                              configure_freeze(meter, sub, oads=desired), flush=True)
                    except (ValueError, TimeoutError, RuntimeError) as exc:
                        print('冻结关联配置拒绝：', name, str(exc), flush=True)
                    print('冻结实际关联配置：', name, meter.freeze_config(sub), flush=True)
                except (ValueError, TimeoutError) as exc:
                    print('冻结配置读取异常：', name, str(exc), flush=True)
            digit_values(meter)
            pulses = meter.read_values(('41090200', '410A0200'))
            print('脉冲常数：', pulses, flush=True)
            try:
                frozen_digits(meter)
            except (ValueError, TimeoutError, RuntimeError) as exc:
                print('分钟冻结采集异常：', str(exc), flush=True)
            collect_freezes(meter, MANAGEMENT_FREEZES, ENERGY)
        except (ValueError, TimeoutError, RuntimeError) as exc:
            print('采集异常：', type(exc).__name__, str(exc), flush=True)
        finally:
            if state is not None:
                for label, _, detail in meter.restore(state):
                    print('恢复回读：', label, detail, flush=True)
            print('退出厂内：', meter.exit_factory(), flush=True)


if __name__ == '__main__':
    ensure_utf8_stdout()
    with runlog.run('1_3_energy_digits_com', logdir=str(Path(__file__).resolve().parent / 'log')) as log:
        print('详细日志：', log)
        main()
