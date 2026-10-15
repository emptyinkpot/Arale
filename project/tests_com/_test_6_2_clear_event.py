"""6-2事件清零：默认只读，--mode明确选择实表操作。"""
import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from application.meter import Meter
from application.events import read_supported_event_snapshots, clear_all_events_698, clear_event_698
from application.clearing import capture, compare_event_clear
from common import runlog
from common.console import ensure_utf8_stdout


def encode(value):
    if isinstance(value, bytes):
        return {'hex': value.hex().upper()}
    return str(value)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port')
    parser.add_argument('--mode', choices=('read', 'single', 'total', 'suite'), default='read')
    parser.add_argument('--event', type=lambda s: int(s, 16), default=0x05,
                        help='分项事件编码，十六进制，默认05过流')
    parser.add_argument('--positions', type=int, choices=range(1, 11), default=10)
    args = parser.parse_args()
    if not 0 <= args.event <= 255 or args.event in (0x13, 0x15):
        parser.error('--event应选择普通事件；保护对象由suite模式单独验证')
    ensure_utf8_stdout()
    logdir = Path(__file__).parent / 'log'
    logdir.mkdir(exist_ok=True)
    path = logdir / ('6_2_clear_event_com_' + datetime.now().strftime('%Y%m%d_%H%M%S') + '.json')
    report = {'mode': args.mode, 'stages': [], 'unverified': [
        '厂外合法加密及MAC认证成功清零', '断电保存',
        '事件清零历史新增及滚动保留的自动判定']}
    def save():
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=encode), encoding='utf-8')
    def controls(meter):
        from application.configs import BASIC_ENERGY_OADS, FREEZE_SUBCLASSES
        return {
            'energy': capture(lambda: meter.read_values(BASIC_ENERGY_OADS)),
            'freezes': {f'{name}/{sub}': capture(lambda sub=sub:
                meter.read_record(sub, (), pos=1))
                for name, subs in FREEZE_SUBCLASSES.items() for sub in subs},
            'note': '保留前后原值；电量可能自然增长，冻结可能自然新增，需结合时标核对',
        }
    def snapshot(meter):
        return read_supported_event_snapshots(meter, args.positions)
    def factory(meter):
        result = meter.enter_factory()
        # enter_factory的实现负责应答验证；异常直接停止。
        return result
    latest = None
    latest_controls = None
    failed = False
    with runlog.run('6_2_clear_event_com', logdir=str(logdir)):
        try:
            with Meter(port=args.port) as meter:
                try:
                    report['factory'] = factory(meter)
                    report['baseline'] = snapshot(meter)
                    latest = report['baseline']
                    if args.mode != 'read':
                        latest_controls = controls(meter)
                    save()
                    if args.mode == 'read':
                        print('只读采集完成，未发送清零命令。', flush=True)
                        return 0
                    def stage(name, target, expected_reject=False, outside=False, timetag=True):
                        nonlocal failed, latest, latest_controls
                        factory(meter)
                        item = {'name': name, 'before': latest, 'controls_before': latest_controls}
                        report['stages'].append(item)
                        save()
                        # 清前记录读取失败时不执行破坏性命令，基线必须完整。
                        required = ('13', '15', f'{args.event:02X}')
                        if any(not item['before'][key]['count']['ok'] or
                               any(not r['ok'] for r in item['before'][key]['records'])
                               for key in required):
                            item['status'] = '未执行：关键事件基线读取失败'
                            failed = True
                            save()
                            return False
                        if outside:
                            item['exit_factory'] = meter.exit_factory()
                        call = (lambda: clear_all_events_698(meter, execute=True, timetag=timetag)) if target is None else (
                            lambda: clear_event_698(meter, target, execute=True, timetag=timetag))
                        item['operation'] = capture(call)
                        save()
                        # 总清和编程事件分项清零可能退出厂内，读取前重新进入。
                        item['factory_after'] = factory(meter)
                        item['after'] = snapshot(meter)
                        item['controls_after'] = controls(meter)
                        latest = item['after']
                        latest_controls = item['controls_after']
                        op = item['operation']
                        dar = op.get('data', {}).get('dar') if op['ok'] else None
                        if dar is None:
                            item['status'] = '未验证：无明确DAR，已读回'
                            failed = True
                        else:
                            item['status'] = '通过' if (dar != 0 if expected_reject else dar == 0) else '失败'
                            failed |= item['status'] == '失败'
                        if expected_reject:
                            item['checks'] = compare_event_clear(item['before'], item['after'], target=-1)
                        else:
                            item['checks'] = compare_event_clear(item['before'], item['after'], target=target)
                        failed |= any(c['status'] == '失败' for c in item['checks'])
                        print(name, 'DAR=', dar, item['status'], flush=True)
                        for check in item['checks']:
                            print(check, flush=True)
                        save()
                        return dar is not None and item['status'] == '通过'
                    if args.mode == 'suite':
                        for name, target, outside, tagged in (
                            ('厂外未认证总清应拒绝', None, True, True),
                            ('缺少时间标签应拒绝', args.event, False, False),
                            ('电表清零记录分项清除应拒绝', 0x13, False, True),
                            ('事件清零记录分项清除应拒绝', 0x15, False, True)):
                            stage(name, target, True, outside, tagged)
                    if args.mode in ('single', 'suite'):
                        stage('普通事件分项清零', args.event)
                    if args.mode in ('total', 'suite'):
                        stage('事件总清', None)
                finally:
                    report['exit_factory'] = capture(meter.exit_factory)
        finally:
            save()
            print('完整原始数据：', path, flush=True)
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
