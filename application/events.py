"""事件配置、次数、记录和一次清零操作。"""
from application.result import recorded
from application import objects, operations
from meterlib import p698

def _config_fields(definition, fields, scales):
    known = definition['config']
    aliases = {item['oad']: item for item in known.values()}
    overrides = {p698.oad_bytes(key).hex().upper(): value
                 for key, value in (scales or {}).items()}
    fields = tuple(known) if fields is None else (
        (fields,) if isinstance(fields, (str, int, bytes)) else tuple(fields))
    if not fields:
        raise ValueError('没有已定义的配置项；显式指定事件配置OAD')
    selected = {}
    prefix = f'30{definition["code"]:02X}'
    for field in fields:
        if field in known:
            item = dict(known[field])
        else:
            key = p698.oad_bytes(field).hex().upper()
            item = dict(aliases.get(key, {'oad': key, 'scale': None, 'unit': None}))
        key = item['oad']
        if not key.startswith(prefix):
            raise ValueError(f'{key}不属于事件{prefix}')
        if key in (entry['oad'] for entry in selected.values()):
            raise ValueError(f'重复配置项：{key}')
        if key in overrides:
            item['scale'] = overrides[key]
        selected[field] = item
    return selected

def _config_scale(template, scale):
    tag, value = template
    if tag in (1, 2):
        plans = scale if isinstance(scale, tuple) else (scale,) * len(value)
        if len(plans) != len(value):
            raise p698.ProtocolError('配置倍率与复合字段数量不符')
        return tuple(_config_scale(child, plan) for child, plan in zip(value, plans))
    return scale if tag in (5, 6, 15, 16, 17, 18, 20, 21, 22, 23, 24) else None


def event_codes():
    return sorted(objects.EVENT_DEFINITIONS)


@recorded
def read_event_config(meter, event, fields=None, *, scales=None, chip='管理芯', timeout=3.0, quiet=False):
    definition = objects.event_definition(event)
    selected = _config_fields(definition, fields, scales)
    plans = {item['oad']: item['scale'] for item in selected.values() if item['scale'] is not None}
    result = operations.read_values(meter, [item['oad'] for item in selected.values()], scales=plans,
                                    chip=chip, timeout=timeout, quiet=quiet)
    for field in selected.values():
        item = result['data']['items'][field['oad']]
        if field['unit'] is not None:
            item['unit'] = field['unit']
    result['data'].update(code=definition['code'], name=definition['name'], fields=selected)
    return result


@recorded
def write_event_config(meter, event, values, *, raw=False, scales=None, timetag=None,
                       stop_on_error=True, chip='管理芯', timeout=3.0, quiet=False):
    """全部值编码验证后依次写入；不自动拨钟或进入厂内。"""
    definition = objects.event_definition(event)
    selected = _config_fields(definition, values, scales)
    steps, writes = [], []
    if not raw:
        before = operations.read_raw_values(meter, [item['oad'] for item in selected.values()],
                                            chip=chip, timeout=timeout, quiet=quiet)
        steps.extend(before['steps'])
    for field, item in selected.items():
        key = item['oad']
        if raw:
            encoded = values[field]
        else:
            template = before['data'][key]
            if isinstance(template, Exception) or template == (0, None):
                return operations.collection(dict(code=definition['code'], writes=[]), steps,
                                             stopped=True, reason='配置模板不可用')
            if item['scale'] is None:
                raise ValueError(f'{key}缺少配置倍率')
            encoded = operations.encode_object(key, values[field], template, {}, _config_scale(template, item['scale']))
        p698.encode_data(*encoded)
        writes.append(dict(field=field, oad=key, encoded=encoded, operation=None))
    stopped = False
    for item in writes:
        item['operation'] = operations.operation(meter, 'write', item['oad'], item['encoded'],
                            chip=chip, timetag=timetag, timeout=timeout, quiet=quiet)
        steps.append(item['operation'])
        if stop_on_error and operations.failed(item['operation']):
            stopped = True
            break
    return operations.collection(dict(code=definition['code'], name=definition['name'], writes=writes),
                                 steps, stopped=stopped, reason='事件配置写入停止' if stopped else None)


@recorded
def configure_event(meter, event, values, *, raw=False, scales=None, timetag=None,
                    stop_on_error=True, chip='管理芯', timeout=3.0, quiet=False):
    result = write_event_config(meter, event, values, raw=raw, scales=scales, timetag=timetag,
        stop_on_error=stop_on_error, chip=chip, timeout=timeout, quiet=quiet)
    readback = read_event_config(meter, event, tuple(values), scales=scales, chip=chip, timeout=timeout, quiet=quiet)
    result['data']['readback'] = readback
    result['steps'].extend(readback['steps'])
    for item in result['data']['writes']:
        actual = readback['data']['items'][item['oad']]
        item['matches'] = (None if actual['diagnostics'] else
                           p698.encode_data(*actual['raw']) == p698.encode_data(*item['encoded']))
        if stop_on_error and item['operation'] is not None and item['matches'] is not True:
            result.update(stopped=True, reason='事件配置回读不一致')
    return result


@recorded
def read_event_count(meter, event, *, chip='管理芯', timeout=3.0, quiet=False):
    definition = objects.event_definition(event)
    return operations.operation(meter, 'read', definition['count_oad'], chip=chip, timeout=timeout,
        quiet=quiet, decoder=lambda address, raw, diagnostics: operations.convert_object(address, raw, scale=0))


