"""当前电量、费率槽、精度与尾数；冻结电量使用freezes模块。"""
from application.result import recorded
from decimal import Decimal
from application import objects, operations, meter as meter_operations
from meterlib import p698 as p


def compose_energy(energy_4, tail_raw, *, tail_scale=-6):
    if not isinstance(energy_4, (Decimal, int)) or isinstance(energy_4, bool) or type(tail_raw) is not int:
        return None
    return Decimal(energy_4) + Decimal(tail_raw).scaleb(tail_scale)


def energy_ois(ois=None):
    values = [key[:4] for key in objects.BASIC_ENERGY_OADS] if ois is None else ois
    result = []
    for oi in values:
        number = int(oi, 16) if isinstance(oi, str) else oi
        if type(number) is not int or not 0 <= number <= 0xFFFF:
            raise ValueError('电量OI应为0..65535整数或十六进制字符串')
        result.append(f'{number:04X}')
    return tuple(dict.fromkeys(result))


def slot_name(index):
    if type(index) is not int or index < 1:
        raise ValueError('费率槽索引从1开始')
    return '总槽' if index == 1 else f'费率{index - 1}'


def slot_values(oad, value):
    """把全槽电量数组展开为带明确槽位名称的业务数据。"""
    if oad[:4] not in objects.ENERGY_NAMES or not isinstance(value, list):
        return None
    return [dict(index=index, name=slot_name(index), value=item)
            for index, item in enumerate(value, 1)]


@recorded
def slot_indexes(meter, slots, *, chip='管理芯', timeout=3.0, quiet=False):
    if slots == 'all':
        count = meter_operations.read_rate_count(meter, chip=chip, timeout=timeout, quiet=quiet)
        if operations.failed(count) or count['decoded'] is None:
            return operations.collection(None, [count], stopped=True, reason='无法读取启用费率数量')
        if count['decoded'] > 254:
            return operations.collection(None, [count], stopped=True, reason='费率数量超出单字节槽索引范围')
        return operations.collection(tuple(range(1, count['decoded'] + 2)), [count])
    indexes = tuple(slots)
    if not indexes or any(type(i) is not int or not 1 <= i <= 255 for i in indexes):
        raise ValueError('slots应为all或OAD槽索引序列（1总槽，2费率1）')
    return operations.collection(indexes)


def digit_keys(ois, indexes, digits, include_tail):
    if any(d not in (2, 4) for d in digits) or not digits:
        raise ValueError('digits使用非空的2、4序列')
    attrs = [f'{d:02X}' for d in dict.fromkeys(digits)] + (['06'] if include_tail else [])
    return [oi + attr + f'{idx:02X}' for oi in ois for idx in indexes for attr in attrs]


def digit_rows(ois, indexes, items, sources):
    rows = []
    names = objects.ENERGY_NAMES
    for oi in ois:
        for idx in indexes:
            keys = {field: oi + attr + f'{idx:02X}' for field, attr in
                    (('energy_2', '02'), ('energy_4', '04'), ('tail_raw', '06'))}
            selected = {field: items.get(key) for field, key in keys.items()}
            row = dict(oi=oi, name=names.get(oi, oi), slot=idx,
                       slot_name='总槽' if idx == 1 else f'T{idx - 1}', unit=None,
                       sources={field: dict(oad=keys[field], item=item, operations=sources.get(keys[field], []))
                                for field, item in selected.items() if item is not None})
            for field in ('energy_2', 'energy_4'):
                row[field] = selected[field]['value'] if selected[field] else None
            tail = selected['tail_raw']
            raw = tail['raw'] if tail else None
            row['tail_raw'] = (raw[1] if tail and not tail['diagnostics'] and
                               isinstance(raw, tuple) and type(raw[1]) is int else None)
            row['tail_amount'] = Decimal(row['tail_raw']).scaleb(-6) if row['tail_raw'] is not None else None
            row['energy_6_composed'] = compose_energy(row['energy_4'], row['tail_raw'])
            row['unit'] = next((item['unit'] for item in selected.values() if item and item['unit'] is not None), None)
            rows.append(row)
    return rows


@recorded
def read_energy(meter, oi, *, digits=4, index=1, chip='管理芯', timeout=3.0, quiet=False, compact=False):
    attrs = {2: 2, 4: 4, 'tail': 6, 6: 8}
    if digits not in attrs or type(index) is not int or not 0 <= index <= 255:
        raise ValueError('电量精度应为2、4、tail、6；索引应为0..255')
    oi = energy_ois([oi])[0]
    return operations.read_value(meter, oi + f'{attrs[digits]:02X}{index:02X}',
                                 chip=chip, timeout=timeout, quiet=quiet, compact=compact)


