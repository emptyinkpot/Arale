"""载波/微功率无线端口工具，依据Q/ND 10902 41-2023 §4.1、§5.8。

每次读写执行一次698事务，返回实际Data、DAR、原帧及异常。
上电计时、CCO组网和测试结论由调用脚本处理；本模块不修改供电或厂内状态。
"""
import time

from meterlib import p698 as p, transport


def _comdcb(value):
    if not isinstance(value, (bytes, bytearray, tuple, list)) or len(value) != 5:
        raise ValueError('通信参数使用5个COMDCB枚举，顺序为波特率、校验、数据位、停止位、流控')
    return p.make_comdcb(*value)


def _port(value):
    raw = p.oad_bytes(value)
    if raw[:3] != p.oad_bytes(p.OAD_PLC_PORT)[:3] or raw[3] in (0, 0xFD):
        raise ValueError('载波端口使用F20902xx；00为列表，FD仅用于当前口速率协商')
    return raw.hex().upper()


def port_oad(index):
    """按整数端口序号组合OAD，保留FD给速率协商。"""
    return _port(p.compose_oad(int(p.OAD_PLC_PORT[:4], 16), 2, index))


def port_config_value(comdcb, *, port=p.OAD_PLC_PORT):
    """生成方法128参数Data；属性2只读，配置通过ACTION发送。"""
    return p.D_Struct, [(p.D_OAD, _port(port)), (p.D_COMDCB, _comdcb(comdcb))]


def _decode_port(raw, diagnostics, path):
    if raw == (p.D_NULL, None):
        return None
    if not isinstance(raw, (tuple, list)) or len(raw) != 2 or raw[0] != p.D_Struct:
        raise p.ProtocolError(f'{path}应为端口structure')
    fields = raw[1]
    if (not isinstance(fields, (tuple, list)) or len(fields) < 2
            or any(not isinstance(item, (tuple, list)) or len(item) != 2 for item in fields[:2])
            or fields[0][0] != p.D_VisibleString or fields[1][0] != p.D_COMDCB):
        raise p.ProtocolError(f'{path}前两字段应为端口描述符visible-string和COMDCB')
    config = fields[1][1]
    try:
        _comdcb(config)
    except (ValueError, TypeError) as exc:
        diagnostics.append(dict(kind='comdcb', path=path, message=str(exc)))
    # 后续版本信息等扩展字段保持原类型和值，不按固件布局推断含义。
    return dict(description=fields[0][1], comdcb=config, extra_fields=fields[2:])


def _exchange(meter, operation, address, value=None, *, chip='管理芯', timeout=3.0,
              quiet=False, timetag=None):
    request = p.encode_request(operation, 0, address, value=value, timetag=timetag)
    started = time.monotonic()
    result = dict(operation=operation, address=address, request_apdu=request,
                  response_apdu=None, response=None, response_choice=None, raw=None,
                  decoded=None, dar=None, error=None, diagnostics=[], tx_frames=[], rx_frames=[])
    trace = None
    try:
        response = result['response'] = meter.exchange(request, chip=chip, timeout=timeout, quiet=quiet)
        trace = response.get('transaction')
        result['response_apdu'] = response.get('apdu')
        if operation == 'read' and response['service_code'] != p.C_ErrorResponse:
            raw = result['raw'] = response['values'][address]
            if isinstance(raw, p.ReadError):
                result.update(response_choice='DAR', dar=raw.dar)
            else:
                result['response_choice'] = 'Data'
                if raw != (p.D_NULL, None):
                    try:
                        if address == p.OAD_PLC_PORTS:
                            if raw[0] != p.D_Array:
                                raise p.ProtocolError('载波设备对象列表应为array')
                            result['decoded'] = [_decode_port(item, result['diagnostics'], f'$[{i}]')
                                                 for i, item in enumerate(raw[1])]
                        else:
                            result['decoded'] = _decode_port(raw, result['diagnostics'], '$')
                    except p.ProtocolError as exc:
                        result['diagnostics'].append(dict(kind='structure', message=str(exc)))
        else:
            result.update(response_choice='DAR', dar=response.get('dar'), raw=response.get('data'))
    except Exception as exc:
        trace = getattr(exc, 'transaction', None)
        result.update(error=dict(type=type(exc).__name__, message=str(exc)), dar=getattr(exc, 'dar', None))
        diagnostic = dict(kind='protocol' if isinstance(exc, p.ProtocolError) else 'transport', message=str(exc))
        for key in ('offset', 'required_size', 'available_size', 'data_offset', 'type_tag', 'input_bytes'):
            if hasattr(exc, key):
                diagnostic[key] = getattr(exc, key)
        result['diagnostics'].append(diagnostic)
    finally:
        if trace is not None:
            result.update(transaction=trace, request_apdu=trace.get('request_apdu', request),
                          tx_frames=trace['tx_frames'], rx_frames=trace['rx_frames'])
            if result['response_apdu'] is None:
                result['response_apdu'] = trace.get('response_apdu')
        result['elapsed'] = time.monotonic() - started
    return result


