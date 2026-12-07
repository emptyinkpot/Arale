"""6-1：进入厂内，执行一次698明文电表清零，采集清前清后数据。"""
import argparse
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from application import meter as clearing, energy, operations
from application.meter import Meter
from application import services as flows
from application.result import capture
from common import runlog


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port')
    parser.add_argument('--after-power-cycle', action='store_true', help='只采集重新上电后的数据')
    args = parser.parse_args(argv)
    logdir = Path(__file__).parent / 'log'
    logdir.mkdir(exist_ok=True)
    output = logdir / ('6_1_clear_meter_com_' + datetime.now().strftime('%Y%m%d_%H%M%S') + '.json')
    report = {'mode': 'after-power-cycle' if args.after_power_cycle else 'clear',
              'transport': '698-plaintext',
              'collection_only': True}
    with runlog.execute('6_1_clear_meter_com', logdir=str(logdir),
                    result_json=True, result_path=output):
        try:
            with Meter(port=args.port) as meter:
                try:
                    report['enter_factory'] = meter.enter_factory()
                    runlog.emit('result', data=report, channel='B')
                    operations.require(report['enter_factory'])
                    report['before'] = flows.collect_clear_evidence(meter)
                    runlog.emit('result', data=report, channel='B')
                    if args.after_power_cycle:
                        runlog.emit("text", '已采集重新上电后的数据，本次不发送清零命令。', flush=True, channel='B')
                        return 0
                    report['timetag'] = flows.read_timetag(meter)
                    runlog.emit('result', data=report, channel='B')
                    operations.require(report['timetag'])
                    report['operation'] = capture(lambda: clearing.clear_meter(
                        meter, execute=True, timetag=report['timetag']['data']))
                    runlog.emit('result', data=report, channel='B')
                    runlog.emit("text", '清零实际应答：', report['operation'], flush=True, channel='B')
                    # 清零可能重置厂内状态；重新进入后读取，超时也不重发清零。
                    report['enter_factory_after'] = meter.enter_factory()
                    runlog.emit('result', data=report, channel='B')
                    operations.require(report['enter_factory_after'])
                    report['after'] = flows.collect_clear_evidence(meter)
                    after_energy = report['after']['data']['energy']
                    before_energy = report['before']['data']['energy']
                    report['energy_difference'] = {
                        chip: energy.energy_difference(before_energy.get(chip, []), after_energy.get(chip, []))
                        for chip in dict.fromkeys([*before_energy, *after_energy])}
                    for chip, rows in report['energy_difference'].items():
                        runlog.emit("text", chip, rows, flush=True, channel='B')
                finally:
                    report['exit_factory'] = capture(meter.exit_factory)
                    runlog.emit('result', data=report, channel='B')
        except (Exception, KeyboardInterrupt) as exc:
            report['error'] = dict(type=type(exc).__name__, message=str(exc))
            runlog.emit("text", '采集中断：', report['error'], flush=True, channel='B')
            return 130 if isinstance(exc, KeyboardInterrupt) else 1
        finally:
            runlog.emit('result', data=report, channel='B')
            runlog.emit("text", '完整原始数据：', output, flush=True, channel='B')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
