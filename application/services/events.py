"""组合电流、事件配置和事件记录读取的取证服务。"""
from application import operations as op, energy, events, objects
from application.result import recorded
from common import runlog


@recorded
def read_neutral_current_evidence(meter, oad='20012400', *, positions=10, chip='管理芯', timeout=3.0, quiet=False):
    runlog.step('采集零线电流事件证据', f'电流 {oad} + 阈值配置 + 事件记录', status='running')
    options = dict(chip=chip, timeout=timeout, quiet=quiet)
    code = objects.EVENT_CODE_NEUTRAL_CURRENT
    data = dict(energy=energy.read_energy_digits(meter, **options),
                current=op.operation(meter, 'read', oad, **options),
                phase_current=op.operation(meter, 'read', objects.OAD_CURRENT, **options),
                config=events.read_event_config(meter, code, ('current_lower', 'difference_limit', 'delay'), **options),
                event=events.read_event_snapshot(meter, code, positions=positions, **options))
    steps = [step for value in data.values() for step in (value['steps'] if 'steps' in value else [value])]
    runlog.step('采集零线电流事件证据', f'完成 {len(steps)} 项读取', status='ok')
    return op.collection(data, steps)
