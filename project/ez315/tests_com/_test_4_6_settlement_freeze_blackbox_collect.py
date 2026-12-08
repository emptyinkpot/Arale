"""4-6 结算日冻结黑盒采集；按固定顺序完成采集和断电补冻观察。"""
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from application import freezes, meter as clocks, operations as op
from application import services as flows
from application.meter import Meter
from application.objects import FREEZE_SUBCLASS_SETTLEMENT
from common import runlog


SETTLEMENT_DATES = '41160200'
# 全费率数组可能分多帧返回，3秒不足以收齐一次批量读取。
BULK_READ_TIMEOUT = 6.0
# 固定触发日期；不根据当前表钟或已有历史记录推算。
HOUR_TARGETS = (datetime(2028, 2, 28, 13), datetime(2028, 3, 1, 23))
POWER_BASELINE = datetime(2031, 1, 1)
POWER_MISSED_SETTLEMENTS = tuple(
    datetime(2031 + i // 12, i % 12 + 1, 1) for i in range(1, 13))
POWER_OFF_TIME = POWER_MISSED_SETTLEMENTS[0] - timedelta(seconds=90)
POWER_ON_TIME = POWER_MISSED_SETTLEMENTS[-1] + timedelta(seconds=5)


def show(label, result, **context):
    runlog.emit('text', message=f'{label} {dict(**context, collection=result)}', channel='A')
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
    runlog.emit('text', message=f'实际采集对象： {entries}', channel='B')
    runlog.emit('text', message='各对象保留表端返回的总槽和全部费率槽；未返回的槽位不补零。', channel='B')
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


def poweroff(meter, context):
    """先完成耗时采集，最后一次拨钟后只读两芯表钟和最新记录的序号、时间。"""
    runlog.step('断电补冻准备与人工断电等待', f'目标 {POWER_OFF_TIME} -> {POWER_ON_TIME}')
    configure(meter, 1, 0)
    cross(meter, context, POWER_BASELINE, '断电测试起始结算')
    current(meter, context, '断电准备拨钟前')
    history(meter, context, '断电准备拨钟前已有记录')
    target = POWER_OFF_TIME
    show('实际断电前最后一次拨钟：', clocks.set_clock(meter, target, chip='计量芯'))
    readings = {}
    for chip in ('计量芯', '管理芯'):
        readings[chip] = show('断电前表钟：', clocks.read_clock(meter, chip=chip), chip=chip)['decoded']
    latest = show('断电前最新记录的序号和时间：', freezes.read_record(
        meter, FREEZE_SUBCLASS_SETTLEMENT))
    runlog.emit('text', message='断电准备现场： ' + str(dict(
          missed_settlements=[str(stamp) for stamp in POWER_MISSED_SETTLEMENTS],
          expected_count=len(POWER_MISSED_SETTLEMENTS), power_on_time=str(POWER_ON_TIME), target=str(target),
          clocks=readings, latest=latest.get('decoded'))), channel='B')
    meter.close()
    runlog.emit('text', message=(
        f'本次断电须错过12个结算日：{POWER_MISSED_SETTLEMENTS[0]} 至 '
        f'{POWER_MISSED_SETTLEMENTS[-1]}，每月1日零点，共12次。'
        '现有串口接口无法在断电期间拨钟，实际等待约11个月；'
        '上电后拨钟的记录不能作为本次停电补冻的证据。'), channel='B')
    runlog.emit('text', message=(
        f'断电前表钟目标为 {target}；断开电表电源，待断电期间表钟走到 '
        f'{POWER_ON_TIME} 后恢复供电；完成后按回车继续：'), channel='B', end='')
    input()
    meter.open()
    res = op.decoded(show('重新进入厂内模式：', meter.enter_factory()))
    runlog.step('断电补冻准备与人工断电等待', '已重新上电并进厂' if res is True else '重新进厂失败', status='ok' if res is True else 'fail')
    return res


def poweron(meter):
    """同一进程重新连接后采集连续错过12个结算日的补冻记录。"""
    runlog.step('上电后采集 12 个结算日补冻记录', '位置 1..13')
    runlog.emit('text', message='本次应补的12个结算时间： ' + str(
        [str(stamp) for stamp in POWER_MISSED_SETTLEMENTS]), channel='B')
    for chip in ('计量芯', '管理芯'):
        show('上电后表钟：', clocks.read_clock(meter, chip=chip), chip=chip)
    context = setup(meter)
    current(meter, context, '实际上电后')
    history(meter, context, '停电错过12个结算日后的记录（最新12条及再往前一条）')
    runlog.step('上电后采集 12 个结算日补冻记录', '完成', status='ok')


def collect(meter, context):
    runlog.step('采集测试前基线与结算日参数探测', '测试日 1/28/29')
    current(meter, context, '测试前')
    history(meter, context, '测试前已有记录')

    # 保存每次应答及实际参数；29日只尝试写入，不用它触发冻结。
    for day in (1, 28, 29):
        configure(meter, day, 0)
    runlog.step('采集测试前基线与结算日参数探测', '完成', status='ok')
    for target in HOUR_TARGETS:
        runlog.step(f'结算日跨界采集 ({target.day}日{target.hour}时)', str(target))
        configure(meter, target.day, target.hour)
        record(meter, context, '修改结算日期后基线')
        cross(meter, context, target, f'每月{target.day}日{target.hour}时结算')
        runlog.step(f'结算日跨界采集 ({target.day}日{target.hour}时)', '完成', status='ok')


def main():
    def run(log):
        runlog.emit('text', message=f'详细日志： {log}', channel='B')
        runlog.emit('text', message='沿用冻结对象和深度。写结算日期、拨钟会改变冻结历史，历史无法恢复。', channel='B')
        with Meter() as meter:
            state = None
            entered = False
            try:
                entered = op.decoded(show('进入厂内模式：', meter.enter_factory())) is True
                if not entered:
                    return 1
                state = op.require(show('保存两芯表钟及结算日期：', flows.snapshot_state(
                    meter, parameters=(('管理芯', SETTLEMENT_DATES),))))['data']
                runlog.step('读取结算冻结配置与元数据', '50050300')
                context = setup(meter)
                runlog.step('读取结算冻结配置与元数据', f"共 {len(context['oads'])} 项对象", status='ok')
                collect(meter, context)
                entered = False
                entered = poweroff(meter, context) is True
                if not entered:
                    return 1
                poweron(meter)
                return 0
            finally:
                try:
                    if state is not None:
                        show('恢复结算日期及计量芯表钟：', flows.restore_state(
                            meter, state, chips=('计量芯',)))
                        show('结束时结算日期：', op.operation(meter, 'read', SETTLEMENT_DATES))
                        show('结束时冻结配置：', freezes.read_config(meter, FREEZE_SUBCLASS_SETTLEMENT))
                        for chip in ('计量芯', '管理芯'):
                            show('结束时表钟：', clocks.read_clock(meter, chip=chip), chip=chip)
                finally:
                    if entered:
                        show('退出厂内模式：', meter.exit_factory())
    return runlog.execute(
        '4_6_settlement_freeze_blackbox_collect', run,
        logdir=str(Path(__file__).resolve().parent / 'log'))


if __name__ == '__main__':
    raise SystemExit(main() or 0)
