"""组合表钟、冻结和电量操作的冻结采集服务。"""
from common import runlog
import time
from datetime import datetime, timedelta
from decimal import Decimal
from application import meter as clocks, operations as op, freezes, energy
from meterlib import p698 as p
from .common import _date
from .state import snapshot_state, restore_state, parameter, write_parameter
from .clocks import cross_time
from application.result import recorded


@recorded
def read_freeze_all_data(meter, subclass, *, position=1, stamp=None,
                         chip='管理芯', decode_values=True, timeout=3.0,
                         quiet=False, config=None, metadata=None):
    """按 698 冻结子类读取当前配置中的全部对象。"""
    if type(subclass) is not int or not 0 <= subclass <= 255:
        raise ValueError('冻结子类应为0..255整数')
    if type(position) is not int or not 1 <= position <= 255:
        raise ValueError('冻结记录位置应为1..255整数')
    if stamp is not None:
        if not isinstance(stamp, str):
            raise ValueError('冻结时标须为YYYY-MM-DD HH:MM:SS字符串')
        datetime.strptime(stamp, '%Y-%m-%d %H:%M:%S')
    data = dict(subclass=subclass, position=position, stamp=stamp, config_oad=f'50{subclass:02X}0300',
                record_oad=f'50{subclass:02X}0200', config=None, records=[])
    runlog.step(f'读取冻结记录 {data["record_oad"]}', f'{chip} pos={position}' + (f' stamp={stamp}' if stamp else ''))
    steps = []
    if config is None:
        config = freezes.read_config(meter, subclass, chip=chip, timeout=timeout, quiet=quiet)
        steps.append(config)
    if op.failed(config) or config.get('decoded') is None:
        runlog.step(f'读取冻结记录 {data["record_oad"]}', '冻结配置读取失败', status='fail')
        return op.collection(data, steps, stopped=True, reason='冻结配置读取失败')
    entries = config['decoded']
    data['config'] = dict(count=len(entries), entries=[
        dict(period=period, oad=oad, depth=depth) for period, oad, depth in entries])
    meta = op.collection(metadata or {})
    if decode_values and entries and metadata is None:
        meta = op.read_metadata(meter, tuple(dict.fromkeys(oad for _, oad, _ in entries)),
                                chip=chip, timeout=timeout, quiet=quiet)
        steps.extend(meta['steps'])
    groups = {}
    for _, oad, _ in entries:
        channel = (int(oad[4:6], 16) >> 5) if subclass == p.FREEZE_SUBCLASS_MINUTE else 0
        keys = groups.setdefault(channel, [])
        if oad not in keys:
            keys.append(oad)
    stopped = False
    for channel, keys in groups.items():
        row = dict(channel=channel, position=position, sequence=None, stamp=None,
                   empty=None, complete=False, values={}, errors=[])
        data['records'].append(row)
        locked_stamp, locked_seq = stamp, None
        for start in range(0, len(keys), 6):
            batch = keys[start:start + 6]
            step = None
            for attempt in range(2):  # 单批冻结记录偶发通信超时重试 1 次，DAR 拒绝不重试
                step = freezes.read_record(meter, subclass, batch, pos=position,
                                           stamp=locked_stamp if locked_seq is None else None,
                                           sequence=locked_seq, chip=chip,
                                           timeout=timeout, quiet=quiet)
                steps.append(step)
                if not op.failed(step) or step.get('dar') is not None:
                    break
                if attempt == 0:
                    time.sleep(0.3)
            if op.failed(step) or step.get('decoded') is None:
                row['errors'].append(dict(oads=batch, reason='冻结记录读取失败'))
                stopped = True
                continue
            rows = step['decoded']
            if not rows:
                row['empty'] = locked_seq is None
                if locked_seq is not None:
                    row['errors'].append(dict(oads=batch, reason='已锁定记录读取为空'))
                    stopped = True
                break
            if len(rows) != 1:
                row['errors'].append(dict(oads=batch, reason='单条记录请求返回多条记录'))
                stopped = True
                continue
            current = rows[0]
            if locked_seq is None:
                locked_seq, locked_stamp = current['seq'], current['stamp']
                row.update(sequence=locked_seq, stamp=locked_stamp, empty=False)
            elif (current['seq'], current['stamp']) != (locked_seq, locked_stamp):
                row['errors'].append(dict(oads=batch, reason='分批读取的记录序号或时标变化'))
                stopped = True
                continue
            if decode_values:
                if any(op.failed(item) for item in meta['steps']):
                    row['errors'].append(dict(oads=batch, reason='工程量换算所需元数据读取失败'))
                    stopped = True
                items = op._items(current['values'], meta['data'] or {}, None)
                for key, item in items.items():
                    slots = energy.slot_values(key, item['value'])
                    if slots is not None:
                        item['slots'] = slots
                row['values'].update(items)
                for key, item in items.items():
                    if item['diagnostics']:
                        row['errors'].append(dict(oads=[key], reason=item['diagnostics']))
                        stopped = True
            else:
                row['values'].update(current['values'])
        row['complete'] = not row['errors'] and (row['empty'] is True or len(row['values']) == len(keys))
        stopped |= not row['complete']
    non_empty = sum(1 for r in data['records'] if r.get('empty') is False)
    runlog.step(f'读取冻结记录 {data["record_oad"]}', f'{chip} 有效 {non_empty}/{len(data["records"])} 通道', status='fail' if stopped else 'ok')
    return op.collection(data, steps, stopped=stopped,
                         reason='部分冻结对象未完整读取或转换' if stopped else None)


