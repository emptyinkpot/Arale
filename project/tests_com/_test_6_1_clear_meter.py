"""6-1：默认只采集。--execute-clear显式启用一次698认证清零。"""
import argparse
import sys
from decimal import Decimal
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
    parser.add_argument('--sdk-dll', help='真实认证SDK路径，不接收明文密钥参数')
    parser.add_argument('--execute-clear', action='store_true')
    parser.add_argument('--after-power-cycle', action='store_true', help='只采集重新上电后的数据')
    args = parser.parse_args(argv)
    if args.execute_clear and (not args.sdk_dll or args.after_power_cycle):
        parser.error('清零需要--sdk-dll；不能与--after-power-cycle同时启用')
    ensure_utf8_stdout()
    logdir = Path(__file__).parent / 'log'
    logdir.mkdir(exist_ok=True)
    output = logdir / ('6_1_clear_meter_com_' + datetime.now().strftime('%Y%m%d_%H%M%S') + '.json')
    report = {'mode': 'clear' if args.execute_clear else 'after-power-cycle' if args.after_power_cycle else 'read-only',
              'collection_only': True}
    def save():
        save_result(output, report)
    with runlog.run('6_1_clear_meter_com', logdir=str(logdir)):
        try:
            with Meter(port=args.port) as meter:
                if args.sdk_dll:
                    report['authentication'] = capture(lambda: meter.authenticate(dll=args.sdk_dll))
                    save()
                    if not report['authentication']['ok']:
                        print('认证失败，未发送清零命令。', flush=True)
                        return 1
                    authentication = report['authentication']['data']
                    if (authentication.get('stopped') or
                            authentication['data'].get('authenticated') is not True):
                        print('安全连接未确认，未发送清零命令。', flush=True)
                        return 1
                report['before'] = flows.collect_clear_evidence(meter)
                save()
                if args.execute_clear:
                    before = report['before']
                    complete = (not before['stopped'] and
                        {'管理芯', '计量芯'} <= before['data']['energy'].keys() and all(
                            not item['stopped'] and item['data'] and all(
                                isinstance(row[field], (int, Decimal)) and not isinstance(row[field], bool)
                                for row in item['data'] for field in ('energy_2', 'energy_4', 'tail_raw'))
                            for item in before['data']['energy'].values()))
                    if not complete:
                        print('两芯清前电量未完整采集，未发送清零命令。', flush=True)
                        return 1
                    report['timetag'] = flows.read_timetag(meter)
                    save()
                    operations.require(report['timetag'])
                    report['operation'] = capture(lambda: clearing.clear_meter(
                        meter, execute=True, timetag=report['timetag']['data']))
                    save()
                    report['after'] = flows.collect_clear_evidence(meter)
                    after_energy = report['after']['data']['energy']
                    before_energy = before['data']['energy']
                    report['energy_difference'] = {
                        chip: energy.energy_difference(before_energy.get(chip, []), after_energy.get(chip, []))
                        for chip in dict.fromkeys([*before_energy, *after_energy])}
                    print('清零实际应答：', report['operation'], flush=True)
                    for chip, rows in report['energy_difference'].items():
                        print(chip, rows, flush=True)
                else:
                    print('只采集数据，未发送清零命令。', flush=True)
        finally:
            save()
            print('完整原始数据：', output, flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
