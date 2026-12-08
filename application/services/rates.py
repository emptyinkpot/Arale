"""组合表钟和费率操作的费率配置服务。"""
from datetime import timedelta
from common import runlog
from application import meter as clocks, operations as op, meter as rates, objects
from application.result import recorded
from meterlib import p698 as p
from .common import _date
from .state import snapshot_state, restore_state, parameter, write_parameter
from .clocks import cross_time


@recorded
def snapshot_rate_config(meter, *, full_slots=False, full_period_count=None, full_config=False, timeout=3.0, quiet=True):
    """读取并备份当前费率配置。"""
    runlog.step('备份费率配置', '完整费率配置' if full_config else ('全时段槽位' if full_slots else '基础配置'))
    if full_slots and (type(full_period_count) is not int or not 1 <= full_period_count <= 255):
        raise ValueError('全位置备份需明确full_period_count')
    if full_config and (not full_slots or full_period_count != 14):
        raise ValueError('完整费率备份需full_slots=True和full_period_count=14')
    keys = [objects.OAD_RATE_COUNT, objects.OAD_DAY_PERIOD_COUNT, objects.OAD_TIME_SWITCH_DATE]
    if full_config:
        keys += [objects.OAD_ZONE_COUNT, objects.OAD_DAY_TABLE_COUNT, objects.OAD_HOLIDAY_COUNT,
                 objects.OAD_ZONE_SWITCH_DATE, objects.OAD_WEEKEND_MASK, objects.OAD_WEEKEND_TABLE]
    snapshot = snapshot_state(meter, parameters=tuple(('管理芯', key) for key in
        keys), timeout=timeout, quiet=quiet)
    if snapshot['stopped']:
        return snapshot
    state, steps = snapshot['data'], snapshot['steps']
    state.update(day_current={}, day_backup={}, full_period_count=full_period_count if full_slots else None)
    state.update(full_config=full_config, zone_current={}, zone_backup={}, holidays={})
    stopped, reason = False, None
    try:
        if full_slots:
            change = write_parameter(meter, objects.OAD_DAY_PERIOD_COUNT, (0x11, full_period_count), timeout=timeout, quiet=quiet)
            steps.extend(change['steps'])
            op.require(change)
        for backup, name in ((False, 'day_current'), (True, 'day_backup')):
            tables = rates.read_day_tables(meter, backup=backup, timeout=timeout, quiet=quiet)
            steps.extend(tables['steps'])
            for key, step in tables['data'].items():
                op.require(step)
                if step['raw'] == (0, None):
                    raise p.ReadError(f'{key}日时段表为空，无法保存恢复基线')
                state[name][key] = step['raw']
        if full_config:
            for backup, name in ((False, 'zone_current'), (True, 'zone_backup')):
                for index in range(1, 15):
                    step = rates.read_zone_table(meter, backup=backup, index=index, timeout=timeout, quiet=quiet)
                    steps.append(step)
                    op.require(step)
                    if step['raw'][0] != p.D_Struct:
                        raise p.ProtocolError('年时区单项未返回structure，无法备份')
                    state[name][step['address']] = step['raw']
            original = parameter(state, '管理芯', objects.OAD_HOLIDAY_COUNT)
            change = write_parameter(meter, objects.OAD_HOLIDAY_COUNT,
                                     (p.D_Unsigned, max(1, original[1])), timeout=timeout, quiet=quiet)
            steps.extend(change['steps'])
            op.require(change)
            step = rates.read_holidays(meter, index=1, timeout=timeout, quiet=quiet)
            steps.append(step)
            op.require(step)
            if step['raw'][0] != p.D_Struct:
                raise p.ProtocolError('公共假日单项未返回structure，无法备份')
            state['holidays'][step['address']] = step['raw']
            # 固件SET会重复最后一项补足14项，先确认原值可原样重建。
            for value in (*state['day_current'].values(), *state['day_backup'].values()):
                _day_write_value(value)
    except Exception as exc:
        stopped, reason = True, str(exc)
    finally:
        state['snapshot_restore'] = []
        for enabled, key in ((full_config, objects.OAD_HOLIDAY_COUNT), (full_slots, objects.OAD_DAY_PERIOD_COUNT)):
            if not enabled:
                continue
            row = dict(oad=key)
            state['snapshot_restore'].append(row)
            try:
                restore = row['result'] = write_parameter(meter, key,
                    parameter(state, '管理芯', key), timeout=timeout, quiet=quiet)
                steps.extend(restore['steps'])
                if restore['stopped']:
                    stopped, reason = True, f'备份后恢复{key}失败；原停止原因：{reason}'
            except Exception as exc:
                row['error'] = dict(type=type(exc).__name__, message=str(exc))
                stopped, reason = True, f'备份后恢复{key}异常：{exc}；原停止原因：{reason}'
    runlog.step('备份费率配置', reason or f"日时段 {len(state['day_current'])}/{len(state['day_backup'])} 张", status='fail' if stopped else 'ok')
    return op.collection(state, steps, stopped=stopped, reason=reason)