LADDER_PARAMETER_OAD = '401A0200'
LADDER_DATE_FIELD = 2
LADDER_DATE_GROUPS = 4
LADDER_MONTHLY_MARKER = 99


def ladder_date_groups(parameter_value):
    """Return the four ladder settlement date groups from 401A0200."""
    if not (isinstance(parameter_value, tuple) and len(parameter_value) == 2):
        raise p.ProtocolError('阶梯参数结构错误')
    fields = list(parameter_value[1])
    if len(fields) <= LADDER_DATE_FIELD:
        raise p.ProtocolError('阶梯结算日期字段缺失')
    date_value = fields[LADDER_DATE_FIELD]
    if not (isinstance(date_value, tuple) and date_value[0] == 1):
        raise p.ProtocolError('阶梯结算日期应为数组')
    groups = date_value[1]
    if len(groups) != LADDER_DATE_GROUPS:
        raise p.ProtocolError('阶梯结算日期应包含4组')
    return fields, groups


def ladder_dates(parameter_value, groups):
    """Build a 401A0200 value with four validated month/day/hour groups."""
    fields, _ = ladder_date_groups(parameter_value)
    if len(groups) != LADDER_DATE_GROUPS:
        raise ValueError('阶梯结算日期必须提供4组')
    encoded = []
    for month, day, hour in groups:
        if type(month) is not int or type(day) is not int or type(hour) is not int:
            raise ValueError('阶梯结算日期必须使用整数')
        if not (month == LADDER_MONTHLY_MARKER or 1 <= month <= 12):
            raise ValueError('月份应为1..12或月循环标记99')
        if not 1 <= day <= 28 or not 0 <= hour <= 23:
            raise ValueError('日期应为1..28，小时应为0..23')
        encoded.append((2, [(0x11, month), (0x11, day), (0x11, hour)]))
    fields[LADDER_DATE_FIELD] = (1, encoded)
    return (parameter_value[0], fields)


def configure_ladder_dates(meter, parameter_value, groups, *, chip='管理芯',
                           timeout=3.0, quiet=False):
    """Write and read back the current ladder settlement date configuration."""
    value = ladder_dates(parameter_value, groups)
    return write_parameter(meter, LADDER_PARAMETER_OAD, value, chip=chip,
                           timeout=timeout, quiet=quiet)


def read_ladder_parameter(meter, *, chip='管理芯', timeout=3.0, quiet=False):
    return op.operation(meter, 'read', LADDER_PARAMETER_OAD, chip=chip,
                        timeout=timeout, quiet=quiet)


def next_ladder_boundary(meter, *, chip='管理芯', timeout=3.0, quiet=False):
    clock = clocks.read_clock(meter, chip=chip, timeout=timeout, quiet=quiet)
    if op.failed(clock):
        return op.collection(None, [clock], stopped=True, reason='读取阶梯边界表钟失败')
    parameter = read_ladder_parameter(meter, chip=chip, timeout=timeout, quiet=quiet)
    if op.failed(parameter):
        return op.collection(None, [clock, parameter], stopped=True, reason='读取阶梯参数失败')
    try:
        boundary = freezes.configured_boundary(
            p.FREEZE_SUBCLASS_LADDER_SETTLEMENT,
            _date(parameter_value := op.decoded(clock)),
            parameters={'401A0203': op.decoded(parameter)[1][LADDER_DATE_FIELD]},
        )
    except Exception as exc:
        return op.collection(None, [clock, parameter], stopped=True,
                             reason=str(exc))
    return op.collection(str(boundary), [clock, parameter])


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
            complete = read_freeze_all_data(meter, subclass, stamp=stamp, timeout=request_timeout)
            steps.extend(complete['steps'])
            data = dict(name=name, stamp=stamp, record=step, all_data=complete, energy=None)
            if complete['stopped']:
                return op.collection(data, steps, stopped=True, reason=complete['reason'])
            if energy_ois is None:
                energy_ois = list(dict.fromkeys(
                    entry['oad'][:4] for entry in complete['data']['config']['entries']
                    if int(entry['oad'][:4], 16) < 0x2000))
            if energy_ois:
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
    if subclass == p.FREEZE_SUBCLASS_MINUTE:
        config = freezes.read_config(meter, p.FREEZE_SUBCLASS_MINUTE, chip='计量芯', timeout=timeout)
        result['steps'].append(config)
        if not op.failed(config) and config['decoded'] is not None:
            selected = [item for item in config['decoded'] if item[1][:4] in energy_ois
                        and (int(item[1][4:6], 16) & 31) == 8 and item[1][-2:] == '01']
            other = freezes.configured_records(meter, p.FREEZE_SUBCLASS_MINUTE, selected, stamp, chip='计量芯', timeout=timeout)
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
        runlog.emit("text", '冻结精度数据：', row, flush=True, channel='A')
    return result


