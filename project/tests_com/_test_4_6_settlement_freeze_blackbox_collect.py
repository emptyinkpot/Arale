"""4-6 结算日冻结黑盒采集；只保存应答和读数，不判定测试结果。

直接运行采集13个月结算、日期设置及整点触发。
--poweroff：常规采集后准备断电；--poweroff-only：只准备断电。
--poweron 快照文件：上电后继续采集，再恢复原参数和计量芯表钟。
断电准备结束时保留测试参数和表钟，快照路径写入日志；不等待控制台输入。
修改结算日期及拨钟会产生或覆盖历史记录。
"""
import argparse
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from application import freezes, meter as clocks, operations as op
from application import services as flows
from application.meter import Meter
from common import runlog
from common.console import ensure_utf8_stdout
from meterlib.p698 import FREEZE_SUBCLASS_SETTLEMENT


SETTLEMENT_DATES = '41160200'
# 全费率数组可能分多帧返回，3秒不足以收齐一次批量读取。
BULK_READ_TIMEOUT = 6.0
# 固定触发日期；不根据当前表钟或已有历史记录推算。
MONTH_TARGETS = tuple(datetime(2027 + i // 12, i % 12 + 1, 1) for i in range(13))
HOUR_TARGETS = (datetime(2028, 2, 28, 13), datetime(2028, 3, 1, 23))
POWER_BASELINE = datetime(2031, 1, 1)
POWER_BOUNDARY = datetime(2031, 2, 1)


def show(label, result, **context):
    print(label, dict(**context, collection=result), flush=True)
    return result


def configure(meter, day, hour):
    # 与已实测的1-3保持一致：启用第1结算日，其余两个用99停用。
    value = (1, [
        (2, [(0x11, day), (0x11, hour)]),
        (2, [(0x11, 99), (0x11, 99)]),
        (2, [(0x11, 99), (0x11, 99)]),
    ])
    result = show('698设置结算日期：', flows.write_parameter(
        meter, SETTLEMENT_DATES, value), day=day, hour=hour)
    # 即使写入被拒，也单独读取实际保存值供人工核对。
    show('写入后实际结算日期：', op.operation(meter, 'read', SETTLEMENT_DATES))
    return result


def setup(meter):
    config = show('结算冻结配置及深度：', freezes.read_config(
        meter, FREEZE_SUBCLASS_SETTLEMENT))
    entries = op.decoded(config)
    oads = tuple(dict.fromkeys(oad for _, oad, _ in entries))
    metadata = show('本轮工程量倍率及单位：', op.read_metadata(meter, oads))
    print('实际采集对象：', entries, flush=True)
    print('各对象保留表端返回的总槽和全部费率槽；未返回的槽位不补零。', flush=True)
    return dict(config=config, oads=oads, metadata=metadata['data'])


def record(meter, context, stage, *, position=1, stamp=None):
    return show('结算冻结完整记录：', flows.read_freeze_all_data(
        meter, FREEZE_SUBCLASS_SETTLEMENT, position=position, stamp=stamp,
        config=context['config'], metadata=context['metadata'], timeout=BULK_READ_TIMEOUT),
        stage=stage, position=position, requested_stamp=stamp)


def current(meter, context, stage):
    # 原样保存全部返回数组，包括总槽和表端实际返回的各费率槽。
    return show('当前电量及测量量：', op.read_values(
        meter, context['oads'], metadata=context['metadata'], chip='管理芯',
        timeout=BULK_READ_TIMEOUT),
                stage=stage)


def cross(meter, context, target, stage):
    show('结算前最新记录的序号和时间：', freezes.read_record(
        meter, FREEZE_SUBCLASS_SETTLEMENT), stage=stage)
    show('拨钟跨过结算时间：', flows.cross_time(
        meter, target, before=3, after=2, chip='计量芯',
        read_chips=('计量芯', '管理芯'), energy_oads=context['oads'],
        request_timeout=BULK_READ_TIMEOUT),
        stage=stage, target=str(target))
    current(meter, context, stage + '结算后')
    record(meter, context, stage + '指定结算时间', stamp=str(target))
    record(meter, context, stage + '最新记录')
    record(meter, context, stage + '前一条记录', position=2)


def history(meter, context, stage):
    # 全部读取对象值，便于逐条核对12个结算日期及各费率电量。
    for position in range(1, 14):
        record(meter, context, stage, position=position)


def poweroff(meter, context, state, state_path):
    """先完成耗时采集，最后一次拨钟后只读两芯表钟和最新记录的序号、时间。"""
    configure(meter, 1, 0)
    cross(meter, context, POWER_BASELINE, '断电测试起始结算')
    current(meter, context, '断电准备拨钟前')
    history(meter, context, '断电准备拨钟前已有记录')
    target = POWER_BOUNDARY - timedelta(seconds=90)
    state['settlement_test'] = dict(boundary=str(POWER_BOUNDARY), target=str(target))
    flows.save_state(state_path, state)
    show('实际断电前最后一次拨钟：', clocks.set_clock(meter, target, chip='计量芯'))
    readings = {}
    for chip in ('计量芯', '管理芯'):
        readings[chip] = show('断电前表钟：', clocks.read_clock(meter, chip=chip), chip=chip)['decoded']
    latest = show('断电前最新记录的序号和时间：', freezes.read_record(
        meter, FREEZE_SUBCLASS_SETTLEMENT))
    state['settlement_test'].update(clocks=readings, latest=latest.get('decoded'),
                                    prepared_at=datetime.now().isoformat())
    flows.save_state(state_path, state)
    print('断电准备现场：', state['settlement_test'], flush=True)


def poweron(meter, state):
    """上电后先采集现场，配置和拨钟留到恢复阶段。"""
    print('对应的断电准备现场：', state['settlement_test'], flush=True)
    for chip in ('计量芯', '管理芯'):
        show('上电后表钟：', clocks.read_clock(meter, chip=chip), chip=chip)
    context = setup(meter)
    current(meter, context, '实际上电后')
    history(meter, context, '实际上电后记录')


def collect(meter, context):
    current(meter, context, '测试前')
    history(meter, context, '测试前已有记录')

    # 配置一次，连续跨13个月；每次只读序号和时标，结束后集中读完整历史。
    configure(meter, 1, 0)
    record(meter, context, '设置每月1日零点后基线')
    monthly_started = time.monotonic()
    for index, target in enumerate(MONTH_TARGETS, 1):
        crossing = show('月结算拨钟及表钟：', flows.cross_time(
            meter, target, before=3, after=2, chip='计量芯',
            read_chips=('计量芯',), quiet=True))
        latest = show('月结算最新记录的序号和时间：', freezes.read_record(
            meter, FREEZE_SUBCLASS_SETTLEMENT, pos=1))
        print('月结算触发采集：', dict(
            trigger=index, target=str(target),
            clock=crossing['data']['clock'],
            stopped=crossing['stopped'], reason=crossing['reason'],
            record=latest['decoded'], dar=latest.get('dar'),
            elapsed_seconds=round(time.monotonic() - monthly_started, 3)),
            flush=True)
    history(meter, context, '连续13个月触发后保存的记录')
    print('13次月结算及完整历史采集耗时：',
          round(time.monotonic() - monthly_started, 3), '秒', flush=True)

    # 保存每次应答及实际参数；29日只尝试写入，不用它触发冻结。
    for day in (1, 28, 29):
        configure(meter, day, 0)
    for target in HOUR_TARGETS:
        configure(meter, target.day, target.hour)
        record(meter, context, '修改结算日期后基线')
        cross(meter, context, target, f'每月{target.day}日{target.hour}时结算')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    phases = parser.add_mutually_exclusive_group()
    phases.add_argument('--poweroff', action='store_true', help='常规采集后准备断电并保存现场')
    phases.add_argument('--poweroff-only', action='store_true', help='只准备断电，不重复13个月采集')
    phases.add_argument('--poweron', type=Path, metavar='STATE_FILE', help='上电后从指定快照继续采集')
    args = parser.parse_args(argv)
    ensure_utf8_stdout()
    saved = flows.load_state(args.poweron) if args.poweron else None
    prepared = False
    with runlog.run('4_6_settlement_freeze_blackbox_collect',
                    logdir=str(Path(__file__).resolve().parent / 'log')) as log:
        print('详细日志：', log, flush=True)
        print('沿用冻结对象和深度。写结算日期、拨钟会改变冻结历史，历史无法恢复。', flush=True)
        state_path = Path(log).with_suffix('.state')
        with Meter() as meter:
            state = saved
            entered = False
            try:
                entered = op.decoded(show('进入厂内模式：', meter.enter_factory()))
                if args.poweron:
                    poweron(meter, state)
                else:
                    state = op.require(show('保存两芯表钟及结算日期：', flows.snapshot_state(
                        meter, parameters=(('管理芯', SETTLEMENT_DATES),))))['data']
                    context = setup(meter)
                    if not args.poweroff_only:
                        collect(meter, context)
                    if args.poweroff or args.poweroff_only:
                        poweroff(meter, context, state, state_path)
                        prepared = True
            finally:
                try:
                    if state is not None and not prepared:
                        show('恢复结算日期及计量芯表钟：', flows.restore_state(
                            meter, state, chips=('计量芯',)))
                        show('结束时结算日期：', op.operation(meter, 'read', SETTLEMENT_DATES))
                        show('结束时冻结配置：', freezes.read_config(meter, FREEZE_SUBCLASS_SETTLEMENT))
                        for chip in ('计量芯', '管理芯'):
                            show('结束时表钟：', clocks.read_clock(meter, chip=chip), chip=chip)
                finally:
                    if entered:
                        show('退出厂内模式：', meter.exit_factory())
        if prepared:
            print('断电准备完成，串口已释放。结算边界：', str(POWER_BOUNDARY), flush=True)
            print('上电采集使用的快照：', state_path, flush=True)


if __name__ == '__main__':
    main()
