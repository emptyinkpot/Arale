"""电表会话、厂内状态、安全认证、表钟、费率、清零与拉合闸操作。"""
from application.result import recorded
import time
from datetime import date, datetime
from meterlib import transport, p698, p645
from meterlib.session import Session
from application.operations import collection, operation, require
from application.result import make_operation
from application import objects


class Meter(Session):
    def logical_address(self, logic, base=None):
        """从基础地址保留表号/客户地址，组合0、1或扩展逻辑地址；返回完整地址域。"""
        if type(logic) is not int or not 0 <= logic <= 255:
            raise ValueError('逻辑地址应为0..255整数')
        parts = p698.decode_address(p698.default_address() if base is None else base)
        return p698.encode_address(parts['server'], logic=logic, client=parts['client'],
                                   address_type=parts['address_type'])

    @recorded
    def enter_factory(self, timeout=3.0):
        return self._factory(bytes.fromhex('0F55FF'),timeout)

    @recorded
    def exit_factory(self, timeout=3.0):
        return self._factory(bytes.fromhex('0FAA00'),timeout)

    def _factory(self, data, timeout):
        if timeout <= 0:
            raise ValueError('timeout应大于0')
        started = time.monotonic()
        frame = p645.frame_645(0x1F, data, addr=b'\xAA' * 6)
        result = make_operation('enter_factory' if data == bytes.fromhex('0F55FF') else 'exit_factory',
            'AAAAAAAAAAAA', chip='管理芯', requested_at=datetime.now().isoformat(timespec='milliseconds'),
            request_apdu=data)
        try:
            with self._lock:
                link = self.require_open()
                result['tx_frames'].append(frame)
                rx = transport.exchange_bytes(link, frame, wait=timeout, peer='管理芯', what='厂内模式')
                result['rx_frames'].append(rx)
                # 保存混在645应答中的698上报及尚未收齐的帧。
                buffer = bytearray(rx)
                while (raw := p698.extract_frame(buffer)) is not None:
                    decoded = self._accept_frame(raw, '管理芯', False)
                    if decoded is not None:
                        self.pending.append(decoded)
                self.buffer.extend(buffer)
                ctrl, body, why = p645.decode_645_reply(rx)
                result.update(response=dict(control=ctrl, body=body, reason=why), raw=body, response_apdu=body)
                if ctrl != 0x9F or body != b'':
                    raise p698.ProtocolError(f'厂内模式应答异常: {ctrl}, {body}, {why}')
                result.update(response_choice='Data', decoded=True)
        except (p698.ProtocolError, TimeoutError, OSError) as exc:
            result.update(error=dict(type=type(exc).__name__, message=str(exc)))
            result['diagnostics'].append(dict(kind='factory', message=str(exc)))
        finally:
            result.update(answered_at=datetime.now().isoformat(timespec='milliseconds'),
                          elapsed=round(time.monotonic() - started, 6))
        return result

    @recorded
    def authenticate(self, dll=None, *, provider=None, authentication='symmetric',
                     mode='cipher_mac', verification='sid_mac', key_state=0,
                     chip='管理芯', connection=None, timeout=30, quiet=False, endpoint=None):
        """经698读取认证参数、建立并验证连接；后续读写自动使用安全传输。

        dll使用真实加密机SDK；provider可传入已有安全后端。新建SDK随会话关闭。
        """
        meter = self
        steps = []
        if authentication not in ('symmetric', 'signature'):
            raise ValueError('认证方式应为symmetric或signature')
        if (dll is None) == (provider is None):
            raise ValueError('认证需要指定一个SDK DLL或安全后端')
        with meter._lock:
            previous = (meter.security, meter._owned_security, meter.connection,
                        meter._send_limit, meter._remote_apdu_limit)
            owned = None
            try:
                if provider is None:
                    def read_value(oad, tag):
                        step = operation(meter, 'read', oad, chip=chip, timeout=timeout, quiet=quiet)
                        steps.append(step)
                        actual, value = require(step)['raw']
                        if actual != tag:
                            raise p698.ProtocolError(f'{oad}认证参数类型错误: {actual}')
                        return value
                    esam_id = read_value('F1000200', 9)
                    counters = read_value('F1000700', 2)
                    if len(counters) != 3 or any(tag != 6 for tag, _ in counters):
                        raise p698.ProtocolError('ESAM计数器应为三个double-long-unsigned')
                    address = read_value('40010200', 9)
                    certificates = {}
                    if authentication == 'signature':
                        certificates = dict(server_certificate=read_value('F1000A00', 9),
                                            master_certificate=read_value('F1000C00', 9))
                    owned = provider = p698.Hsm(dll, esam_id, counter=counters[0][1],
                        broadcast_counter=counters[2][1],
                        meter_number=address, authentication=authentication, key_state=key_state,
                        timeout=timeout, endpoint=endpoint, **certificates)
                meter.security = p698.SecurityContext(provider, mode=mode, verification=verification)
                connect_started = time.monotonic()
                connect_requested_at = datetime.now().isoformat(timespec='milliseconds')
                response = meter.connect(connection, chip, timeout, quiet)
                connect_elapsed = round(time.monotonic() - connect_started, 6)
                if not meter.security.authenticated:
                    raise p698.SecurityError('安全后端未完成连接认证')
            except BaseException as error:
                (meter.security, meter._owned_security, meter.connection,
                 meter._send_limit, meter._remote_apdu_limit) = previous
                if owned is not None:
                    try:
                        owned.close()
                    except Exception as cleanup_error:
                        error.add_note(f'认证后端清理失败: {cleanup_error}')
                raise
            meter._owned_security = owned
            if previous[1] is not None and previous[1] is not provider:
                previous[1].close()
            trace = response.get('transaction') or {}
            connection_step = make_operation('connect', None, chip=chip,
                requested_at=connect_requested_at, request_apdu=trace.get('request_apdu'))
            connection_step.update(answered_at=datetime.now().isoformat(timespec='milliseconds'),
                elapsed=connect_elapsed, tx_frames=trace.get('tx_frames', []), rx_frames=trace.get('rx_frames', []),
                response_apdu=response.get('apdu', trace.get('response_apdu')), response=response,
                response_choice='Data', raw=response, decoded=response, transaction=trace or None)
            return collection(dict(authenticated=True, connection=response), steps + [connection_step])


