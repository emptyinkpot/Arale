"""组合表钟、冻结和电量操作的冻结采集服务。"""
import time
from datetime import timedelta
from decimal import Decimal
from application import meter as clocks, operations as op, freezes
from meterlib import p698 as p
from .common import _date
from .state import snapshot_state, restore_state, parameter, write_parameter
from .clocks import cross_time


def wait_record(meter, name, subclass, stamp, energy_ois=None, *, wait_timeout=95, request_timeout=3.0, poll=3.0):
    if wait_timeout <= 0 or request_timeout <= 0 or poll <= 0:
        raise ValueError('超时和轮询间隔应大于0')
    steps, deadline = [], time.monotonic() + wait_timeout
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        step = freezes.read_record(meter, subclass, (), stamp=stamp, timeout=min(request_timeout, remaining))
        steps.append(step)
        if not op.failed(step) and step['decoded'] and all(row['stamp'] == stamp for row in step['decoded']):
            data = dict(name=name, stamp=stamp, record=step, energy=None)
            if energy_ois is not None:
                result = collect_record_energy(meter, name, subclass, energy_ois, stamp=stamp,
                                               timeout=request_timeout)
                steps.extend(result['steps'])
                data['energy'] = result
                if result['stopped']:
                    return op.collection(data, steps, stopped=True, reason=result['reason'])
            return op.collection(data, steps)
        time.sleep(min(poll, max(0, deadline - time.monotonic())))
    return op.collection(dict(name=name, stamp=stamp, record=None, energy=None), steps,
                         stopped=True, reason='指定时标的冻结记录未就绪')


def collect_record_energy(meter, name, subclass, energy_ois, *, stamp, timeout=3.0):
    result = freezes.read_energy_digits(meter, subclass, energy_ois, stamp=stamp, timeout=timeout)
    if result['stopped']:
        return result
    reference = {}
    if subclass == 2:
        config = freezes.read_config(meter, 2, chip='计量芯', timeout=timeout)
        result['steps'].append(config)
        if not op.failed(config) and config['decoded'] is not None:
            selected = [item for item in config['decoded'] if item[1][:4] in energy_ois
                        and (int(item[1][4:6], 16) & 31) == 8 and item[1][-2:] == '01']
            other = freezes.configured_records(meter, 2, selected, stamp, chip='计量芯', timeout=timeout)
            result['steps'].extend(other['steps'])
            reference = {key[:4]: value for key, value in other['data'].items()}
    for row in result['data'] or []:
        row.update(冻结类型=name, 时标=stamp)
        if isinstance(energy_ois, dict):
            row['电类'] = energy_ois[row['oi']]
        other = reference.get(row['oi']) if row['slot'] == 1 else None
        row['metering_energy_6'] = other
        own = row['energy_6_composed']
        row['difference'] = own - other if isinstance(own, Decimal) and isinstance(other, Decimal) else None
        print('冻结精度数据：', row, flush=True)
    return result


def collect_freezes(meter, kinds, energy_ois):
    results, steps = [], []
    for name, subclass in kinds:
        saved = None
        local = []
        item = dict(name=name, subclass=subclass, collection=None, restore=None, error=None)
        try:
            clock = clocks.read_clock(meter, chip='管理芯')
            local.append(clock)
            now = _date(op.decoded(clock))
            if now is None:
                raise p.ReadError('未取得触发所需管理芯表钟')
            if subclass in (3, 6):
                latest = freezes.read_record(meter, subclass)
                local.append(latest)
                if not op.failed(latest) and latest['decoded']:
                    now = max(now, _date(latest['decoded'][0]['stamp']))
            params = {}
            if subclass == 0:
                stamp = now.replace(second=0).strftime('%Y-%m-%d %H:%M:%S')
                trigger = freezes.trigger_instant(meter, timetag=(clock['decoded'], (1, 1)))
                local.append(trigger)
                op.require(trigger)
                if trigger['dar'] != 0:
                    raise p.ReadError('瞬时冻结动作未返回DAR=0', trigger['dar'])
            else:
                if subclass in (8, 9, 10, 11):
                    switch = f'40{subclass:02X}0200'
                    pairs = {8: [('40140200', '40150200')],
                             9: [(f'401602{i:02X}', f'401702{i:02X}') for i in range(1, 9)],
                             10: [('40180300', '40190300')], 11: [('401A0200', '401B0200')]}[subclass]
                    snapshot = snapshot_state(meter, chips=(), parameters=tuple(('管理芯', key) for key in [switch] + [b for _, b in pairs]))
                    local.extend(snapshot['steps'])
                    saved = op.require(snapshot)['data']
                    boundary = now.replace(second=0) + timedelta(minutes=3)
                    for current, backup in pairs:
                        read = op.operation(meter, 'read', current)
                        local.append(read)
                        value = op.require(read)['raw']
                        configured = write_parameter(meter, backup, value)
                        local.extend(configured['steps'])
                        op.require(configured)
                    configured = write_parameter(meter, switch, (0x1C, str(boundary)))
                    local.extend(configured['steps'])
                    op.require(configured)
                elif subclass == 17:
                    snapshot = snapshot_state(meter, chips=(), parameters=(('管理芯', '401A0200'),))
                    local.extend(snapshot['steps'])
                    saved = op.require(snapshot)['data']
                    fields = list(parameter(saved, '管理芯', '401A0200')[1])
                    fields[2] = (1, [(2, [(0x11, 99), (0x11, 1), (0x11, 0)])] * 4)
                    configured = write_parameter(meter, '401A0200', (2, fields))
                    local.extend(configured['steps'])
                    op.require(configured)
                    params['401A0203'] = fields[2]
                    boundary = freezes.configured_boundary(subclass, now, parameters=params)
                elif subclass == 5:
                    snapshot = snapshot_state(meter, chips=(), parameters=(('管理芯', '41160200'),))
                    local.extend(snapshot['steps'])
                    saved = op.require(snapshot)['data']
                    value = (1, [(2, [(0x11, 1), (0x11, 0)]), (2, [(0x11, 99), (0x11, 99)]), (2, [(0x11, 99), (0x11, 99)])])
                    configured = write_parameter(meter, '41160200', value)
                    local.extend(configured['steps'])
                    op.require(configured)
                    boundary = freezes.configured_boundary(subclass, now, parameters={'41160200': value})
                elif subclass == 2:
                    config = freezes.read_config(meter, 2)
                    local.append(config)
                    entries = op.decoded(config)
                    if not entries:
                        raise p.ReadError('分钟冻结配置为空')
                    boundary = freezes.configured_boundary(subclass, now, parameters={'minute_period': entries[0][0]})
                else:
                    boundary = freezes.configured_boundary(subclass, now)
                stamp = str(boundary)
                crossing = cross_time(meter, boundary)
                local.extend(crossing['steps'])
                op.require(crossing)
            result = wait_record(meter, name, subclass, stamp, energy_ois)
            local.extend(result['steps'])
            item['collection'] = result
        except (ValueError, TypeError, KeyError, IndexError, TimeoutError, RuntimeError, p.ProtocolError) as exc:
            item['error'] = dict(type=type(exc).__name__, message=str(exc))
        finally:
            if saved is not None:
                saved['parameters'].reverse()
                item['restore'] = restore_state(meter, saved)
                local.extend(item['restore']['steps'])
            steps.extend(local)
            results.append(item)
            print('冻结采集证据：', item, flush=True)
    return op.collection(results, steps)