@recorded
def activate_day_tables(meter, boundary, *, before=10, after=5, wait_timeout=None, request_timeout=3.0, quiet=False):
    runlog.step('激活备用日时段表', f'切套点 {_date(boundary)}')
    write = rates.write_switch_date(meter, _date(boundary), timeout=request_timeout, quiet=quiet)
    steps, data = [write], dict(write=write, crossing=None, current=None)
    if op.failed(write):
        runlog.step('激活备用日时段表', '切换日期写入失败', status='fail')
        return op.collection(data, steps, stopped=True, reason='切换日期写入失败')
    crossing = cross_time(meter, boundary, before=before, after=after, wait_timeout=wait_timeout,
                          request_timeout=request_timeout, quiet=quiet, read_chips=('计量芯', '管理芯'))
    steps.extend(crossing['steps'])
    data['crossing'] = crossing
    if crossing['stopped']:
        runlog.step('激活备用日时段表', crossing['reason'] or '跨点失败', status='fail')
        return op.collection(data, steps, stopped=True, reason=crossing['reason'])
    current = rates.read_day_tables(meter, timeout=request_timeout, quiet=quiet)
    data['current'] = current
    steps.extend(current['steps'])
    stopped = any(op.failed(s) for s in current['steps'])
    runlog.step('激活备用日时段表', '生效表读取失败' if stopped else f'已切套 {_date(boundary)}', status='fail' if stopped else 'ok')
    return op.collection(data, steps, stopped=stopped, reason='生效表读取失败' if stopped else None)


@recorded
def restore_rate_config(meter, state, *, request_timeout=3.0, quiet=True):
    runlog.step('恢复费率配置', '完整费率恢复' if state.get('full_config') else '日时段与参数恢复')
    if state.get('full_config'):
        res = _restore_full_rate_config(meter, state, request_timeout=request_timeout, quiet=quiet)
        runlog.step('恢复费率配置', res.get('reason') or f"完成 {len(res.get('data') or [])} 项", status='fail' if res.get('stopped') else 'ok')
        return res
    steps, rows = [], []
    failed = False

    def record_error(label, exc):
        nonlocal failed
        failed = True
        rows.append(dict(label=label, error=dict(type=type(exc).__name__, message=str(exc))))

    def restore(label, key, value):
        nonlocal failed
        try:
            result = write_parameter(meter, key, value, timeout=request_timeout, quiet=quiet)
            steps.extend(result['steps'])
            rows.append(dict(label=label, result=result))
            failed |= result['stopped']
            return not result['stopped']
        except Exception as exc:
            record_error(label, exc)
            return False

    try:
        tables = (*state['day_current'].values(), *state['day_backup'].values())
        rate_max = max([parameter(state, '管理芯', objects.OAD_RATE_COUNT)[1]] +
                       [field[1] for table in tables if table[0] == 1 for tag, fields in table[1]
                        if tag == 2 for field in fields[-1:] if field[0] == 0x11 and 1 <= field[1] <= 12])
        period_max = state.get('full_period_count') or max(
            [parameter(state, '管理芯', objects.OAD_DAY_PERIOD_COUNT)[1]] +
            [len(table[1]) for table in tables if table[0] == 1])
        ready = restore('临时恢复费率数量', objects.OAD_RATE_COUNT, (0x11, rate_max))
        ready &= restore('临时恢复日时段数量', objects.OAD_DAY_PERIOD_COUNT, (0x11, period_max))
        if len(state['day_current']) != 8 or len(state['day_backup']) != 8:
            ready = False
        for current, backup in zip(objects.DAY_CURRENT, objects.DAY_BACKUP):
            if current in state['day_current']:
                ready &= restore('原当前表写入备用区', backup, _day_write_value(state['day_current'][current]))
        if ready:
            clock = clocks.read_clock(meter, chip='管理芯', timeout=request_timeout, quiet=quiet)
            steps.append(clock)
            op.require(clock)
            result = activate_day_tables(meter, _date(clock['decoded']).replace(second=0) + timedelta(minutes=2),
                                         request_timeout=request_timeout, quiet=quiet)
            row = dict(label='恢复当前日时段表', result=result, readback_equal=None)
            rows.append(row)
            steps.extend(result['steps'])
            if not result['stopped']:
                row['readback_equal'] = {key: step['raw'] for key, step in result['data']['current']['data'].items()} == state['day_current']
            failed |= result['stopped'] or row['readback_equal'] is not True
        else:
            failed = True
            rows.append(dict(label='恢复当前日时段表', skipped='原当前表未全部保存或写入，未执行切换'))
    except Exception as exc:
        record_error('恢复当前日时段表', exc)
    for key, value in state.get('day_backup', {}).items():
        restore('恢复备用日时段表', key, _day_write_value(value))
    remaining = dict(state, parameters=[row for row in state['parameters'] if row['oad'] != objects.OAD_TIME_SWITCH_DATE], freezes=[])
    try:
        restored = restore_state(meter, remaining, timeout=request_timeout, quiet=quiet)
        steps.extend(restored['steps'])
        rows.append(dict(label='恢复原数量和两芯表钟', result=restored))
        failed |= restored['stopped']
    except Exception as exc:
        record_error('恢复原数量和两芯表钟', exc)
    try:
        restore('恢复切换日期', objects.OAD_TIME_SWITCH_DATE, parameter(state, '管理芯', objects.OAD_TIME_SWITCH_DATE))
    except Exception as exc:
        record_error('恢复切换日期', exc)
    runlog.step('恢复费率配置', '部分费率配置恢复失败' if failed else f'已恢复 {len(rows)} 项', status='fail' if failed else 'ok')
    return op.collection(rows, steps, stopped=failed, reason='部分费率配置恢复失败，详情见逐项记录' if failed else None)


