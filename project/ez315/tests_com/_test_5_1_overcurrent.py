# -*- coding: utf-8 -*-
"""5-1 过流：只读配置、当前电流和事件记录。"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from application import events, objects, operations
from application.services import observe
from application.meter import Meter
from common import runlog


def main():
    had_error = False
    with Meter() as meter:
        try:
            operations.require(observe(meter.enter_factory()))
            runlog.step('读取过流事件配置与当前电流', '3005 配置 + 20010200')
            cfg = observe(events.read_event_config(
                meter, objects.EVENT_CODE_OVER_CURRENT, ('current_lower', 'delay')))
            runlog.emit("text", '过流配置：', cfg, flush=True, channel='B')
            cur = observe(operations.read_values(meter, (objects.OAD_CURRENT,)))
            runlog.emit("text", '当前电流：', cur, flush=True, channel='B')
            cnt = observe(events.read_event_count(meter, objects.EVENT_CODE_OVER_CURRENT))
            runlog.emit("text", '过流次数：', cnt, flush=True, channel='B')
            had_error |= bool(cfg.get('stopped') or cur.get('stopped') or operations.failed(cnt))
            runlog.step('读取过流事件配置与当前电流', f"次数={cnt.get('decoded')}", status='fail' if had_error else 'ok')
            runlog.step('读取过流事件历史记录', '最近 10 条')
            # 与原5-1保持相同列选：序号、发生/结束时刻和对应电量。
            columns = ('20220200', '201E0200', '20200200',
                       '00102201', '00202201', '00302201', '00402201',
                       '00108201', '00208201', '00308201', '00408201')
            result = observe(events.read_event_records(
                meter, objects.EVENT_CODE_OVER_CURRENT, positions=10, columns=columns))
            had_error |= bool(result.get('stopped'))
            for row in result['data']:
                runlog.emit("text", '过流记录：', row, flush=True, channel='B')
            runlog.step('读取过流事件历史记录', f"共 {len(result['data'])} 条", status='fail' if result.get('stopped') else 'ok')
        finally:
            runlog.emit("text", '退出厂内：', observe(meter.exit_factory()), flush=True, channel='B')
    return 1 if had_error else 0


def _run(log):
    runlog.emit("text", '详细日志：', log, flush=True, channel='B')
    return main()


if __name__ == '__main__':
    raise SystemExit(runlog.execute(
        '5_1_overcurrent', _run,
        logdir=str(Path(__file__).resolve().parent / 'log')) or 0)
