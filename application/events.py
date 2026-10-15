# -*- coding: utf-8 -*-
"""事件配置、次数、记录及清零工具。"""
from application import objects as _objects698

from copy import deepcopy
from meterlib import p698

OVER_CURRENT_CONFIG = tuple(_objects698.EVENT_DEFINITIONS[5]['config'][key]['oad']
                            for key in ('current_lower', 'delay'))
CURRENT_OADS = (p698.OAD_CURRENT,)

# DLT698App.c 的 TAB_LossCurr：序号、发生/结束时刻，以及两时刻的四类电能量。
OVER_CURRENT_RECORD = _objects698.EVENT_DEFINITIONS[5]['source_oad']
OVER_CURRENT_COLUMNS = (
    '20220200', '201E0200', '20200200',
    '00102201', '00202201', '00302201', '00402201',
    '00108201', '00208201', '00308201', '00408201',
)


def read_overcurrent_config(meter, chip='管理芯', *, timeout=3.0, quiet=False):
    """读取过流触发下限和判定延时。"""
    return read_event_config(meter, 0x05, ('current_lower', 'delay'), chip,
                             timeout=timeout, quiet=quiet)['values']


def read_current(meter, chip='管理芯', *, timeout=3.0, quiet=False):
    """读取当前电流对象，返回698解析后的值。"""
    return meter.read_values(CURRENT_OADS, chip=chip,
                             timeout=timeout, quiet=quiet)


def read_overcurrent_records(meter, positions=10, chip='管理芯', *,
                             timeout=3.0, quiet=False):
    """读取最近过流记录，保留序号、时标、原始值和换算值。"""
    records = read_event_records(meter, 0x05, positions, chip,
        columns=OVER_CURRENT_COLUMNS, timeout=timeout, quiet=quiet)
    rows = []
    for record in records:
        if not record['ok']:
            raise p698.ReadError(record['message'], record['dar'])
        converted = record['converted']
        if not converted['ok']:
            raise p698.ProtocolError(converted['message'])
        for item, values in zip(record['data']['rows'], converted['data']['rows']):
            rows.append({'position': record['position'],
                         'seq': item.get('20220200'),
                         'occur': item.get('201E0200'),
                         'end': item.get('20200200'),
                         'raw': dict(item),
                         'values': values})
    return rows


def event_request_attr(code):
    """按业务事件定义选取记录请求属性；普通事件使用02。"""
    return _objects698.EVENT_REQUEST_ATTR.get(_event_code(code), 0x02)


def event_codes():
    """返回业务资料登记的候选事件编码。"""
    return sorted(_objects698.EVENT_DEFINITIONS)


def read_event_snapshot(meter, event_code, positions=10):
    """读取次数和原始记录，保持6-2证据格式。"""
    definition = event_definition(event_code)
    return dict(code=definition['code'], name=definition['name'],
                record_oad=definition['record_oad'], count_oad=definition['count_oad'],
                count=read_event_count(meter, event_code),
                records=read_event_records(meter, event_code, positions, convert=False))


def read_supported_event_snapshots(meter, positions=10, codes=None):
    """保留不支持对象的拒绝应答，不将候选列表当作实表支持列表。"""
    return {f'{_event_code(code):02X}': read_event_snapshot(meter, code, positions)
            for code in (event_codes() if codes is None else codes)}


def clear_all_events_698(meter, *, execute=False, timetag=True, timeout=30):
    """发送一次事件总清零，返回完整事务；测试步骤由脚本编排。"""
    from application.clearing import _clear_exchange
    method = {'omd': p698.OMD_EVENT_CLEAR_ALL, 'parameter': (p698.D_NULL, None)}
    return _clear_exchange(meter, method['omd'], method['parameter'],
                           execute, timetag, timeout)


def clear_event_698(meter, event_code, *, execute=False, timetag=True, timeout=30):
    """发送一次分项清零；保护事件允许请求以验证实表拒绝。"""
    from application.clearing import _clear_exchange
    code = _event_code(event_code)
    return _clear_exchange(meter, _objects698.event_clear_omd(code), (15, 0), execute, timetag, timeout)


def _event_code(event):
    return _objects698.event_code(event)


def event_definition(event):
    """保持业务接口，定义从业务对象资料取。"""
    return _objects698.event_definition(event)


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


def read_event_config(meter, event, fields=None, chip='管理芯', *,
                      scales=None, timeout=3.0, quiet=False):
    """读取命名配置项或显式OAD，返回原始值、换算值、倍率及单位。"""
    definition = event_definition(event)
    selected = _config_fields(definition, fields, scales)
    keys = [item['oad'] for item in selected.values()]
    plans = {item['oad']: item['scale'] for item in selected.values()
             if item['scale'] is not None}
    raw = meter.read_batch(keys, chip=chip, timeout=timeout, quiet=quiet)
    metadata = meter.value_metadata(keys, chip, plans, timeout, quiet)
    values = meter.convert_values(raw, chip, plans, timeout, quiet, metadata=metadata)
    return dict(code=definition['code'], name=definition['name'], fields=selected,
                raw=raw, values=values, metadata=metadata,
                units={item['oad']: item['unit'] for item in selected.values()})


