"""蓝牙状态、配置、通信、启停、检定脉冲和恢复的组合业务。"""
from copy import deepcopy
from datetime import datetime
import time

from application import bluetooth, objects, operations, modules
from application.meter import Meter
from application.result import collection, recorded
from common import runlog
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
    runlog.step('① 读取蓝牙状态与原态', 'F20B02/04/05/06/07 + 表号/表钟', status='running')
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
    ok_n = sum(1 for v in data.values() if v.get('response_choice') == 'Data')
    dar_n = sum(1 for v in data.values() if v.get('response_choice') == 'DAR')
    runlog.step('① 读取蓝牙状态与原态', f'Data {ok_n} 项 · DAR拒绝 {dar_n} 项', status='ok' if dar_n == 0 else 'fail')
    return collection(data, data.values())


@recorded
def configure_bluetooth(meter, plan, *, chip='管理芯', timeout=3.0, quiet=False):
    """保存请求项原值，依次写入传入值并读回；空列表也发送，不替换配置。"""
    runlog.step('② 蓝牙参数配置与回读', f"配置项: {', '.join(plan.keys())}", status='running')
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
    summary = ', '.join(f"{k}:{'一致' if comparison.get(k) is True else ('DAR=' + str(writes[k].get('dar')) if writes[k].get('dar') is not None else '未通过')}" for k in writes)
    all_ok = bool(writes) and all(v is True for v in comparison.values())
    runlog.step('② 蓝牙参数配置与回读', summary or '无配置项', status='ok' if all_ok else 'fail')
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


def _open_ble_with_retry(device, options, retries=1):
    last_exc = None
    for attempt in range(retries + 1):
        try:
            return ble.open_link(device, **options)
        except ble.BleConnectionError as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(1.0)
    raise last_exc


def _connection(control, target, oads, phase, options, *, rounds, idle_seconds,
                connection_samples, connection_interval, timeout, quiet, read_clock=True,
                use_module_routing=False):
    data = dict(phase=phase, connected=False, services=[], reads=[], connection_samples=[],
                transport_records=[], application_connected=False)
    steps, link = [], None
    meter = None
    try:
        link = _open_ble_with_retry(target['device'], options, retries=1)
        data.update(connected=True, services=link.services(), state=link.state())
        meter = Meter.attach(link)
        if use_module_routing:
            data['link_connection'] = meter.link(chip='管理芯', timeout=timeout, quiet=quiet)
            steps.append(data['link_connection'])
            data['application_connection'] = meter.connect(
                connection={'authentication': (0, None)}, chip='管理芯', timeout=timeout, quiet=quiet)
            data['application_connected'] = True
            steps.append(data['application_connection'])
            data['bluetooth_module_address'], data['module_list'], data['module_objects'] = (
                _bluetooth_module_address(meter, timeout=timeout, quiet=quiet))
            data['module_address'] = data['bluetooth_module_address'].hex().upper()
            steps.extend((data['module_list'], data['module_objects']))
            bluetooth_chip = data['bluetooth_module_address']
        else:
            bluetooth_chip = '管理芯'  # 直接以标准客户端 0x43 帧透传访问管理芯
        clock_failed = False
        if read_clock:
            data['clock_read'] = operations.operation(meter, 'read', objects.OAD_CLOCK,
                                                      chip=bluetooth_chip, timeout=timeout, quiet=quiet)
            steps.append(data['clock_read'])
            clock_failed = operations.failed(data['clock_read'])
        aborted_no_reply = False
        for number in range(1, rounds + 1):
            for oad in oads:
                row = dict(round=number, oad=oad, connected_before=link.is_connected)
                row['operation'] = operations.operation(meter, 'read', oad,
                                                        chip=bluetooth_chip,
                                                        timeout=timeout, quiet=quiet)
                row['connected_after'] = link.is_connected
                data['reads'].append(row)
                steps.append(row['operation'])
                if clock_failed and operations.failed(row['operation']) and not row['operation'].get('rx_frames'):
                    data['error'] = dict(type='TimeoutError', message='BLE链路已连但698应答均超时（0字节回帧）', ble_stage='698透传')
                    aborted_no_reply = True
                    break
            if aborted_no_reply:
                break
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
        if clock_failed and 'error' not in data:
            err = data['clock_read'].get('error') or {}
            data['error'] = dict(type=err.get('type', 'TimeoutError'),
                                 message=err.get('message') or 'BLE读表钟无应答（0字节回帧）',
                                 ble_stage='698读表钟')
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
                                    connection_samples=1, connection_interval=1,
                                    use_module_routing=False):
    """扫描后首次通信、关闭重连再通信，最后单独建链观察空闲断开。"""
    runlog.step('BLE 广播扫描', f'扫描 {scan_seconds}s，目标 {target_mac or "按UUID"}', status='running')
    scan, target, reason = _scan(target_mac, scan_seconds)
    data = dict(scan=scan, target=target['address'] if target else target_mac,
                advertisements=[], transport_records=[])
    if target is None:
        runlog.step('BLE 广播扫描', f'发现 {len(scan)} 台设备，{reason}', status='fail')
        return collection(data, stopped=True, reason=reason)
    runlog.step('BLE 广播扫描', f"命中 {target['address']} ({target.get('name') or '-'}, RSSI={target.get('rssi')}dBm)", status='ok')
    data['advertisements'] = _advertisements(target)
    data['address_types'] = [v['address_type'] for v in target.get('observations', [])
                             if v['address_type'] is not None]
    steps, interruptions = [], []
    phase_labels = {
        'first_connection': 'BLE 首次连接与698通信',
        'reconnection': 'BLE 断线重连与698通信',
        'idle': f'BLE 空闲断开观察 ({idle_seconds:.0f}s)',
    }
    for name, count, idle in (('first_connection', rounds, None),
                               ('reconnection', rounds, None), ('idle', 0, idle_seconds)):
        title = phase_labels[name]
        runlog.step(title, f"目标 {target['address']}", status='running')
        result = _connection(meter, target, oads, name, link_options or {}, rounds=count,
            idle_seconds=idle, connection_samples=connection_samples if idle is None else 0,
            connection_interval=connection_interval, timeout=timeout, quiet=quiet,
            use_module_routing=use_module_routing)
        data[name] = result
        steps.extend(result['steps'])
        data['transport_records'].extend(dict(row, phase=name)
                                        for row in result['data']['transport_records'])
        pd = result['data']
        if result['stopped']:
            interruptions.append(f"{name}: {result['reason']}")
            runlog.step(title, f"{'已连BLE' if pd.get('connected') else '未连BLE'} · {result['reason']}", status='fail')
        else:
            extra = f"观察{pd['idle']['observed_seconds']}s 断开={pd['idle']['disconnected']}" if 'idle' in pd else f"读{len(pd.get('reads', []))}次"
            runlog.step(title, f"成功 ({extra})", status='ok')
    return collection(data, steps, stopped=bool(interruptions), reason='; '.join(interruptions) or None)


