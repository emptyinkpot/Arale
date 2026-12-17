"""6-2事件清零原始数据采集，不生成测试结论；默认只读。"""
import argparse
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from application import operations as app_ops, freezes as app_freezes
from application import services as app_flows
from application.meter import Meter
from application.events import read_event_snapshots, clear_all_events, clear_event
from application.events import event_difference
from application.result import capture
from common import runlog


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port')
    parser.add_argument('--mode', choices=('read', 'single', 'total', 'suite'), default='read')
    parser.add_argument('--event', type=lambda s: int(s, 16), default=0x05,
                        help='分项事件编码，十六进制，默认05过流')
    parser.add_argument('--positions', type=int, choices=range(1, 11), default=10)
    args = parser.parse_args(argv)
    if not 0 <= args.event <= 255 or args.event in (0x13, 0x15):
        parser.error('--event应选择普通事件；保护对象由suite模式单独采集')
    logdir = Path(__file__).parent / 'log'
    logdir.mkdir(exist_ok=True)
    path = logdir / ('6_2_clear_event_com_' + datetime.now().strftime('%Y%m%d_%H%M%S') + '.json')
    report = {'mode': args.mode, 'event': args.event, 'collection_only': True, 'stages': [], 'not_collected': [
        '厂外合法加密及MAC认证成功清零', '断电保存',
        '事件清零历史的断电保留']}
    def controls(meter):
        from application.objects import BASIC_ENERGY_OADS, FREEZE_SUBCLASSES
        return {
            'energy': capture(lambda: app_ops.read_values(meter, BASIC_ENERGY_OADS)),
            'freezes': {sub: capture(lambda sub=sub:
                app_freezes.read_record(meter, sub, (), pos=1))
                for sub in FREEZE_SUBCLASSES},
            'note': '保留前后原值；电量可能自然增长，冻结可能自然新增，需结合时标核对',
        }
    def snapshot(meter):
        return read_event_snapshots(meter, positions=args.positions)
    def factory(meter):
        result = meter.enter_factory()
        app_ops.require(app_flows.observe(result))
        # enter_factory的实现负责应答验证；异常直接停止。
        return result
    latest = None
    latest_controls = None
    with runlog.execute('6_2_clear_event_com', logdir=str(logdir),
                    result_json=True, result_path=path):
        try:
            with Meter(port=args.port) as meter:
                try:
                    report['factory'] = factory(meter)
                    runlog.step('读取清零前全量事件快照', f'模式 {args.mode} · 深度 {args.positions}')
                    report['baseline'] = snapshot(meter)
                    latest = report['baseline']
                    if args.mode != 'read':
                        latest_controls = controls(meter)
                    runlog.emit('result', data=report, channel='B')
                    runlog.step('读取清零前全量事件快照', '完成', status='ok')
                    if args.mode == 'read':
                        runlog.step('只读采集完成', '未发送清零命令', status='ok')
                        runlog.emit("text", '只读采集完成，未发送清零命令。', flush=True, channel='B')
                        return 0
                    def stage(name, target, outside=False, tagged=True):
                        nonlocal latest, latest_controls
                        runlog.step(f'执行事件清零场景: {name}', '总清' if target is None else f'事件 0x{target:02X}')
                        factory(meter)
                        item = {'name': name, 'before': latest, 'controls_before': latest_controls}
                        report['stages'].append(item)
                        runlog.emit('result', data=report, channel='B')
                        item['target'] = target
                        item['factory_state'] = 'outside' if outside else 'inside'
                        timetag = None
                        if tagged:
                            item['time_source'] = app_flows.read_timetag(meter)
                            runlog.emit('result', data=report, channel='B')
                            if item['time_source']['stopped']:
                                item.update(executed=False, reason=item['time_source']['reason'])
                                runlog.emit('result', data=report, channel='B')
                                runlog.step(f'执行事件清零场景: {name}', item['reason'] or '时间标签失败', status='fail')
                                return item
                            timetag = item['time_source']['data']
                        item['timetag'] = timetag
                        if outside:
                            item['exit_factory'] = capture(meter.exit_factory)
                            if (not item['exit_factory']['ok'] or
                                    app_ops.failed(item['exit_factory']['data']) or
                                    item['exit_factory']['data']['decoded'] is not True):
                                item.update(executed=False, reason='退出厂内未确认，未发送厂外命令')
                                runlog.emit('result', data=report, channel='B')
                                runlog.step(f'执行事件清零场景: {name}', item['reason'], status='fail')
                                return item
                        call = (lambda: clear_all_events(meter, execute=True, timetag=timetag)) if target is None else (
                            lambda: clear_event(meter, target, execute=True, timetag=timetag))
                        item['executed'] = True
                        item['operation'] = capture(call)
                        runlog.emit('result', data=report, channel='B')
                        # 总清和编程事件分项清零可能退出厂内，读取前重新进入。
                        item['factory_after'] = factory(meter)
                        item['after'] = snapshot(meter)
                        item['controls_after'] = controls(meter)
                        latest = item['after']
                        latest_controls = item['controls_after']
                        op = item['operation']
                        dar = op.get('data', {}).get('dar') if op['ok'] else None
                        item['difference'] = event_difference(item['before'], item['after'])
                        diff_d = item['difference'] if isinstance(item['difference'], dict) else {}
                        chg_cnt = sum(1 for v in diff_d.values() if isinstance(v, dict) and v.get('changed'))
                        def _ev_cnt(snap, code_hex):
                            ev = ((snap or {}).get('data') or {}).get(code_hex) or {}
                            c = ((ev.get('data') or ev).get('count') or {}).get('decoded')
                            return c[1] if isinstance(c, (list, tuple)) and len(c) == 2 else c
                        t_hex = f'{target:02X}' if target is not None else None
                        t_b, t_a = (_ev_cnt(item['before'], t_hex), _ev_cnt(item['after'], t_hex)) if t_hex else ('-', '-')
                        c15_b, c15_a = _ev_cnt(item['before'], '15'), _ev_cnt(item['after'], '15')
                        must_reject = outside or (not tagged) or target in (0x13, 0x15)
                        st_ok = (dar not in (0, None) and chg_cnt == 0) if must_reject else (dar in (0, None))
                        runlog.sheet('stages', name, {
                            'guard': f"{'厂外' if outside else '厂内'} / {'有标签' if tagged else '无标签'}",
                            'omd': '43000500' if target is None else f'30{target:02X}0100',
                            'dar': f'DAR={dar}' if dar is not None else 'ERR',
                            'target_chg': f'{t_b} → {t_a}' if t_hex else '全量事件',
                            'c3015': f'{c15_b} → {c15_a}',
                            'changed': str(chg_cnt),
                            'ctrl_ok': '电量/冻结已复读',
                        }, status='ok' if st_ok else 'fail', create=True)
                        runlog.emit("text", name, 'DAR=', dar, flush=True, channel='B')
                        runlog.emit('result', data=report, channel='B')
                        runlog.step(f'执行事件清零场景: {name}', f'DAR={dar}', status='ok' if op['ok'] else 'fail')
                        return item
                    if args.mode == 'suite':
                        for name, target, outside, tagged in (
                            ('厂外未认证总清', None, True, True),
                            ('厂外未认证分项清零', args.event, True, True),
                            ('厂内缺少时间标签分项清零', args.event, False, False),
                            ('电表清零记录分项清零', 0x13, False, True),
                            ('事件清零记录分项清零', 0x15, False, True)):
                            stage(name, target, outside, tagged)
                    if args.mode in ('single', 'suite'):
                        stage('普通事件分项清零', args.event)
                    if args.mode in ('total', 'suite'):
                        stage('事件总清', None)
                finally:
                    report['exit_factory'] = capture(meter.exit_factory)
        except (Exception, KeyboardInterrupt) as exc:
            report['error'] = dict(type=type(exc).__name__, message=str(exc))
            runlog.emit("text", '采集中断：', report['error'], flush=True, channel='B')
            return 130 if isinstance(exc, KeyboardInterrupt) else 1
        finally:
            runlog.emit('result', data=report, channel='B')
            runlog.emit("text", '完整原始数据：', path, flush=True, channel='B')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
