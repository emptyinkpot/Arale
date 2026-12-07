"""通用698服务及工程量换算；每次通信保留完整事务证据。"""
from application.result import recorded
import time
from datetime import datetime

from meterlib import p698 as p
from application import objects
from application.result import collection, make_operation, value_item




def failed(step):
    return bool(step.get('error') or step.get('diagnostics') or
                (step.get('response_choice') == 'DAR' and step.get('dar') != 0))


def decoded(step):
    """需要单次服务成功的编排使用；拒绝/结构错误仍抛出，null保留。"""
    return require(step)['decoded']


def dar_value(step):
    """纯投影单次服务的整数DAR，包含非零拒绝码；不通信、不修改证据。

    通信、诊断错误及提前停止仍由require抛出；缺少有效DAR应答时抛ProtocolError。
    供需要自行记录或检查拒绝应答的调用使用。
    """
    if step.get('stopped') or step.get('error') or step.get('diagnostics') or step.get('response_choice') == 'ErrorResponse':
        require(step)
    dar = step.get('dar')
    if step.get('response_choice') != 'DAR' or type(dar) is not int or not 0 <= dar <= 255:
        raise p.ProtocolError('未取得有效的DAR应答')
    return dar


def value_map(result):
    """纯投影工程量字典；读取错误保留为ReadError。完整证据在result。"""
    require(result)
    return {key: (p.ReadError(str(item['diagnostics']), next((d.get('dar') for d in item['diagnostics'] if d.get('dar') is not None), None))
                  if item['diagnostics'] else item['value']) for key, item in result['data']['items'].items()}


def scalar_value(result):
    item = require(result)['data']
    if item['diagnostics']:
        error = item['raw']
        if isinstance(error, Exception):
            raise error
        for diagnostic in item['diagnostics']:
            if diagnostic.get('dar') is not None:
                raise p.ReadError(diagnostic['message'], diagnostic['dar'])
        raise p.ProtocolError(str(item['diagnostics']))
    return item['value']


def record_value_rows(result):
    require(result)
    return [dict(seq=row['seq'], stamp=row['stamp'], values={key: item['value'] if not item['diagnostics']
        else p.ReadError(str(item['diagnostics']), next((d.get('dar') for d in item['diagnostics']
            if d.get('dar') is not None), None)) for key, item in row['items'].items()}) for row in result['data']]


def require(step):
    """编排明确要求成功时使用；原始结果已保留，错误禁止转成零。"""
    if step.get('stopped'):
        raise p.ProtocolError(step.get('reason') or '采集提前停止')
    if step.get('response_choice') == 'ErrorResponse':
        raise p.ResponseError(step['response'])
    if step.get('error'):
        raise p.ProtocolError(str(step['error']))
    if step.get('response_choice') == 'DAR' and step.get('dar') != 0:
        raise p.ReadError(p.dar_reason(step['dar']), step['dar'])
    if step.get('diagnostics'):
        raise p.ProtocolError(str(step['diagnostics']))
    return step


def _exchange(meter, service, address, request, *, chip, timeout, quiet, decoder=None):
    if timeout <= 0:
        raise ValueError('timeout应大于0')
    began = time.monotonic()
    result = make_operation(service, address, chip=chip,
        requested_at=datetime.now().isoformat(timespec='milliseconds'), request_apdu=request)
    trace = None
    try:
        response = result['response'] = meter.exchange(request, chip=chip, timeout=timeout, quiet=quiet)
        trace = response.get('transaction')
        result['response_apdu'] = response.get('apdu')
        if response.get('service_code') == p.C_ErrorResponse:
            result.update(response_choice='ErrorResponse', raw=response,
                          error=dict(type='ErrorResponse', code=response['error'],
                                     message=p.error_response_reason(response['error'])))
        elif 'dar' in response:
            result.update(response_choice='DAR', dar=response.get('dar'), raw=response.get('data'))
        elif service in ('read', 'compact_read'):
            raw = result['raw'] = response['values'][address]
            if isinstance(raw, p.ReadError):
                result.update(response_choice='DAR', dar=raw.dar)
            else:
                result.update(response_choice='Data', decoded=None if raw == (p.D_NULL, None) else raw)
        else:
            result.update(response_choice='Data', raw=response.get('values', response.get('rows')),
                          decoded=response)
        if decoder and result['response_choice'] == 'Data' and result['raw'] != (p.D_NULL, None):
            try:
                result['decoded'] = decoder(address, result['raw'], result['diagnostics'])
            except (ValueError, TypeError, IndexError, KeyError) as exc:
                result['decoded'] = None
                result['diagnostics'].append(getattr(exc, 'diagnostic', dict(kind='structure', message=str(exc))))
    except (p.ProtocolError, p.ReadError, TimeoutError, OSError, KeyError, TypeError) as exc:
        trace = getattr(exc, 'transaction', None)
        result.update(error=dict(type=type(exc).__name__, message=str(exc)), dar=getattr(exc, 'dar', None))
        diagnostic = dict(kind='protocol' if isinstance(exc, (p.ProtocolError, p.ReadError)) else 'transport', message=str(exc))
        for key in ('offset', 'required_size', 'available_size', 'data_offset', 'type_tag', 'input_bytes'):
            if hasattr(exc, key):
                diagnostic[key] = getattr(exc, key)
        result['diagnostics'].append(diagnostic)
    finally:
        if trace is not None:
            result.update(transaction=trace, request_apdu=trace.get('request_apdu', request),
                          tx_frames=trace.get('tx_frames', []), rx_frames=trace.get('rx_frames', []))
            if result['response_apdu'] is None:
                result['response_apdu'] = trace.get('response_apdu')
        result['answered_at'] = datetime.now().isoformat(timespec='milliseconds')
        result['elapsed'] = round(time.monotonic() - began, 6)
    return result


