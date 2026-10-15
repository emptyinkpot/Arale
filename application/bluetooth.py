"""Q/ND 10902 39/41-2023蓝牙基础操作与字段解析；每个基础操作发送一次请求。"""
from copy import deepcopy
import time
from uuid import UUID

from meterlib import p698 as p

AD_FLAGS = 0x01  # Bluetooth GAP：广播标志
AD_SHORT_NAME = 0x08  # Bluetooth GAP：设备简称
AD_COMPLETE_NAME = 0x09  # Bluetooth GAP：完整设备名称
AD_UUID128_INCOMPLETE = 0x06  # Bluetooth GAP：部分128位服务UUID
AD_UUID128_COMPLETE = 0x07  # Bluetooth GAP：完整128位服务UUID
AD_MANUFACTURER = 0xFF  # Bluetooth GAP：厂商指定数据
DEVICE_METER = 1  # Q/ND 10902 35-2023 附录G：电能表
DEVICE_COLLECTOR = 2  # Q/ND 10902 35-2023 附录G：采集器
DEVICE_HANDHELD = 3  # Q/ND 10902 35-2023 附录G：手持设备
DEVICE_TESTER = 4  # Q/ND 10902 35-2023 附录G：检测设备
DEVICE_LOAD_SWITCH = 5  # Q/ND 10902 35-2023 附录G：负荷开关
SLAVE_AUTO_PAIR = bytes.fromhex('FFFFFFFFFFFF')  # Q/ND 10902 39-2023 F.5：首从机自动配对
SLAVE_UNUSED = bytes.fromhex('FFFFFFFFFFF1')  # Q/ND 10902 39-2023 F.5：不建立连接


def _integer(value, low, high, name):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{name}必须为{low}～{high}的整数')
    return value


def _octets(value, size=None, maximum=None):
    if isinstance(value, str):
        value = bytes.fromhex(value.replace(':', '').replace('-', ''))
    if not isinstance(value, (bytes, bytearray)):
        raise ValueError('字节字段使用bytes或十六进制字符串')
    value = bytes(value)
    if size is not None and len(value) != size:
        raise ValueError(f'字节字段长度应为{size}')
    if maximum is not None and len(value) > maximum:
        raise ValueError(f'字节字段长度不能超过{maximum}')
    return value


def _text(value, size=None, maximum=None):
    if not isinstance(value, str):
        raise ValueError('visible-string使用ASCII字符串')
    try:
        raw = value.encode('ascii')
    except UnicodeEncodeError as exc:
        raise ValueError('visible-string使用ASCII字符串') from exc
    if size is not None and len(raw) != size:
        raise ValueError(f'ASCII字段长度应为{size}')
    if maximum is not None and len(raw) > maximum:
        raise ValueError(f'ASCII字段长度不能超过{maximum}')
    return value


def _port(value):
    raw = p.oad_bytes(value)
    if raw[:3] != bytes.fromhex('F20B02') or raw[3] == 0:
        raise ValueError('蓝牙端口使用F20B02xx，xx为非零端口序号')
    return raw.hex().upper()


class SchemaError(ValueError):
    def __init__(self, path, expected, actual):
        self.diagnostic = dict(kind='structure', path=path, expected=expected, actual=actual)
        super().__init__(f'{path}: expected {expected}, received {actual}')


def _field(item, tag, path):
    if not isinstance(item, (tuple, list)) or len(item) != 2 or item[0] != tag:
        raise SchemaError(path, dict(tag=tag), item)
    return item[1]


def _structure(item, count, path):
    children = _field(item, p.D_Struct, path)
    if len(children) != count:
        raise SchemaError(path, dict(fields=count), dict(fields=len(children)))
    return children