def _day_write_value(raw):
    """检查固件用末项填充的日时段表可重建，保留完整原值供写入和回读。"""
    if raw[0] != p.D_Array:
        raise p.ProtocolError('日时段表未返回array，无法恢复')
    entries = list(raw[1])
    while len(entries) > 1 and entries[-1] == entries[-2]:
        entries.pop()
    if not entries:
        raise p.ProtocolError('日时段表为空，当前SET接口无法原样恢复，停止修改')
    previous = -1
    for tag, fields in entries:
        if tag != p.D_Struct or len(fields) != 3 or any(t != p.D_Unsigned for t, _ in fields):
            raise p.ProtocolError('原日时段表结构无法恢复')
        hour, minute, rate = [v for _, v in fields]
        if not (0 <= hour <= 23 and 0 <= minute <= 59 and 1 <= rate <= objects.MAX_RATE_COUNT) or hour * 60 + minute <= previous:
            raise p.ProtocolError('原日时段表含无效值或乱序，停止修改')
        if previous >= 0 and hour * 60 + minute - previous < 15:
            raise p.ProtocolError('原日时段表间隔不足15分钟，现有SET接口无法恢复')
        previous = hour * 60 + minute
    first = entries[0][1][0][1] * 60 + entries[0][1][1][1]
    if len(entries) > 1 and 1440 - previous + first < 15:
        raise p.ProtocolError('原日时段表跨零点间隔不足15分钟，无法恢复')
    # 固件接受相同尾项并去重后重新补齐；发送原长度，供通用参数恢复逐字核对。
    return raw


@recorded
def activate_zone_table(meter, boundary, *, before=10, after=5, wait_timeout=None, request_timeout=3.0, quiet=False):
    """独立启用备用年时区表。"""
    runlog.step('激活备用年时区表', f'切套点 {_date(boundary)}')
    write = rates.write_zone_switch_date(meter, _date(boundary), timeout=request_timeout, quiet=quiet)
    steps, data = [write], dict(write=write, crossing=None, current=None)
    if op.failed(write):
        runlog.step('激活备用年时区表', '切换日期写入失败', status='fail')
        return op.collection(data, steps, stopped=True, reason='年时区切换日期写入失败')
    crossing = cross_time(meter, boundary, before=before, after=after, wait_timeout=wait_timeout,
                          request_timeout=request_timeout, quiet=quiet, read_chips=('计量芯', '管理芯'))
    data['crossing'] = crossing
    steps.extend(crossing['steps'])
    if crossing['stopped']:
        runlog.step('激活备用年时区表', crossing['reason'] or '跨点失败', status='fail')
        return op.collection(data, steps, stopped=True, reason=crossing['reason'])
    current = rates.read_zone_table(meter, timeout=request_timeout, quiet=quiet)
    data['current'] = current
    steps.append(current)
    bad = op.failed(current)
    runlog.step('激活备用年时区表', '年时区读回失败' if bad else f'已切套 {_date(boundary)}', status='fail' if bad else 'ok')
    return op.collection(data, steps, stopped=bad, reason='年时区读回失败' if bad else None)


