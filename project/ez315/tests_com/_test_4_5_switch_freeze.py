"""4-5 时区/时段切换冻结黑盒采集：触发约定切套并采集 50080200 / 50090200 记录。"""
import argparse
from datetime import datetime, timedelta
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from application import freezes, meter as clocks, objects, operations as op, services as flows
from application.meter import Meter
from application.result import capture
from common import runlog

BULK_TIMEOUT = 6.0  # 全费率数组分帧较长，放宽超时


def _read_context(meter, subclass, timeout):
    cfg = flows.observe(freezes.read_config(meter, subclass, timeout=timeout))
    entries = op.decoded(cfg) if not op.failed(cfg) else []
    oads = tuple(dict.fromkeys(oad for _, oad, _ in (entries or [])))
    meta = flows.observe(op.read_metadata(meter, oads, timeout=timeout)) if oads else {'data': {}}
    return dict(subclass=subclass, config=cfg, oads=oads, metadata=meta.get('data') or {})


def _read_records(meter, ctx, positions, stamp=None, timeout=BULK_TIMEOUT):
    out = {}
    if stamp is not None:
        out['by_stamp'] = flows.observe(flows.read_freeze_all_data(
            meter, ctx['subclass'], stamp=stamp, config=ctx['config'],
            metadata=ctx['metadata'], timeout=timeout))
    for pos in positions:
        out[f'pos_{pos}'] = flows.observe(flows.read_freeze_all_data(
            meter, ctx['subclass'], position=pos, config=ctx['config'],
            metadata=ctx['metadata'], timeout=timeout))
    return out


def _sync_zone_backup(meter, timeout):
    cur = op.require(flows.observe(op.operation(meter, 'read', objects.OAD_ZONE_CURRENT, timeout=timeout)))
    return op.require(flows.observe(flows.write_parameter(meter, objects.OAD_ZONE_BACKUP, cur['raw'], timeout=timeout)))


