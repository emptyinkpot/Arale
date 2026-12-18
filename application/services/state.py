"""电表运行状态的快照和恢复服务。"""
import time
from ast import literal_eval
from datetime import timedelta
from pathlib import Path
from application import meter as clocks, operations as op, freezes as freeze_services
from application.result import recorded
from common import runlog
from .common import _date


def read_timetag(meter, *, chip='管理芯', timeout=3.0, quiet=False):
    step = clocks.read_clock(meter, chip=chip, timeout=timeout, quiet=quiet)
    if op.failed(step) or step['decoded'] is None:
        return op.collection(None, [step], stopped=True, reason='未取得时间标签所需表钟')
    return op.collection((step['decoded'], (1, 1)), [step])


@recorded
def snapshot_state(meter, *, chips=('计量芯', '管理芯'), parameters=(), freezes=(), timeout=3.0, quiet=True):
    runlog.step('保存电表原态快照', f'表钟{len(chips)}芯 · 参数{len(parameters)}项 · 冻结{len(freezes)}项', status='running')
    state = dict(started=time.monotonic(), clocks={}, parameters=[], freezes=[])
    steps = []
    for chip in chips:
        step = clocks.read_clock(meter, chip=chip, timeout=timeout, quiet=quiet)
        steps.append(step)
        if op.failed(step) or step['decoded'] is None:
            runlog.step('保存电表原态快照', f'读取{chip}表钟失败', status='fail')
            return op.collection(state, steps, stopped=True, reason='保存表钟失败')
        state['clocks'][chip] = step['decoded']
    for chip, address in parameters:
        step = op.operation(meter, 'read', address, chip=chip, timeout=timeout, quiet=quiet)
        steps.append(step)
        if op.failed(step) or step['raw'] == (0, None):
            runlog.step('保存电表原态快照', f'读取参数 {address} 失败', status='fail')
            return op.collection(state, steps, stopped=True, reason='保存参数失败')
        state['parameters'].append(dict(chip=chip, oad=step['address'], value=step['raw']))
    for chip, sub in freezes:
        step = freeze_services.read_config(meter, sub, chip=chip, timeout=timeout, quiet=quiet)
        steps.append(step)
        if op.failed(step) or step['decoded'] is None:
            runlog.step('保存电表原态快照', f'读取冻结配置 {sub} 失败', status='fail')
            return op.collection(state, steps, stopped=True, reason='保存冻结配置失败')
        state['freezes'].append(dict(chip=chip, subclass=sub, entries=step['decoded']))
    runlog.step('保存电表原态快照', f'已保存表钟{len(state["clocks"])} · 参数{len(state["parameters"])} · 冻结{len(state["freezes"])}', status='ok')
    return op.collection(state, steps)


def save_state(path, state):
    """保存跨进程恢复用的快照，保留698参数的tuple、bytes类型及已过去的时间。"""
    payload = dict(state=state, saved_at=time.time(), elapsed=time.monotonic() - state['started'])
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(repr(payload), encoding='utf-8')
    temporary.replace(path)


def load_state(path):
    """读取save_state的字面量快照；将恢复计时换算到当前进程的单调时钟。"""
    payload = literal_eval(Path(path).read_text(encoding='utf-8'))
    state = payload['state']
    elapsed = payload['elapsed'] + time.time() - payload['saved_at']
    state['started'] = time.monotonic() - elapsed
    return state


def parameter(state, chip, oad):
    return next(row['value'] for row in state['parameters'] if row['chip'] == chip and row['oad'] == oad)


