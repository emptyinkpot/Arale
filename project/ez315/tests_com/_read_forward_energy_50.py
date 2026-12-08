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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', help='指定串口（默认自动探测）')
    parser.add_argument('--baud', type=int, default=9600, help='串口波特率，默认9600')
    parser.add_argument('--chip', default='管理芯', help='芯片名或HEX地址，默认管理芯')
    parser.add_argument('--interval', type=float, default=5,
                        help='两轮读取开始时间的间隔，单位秒，默认5秒')
    parser.add_argument('--count', type=int, default=0,
                        help='读取次数，0表示持续读取直到手动停止')
    parser.add_argument('--no-probe', action='store_true', help='跳过打开串口前的自动探活')
    args = parser.parse_args(argv)
    chip = bytes.fromhex(args.chip) if len(args.chip) >= 4 and all(c in '0123456789abcdefABCDEF' for c in args.chip) else args.chip

    def run(log):
        runlog.emit('text', '详细日志：', log, channel='B')
        with Meter(port=args.port, baud=args.baud, probe=not args.no_probe) as meter:
            runlog.step('连接电表', f'{getattr(meter.ser, "port", "-")} · {args.chip}', status='ok')
            index = 0
            try:
                while args.count <= 0 or index < args.count:
                    index += 1
                    started = time.monotonic()
                    runlog.step('循环抄读正向有功总电能', f'第 {index} 次')
                    result = operations.read_values(meter, ['00100401'], chip=chip)
                    value = operations.value_map(result)['00100401']
                    runlog.step('循环抄读正向有功总电能', f'第 {index} 次 = {value} kWh', status='ok')
                    runlog.emit('text', f'第{index}次 正向有功总电能：{value} kWh',
                                channel='B', flush=True)
                    if args.count <= 0 or index < args.count:
                        time.sleep(max(0, args.interval - (time.monotonic() - started)))
            except KeyboardInterrupt:
                runlog.step('手动停止抄读', f'已完成 {index} 次', status='ok')

    return runlog.execute('read_forward_energy_50', run,
                          logdir=str(Path(__file__).parent / 'log'))


if __name__ == '__main__':
    raise SystemExit(main() or 0)
