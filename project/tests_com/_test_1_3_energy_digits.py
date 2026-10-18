import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from common import runlog
from common.console import ensure_utf8_stdout
from application import operations as app_ops, meter as app_clocks, energy as app_energy, freezes as app_freezes
from application import services as app_flows
from application.meter import Meter
from application.freezes import configure_freeze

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
    rows = app_ops.require(app_flows.observe(app_energy.read_energy_comparison(meter, ENERGY)))["data"]
    for row in rows:
        row['电类'] = ENERGY[row['oi']]
        print('当前精度数据：', row, flush=True)
    return rows


def frozen_digits(meter):
    print('边界前电量：', digit_values(meter), flush=True)
    now = datetime.strptime(app_ops.decoded(app_flows.observe(app_clocks.read_clock(meter))), '%Y-%m-%d %H:%M:%S')
    periods = []
    for chip in ('管理芯', '计量芯'):
        config = app_ops.decoded(app_flows.observe(app_freezes.read_config(meter, 2, chip=chip)))
        print('分钟冻结配置：', chip, config, flush=True)
        periods.extend(period for period, oad, _ in config
                       if oad[:4] in ENERGY and period > 0)
    boundary = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    while any(boundary.minute % period for period in periods):
        boundary += timedelta(minutes=1)
    stamp = boundary.strftime('%Y-%m-%d %H:%M:%S')
    print('拨钟跨界：', app_ops.require(app_flows.observe(app_flows.cross_time(meter, boundary, chip='计量芯')))["data"], flush=True)
    waited = app_flows.observe(app_flows.wait_record(meter, '分钟', 2, stamp, ENERGY))
    if not waited['stopped'] and waited['data']['record'] is not None:
        print('边界后电量：', digit_values(meter), flush=True)


def main():
    with Meter() as meter:
        state = None
        try:
            entered = app_ops.decoded(app_flows.observe(meter.enter_factory())) is True
            print('进入厂内：', entered, flush=True)
            if not entered:
                raise RuntimeError('未确认进入厂内模式，停止后续修改')
            state = app_ops.require(app_flows.observe(app_flows.snapshot_state(meter, chips=('计量芯',))))["data"]
            for name, sub in MANAGEMENT_FREEZES:
                try:
                    print('冻结原关联配置：', name, app_ops.decoded(app_flows.observe(app_freezes.read_config(meter, sub))), flush=True)
                    desired = [oi + attr + '00' for oi in ENERGY for attr in ('04', '06')]
                    try:
                        print('冻结配置回读：', name,
                              app_ops.require(app_flows.observe(configure_freeze(meter, sub, oads=desired))), flush=True)
                    except (ValueError, TimeoutError, RuntimeError) as exc:
                        print('冻结关联配置拒绝：', name, str(exc), flush=True)
                    print('冻结实际关联配置：', name, app_ops.decoded(app_flows.observe(app_freezes.read_config(meter, sub))), flush=True)
                except (ValueError, TimeoutError) as exc:
                    print('冻结配置读取异常：', name, str(exc), flush=True)
            digit_values(meter)
            pulses = app_ops.value_map(app_flows.observe(app_ops.read_values(meter, ('41090200', '410A0200'))))
            print('脉冲常数：', pulses, flush=True)
            try:
                frozen_digits(meter)
            except (ValueError, TimeoutError, RuntimeError) as exc:
                print('分钟冻结采集异常：', str(exc), flush=True)
            app_flows.observe(app_flows.collect_freezes(meter, MANAGEMENT_FREEZES, ENERGY))
        except (ValueError, TimeoutError, RuntimeError) as exc:
            print('采集异常：', type(exc).__name__, str(exc), flush=True)
        finally:
            try:
                if state is not None:
                    for row in app_flows.observe(app_flows.restore_state(meter, state))["data"]:
                        print('恢复回读：', row, flush=True)
            finally:
                print('退出厂内：', app_ops.decoded(app_flows.observe(meter.exit_factory())), flush=True)


if __name__ == '__main__':
    ensure_utf8_stdout()
    with runlog.run('1_3_energy_digits_com', logdir=str(Path(__file__).resolve().parent / 'log')) as log:
        print('详细日志：', log)
        main()
