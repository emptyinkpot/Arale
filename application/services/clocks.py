"""跨芯片表钟调整、采样和时间边界服务。"""
from common import runlog
import time
from datetime import datetime, timedelta
from application import meter as clocks, operations as op, energy
from application.result import recorded
from .common import _date


@recorded
def cross_time(meter, target, *, before=25, after=5, chip='计量芯', wait_timeout=None,
               request_timeout=3.0, poll=1.0, quiet=False, energy_oads=(), read_chips=None, slots=None):
    boundary = _date(target)
    if not isinstance(boundary, datetime) or boundary.tzinfo is not None:
        raise ValueError('target应为无时区datetime或日期字符串')
    if before < 0 or after < 0 or poll <= 0 or request_timeout <= 0:
        raise ValueError('before、after非负；poll和request_timeout大于0')
    limit = before + after + 30 if wait_timeout is None else wait_timeout
    if limit <= 0:
        raise ValueError('wait_timeout应大于0')
    boundary = boundary.replace(microsecond=0)
    runlog.step('表钟拨钟跨界', f'目标边界 {boundary} (前{before}s → 后{after}s)', status='running')
    chips = tuple(dict.fromkeys((chip,) if read_chips is None else read_chips))
    steps = []
    def capture(selected):
        data = {}
        for selected_chip in selected:
            clock = None
            for attempt in range(3):  # 计量芯走透传桥偶发单次超时，最多重试 2 次并保留全部帧证据
                clock = clocks.read_clock(meter, chip=selected_chip, timeout=request_timeout, quiet=quiet)
                steps.append(clock)
                if not op.failed(clock) and clock['decoded']:
                    break
                if attempt < 2:
                    time.sleep(0.3)
            item = dict(clock=clock['decoded'], operation=clock)
            if energy_oads:
                keys = energy_oads
                if slots is not None:
                    indexes = energy.slot_indexes(meter, slots, chip=selected_chip, timeout=request_timeout, quiet=quiet)
                    steps.extend(indexes['steps'])
                    if indexes['stopped']:
                        item.update(energy=indexes, stopped=True)
                        data[selected_chip] = item
                        continue
                    keys = [key[:6] + f'{idx:02X}' for key in keys for idx in indexes['data']]
                values = op.read_values(meter, keys, chip=selected_chip, timeout=request_timeout, quiet=quiet)
                steps.extend(values['steps'])
                item['energy'] = values
            data[selected_chip] = item
        return data
    data = dict(boundary=str(boundary), start=str(boundary - timedelta(seconds=before)),
                before=capture(chips), written=None, after=None, clock=None, set_response=None)

    def valid_clocks(readings):
        for item in readings.values():
            if item.get('stopped') or op.failed(item['operation']) or not item['clock']:
                return False
            try:
                if not isinstance(_date(item['clock']), datetime):
                    return False
            except (ValueError, TypeError):
                return False
        return True

    if not valid_clocks(data['before']):
        runlog.step('表钟拨钟跨界', '跨界前表钟读取失败', status='fail')
        return op.collection(data, steps, stopped=True, reason='跨界前表钟读取失败，未拨钟')
    began = time.monotonic()
    deadline = began + limit
    write = clocks.set_clock(meter, data['start'], chip=chip, timeout=min(request_timeout, limit), quiet=quiet)
    steps.append(write)
    data['set_response'] = write
    if op.failed(write):
        runlog.step('表钟拨钟跨界', f'拨钟失败 DAR={write.get("dar")}', status='fail')
        return op.collection(data, steps, stopped=True, reason='拨钟失败')
    data['written'] = capture(tuple(dict.fromkeys((chip, *chips))))
    if not valid_clocks(data['written']):
        runlog.step('表钟拨钟跨界', '拨钟后表钟读取失败', status='fail')
        return op.collection(data, steps, stopped=True, reason='拨钟后表钟读取失败，未确认跨界')
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        read = clocks.read_clock(meter, chip=chip, timeout=min(request_timeout, remaining), quiet=quiet)
        steps.append(read)
        reached = False
        if not op.failed(read) and read['decoded']:
            try:
                reached = _date(read['decoded']) >= boundary + timedelta(seconds=after)
            except (ValueError, TypeError):
                pass
        if reached:
            data.update(clock=read['decoded'], after=capture(chips), elapsed=time.monotonic() - began)
            if not valid_clocks(data['after']):
                runlog.step('表钟拨钟跨界', '跨界后采集表钟失败', status='fail')
                return op.collection(data, steps, stopped=True, reason='跨界后采集表钟失败')
            runlog.step('表钟拨钟跨界', f'已跨过 {boundary} (当前 {read["decoded"]})', status='ok')
            return op.collection(data, steps)
        time.sleep(min(poll, max(0, deadline - time.monotonic())))
    runlog.step('表钟拨钟跨界', f'等待跨过 {boundary} 超时', status='fail')
    return op.collection(data, steps, stopped=True, reason='等待表钟跨界超时')


