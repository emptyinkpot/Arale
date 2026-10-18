"""冻结配置、触发、记录读取；跨领域组合服务位于application.services。"""
from application.result import recorded
from datetime import datetime, timedelta
from application import objects, operations, energy
from application.result import value_item
from meterlib import p698 as p


def _subclass(value):
    if type(value) is not int or not 0 <= value <= 255:
        raise ValueError('冻结子类应为0..255整数')
    return value


def _entries(entries):
    result = []
    for period, oad, depth in entries:
        if any(type(n) is not int or not 0 <= n <= 65535 for n in (period, depth)):
            raise ValueError('冻结周期和保存次数应为0..65535整数')
        result.append((period, p.oad_bytes(oad).hex().upper(), depth))
    if len({row[1] for row in result}) != len(result):
        raise ValueError('冻结关联OAD重复')
    return result


def _decode_config(address, raw, diagnostics):
    if raw[0] != p.D_Array:
        raise p.ProtocolError('冻结配置应为array')
    rows = []
    for tag, row in raw[1]:
        if tag != p.D_Struct or len(row) != 3 or [x[0] for x in row] != [0x12, 0x51, 0x12]:
            raise p.ProtocolError('冻结配置结构错误')
        rows.append((row[0][1], f'{row[1][1]:08X}', row[2][1]))
    return rows


@recorded
def read_config(meter, subclass=2, *, chip='管理芯', timeout=3.0, quiet=False):
    return operations.operation(meter, 'read', f'50{_subclass(subclass):02X}0300',
        chip=chip, timeout=timeout, quiet=quiet, decoder=_decode_config)


@recorded
def write_config(meter, subclass, entries, *, channel=None, timetag=None,
                 chip='管理芯', timeout=3.0, quiet=False):
    """回读确认，遇到失败停止后续修改；保留部分修改及回读证据。"""
    subclass = _subclass(subclass)
    entries = _entries(entries)
    if channel is not None and (type(channel) is not int or not 0 <= channel <= 7):
        raise ValueError('通道应为0..7整数')
    before = read_config(meter, subclass, chip=chip, timeout=timeout, quiet=quiet)
    steps = [before]
    data = dict(before=before, requested=entries, readback=None, unchanged=None, readback_equal=None)
    if operations.failed(before) or before['decoded'] is None:
        return operations.collection(data, steps, stopped=True, reason='未取得原冻结配置')
    selected = lambda row: channel is None or int(row[1][4:6], 16) >> 5 == channel
    original = before['decoded']
    wanted = [row for row in entries if selected(row)]
    expected = [row for row in original if not selected(row)] + wanted
    data['requested'] = expected
    if sorted(original) == sorted(expected):
        data.update(unchanged=True, readback=before, readback_equal=True)
        return operations.collection(data, steps)
    data['unchanged'] = False
    commands = []
    if subclass == 2:
        value = (p.D_Array, [(p.D_Struct, [(0x12, period), (0x51, int(oad, 16)), (0x12, depth)])
                             for period, oad, depth in expected])
        commands.append(('write', '50020300', value))
    else:
        commands += [('action', p.compose_oad(0x5000 + subclass, 5), (0x51, int(oad, 16)))
                     for row in original if selected(row) for oad in [row[1]]]
        commands += [('action', p.compose_oad(0x5000 + subclass, 4),
                      (2, [(0x12, period), (0x51, int(oad, 16)), (0x12, depth)]))
                     for period, oad, depth in wanted]
    stopped = False
    for service, address, value in commands:
        step = operations.operation(meter, service, address, value, chip=chip,
                                    timetag=timetag, timeout=timeout, quiet=quiet)
        steps.append(step)
        if operations.failed(step):
            stopped = True
            break
    actual = read_config(meter, subclass, chip=chip, timeout=timeout, quiet=quiet)
    steps.append(actual)
    data['readback'] = actual
    if not operations.failed(actual) and actual['decoded'] is not None:
        data['readback_equal'] = sorted(actual['decoded']) == sorted(expected)
    stopped |= data['readback_equal'] is not True
    return operations.collection(data, steps, stopped=stopped,
                                 reason='配置修改或回读失败' if stopped else None)


