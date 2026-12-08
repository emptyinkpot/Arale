"""5-16 零线电流异常独立黑盒采集。"""
import argparse
from datetime import datetime
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from application import operations
from application.meter import Meter
from application.result import announce, capture
from common import runlog
from application import services as flows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port')
    parser.add_argument('--baud', type=int, default=9600)
    parser.add_argument('--timeout', type=float, default=3)
    parser.add_argument('--positions', type=int, default=10)
    parser.add_argument('--wait-seconds', type=float, default=30)
    parser.add_argument('--neutral-oad', default='20012400')
    parser.add_argument('--no-probe', action='store_true', help='跳过打开串口前的自动探活')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args(argv)
    if (args.baud <= 0 or args.timeout <= 0 or
            not 1 <= args.positions <= 10 or args.wait_seconds < 0):
        parser.error('参数范围无效')
    output = args.output or Path(__file__).parent / 'log' / (
        f'5_16_neutral_current_{datetime.now():%Y%m%d_%H%M%S_%f}.json')
    report = dict(project='5-16', title='零线电流异常', started=datetime.now().isoformat(),
                  arguments={key: str(value) if isinstance(value, Path) else value
                             for key, value in vars(args).items()}, operations=[])
    meter = Meter(port=args.port, baud=args.baud, probe=not args.no_probe)
    entered, error = False, None

    def step(name, value):
        row = dict(time=datetime.now().isoformat(), name=name, value=value)
        report['operations'].append(row)
        runlog.emit('result', data=report, channel='B')
        bad = isinstance(value, dict) and (value.get('stopped') or value.get('error') or (value.get('ok') is False) or (value.get('dar') not in (None, 0)))
        detail = f"{value['seconds']}s" if isinstance(value, dict) and 'seconds' in value else ''
        runlog.step(name, detail, status='fail' if bad else 'ok')
        announce(row)

    with runlog.execute('5_16_neutral_current', logdir=str(output.parent),
                    result_json=True, result_path=output) as logpath:
        report['log'] = logpath
        try:
            meter.open()
            entered = True
            factory = meter.enter_factory(timeout=args.timeout)
            step('进入厂内模式', factory)
            operations.require(factory)
            step('异常电流前读取', flows.read_neutral_current_evidence(meter, oad=args.neutral_oad, positions=args.positions, timeout=args.timeout))
            step('等待外部零线电流异常', dict(seconds=args.wait_seconds, triggered=False))
            time.sleep(args.wait_seconds)
            step('异常电流后读取', flows.read_neutral_current_evidence(meter, oad=args.neutral_oad, positions=args.positions, timeout=args.timeout))
        except (Exception, KeyboardInterrupt) as exc:
            error = report['error'] = dict(type=type(exc).__name__, message=str(exc))
        finally:
            if entered:
                step('退出厂内模式', capture(lambda: meter.exit_factory(timeout=args.timeout)))
            report['close'] = capture(meter.close)
            report['finished'] = datetime.now().isoformat()
            runlog.emit('result', data=report, channel='B')
            runlog.emit("text", f'采集文件：{output}', channel='B')
    return 130 if error and error['type'] == 'KeyboardInterrupt' else (1 if error else 0)


if __name__ == '__main__':
    raise SystemExit(main())