def write_event_config(meter, event, values, chip='管理芯', *, raw=False,
                       scales=None, timetag=True, readback=True,
                       stop_on_error=True, timeout=3.0, quiet=False):
    """写命名配置或显式OAD；raw=True接收AXDR类型值，返回事务及回读。"""
    from application.clearing import capture
    definition = event_definition(event)
    selected = _config_fields(definition, values, scales)
    keys = [item['oad'] for item in selected.values()]
    plans = {item['oad']: item['scale'] for item in selected.values()
             if item['scale'] is not None}
    before = None if raw else meter.read_batch(keys, chip=chip, timeout=timeout, quiet=quiet)
    metadata = {} if raw else meter.value_metadata(keys, chip, plans, timeout, quiet)
    writes = []
    for field, item in selected.items():
        key = item['oad']
        if raw:
            encoded = values[field]
        else:
            if item['scale'] is None:
                raise ValueError(f'{key}缺少配置倍率，指定scales或使用raw=True')
            template = before[key]
            if isinstance(template, Exception):
                raise template
            encoded = p698.encode_object(key, values[field], template, metadata,
                                         _config_scale(template, item['scale']))
        p698.encode_data(*encoded)  # 全部配置值在第一次写入前完成校验。
        writes.append(dict(field=field, oad=key, encoded=encoded,
                           operation=None, readback=None, matches=None))
    for item in writes:
        def send():
            stamp = meter.read_clock(chip) if timetag else None
            request = p698.encode_request('write', 0, item['oad'], value=item['encoded'],
                timetag=(stamp, (1, 1)) if timetag else None)
            return meter.exchange(request, chip=chip, timeout=timeout, quiet=quiet)
        operation = item['operation'] = capture(send)
        dar = operation['data'].get('dar') if operation['ok'] else None
        if dar == 0 and readback:
            actual = item['readback'] = capture(lambda: meter.read(
                item['oad'], chip=chip, timeout=timeout, quiet=quiet))
            if actual['ok']:
                check = item['readback_check'] = capture(lambda:
                    p698.encode_data(*actual['data']) == p698.encode_data(*item['encoded']))
                if check['ok']:
                    item['matches'] = check['data']
        if stop_on_error and (dar != 0 or (readback and
                (not item['readback']['ok'] or item['matches'] is not True))):
            break
    return dict(code=definition['code'], name=definition['name'], before=before, writes=writes)


def _config_scale(template, scale):
    tag, value = template
    if tag in (1, 2):
        plans = scale if isinstance(scale, tuple) else (scale,) * len(value)
        if len(plans) != len(value):
            raise p698.ProtocolError('配置倍率与复合字段数量不符')
        return tuple(_config_scale(child, plan) for child, plan in zip(value, plans))
    return scale if tag in (5, 6, 15, 16, 17, 18, 20, 21, 22, 23, 24) else None


def read_event_count(meter, event, chip='管理芯', *, timeout=3.0, quiet=False):
    """独立读取事件次数，保留类型值、解码值及读取错误。"""
    from application.clearing import capture
    definition = event_definition(event)
    result = dict(oad=definition['count_oad'], **capture(lambda: meter.read(
        definition['count_oad'], chip=chip, timeout=timeout, quiet=quiet)))
    if result['ok']:
        decoded = capture(lambda: p698.convert_object(result['oad'], result['data'], scale=0))
        result['decoded'] = decoded
        if decoded['ok']:
            result['value'] = decoded['data']
    return result


def read_event_records(meter, event, positions=10, chip='管理芯', *, start=1,
                       columns=None, convert=True, scales=None, stop_on_empty=True,
                       timeout=3.0, quiet=False):
    """按位置读取事件记录；columns省略时使用实表返回的RCSD。"""
    from application.clearing import capture
    if (type(positions) is not int or type(start) is not int or
            positions < 1 or start < 1 or start + positions - 1 > 10):
        raise ValueError('记录位置范围应在1..10内')
    definition = event_definition(event)
    rcsd = () if columns is None else [(0, p698.oad_bytes(key).hex().upper()) for key in columns]
    records = []
    for pos in range(start, start + positions):
        item = dict(position=pos, **capture(lambda pos=pos: meter.read_records(
            definition['record_oad'], rsd=(9, pos), rcsd=rcsd,
            chip=chip, timeout=timeout, quiet=quiet)))
        if item['ok'] and convert:
            item['converted'] = capture(lambda: meter.convert_record_values(
                item['data'], chip, scales=scales, timeout=timeout, quiet=quiet))
        records.append(item)
        if stop_on_empty and (not item['ok'] or not item['data'].get('rows')):
            break
    return records