@recorded
def read_energy_digits(meter, ois=None, *, slots='all', digits=(2, 4), include_tail=True,
                       chip='管理芯', timeout=3.0, quiet=False):
    ois = energy_ois(ois)
    indexes = slot_indexes(meter, slots, chip=chip, timeout=timeout, quiet=quiet)
    if indexes['stopped']:
        return indexes
    keys = digit_keys(ois, indexes['data'], digits, include_tail)
    # 尾数保留原整数；补充量按属性含义固定为10^-6。
    result = operations.read_values(meter, keys, scales={key: 0 for key in keys if key[4:6] == '06'},
                                    chip=chip, timeout=timeout, quiet=quiet)
    sources = {key: [step for step in result['steps'] if key in (step['address'] if isinstance(step['address'], list) else [step['address']])]
               for key in keys}
    return operations.collection(digit_rows(ois, indexes['data'], result['data']['items'], sources),
                                 indexes['steps'] + result['steps'])


@recorded
def read_metering_totals(meter, ois=None, *, digits=6, chip='计量芯', timeout=3.0, quiet=False):
    if digits != 6:
        raise ValueError('计量芯完整电量使用6位属性08')
    ois = energy_ois(ois)
    return operations.read_values(meter, [oi + '0801' for oi in ois],
                                  chip=chip, timeout=timeout, quiet=quiet)


@recorded
def read_energy_comparison(meter, ois=None, *, slots='all', chip='管理芯',
                           metering_chip='计量芯', timeout=3.0, quiet=False):
    """采集2/4位和尾数，仅总槽另读计量芯6位，返回组合值及有符号差值。

    各项sources保留原始结果及采集时刻；差值不包含同步或通过判定。
    """
    ois = energy_ois(ois)
    current = read_energy_digits(meter, ois, slots=slots, chip=chip, timeout=timeout, quiet=quiet)
    if current['stopped']:
        return current
    totals = (read_metering_totals(meter, ois, chip=metering_chip, timeout=timeout, quiet=quiet)
              if any(row['slot'] == 1 for row in current['data']) else operations.collection(dict(items={})))
    for row in current['data']:
        row.update(metering_energy_6=None, difference=None)
        if row['slot'] != 1:
            continue
        key = row['oi'] + '0801'
        item = totals['data']['items'][key]
        row['sources']['metering_energy_6'] = dict(oad=key, item=item,
            operations=[step for step in totals['steps'] if key in
                        (step['address'] if isinstance(step['address'], list) else [step['address']])])
        reference = item['value']
        if not item['diagnostics']:
            row['metering_energy_6'] = reference
        own = row['energy_6_composed']
        if (isinstance(own, Decimal) and isinstance(reference, (Decimal, int)) and
                not isinstance(reference, bool) and not item['diagnostics']):
            row['difference'] = own - Decimal(reference)
    return operations.collection(current['data'], current['steps'] + totals['steps'])


@recorded
def read_slots(meter, oads, *, slots='all', scales=None, compact=False,
               chip='管理芯', timeout=3.0, quiet=False):
    scales = operations.normalize_scales(scales)
    keys = [p.oad_bytes(key).hex().upper() for key in oads]
    if any(int(key[:4], 16) >= 0x1000 for key in keys):
        raise ValueError('费率槽读取仅用于电能量对象')
    indexes = slot_indexes(meter, slots, chip=chip, timeout=timeout, quiet=quiet)
    if indexes['stopped']:
        return indexes
    expanded = {key: [key[:6] + f'{idx:02X}' for idx in indexes['data']] for key in keys}
    plans = {slot: scales[key] for key, group in expanded.items() if scales and key in scales for slot in group}
    result = operations.read_values(meter, [slot for group in expanded.values() for slot in group],
        scales=plans, compact=compact, chip=chip, timeout=timeout, quiet=quiet)
    result['steps'][:0] = indexes['steps']
    return result


def energy_difference(before, after):
    """逐槽原值与差值；不比较事务时间，不对null或异常运算。"""
    def rows(value):
        return value.get('data', value) if isinstance(value, dict) else value
    old = {(r['oi'], r['slot']): r for r in (rows(before) or [])}
    new = {(r['oi'], r['slot']): r for r in (rows(after) or [])}
    result = []
    for key in dict.fromkeys([*old, *new]):
        for field in ('energy_2', 'energy_4', 'tail_raw'):
            a, b = old.get(key, {}).get(field), new.get(key, {}).get(field)
            numeric = lambda v: isinstance(v, (int, Decimal)) and not isinstance(v, bool)
            result.append(dict(oi=key[0], slot=key[1], field=field, before=a, after=b,
                               delta=b - a if numeric(a) and numeric(b) else None))
    return result
