"""通过698持续读取正向有功总电能，关闭程序或按Ctrl+C停止。"""
import sys
import argparse
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from application.meter import Meter
from application import operations
from common import runlog


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--interval', type=float, default=5,
                        help='两轮读取开始时间的间隔，单位秒，默认5秒')
    args = parser.parse_args()

    def run(log):
        runlog.emit('text', '详细日志：', log, channel='B')
        with Meter(port='COM4', baud=9600, probe=False) as meter:
            index = 0
            while True:
                index += 1
                started = time.monotonic()
                result = operations.read_values(
                    meter, ['00100401'],
                    chip=bytes.fromhex('05010000000000A1'))
                value = operations.value_map(result)['00100401']
                runlog.emit('text', f'第{index}次 正向有功总电能：{value} kWh',
                            channel='B', flush=True)
                time.sleep(max(0, args.interval - (time.monotonic() - started)))

    return runlog.execute('read_forward_energy_50', run,
                          logdir=str(Path(__file__).parent / 'log'))


if __name__ == '__main__':
    raise SystemExit(main() or 0)