@recorded
def configure_freeze(meter, kind, *, period=None, depth=None, oads=objects.BASIC_ENERGY_OADS,
                     chip='管理芯', channel=None, keep_measurements=True,
                     rollback_on_error=True, timetag=None, timeout=3.0, quiet=False):
    if channel is not None and (type(channel) is not int or not 0 <= channel <= 7):
        raise ValueError('通道应为0..7整数')
    if any(value is not None and (type(value) is not int or not 0 <= value <= 65535)
           for value in (period, depth)):
        raise ValueError('冻结周期和保存次数应为0..65535整数')
    subclasses = (kind,) if type(kind) is int else tuple(kind)
    if not subclasses:
        raise ValueError('冻结子类不能为空')
    for sub in subclasses:
        _subclass(sub)
    oads = tuple(p.oad_bytes(key).hex().upper() for key in oads)
    steps, originals, plans = [], {}, {}
    data = dict(configs={}, rollback={})
    for sub in subclasses:
        original = read_config(meter, sub, chip=chip, timeout=timeout, quiet=quiet)
        steps.append(original)
        if operations.failed(original) or original['decoded'] is None:
            return operations.collection(data, steps, stopped=True, reason='原配置读取失败')
        originals[sub] = original['decoded']
        selected = [r for r in original['decoded'] if channel is None or int(r[1][4:6], 16) >> 5 == channel]
        if not selected and (period is None or depth is None):
            raise ValueError('原配置为空，需明确周期和保存次数')
        prd, dep = (selected[0][0] if period is None else period), (selected[0][2] if depth is None else depth)
        keys = oads if channel is None else tuple(f'{(int(k, 16) & ~0xE000) | (channel << 13):08X}' for k in oads)
        rows = [(prd, key, dep) for key in keys]
        if keep_measurements:
            rows += [(prd, key, dep) for _, key, _ in selected if key[:2] not in ('00', '01', '02') and key not in keys]
        plans[sub] = _entries(rows)
    changed = []
    for sub in subclasses:
        result = write_config(meter, sub, plans[sub], chip=chip, channel=channel,
                              timetag=timetag, timeout=timeout, quiet=quiet)
        steps.extend(result['steps'])
        data['configs'][str(sub)] = result
        if result['data']['unchanged'] is not True:
            changed.append(sub)
        if result['stopped']:
            if rollback_on_error:
                for old in reversed(changed):
                    restored = write_config(meter, old, originals[old], chip=chip,
                        timetag=timetag, timeout=timeout, quiet=quiet)
                    data['rollback'][str(old)] = restored
                    steps.extend(restored['steps'])
            return operations.collection(data, steps, stopped=True, reason='冻结配置失败，恢复详情见rollback')
    return operations.collection(data, steps)


@recorded
def set_minute_period(meter, period, *, chip='管理芯', channel=0, timetag=None, timeout=3.0, quiet=False):
    if type(period) is not int or not 1 <= period <= 60:
        raise ValueError('分钟周期应为1..60整数')
    if type(channel) is not int or not 0 <= channel <= 7:
        raise ValueError('通道应为0..7整数')
    before = read_config(meter, 2, chip=chip, timeout=timeout, quiet=quiet)
    if operations.failed(before) or before['decoded'] is None:
        return operations.collection(None, [before], stopped=True, reason='分钟配置读取失败')
    selected = [(period, oad, depth) for _, oad, depth in before['decoded'] if int(oad[4:6], 16) >> 5 == channel]
    if not selected:
        raise ValueError('指定分钟通道没有原配置')
    result = write_config(meter, 2, selected, chip=chip, channel=channel,
                          timetag=timetag, timeout=timeout, quiet=quiet)
    result['steps'].insert(0, before)
    return result


@recorded
def trigger_instant(meter, delay=0, *, chip='管理芯', timetag=None, timeout=3.0, quiet=False):
    return operations.operation(meter, 'action', objects.OMD_IMMEDIATE_FREEZE,
                                (p.D_LongUnsigned, delay), chip=chip, timetag=timetag,
                                timeout=timeout, quiet=quiet)


