"""蓝牙状态、配置、通信、启停、检定脉冲和恢复的组合业务。"""
from copy import deepcopy
from datetime import datetime
import time

from application import bluetooth, objects, operations, modules
from application.meter import Meter
from application.result import collection, recorded
from meterlib import ble, p698


_CONFIG = {
    'slaves': (bluetooth.OAD_BLE_SLAVES, bluetooth.read_slaves, bluetooth.write_slaves),
    'parameters': (bluetooth.OAD_BLE_PARAMETERS, bluetooth.read_parameters, bluetooth.write_parameters),
    'locks': (bluetooth.OAD_BLE_LOCKS, bluetooth.read_locks, bluetooth.write_locks),
}


def _comparison(requested_raw, readback):
    # 无有效Data时保留“无法比较”，不把空应答当成相等。
    if operations.failed(readback) or readback['response_choice'] != 'Data' or readback['decoded'] is None:
        return None
    return requested_raw == readback['raw']


@recorded
def read_bluetooth_state(meter, *, chip='管理芯', timeout=3.0, quiet=False):
    """读取五类蓝牙对象、通信地址及控制通道表钟，保留各项完整事务。"""
    data = {}
    for name, reader in (
        ('modules', bluetooth.read_modules), ('slaves', bluetooth.read_slaves),
        ('connections', bluetooth.read_connections), ('parameters', bluetooth.read_parameters),
        ('locks', bluetooth.read_locks),
    ):
        data[name] = reader(meter, chip=chip, timeout=timeout, quiet=quiet)
    for name, oad in (('communication_address', objects.OAD_COMMUNICATION_ADDRESS),
                      ('clock', objects.OAD_CLOCK)):
        data[name] = operations.operation(meter, 'read', oad, chip=chip,
                                          timeout=timeout, quiet=quiet)
    return collection(data, data.values())


@recorded
def configure_bluetooth(meter, plan, *, chip='管理芯', timeout=3.0, quiet=False):
    """保存请求项原值，依次写入传入值并读回；空列表也发送，不替换配置。"""
    original, writes, readbacks, comparison, steps = {}, {}, {}, {}, []
    requested = deepcopy(plan)
    for name, (_, reader, _) in _CONFIG.items():
        if name in requested:
            original[name] = reader(meter, chip=chip, timeout=timeout, quiet=quiet)
            steps.append(original[name])
    for name, (_, reader, writer) in _CONFIG.items():
        if name in requested:
            writes[name] = writer(meter, requested[name], chip=chip,
                                   timeout=timeout, quiet=quiet)
            steps.append(writes[name])
            readbacks[name] = reader(meter, chip=chip, timeout=timeout, quiet=quiet)
            steps.append(readbacks[name])
            requested_raw = p698.decode_request(writes[name]['request_apdu'])['value']
            comparison[name] = _comparison(requested_raw, readbacks[name])
    return collection(dict(original=original, requested=requested, writes=writes,
                           readbacks=readbacks, comparison=comparison), steps)


def _scan(target_mac, seconds):
    devices = ble.scan(seconds)
    rows = [{key: value for key, value in row.items() if key != 'device'} for row in devices]
    matches = [row for row in devices if (
        row['address'].lower() == target_mac.lower() if target_mac else
        ble.SERVICE_UUID in [uuid.lower() for uuid in row['service_uuids']])]
    target = matches[0] if len(matches) == 1 else None
    return rows, target, None if target else f'目标匹配数量为{len(matches)}，未建立连接'


def _advertisements(target):
    decoded = []
    for observation in target.get('observations', []):
        parsed = ble.decode_advertisement(observation['ad_bytes'],
            scan_response=observation['scan_response'])
        parsed.update(sources=[s['source'] for s in observation['sections']],
                      raw_ad_available=observation['raw_ad'] is not None,
                      os_timestamp=observation['os_timestamp'], os_flags=observation['flags'],
                      os_service_uuids=observation.get('os_service_uuids', []),
                      address_type=observation['address_type'])
        decoded.append(parsed)
    return decoded


def _bluetooth_module_address(meter, *, timeout, quiet):
    """按扩展模组路由流程取得蓝牙模组地址，不猜逻辑地址。"""
    listing = modules.read_modules(meter, 0, timeout=timeout, quiet=quiet)
    rows = listing.get('decoded')
    if not isinstance(rows, list):
        raise RuntimeError('40310200模组列表未成功解析')
    target = next((row for row in rows
                   if row.get('port') and row['port'][0] == p698.D_OAD
                   and p698.oad_bytes(row['port'][1])[:3] == bytes.fromhex('F20B02')), None)
    if target is None:
        raise RuntimeError('40310200中未找到蓝牙模组端口')
    frame_address = (listing.get('response') or {}).get('frame', {}).get('address')
    address = meter.logical_address(target['logic'], base=frame_address)
    objects_result = modules.read_module_objects(
        meter, target['logic'], base=frame_address, timeout=timeout, quiet=quiet)
    return address, listing, objects_result