@recorded
def collect_bluetooth_switch(meter, target_mac, *, enable_minutes, scan_seconds=8,
                             link_options=None, timeout=3.0, quiet=False,
                             use_module_routing=False):
    """关闭并观察，随后开启并观察、读取表钟；不额外发送第三次启用。"""
    data, steps, interruptions = {}, [], []
    for name, enabled in (('disable', False), ('enable', True)):
        title = '蓝牙启停·关闭验证' if not enabled else f'蓝牙启停·开启验证({enable_minutes}m)'
        runlog.step(title, '发送 F20B0300 并扫描', status='running')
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
                timeout=timeout, quiet=quiet, read_clock=enabled,
                use_module_routing=use_module_routing)
            target_mac = target['address']
            steps.extend(row['connection']['steps'])
        cmd_dar = command.get('dar')
        bad_cmd = operations.failed(command)
        if bad_cmd or row['connection']['stopped']:
            why = (f"F20B0300 DAR={cmd_dar}" if cmd_dar not in (None, 0) else '') + (
                (' / ' if cmd_dar not in (None, 0) else '') + (row['connection']['reason'] or '')
                if row['connection']['stopped'] else '')
            interruptions.append(f"{name}: {why or '未达预期'}")
            runlog.step(title, f"可见={row['visible']} · {why}", status='fail')
        else:
            runlog.step(title, f"DAR=0 · 可见={row['visible']}", status='ok')
    return collection(data, steps, stopped=bool(interruptions), reason='; '.join(interruptions) or None)


@recorded
def collect_bluetooth_pulse(meter, plan, *, observe_seconds, timeout=3.0, quiet=False):
    """发送完整检定配置，保持指定观察时间，然后退出；没有仪器波形留空。"""
    runlog.step('⑥ 蓝牙检定脉冲验证', f"信道 {plan.get('channels')} · 保持 {observe_seconds}s", status='running')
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
    c_dar, e_dar = data['command'].get('dar'), data['exit'].get('dar')
    ok = not operations.failed(data['command']) and not operations.failed(data['exit'])
    runlog.step('⑥ 蓝牙检定脉冲验证', f"启动DAR={c_dar} · 退出DAR={e_dar}", status='ok' if ok else 'fail')
    return collection(data, steps, stopped=not ok, reason=None if ok else f"F20B8000 启动DAR={c_dar} / 退出DAR={e_dar}")


@recorded
def restore_bluetooth_config(meter, original, *, timeout=3.0, quiet=False):
    """逐项恢复已保存配置并读回；无法恢复的原值沿用基础接口的具体原因。"""
    runlog.step('⑦ 恢复蓝牙原配置', f"待恢复 {len(original)} 项", status='running')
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
    detail = f"跳过 {len(skipped)} 项" if skipped else ('全部已恢复' if not incomplete else '部分恢复失败')
    runlog.step('⑦ 恢复蓝牙原配置', detail, status='ok' if not incomplete else 'fail')
    return collection(dict(original=original, writes=writes, readbacks=readbacks,
                           comparison=comparison, skipped=skipped), steps, stopped=incomplete,
                      reason='部分恢复请求或读回未完成，详见逐项记录' if incomplete else None)