@recorded
def read_record(meter, subclass, oads=(), *, pos=1, stamp=None, compact=False,
                chip='管理芯', timeout=3.0, quiet=False):
    address = f'50{_subclass(subclass):02X}0200' if type(subclass) is int else subclass
    columns = tuple(dict.fromkeys(('20230200', '20210200',
                                  *(p.oad_bytes(key).hex().upper() for key in oads))))
    if stamp is not None:
        if not isinstance(stamp, str):
            raise ValueError('冻结时标应为YYYY-MM-DD HH:MM:SS字符串')
        datetime.strptime(stamp, '%Y-%m-%d %H:%M:%S')
    rsd = (1, ('20210200', (0x1C, stamp))) if stamp is not None else (9, pos)
    step = operations.read_records(meter, address, rsd=rsd, rcsd=[(0, key) for key in columns],
        compact=compact, chip=chip, timeout=timeout, quiet=quiet)
    if operations.failed(step):
        return step
    try:
        response = step['response']
        if response['columns'] != list(columns):
            raise p.ProtocolError('记录应答列与选择列不一致')
        rows = []
        for values in response['rows']:
            seq, clock = values['20230200'], values['20210200']
            if (seq[0] != 6 or type(seq[1]) is not int or clock[0] != 0x1C
                    or not isinstance(clock[1], str)):
                raise p.ProtocolError('记录序号或时标类型错误')
            datetime.strptime(clock[1], '%Y-%m-%d %H:%M:%S')
            if stamp is not None and clock[1] != stamp:
                raise p.ProtocolError('指定时标读取返回了其它时标')
            rows.append(dict(seq=seq[1], stamp=clock[1], values={key: values[key] for key in columns[2:]}))
        step['decoded'] = rows
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        step['decoded'] = None
        step['diagnostics'].append(dict(kind='record_structure', message=str(exc)))
    return step


@recorded
def read_record_values(meter, subclass, oads=(), *, pos=1, stamp=None, scales=None,
                       metadata=None, compact=False, chip='管理芯', timeout=3.0, quiet=False):
    step = read_record(meter, subclass, oads, pos=pos, stamp=stamp, compact=compact,
                       chip=chip, timeout=timeout, quiet=quiet)
    if operations.failed(step):
        return operations.collection(None, [step], stopped=True, reason='冻结记录读取失败')
    meta = operations.read_metadata(meter, oads, scales=scales, chip=chip, timeout=timeout, quiet=quiet) if metadata is None and step['decoded'] else operations.collection(metadata or {})
    rows = [dict(seq=row['seq'], stamp=row['stamp'],
                 items=operations._items(row['values'], meta['data'], scales)) for row in step['decoded']]
    return operations.collection(rows, [step] + meta['steps'])


@recorded
def configured_records(meter, subclass, config, stamp, *, raw=False, chip='管理芯', timeout=3.0, quiet=False):
    groups, fields, steps = {}, {}, []
    for _, key, _ in _entries(config):
        groups.setdefault(int(key[4:6], 16) >> 5, []).append(key)
    for keys in groups.values():
        keys = list(dict.fromkeys(keys))
        for start in range(0, len(keys), 6):
            batch = keys[start:start + 6]
            if raw:
                result = read_record(meter, subclass, batch, stamp=stamp, chip=chip, timeout=timeout, quiet=quiet)
                steps.append(result)
                rows = result['decoded'] if not operations.failed(result) else None
                values = rows[0]['values'] if rows else {}
                if operations.failed(result):
                    values = {key: p.ReadError(str(result['error'] or result['diagnostics'] or
                        p.dar_reason(result['dar'])), result['dar']) for key in batch}
            else:
                result = read_record_values(meter, subclass, batch, stamp=stamp, chip=chip, timeout=timeout, quiet=quiet)
                steps.extend(result['steps'])
                rows = result['data']
                values = operations.value_map(operations.collection(dict(items=rows[0]['items']))) if rows else {}
                if result['stopped']:
                    failure = next((step for step in result['steps'] if operations.failed(step)), None)
                    values = {key: p.ReadError(result['reason'], failure['dar'] if failure else None) for key in batch}
            fields.update({key: values.get(key) for key in batch})
    return operations.collection(fields, steps)