def _connection(control, target, oads, phase, options, *, rounds, idle_seconds,
                connection_samples, connection_interval, timeout, quiet, read_clock=True):
    data = dict(phase=phase, connected=False, services=[], reads=[], connection_samples=[],
                transport_records=[], application_connected=False)
    steps, link = [], None
    meter = None
    try:
        link = ble.open_link(target['device'], **options)
        data.update(connected=True, services=link.services(), state=link.state())
        meter = Meter.attach(link)
        data['link_connection'] = meter.link(
            chip='管理芯', timeout=timeout, quiet=quiet)
        steps.append(data['link_connection'])
        data['application_connection'] = meter.connect(
            connection={'authentication': (0, None)},
            chip='管理芯', timeout=timeout, quiet=quiet)
        data['application_connected'] = True
        steps.append(data['application_connection'])
        data['bluetooth_module_address'], data['module_list'], data['module_objects'] = (
            _bluetooth_module_address(meter, timeout=timeout, quiet=quiet))
        data['module_address'] = data['bluetooth_module_address'].hex().upper()
        steps.extend((data['module_list'], data['module_objects']))
        bluetooth_chip = data['bluetooth_module_address']
        if read_clock:
            data['clock_read'] = operations.operation(meter, 'read', objects.OAD_CLOCK,
                                                      chip=bluetooth_chip, timeout=timeout, quiet=quiet)
            steps.append(data['clock_read'])
        for number in range(1, rounds + 1):
            for oad in oads:
                row = dict(round=number, oad=oad, connected_before=link.is_connected)
                row['operation'] = operations.operation(meter, 'read', oad,
                                                        chip=bluetooth_chip,
                                                        timeout=timeout, quiet=quiet)
                row['connected_after'] = link.is_connected
                data['reads'].append(row)
                steps.append(row['operation'])
        for number in range(connection_samples):
            step = bluetooth.read_connections(control, timeout=timeout, quiet=quiet)
            steps.append(step)
            data['connection_samples'].append(step)
            if number + 1 < connection_samples:
                time.sleep(connection_interval)
        if idle_seconds is not None:
            started_connected = link.is_connected
            start = time.monotonic()
            while link.is_connected and time.monotonic() - start < idle_seconds:
                time.sleep(min(0.2, max(0, idle_seconds - (time.monotonic() - start))))
            data['idle'] = dict(started_connected=started_connected,
                observed_seconds=round(time.monotonic() - start, 3),
                disconnected=not link.is_connected, initiator=None, disconnect_reason=None)
    except Exception as exc:
        # BLE建链异常带有已发生的配对/GATT记录，保留后返回本次实际中断。
        data['error'] = dict(type=type(exc).__name__, message=str(exc),
                             ble_stage=getattr(exc, 'ble_stage', None))
        data['transport_records'].extend(getattr(exc, 'ble_records', []))
    finally:
        if meter is not None and data['application_connected']:
            try:
                data['application_release'] = meter.release(
                    chip='管理芯', timeout=timeout, quiet=quiet)
                steps.append(data['application_release'])
            except Exception as exc:
                data['application_release_error'] = {
                    'type': type(exc).__name__, 'message': str(exc)}
        if link is not None:
            try:
                link.close()
            finally:
                data['transport_records'].extend(link.records())
    return collection(data, steps, stopped='error' in data,
                      reason=data['error']['message'] if 'error' in data else None)


@recorded
def collect_bluetooth_communication(meter, target_mac, oads, *, rounds=3, idle_seconds=120,
                                    scan_seconds=8, link_options=None, timeout=3.0, quiet=False,
                                    connection_samples=1, connection_interval=1):
    """扫描后首次通信、关闭重连再通信，最后单独建链观察空闲断开。"""
    scan, target, reason = _scan(target_mac, scan_seconds)
    data = dict(scan=scan, target=target['address'] if target else target_mac,
                advertisements=[], transport_records=[])
    if target is None:
        return collection(data, stopped=True, reason=reason)
    data['advertisements'] = _advertisements(target)
    data['address_types'] = [v['address_type'] for v in target.get('observations', [])
                             if v['address_type'] is not None]
    steps, interruptions = [], []
    for name, count, idle in (('first_connection', rounds, None),
                               ('reconnection', rounds, None), ('idle', 0, idle_seconds)):
        result = _connection(meter, target, oads, name, link_options or {}, rounds=count,
            idle_seconds=idle, connection_samples=connection_samples if idle is None else 0,
            connection_interval=connection_interval, timeout=timeout, quiet=quiet)
        data[name] = result
        steps.extend(result['steps'])
        data['transport_records'].extend(dict(row, phase=name)
                                        for row in result['data']['transport_records'])
        if result['stopped']:
            interruptions.append(f"{name}: {result['reason']}")
    return collection(data, steps, stopped=bool(interruptions), reason='; '.join(interruptions) or None)


