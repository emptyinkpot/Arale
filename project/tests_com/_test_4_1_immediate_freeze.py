"""4-1 瞬时冻结：纯串口触发及数据采集，不作功能判定。"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from application.configs import configure_freeze
from common import runlog
from common.console import ensure_utf8_stdout
from application.meter import Meter
from application.freezes import trigger_instant


def read_position(meter, columns, pos):
    try:
        rows = meter.read_record_values(0, columns, pos=pos)
        print(f'位置{pos}：', rows, flush=True)
        return rows
    except (ValueError, TimeoutError) as exc:
        print(f'位置{pos}读取异常：{type(exc).__name__}: {exc}', flush=True)
        return None


def main():
    ensure_utf8_stdout()
    logdir = Path(__file__).resolve().parent / 'log'
    with runlog.run('4_1_immediate_freeze_com', logdir=str(logdir)) as log:
        print('详细日志：', log, flush=True)
        with Meter() as meter:
            try:
                print('进入厂内：', meter.enter_factory(), flush=True)
                print('原瞬时冻结配置：', meter.freeze_config(0), flush=True)
                config = configure_freeze(meter, '瞬时冻结', period=0, depth=3)[0]
                print('瞬时冻结配置（周期、OAD、深度）：', config, flush=True)
                columns = tuple(dict.fromkeys(oad for _, oad, _ in config))
                print('触发前表钟：', meter.read_clock('管理芯'), flush=True)
                for pos in range(1, 4):
                    read_position(meter, columns, pos)
                for number in range(1, 5):
                    print(f'第{number}次触发表钟：', meter.read_clock('管理芯'), flush=True)
                    dar = trigger_instant(meter)
                    print('瞬时冻结动作DAR：', dar, flush=True)
                    time.sleep(3)
                    read_position(meter, columns, 1)
                print('四次触发后记录：', flush=True)
                for pos in range(1, 5):
                    read_position(meter, columns, pos)
            finally:
                print('退出厂内：', meter.exit_factory(), flush=True)


if __name__ == '__main__':
    main()
