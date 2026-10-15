# -*- coding: utf-8 -*-
"""冻结边界、触发和记录采集；不判定固件功能。"""
import datetime
import time
from meterlib import p698
from meterlib.p698 import ProtocolError, ReadError



def configured_records(meter, chip, subclass, config, stamp, raw=False):
    """按实际配置和通道分批读全部冻结列，单批失败继续下一批。"""
    groups, result = {}, {}
    for _, oad, _ in config:
        groups.setdefault(int(oad[4:6], 16) >> 5, []).append(oad)
    for oads in groups.values():
        oads = list(dict.fromkeys(oads))
        for start in range(0, len(oads), 6):
            batch = oads[start:start+6]
            try:
                if raw:
                    rows = meter.read_record(subclass, batch, chip=chip, stamp=stamp)
                    if not rows:
                        raise ReadError(f'{chip} 50{subclass:02X}0200未返回指定时标{stamp}')
                    result.update(rows[0]['values'])
                else:
                    result.update(meter.read_values(batch, chip=chip, freeze=subclass, stamp=stamp))
            except (ValueError,TimeoutError) as exc:
                result.update((oad, exc) for oad in batch)
    for oad, value in result.items():
        print('冻结配置列', chip, f'50{subclass:02X}0200', stamp, oad, value, flush=True)
    return result



def configured_boundary(meter, subclass, start):
    """按公开配置确定触发时刻；不改费率套号、冻结对象或结算参数。"""
    if subclass == 0:
        return start.replace(second=0, microsecond=0) + datetime.timedelta(minutes=1)
    if subclass == 3:
        return start.replace(minute=0, second=0, microsecond=0) + datetime.timedelta(hours=1)
    if subclass == 4:
        return start.replace(hour=0, minute=0, second=0, microsecond=0) + datetime.timedelta(days=1)
    if subclass in (5, 6, 0x11):
        dates = [(0, 1, None)]
        if subclass in (5, 0x11):
            oad = '41160200' if subclass == 5 else '401A0203'
            data = meter.read(oad, chip='管理芯')
            if data[0] != 1:
                raise ProtocolError(f'{oad}结算配置应为数组：{data}')
            dates = []
            for i, (tag, row) in enumerate(data[1]):
                expected = 2 if subclass == 5 else 3
                if tag != 2 or len(row) != expected or any(x[0] != 0x11 for x in row):
                    raise ProtocolError(f'{oad}结算日期结构异常：{row}')
                fields = [x[1] for x in row]
                if subclass == 5:
                    day, hour = fields
                    month = None
                else:
                    month, day, hour = fields
                    if not 1 <= month <= 12:
                        if i != 0:
                            continue
                        month = None
                if 0 <= hour <= 23 and 1 <= day <= 28:
                    dates.append((hour, day, month))
            if not dates:
                if subclass == 5:
                    dates = [(0, 1, None)]
                else:
                    raise ReadError(f'{oad}没有有效阶梯结算日期，当前配置不触发阶梯结算')
        candidates = []
        for offset in range(25):
            months = start.year * 12 + start.month - 1 + offset
            year, month0 = divmod(months, 12)
            for hour, day, month in dates:
                if month is None or month == month0+1:
                    candidate = datetime.datetime(year, month0+1, day, hour)
                    if candidate > start:
                        candidates.append(candidate)
        if not candidates:
            raise ReadError('未取得有效结算边界')
        return min(candidates)
    if subclass in (8, 9, 10, 11):
        oad = f'40{subclass:02X}0200'
        left = meter.read(oad, chip='管理芯')
        right = meter.read(oad, chip='计量芯')
        if left != right or left[0] != 0x1C or not isinstance(left[1], str):
            raise ReadError(f'{oad}双芯未配置相同有效切换时刻：{left} / {right}')
        boundary = datetime.datetime.strptime(left[1], '%Y-%m-%d %H:%M:%S')
        if boundary <= start:
            raise ReadError(f'{oad}切换时刻已经过去，无法证明新增冻结')
        return boundary
    raise ValueError(f'未知冻结类{subclass}')




def wait_record(meter, name, subclass, stamp, energy, *, timeout=95):
    # 只读本次触发的时标；历史记录不会冒充本次数据。
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            rows = meter.read_record(subclass, (), stamp=stamp, chip='管理芯')
        except ProtocolError as exc:
            # 写库期间旧记录或未初始化时标可能暂时返回；完整回帧仍在日志中。
            if str(exc) not in ('指定时标读取返回了其它时标', '记录序号或时标类型错误'):
                raise
            # 有些冻结记录的时标筛选会返回最新旧记录；改按位置读取，
            # 使用设备实际返回的最新时标继续采集，避免把可读记录丢掉。
            try:
                latest = meter.read_record(subclass, (), pos=1, chip='管理芯')
            except ProtocolError:
                latest = []
            if latest and latest[0]['stamp'] >= stamp:
                actual_stamp = latest[0]['stamp']
                print('指定时标未命中，改读最新记录：', name,
                      '目标=', stamp, '实际=', actual_stamp, flush=True)
                collect_record_energy(meter, name, subclass, energy,
                                      stamp=actual_stamp)
                return True
            print('目标记录暂未就绪：', name, str(exc), flush=True)
            time.sleep(3)
            continue
        if rows:
            print('本次冻结记录：', name, rows, flush=True)
            collect_record_energy(meter, name, subclass, energy, stamp=stamp)
            return True
        time.sleep(3)
    print('本次时标未读到记录：', name, stamp, flush=True)
    return False


