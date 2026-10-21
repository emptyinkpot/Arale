"""4-4 日冻结黑盒数据采集：沿用配置，拨钟跨零点，不自动判定。"""
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from application import freezes, meter as clocks, operations as op
from application import services as flows
from application.meter import Meter
from common import runlog
from common.console import ensure_utf8_stdout
from meterlib.p698 import FREEZE_SUBCLASS_DAY


# 固定目标，不根据当前表钟或已有记录推算。
TARGETS = (
    ('普通跨日', datetime(2027, 3, 16)),
    ('跨月', datetime(2027, 4, 1)),
    ('跨年', datetime(2028, 1, 1)),
)


def collect_current(meter, oads, stage):
    """按日冻结配置读取当前值；保留数组中的总槽及全部费率槽。"""
    result = flows.observe(op.read_values(meter, oads, chip='管理芯'))
    print('当前值采集：', dict(stage=stage, collection=result), flush=True)
    return result


def collect_record(meter, stage, *, position=1, stamp=None):
    result = flows.observe(flows.read_freeze_all_data(
        meter, FREEZE_SUBCLASS_DAY, position=position, stamp=stamp))
    print('日冻结采集：', dict(stage=stage, position=position,
                             requested_stamp=stamp, collection=result), flush=True)
    return result


def collect(meter):
    config = flows.observe(freezes.read_config(meter, FREEZE_SUBCLASS_DAY))
    print('日冻结原配置：', config, flush=True)
    entries = op.decoded(config)
    oads = tuple(dict.fromkeys(oad for _, oad, _ in entries))
    print('日冻结对象及配置深度：', entries, flush=True)
    for position in (1, 2, 3):
        collect_record(meter, '触发前已有记录', position=position)

    for index, (name, boundary) in enumerate(TARGETS, 1):
        stamp = str(boundary)
        print('固定触发目标：', dict(trigger=index, scenario=name,
                                   boundary=stamp), flush=True)
        # 与1-3一致，通过计量芯校时并读取两芯表钟，等待自然跨界。
        crossed = flows.observe(flows.cross_time(
            meter, boundary, before=30, after=5, chip='计量芯',
            read_chips=('计量芯', '管理芯'), energy_oads=oads))
        print('零点跨界采集：', dict(trigger=index, scenario=name,
                                   collection=crossed), flush=True)
        current = collect_current(meter, oads, name + '零点后')
        frozen = collect_record(meter, name + '目标零点记录', stamp=stamp)
        print('本次冻结采集数据：', dict(
            trigger=index, scenario=name, target=stamp,
            current=current, frozen=frozen), flush=True)
        for position in (1, 2):
            collect_record(meter, name + '后最近记录', position=position)


def main():
    ensure_utf8_stdout()
    with runlog.run('4_4_day_freeze_blackbox_collect',
                    logdir=str(Path(__file__).resolve().parent / 'log')) as log:
        print('详细日志：', log, flush=True)
        print('沿用日冻结对象、周期及深度；拨钟会新增冻结记录。', flush=True)
        print('未测项目：365天存满及覆盖、实际停电后的最近7天补冻。', flush=True)
        with Meter() as meter:
            state = None
            entered = False
            try:
                entered = op.decoded(flows.observe(meter.enter_factory()))
                state = op.require(flows.observe(flows.snapshot_state(meter)) )['data']
                collect(meter)
            finally:
                try:
                    if state is not None:
                        print('恢复两芯表钟：', flows.observe(
                            flows.restore_state(meter, state)), flush=True)
                        for chip in ('计量芯', '管理芯'):
                            print('恢复后表钟：', chip, flows.observe(
                                clocks.read_clock(meter, chip=chip)), flush=True)
                        print('结束时日冻结配置：', flows.observe(
                            freezes.read_config(meter, FREEZE_SUBCLASS_DAY)), flush=True)
                finally:
                    if entered:
                        print('退出厂内模式：', flows.observe(
                            meter.exit_factory()), flush=True)


if __name__ == '__main__':
    main()