def _restore_full_rate_config(meter, state, *, request_timeout, quiet):
    """先恢复原当前表并切套，再恢复原备用表，最后恢复表钟和原定时任务。"""
    steps, rows = [], []
    failed = False

    def attempt(label, func, *, expected=None):
        nonlocal failed
        row = dict(label=label)
        rows.append(row)
        try:
            result = row['result'] = func()
            steps.extend(result['steps'] if 'steps' in result else [result])
            bad = result.get('stopped') or any(op.failed(s) for s in (result['steps'] if 'steps' in result else [result]))
            if expected is not None:
                row['readback_equal'] = not bad and result.get('raw') == expected
                bad |= not row['readback_equal']
            failed |= bool(bad)
            return not bad
        except Exception as exc:
            row['error'] = dict(type=type(exc).__name__, message=str(exc))
            failed = True
            return False

    def write(label, key, value):
        return attempt(label, lambda: write_parameter(meter, key, value, timeout=request_timeout, quiet=quiet))

    # 远期日期不改变当前套选择；测试日期限制在2099年以前。
    for key in (objects.OAD_TIME_SWITCH_DATE, objects.OAD_ZONE_SWITCH_DATE):
        write('暂停测试切换任务', key, (p.D_DateTimeS, (8, 51, 12, 31, 23, 59, 255)))  # 固件切换日期秒字段读回FF
    ready = write('恢复时临时扩大日时段数量', objects.OAD_DAY_PERIOD_COUNT, (p.D_Unsigned, 14))
    ready &= write('恢复时启用8张日时段表', objects.OAD_DAY_TABLE_COUNT, (p.D_Unsigned, 8))
    for current, backup in zip(objects.DAY_CURRENT, objects.DAY_BACKUP):
        ready &= attempt('原当前日时段表写入备用区', lambda c=current, b=backup:
            op.operation(meter, 'write', b, _day_write_value(state['day_current'][c]), timeout=request_timeout, quiet=quiet))
    zone_ready = True
    for key, value in state['zone_current'].items():
        zone_ready &= write('原当前年时区单项写入备用区', objects.OAD_ZONE_BACKUP[:6] + key[6:], value)
    # 两个切套分别执行，某一类失败仍继续恢复另一类及其他参数。
    for ready_flag, label, activate, reader, originals in (
        (ready, '恢复当前日时段表', activate_day_tables, rates.read_day_table, state['day_current']),
        (zone_ready, '恢复当前年时区表', activate_zone_table, rates.read_zone_table, state['zone_current'])):
        if ready_flag:
            def activate_original(fn=activate):
                clock = clocks.read_clock(meter, chip='管理芯', timeout=request_timeout, quiet=quiet)
                steps.append(clock)
                boundary = _date(op.decoded(clock)).replace(second=0) + timedelta(minutes=2)
                return fn(meter, boundary, request_timeout=request_timeout, quiet=quiet)
            attempt(label, activate_original)
            for key, raw in originals.items():
                index = int(key[6:], 16)
                attempt('检查原当前表恢复值', lambda n=index, fn=reader:
                    fn(meter, n, timeout=request_timeout, quiet=quiet) if fn is rates.read_day_table
                    else fn(meter, index=n, timeout=request_timeout, quiet=quiet), expected=raw)
        else:
            failed = True
            rows.append(dict(label=label, skipped='原当前表未完整写入备用区，未执行切套'))
    for key, value in state['day_backup'].items():
        attempt('恢复备用日时段表', lambda k=key, v=value:
            op.operation(meter, 'write', k, _day_write_value(v), timeout=request_timeout, quiet=quiet))
        attempt('读取恢复后的备用日时段表', lambda k=key:
            op.operation(meter, 'read', k, timeout=request_timeout, quiet=quiet), expected=value)
    for key, value in state['zone_backup'].items():
        write('恢复备用年时区单项', key, value)
    write('恢复假日前临时启用第1项', objects.OAD_HOLIDAY_COUNT,
          (p.D_Unsigned, max(1, parameter(state, '管理芯', objects.OAD_HOLIDAY_COUNT)[1])))
    for key, value in state['holidays'].items():
        write('恢复原公共假日单项', key, value)
    dates = (objects.OAD_TIME_SWITCH_DATE, objects.OAD_ZONE_SWITCH_DATE)
    remaining = dict(state, parameters=[r for r in state['parameters'] if r['oad'] not in dates], freezes=[])
    attempt('恢复原数量、特殊日配置及两芯表钟', lambda:
        restore_state(meter, remaining, timeout=request_timeout, quiet=quiet))
    for key in dates:
        write('恢复原约定切换日期', key, parameter(state, '管理芯', key))
    return op.collection(rows, steps, stopped=failed, reason='部分恢复未完成，查看逐项应答' if failed else None)
