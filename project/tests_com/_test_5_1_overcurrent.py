# -*- coding: utf-8 -*-
"""5-1 过流：只读配置、当前电流和事件记录。"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from common.console import ensure_utf8_stdout
from application.meter import Meter
from application.events import (
    read_current, read_overcurrent_config, read_overcurrent_records,
)


def main():
    ensure_utf8_stdout()
    with Meter() as meter:
        print('进入厂内：', meter.enter_factory(), flush=True)
        print('过流配置：', read_overcurrent_config(meter), flush=True)
        print('当前电流：', read_current(meter), flush=True)
        rows = read_overcurrent_records(meter, positions=10)
        print('过流记录条数：', len(rows), flush=True)
        for row in rows:
            print('过流记录：', row, flush=True)
        print('退出厂内：', meter.exit_factory(), flush=True)


if __name__ == '__main__':
    main()