def write_parameter(meter, oad, value):
    dar = meter.write(oad, value, chip='管理芯')
    print('写参数：', oad, 'DAR=', dar, flush=True)
    if dar != 0:
        raise RuntimeError(f'{oad}配置被拒绝，DAR={dar}，本类触发停止')
    print('参数回读：', oad, meter.read(oad, '管理芯'), flush=True)


def collect_freezes(meter, freezes, energy):
    for name, subclass in freezes:
        if subclass == 2:  # 前面的精度采集已经自然触发分钟冻结。
            continue
        saved = None
        try:
            now = datetime.datetime.strptime(meter.read_clock('管理芯'), '%Y-%m-%d %H:%M:%S')
            if subclass in (3, 6):
                # 既有记录可能在拨回后的表钟之后；选取其后的新边界。
                try:
                    latest = meter.read_record(subclass, (), chip='管理芯')
                    print('触发前最新记录：', name, latest, flush=True)
                    if latest:
                        now = max(now, datetime.datetime.strptime(latest[0]['stamp'], '%Y-%m-%d %H:%M:%S'))
                except ProtocolError as exc:
                    print('触发前记录读取异常：', name, str(exc), flush=True)
            if subclass == 0:
                stamp = now.replace(second=0).strftime('%Y-%m-%d %H:%M:%S')
                dar = trigger_instant(meter)
                print('触发瞬时冻结：DAR=', dar, flush=True)
                if dar != 0:
                    continue
            else:
                if subclass in (8, 9, 10, 11):
                    switch = f'40{subclass:02X}0200'
                    # 备份表写成当前表，触发切换时保持当前内容不变。
                    pairs = {'8': [('40140200', '40150200')],
                             '9': [(f'401602{i:02X}', f'401702{i:02X}') for i in range(1, 9)],
                             '10': [('40180300', '40190300')],
                             '11': [('401A0200', '401B0200')]}[str(subclass)]
                    saved = meter.snapshot(chips=(), parameters=
                        tuple(('管理芯', oad) for oad in [switch] + [b for _, b in pairs]))
                    boundary = now.replace(second=0) + datetime.timedelta(minutes=3)
                    for current, backup in pairs:
                        write_parameter(meter, backup, meter.read(current, '管理芯'))
                    write_parameter(meter, switch, (0x1C, boundary.strftime('%Y-%m-%d %H:%M:%S')))
                elif subclass == 17:
                    # 原日期可能全99；通过公开698接口尝试配置每月1日0时。
                    saved = meter.snapshot(chips=(), parameters=(('管理芯', '401A0200'),))
                    table = saved['parameters']['管理芯', '401A0200']
                    fields = list(table[1])
                    fields[2] = (1, [(2, [(0x11, 99), (0x11, 1), (0x11, 0)])] * 4)
                    write_parameter(meter, '401A0200', (2, fields))
                    boundary = configured_boundary(meter, subclass, now)
                elif subclass == 5:
                    saved = meter.snapshot(chips=(), parameters=(('管理芯', '41160200'),))
                    write_parameter(meter, '41160200', (1, [
                        (2, [(0x11, 1), (0x11, 0)]),
                        (2, [(0x11, 99), (0x11, 99)]),
                        (2, [(0x11, 99), (0x11, 99)])]))
                    boundary = configured_boundary(meter, subclass, now)
                else:
                    boundary = configured_boundary(meter, subclass, now)
                stamp = boundary.strftime('%Y-%m-%d %H:%M:%S')
                print('触发跨界：', name, meter.cross_time(boundary, chip='计量芯'), flush=True)
            wait_record(meter, name, subclass, stamp, energy)
        except (ValueError, TimeoutError, RuntimeError) as exc:
            print('管理芯冻结采集异常：', name, type(exc).__name__, str(exc), flush=True)
        finally:
            if saved is not None:
                # 先恢复备份表，最后恢复切换日期，避免恢复过程中意外切换。
                saved['parameters'] = dict(reversed(list(saved['parameters'].items())))
                for label, _, detail in meter.restore(saved):
                    print('恢复回读：', label, detail, flush=True)



def trigger_instant(meter, delay=0, chip='管理芯', *, timeout=3.0, quiet=False):
    """公开698瞬时冻结动作，返回设备DAR。"""
    method = {'omd': p698.OMD_IMMEDIATE_FREEZE, 'parameter': (p698.D_LongUnsigned, 0)}
    return meter.action(method['omd'], delay, type_tag=method['parameter'][0],
                        chip=chip, timeout=timeout, quiet=quiet)


def collect_record_energy(meter, name, subclass, energy, *, stamp):
    rows = meter.read_energy_digits(energy, freeze=subclass, stamp=stamp)
    reference = {}
    if subclass == 2:
        config = meter.freeze_config(2, '计量芯')
        selected = [item for item in config if item[1][:4] in energy
                    and (int(item[1][4:6], 16) & 31) == 8
                    and item[1][-2:] == '01']
        print('计量芯分钟冻结配置：', config, flush=True)
        values = configured_records(meter, '计量芯', 2, selected, stamp)
        reference = {key[:4]: value for key, value in values.items()}
    from decimal import Decimal
    for row in rows:
        row['电类'] = energy[row['oi']]
        row['时标'] = stamp
        row['冻结类型'] = name
        other = reference.get(row['oi']) if row['slot'] == 1 else None
        row['metering_energy_6'] = other
        own = row['energy_6_composed']
        row['difference'] = own - other if isinstance(own, Decimal) and isinstance(other, Decimal) else None
        print('冻结精度数据：', row, flush=True)
    return rows
