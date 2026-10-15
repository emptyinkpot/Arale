import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

import machine
from common import runlog
from common.console import ensure_utf8_stdout
from application.meter import Meter


def main():
    base = ('0010', '0020', '0050', '0060', '0070', '0080',
            '0110', '0120', '0210', '0220')
    combinations = (
        ('组合有功', '41120200', '0000', ('0010', '0020'), (0x05, 0x09)),
        ('组合无功1', '41130200', '0030', base[2:6], (0x55, 0x99)),
        ('组合无功2', '41140200', '0040', base[2:6], (0x55, 0x99)),
    )
    with Meter() as meter:
        state = None
        try:
            print('进入厂内：', meter.enter_factory(), flush=True)
            state = meter.snapshot(chips=(), parameters=tuple(('管理芯', item[1]) for item in combinations))
            print('原组合规则：', state['parameters'], flush=True)
            print('当前电量原始类型和值：', meter.read_batch([oi + '0401' for oi in base]), flush=True)
            print('当前电量：', meter.read_values([oi + '0401' for oi in base]), flush=True)
            for name, parameter, oi, sources, modes in combinations:
                for mode in modes:
                    try:
                        target = (4, (8, bytes([int(f'{mode:08b}'[::-1], 2)])))
                        print(name, parameter, '写入=', target, 'DAR=', meter.write(parameter, target), flush=True)
                        print(name, parameter, '回读=', meter.read(parameter), flush=True)
                        oads = [src + attr for src in sources + (oi,) for attr in ('0401', '0601')]
                        print(name, '基础及组合电量原始类型和值：', meter.read_batch(oads), flush=True)
                        print(name, '基础及组合电量：', meter.read_values(oads), flush=True)
                    except (ValueError, TimeoutError, RuntimeError) as exc:
                        print(name, '读取异常：', type(exc).__name__, str(exc), flush=True)
        finally:
            if state is not None:
                for label, _, detail in meter.restore(state):
                    print('恢复回读：', label, detail, flush=True)
            print('退出厂内：', meter.exit_factory(), flush=True)


if __name__ == '__main__':
    ensure_utf8_stdout()
    with runlog.run('1_1_energy_com', logdir=str(Path(__file__).resolve().parent / 'log')) as log:
        print('详细日志：', log)
        main()
