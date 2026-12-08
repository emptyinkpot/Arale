import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from common import runlog
from application import operations as app_ops
from application import services as app_flows
from application.meter import Meter


def main():
    base = ('0010', '0020', '0050', '0060', '0070', '0080',
            '0110', '0120', '0210', '0220')
    combinations = (
        ('组合有功', '41120200', '0000', ('0010', '0020'), (0x05, 0x09)),
        ('组合无功1', '41130200', '0030', base[2:6], (0x55, 0x99)),
        ('组合无功2', '41140200', '0040', base[2:6], (0x55, 0x99)),
    )
    had_error = False
    with Meter() as meter:
        state = None
        try:
            entered = app_ops.decoded(app_flows.observe(meter.enter_factory())) is True
            runlog.emit("text", '进入厂内：', entered, flush=True, channel='B')
            if not entered:
                raise RuntimeError('未确认进入厂内模式，停止后续修改')
            state = app_ops.require(app_flows.observe(app_flows.snapshot_state(meter, chips=(), parameters=tuple(('管理芯', item[1]) for item in combinations))))["data"]
            runlog.emit("text", '原组合规则：', state['parameters'], flush=True, channel='B')
            runlog.step('抄读基础电量基线', f'{len(base)} 项基础电类')
            runlog.emit("text", '当前电量原始类型和值：', app_flows.observe(app_ops.read_raw_values(meter, [oi + '0401' for oi in base]))['data'], flush=True, channel='B')
            runlog.emit("text", '当前电量：', app_ops.value_map(app_flows.observe(app_ops.read_values(meter, [oi + '0401' for oi in base]))), flush=True, channel='B')
            runlog.step('抄读基础电量基线', f'{len(base)} 项完成', status='ok')
            for name, parameter, oi, sources, modes in combinations:
                for mode in modes:
                    runlog.step(f'切换组合特征字 {name}', f'{parameter} = 0x{mode:02X}')
                    try:
                        target = (4, (8, bytes([int(f'{mode:08b}'[::-1], 2)])))
                        runlog.emit("text", name, parameter, '写入=', target, 'DAR=', app_ops.require(app_flows.observe(app_ops.operation(meter, 'write', parameter, target)))['dar'], flush=True, channel='B')
                        runlog.emit("text", name, parameter, '回读=', app_ops.require(app_flows.observe(app_ops.operation(meter, 'read', parameter)))['raw'], flush=True, channel='B')
                        oads = [src + attr for src in sources + (oi,) for attr in ('0401', '0601')]
                        runlog.emit("text", name, '基础及组合电量原始类型和值：', app_flows.observe(app_ops.read_raw_values(meter, oads))['data'], flush=True, channel='B')
                        runlog.emit("text", name, '基础及组合电量：', app_ops.value_map(app_flows.observe(app_ops.read_values(meter, oads))), flush=True, channel='B')
                        runlog.step(f'切换组合特征字 {name}', f'0x{mode:02X} 采样完成', status='ok')
                    except (ValueError, TimeoutError, RuntimeError) as exc:
                        had_error = True
                        runlog.step(f'切换组合特征字 {name}', f'异常: {exc}', status='fail')
                        runlog.emit("text", name, '读取异常：', type(exc).__name__, str(exc), flush=True, channel='B')
        finally:
            try:
                if state is not None:
                    for row in app_flows.observe(app_flows.restore_state(meter, state))["data"]:
                        runlog.emit("text", '恢复回读：', row, flush=True, channel='B')
            finally:
                runlog.emit("text", '退出厂内：', app_ops.decoded(app_flows.observe(meter.exit_factory())), flush=True, channel='B')
    return 1 if had_error else 0


def _run(log):
    runlog.emit("text", '详细日志：', log, channel='B')
    return main()


if __name__ == '__main__':
    raise SystemExit(runlog.execute(
        '1_1_energy_com', _run,
        logdir=str(Path(__file__).resolve().parent / 'log')) or 0)
