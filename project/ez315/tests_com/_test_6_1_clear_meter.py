"""6-1：进入厂内，执行一次698明文电表清零，采集清前清后数据。"""
import argparse
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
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
                    runlog.step('采集清零前电量/事件/冻结基线', '双芯全量证据')
                    report['before'] = flows.collect_clear_evidence(meter)
                    runlog.emit('result', data=report, channel='B')
                    runlog.step('采集清零前电量/事件/冻结基线', '完成', status='fail' if report['before'].get('stopped') else 'ok')
                    if args.after_power_cycle:
                        runlog.step('掉电上电后核对模式', '仅采集不发清零命令', status='ok')
                        runlog.emit("text", '已采集重新上电后的数据，本次不发送清零命令。', flush=True, channel='B')
                        return 0
                    runlog.step('发送 698 明文电表清零命令', '43000300')
                    report['timetag'] = flows.read_timetag(meter)
                    runlog.emit('result', data=report, channel='B')
                    operations.require(report['timetag'])
                    report['operation'] = capture(lambda: clearing.clear_meter(
                        meter, execute=True, timetag=report['timetag']['data']))
                    runlog.emit('result', data=report, channel='B')
                    op_ok = report['operation'].get('ok') and not operations.failed(report['operation'].get('data') or {})
                    runlog.step('发送 698 明文电表清零命令', f"DAR={(report['operation'].get('data') or {}).get('dar')}" if report['operation'].get('ok') else report['operation'].get('message', '异常'), status='ok' if op_ok else 'fail')
                    runlog.emit("text", '清零实际应答：', report['operation'], flush=True, channel='B')
                    # 清零可能重置厂内状态；重新进入后读取，超时也不重发清零。
                    report['enter_factory_after'] = meter.enter_factory()
                    runlog.emit('result', data=report, channel='B')
                    operations.require(report['enter_factory_after'])
                    runlog.step('采集清零后证据并比对电量差', '双芯清零后抄读')
                    report['after'] = flows.collect_clear_evidence(meter)
                    after_energy = report['after']['data']['energy']
                    before_energy = report['before']['data']['energy']
                    report['energy_difference'] = {
                        chip: energy.energy_difference(before_energy.get(chip, []), after_energy.get(chip, []))
                        for chip in dict.fromkeys([*before_energy, *after_energy])}
                    for chip, rows in report['energy_difference'].items():
                        runlog.emit("text", chip, rows, flush=True, channel='B')
                    m_map = {str(r.get('oi')): r for r in report['energy_difference'].get('管理芯', []) if r.get('slot') in (0, 1, None)}
                    j_map = {str(r.get('oi')): r for r in report['energy_difference'].get('计量芯', []) if r.get('slot') in (0, 1, None)}
                    for oi in dict.fromkeys([*m_map, *j_map]):
                        mr, jr = m_map.get(oi) or {}, j_map.get(oi) or {}
                        mb, ma = (mr.get('before') or {}).get('energy_4', '-'), (mr.get('after') or {}).get('energy_4', '-')
                        jb, ja = (jr.get('before') or {}).get('energy_4', '-'), (jr.get('after') or {}).get('energy_4', '-')
                        z_ok = str(ma) in ('0', '0.0', '0.0000') and str(ja) in ('0', '0.0', '0.0000')
                        runlog.sheet('energy', oi, {'manage': f'{mb} → {ma}', 'meter': f'{jb} → {ja}', 'zeroed': '双芯已归零' if z_ok else '未完全归零'}, status='ok' if z_ok else 'warn')
                    b_dem = (report['before'].get('data') or {}).get('demand') or {}
                    a_dem = (report['after'].get('data') or {}).get('demand') or {}
                    runlog.sheet('check', 'demand', {'before': f'{len(b_dem)} 项', 'after': f'{len(a_dem)} 项'}, status='ok')
                    runlog.step('采集清零后证据并比对电量差', '完成', status='fail' if report['after'].get('stopped') else 'ok')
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