@recorded
def operation(meter, service, address, value=None, *, chip='管理芯', timetag=None,
              timeout=3.0, quiet=False, decoder=None):
    address = p.oad_bytes(address).hex().upper()
    request = p.encode_request(service, 0, address, value=value, timetag=timetag)
    return _exchange(meter, service, address, request, chip=chip, timeout=timeout,
                     quiet=quiet, decoder=decoder)


@recorded
def read_raw_values(meter, oads, *, chip='管理芯', timeout=3.0, quiet=False, compact=False):
    """批量原始读取；每个批次的帧、拒绝和通信异常均记录。"""
    keys = list(dict.fromkeys(p.oad_bytes(key).hex().upper() for key in oads))
    fields, steps = {}, []
    service = 'compact_read_batch' if compact else 'read_batch'
    for start in range(0, len(keys), 16):
        batch = keys[start:start + 16]
        request = p.encode_request(service, 0, oads=batch)
        step = _exchange(meter, service, batch, request, chip=chip, timeout=timeout, quiet=quiet)
        steps.append(step)
        if failed(step):
            error = (p.ResponseError(step['response']) if step['response_choice'] == 'ErrorResponse'
                     else p.ReadError(str(step['error'] or step['diagnostics'] or p.dar_reason(step['dar'])), step['dar']))
            error.transaction = step['transaction']
            fields.update((key, error) for key in batch)
        else:
            fields.update(step['response']['values'])
    return collection(fields, steps)


@recorded
def read_metadata(meter, oads, *, scales=None, available=None, chip='管理芯', timeout=3.0, quiet=False):
    scales = normalize_scales(scales)
    oads = [p.oad_bytes(key).hex().upper() for key in oads]
    available = normalize_oad_map(available)
    keys = list(dict.fromkeys(key for oad in oads for key in
        p.metadata_keys(scales.get(oad, objects.conversion_plan(oad)))))
    metadata = {key: available[key] for key in keys if key in available}
    result = read_raw_values(meter, [key for key in keys if key not in metadata],
                             chip=chip, timeout=timeout, quiet=quiet)
    metadata.update(result['data'])
    return collection(metadata, result['steps'])


def _items(fields, metadata, scales):
    scales = normalize_scales(scales)
    metadata = normalize_oad_map(metadata)
    converted = convert_values(fields, metadata=metadata, scales=scales)
    result = {}
    for key, raw in fields.items():
        value = converted[key]
        diagnostics = []
        if isinstance(value, Exception):
            diagnostics.append(dict(kind='conversion', type=type(value).__name__, message=str(value),
                                    dar=getattr(value, 'dar', None)))
            value = None
        plan = (scales or {}).get(key, objects.conversion_plan(key))
        def resolve(plan):
            if isinstance(plan, tuple):
                return tuple(resolve(child) for child in plan)
            if isinstance(plan, str):
                meta = metadata.get(plan)
                return meta[1][0] if isinstance(meta, tuple) and meta[0] == 0x59 else None
            return plan
        scale = resolve(plan)
        result[key] = value_item(key, raw, value, scale=scale,
                           unit=unit_for(key, metadata, scale=scales.get(key)), diagnostics=diagnostics)
    return result


