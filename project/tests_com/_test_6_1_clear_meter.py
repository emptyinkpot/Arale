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
from application.result import capture, save as save_result
from common import runlog
from common.console import ensure_utf8_stdout


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port')
    parser.add_argument('--after-power-cycle', action='store_true', help='只采集重新上电后的数据')
    args = parser.parse_args(argv)
    ensure_utf8_stdout()
    logdir = Path(__file__).parent / 'log'
    logdir.mkdir(exist_ok=True)
    output = logdir / ('6_1_clear_meter_com_' + datetime.now().strftime('%Y%m%d_%H%M%S') + '.json')
    report = {'mode': 'after-power-cycle' if args.after_power_cycle else 'clear',
              'transport': '698-plaintext',
              'collection_only': True}
    def save():
        save_result(output, report)
    with runlog.run('6_1_clear_meter_com', logdir=str(logdir)):
        try:
            with Meter(port=args.port) as meter:
                try:
                    report['enter_factory'] = meter.enter_factory()
                    save()
                    operations.require(report['enter_factory'])
                    report['before'] = flows.collect_clear_evidence(meter)
                    save()
                    if args.after_power_cycle:
                        print('已采集重新上电后的数据，本次不发送清零命令。', flush=True)
                        return 0
                    report['timetag'] = flows.read_timetag(meter)
                    save()
                    operations.require(report['timetag'])
                    report['operation'] = capture(lambda: clearing.clear_meter(
                        meter, execute=True, timetag=report['timetag']['data']))
                    save()
                    print('清零实际应答：', report['operation'], flush=True)
                    # 清零可能重置厂内状态；重新进入后读取，超时也不重发清零。
                    report['enter_factory_after'] = meter.enter_factory()
                    save()
                    operations.require(report['enter_factory_after'])
                    report['after'] = flows.collect_clear_evidence(meter)
                    after_energy = report['after']['data']['energy']
                    before_energy = report['before']['data']['energy']
                    report['energy_difference'] = {
                        chip: energy.energy_difference(before_energy.get(chip, []), after_energy.get(chip, []))
                        for chip in dict.fromkeys([*before_energy, *after_energy])}
                    for chip, rows in report['energy_difference'].items():
                        print(chip, rows, flush=True)
                finally:
                    report['exit_factory'] = capture(meter.exit_factory)
                    save()
        except (Exception, KeyboardInterrupt) as exc:
            report['error'] = dict(type=type(exc).__name__, message=str(exc))
            print('采集中断：', report['error'], flush=True)
            return 130 if isinstance(exc, KeyboardInterrupt) else 1
        finally:
            save()
            print('完整原始数据：', output, flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