def read_clock_sample(meter, chip, *, timeout=6.0):
    return clocks.read_clock(meter, chip=chip, timeout=timeout)


@recorded
def collect_clock_change(meter, offset, *, request_timeout=6.0, wait_timeout=30, samples=10):
    if samples < 1 or wait_timeout <= 0:
        raise ValueError('采样次数和等待时限应大于0')
    runlog.step(f'双芯时钟偏移测试 ({offset:+d}s)', f'对齐后偏移并采样 {samples} 轮', status='running')
    steps, data = [], dict(offset=offset, alignment=[], target=None, samples=[])
    deadline = time.monotonic() + wait_timeout
    while time.monotonic() < deadline:
        baseline = clocks.read_clock(meter, chip='管理芯', timeout=request_timeout)
        steps.append(baseline)
        if op.failed(baseline) or baseline['decoded'] is None:
            runlog.step(f'双芯时钟偏移测试 ({offset:+d}s)', '基准表钟读取失败', status='fail')
            return op.collection(data, steps, stopped=True, reason='基准表钟读取失败')
        write = clocks.set_clock(meter, baseline['decoded'], chip='计量芯', timeout=request_timeout)
        managed = clocks.read_clock(meter, chip='管理芯', timeout=request_timeout)
        measured = clocks.read_clock(meter, chip='计量芯', timeout=request_timeout)
        steps.extend((write, managed, measured))
        data['alignment'].append(dict(write=write, managed=managed, measured=measured))
        if not any(op.failed(s) for s in (write, managed, measured)) and managed['decoded'] == measured['decoded'] and measured['decoded']:
            break
        time.sleep(min(0.1, max(0, deadline - time.monotonic())))
    else:
        runlog.step(f'双芯时钟偏移测试 ({offset:+d}s)', '两芯对齐超时', status='fail')
        return op.collection(data, steps, stopped=True, reason='两芯对齐超时')
    target = _date(measured['decoded']) + timedelta(seconds=offset)
    data['target'] = str(target)
    write = clocks.set_clock(meter, target, chip='计量芯', timeout=request_timeout)
    steps.append(write)
    if op.failed(write):
        runlog.step(f'双芯时钟偏移测试 ({offset:+d}s)', '偏移拨钟失败', status='fail')
        return op.collection(data, steps, stopped=True, reason='偏移拨钟失败')
    time.sleep(1)
    for sample in range(1, samples + 1):
        readings = {chip: clocks.read_clock(meter, chip=chip, timeout=request_timeout) for chip in clocks.CHIPS}
        steps.extend(readings.values())
        difference = None if any(op.failed(s) or s['decoded'] is None for s in readings.values()) else (
            _date(readings['计量芯']['decoded']) - _date(readings['管理芯']['decoded'])).total_seconds()
        row = dict(sample=sample, readings=readings, difference=difference)
        data['samples'].append(row)
        runlog.emit("text", '偏移采集：', row, flush=True, channel='A')
    diffs = [r['difference'] for r in data['samples'] if r['difference'] is not None]
    summary = f'采样{len(diffs)}轮 差值={diffs[0]}→{diffs[-1]}s' if diffs else '无有效差值'
    runlog.step(f'双芯时钟偏移测试 ({offset:+d}s)', summary, status='ok' if diffs else 'fail')
    return op.collection(data, steps)
