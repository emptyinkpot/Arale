"""5-9 拉闸独立黑盒采集。"""
import argparse
from datetime import datetime
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from application import meter as meter_operations, events, objects, operations
from application.meter import Meter
from application.result import announce, capture
from common import runlog
from application import services as flows


VOLTAGE_OAD = '20000200'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port')
    parser.add_argument('--baud', type=int, default=9600)
    parser.add_argument('--timeout', type=float, default=3)
    parser.add_argument('--positions', type=int, default=10)
    parser.add_argument('--no-probe', action='store_true', help='跳过打开串口前的自动探活')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args(argv)
    if args.baud <= 0 or args.timeout <= 0 or not 1 <= args.positions <= 10:
        parser.error('参数范围无效')
    output = args.output or Path(__file__).parent / 'log' / (
        f'5_9_relay_off_{datetime.now():%Y%m%d_%H%M%S_%f}.json')
    report = dict(project='5-9', title='拉闸', started=datetime.now().isoformat(),
                  arguments={key: str(value) if isinstance(value, Path) else value
                             for key, value in vars(args).items()}, operations=[])
    meter = Meter(port=args.port, baud=args.baud, probe=not args.no_probe)
    entered, error = False, None

    def step(name, value):
        row = dict(time=datetime.now().isoformat(), name=name, value=value)
        report['operations'].append(row)
        runlog.emit('result', data=report, channel='B')
        bad = isinstance(value, dict) and (value.get('stopped') or value.get('error') or (value.get('ok') is False) or (value.get('dar') not in (None, 0)))
        detail = ''
        if isinstance(value, dict):
            if value.get('dar') is not None:
                detail = f"DAR={value.get('dar')}"
            elif value.get('reason'):
                detail = str(value.get('reason'))
            elif VOLTAGE_OAD in value:
                detail = f"电压={value[VOLTAGE_OAD]}"
        runlog.step(name, detail, status='fail' if bad else 'ok')
        announce(row)
        return value

    def snapshot():
        codes = (objects.EVENT_CODE_RELAY_OFF, objects.EVENT_CODE_RELAY_ON,
                 objects.EVENT_CODE_RELAY_MALFUNCTION)
        return events.read_event_snapshots(meter, codes, positions=args.positions,
                                          timeout=args.timeout)

    def voltage():
        return operations.value_map(flows.observe(
            operations.read_values(meter, [VOLTAGE_OAD], chip='管理芯')))

    with runlog.execute('5_9_relay_off', logdir=str(output.parent),
                    result_json=True, result_path=output) as logpath:
        report['log'] = logpath
        try:
            meter.open()
            entered = True
            operations.require(step('进入厂内模式', meter.enter_factory(timeout=args.timeout)))
            keep_tag = step('读取解除保电时间标签',
                            flows.read_timetag(meter, timeout=args.timeout))
            step('发送解除保电 ACTION', operations.operation(
                meter, 'action', '80018000', timetag=keep_tag['data'],
                timeout=args.timeout))
            step('拉闸前读取A相电压', voltage())
            step('拉闸前读取', snapshot())
            tag = step('读取ACTION时间标签', flows.read_timetag(meter, timeout=args.timeout))
            operations.require(tag)
            step('发送拉闸 ACTION', meter_operations.operate_relay(
                meter, False, timetag=tag['data'], timeout=args.timeout))
            step('拉闸后读取A相电压', voltage())
            step('拉闸后读取', snapshot())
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
