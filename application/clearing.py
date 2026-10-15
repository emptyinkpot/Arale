"""电表清零、公共清零收发和证据比较；清零不自动重试。"""
from datetime import datetime
from decimal import Decimal
from application.configs import BASIC_ENERGY_OADS, FREEZE_SUBCLASSES
from meterlib import p698


def capture(call):
    try:
        return {'ok': True, 'data': call()}
    except Exception as exc:
        return {'ok': False, 'error': type(exc).__name__, 'message': str(exc),
                'dar': getattr(exc, 'dar', None)}


def read_event_evidence(meter, code, positions=10, columns=None):
    from application.events import read_event_records
    columns = ('20220200', '201E0200', '20200200') if columns is None else columns
    return read_event_records(meter, code, positions, columns=columns,
                              convert=False, stop_on_empty=False)


def read_clear_records(meter, positions=10):
    columns = ('20220200', '201E0200', '20200200', '20240200', '33000200') + tuple(
        oi + '2201' for oi in ('0010', '0020', '0050', '0060', '0070', '0080'))
    return read_event_evidence(meter, 0x13, positions, columns)


def collect_clear_evidence(meter):
    from application.events import read_event_count
    result = {'captured_at': datetime.now().isoformat(), 'energy': {}, 'freezes': {}}
    ois = tuple(oad[:4] for oad in BASIC_ENERGY_OADS)
    for chip in ('管理芯', '计量芯'):
        result['energy'][chip] = capture(lambda chip=chip: meter.read_energy_digits(
            ois, chip=chip, slots='all' if chip == '管理芯' else (1,)))
    for name, subclasses in FREEZE_SUBCLASSES.items():
        for subclass in subclasses:
            result['freezes'][f'{name}/{subclass}'] = {
                'config': capture(lambda subclass=subclass: meter.freeze_config(subclass)),
                'records': [capture(lambda pos=pos, subclass=subclass:
                    meter.read_record(subclass, (), pos=pos)) for pos in range(1, 4)]}
    result['clear_count'] = read_event_count(meter, 0x13)
    result['clear_records'] = read_clear_records(meter)
    result['program_records'] = read_event_evidence(meter, 0x12)
    # 需量对象按读取返回判定可用性，拒绝不折算为零。
    result['demand'] = capture(lambda: meter.read_batch(
        ['10100200', '10200200', '10500200', '10600200', '10700200', '10800200']))
    result['unverified'] = ['正式密钥状态拒绝', '底度禁止设值', '断电保存', '两芯清零执行顺序']
    return result


def clear_meter_698(meter, *, execute=False, timeout=30):
    """返回完整事务含请求/应答帧；必须已有真实认证连接。"""
    method = {'omd': p698.OMD_METER_CLEAR, 'parameter': (p698.D_NULL, None)}
    return _clear_exchange(meter, method['omd'], method['parameter'], execute, True,
                           timeout, require_auth=True)


def compare_clear_energy(before, after):
    """只判断成功取得的数值；清前为0、null和异常均不判通过。"""
    checks = []
    for chip in ('管理芯', '计量芯'):
        pre, post = before['energy'][chip], after['energy'][chip]
        old = {(r['oi'], r['slot']): r for r in pre.get('data', [])} if pre['ok'] else {}
        for row in post.get('data', []) if post['ok'] else []:
            key = row['oi'], row['slot']
            for field in ('energy_2', 'energy_4', 'tail_raw'):
                a, b = old.get(key, {}).get(field), row[field]
                numeric = lambda v: isinstance(v, (int, Decimal)) and not isinstance(v, bool)
                status = '未验证'
                if numeric(a) and numeric(b):
                    status = '通过' if a != 0 and b == 0 else '失败' if b != 0 else '未验证（清前已为0）'
                checks.append(dict(chip=chip, oi=key[0], slot=key[1], field=field,
                                   before=a, after=b, status=status))
        if not post['ok']:
            checks.append(dict(chip=chip, status='未验证', error=post))
    return checks



def _clear_exchange(meter, omd, value, execute, timetag, timeout, *, require_auth=False):
    """共用时间标签、组包及单次收发；认证要求由业务入口指定。"""
    if not execute:
        raise ValueError('清零必须明确设置execute=True')
    if require_auth:
        security = getattr(meter, 'security', None)
        if security is None or not security.authenticated:
            raise p698.SecurityError('清零缺少已认证的698安全连接')
    stamp = meter.read_clock('管理芯') if timetag else None
    request = p698.encode_request('action', 0, omd, value=value,
                                 timetag=(stamp, (1, 1)) if timetag else None)
    # 不自动进入厂内或认证；只发送一次，超时后由调用者读回，禁止自动重发。
    return meter.exchange(request, chip='管理芯', timeout=timeout)


def compare_event_clear(before, after, *, target=None):
    """逐项保留证据，空值和读取失败不作清除成功依据。"""
    checks = []
    def rows(snapshot):
        records = snapshot.get('records', [])
        if not records or any(not item['ok'] for item in records):
            return None
        return [row for item in records for row in item['data'].get('rows', [])]
    def count(snapshot):
        item = snapshot.get('count', {})
        if not item.get('ok'):
            return None
        def numbers(value):
            if isinstance(value, (tuple, list)) and len(value) == 2 and isinstance(value[0], int):
                tag, data = value
                if tag in (1, 2):
                    return [n for child in data for n in numbers(child)]
                return [data] if tag in (5, 6, 15, 16, 17, 18, 20, 21) and type(data) is int else []
            return []
        result = numbers(item['data'])
        return result if result else None
    for key, old in before.items():
        new = after.get(key, {})
        a, b = rows(old), rows(new)
        ca, cb = count(old), count(new)
        code = int(key, 16)
        clearing = code not in (0x13, 0x15) if target is None else code == target
        status = '未验证'
        reason = '读取失败或缺少有效记录数'
        if clearing and ca is not None and cb is not None and b is not None:
            if any(cb) or b:
                status, reason = '失败', '清后仍有次数或记录；需结合时标检查是否重新触发'
            elif any(ca):
                status, reason = '通过', '清前有记录，清后记录数为0且无记录行'
            else:
                reason = '清前记录数已为0'
        elif not clearing and a is not None and b is not None and ca is not None and cb is not None:
            if code == 0x15:
                reason = '事件清零记录允许新增；保留完整前后记录供核对，未自动判通过'
                if sum(cb) < sum(ca):
                    status, reason = '失败', '事件清零记录数减少，保护历史疑似被清除'
            else:
                status = '通过' if a and a == b and ca == cb else '失败' if a and (a != b or ca != cb) else '未验证'
                reason = '对照记录及次数；记录变化需排查期间新事件'
        checks.append(dict(event=old['name'], code=key, before_count=old['count'],
                           after_count=new.get('count'), status=status, reason=reason))
    return checks