@recorded
def read_values(meter, subclass, oads, *, slots=None, stamp=None, pos=1, scales=None,
                compact=False, chip='管理芯', timeout=3.0, quiet=False):
    """按显式列或费率槽读取冻结工程量，返回items及所有记录/倍率应答。"""
    scales = operations.normalize_scales(scales)
    keys = [p.oad_bytes(key).hex().upper() for key in oads]
    indexes = energy.slot_indexes(meter, slots, chip=chip, timeout=timeout, quiet=quiet) if slots is not None else operations.collection(None)
    if indexes['stopped']:
        return indexes
    if slots is not None:
        expanded = {key: [key[:6] + f'{idx:02X}' for idx in indexes['data']] for key in keys}
        scales = {slot: scales[key] for key, group in expanded.items() if scales and key in scales for slot in group}
        keys = list(dict.fromkeys(slot for group in expanded.values() for slot in group))
    steps, items = list(indexes['steps']), {}
    for start in range(0, len(keys), 6):
        batch = keys[start:start + 6]
        result = read_record_values(meter, subclass, batch, stamp=stamp, pos=pos, scales=scales,
            compact=compact, chip=chip, timeout=timeout, quiet=quiet)
        steps.extend(result['steps'])
        if result['data']:
            items.update(result['data'][0]['items'])
        else:
            items.update({key: value_item(key, None, None, diagnostics=[dict(kind='missing_record',
                message=result['reason'] or '未找到指定冻结记录')]) for key in batch})
    return operations.collection(dict(items=items), steps)


@recorded
def read_energy_digits(meter, subclass, ois=None, *, slots='all', digits=(2, 4), include_tail=True,
                       stamp=None, pos=1, chip='管理芯', timeout=3.0, quiet=False):
    ois = energy.energy_ois(ois)
    indexes = energy.slot_indexes(meter, slots, chip=chip, timeout=timeout, quiet=quiet)
    if indexes['stopped']:
        return indexes
    keys = energy.digit_keys(ois, indexes['data'], digits, include_tail)
    items, sources, steps = {}, {}, list(indexes['steps'])
    for start in range(0, len(keys), 6):
        batch = keys[start:start + 6]
        result = read_record_values(meter, subclass, batch, stamp=stamp, pos=pos,
            scales={key: 0 for key in batch if key[4:6] == '06'}, chip=chip, timeout=timeout, quiet=quiet)
        steps.extend(result['steps'])
        rows = result['data']
        for key in batch:
            items[key] = rows[0]['items'][key] if rows else value_item(key, None, None,
                diagnostics=[dict(kind='missing_record', message=result['reason'] or '未返回记录')])
            sources[key] = result['steps']
    return operations.collection(energy.digit_rows(ois, indexes['data'], items, sources), steps)


def configured_boundary(subclass, start, *, parameters=None):
    """纯计算；缺少有效配置时抛错，无默认结算日期替代。"""
    parameters = parameters or {}
    start = datetime.strptime(start, '%Y-%m-%d %H:%M:%S') if isinstance(start, str) else start
    if subclass == 0:
        return start.replace(second=0, microsecond=0) + timedelta(minutes=1)
    if subclass == 2:
        period = parameters['minute_period']
        if type(period) is not int or not 1 <= period <= 60:
            raise ValueError('分钟周期应为1..60整数')
        return start.replace(minute=0, second=0, microsecond=0) + timedelta(minutes=(start.minute // period + 1) * period)
    if subclass == 3:
        return start.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    if subclass == 4:
        return start.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    if subclass in (8, 9, 10, 11):
        left, right = parameters[f'40{subclass:02X}0200']
        if left != right or left[0] != 0x1C or not isinstance(left[1], str):
            raise p.ReadError('双芯未配置相同有效切换时刻')
        target = datetime.strptime(left[1], '%Y-%m-%d %H:%M:%S')
        if target <= start:
            raise p.ReadError('切换时刻已经过去')
        return target
    dates = [(0, 1, None)] if subclass == 6 else []
    if subclass in (5, 17):
        raw = parameters['41160200' if subclass == 5 else '401A0203']
        if raw[0] != 1:
            raise p.ProtocolError('结算日期应为array')
        for tag, row in raw[1]:
            if tag != 2 or len(row) != (2 if subclass == 5 else 3) or any(t != 0x11 for t, _ in row):
                raise p.ProtocolError('结算日期结构错误')
            fields = [v for _, v in row]
            month, day, hour = (None, *fields) if subclass == 5 else fields
            if month == 99 and subclass == 17:
                month = None
            if (month is None or 1 <= month <= 12) and 1 <= day <= 28 and 0 <= hour <= 23:
                dates.append((hour, day, month))
    if not dates:
        raise p.ReadError('没有有效冻结边界配置')
    candidates = []
    for offset in range(25):
        year, month = divmod(start.year * 12 + start.month - 1 + offset, 12)
        for hour, day, selected_month in dates:
            if selected_month is None or selected_month == month + 1:
                target = datetime(year, month + 1, day, hour)
                if target > start:
                    candidates.append(target)
    if not candidates:
        raise p.ReadError('没有未来冻结边界')
    return min(candidates)