def _decode_list(oad, raw, diagnostics):
    """按表28解析；数值越界保留值并记诊断，不调用写入校验。"""
    def field(item, tag, path, *, size=None, maximum=None, low=None, high=None):
        value = _field(item, tag, path)
        if size is not None and len(value) != size:
            raise SchemaError(path, dict(length=size), dict(length=len(value)))
        if maximum is not None and len(value) > maximum:
            raise SchemaError(path, dict(max_length=maximum), dict(length=len(value)))
        if low is not None and not low <= value <= high:
            diagnostics.append(dict(kind='range', path=path, expected=[low, high], actual=value))
        return value
    def info(item, path):
        description, mac = _structure(item, 2, path)
        return dict(description=field(description, p.D_VisibleString, path+'.description', maximum=32),
                    mac=field(mac, p.D_OctetString, path+'.mac', size=6))
    def port(item, path):
        value = field(item, p.D_OAD, path)
        text = p.oad_bytes(value).hex().upper()
        if text[:6] != 'F20B02' or text[-2:] == '00':
            diagnostics.append(dict(kind='value', path=path, expected='F20B02xx, xx>0', actual=text))
        return text
    rows = _field(raw, p.D_Array, '$')
    decoded = []
    for i, item in enumerate(rows):
        path = f'$[{i}]'
        if oad == p.OAD_BLE_MODULES:
            index, module, password, mode, serial = _structure(item, 5, path)
            row = dict(index=field(index, p.D_Unsigned, path+'.index', low=1, high=255),
                info=info(module, path+'.info'),
                password=field(password, p.D_VisibleString, path+'.password', size=6),
                pairing_mode=field(mode, p.D_Enum, path+'.pairing_mode', low=0, high=3),
                serial=field(serial, p.D_OctetString, path+'.serial', size=20))
        elif oad in (p.OAD_BLE_SLAVES, p.OAD_BLE_LOCKS):
            mac, asset = _structure(item, 2, path)
            row = dict(mac=field(mac, p.D_OctetString, path+'.mac', size=6),
                asset=field(asset, p.D_OctetString, path+'.asset',
                            size=11 if oad == p.OAD_BLE_LOCKS else None, maximum=32))
        elif oad == p.OAD_BLE_CONNECTIONS:
            address, masters, slaves = _structure(item, 3, path)
            row = dict(port=port(address, path+'.port'),
                masters=[info(v, f'{path}.masters[{j}]') for j,v in enumerate(_field(masters,p.D_Array,path+'.masters'))],
                slaves=[info(v, f'{path}.slaves[{j}]') for j,v in enumerate(_field(slaves,p.D_Array,path+'.slaves'))])
        elif oad == p.OAD_BLE_PARAMETERS:
            address, power, adv, scan = _structure(item, 4, path)
            row = dict(port=port(address, path+'.port'),
                power=field(power,p.D_Unsigned,path+'.power',low=0,high=4),
                advertising_ms=field(adv,p.D_LongUnsigned,path+'.advertising_ms',low=40,high=1000),
                scanning_ms=field(scan,p.D_LongUnsigned,path+'.scanning_ms',low=55,high=110))
            if row['advertising_ms'] % 5:
                diagnostics.append(dict(kind='step', path=path+'.advertising_ms', expected='integer ms multiple of 5', actual=row['advertising_ms']))
        else:
            raise ValueError('未定义的蓝牙读取对象')
        decoded.append(row)
    return decoded


def _exchange(meter, operation, address, value=None, *, timetag=None, timeout=3.0, quiet=False):
    """执行一次事务；保留实收DAR、Data、原帧和解析诊断。"""
    request = p.encode_request(operation, 0, address, value=value, timetag=timetag)
    started = time.monotonic()
    result = dict(operation=operation, address=address, request_apdu=request,
        tx_frames=[], rx_frames=[], response_apdu=None, response_choice=None,
        response=None, dar=None, raw=None, decoded=None, diagnostics=[], error=None)
    trace = None
    try:
        response = result['response'] = meter.exchange(request, timeout=timeout, quiet=quiet)
        trace = response.get('transaction')
        result['response_apdu'] = response.get('apdu')
        if operation == 'read' and response.get('service_code') != p.C_ErrorResponse:
            raw = result['raw'] = response['values'][address]
            if isinstance(raw, p.ReadError):
                result.update(response_choice='DAR', dar=raw.dar)
            else:
                result['response_choice'] = 'Data'
                if raw != (p.D_NULL, None):
                    try:
                        result['decoded'] = _decode_list(address, raw, result['diagnostics'])
                    except SchemaError as exc:
                        result['diagnostics'].append(exc.diagnostic)
        else:
            result.update(response_choice='DAR', dar=response.get('dar'))
            result['raw'] = response.get('data')
    except Exception as exc:
        trace = getattr(exc, 'transaction', None)
        result.update(error=dict(type=type(exc).__name__, message=str(exc)), dar=getattr(exc,'dar',None))
        diagnostic = dict(kind='protocol' if isinstance(exc,p.ProtocolError) else 'transport', message=str(exc))
        for key in ('offset', 'required_size', 'available_size', 'data_offset', 'type_tag', 'input_bytes'):
            if hasattr(exc, key):
                diagnostic[key] = getattr(exc, key)
        result['diagnostics'].append(diagnostic)
    finally:
        if trace is not None:
            result['transaction'] = trace
            result.update(request_apdu=trace.get('request_apdu', request),
                          tx_frames=trace['tx_frames'], rx_frames=trace['rx_frames'])
            if result['response_apdu'] is None:
                result['response_apdu'] = trace.get('response_apdu')
        result['elapsed'] = round(time.monotonic()-started,6)
    return result