CHIPS = ('管理芯', '计量芯')



def _clock(address, raw, diagnostics):
    if raw[0] != p698.D_DateTimeS or not isinstance(raw[1], str):
        raise p698.ProtocolError('时钟数据类型错误')
    datetime.strptime(raw[1], '%Y-%m-%d %H:%M:%S')
    return raw[1]



@recorded
def read_clock(meter, *, chip='计量芯', timeout=3.0, quiet=False):
    return operation(meter, 'read', objects.OAD_CLOCK, chip=chip,
                     timeout=timeout, quiet=quiet, decoder=_clock)



@recorded
def set_clock(meter, target, *, chip='计量芯', timetag=None, timeout=3.0, quiet=False):
    if isinstance(target, datetime):
        if target.tzinfo is not None:
            raise ValueError('表钟使用无时区时间')
        target = target.strftime('%Y-%m-%d %H:%M:%S')
    datetime.strptime(target, '%Y-%m-%d %H:%M:%S')
    return operation(meter, 'write', objects.OAD_CLOCK, (p698.D_DateTimeS, target),
                     chip=chip, timetag=timetag, timeout=timeout, quiet=quiet)



def _count(address, raw, diagnostics):
    if raw[0] != p698.D_Unsigned or type(raw[1]) is not int or raw[1] < 1:
        raise p698.ProtocolError(f'{address}数量数据异常: {raw}')
    return raw[1]



@recorded
def read_rate_count(meter, *, chip='管理芯', timeout=3.0, quiet=False):
    return operation(meter, 'read', objects.OAD_RATE_COUNT, chip=chip,
                     timeout=timeout, quiet=quiet, decoder=_count)



@recorded
def write_rate_count(meter, count, *, timetag=None, chip='管理芯', timeout=3.0, quiet=False):
    if type(count) is not int or not 1 <= count <= 255:
        raise ValueError('费率数量应为1..255整数')
    return operation(meter, 'write', objects.OAD_RATE_COUNT, (p698.D_Unsigned, count),
                     chip=chip, timetag=timetag, timeout=timeout, quiet=quiet)



@recorded
def read_day_period_count(meter, *, chip='管理芯', timeout=3.0, quiet=False):
    return operation(meter, 'read', objects.OAD_DAY_PERIOD_COUNT, chip=chip,
                     timeout=timeout, quiet=quiet, decoder=_count)



@recorded
def write_day_period_count(meter, count, *, timetag=None, chip='管理芯', timeout=3.0, quiet=False):
    if type(count) is not int or not 1 <= count <= 255:
        raise ValueError('日时段数量应为1..255整数')
    return operation(meter, 'write', objects.OAD_DAY_PERIOD_COUNT, (p698.D_Unsigned, count),
                     chip=chip, timetag=timetag, timeout=timeout, quiet=quiet)



@recorded
def read_day_table(meter, number, *, backup=False, chip='管理芯', timeout=3.0, quiet=False):
    return operation(meter, 'read', objects.day_table_oad(number, backup=backup),
                     chip=chip, timeout=timeout, quiet=quiet)



