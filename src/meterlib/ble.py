import argparse
import asyncio
import concurrent.futures
import copy
import datetime
import json
import os
import sys
import threading
import time
import uuid

import bleak

import common.runlog

BLE_PAIR_NUMERIC_COMPARISON = 0  # 标准蓝牙配对方式编号
BLE_PAIR_JUST_WORKS = 1  # 标准蓝牙配对方式编号
BLE_PAIR_PASSKEY_ENTRY = 2  # 标准蓝牙配对方式编号
BLE_PAIR_OUT_OF_BAND = 3  # 标准蓝牙配对方式编号

SERVICE_UUID = "6e400001-b5a3-f393-e0a9-e50e24dc4179"  # 电表蓝牙通信服务
WRITE_UUID = "6e400002-b5a3-f393-e0a9-e50e24dc4179"  # 主机无应答写特征
NOTIFY_UUID = "6e400003-b5a3-f393-e0a9-e50e24dc4179"  # 电表通知特征
PAIR_NONE = 0  # 不执行配对；适用于开放GATT通道
PAIR_IF_NEEDED = 1  # 复用系统配对，缺失时按指定仪式配对
PAIR_REQUIRE_EXISTING = 2  # 只允许系统已有配对，缺失即停止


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



def mac_from_meter_address(address, device_type=DEVICE_METER):
    """历史地址转换算法，尚未验证适用于当前表计；默认连接流程不使用。"""
    if isinstance(address, (bytes, bytearray)):
        raw_address = bytes(address)
        if len(raw_address) != 6 or any(nibble > 9 for byte in raw_address
                                        for nibble in (byte >> 4, byte & 0x0F)):
            raise ValueError('698通信地址应为6字节十进制BCD')
        address = raw_address.hex()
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
                result['service_uuids'].extend(str(uuid.UUID(bytes=v[::-1]))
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


def _enum_value(value):
    return dict(value=int(value), name=getattr(value, 'name', str(value))) if value is not None else None


async def _windows_device(device):
    """通过公开WinRT接口取得设备；沿用扫描结果中的实际地址类型。"""
    from winrt.windows.devices.bluetooth import BluetoothLEDevice
    address = getattr(device, 'address', device)
    number = int(address.replace(':', '').replace('-', ''), 16)
    details = getattr(device, 'details', None)
    event = getattr(details, 'adv', None) or getattr(details, 'scan', None)
    address_type = getattr(event, 'bluetooth_address_type', None)
    if address_type is None:
        requester = await BluetoothLEDevice.from_bluetooth_address_async(number)
    else:
        requester = await BluetoothLEDevice.from_bluetooth_address_with_bluetooth_address_type_async(
            number, address_type)
    if requester is None:
        raise ConnectionError('WinRT未取得目标蓝牙设备')
    return requester


async def _pairing_state(requester):
    from winrt.windows.devices.enumeration import DeviceInformation
    info = await DeviceInformation.create_from_id_async(requester.device_information.id)
    pairing = info.pairing
    return dict(address_type=_enum_value(requester.bluetooth_address_type),
        paired=bool(pairing.is_paired), can_pair=bool(pairing.can_pair),
        pairing_protection_level=_enum_value(pairing.protection_level),
        pairing_source='WinRT公开设备接口；已保存配对状态')


async def _windows_pair(device, pin, record, policy=PAIR_IF_NEEDED,
                        pairing_mode=BLE_PAIR_JUST_WORKS):
    """公开WinRT配对接口；仪式与表28配对模式一致，保留系统状态。"""
    from winrt.windows.devices.enumeration import (
        DevicePairingKinds, DevicePairingProtectionLevel, DevicePairingResultStatus)
    requester = await _windows_device(device)
    token = custom = None
    try:
        state = await _pairing_state(requester)
        if policy == PAIR_REQUIRE_EXISTING:
            record('pair_required', state=state)
            if not state['paired']:
                raise ConnectionError('当前策略要求已有配对，系统中未找到配对')
            return state
        if state['paired']:
            record('pair_already_paired', state=state)
            return state
        if pairing_mode == BLE_PAIR_JUST_WORKS:
            ceremony = DevicePairingKinds.CONFIRM_ONLY
            protection = DevicePairingProtectionLevel.ENCRYPTION
        elif pairing_mode == BLE_PAIR_PASSKEY_ENTRY and pin is not None:
            ceremony = DevicePairingKinds.PROVIDE_PIN
            protection = DevicePairingProtectionLevel.ENCRYPTION_AND_AUTHENTICATION
        else:
            raise NotImplementedError('当前工具支持Just Works及显式PIN输入；数值确认和带外凭据没有自动授权入口')
        custom = requester.device_information.pairing.custom
        def requested(sender, args):
            record('pairing_requested', kind=_enum_value(args.pairing_kind), requested_mode=pairing_mode)
            if args.pairing_kind != ceremony:
                record('pairing_ceremony_unhandled', kind=_enum_value(args.pairing_kind))
                return
            if ceremony == DevicePairingKinds.PROVIDE_PIN:
                args.accept_with_pin(pin)
            else:
                args.accept()
        token = custom.add_pairing_requested(requested)
        result = await custom.pair_with_protection_level_async(ceremony, protection)
        record('pair_result', status=_enum_value(result.status),
               protection=_enum_value(result.protection_level_used))
        if result.status not in (DevicePairingResultStatus.PAIRED, DevicePairingResultStatus.ALREADY_PAIRED):
            raise ConnectionError(f'WinRT配对失败：{result.status.name} ({int(result.status)})')
        state = await _pairing_state(requester)
        if not state['paired']:
            raise ConnectionError('WinRT配对完成后未取得已配对状态')
        return state
    finally:
        try:
            if token is not None:
                custom.remove_pairing_requested(token)
        finally:
            requester.close()


class BleConnectionError(ConnectionError):
    """构造连接失败时仍携带阶段和收发记录，供调用方落盘。"""
    def __init__(self, stage, error, records):
        super().__init__(f'蓝牙{stage}失败：{error}')
        self.ble_stage, self.ble_records = stage, list(records)


def _windows_observations(advertisement):
    """保存WinRT实际AD字段；操作系统重建字段注明来源，不冒充空口PDU。"""
    platform = getattr(advertisement, 'platform_data', ())
    pair = platform[1] if len(platform) == 2 else None
    events = [(False, getattr(pair, 'adv', None)), (True, getattr(pair, 'scan', None))]
    rows = []
    for scan_response, event in events:
        if event is None:
            continue
        sections = [dict(type=int(section.data_type), data=bytes(section.data),
                         source='WinRT data_sections') for section in event.advertisement.data_sections]
        # WinRT可能将厂商字段从data_sections移到manufacturer_data，保留其拆分信息。
        manufacturers = [dict(company_id=int(m.company_id), data=bytes(m.data))
                         for m in event.advertisement.manufacturer_data]
        if not any(section['type'] == 0xFF for section in sections):
            sections.extend(dict(type=0xFF, data=m['company_id'].to_bytes(2, 'little') + m['data'],
                                 source='WinRT manufacturer_data/company_id重组') for m in manufacturers)
        # LocalName/Flags可能已被WinRT分离。保留值和未知原AD类型，避免捏造原字节。
        data = b''.join(bytes([len(s['data']) + 1, s['type']]) + s['data'] for s in sections)
        rows.append(dict(scan_response=scan_response, os_timestamp=str(event.timestamp),
            address_type=_enum_value(getattr(event, 'bluetooth_address_type', None)),
            advertisement_type=_enum_value(event.advertisement_type), rssi=event.raw_signal_strength_in_dbm,
            sections=sections, ad_bytes=data,
            raw_ad=data if sections and all(s['source'] == 'WinRT data_sections' for s in sections) else None,
            local_name=event.advertisement.local_name,
            os_service_uuids=[str(v) for v in event.advertisement.service_uuids],
            flags=_enum_value(getattr(event.advertisement, 'flags', None)),
            manufacturer_data=manufacturers, scope='操作系统暴露的AD字段，未抓取空口PDU'))
    return rows


def _scan_row(rows, device, advertisement):
    """保持每次回调及adv/scan历史，最后一次广播用于原接口的排序。"""
    now, tick = datetime.datetime.now(datetime.timezone.utc).isoformat(), time.monotonic()
    row = rows.setdefault(device.address, dict(observations=[], callbacks=[]))
    row.update(device=device, address=device.address,
        name=advertisement.local_name or device.name, rssi=advertisement.rssi,
        manufacturer_data=advertisement.manufacturer_data,
        service_data=advertisement.service_data, service_uuids=advertisement.service_uuids, received_at=now)
    callback = dict(received_at=now, monotonic=tick, rssi=advertisement.rssi,
        name=advertisement.local_name, manufacturer_data=dict(advertisement.manufacturer_data),
        service_data=dict(advertisement.service_data), service_uuids=list(advertisement.service_uuids))
    row['callbacks'].append(callback)
    try:
        observations = _windows_observations(advertisement)
        seen = {(r['scan_response'], r['os_timestamp'], r['ad_bytes']) for r in row['observations']}
        for item in observations:
            key = item['scan_response'], item['os_timestamp'], item['ad_bytes']
            if key not in seen:
                row['observations'].append(dict(item, received_at=now, monotonic=tick))
                seen.add(key)
        if not observations:
            row['raw_unavailable_reason'] = '当前扫描后端未提供WinRT广播/扫描响应原始字段'
    except Exception as exc:
        callback['raw_error'] = f'{type(exc).__name__}: {exc}'


def scan(timeout=8.0):
    if timeout <= 0:
        raise ValueError('扫描时间必须大于0')
    async def discover():
        rows = {}
        def received(device, advertisement):
            _scan_row(rows, device, advertisement)
        async with bleak.BleakScanner(detection_callback=received):
            await asyncio.sleep(timeout)
        return sorted(rows.values(), key=lambda row: row['rssi'], reverse=True)
    return asyncio.run(discover())


def open_link(device, *, service_uuid=SERVICE_UUID, write_uuid=WRITE_UUID,
              notify_uuid=NOTIFY_UUID, pair_policy=PAIR_IF_NEEDED,
              pairing_mode=BLE_PAIR_JUST_WORKS, pin=None,
              connect_timeout=18.0, pair_timeout=20.0, write_timeout=3.0,
              use_cached_services=False):
    return BleLink(device, service_uuid=service_uuid, write_uuid=write_uuid,
        notify_uuid=notify_uuid, pair_policy=pair_policy, pairing_mode=pairing_mode,
        pin=pin, connect_timeout=connect_timeout, pair_timeout=pair_timeout,
        write_timeout=write_timeout, use_cached_services=use_cached_services)


class BleLink:
    transport_kind = 'ble'

    def __init__(self, device, *, service_uuid=SERVICE_UUID, write_uuid=WRITE_UUID,
                 notify_uuid=NOTIFY_UUID, pair_policy=PAIR_IF_NEEDED,
                 pairing_mode=BLE_PAIR_JUST_WORKS, pin=None,
                 connect_timeout=18.0, pair_timeout=20.0, write_timeout=3.0,
                 use_cached_services=False):
        if isinstance(device, str) or not getattr(device, 'address', None):
            raise TypeError('device使用scan返回的BLEDevice，连接函数不隐式扫描')
        if min(connect_timeout, pair_timeout, write_timeout) <= 0:
            raise ValueError('连接、配对及写入超时必须大于0')
        if type(pair_policy) is not int or pair_policy not in (PAIR_NONE, PAIR_IF_NEEDED, PAIR_REQUIRE_EXISTING):
            raise ValueError('未知配对策略')
        if type(pairing_mode) is not int or pairing_mode not in range(4):
            raise ValueError('配对模式使用表28枚举0～3')
        if pin is not None and (pairing_mode != BLE_PAIR_PASSKEY_ENTRY or not isinstance(pin,str)
                               or len(pin)!=6 or not pin.isascii() or not pin.isdecimal()):
            raise ValueError('PIN仅用于显式口令输入模式，使用6位ASCII数字')
        if pair_policy != PAIR_NONE and pairing_mode == BLE_PAIR_PASSKEY_ENTRY and pin is None:
            raise ValueError('口令输入模式缺少PIN')
        if pair_policy != PAIR_NONE and pairing_mode in (BLE_PAIR_NUMERIC_COMPARISON,BLE_PAIR_OUT_OF_BAND):
            raise NotImplementedError('数值确认和带外配对需要交互授权或带外凭据，当前接口未实现')
        if pair_policy == PAIR_REQUIRE_EXISTING and sys.platform != 'win32':
            raise NotImplementedError('已有配对检查使用Windows公开WinRT接口')
        if pin is not None and sys.platform != 'win32':
            raise NotImplementedError('指定PIN配对使用Windows公开WinRT接口')
        self.device, self.port = device, device.address
        self.service_uuid, self.write_uuid, self.notify_uuid = service_uuid, write_uuid, notify_uuid
        self._pin, self.pair_timeout = pin, pair_timeout
        self.pair_policy, self.pairing_mode = pair_policy, pairing_mode
        self.use_cached_services, self.write_timeout = bool(use_cached_services), write_timeout
        self._generation, self._write_failed = 0, False
        self.connect_timeout = connect_timeout
        self._stage = '初始化'
        self._client = None
        self._disconnect_intents = {}
        self._connect_started = time.monotonic()
        self._closed = False
        self._rx = bytearray()
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._available = threading.Event()
        self._records = []
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        try:
            self._submit(self._connect(), timeout=self.connect_timeout + self.pair_timeout + 5)
        except BaseException as error:
            try:
                self.close()
            except Exception as cleanup_error:
                self._record('cleanup_failed', error=self._error(cleanup_error))
            if isinstance(error, Exception):
                raise BleConnectionError(self._stage, self._error(error), self.records()) from None
            raise

    def _error(self, error):
        text = f'{type(error).__name__}: {error}'
        return text.replace(self._pin, '[PIN已隐藏]') if self._pin else text

    def _record(self, event, **fields):
        with self._lock:
            record = dict(event=event, time=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                monotonic=time.monotonic(), generation=self._generation,
                stage=fields.pop('stage', self._stage),
                elapsed=fields.pop('elapsed', round(time.monotonic() - self._connect_started, 6)), **fields)
            self._records.append(record)
        if common.runlog.enabled() or os.environ.get('ARALE_TUI_FEED'):
            # 内存记录保留原值；事件文件将字节编码为HEX，沿用实际观测时刻。
            def encode(value):
                if isinstance(value, (bytes, bytearray)):
                    return {'hex': bytes(value).hex().upper()}
                raise TypeError(f'Unsupported BLE evidence: {type(value).__name__}')
            try:
                fields = json.loads(json.dumps(record, default=encode))
                fields['observed_monotonic'] = fields.pop('monotonic')
            except (TypeError, ValueError):
                fields = record  # emit统一计数序列化故障，保持收发流程继续。
            session = getattr(self, '_meter_session', None)
            trace = getattr(session, '_transaction_trace', None)
            common.runlog.emit('ble.' + event, transport='ble', port=self.port,
                        active_transaction_id=trace['transaction_id'] if trace else None,
                        generation=record['generation'], stage=record['stage'],
                        observation=fields, channel='A')

    def _submit(self, coro, timeout=None):
        if self._loop.is_closed() or not self._thread.is_alive():
            coro.close()
            raise ConnectionError('蓝牙事件循环已关闭')
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result(self.connect_timeout if timeout is None else timeout)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise TimeoutError('蓝牙操作超时') from None

    def _disconnected(self, client):
        if client is not self._client:
            self._record('stale_disconnect_ignored')
            return
        reason = self._disconnect_intents.get(id(client))
        self._record('disconnected', local_request=reason,
                     initiator='local' if reason else None, disconnect_reason=None)
        self._available.set()

    async def _disconnect_client(self, client, reason):
        """仅标记本程序已发起的断开；系统未提供的远端原因保留None。"""
        self._disconnect_intents[id(client)] = reason
        self._record('disconnect_requested', reason=reason)
        try:
            await client.disconnect()
        finally:
            self._disconnect_intents.pop(id(client), None)

    def _notify(self, characteristic, data, generation=None):
        if generation is not None and generation != self._generation:
            self._record('stale_notify_ignored', size=len(data), hex=bytes(data).hex().upper(), source_generation=generation)
            return
        self._record('notify', handle=characteristic.handle, hex=bytes(data).hex().upper())
        with self._lock:
            self._rx.extend(data)
        self._available.set()

    async def _connect(self):
        started = time.monotonic()
        self._connect_started = started
        self._generation += 1
        self.reset_input_buffer()
        self._record('connect_started', address=self.port, use_cached_services=self.use_cached_services)
        device = self.device
        if self.pair_policy != PAIR_NONE and sys.platform == 'win32':
            self._stage = '配对'
            await self._pair_device()
        self._stage = '连接及服务发现'
        client = bleak.BleakClient(device, disconnected_callback=self._disconnected,
            pair=self.pair_policy != PAIR_NONE and sys.platform != 'win32',
            timeout=self.connect_timeout,
            **({'winrt': {'use_cached_services': self.use_cached_services}} if sys.platform == 'win32' else {}))
        self._client = client
        try:
            budget = self.connect_timeout + (self.pair_timeout if sys.platform != 'win32' and self.pair_policy != PAIR_NONE else 0)
            await asyncio.wait_for(client.connect(), budget)
            self._record('connect_completed', elapsed=time.monotonic() - started,
                         mtu=client.mtu_size, includes_pairing=self.pair_policy != PAIR_NONE,
                         scope='Bleak.connect完成，包括该后端的服务发现；未单独观测MTU交换')
            self._stage = '服务检查'
            service = client.services.get_service(self.service_uuid)
            if service is None:
                raise ValueError(f'缺少服务 {self.service_uuid}')
            self._write_char = next((c for c in service.characteristics if c.uuid.lower() == self.write_uuid.lower()), None)
            notify = next((c for c in service.characteristics if c.uuid.lower() == self.notify_uuid.lower()), None)
            if self._write_char is None or 'write-without-response' not in self._write_char.properties:
                raise ValueError('接收特征缺少write-without-response属性')
            if notify is None or 'notify' not in notify.properties:
                raise ValueError('发送特征缺少notify属性')
            self._services = [dict(uuid=s.uuid, handle=s.handle, characteristics=[dict(
                uuid=c.uuid, handle=c.handle, properties=list(c.properties),
                max_write_without_response_size=c.max_write_without_response_size if 'write-without-response' in c.properties else None,
                descriptors=[dict(uuid=d.uuid, handle=d.handle) for d in c.descriptors])
                for c in s.characteristics]) for s in client.services]
            self._record('services_available', services=self._services)
            self._stage = '通知订阅'
            self._record('notify_subscription_started')
            generation = self._generation
            self._notify_char = notify
            await client.start_notify(notify, lambda char, data: self._notify(char, data, generation))
            self._record('notify_subscription_completed')
            self._record('connected', address=self.port)
            self._stage = '已连接'
        except BaseException as error:
            self._record('connect_failed', stage=self._stage, error=self._error(error),
                         error_type=type(error).__name__)
            try:
                await self._disconnect_client(client, 'connect_failed_cleanup')
            except Exception as cleanup_error:
                error.add_note(f"蓝牙断开失败: {cleanup_error}")
            raise

    @property
    def is_connected(self):
        return self._client is not None and self._client.is_connected

    @property
    def in_waiting(self):
        with self._lock:
            return len(self._rx)

    def records(self):
        with self._lock:
            return copy.deepcopy(self._records)

    def services(self):
        return copy.deepcopy(self._services)

    def state(self):
        """配对存储状态和MTU；当前链路加密没有可用API时保留None。"""
        result = dict(connected=self.is_connected, paired=None, can_pair=None, address_type=None,
            mtu=None, max_write_without_response_size=None, pairing_protection_level=None,
            encrypted=None, encryption_reason='Bleak未暴露当前链路加密状态，配对结果不作加密证据')
        for key in ('phy','connection_interval_ms','slave_latency','supervision_timeout_ms','data_length','csa2'):
            result[key] = None
        result['unavailable_reason'] = 'Bleak公开接口未暴露这些控制器链路参数'
        if self._client is None:
            return result
        # WinRT clears its session during disconnect; mtu_size then raises an
        # assertion. Keep link-only values unavailable once the link is down.
        if result['connected']:
            try:
                result['mtu'] = self._client.mtu_size
            except Exception as exc:
                result['state_error'] = f'{type(exc).__name__}: {exc}'
            characteristic = getattr(self, '_write_char', None)
            if characteristic is not None:
                try:
                    result['max_write_without_response_size'] = characteristic.max_write_without_response_size
                except Exception as exc:
                    result['state_error'] = f'{type(exc).__name__}: {exc}'
        if sys.platform == 'win32' and not self._closed:
            try:
                result.update(self._submit(self._state(), timeout=5))
            except Exception as exc:
                result['state_error'] = f'{type(exc).__name__}: {exc}'
        return result

    async def _state(self):
        requester = await _windows_device(self.device)
        try:
            return await _pairing_state(requester)
        finally:
            requester.close()

    async def _pair_device(self):
        self._record('pair_started', mode=self.pairing_mode, policy=self.pair_policy)
        try:
            if sys.platform == 'win32':
                state = await asyncio.wait_for(_windows_pair(self.device,self._pin,self._record,
                    self.pair_policy,self.pairing_mode),self.pair_timeout)
            else:
                if self._client is None:
                    raise ConnectionError('当前后端配对需要已打开的连接')
                await asyncio.wait_for(self._client.pair(),self.pair_timeout)
                state = dict(paired=None)
            self._record('pair_completed',state=state)
            return state
        except BaseException as error:
            self._record('pair_failed',error=self._error(error))
            raise

    def pair(self):
        """显式配对沿用连接前的同一实现；PIN由构造参数提供。"""
        if self._closed:
            raise ConnectionError('蓝牙连接已关闭')
        return self._submit(self._pair_device(), timeout=self.pair_timeout + 5)

    def unpair(self):
        """删除操作系统配对关系；实际断线通过回调记录。"""
        if self._closed or self._client is None:
            raise ConnectionError('蓝牙连接已关闭')
        self._record('unpair_started')
        self._disconnect_intents[id(self._client)] = 'unpair'
        try:
            self._submit(self._client.unpair())
            state = self.state()
            self._record('unpair_completed', state=state)
            return state
        except Exception as exc:
            self._record('unpair_failed', error=f'{type(exc).__name__}: {exc}')
            raise
        finally:
            self._disconnect_intents.pop(id(self._client), None)

    def reconnect(self, timeout=None):
        if self._closed:
            raise ConnectionError('蓝牙连接已关闭')
        if not self.is_connected or self._write_failed:
            budget = self.connect_timeout + self.pair_timeout + 5 if timeout is None else timeout
            deadline = time.monotonic() + budget
            if self.is_connected:
                self._submit(self._disconnect_client(self._client, 'reconnect'), timeout=budget)
            session = getattr(self, '_meter_session', None)
            if session is not None:
                session.reset_link_state()
            self._submit(self._connect(), timeout=max(0, deadline - time.monotonic()))
            self._write_failed = False

    def write(self, data):
        return self.write_with_timeout(data, self.write_timeout)

    def write_with_timeout(self, data, timeout):
        """等待写锁和全部GATT分包共用写超时及事务剩余预算中的较小值。"""
        timeout = min(timeout, self.write_timeout)
        deadline = time.monotonic() + timeout
        if timeout <= 0:
            raise TimeoutError('蓝牙写入预算耗尽')
        if self._closed:
            raise ConnectionError('蓝牙连接已关闭')
        if not self.is_connected or self._write_failed:
            raise ConnectionError('蓝牙已断开或前次写入失败，需要显式重新连接')
        payload = bytes(data)
        async def send():
            limit = self._write_char.max_write_without_response_size
            if type(limit) is not int or limit <= 0:
                raise ValueError('后端未提供有效GATT无应答写长度')
            self._record('tx', hex=payload.hex().upper(), chunk_limit=limit)
            for offset in range(0, len(payload), limit):
                chunk = payload[offset:offset + limit]
                self._record('write_chunk_started', offset=offset, size=len(chunk))
                await self._client.write_gatt_char(self._write_char, chunk, response=False)
                self._record('write_chunk', offset=offset, hex=chunk.hex().upper(),
                             scope='操作系统已接收写入请求，远端接收状态未知')
        if not self._write_lock.acquire(timeout=max(0, deadline - time.monotonic())):
            raise TimeoutError('等待蓝牙写锁超时')
        try:
            budget = deadline - time.monotonic()
            if budget <= 0:
                raise TimeoutError('蓝牙写入预算耗尽')
            self._submit(send(), timeout=budget)
        except Exception as exc:
            self._write_failed = True
            self._record('write_failed', error=self._error(exc), error_type=type(exc).__name__,
                         scope='本次写入可能只提交了部分字节，后续发送要求重连')
            raise
        finally:
            self._write_lock.release()
        return len(payload)

    def read(self, size=1):
        if size <= 0:
            return b''
        with self._lock:
            if self._rx:
                result = bytes(self._rx[:size])
                del self._rx[:size]
                return result
            self._available.clear()
        if self._closed or not self.is_connected:
            raise ConnectionError('蓝牙已断开，已接收字节保留在会话缓冲中')
        self._available.wait(0.01)
        return b''

    def flush(self):
        pass

    def reset_input_buffer(self):
        with self._lock:
            discarded = bytes(self._rx)
            dropped = len(discarded)
            self._rx.clear()
        if dropped:
            self._record('input_discarded', size=dropped, hex=discarded.hex().upper(), reason='显式清空或连接代次改变')

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._available.set()
        async def cleanup():
            try:
                if self._client is not None:
                    await self._disconnect_client(self._client, 'close')
            finally:
                tasks = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        try:
            self._submit(cleanup(), timeout=10)
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=10)
            if not self._thread.is_alive():
                self._loop.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=('scan', 'send'))
    parser.add_argument('--address')
    parser.add_argument('--hex')
    parser.add_argument('--timeout', type=float, default=8.0)
    args = parser.parse_args()
    if args.mode == 'scan':
        rows = scan(args.timeout)
        common.runlog.emit("text", json.dumps([{k: v for k, v in row.items() if k != 'device'} for row in rows],
                         ensure_ascii=False, indent=2, default=lambda v: v.hex() if isinstance(v, bytes) else str(v)), channel='B')
        return 0
    if not args.address or not args.hex:
        parser.error('send需要--address和--hex')
    from meterlib.transport import exchange_bytes
    matches = [row for row in scan(args.timeout) if row['address'].lower() == args.address.lower()]
    if len(matches) != 1:
        parser.error(f'扫描目标数量为{len(matches)}')
    with open_link(matches[0]['device'], pair_policy=PAIR_NONE) as link:
        received = exchange_bytes(link, bytes.fromhex(args.hex), wait=args.timeout)
        common.runlog.emit("text", received.hex().upper(), channel='B')
        return 0 if received else 1


if __name__ == '__main__':
    raise SystemExit(main())
