"""6-1：默认只采集。--execute-clear显式启用一次698认证清零。"""
import argparse
import json
import sys
from decimal import Decimal
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from application.meter import Meter
from application.clearing import capture, collect_clear_evidence, clear_meter_698, compare_clear_energy
from common import runlog
from common.console import ensure_utf8_stdout


def encode(value):
    if isinstance(value, bytes):
        return {'hex': value.hex().upper()}
    if isinstance(value, Exception):
        return {'error': type(value).__name__, 'message': str(value), 'dar': getattr(value, 'dar', None)}
    return str(value)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port')
    parser.add_argument('--sdk-dll', help='真实认证SDK路径，不接收明文密钥参数')
    parser.add_argument('--execute-clear', action='store_true')
    parser.add_argument('--after-power-cycle', action='store_true', help='只采集重新上电后的数据')
    args = parser.parse_args()
    if args.execute_clear and (not args.sdk_dll or args.after_power_cycle):
        parser.error('清零需要--sdk-dll；不能与--after-power-cycle同时启用')
    ensure_utf8_stdout()
    logdir = Path(__file__).parent / 'log'
    logdir.mkdir(exist_ok=True)
    output = logdir / ('6_1_clear_meter_com_' + datetime.now().strftime('%Y%m%d_%H%M%S') + '.json')
    report = {'mode': 'clear' if args.execute_clear else 'after-power-cycle' if args.after_power_cycle else 'read-only'}
    def save():
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=encode), encoding='utf-8')
    with runlog.run('6_1_clear_meter_com', logdir=str(logdir)):
        try:
            with Meter(port=args.port) as meter:
                if args.sdk_dll:
                    report['authentication'] = capture(lambda: meter.authenticate(dll=args.sdk_dll))
                    save()
                    if not report['authentication']['ok']:
                        print('认证失败，未发送清零命令。', flush=True)
                        return 1
                report['before'] = collect_clear_evidence(meter)
                save()
                if args.execute_clear:
                    complete = all(item['ok'] and item['data'] and all(
                        isinstance(row[field], (int, Decimal)) and not isinstance(row[field], bool)
                        for row in item['data'] for field in ('energy_2', 'energy_4', 'tail_raw'))
                        for item in report['before']['energy'].values())
                    if not complete:
                        print('两芯清前电量未完整采集，未发送清零命令。', flush=True)
                        return 1
                    report['operation'] = capture(lambda: clear_meter_698(meter, execute=True))
                    save()
                    report['after'] = collect_clear_evidence(meter)
                    report['energy_checks'] = compare_clear_energy(report['before'], report['after'])
                    print('清零实际应答：', report['operation'], flush=True)
                    for row in report['energy_checks']:
                        print(row, flush=True)
                    if not report['operation']['ok'] or report['operation']['data'].get('dar') != 0:
                        return 1
                else:
                    print('只采集数据，未发送清零命令。', flush=True)
        finally:
            save()
            print('完整原始数据：', output, flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