@recorded
def read_day_tables(meter, *, backup=False, chip='管理芯', timeout=3.0, quiet=False):
    steps = [read_day_table(meter, number, backup=backup, chip=chip, timeout=timeout, quiet=quiet)
             for number in range(1, 9)]
    return collection({step['address']: step for step in steps}, steps)



@recorded
def write_day_table(meter, number, entries, *, backup=True, timetag=None,
                    chip='管理芯', timeout=3.0, quiet=False):
    entries = list(entries)
    previous = -1
    for hour, minute, rate in entries:
        if any(type(v) is not int for v in (hour, minute, rate)) or not (
                0 <= hour <= 23 and 0 <= minute <= 59 and 1 <= rate <= 255):
            raise ValueError('日时段项应为(小时0..23,分钟0..59,费率1..255)')
        if hour * 60 + minute <= previous:
            raise ValueError('日时段起始时刻应严格递增')
        previous = hour * 60 + minute
    if not entries:
        raise ValueError('日时段表不能为空')
    value = (p698.D_Array, [(p698.D_Struct, [(p698.D_Unsigned, h), (p698.D_Unsigned, m), (p698.D_Unsigned, r)])
                        for h, m, r in entries])
    return operation(meter, 'write', objects.day_table_oad(number, backup=backup), value,
                     chip=chip, timetag=timetag, timeout=timeout, quiet=quiet)



@recorded
def read_switch_date(meter, *, chip='管理芯', timeout=3.0, quiet=False):
    return operation(meter, 'read', objects.OAD_TIME_SWITCH_DATE, chip=chip, timeout=timeout, quiet=quiet)



@recorded
def write_switch_date(meter, target, *, timetag=None, chip='管理芯', timeout=3.0, quiet=False):
    target = target.strftime('%Y-%m-%d %H:%M:%S') if isinstance(target, datetime) else target
    datetime.strptime(target, '%Y-%m-%d %H:%M:%S')
    return operation(meter, 'write', objects.OAD_TIME_SWITCH_DATE, (p698.D_DateTimeS, target),
                     chip=chip, timetag=timetag, timeout=timeout, quiet=quiet)



@recorded
def read_zone_table(meter, *, backup=False, index=0, chip='管理芯', timeout=3.0, quiet=False):
    """index=0读整表，1..14读单项；索引上限来自当前对象资料。"""
    if type(index) is not int or not 0 <= index <= 14:
        raise ValueError('年时区索引应为0..14整数')
    address = objects.OAD_ZONE_BACKUP if backup else objects.OAD_ZONE_CURRENT
    return operation(meter, 'read', address[:6] + f'{index:02X}', chip=chip, timeout=timeout, quiet=quiet)


@recorded
def write_zone_table(meter, entries, *, backup=True, timetag=None,
                     chip='管理芯', timeout=3.0, quiet=False):
    """写入(月、日、日时段表号)；原始异常业务数据可经operations.operation发送。"""
    entries = list(entries)
    previous = (0, 0)
    if not entries:
        raise ValueError('年时区表不能为空')
    for month, day, table in entries:
        if any(type(v) is not int for v in (month, day, table)) or not 1 <= table <= 8:
            raise ValueError('年时区项应为(月、日、日时段表号1..8)')
        date(2000, month, day)
        if (month, day) <= previous:
            raise ValueError('年时区日期应严格递增')
        previous = (month, day)
    raw = (p698.D_Array, [(p698.D_Struct, [(p698.D_Unsigned, v) for v in item]) for item in entries])
    return operation(meter, 'write', objects.OAD_ZONE_BACKUP if backup else objects.OAD_ZONE_CURRENT,
                     raw, chip=chip, timetag=timetag, timeout=timeout, quiet=quiet)


@recorded
def read_zone_switch_date(meter, *, chip='管理芯', timeout=3.0, quiet=False):
    return operation(meter, 'read', objects.OAD_ZONE_SWITCH_DATE, chip=chip, timeout=timeout, quiet=quiet)


@recorded
def write_zone_switch_date(meter, target, *, timetag=None, chip='管理芯', timeout=3.0, quiet=False):
    target = target.strftime('%Y-%m-%d %H:%M:%S') if isinstance(target, datetime) else target
    datetime.strptime(target, '%Y-%m-%d %H:%M:%S')
    return operation(meter, 'write', objects.OAD_ZONE_SWITCH_DATE, (p698.D_DateTimeS, target),
                     chip=chip, timetag=timetag, timeout=timeout, quiet=quiet)


