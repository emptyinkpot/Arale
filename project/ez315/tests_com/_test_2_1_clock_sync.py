import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from application import operations as app_ops
from application import services as app_flows
from application.meter import Meter
from common import runlog


def main():
    with Meter() as meter:
        state = None
        try:
            entered = app_ops.decoded(app_flows.observe(meter.enter_factory())) is True
            runlog.emit("text", '进入厂内：', entered, flush=True, channel='B')
            if not entered:
                raise RuntimeError('未确认进入厂内模式，停止后续修改')
            state = app_ops.require(app_flows.observe(app_flows.snapshot_state(
                meter, chips=('计量芯',), timeout=6.0)))["data"]
            for offset in (90, -90, 0, 1, -1, 2, -2):
                app_flows.observe(app_flows.collect_clock_change(meter, offset))
            runlog.emit("text", '2-1数据采集结束', flush=True, channel='B')
        finally:
            try:
                if state is not None:
                    app_flows.observe(app_flows.restore_state(meter, state, timeout=6.0))
            finally:
                runlog.emit("text", '退出厂内：', app_ops.decoded(app_flows.observe(meter.exit_factory())), flush=True, channel='B')


def _run(log):
    runlog.emit("text", '详细日志：', log, flush=True, channel='B')
    return main()


if __name__ == '__main__':
    raise SystemExit(runlog.execute(
        '2_1_clock_sync_com', _run,
        logdir=str(Path(__file__).resolve().parent / 'log')) or 0)