@recorded
def collect_freezes(meter, kinds, energy_ois=None):
    results, steps = [], []
    for name, subclass in kinds:
        runlog.step(f'采集冻结: {name}', f'子类 50{subclass:02X}0200')
        saved = None
        local = []
        item = dict(name=name, subclass=subclass, collection=None, restore=None, error=None)
        try:
            clock = clocks.read_clock(meter, chip='管理芯')
            local.append(clock)
            now = _date(op.decoded(clock))
            if now is None:
                raise p.ReadError('未取得触发所需管理芯表钟')
            if subclass in (p.FREEZE_SUBCLASS_HOUR, p.FREEZE_SUBCLASS_MONTH):
                latest = freezes.read_record(meter, subclass)
                local.append(latest)
                if not op.failed(latest) and latest['decoded']:
                    now = max(now, _date(latest['decoded'][0]['stamp']))
            params = {}
            if subclass == p.FREEZE_SUBCLASS_IMMEDIATE:
                stamp = now.replace(second=0).strftime('%Y-%m-%d %H:%M:%S')
                trigger = freezes.trigger_instant(meter, timetag=(clock['decoded'], (1, 1)))
                local.append(trigger)
                op.require(trigger)
                if trigger['dar'] != 0:
                    raise p.ReadError('瞬时冻结动作未返回DAR=0', trigger['dar'])
            else:
                if subclass in (p.FREEZE_SUBCLASS_TIME_ZONE_SWITCH, p.FREEZE_SUBCLASS_TIME_PERIOD_SWITCH, p.FREEZE_SUBCLASS_RATE_SWITCH, p.FREEZE_SUBCLASS_LADDER_SWITCH):
                    switch = f'40{subclass:02X}0200'
                    pairs = {p.FREEZE_SUBCLASS_TIME_ZONE_SWITCH: [('40140200', '40150200')],
                             p.FREEZE_SUBCLASS_TIME_PERIOD_SWITCH: [(f'401602{i:02X}', f'401702{i:02X}') for i in range(1, 9)],
                             p.FREEZE_SUBCLASS_RATE_SWITCH: [('40180300', '40190300')], p.FREEZE_SUBCLASS_LADDER_SWITCH: [('401A0200', '401B0200')]}[subclass]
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
                elif subclass == p.FREEZE_SUBCLASS_LADDER_SETTLEMENT:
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
                elif subclass == p.FREEZE_SUBCLASS_SETTLEMENT:
                    snapshot = snapshot_state(meter, chips=(), parameters=(('管理芯', '41160200'),))
                    local.extend(snapshot['steps'])
                    saved = op.require(snapshot)['data']
                    value = (1, [(2, [(0x11, 1), (0x11, 0)]), (2, [(0x11, 99), (0x11, 99)]), (2, [(0x11, 99), (0x11, 99)])])
                    configured = write_parameter(meter, '41160200', value)
                    local.extend(configured['steps'])
                    op.require(configured)
                    boundary = freezes.configured_boundary(subclass, now, parameters={'41160200': value})
                elif subclass == p.FREEZE_SUBCLASS_MINUTE:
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
            ok_item = item['error'] is None and not (item['collection'] and item['collection'].get('stopped'))
            detail_item = item['error']['message'] if item['error'] else (item['collection'].get('reason') if item['collection'] and item['collection'].get('stopped') else f'50{subclass:02X}0200 完成')
            runlog.step(f'采集冻结: {name}', str(detail_item or ''), status='ok' if ok_item else 'fail')
            runlog.emit("text", '冻结采集证据：', item, flush=True, channel='A')
    return op.collection(results, steps)
