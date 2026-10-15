# -*- coding: utf-8 -*-
"""冻结、事件和费率配置；698收发与数据解析由 Meter 提供。"""
from application import objects as _objects698
from meterlib import p698
import time
from datetime import datetime, timedelta


def configure_rate_count(meter, count, chip='管理芯'):
    """通过698设置启用的费率数量，返回实际DAR和回读数量。"""
    dar = meter.write(p698.OAD_RATE_COUNT, count,
                      type_tag=p698.D_Unsigned, chip=chip)
    actual = meter.rate_count(chip=chip)
    return {'dar': dar, 'count': actual}


DAY_CURRENT = _objects698.DAY_CURRENT
DAY_BACKUP = _objects698.DAY_BACKUP


def write_rate_config(meter, oad, value):
    """写配置并记录应答、回读；拒绝时停止本次配置操作。"""
    dar = meter.write(oad, value, chip='管理芯')
    print(f'配置写入 {oad}：DAR={dar}', flush=True)
    if dar:
        raise RuntimeError(f'{oad}写入被拒绝，DAR={dar}')
    actual = meter.read(oad, chip='管理芯')
    print(f'配置回读 {oad}：{actual}', flush=True)
    return actual


def read_day_tables(meter, backup=False):
    """读取8张日时段表，保留698类型和值用于原样恢复。"""
    return {oad: meter.read(oad, chip='管理芯')
            for oad in (DAY_BACKUP if backup else DAY_CURRENT)}


def configure_day_table(meter, number, entries):
    """entries为(小时, 分钟, 费率号)序列，写指定备用表。"""
    if not 1 <= number <= 8:
        raise ValueError('日时段表号应为1～8')
    data = (1, [(2, [(0x11, hour), (0x11, minute), (0x11, rate)])
                for hour, minute, rate in entries])
    return write_rate_config(meter, _objects698.day_table_oad(number, backup=True), data)


def activate_day_tables(meter):
    """通过约定切换生效备用表，记录跨界现场及当前表。"""
    now = datetime.strptime(meter.read_clock('管理芯'), '%Y-%m-%d %H:%M:%S')
    boundary = now.replace(second=0) + timedelta(minutes=2)
    write_rate_config(meter, p698.OAD_TIME_SWITCH_DATE, (0x1C, boundary.strftime('%Y-%m-%d %H:%M:%S')))
    trace = meter.cross_time(boundary, before=10, after=5, chip='计量芯',
                             read_chips=('计量芯', '管理芯'))
    print('时段表切换现场：', trace, flush=True)
    current = read_day_tables(meter)
    print('切换后当前表：', current, flush=True)
    return current


def snapshot_rate_config(meter):
    """保存两芯表钟、参数和每张表全部14个时段位置。"""
    state = meter.snapshot(chips=('计量芯', '管理芯'), parameters=tuple(
        ('管理芯', oad) for oad in (p698.OAD_RATE_COUNT, p698.OAD_DAY_PERIOD_COUNT, p698.OAD_TIME_SWITCH_DATE)))
    original = state['parameters']['管理芯', p698.OAD_DAY_PERIOD_COUNT]
    try:
        write_rate_config(meter, p698.OAD_DAY_PERIOD_COUNT, (0x11, 14))
        state['day_current'] = read_day_tables(meter)
        state['day_backup'] = read_day_tables(meter, backup=True)
    finally:
        write_rate_config(meter, p698.OAD_DAY_PERIOD_COUNT, original)
    print('原费率及时段配置：', state, flush=True)
    return state