@recorded
def collect_bluetooth_switch(meter, target_mac, *, enable_minutes, scan_seconds=8,
                             link_options=None, timeout=3.0, quiet=False):
    """关闭并观察，随后开启并观察、读取表钟；不额外发送第三次启用。"""
    data, steps, interruptions = {}, [], []
    for name, enabled in (('disable', False), ('enable', True)):
        command = bluetooth.set_enabled(meter, enabled, minutes=enable_minutes,
                                         timeout=timeout, quiet=quiet)
        steps.append(command)
        scan, target, reason = _scan(target_mac, scan_seconds)
        row = data[name] = dict(command=command, scan=scan, visible=target is not None,
                                connection=None)
        if target is None:
            expected = name == 'disable'
            row['connection'] = collection(dict(connected=False, expected_invisible=expected),
                stopped=not expected, reason='关闭后未扫描到设备，符合预期' if expected else reason)
        else:
            row['connection'] = _connection(meter, target, [], name, link_options or {},
                rounds=0, idle_seconds=None, connection_samples=0, connection_interval=0,
                timeout=timeout, quiet=quiet, read_clock=enabled)
            target_mac = target['address']
            steps.extend(row['connection']['steps'])
        if row['connection']['stopped']:
            interruptions.append(f"{name}: {row['connection']['reason']}")
    return collection(data, steps, stopped=bool(interruptions), reason='; '.join(interruptions) or None)


@recorded
def collect_bluetooth_pulse(meter, plan, *, observe_seconds, timeout=3.0, quiet=False):
    """发送完整检定配置，保持指定观察时间，然后退出；没有仪器波形留空。"""
    options = deepcopy(plan)
    pulse = options.pop('pulse')
    # 沿用原脚本的编码校验，在发送前检查开始和退出两帧的字段。
    bluetooth.calibration_value(pulse, **options)
    bluetooth.calibration_value(bluetooth.BLE_PULSE_EXIT, **options)
    data = dict(plan=deepcopy(plan), observe_seconds=observe_seconds, waveform=None,
                waveform_reason='当前采集通道未提供脉冲波形')
    steps = []
    try:
        data['command'] = bluetooth.configure_calibration(meter, pulse, **options,
                                                         timeout=timeout, quiet=quiet)
        steps.append(data['command'])
        data['observation_started_at'] = datetime.now().isoformat()
        start = time.monotonic()
        time.sleep(observe_seconds)
        data['observed_seconds'] = round(time.monotonic() - start, 3)
        data['observation_ended_at'] = datetime.now().isoformat()
    finally:
        data['exit'] = bluetooth.configure_calibration(meter, bluetooth.BLE_PULSE_EXIT, **options,
                                                      timeout=timeout, quiet=quiet)
        steps.append(data['exit'])
    return collection(data, steps)


@recorded
def restore_bluetooth_config(meter, original, *, timeout=3.0, quiet=False):
    """逐项恢复已保存配置并读回；无法恢复的原值沿用基础接口的具体原因。"""
    writes, readbacks, comparison, skipped, steps = {}, {}, {}, {}, []
    for name, (oad, reader, _) in _CONFIG.items():
        if name not in original:
            continue
        saved = original[name]
        restored = bluetooth.restore_config(meter, collection(dict(entries={oad: saved})),
                                             timeout=timeout, quiet=quiet)
        steps.extend(restored['steps'])
        row = restored['data'][0]
        writes[name] = row['response']
        if row.get('skip_reason'):
            skipped[name] = row['skip_reason']
        readbacks[name] = reader(meter, timeout=timeout, quiet=quiet)
        steps.append(readbacks[name])
        comparison[name] = (None if operations.failed(saved) or saved['decoded'] is None else
                            _comparison(saved['raw'], readbacks[name]))
    incomplete = bool(skipped) or any(operations.failed(step) for step in steps)
    return collection(dict(original=original, writes=writes, readbacks=readbacks,
                           comparison=comparison, skipped=skipped), steps, stopped=incomplete,
                      reason='部分恢复请求或读回未完成，详见逐项记录' if incomplete else None)