def _sync_day_backup(meter, timeout):
    rows = []
    for cur_oad, bak_oad in zip(objects.DAY_CURRENT, objects.DAY_BACKUP):
        cur = op.require(flows.observe(op.operation(meter, 'read', cur_oad, timeout=timeout)))
        rows.append(op.require(flows.observe(flows.write_parameter(meter, bak_oad, cur['raw'], timeout=timeout))))
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', help='指定串口（默认自动探测）')
    parser.add_argument('--baud', type=int, default=9600, help='串口波特率，默认9600')
    parser.add_argument('--timeout', type=float, default=BULK_TIMEOUT, help='单次通信超时秒数')
    parser.add_argument('--rounds', type=int, default=1, help='切换轮数，3轮可验证最近2条循环覆盖')
    parser.add_argument('--no-probe', action='store_true', help='跳过打开串口前的自动探活')
    parser.add_argument('--output', type=Path, help='结果 JSON 路径')
    args = parser.parse_args(argv)
    if args.rounds < 1 or args.timeout <= 0 or args.baud <= 0:
        parser.error('轮数、超时与波特率必须大于0')

    logdir = Path(__file__).resolve().parent / 'log'
    logdir.mkdir(exist_ok=True)
    output = args.output or logdir / f'4_5_switch_freeze_{datetime.now():%Y%m%d_%H%M%S}.json'
    report = dict(project='4-5', title='时区/时段切换冻结', started=datetime.now().isoformat(),
                  rounds=[], collection_only=True)
    error = None

    with runlog.execute('4_5_switch_freeze_com', logdir=str(logdir),
                        result_json=True, result_path=output) as logpath:
        report['log'] = logpath
        runlog.emit('text', '详细日志：', logpath, flush=True, channel='B')
        with Meter(port=args.port, baud=args.baud, probe=not args.no_probe) as meter:
            state, entered = None, False
            try:
                enter = flows.observe(meter.enter_factory(timeout=args.timeout))
                entered = op.decoded(enter) is True
                if not entered:
                    raise RuntimeError('未确认进入厂内模式，停止切换冻结采集')
                snap = op.require(flows.observe(flows.snapshot_rate_config(
                    meter, full_slots=True, full_period_count=14, full_config=True, timeout=args.timeout)))
                state = snap['data']
                runlog.step('读取切换冻结配置与基线记录', '50080300 / 50090300')
                ctx_zone = _read_context(meter, objects.FREEZE_SUBCLASS_ZONE_SWITCH, args.timeout)
                ctx_period = _read_context(meter, objects.FREEZE_SUBCLASS_PERIOD_SWITCH, args.timeout)
                report['baseline'] = dict(
                    zone_config=ctx_zone['config'],
                    period_config=ctx_period['config'],
                    zone_records=_read_records(meter, ctx_zone, (1, 2, 3), timeout=args.timeout),
                    period_records=_read_records(meter, ctx_period, (1, 2, 3), timeout=args.timeout),
                )
                runlog.step('读取切换冻结配置与基线记录', f"时区 {len(ctx_zone['oads'])} 项 / 时段 {len(ctx_period['oads'])} 项", status='ok')
                runlog.emit('result', data=report, channel='B')

                for idx in range(1, args.rounds + 1):
                    item = dict(round=idx)
                    report['rounds'].append(item)
                    runlog.step(f'第 {idx}/{args.rounds} 轮年时区切换冻结 (50080200)', '写备用表并跨切套点')
                    item['zone_backup'] = _sync_zone_backup(meter, args.timeout)
                    clk_z = op.require(flows.observe(clocks.read_clock(meter, chip='管理芯', timeout=args.timeout)))
                    z_boundary = datetime.fromisoformat(clk_z['decoded']).replace(second=0) + timedelta(minutes=2)
                    item['zone_boundary'] = str(z_boundary)
                    item['zone_activate'] = flows.observe(flows.activate_zone_table(
                        meter, z_boundary, before=10, after=5, request_timeout=args.timeout))
                    item['zone_current'] = flows.observe(op.read_values(
                        meter, ctx_zone['oads'], metadata=ctx_zone['metadata'], timeout=args.timeout)) if ctx_zone['oads'] else None
                    item['zone_records'] = _read_records(meter, ctx_zone, (1, 2, 3), stamp=str(z_boundary), timeout=args.timeout)
                    z_bad = bool(item['zone_activate'].get('stopped') or item['zone_records']['by_stamp'].get('stopped'))
                    runlog.step(f'第 {idx}/{args.rounds} 轮年时区切换冻结 (50080200)', str(z_boundary), status='fail' if z_bad else 'ok')

                    runlog.step(f'第 {idx}/{args.rounds} 轮日时段切换冻结 (50090200)', '写备用表并跨切套点')
                    item['day_backup'] = _sync_day_backup(meter, args.timeout)
                    clk_p = op.require(flows.observe(clocks.read_clock(meter, chip='管理芯', timeout=args.timeout)))
                    p_boundary = datetime.fromisoformat(clk_p['decoded']).replace(second=0) + timedelta(minutes=2)
                    item['period_boundary'] = str(p_boundary)
                    item['period_activate'] = flows.observe(flows.activate_day_tables(
                        meter, p_boundary, before=10, after=5, request_timeout=args.timeout))
                    item['period_current'] = flows.observe(op.read_values(
                        meter, ctx_period['oads'], metadata=ctx_period['metadata'], timeout=args.timeout)) if ctx_period['oads'] else None
                    item['period_records'] = _read_records(meter, ctx_period, (1, 2, 3), stamp=str(p_boundary), timeout=args.timeout)
                    p_bad = bool(item['period_activate'].get('stopped') or item['period_records']['by_stamp'].get('stopped'))
                    runlog.step(f'第 {idx}/{args.rounds} 轮日时段切换冻结 (50090200)', str(p_boundary), status='fail' if p_bad else 'ok')
                    runlog.emit('result', data=report, channel='B')
                    if z_bad or p_bad:
                        error = dict(type='RuntimeError', message=f'第 {idx} 轮切换冻结采集未完整通过')
            except (Exception, KeyboardInterrupt) as exc:
                error = report['error'] = dict(type=type(exc).__name__, message=str(exc))
                runlog.emit('text', '采集中断：', error, flush=True, channel='B')
            finally:
                try:
                    if state is not None:
                        report['restore'] = capture(lambda: flows.observe(
                            flows.restore_rate_config(meter, state, request_timeout=args.timeout)))
                finally:
                    if entered:
                        report['exit_factory'] = capture(lambda: flows.observe(meter.exit_factory(timeout=args.timeout)))
                report['finished'] = datetime.now().isoformat()
                runlog.emit('result', data=report, channel='B')
                runlog.emit('text', f'采集文件：{output}', flush=True, channel='B')
    return (130 if error['type'] == 'KeyboardInterrupt' else 1) if error else 0


if __name__ == '__main__':
    raise SystemExit(main())