@recorded
def read_values(meter, oads, *, scales=None, metadata=None, compact=False,
                chip='管理芯', timeout=3.0, quiet=False):
    scales = normalize_scales(scales)
    raw = read_raw_values(meter, oads, chip=chip, timeout=timeout, quiet=quiet, compact=compact)
    meta = (read_metadata(meter, raw['data'], scales=scales, available=raw['data'],
                          chip=chip, timeout=timeout, quiet=quiet) if metadata is None else collection(metadata))
    return collection(dict(items=_items(raw['data'], meta['data'], scales)), raw['steps'] + meta['steps'])


@recorded
def read_value(meter, oad, *, scale=None, metadata=None, compact=False,
               chip='管理芯', timeout=3.0, quiet=False):
    key = p.oad_bytes(oad).hex().upper()
    result = read_values(meter, [key], scales={key: scale} if scale is not None else None,
                         metadata=metadata, compact=compact, chip=chip, timeout=timeout, quiet=quiet)
    result['data'] = result['data']['items'][key]
    return result


@recorded
def write_value(meter, oad, value, *, type_tag=None, scale=None, metadata=None,
                timetag=None, compact=False, chip='管理芯', timeout=3.0, quiet=False):
    key = p.oad_bytes(oad).hex().upper()
    steps = []
    if type_tag is None or type_tag in (1, 2):
        original = operation(meter, 'read', key, chip=chip, timeout=timeout, quiet=quiet)
        steps.append(original)
        if failed(original):
            return collection(None, steps, stopped=True, reason='无法读取写入模板')
        template = original['raw']
    else:
        template = (type_tag, value)
    if type_tag is not None and template[0] != type_tag:
        return collection(None, steps, stopped=True, reason=f'{key}写入类型与设备返回类型不符')
    if template[0] == p.D_NULL and value is not None:
        return collection(None, steps, stopped=True, reason=f'{key}返回null，无法确定写入类型')
    meta = (read_metadata(meter, [key], scales={key: scale} if scale is not None else None,
                          chip=chip, timeout=timeout, quiet=quiet) if metadata is None else collection(metadata))
    steps.extend(meta['steps'])
    if any(failed(step) for step in meta['steps']) or any(isinstance(item, Exception) for item in meta['data'].values()):
        return collection(None, steps, stopped=True, reason='无法读取写入倍率')
    # 在构造写请求前确认所有倍率和模板均可编码；失败时保留已执行读取。
    try:
        encoded = encode_object(key, value, template, normalize_oad_map(meta['data']), scale)
    except (ValueError, TypeError, ArithmeticError) as exc:
        return collection(dict(encoded=None, write=None, error=dict(type=type(exc).__name__, message=str(exc))),
                          steps, stopped=True, reason=f'写入编码失败: {exc}')
    step = operation(meter, 'compact_write' if compact else 'write', key, encoded,
                     chip=chip, timetag=timetag, timeout=timeout, quiet=quiet)
    return collection(dict(encoded=encoded, write=step), steps + [step], stopped=failed(step),
                      reason='写入服务失败' if failed(step) else None)


@recorded
def read_records(meter, oad, *, rsd=(0, None), rcsd=(), compact=False,
                 chip='管理芯', timeout=3.0, quiet=False):
    """紧凑读取要求显式列选；不隐式增加一次普通读取。"""
    if compact and not rcsd:
        raise ValueError('紧凑记录读取需要显式rcsd')
    key = p.oad_bytes(oad).hex().upper()
    service = 'compact_read_record' if compact else 'read_record'
    request = p.encode_request(service, 0, key, rsd=rsd, rcsd=rcsd)
    return _exchange(meter, service, key, request, chip=chip, timeout=timeout, quiet=quiet)


@recorded
def read_record_values(meter, oad, *, rsd=(0, None), rcsd=(), scales=None,
                       metadata=None, compact=False, chip='管理芯', timeout=3.0, quiet=False):
    step = read_records(meter, oad, rsd=rsd, rcsd=rcsd, compact=compact,
                        chip=chip, timeout=timeout, quiet=quiet)
    if failed(step):
        return collection(None, [step], stopped=True, reason='记录读取失败')
    response = step['response']
    keys = [f'{key:08X}' for kind, column in response['csds']
            for key in ([column] if kind == 0 else column[1])]
    meta = (read_metadata(meter, keys, scales=scales, chip=chip, timeout=timeout, quiet=quiet)
            if metadata is None and response['rows'] else collection(metadata or {}))
    return collection(convert_record_values(response, metadata=meta['data'], scales=scales),
                      [step] + meta['steps'])