def read_modules(meter, *, timeout=3.0, quiet=False, timetag=None):
    return _exchange(meter, 'read', p.OAD_BLE_MODULES, timeout=timeout, quiet=quiet, timetag=timetag)


def read_slaves(meter, *, timeout=3.0, quiet=False, timetag=None):
    return _exchange(meter, 'read', p.OAD_BLE_SLAVES, timeout=timeout, quiet=quiet, timetag=timetag)


def read_connections(meter, *, timeout=3.0, quiet=False, timetag=None):
    return _exchange(meter, 'read', p.OAD_BLE_CONNECTIONS, timeout=timeout, quiet=quiet, timetag=timetag)


def read_parameters(meter, *, timeout=3.0, quiet=False, timetag=None):
    return _exchange(meter, 'read', p.OAD_BLE_PARAMETERS, timeout=timeout, quiet=quiet, timetag=timetag)


def read_locks(meter, *, timeout=3.0, quiet=False, timetag=None):
    return _exchange(meter, 'read', p.OAD_BLE_LOCKS, timeout=timeout, quiet=quiet, timetag=timetag)


def _devices_value(devices, locks=False):
    rows = []
    for device in devices:
        mac = _octets(device['mac'], size=6)
        asset = _octets(device['asset'], size=11 if locks else None, maximum=32)
        rows.append((p.D_Struct, [(p.D_OctetString, mac), (p.D_OctetString, asset)]))
    return p.D_Array, rows


def write_slaves(meter, devices, *, timeout=3.0, quiet=False, timetag=None):
    """写从机MAC及资产号，允许FF/F1特殊地址供脚本验证初始化行为。"""
    return _exchange(meter, 'write', p.OAD_BLE_SLAVES, _devices_value(devices), timeout=timeout, quiet=quiet, timetag=timetag)


def write_locks(meter, devices, *, timeout=3.0, quiet=False, timetag=None):
    return _exchange(meter, 'write', p.OAD_BLE_LOCKS, _devices_value(devices, locks=True), timeout=timeout, quiet=quiet, timetag=timetag)


def _parameters_value(parameters):
    rows = []
    for row in parameters:
        port = _port(row['port'])
        power = _integer(row['power'], 0, 4, '功率档')
        adv = _integer(row['advertising_ms'], 40, 1000, '广播间隔ms')
        if adv * 8 % 5:
            raise ValueError('广播间隔必须为0.625ms整数倍；整数ms编码使用5ms倍数')
        scan = _integer(row['scanning_ms'], 55, 110, '扫描间隔ms')
        rows.append((p.D_Struct, [(p.D_OAD, port), (p.D_Unsigned, power),
                                (p.D_LongUnsigned, adv), (p.D_LongUnsigned, scan)]))
    return p.D_Array, rows


def write_parameters(meter, parameters, *, timeout=3.0, quiet=False, timetag=None):
    return _exchange(meter, 'write', p.OAD_BLE_PARAMETERS, _parameters_value(parameters), timeout=timeout, quiet=quiet, timetag=timetag)


def set_enabled(meter, enabled, *, minutes=p.BLE_ENABLE_UNLIMITED, index=1, timeout=3.0, quiet=False, timetag=None):
    """开启或关闭端口；生效、广播消失及参数保持由脚本观察。"""
    if type(enabled) is not bool:
        raise ValueError('enabled使用bool')
    _integer(index, 1, 1, '规范蓝牙端口序号')
    duration = _integer(minutes, 1, 255, '授权分钟数') if enabled else 0
    return _exchange(meter, 'action', p.OMD_BLE_ENABLE,
                     (p.D_Struct, [(p.D_Unsigned, index), (p.D_Unsigned, duration)]), timeout=timeout, quiet=quiet, timetag=timetag)