@recorded
def restore_state(meter, state, *, chips=None, timeout=3.0, quiet=True):
    """逐项继续恢复；返回设置、回读及差值，不加入通过标志。"""
    runlog.step('恢复电表原态', f'参数{len(state.get("parameters", []))} · 冻结{len(state.get("freezes", []))} · 表钟{len(state.get("clocks", {}))}', status='running')
    rows, steps = [], []
    failed = False

    def attempt(row, key, func):
        nonlocal failed
        try:
            result = row[key] = func()
            if 'steps' in result:
                steps.extend(result['steps'])
                failed |= result['stopped'] or any(op.failed(s) for s in result['steps'])
            else:
                steps.append(result)
                failed |= op.failed(result)
            return result
        except Exception as exc:
            # 清理阶段继续处理其余项目，异常属于该行，不能丢失先前应答。
            row[key] = None
            row.setdefault('errors', []).append(dict(stage=key, type=type(exc).__name__, message=str(exc)))
            failed = True
            return None

    for item in state.get('parameters', []):
        row = dict(kind='parameter', original=item)
        rows.append(row)
        attempt(row, 'write', lambda: op.operation(meter, 'write', item['oad'], item['value'], chip=item['chip'], timeout=timeout, quiet=quiet))
        read = attempt(row, 'readback', lambda: op.operation(meter, 'read', item['oad'], chip=item['chip'], timeout=timeout, quiet=quiet))
        row['readback_equal'] = read['raw'] == item['value'] if read and not op.failed(read) else None
        failed |= row['readback_equal'] is not True
    for item in state.get('freezes', []):
        row = dict(kind='freeze', original=item)
        rows.append(row)
        attempt(row, 'result', lambda: freeze_services.write_config(meter, item['subclass'], item['entries'], chip=item['chip'], timeout=timeout, quiet=quiet))
    clock_items = list(state.get('clocks', {}).items())
    clock_items.sort(key=lambda kv: 0 if kv[0] == '计量芯' else 1)  # 双芯表先恢复计量芯，让管理芯自动同步
    meter_clock_restored = False
    for chip, original in clock_items:
        if chips is not None and chip not in chips:
            continue
        row = dict(kind='clock', chip=chip, target=None, write=None, readback=None, gap_seconds=None)
        rows.append(row)
        try:
            target = _date(original) + timedelta(seconds=int(time.monotonic() - state['started']))
            row['target'] = str(target)
        except Exception as exc:
            row['errors'] = [dict(stage='target', type=type(exc).__name__, message=str(exc))]
            failed = True
            continue
        if chip == '管理芯' and meter_clock_restored:  # 双芯管理芯随计量芯自动同步，先等同步再核对，不强写触发 DAR=255
            read = None
            synced = False
            for poll_i in range(4):
                if poll_i > 0:
                    time.sleep(0.8)
                read = clocks.read_clock(meter, chip=chip, timeout=timeout, quiet=quiet)
                steps.append(read)
                if read and not op.failed(read) and read['decoded']:
                    try:
                        now_target = _date(original) + timedelta(seconds=int(time.monotonic() - state['started']))
                        gap = (_date(read['decoded']) - now_target).total_seconds()
                        row['target'] = str(now_target)
                        row['readback'] = read
                        row['gap_seconds'] = gap
                        if abs(gap) <= 3.0:
                            row['synced_from'] = '计量芯'
                            synced = True
                            break
                    except Exception:
                        pass
            if synced:
                continue
        w_res = attempt(row, 'write', lambda: clocks.set_clock(meter, target, chip=chip, timeout=timeout, quiet=quiet))
        read = attempt(row, 'readback', lambda: clocks.read_clock(meter, chip=chip, timeout=timeout, quiet=quiet))
        if read and not op.failed(read) and read['decoded']:
            try:
                row['gap_seconds'] = (_date(read['decoded']) - target).total_seconds()
                if chip == '计量芯' and w_res and not op.failed(w_res):
                    meter_clock_restored = True
            except Exception as exc:
                row.setdefault('errors', []).append(dict(stage='gap_seconds', type=type(exc).__name__, message=str(exc)))
                failed = True
        else:
            row.setdefault('errors', []).append(dict(stage='gap_seconds', message='未取得有效恢复后表钟'))
            failed = True
    runlog.step('恢复电表原态', f'恢复完成 ({len(rows)} 项)' if not failed else '部分恢复未完成', status='ok' if not failed else 'fail')
    return op.collection(rows, steps, stopped=failed, reason='部分恢复失败，详情见逐项应答及errors' if failed else None)


def write_parameter(meter, oad, value, *, chip='管理芯', timetag=None, timeout=3.0, quiet=False):
    write = op.operation(meter, 'write', oad, value, chip=chip, timetag=timetag, timeout=timeout, quiet=quiet)
    if op.failed(write):
        return op.collection(dict(write=write, readback=None), [write], stopped=True, reason='参数写入失败')
    read = op.operation(meter, 'read', oad, chip=chip, timeout=timeout, quiet=quiet)
    stopped = op.failed(read) or read['raw'] != value
    return op.collection(dict(write=write, readback=read), [write, read], stopped=stopped,
                         reason='参数回读失败或不一致' if stopped else None)
