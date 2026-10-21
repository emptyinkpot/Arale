"""DL/T645 DI 参数读写服务；保留表端应答及原始帧，不给出测试结论。"""
import time
from contextlib import nullcontext
from datetime import datetime

from application.result import make_operation, recorded
from meterlib import p645, transport


def _exchange_di(session, action, di, value=None, *, timeout=2.0, tag=None, what=None, quiet=False):
    if timeout <= 0:
        raise ValueError('timeout应大于0')
    if type(di) is not int or not 0 <= di <= 0xFFFFFFFF:
        raise ValueError('DI应为0..0xFFFFFFFF整数')
    frame = p645.read_di(di) if action == 'read' else p645.write_di(di, value)
    result = make_operation(f'{action}_645_di', f'{di:08X}', chip='管理芯',
        requested_at=datetime.now().isoformat(timespec='milliseconds'), request_apdu=frame)
    started = time.monotonic()
    try:
        lock = getattr(session, 'locked', None)
        context = lock() if callable(lock) else getattr(session, '_lock', nullcontext())
        with context:
            link = session.require_open() if callable(getattr(session, 'require_open', None)) else session
            result['tx_frames'].append(frame)
            rx = transport.exchange_bytes(link, frame, wait=timeout,
                tag=tag or f'{action}_di_{di:08X}', peer='管理芯',
                what=what or f'645 DI {di:08X}', quiet=quiet)
        result['rx_frames'].append(rx)
        command, body, reason = p645.decode_645_reply(rx)
        result['response'] = dict(command=command, body=body, reason=reason)
        result['response_apdu'] = body or None
        if command in (0x91, 0x94, 0xD4):
            result['response_choice'] = 'Data'
        result['raw'] = dict(command=command, body=body)
        if action == 'read' and command == 0x91:
            value_bytes, mismatch = p645.decode_di_read(rx, di)
            if mismatch:
                result['diagnostics'].append(dict(kind='protocol', message=mismatch))
            else:
                result['decoded'] = value_bytes
        elif action == 'write' and command == 0x94:
            result['decoded'] = True
        elif action == 'write' and command == 0xD4:
            result['decoded'] = False
            result['diagnostics'].append(dict(kind='meter', message=reason or '645写入被拒'))
        else:
            result['diagnostics'].append(dict(kind='protocol', message=reason or
                ('未收到有效645应答' if command is None else '645应答命令与请求不匹配')))
    except (TimeoutError, OSError, RuntimeError) as exc:
        result.update(error=dict(type=type(exc).__name__, message=str(exc)))
        result['diagnostics'].append(dict(kind='transport', message=str(exc)))
        trace = getattr(exc, 'transaction', None)
        if trace:
            result['transaction'] = trace
            result['tx_frames'] = trace.get('tx_frames', result['tx_frames'])
            result['rx_frames'] = trace.get('rx_frames', result['rx_frames'])
    finally:
        result['answered_at'] = datetime.now().isoformat(timespec='milliseconds')
        result['elapsed'] = round(time.monotonic() - started, 6)
    return result


@recorded
def read_di(session, di, *, timeout=2.0, tag=None, what=None, quiet=False):
    """读取任意DI；decoded为验证DI回显后的原始数据域字节。"""
    return _exchange_di(session, 'read', di, timeout=timeout, tag=tag, what=what, quiet=quiet)


@recorded
def write_di(session, di, value, *, timeout=2.0, tag=None, what=None, quiet=False):
    """写入任意DI；value由调用方按该DI的数据结构编码，返回完整事务结果。"""
    return _exchange_di(session, 'write', di, value, timeout=timeout, tag=tag, what=what, quiet=quiet)


@recorded
def read_settlement_day(session, *, timeout=2.0, quiet=False):
    """读取第1结算日，decoded为(时,日)；原始645事务随结果返回。"""
    result = read_di(session, int(p645.BILLDAY_DI_HEX, 16), timeout=timeout,
                     tag='read_billday', what='读第1结算日', quiet=quiet)
    raw = result['decoded']
    if raw is None:
        return result
    if len(raw) < 2:
        result['decoded'] = None
        result['diagnostics'].append(dict(kind='protocol', message='结算日DI数据不足2字节'))
        return result
    try:
        result['decoded'] = (p645.unbcd8(raw[-2]), p645.unbcd8(raw[-1]))
    except ValueError as exc:
        result['decoded'] = None
        result['diagnostics'].append(dict(kind='protocol', message=str(exc)))
    return result


@recorded
def write_settlement_day(session, day, *, timeout=2.0, quiet=False):
    """写第1结算日为每月day日0时；返回原始写事务，不执行测试判定。"""
    if type(day) is not int or not 1 <= day <= 31:
        raise ValueError('结算日应为1..31整数')
    value = b'\x02' + b'\x00' * 7 + bytes((p645.bcd8(0), p645.bcd8(day)))
    return write_di(session, int(p645.BILLDAY_DI_HEX, 16), value, timeout=timeout,
                    tag='wr_billday_%02d' % day,
                    what='写第1结算日=每月%d号0点' % day, quiet=quiet)