def restore_rate_config(meter, state):
    """逐项尝试恢复；某项失败仍继续恢复其它项，记录实际应答。"""
    results = []

    def attempt(label, operation):
        try:
            detail = operation()
            results.append((label, detail))
            print('恢复记录：', label, detail, flush=True)
            return True
        except Exception as exc:
            detail = f'{type(exc).__name__}: {exc}'
            results.append((label, detail))
            print('恢复异常：', label, detail, flush=True)
            return False

    params = state['parameters']
    ready = attempt('临时启用12费率', lambda: write_rate_config(meter, p698.OAD_RATE_COUNT, (0x11, 12)))
    ready = attempt('临时启用14时段', lambda: write_rate_config(meter, p698.OAD_DAY_PERIOD_COUNT, (0x11, 14))) and ready
    for current, backup in zip(DAY_CURRENT, DAY_BACKUP):
        completed = attempt(f'原当前表写入备用区 {backup}',
            lambda b=backup, c=current: write_rate_config(meter, b, state['day_current'][c]))
        ready = completed and ready
    if ready:
        attempt('切换恢复原当前表', lambda: activate_day_tables(meter))
    else:
        print('原当前表未全部写入，恢复切换未执行', flush=True)
    for oad, value in state['day_backup'].items():
        attempt(f'恢复原备用表 {oad}', lambda o=oad, v=value: write_rate_config(meter, o, v))
    for oad in (p698.OAD_DAY_PERIOD_COUNT, p698.OAD_RATE_COUNT):
        attempt(f'恢复原参数 {oad}', lambda o=oad: write_rate_config(meter, o, params['管理芯', o]))
    for chip, original in state['clocks'].items():
        def restore_clock(c=chip, value=original):
            target = (datetime.strptime(value, '%Y-%m-%d %H:%M:%S')
                      + timedelta(seconds=int(time.monotonic() - state['started']))
                      ).strftime('%Y-%m-%d %H:%M:%S')
            dar = meter.set_clock(target, chip=c)
            print('恢复表钟写入：', c, target, 'DAR=', dar, flush=True)
            return {'target': target, 'dar': dar, 'actual': meter.read_clock(c)}
        attempt(f'恢复{chip}表钟', restore_clock)
    attempt('恢复原时段切换日期', lambda: write_rate_config(
        meter, p698.OAD_TIME_SWITCH_DATE, params['管理芯', p698.OAD_TIME_SWITCH_DATE]))
    return results


def read_config(meter, kind, target, chip='管理芯', *, timeout=3.0, quiet=False):
    """读取一类配置。

    kind='freeze' 时，target 为冻结子类号，返回冻结配置项列表。
    kind='event' 时，target 为事件配置 OAD 或 OAD 序列，返回 OAD 到换算值的字典。
    """
    if kind == 'freeze':
        if type(target) is not int or not 0 <= target <= 0xFF:
            raise ValueError('冻结配置 target 应为 0..255 的子类号')
        return meter.freeze_config(target, chip)

    if kind == 'event':
        from application.events import read_event_config
        from meterlib import p698
        oads = (target,) if isinstance(target, (str, int, bytes)) else tuple(target)
        if not oads:
            raise ValueError('事件配置 OAD 序列不能为空')
        groups = {}
        for oad in oads:
            key = p698.oad_bytes(oad).hex().upper()
            if key[:2] != '30':
                raise ValueError(f'{key}不属于事件对象')
            groups.setdefault(int(key[2:4], 16), []).append(key)
        result = {}
        for code, keys in groups.items():
            result.update(read_event_config(meter, code, keys, chip,
                timeout=timeout, quiet=quiet)['values'])
        return result

    raise ValueError("kind 只能是 'freeze' 或 'event'")


BASIC_ENERGY_OADS = _objects698.BASIC_ENERGY_OADS
FREEZE_SUBCLASSES = _objects698.FREEZE_SUBCLASSES


def configure_freeze(meter, kind, *, period=None, depth=None,
                     oads=BASIC_ENERGY_OADS, chip='管理芯', channel=None,
                     keep_measurements=True):
    """配置冻结关联内容；日期和切换表由各自业务接口设置。

    周期、深度省略时沿用原配置。约定冻结配置四种切换对象。
    修改配置会清除历史记录；恢复关联配置不能恢复已清除的记录。
    返回子类号到实际回读配置的字典。
    """
    subclasses = FREEZE_SUBCLASSES[kind] if isinstance(kind, str) else (kind,)
    originals = {sub: meter.freeze_config(sub, chip) for sub in subclasses}
    result, changed = {}, []
    try:
        for sub, original in originals.items():
            selected = [row for row in original
                        if channel is None or int(row[1][4:6], 16) >> 5 == channel]
            if not selected and (period is None or depth is None):
                raise ValueError(f'冻结{sub:02X}原配置为空，需要指定周期和深度')
            prd = selected[0][0] if period is None else period
            dep = selected[0][2] if depth is None else depth
            energy = tuple(dict.fromkeys(oads))
            if channel is not None:
                energy = tuple(f'{(int(oad, 16) & ~0xE000) | (channel << 13):08X}'
                               for oad in energy)
            entries = [(prd, oad, dep) for oad in energy]
            if keep_measurements:
                entries += [(prd, oad, dep) for _, oad, _ in selected
                            if not oad.startswith('00') and not oad.startswith(('01', '02'))]
            changed.append(sub)
            result[sub] = meter.configure_freeze(sub, entries, chip, channel=channel)
    except Exception as exc:
        for sub in reversed(changed):
            try:
                meter.configure_freeze(sub, originals[sub], chip, channel=channel)
            except Exception as restore_error:
                exc.add_note(f'冻结{sub:02X}恢复原配置失败：{restore_error}')
        raise
    return result