def read_ports(meter, *, chip='管理芯', timeout=3.0, quiet=False, timetag=None):
    """读全部载波端口；null、拒读和超时各自保留。"""
    return _exchange(meter, 'read', p.OAD_PLC_PORTS, chip=chip, timeout=timeout,
                     quiet=quiet, timetag=timetag)


def read_port_config(meter, port=p.OAD_PLC_PORT, *, chip='管理芯', timeout=3.0,
                     quiet=False, timetag=None):
    """读取指定端口描述和COMDCB；不会尝试其他对象或备用命令。"""
    return _exchange(meter, 'read', _port(port), chip=chip, timeout=timeout,
                     quiet=quiet, timetag=timetag)


def write_port_config(meter, comdcb, *, port=p.OAD_PLC_PORT, chip='管理芯',
                      timeout=3.0, quiet=False, timetag=None):
    """方法128配置指定端口；仅发送一次，不改PC串口，不附带读回。"""
    return _exchange(meter, 'action', p.OMD_PLC_CONFIGURE_PORT,
                     port_config_value(comdcb, port=port), chip=chip, timeout=timeout,
                     quiet=quiet, timetag=timetag)


def _check_local_link(meter, link, current):
    if link is not meter.require_open():
        raise ValueError('直连协商的local_link必须是当前Meter使用的载波口串口')
    settings = transport.serial_settings(link)
    if current[0] not in p.COMDCB_BAUD_RATES:
        raise ValueError('直连串口需要明确的当前波特率，自适应枚举无法确定bps')
    expected = dict(baudrate=p.COMDCB_BAUD_RATES[current[0]],
                    parity={p.COMDCB_PARITY_NONE: 'N', p.COMDCB_PARITY_ODD: 'O',
                            p.COMDCB_PARITY_EVEN: 'E'}[current[1]],
                    bytesize=current[2], stopbits=current[3],
                    xonxoff=current[4] == p.COMDCB_FLOW_SOFTWARE,
                    rtscts=current[4] == p.COMDCB_FLOW_HARDWARE, dsrdtr=False)
    if any(settings.get(key) != value for key, value in expected.items()):
        raise ValueError(f'当前COMDCB与直连串口参数不符: expected={expected!r}, actual={settings!r}')
    return settings


def negotiate_baud(meter, baud, current_comdcb, *, local_link=None, chip='管理芯',
                   timeout=3.0, quiet=False, timetag=None):
    """当前载波口协商：只替换COMDCB波特率，端口参数固定F20902FD。

    local_link显式传meter.ser时，成功应答收齐后仅切换该直连串口的波特率。
    默认不操作PC串口，适用于模块自行协商或外部通信设备管理链路的场景。
    请求必须经电表载波口到达；本函数无法从PC连接对象判断实际硬件接线。
    拒绝、超时、解析异常均不触发本地变速，不重发、不自动尝试其他速率。
    """
    current = _comdcb(current_comdcb)
    requested = p.make_comdcb(baud, *current[1:])
    if local_link is not None and baud == p.COMDCB_BAUD_ADAPTIVE:
        raise ValueError('直连串口切速需要固定的目标波特率')
    value = (p.D_Struct, [(p.D_OAD, p.OAD_PLC_NEGOTIATION), (p.D_COMDCB, requested)])
    started = time.monotonic()
    with meter.locked():
        before = _check_local_link(meter, local_link, current) if local_link is not None else None
        result = _exchange(meter, 'action', p.OMD_PLC_CONFIGURE_PORT, value,
                           chip=chip, timeout=timeout, quiet=quiet, timetag=timetag)
        result.update(previous_comdcb=current, requested_comdcb=requested,
                      local_before=before, local_change=None, local_error=None)
        if local_link is not None and result['error'] is None and result['dar'] == 0:
            try:
                result['local_change'] = transport.set_baudrate(local_link, p.COMDCB_BAUD_RATES[baud])
            except Exception as exc:
                # 电表已经接受命令；保留DAR=0及本地错误，不能将本地失败冒充设备拒绝。
                result['local_change'] = getattr(exc, 'serial_change', None)
                result['local_error'] = dict(type=type(exc).__name__, message=str(exc))
        result['elapsed'] = time.monotonic() - started
    return result