def reset_port(meter, port=p.OAD_BLE_PORT, *, timeout=3.0, quiet=False, timetag=None):
    return _exchange(meter, 'action', p.OMD_BLE_RESET, (p.D_OAD, _port(port)), timeout=timeout, quiet=quiet, timetag=timetag)


def update_password(meter, password, *, port=p.OAD_BLE_PORT, timeout=3.0, quiet=False, timetag=None):
    """更新固定6字节ASCII密码；认证由已有698安全会话处理。"""
    value = (p.D_Struct, [(p.D_OAD, _port(port)), (p.D_VisibleString, _text(password, size=6))])
    return _exchange(meter, 'action', p.OMD_BLE_PASSWORD, value, timeout=timeout, quiet=quiet, timetag=timetag)


def calibration_value(pulse, meter_address, channels, *, port=p.OAD_BLE_PORT,
                      interval_ms=2, power=p.BLE_POWER_0_DBM):
    """校验并编码六字段检定Data，不执行通信。"""
    if type(pulse) is not int or pulse not in (*range(7), p.BLE_PULSE_EXIT):
        raise ValueError('脉冲类型使用规范枚举0～6或255')
    channels = list(channels)
    if not 1 <= len(channels) <= 5:
        raise ValueError('检定发射信道数量为1～5')
    return (p.D_Struct, [(p.D_OAD, _port(port)), (p.D_Enum, pulse),
        (p.D_Unsigned, _integer(interval_ms, 1, 255, '信道发送间隔ms')),
        (p.D_Unsigned, _integer(power, 0, 4, '功率档')),
        (p.D_OctetString, _octets(meter_address, size=6)),
        (p.D_Array, [(p.D_LongUnsigned, _integer(ch, 2402, 2480, '信道MHz')) for ch in channels])])


def configure_calibration(meter, pulse, meter_address, channels, *, port=p.OAD_BLE_PORT,
                          interval_ms=2, power=p.BLE_POWER_0_DBM, timeout=3.0, quiet=False, timetag=None):
    """发送完整六字段检定参数；255退出仍使用同一参数结构。"""
    value = calibration_value(pulse, meter_address, channels, port=port,
                              interval_ms=interval_ms, power=power)
    return _exchange(meter, 'action', p.OMD_BLE_CALIBRATION, value, timeout=timeout, quiet=quiet, timetag=timetag)


def snapshot_config(meter, *, timeout=3.0, quiet=False, timetag=None):
    """保存可写列表/工作参数；启停剩余时长没有可读属性，单独标明。"""
    return dict(entries={oad: _exchange(meter, 'read', oad, timeout=timeout, quiet=quiet, timetag=timetag) for oad in
        (p.OAD_BLE_SLAVES, p.OAD_BLE_PARAMETERS, p.OAD_BLE_LOCKS)},
        enable_state=None, enable_state_reason='规范未提供启停剩余授权时长读取属性')


def restore_config(meter, snapshot, *, timeout=3.0, quiet=False, timetag=None):
    """批量发送快照中的可写配置；读回由调用方显式执行。"""
    rows = []
    writers = {p.OAD_BLE_SLAVES: lambda v: _devices_value(v),
               p.OAD_BLE_LOCKS: lambda v: _devices_value(v, locks=True),
               p.OAD_BLE_PARAMETERS: _parameters_value}
    for oad, saved in snapshot.get('entries', {}).items():
        row = dict(address=oad, response=None)
        try:
            if oad not in writers:
                raise ValueError('快照地址不在可写范围')
            if saved.get('response_choice') != 'Data' or saved.get('raw') in (None, (p.D_NULL,None)):
                raise ValueError('快照未取得可恢复的Data')
            diagnostics = []
            decoded = _decode_list(oad, deepcopy(saved['raw']), diagnostics)
            if diagnostics:
                raise ValueError(f'快照值超出规范范围: {diagnostics}')
            value = writers[oad](decoded)
            row['response'] = _exchange(meter,'write',oad,value,timeout=timeout,quiet=quiet,timetag=timetag)
        except (ValueError,TypeError,KeyError) as exc:
            row['skip_reason'] = str(exc)
        rows.append(row)
    return rows