@recorded
def read_holidays(meter, *, index=0, chip='管理芯', timeout=3.0, quiet=False):
    if type(index) is not int or not 0 <= index <= 50:
        raise ValueError('假日索引应为0..50整数，0读整表')
    return operation(meter, 'read', objects.OAD_HOLIDAYS[:6] + f'{index:02X}',
                     chip=chip, timeout=timeout, quiet=quiet)


@recorded
def write_holiday(meter, index, when, table=None, *, timetag=None,
                  chip='管理芯', timeout=3.0, quiet=False):
    """按索引写公共假日；when=None按对象定义发送全FF空项。"""
    if type(index) is not int or not 1 <= index <= 50:
        raise ValueError('假日写索引应为1..50整数')
    if when is None:
        day, table = b'\xff' * 5, 255
    else:
        when = date.fromisoformat(when) if isinstance(when, str) else when
        if not isinstance(when, date) or type(table) is not int or not 1 <= table <= 8:
            raise ValueError('公共假日应为日期和日时段表号1..8')
        day = when.year.to_bytes(2, 'big') + bytes((when.month, when.day, when.isoweekday() % 7))  # 当前固件Generate_Week以0表示星期日
    raw = (p698.D_Struct, [(p698.D_Date, day), (p698.D_Unsigned, table)])
    return operation(meter, 'write', objects.OAD_HOLIDAYS[:6] + f'{index:02X}', raw,
                     chip=chip, timetag=timetag, timeout=timeout, quiet=quiet)


@recorded
def read_weekend_config(meter, *, chip='管理芯', timeout=3.0, quiet=False):
    steps = [operation(meter, 'read', key, chip=chip, timeout=timeout, quiet=quiet)
             for key in (objects.OAD_WEEKEND_MASK, objects.OAD_WEEKEND_TABLE)]
    return collection({s['address']: s for s in steps}, steps)


@recorded
def write_weekend_config(meter, mask, table, *, timetag=None, chip='管理芯', timeout=3.0, quiet=False):
    """mask直接使用特征字整数；每个写操作独立保留应答。"""
    if type(mask) is not int or not 0 <= mask <= 255 or type(table) is not int or not 1 <= table <= 8:
        raise ValueError('周休日特征字应为0..255整数，日时段表号应为1..8整数')
    steps = [operation(meter, 'write', key, value, chip=chip, timetag=timetag, timeout=timeout, quiet=quiet)
             for key, value in ((objects.OAD_WEEKEND_TABLE, (p698.D_Unsigned, table)),
                                (objects.OAD_WEEKEND_MASK, (p698.D_BitString, (8, bytes([mask])))))]
    return collection({s['address']: s for s in steps}, steps,
                      stopped=any(s.get('error') or s.get('diagnostics') or s.get('dar') not in (None, 0) for s in steps))


@recorded
def read_rate_config(meter, *, chip='管理芯', timeout=3.0, quiet=False):
    options = dict(chip=chip, timeout=timeout, quiet=quiet)
    count, periods, switch = read_rate_count(meter, **options), read_day_period_count(meter, **options), read_switch_date(meter, **options)
    current, backup = read_day_tables(meter, **options), read_day_tables(meter, backup=True, **options)
    return collection(dict(rate_count=count, day_period_count=periods, switch_date=switch,
                           day_current=current['data'], day_backup=backup['data']),
                      [count, periods, switch] + current['steps'] + backup['steps'])



@recorded
def clear_meter(meter, *, execute=False, timetag=None, chip='管理芯', timeout=30, quiet=False):
    """发送一次698电表清零；厂内明文或认证传输沿用当前会话，由电表返回DAR。"""
    if not execute:
        raise ValueError('清零必须明确设置execute=True')
    return operation(meter, 'action', objects.OMD_METER_CLEAR, (p698.D_NULL, None),
                     chip=chip, timetag=timetag, timeout=timeout, quiet=quiet)



@recorded
def operate_relay(meter, on, *, timetag=None, chip='管理芯', timeout=30, quiet=False):
    if type(on) is not bool:
        raise ValueError('on应为bool')
    if on:
        address = objects.OMD_RELAY_ON
        value = (p698.D_Array, [(p698.D_Struct, [
            (p698.D_OAD, 0),
            (p698.D_Enum, 1),
        ])])
    else:
        address = objects.OMD_RELAY_OFF
        value = (p698.D_Array, [(p698.D_Struct, [
            (p698.D_OAD, 0),
            (p698.D_Unsigned, 0),
            (p698.D_LongUnsigned, 0),
            (p698.D_Bool, False),
        ])])
    return operation(meter, 'action', address, value,
                      chip=chip, timetag=timetag, timeout=timeout, quiet=quiet)
