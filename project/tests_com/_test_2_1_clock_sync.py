import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from common.console import ensure_utf8_stdout
from application.meter import Meter
from common import runlog

from application.clocks import read_clock_sample, collect_clock_change






def main():
    with Meter() as meter:
        original = read_clock_sample(meter, '计量芯')
        try:
            print('进入厂内：', meter.enter_factory(), flush=True)
            for offset in (90, -90, 0, 1, -1, 2, -2):
                collect_clock_change(meter, offset)
            print('2-1数据采集结束', flush=True)
        finally:
            response = meter.set_clock(original.strftime('%Y-%m-%d %H:%M:%S'), chip='计量芯', timeout=6.0)
            print('恢复计量芯表钟：', original, '返回：', response, flush=True)
            print('退出厂内：', meter.exit_factory(), flush=True)


if __name__ == '__main__':
    ensure_utf8_stdout()
    with runlog.run('2_1_clock_sync_com', logdir=str(Path(__file__).resolve().parent / 'log')) as log:
        print('详细日志：', log, flush=True)
        main()
