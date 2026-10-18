"""清零前后电量、冻结和事件证据采集服务。"""
from application import operations as op, energy, events, freezes, objects

# 源码依据：EZ315-FM33A0610EV-APP/Application/TaskFreeze.c 的
# TAB_ClearObj，行1300、1314、1356、1370、1384、1398。
# 这些项用于清理冻结记录中的需量列。DLT698App.c 的TAB_NormalObj及
# 当前值读取分支未找到这六个对象；此处仅保留原脚本的候选读取范围。
# 返回Data、null、DAR或解码错误均原样留证，不能由冻结列定义推断当前GET支持。
DEMAND_CANDIDATE_OADS = ('10100200', '10200200', '10500200', '10600200', '10700200', '10800200')


def collect_clear_evidence(meter, *, positions=10, event_codes=None, chips=('管理芯', '计量芯'),
                           freeze_types=(0, 2, 3, 4, 5, 6, 9, 17), timeout=3.0, quiet=True):
    steps, data = [], dict(energy={}, freezes={}, events=None, demand=None)
    for chip in chips:
        result = energy.read_energy_digits(meter, slots='all' if chip == '管理芯' else (1,), chip=chip, timeout=timeout, quiet=quiet)
        data['energy'][chip] = result
        steps.extend(result['steps'])
    for sub in freeze_types:
        result = freezes.read_record(meter, sub, objects.BASIC_ENERGY_OADS, timeout=timeout, quiet=quiet)
        data['freezes'][str(sub)] = result
        steps.append(result)
    # 最大需量保留实表拒绝或null，不能据此声称已清除。
    demand = op.read_values(meter, DEMAND_CANDIDATE_OADS, timeout=timeout, quiet=quiet)
    data['demand'] = demand
    steps.extend(demand['steps'])
    result = events.read_event_snapshots(meter, event_codes, positions=positions, timeout=timeout, quiet=quiet)
    data['events'] = result
    steps.extend(result['steps'])
    return op.collection(data, steps)
