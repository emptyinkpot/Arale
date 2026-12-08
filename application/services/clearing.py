"""清零前后电量、冻结和事件证据采集服务。"""
from application import operations as op, energy, events, freezes, objects
from application.result import recorded
from common import runlog

DEMAND_CANDIDATE_OADS = ('10100200', '10200200', '10500200', '10600200', '10700200', '10800200')


@recorded
def collect_clear_evidence(meter, *, positions=10, event_codes=None, chips=('管理芯', '计量芯'),
                           freeze_types=(0, 2, 3, 4, 5, 6, 9, 17), timeout=3.0, quiet=True):
    runlog.step('采集清零前后证据', f'电量({len(chips)}芯) · 冻结{len(freeze_types)}类 · 需量 · 事件', status='running')
    steps, data = [], dict(energy={}, freezes={}, events=None, demand=None)
    for chip in chips:
        result = energy.read_energy_digits(meter, slots='all' if chip == '管理芯' else (1,), chip=chip, timeout=timeout, quiet=quiet)
        data['energy'][chip] = result
        steps.extend(result['steps'])
    for sub in freeze_types:
        result = freezes.read_record(meter, sub, objects.BASIC_ENERGY_OADS, timeout=timeout, quiet=quiet)
        data['freezes'][str(sub)] = result
        steps.append(result)
    demand = op.read_values(meter, DEMAND_CANDIDATE_OADS, timeout=timeout, quiet=quiet)
    data['demand'] = demand
    steps.extend(demand['steps'])
    result = events.read_event_snapshots(meter, event_codes, positions=positions, timeout=timeout, quiet=quiet)
    data['events'] = result
    steps.extend(result['steps'])
    runlog.step('采集清零前后证据', f'已采集 {len(steps)} 次事务', status='ok')
    return op.collection(data, steps)