def configure_port(meter, description, mac, *, port=p.OAD_BLE_PORT, timeout=3.0, quiet=False, timetag=None):
    """表28方法127；规范注明电表暂不支持，是否发送由调用方决定。"""
    info = (p.D_Struct, [(p.D_VisibleString, _text(description, maximum=32)),
                        (p.D_OctetString, _octets(mac,size=6))])
    value = (p.D_Struct, [(p.D_OAD,_port(port)),info])
    return _exchange(meter,'action',p.OMD_BLE_CONFIGURE_PORT,value,timeout=timeout,quiet=quiet,timetag=timetag)


def mac_from_meter_address(address, device_type=DEVICE_METER):
    """通信地址十进制数字转低40bit，保留前导零输入；输出规范显示顺序。"""
    if isinstance(address, str):
        if not address.isascii() or not address.isdecimal() or len(address) > 12:
            raise ValueError('通信地址使用最多12位十进制数字')
        address = int(address)
    address = _integer(address, 0, min(999999999999, (1 << 40) - 1), '通信地址')
    device_type = _integer(device_type, 0, 63, '设备类型')
    raw = ((3 << 46) | (device_type << 40) | address).to_bytes(6, 'big')
    if not decode_mac(raw)['static_bits_valid']:
        raise ValueError('静态随机地址剩余46位不能全0或全1')
    return ':'.join(f'{v:02X}' for v in raw)


def decode_mac(mac):
    raw = _octets(mac, size=6)
    value = int.from_bytes(raw, 'big')
    random_part = value & ((1 << 46) - 1)
    return dict(mac=':'.join(f'{v:02X}' for v in raw),
        static_bits_valid=value >> 46 == 3 and random_part not in (0, (1 << 46) - 1),
        device_type=(value >> 40) & 63, meter_address=f'{value & ((1 << 40) - 1):012d}',
        address_type=None)  # 地址位模式无法证明控制器实际采用random地址类型。


def decode_advertisement(raw, *, scan_response=False):
    """解析实际AD字节串；扫描响应和广播的FF字段结构分别解析。"""
    raw = _octets(raw)
    result = dict(raw=raw, scan_response=scan_response, sections=[], errors=[],
                  service_uuids=[], manufacturers=[], names=[], unparsed=b'')
    offset = 0
    while offset < len(raw):
        length = raw[offset]
        if length == 0:
            if any(raw[offset + 1:]):
                result['errors'].append('AD结束字节后存在非零内容')
            break
        if offset + length + 1 > len(raw):
            result['errors'].append(f'偏移{offset}的AD长度超出实收数据')
            result['unparsed'] = raw[offset:]
            break
        kind, data = raw[offset + 1], raw[offset + 2:offset + length + 1]
        result['sections'].append(dict(type=kind, data=data, offset=offset))
        offset += length + 1
        if kind == AD_FLAGS:
            if len(data) == 1:
                result['flags'] = data[0]
            else:
                result['errors'].append('广播标志长度应为1')
        elif kind in (AD_SHORT_NAME, AD_COMPLETE_NAME):
            key = 'short_name' if kind == AD_SHORT_NAME else 'complete_name'
            result[key + '_raw'] = data
            name = dict(type=kind, raw=data, value=None)
            result['names'].append(name)
            try:
                result[key] = name['value'] = data.decode('utf-8')
            except UnicodeDecodeError:
                result['errors'].append('设备名称非UTF-8')
        elif kind in (AD_UUID128_COMPLETE, AD_UUID128_INCOMPLETE):
            if len(data) % 16:
                result['errors'].append('128位服务UUID长度无效')
            else:
                result['service_uuids'].extend(str(UUID(bytes=v[::-1]))
                    for v in (data[i:i+16] for i in range(0, len(data), 16)))
        elif kind == AD_MANUFACTURER:
            if scan_response:
                if len(data) != 8:
                    result['errors'].append('扫描响应厂商字段应为2字节厂商码+6字节MAC')
                else:
                    result['manufacturers'].append(dict(company_bytes=data[:2], mac_bytes=data[2:]))
            elif len(data) != 21:
                result['errors'].append('广播厂商字段应为类别1+厂商2+特征2+PIN16字节')
            else:
                pin = data[5:]
                pin_mode = 'disabled' if pin == b'\xFF' * 16 else 'ciphertext_unspecified'
                if pin[6:] == b'\xFF' * 10 and all(v < 128 for v in pin[:6]):
                    pin_mode = 'plaintext_fallback'
                result['manufacturers'].append(dict(device_type=data[0], company_bytes=data[1:3],
                    feature_code=int.from_bytes(data[3:5], 'little'), pin=pin, pin_mode=pin_mode))
    return result