def convert_object(oad, item, metadata=None, scale=None):
    metadata = normalize_oad_map(metadata)
    scale = normalize_scales({oad: scale})[p.oad_bytes(oad).hex().upper()]
    def convert(value, plan):
        if isinstance(value, Exception):
            raise value
        if value[0] == 0:
            return None
        if isinstance(plan, tuple):
            if value[0] != 2 or len(value[1]) != len(plan):
                raise p.ProtocolError(f'{oad}复合对象字段数量或类型不符')
            return [convert(child, child_plan) for child, child_plan in zip(value[1], plan)]
        if isinstance(plan, str):
            if plan not in metadata:
                raise p.ProtocolError(f'{oad}缺少倍率{plan}')
            return p.engineering_value(value, metadata[plan])
        return p.engineering_value(value, scale=plan)
    return convert(item, objects.conversion_plan(oad) if scale is None else scale)



def encode_object(oad, value, template, metadata=None, scale=None):
    metadata = normalize_oad_map(metadata)
    scale = normalize_scales({oad: scale})[p.oad_bytes(oad).hex().upper()]
    def convert(number, typed, plan):
        tag = typed[0]
        if tag == p.D_CompactArray:
            if not isinstance(number, dict) or set(number) != {'value', 'quality'}:
                raise p.ProtocolError('带品质写入需要value和quality')
            result = tag, (convert(number['value'], typed[1][0], plan), number['quality'])
            p.encode_data(*result)
            return result
        if tag == p.D_NULL:
            return p.wire_value(number, tag)
        if isinstance(plan, str):
            meta = metadata.get(plan)
            if isinstance(meta, Exception):
                raise meta
            if not meta or meta[0] != 0x59:
                raise p.ProtocolError(f'{oad}缺少Scaler_Unit {plan}')
            plan = meta[1][0]
        if tag in (p.D_Array, p.D_Struct):
            children = typed[1]
            if len(number) != len(children):
                raise p.ProtocolError(f'{oad}写入字段数量不符')
            plans = plan if isinstance(plan, tuple) else [plan] * len(children)
            if len(plans) != len(children):
                raise p.ProtocolError(f'{oad}写入倍率数量不符')
            return tag, [convert(v, child, p) for v, child, p in zip(number, children, plans)]
        return p.wire_value(number, tag, plan)
    return convert(value, template, objects.conversion_plan(oad) if scale is None else scale)



def normalize_oad_map(values):
    """统一整数、bytes及大小写字符串OAD键；不改变映射中的实际数据。"""
    return {p.oad_bytes(key).hex().upper(): value for key, value in (values or {}).items()}



def normalize_scales(scales):
    def plan(value):
        if isinstance(value, tuple):
            return tuple(plan(child) for child in value)
        return p.oad_bytes(value).hex().upper() if isinstance(value, str) else value
    return {key: plan(value) for key, value in normalize_oad_map(scales).items()}



def convert_values(fields, *, metadata=None, scales=None):
    scales = normalize_scales(scales)
    metadata = normalize_oad_map(metadata)
    result = {}
    for key, item in fields.items():
        try:
            result[key] = convert_object(key, item, metadata, scales.get(p.oad_bytes(key).hex().upper()))
        except (ValueError, TimeoutError) as exc:
            result[key] = exc
    return result



def convert_record_values(response, *, metadata=None, scales=None):
    result = dict(response, rows=[dict(row) for row in response['rows']])
    csds = result['csds']
    for row in result['rows']:
        for kind,column in csds:
            key = f'{column if kind == 0 else column[0]:08X}'
            try:
                item = row[key]
                if isinstance(item, Exception):
                    raise item
                if kind == 0:
                    row[key] = convert_values({key: item}, scales=scales, metadata=metadata)[key]
                else:
                    if item == (0, None):
                        row[key] = None
                        continue
                    if item[0] != 2 or len(item[1]) != len(column[1]):
                        raise p.ProtocolError('ROAD返回字段与关联对象不一致')
                    row[key] = {f'{child:08X}':convert_values({f'{child:08X}': value}, scales=scales, metadata=metadata)[f'{child:08X}']
                                for child,value in zip(column[1],item[1])}
            except KeyError:
                row[key] = p.ProtocolError(f'记录缺少列{key}')
            except (ValueError,TimeoutError) as exc:
                row[key] = exc
    return result



def unit_for(oad, metadata=None, *, scale=None):
    metadata = normalize_oad_map(metadata)
    plan = objects.conversion_plan(oad) if scale is None else normalize_scales({oad: scale})[p.oad_bytes(oad).hex().upper()]
    def resolve(value):
        if isinstance(value, tuple):
            return tuple(resolve(child) for child in value)
        item = metadata.get(value) if isinstance(value, str) else None
        return item[1][1] if isinstance(item, tuple) and item[0] == 0x59 else None
    return resolve(plan)