@recorded
def read_event_records(meter, event, positions=10, *, start=1, columns=None, convert=True,
                       scales=None, stop_on_empty=False, chip='管理芯', timeout=3.0, quiet=False):
    if (type(positions) is not int or type(start) is not int or positions < 1 or start < 1 or
            start + positions - 1 > 10):
        raise ValueError('记录位置范围应在1..10')
    definition = objects.event_definition(event)
    selected = definition.get('columns') if columns is None else columns
    rcsd = () if selected is None else [(0, p698.oad_bytes(key).hex().upper()) for key in selected]
    records, steps = [], []
    for pos in range(start, start + positions):
        if convert:
            result = operations.read_record_values(meter, definition['record_oad'], rsd=(9, pos), rcsd=rcsd,
                scales=scales, chip=chip, timeout=timeout, quiet=quiet)
            steps.extend(result['steps'])
            raw = result['steps'][0]
            item = dict(position=pos, operation=raw, converted=result['data'])
        else:
            raw = operations.read_records(meter, definition['record_oad'], rsd=(9, pos), rcsd=rcsd,
                                           chip=chip, timeout=timeout, quiet=quiet)
            steps.append(raw)
            item = dict(position=pos, operation=raw, converted=None)
        records.append(item)
        if stop_on_empty and (operations.failed(raw) or not raw['response'].get('rows')):
            break
    return operations.collection(records, steps)


@recorded
def read_event_row(meter, event, pos=1, *, columns=None, timestamp_column='201E0200',
                   chip='管理芯', timeout=3.0, quiet=False):
    """读取单条事件记录并投影序号和指定时间列；事务原样保存在operation中。"""
    if type(pos) is not int or not 1 <= pos <= 10:
        raise ValueError('记录位置应在1..10')
    time_oad = p698.oad_bytes(timestamp_column).hex().upper()
    selected = tuple(dict.fromkeys(('20220200', time_oad,
                                    *(p698.oad_bytes(key).hex().upper() for key in (columns or ())))))
    result = read_event_records(meter, event, 1, start=pos, columns=selected,
                                convert=False, chip=chip, timeout=timeout, quiet=quiet)
    item = result['data'][0] if result['data'] else None
    step = item['operation'] if item else (result['steps'][-1] if result['steps'] else None)
    response = step.get('response') if step else None
    rows = response.get('rows', []) if response else []
    values = rows[0] if rows else None
    seq = values.get('20220200') if values else None
    stamp = values.get(time_oad) if values else None
    if isinstance(seq, tuple):
        seq = seq[1] if len(seq) == 2 else None
    if isinstance(stamp, tuple):
        stamp = stamp[1] if len(stamp) == 2 else None
    empty = bool(step and step.get('response_choice') == 'Data' and not rows)
    reason = (step.get('error') or step.get('diagnostics') or
              (step.get('dar') if step.get('response_choice') == 'DAR' else None)) if step else None
    return dict(position=pos, seq=seq, ts=stamp, empty=empty,
                answered=bool(step and (step.get('rx_frames') or response)),
                dar=step.get('dar') if step else None, reason=reason, operation=step)


@recorded
def read_event_snapshot(meter, event, positions=10, *, columns=None, chip='管理芯', timeout=3.0, quiet=False):
    definition = objects.event_definition(event)
    count = read_event_count(meter, event, chip=chip, timeout=timeout, quiet=quiet)
    records = read_event_records(meter, event, positions, columns=columns, convert=False,
                                 chip=chip, timeout=timeout, quiet=quiet)
    return operations.collection(dict(code=definition['code'], name=definition['name'],
        record_oad=definition['record_oad'], count_oad=definition['count_oad'], count=count, records=records),
        [count] + records['steps'])


@recorded
def read_event_snapshots(meter, codes=None, *, positions=10, chip='管理芯', timeout=3.0, quiet=False):
    data, steps = {}, []
    for code in event_codes() if codes is None else codes:
        result = read_event_snapshot(meter, code, positions, chip=chip, timeout=timeout, quiet=quiet)
        data[f'{objects.event_code(code):02X}'] = result
        steps.extend(result['steps'])
    return operations.collection(data, steps)


@recorded
def clear_event(meter, event, *, execute=False, timetag=None, chip='管理芯', timeout=30, quiet=False):
    if not execute:
        raise ValueError('清零必须明确设置execute=True')
    return operations.operation(meter, 'action', objects.event_clear_omd(event), (p698.D_Integer, 0),
                                chip=chip, timetag=timetag, timeout=timeout, quiet=quiet)


@recorded
def clear_all_events(meter, *, execute=False, timetag=None, chip='管理芯', timeout=30, quiet=False):
    if not execute:
        raise ValueError('清零必须明确设置execute=True')
    return operations.operation(meter, 'action', objects.OMD_EVENT_CLEAR_ALL, (p698.D_NULL, None),
                                chip=chip, timetag=timetag, timeout=timeout, quiet=quiet)




def event_difference(before, after):
    """比较次数和记录原值，通信时刻和帧流水号不参与比较。"""
    def unwrap(value):
        return value.get('data', value)
    before, after = unwrap(before), unwrap(after)
    def payload(value):
        if value is None:
            return None
        data = unwrap(value)
        count, records = data['count'], unwrap(data['records'])
        if operations.failed(count) or any(operations.failed(row['operation']) for row in records):
            return None
        return dict(count=count['raw'], records=[dict(position=row['position'],
            csds=row['operation']['response'].get('csds'), rows=row['operation']['response'].get('rows')) for row in records])
    result = []
    for key in dict.fromkeys([*before, *after]):
        a, b = before.get(key), after.get(key)
        old, new = payload(a), payload(b)
        result.append(dict(code=key, event=unwrap(a or b)['name'], before=a, after=b,
            changed=None if old is None or new is None else old != new))
    return result
