"""业务事务的实际结果、异常和文件记录；不生成测试结论。"""
import json
from contextvars import ContextVar
from decimal import Decimal
from functools import wraps
from typing import Any, Generic, TypeVar, TypedDict

from common import runlog


T = TypeVar('T')


class Operation(TypedDict):
    operation: str
    address: str | list[str] | None
    chip: str | bytes
    requested_at: str
    answered_at: str | None
    elapsed: float | None
    request_apdu: bytes | None
    response_apdu: bytes | None
    tx_frames: list[bytes]
    rx_frames: list[bytes]
    response: Any
    response_choice: str | None
    dar: int | None
    raw: Any
    decoded: Any
    diagnostics: list[dict]
    error: dict | None
    transaction: dict | None


class Collection(TypedDict, Generic[T]):
    data: T
    steps: list[Operation]
    stopped: bool
    reason: str | None


class ValueItem(TypedDict):
    oad: str
    raw: Any
    value: Any
    scale: Any
    unit: Any
    diagnostics: list[dict]


def make_operation(operation, address, *, chip, requested_at, request_apdu) -> Operation:
    return dict(operation=operation, address=address, chip=chip, requested_at=requested_at,
                answered_at=None, elapsed=None, request_apdu=request_apdu, response_apdu=None,
                tx_frames=[], rx_frames=[], response=None, response_choice=None, dar=None,
                raw=None, decoded=None, diagnostics=[], error=None, transaction=None)


def collection(data: T, steps=(), *, stopped=False, reason=None) -> Collection[T]:
    return dict(data=data, steps=list(steps), stopped=stopped, reason=reason)


def value_item(oad, raw, value, *, scale=None, unit=None, diagnostics=()) -> ValueItem:
    return dict(oad=oad, raw=raw, value=value, scale=scale, unit=unit,
                diagnostics=list(diagnostics))


_record_depth = ContextVar('application_record_depth', default=0)
_WIRE_FIELDS = {'tx_frames', 'rx_frames', 'request_apdu', 'response_apdu', 'apdu', 'response', 'transaction'}


def _log_value(value):
    """业务日志记录值和事务引用；原帧由Session的收发事件保存。"""
    if isinstance(value, Exception):
        result = dict(error=type(value).__name__, message=str(value), dar=getattr(value, 'dar', None))
        if hasattr(value, 'error'):
            result['error_code'] = value.error
        trace = getattr(value, 'transaction', None)
        if trace:
            result['transaction_id'] = trace.get('transaction_id')
        return result
    if isinstance(value, dict):
        trace = value.get('transaction')
        # 698事务已有原帧日志；645厂内等无事务引用的结果需直接保存原帧。
        omitted = _WIRE_FIELDS if isinstance(trace, dict) and trace.get('transaction_id') else set()
        result = {str(key): _log_value(item) for key, item in value.items() if key not in omitted}
        if isinstance(trace, dict) and trace.get('transaction_id'):
            result['transaction_id'] = trace['transaction_id']
        return result
    if isinstance(value, (tuple, list)):
        return [_log_value(item) for item in value]
    if isinstance(value, (bytes, Decimal)):
        return json_value(value)
    return value


def recorded(call):
    """记录最外层业务调用；嵌套调用的证据由返回值steps统一携带。"""
    @wraps(call)
    def invoke(*args, **kwargs):
        depth = _record_depth.get()
        token = _record_depth.set(depth + 1)
        name = f'{call.__module__}.{call.__qualname__}'
        try:
            result = call(*args, **kwargs)
        except Exception as exc:
            if depth == 0 and runlog.enabled():
                runlog.emit('application.error', name=name, error=_log_value(exc), channel='A')
            raise
        else:
            if depth == 0 and runlog.enabled():
                runlog.emit('application.result', name=name, result=_log_value(result), channel='A')
                if not kwargs.get('quiet', False):
                    if isinstance(result, dict) and 'response_choice' in result:
                        announce(dict(result, name=name))
                    else:
                        steps = result.get('steps', []) if isinstance(result, dict) else []
                        reason = result.get('reason') if isinstance(result, dict) else None
                        runlog.emit('text', message=f'业务结果 {name}：{len(steps)}次服务，' + (str(reason) if reason else '数据已记录'), channel='A')
            return result
        finally:
            _record_depth.reset(token)
    return invoke


def announce(row):
    """精简播报一条已保存的采集结果；敏感字段由调用方在输出前脱敏。"""
    choice = row.get('response_choice')
    error = row.get('error')
    if choice == 'ErrorResponse':
        detail = f'ErrorResponse error={error["code"]}({error["message"]})'
    elif choice == 'DAR':
        detail = f'DAR={row.get("dar")}'
        if error:
            detail += '；' + (error.get('message', str(error)) if isinstance(error, dict) else str(error))
    elif error:
        detail = '异常：' + (f'{error.get("type")}: {error.get("message")}' if isinstance(error, dict) else str(error))
    elif choice == 'Data':
        data = row.get('raw') if 'raw' in row else row.get('response')
        detail = 'Data=' + json.dumps(data, ensure_ascii=False, default=json_value)
    elif row.get('executed') is False:
        detail = '未执行：' + str(row.get('reason'))
    else:
        detail = '操作已返回，采集数据已保存'
    runlog.emit('application.observation', name=row.get('name', row.get('operation', '读取')),
        transport=row.get('transport'), phase=row.get('phase'),
        address=row.get('address', row.get('oad')), detail=detail, elapsed=row.get('elapsed'),
        display={'kind': 'observation', 'name': row.get('name', row.get('operation', '读取')),
        'channel': row.get('transport'), 'phase': row.get('phase'),
        'address': row.get('address', row.get('oad')), 'detail': detail,
        'elapsed': row.get('elapsed')}, channel='A')


def capture(call):
    try:
        return {'ok': True, 'data': call()}
    except Exception as exc:
        result = dict(ok=False, error=type(exc).__name__, message=str(exc),
                      dar=getattr(exc, 'dar', None), transaction=getattr(exc, 'transaction', None))
        if hasattr(exc, 'error'):
            result['error_code'] = exc.error
        return result


def json_value(value):
    if isinstance(value, bytes):
        return {'hex': value.hex().upper()}
    if isinstance(value, Exception):
        result = dict(error=type(value).__name__, message=str(value), dar=getattr(value, 'dar', None),
                      transaction=getattr(value, 'transaction', None))
        if hasattr(value, 'error'):
            result['error_code'] = value.error
        return result
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f'Unsupported evidence type: {type(value).__name__}')
