"""4-8 月冻结黑盒采集：沿用 50060300 配置，拨钟跨月末零点采集 50060200 记录。"""
import argparse
from datetime import datetime
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from application import freezes, meter as clocks, objects, operations as op, services as flows
from application.meter import Meter
from application.result import capture
from common import runlog

BULK_TIMEOUT = 6.0  # 全费率数组分帧较长，放宽超时
START_YEAR = 2028
START_MONTH = 4  # 固定起始跨月目标 2028-04-01 00:00:00


def _month_targets(rounds):
    return [datetime(START_YEAR + (START_MONTH - 1 + i) // 12,
                     (START_MONTH - 1 + i) % 12 + 1, 1) for i in range(rounds)]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', help='指定串口（默认自动探测）')
    parser.add_argument('--baud', type=int, default=9600, help='串口波特率，默认9600')
    parser.add_argument('--timeout', type=float, default=BULK_TIMEOUT, help='单次通信超时秒数')
    parser.add_argument('--rounds', type=int, default=2, help='连续跨月末轮数，默认2轮')
    parser.add_argument('--no-probe', action='store_true', help='跳过打开串口前的自动探活')
    parser.add_argument('--output', type=Path, help='结果 JSON 路径')
    args = parser.parse_args(argv)
    if args.rounds < 1 or args.timeout <= 0 or args.baud <= 0:
        parser.error('轮数、超时与波特率必须大于0')

    logdir = Path(__file__).resolve().parent / 'log'
    logdir.mkdir(exist_ok=True)
    output = args.output or logdir / f'4_8_month_freeze_{datetime.now():%Y%m%d_%H%M%S}.json'
    report = dict(project='4-8', title='月冻结', started=datetime.now().isoformat(),
                  rounds=[], collection_only=True)
    error = None

    with runlog.execute('4_8_month_freeze_com', logdir=str(logdir),
                        result_json=True, result_path=output) as logpath:
        report['log'] = logpath
        runlog.emit('text', '详细日志：', logpath, flush=True, channel='B')
        with Meter(port=args.port, baud=args.baud, probe=not args.no_probe) as meter:
            state, entered = None, False
            try:
                enter = flows.observe(meter.enter_factory(timeout=args.timeout))
                entered = op.decoded(enter) is True
                if not entered:
                    raise RuntimeError('未确认进入厂内模式，停止月冻结采集')
                snap = op.require(flows.observe(flows.snapshot_state(
                    meter, chips=('计量芯', '管理芯'), timeout=args.timeout)))
                state = snap['data']

                runlog.step('读取月冻结配置与历史记录', '50060300 / 50060200')
                config = flows.observe(freezes.read_config(
                    meter, objects.FREEZE_SUBCLASS_MONTH, timeout=args.timeout))
                entries = op.decoded(config) if not op.failed(config) else []
                oads = tuple(dict.fromkeys(oad for _, oad, _ in (entries or [])))
                meta = flows.observe(op.read_metadata(meter, oads, timeout=args.timeout)) if oads else {'data': {}}
                metadata = meta.get('data') or {}
                baseline_records = {
                    f'pos_{pos}': flows.observe(flows.read_freeze_all_data(
                        meter, objects.FREEZE_SUBCLASS_MONTH, position=pos,
                        config=config, metadata=metadata, timeout=args.timeout))
                    for pos in (1, 2, 3)
                }
                report['baseline'] = dict(config=config, oads=oads, records=baseline_records)
                runlog.step('读取月冻结配置与历史记录', f'配置 {len(oads)} 项对象', status='ok')
                runlog.emit('result', data=report, channel='B')

                targets = _month_targets(args.rounds)
                for idx, boundary in enumerate(targets, 1):
                    stamp = str(boundary)
                    runlog.step(f'月冻结跨月采集 ({idx}/{len(targets)})', stamp)
                    crossed = flows.observe(flows.cross_time(
                        meter, boundary, before=15, after=5, chip='计量芯',
                        read_chips=('计量芯', '管理芯'), energy_oads=oads,
                        request_timeout=args.timeout))
                    current = flows.observe(op.read_values(
                        meter, oads, metadata=metadata, chip='管理芯', timeout=args.timeout)) if oads else None
                    frozen = flows.observe(flows.read_freeze_all_data(
                        meter, objects.FREEZE_SUBCLASS_MONTH, stamp=stamp,
                        config=config, metadata=metadata, timeout=args.timeout))
                    latest = flows.observe(flows.read_freeze_all_data(
                        meter, objects.FREEZE_SUBCLASS_MONTH, position=1,
                        config=config, metadata=metadata, timeout=args.timeout))
                    item = dict(round=idx, target=stamp, crossed=crossed, current=current,
                                frozen=frozen, latest=latest)
                    report['rounds'].append(item)
                    bad = bool(crossed.get('stopped') or frozen.get('stopped'))
                    runlog.step(f'月冻结跨月采集 ({idx}/{len(targets)})', stamp, status='fail' if bad else 'ok')
                    runlog.emit('result', data=report, channel='B')
                    if bad:
                        error = dict(type='RuntimeError', message=f'第 {idx} 轮月冻结({stamp})采集未完整通过')
            except (Exception, KeyboardInterrupt) as exc:
                error = report['error'] = dict(type=type(exc).__name__, message=str(exc))
                runlog.emit('text', '采集中断：', error, flush=True, channel='B')
            finally:
                try:
                    if state is not None:
                        report['restore'] = capture(lambda: flows.observe(
                            flows.restore_state(meter, state, timeout=args.timeout)))
                        report['clocks_after'] = {
                            chip: capture(lambda c=chip: flows.observe(clocks.read_clock(meter, chip=c, timeout=args.timeout)))
                            for chip in ('计量芯', '管理芯')
                        }
                        report['config_after'] = capture(lambda: flows.observe(
                            freezes.read_config(meter, objects.FREEZE_SUBCLASS_MONTH, timeout=args.timeout)))
                finally:
                    if entered:
                        report['exit_factory'] = capture(lambda: flows.observe(meter.exit_factory(timeout=args.timeout)))
                report['finished'] = datetime.now().isoformat()
                runlog.emit('result', data=report, channel='B')
                runlog.emit('text', f'采集文件：{output}', flush=True, channel='B')
    return (130 if error['type'] == 'KeyboardInterrupt' else 1) if error else 0


if __name__ == '__main__':
    raise SystemExit(main())
