"""7-1操作编排与数据采集；功能结论在结果文档中另行记录。"""
import argparse
import html
import json
import os
import sys
import time
from datetime import datetime
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from application.meter import Meter
from application import bluetooth
from common import runlog
from common.console import ensure_utf8_stdout
from meterlib import ble, p698


def encode(value):
    if isinstance(value, bytes):
        return value.hex().upper()
    return str(value)


def collect_clock(meter, phase, timeout):
    """记录表钟的实际Data、DAR、耗时及异常。"""
    row = dict(phase=phase, transport='BLE', oad=p698.OAD_CLOCK,
               time=datetime.now().isoformat())
    start = time.monotonic()
    try:
        read_value(meter, p698.OAD_CLOCK, timeout, row)
    except Exception as exc:
        row.update(error=f'{type(exc).__name__}: {exc}', error_type=type(exc).__name__)
    row['elapsed'] = round(time.monotonic() - start, 3)
    return row


def record_clock(meter, evidence, phase, timeout):
    row = collect_clock(meter, phase, timeout)
    evidence['clock_reads'].append(row)
    print(evidence_json(row))


def read_value(meter, oad, timeout, row):
    """保留完整698事务、实际Data及DAR。"""
    row['request_apdu'] = p698.encode_request('read', 0, oad)
    try:
        row['transaction'] = meter.exchange(row['request_apdu'], timeout=timeout, quiet=True)
    except Exception as exc:
        trace = row['failed_transaction'] = getattr(exc,'transaction',None)
        if trace is not None:
            row['request_apdu'] = trace['request_apdu']
        raise
    response = row['transaction']
    trace = response.get('transaction')
    if trace is not None:
        row['request_apdu'] = trace['request_apdu']
    if response.get('service_code') == p698.C_ErrorResponse:
        row['response_choice'] = 'DAR'
        row['dar'] = response['dar']
        raise p698.ReadError(p698.dar_reason(row['dar']), row['dar'])
    row['response'] = response['values'][oad]
    if isinstance(row['response'], p698.ReadError):
        row['response_choice'] = 'DAR'
        row['dar'] = row['response'].dar
        raise row['response']
    row['dar'] = None
    row['response_choice'] = 'Data'
    return row['response']


def run_stage(evidence, name, operation, *, blocked=None):
    """记录阶段是否执行及实际异常，继续执行后续独立操作。"""
    row = dict(name=name, executed=False, completed=False, reason=blocked,
               time=datetime.now().isoformat(), elapsed=0)
    evidence.setdefault('stages', []).append(row)
    if blocked:
        return row
    row['executed'] = True
    start = time.monotonic()
    try:
        result = operation()
        if isinstance(result, dict):
            row['data'] = result
        row['completed'] = True
    except Exception as exc:
        row.update(error=f'{type(exc).__name__}: {exc}', error_type=type(exc).__name__)
        evidence['errors'].append(name + ': ' + row['error'])
        if getattr(exc, 'ble_records', None) is not None:
            evidence['transport'].extend(dict(r, phase=name) for r in exc.ble_records)
            row['ble_stage'] = exc.ble_stage
    finally:
        row['elapsed'] = round(time.monotonic() - start, 3)
        print(evidence_json(row))
    return row


def apply_configuration(meter, evidence, plan, timeout):
    """按显式配置采集快照、写入并读回；恢复统一在main的finally执行。"""
    writers = dict(slaves=(p698.OAD_BLE_SLAVES, bluetooth.write_slaves),
                   parameters=(p698.OAD_BLE_PARAMETERS, bluetooth.write_parameters),
                   locks=(p698.OAD_BLE_LOCKS, bluetooth.write_locks))
    if not isinstance(plan, dict) or not plan or set(plan) - writers.keys():
        raise ValueError('配置JSON仅接受非空slaves、parameters、locks字段')
    snapshot = evidence['config_snapshot'] = bluetooth.snapshot_config(meter, timeout=timeout, quiet=True)
    for name in plan:
        saved = snapshot['entries'][writers[name][0]]
        if saved['response_choice'] != 'Data' or saved['decoded'] is None or saved['diagnostics']:
            raise RuntimeError(f'{name}原配置未完整读到，停止配置修改')
    readers = {p698.OAD_BLE_SLAVES: bluetooth.read_slaves, p698.OAD_BLE_PARAMETERS: bluetooth.read_parameters,
               p698.OAD_BLE_LOCKS: bluetooth.read_locks}
    evidence['config_writes'] = []
    evidence['config_readbacks'] = []
    for name, value in plan.items():
        oad, writer = writers[name]
        # 发送前即纳入恢复清单，覆盖写入已执行但应答超时的情形。
        evidence.setdefault('config_touched', []).append(oad)
        result = writer(meter, value, timeout=timeout, quiet=True)
        evidence['config_writes'].append(dict(name=name, **result))
        evidence['config_readbacks'].append(dict(name=name, **readers[oad](meter,timeout=timeout,quiet=True)))


def evidence_json(evidence, pin=None, *, indent=None):
    """输出边界隐藏显式PIN和成功解析的配置密码，原帧标记相应脱敏。"""
    secrets = {pin} if pin else set()
    def passwords(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in ('password', 'pin') and isinstance(item, str) and item:
                    secrets.add(item)
                else:
                    passwords(item)
        elif isinstance(value, (tuple, list)):
            for item in value:
                passwords(item)
    passwords(evidence)
    text = json.dumps(evidence, ensure_ascii=False, indent=indent, default=encode)
    for secret in sorted(secrets, key=len, reverse=True):
        raw = secret.encode('ascii')
        for token in (secret, raw.hex(), raw.hex().upper(), raw.hex(' ').upper()):
            text = text.replace(token, '[PIN已隐藏]')
    return text


def collect_advertisements(row):
    """逐条解析广播并保留原始字段、来源及解析异常。"""
    decoded = []
    for observation in row.get('observations', []):
        parsed = bluetooth.decode_advertisement(observation['ad_bytes'],
            scan_response=observation['scan_response'])
        parsed['sources'] = [s['source'] for s in observation['sections']]
        parsed['raw_ad_available'] = observation['raw_ad'] is not None
        parsed['os_timestamp'] = observation['os_timestamp']
        parsed['os_flags'] = observation['flags']
        parsed['os_service_uuids'] = observation.get('os_service_uuids',[])
        parsed['address_type'] = observation['address_type']
        decoded.append(parsed)
    return dict(observations=decoded)


def collect_addresses(row, meter, timeout, address=None):
    """保留扫描MAC、控制器地址类型及698通信地址。"""
    result = dict(scan_address=row['address'],
                  address_types=[v['address_type'] for v in row.get('observations', [])
                                 if v['address_type'] is not None])
    if address is not None:
        result.update(meter_address=address, address_source='显式测试参数')
        return result
    result['address_source'] = '698通信地址对象'
    try:
        read_value(meter, p698.OAD_COMMUNICATION_ADDRESS, timeout, result)
    except Exception as exc:
        result.update(error=f'{type(exc).__name__}: {exc}', error_type=type(exc).__name__)
    return result


def collect_reads(meter, link, evidence, phase, rounds, timeout, pin=None):
    names = {p698.OAD_CLOCK: '管理芯表钟', p698.compose_oad(0x2000, 2): '电压',
             p698.OAD_CURRENT: '电流', p698.OAD_ENERGY_FORWARD_TOTAL_2: '正向有功电量（2位）',
             p698.OAD_ENERGY_FORWARD_TOTAL_4: '正向有功电量（4位）'}
    for number in range(1, rounds + 1):
        for oad, name in names.items():
            row = dict(phase=phase, transport='BLE', round=number, name=name, oad=oad,
                       time=datetime.now().isoformat(), connected_before=link.is_connected)
            start = time.monotonic()
            try:
                read_value(meter, oad, timeout, row)
            except Exception as exc:
                row.update(error=f'{type(exc).__name__}: {exc}', error_type=type(exc).__name__)
            row['elapsed'] = round(time.monotonic() - start, 3)
            row['connected_after'] = link.is_connected
            evidence['reads'].append(row)
            print(evidence_json(row, pin))


def sample_connections(meter, evidence, phase, count, interval, timeout):
    for number in range(count):
        row = dict(phase=phase, sample=number + 1, time=datetime.now().isoformat())
        try:
            row['response'] = bluetooth.read_connections(meter, timeout=timeout, quiet=True)
        except Exception as exc:
            row.update(error=f'{type(exc).__name__}: {exc}', error_type=type(exc).__name__)
        evidence.setdefault('connection_samples', []).append(row)
        if number + 1 < count:
            time.sleep(interval)


def switch_cycle(control, target, options, args, evidence):
    """显式启停试验，结束状态采用命令行指定时长，不声称恢复未知原时长。"""
    evidence['switch'] = data = dict(original_enable_duration=None,
        finish_enable_minutes=args.finish_enable_minutes, commands=[], observations=[])
    try:
        for enabled in (False, True):
            result = bluetooth.set_enabled(control, enabled, minutes=args.finish_enable_minutes,
                                           timeout=args.timeout, quiet=True)
            data['commands'].append(dict(enabled=enabled, result=result))
            devices = ble.scan(args.scan_time)
            visible = any(r['address'].lower() == target['address'].lower() for r in devices)
            observation = dict(enabled=enabled, visible=visible, connected=False,
                scan=[{k: v for k, v in r.items() if k != 'device'} for r in devices])
            data['observations'].append(observation)
            probe = None
            try:
                matching = [r for r in devices if r['address'].lower() == target['address'].lower()]
                if len(matching) != 1:
                    raise ConnectionError('本次扫描未取得唯一目标，未连接旧扫描对象')
                probe = ble.open_link(matching[0]['device'], **options)
                observation['connected'] = True
                if enabled:
                    observation['clock_read'] = collect_clock(Meter.attach(probe), '启用后', args.timeout)
            except Exception as exc:
                observation['connection_error'] = f'{type(exc).__name__}: {exc}'
                evidence['transport'].extend(dict(r, phase='蓝牙启停') for r in getattr(exc, 'ble_records', []))
            finally:
                if probe is not None:
                    try:
                        probe.close()
                    finally:
                        evidence['transport'].extend(dict(r, phase='蓝牙启停') for r in probe.records())
    finally:
        # 即使关闭请求已执行但应答丢失，也通过独立控制通道设置约定的结束状态。
        data['finish'] = bluetooth.set_enabled(control, True, minutes=args.finish_enable_minutes,
                                               timeout=args.timeout, quiet=True)


def calibration_request(control, plan, timeout, evidence):
    """配置及退出检定；实际波形采集另留观测结果。"""
    if not isinstance(plan, dict) or not {'pulse', 'meter_address', 'channels'} <= plan.keys():
        raise ValueError('检定JSON要求pulse、meter_address、channels，可选port、interval_ms、power')
    if set(plan) - {'pulse', 'meter_address', 'channels', 'port', 'interval_ms', 'power'}:
        raise ValueError('检定JSON含未知字段')
    options = dict(plan)
    pulse = options.pop('pulse')
    if pulse == p698.BLE_PULSE_EXIT:
        raise ValueError('检定试验pulse应为0～6，退出命令由收尾发送')
    bluetooth.calibration_value(pulse, **options)
    bluetooth.calibration_value(p698.BLE_PULSE_EXIT, **options)
    data = evidence['calibration'] = {}
    try:
        data['command'] = bluetooth.configure_calibration(control, pulse, **options, timeout=timeout, quiet=True)
    finally:
        data['exit'] = bluetooth.configure_calibration(control, p698.BLE_PULSE_EXIT,
                                                       **options, timeout=timeout, quiet=True)


def save_report(evidence, stem, pin=None):
    """JSON和HTML只展示采集数据及执行记录，共用一次脱敏结果。"""
    saved = evidence_json(evidence, pin, indent=2)
    stem.with_suffix('.json').write_text(saved, encoding='utf-8')
    evidence = json.loads(saved)

    def cell(value):
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        return '<td>' + html.escape(text) + '</td>'

    def table(title, headings, records, keys):
        page = '<h2>' + html.escape(title) + '</h2><table border="1"><tr>'
        page += ''.join('<th>' + html.escape(label) + '</th>' for label in headings) + '</tr>'
        for row in records:
            page += '<tr>' + ''.join(cell(row.get(key)) for key in keys) + '</tr>'
        return page + '</table>'

    page = '<!doctype html><meta charset="utf-8"><title>7-1蓝牙采集记录</title><h1>7-1蓝牙采集记录</h1>'
    page += table('阶段执行记录', ['阶段', '实际执行', '执行结束', '耗时s', '未执行原因', '异常'],
                  evidence.get('stages', []), ('name', 'executed', 'completed', 'elapsed', 'reason', 'error'))
    page += table('表钟读取记录', ['阶段', '电脑时间', 'OAD', '实际返回', 'DAR', '异常', '耗时s'],
                  evidence.get('clock_reads', []), ('phase', 'time', 'oad', 'response', 'dar', 'error', 'elapsed'))
    page += table('逐轮读取数据', ['阶段', '轮次', '电脑时间', '项目', 'OAD', '实际返回', 'DAR', '异常', '耗时s'],
                  evidence['reads'], ('phase', 'round', 'time', 'name', 'oad', 'response', 'dar', 'error', 'elapsed'))
    page += '<h2>完整采集记录</h2><pre>' + html.escape(saved) + '</pre>'
    page += '<h2>完整收发记录</h2><pre>'
    page += html.escape(json.dumps(evidence['transport'], ensure_ascii=False, indent=2)) + '</pre>'
    stem.with_suffix('.html').write_text(page, encoding='utf-8')


def main():
    ensure_utf8_stdout()
    parser = argparse.ArgumentParser(description='7-1蓝牙黑盒测试：独立采集广播、698通信、重连、配置及空闲状态')
    parser.add_argument('--address')
    parser.add_argument('--meter-address', help='最多12位十进制通信地址；省略时通过698读取')
    parser.add_argument('--control-port', help='独立串口控制通道；省略时通过蓝牙读取配置')
    parser.add_argument('--scan-time', type=float, default=8)
    parser.add_argument('--timeout', type=float, default=3)
    parser.add_argument('--rounds', type=int, default=3)
    parser.add_argument('--idle-seconds', type=float, default=120)
    parser.add_argument('--pin-env', help='从环境变量读取6位PIN；输出脱敏')
    parser.add_argument('--pair-timeout', type=float, default=20)
    parser.add_argument('--connect-timeout', type=float, default=10)
    parser.add_argument('--write-timeout', type=float, default=3)
    parser.add_argument('--pair-policy', type=int, choices=(ble.PAIR_NONE,ble.PAIR_IF_NEEDED,ble.PAIR_REQUIRE_EXISTING), default=ble.PAIR_IF_NEEDED, help='0不配对，1需要时配对，2要求已有配对')
    parser.add_argument('--pairing-mode',type=int,choices=(p698.BLE_PAIR_JUST_WORKS,p698.BLE_PAIR_PASSKEY_ENTRY),default=p698.BLE_PAIR_JUST_WORKS)
    parser.add_argument('--cached-services', action='store_true')
    parser.add_argument('--config-file', type=Path, help='JSON：slaves/parameters/locks；写入后恢复，要求独立串口')
    parser.add_argument('--switch-test', action='store_true', help='显式执行蓝牙启停，要求独立串口及结束授权时长')
    parser.add_argument('--finish-enable-minutes', type=int, help='启停后授权时长1～255分钟，255表示持续开启')
    parser.add_argument('--calibration-file', type=Path, help='JSON：pulse/meter_address/channels；配置后退出检定，要求独立串口')
    parser.add_argument('--connection-samples', type=int, default=1)
    parser.add_argument('--connection-interval', type=float, default=1)
    args = parser.parse_args()
    if args.rounds < 1 or min(args.scan_time, args.timeout, args.pair_timeout, args.connect_timeout, args.write_timeout) <= 0 or args.idle_seconds < 0:
        parser.error('轮数和超时必须为正，空闲观察时间不能为负')
    if args.connection_samples < 1 or not 0 <= args.connection_interval <= 60:
        parser.error('连接表采样次数应为正，采样间隔应为0～60秒')
    if args.meter_address:
        bluetooth.mac_from_meter_address(args.meter_address)
    pin = os.environ.get(args.pin_env) if args.pin_env else None
    if args.pin_env and (not pin or len(pin) != 6 or not pin.isascii() or not pin.isdecimal()):
        parser.error('PIN环境变量应包含6位ASCII数字')
    if pin is not None and args.pairing_mode != p698.BLE_PAIR_PASSKEY_ENTRY:
        parser.error('PIN仅用于--pairing-mode 2')
    if args.pair_policy != ble.PAIR_NONE and args.pairing_mode == p698.BLE_PAIR_PASSKEY_ENTRY and pin is None:
        parser.error('口令输入模式缺少PIN')
    if (args.config_file or args.switch_test or args.calibration_file) and not args.control_port:
        parser.error('配置写入、启停、检定命令要求独立--control-port')
    if args.switch_test and (args.finish_enable_minutes is None or not 1 <= args.finish_enable_minutes <= 255):
        parser.error('启停试验要求--finish-enable-minutes为1～255')
    plan = json.loads(args.config_file.read_text(encoding='utf-8')) if args.config_file else None
    if args.config_file and (not isinstance(plan, dict) or not plan or set(plan) - {'slaves', 'parameters', 'locks'}):
        parser.error('配置JSON仅接受非空slaves、parameters、locks字段')
    calibration = json.loads(args.calibration_file.read_text(encoding='utf-8')) if args.calibration_file else None
    if args.calibration_file:
        if not isinstance(calibration, dict) or not {'pulse', 'meter_address', 'channels'} <= calibration.keys() or set(calibration) - {'pulse', 'meter_address', 'channels', 'port', 'interval_ms', 'power'}:
            parser.error('检定JSON要求pulse、meter_address、channels，可选port、interval_ms、power')
        if calibration['pulse'] == p698.BLE_PULSE_EXIT:
            parser.error('检定试验pulse使用0～6')
        bluetooth.calibration_value(**calibration)
    link_options = dict(pin=pin, pairing_mode=args.pairing_mode, pair_timeout=args.pair_timeout,
                        connect_timeout=args.connect_timeout, write_timeout=args.write_timeout,
                        pair_policy=args.pair_policy,
                        use_cached_services=args.cached_services)
    folder = Path(__file__).parent / 'log'
    folder.mkdir(exist_ok=True)
    stem = folder / ('7_1_bluetooth_' + datetime.now().strftime('%Y%m%d_%H%M%S'))
    evidence = dict(parameters=vars(args), scan=[], services=[], reads=[], transport=[], errors=[],
                    configuration={}, link_states=[], clock_reads=[], stages=[], connection_samples=[])
    evidence['dependencies'] = {name: version(name) for name in ('bleak','winrt-Windows.Devices.Bluetooth','winrt-Windows.Devices.Enumeration') if sys.platform == 'win32' or name == 'bleak'}
    evidence['capabilities'] = dict(link_encryption=None, phy=None, throughput=None, pulse_waveform=None,
        concurrent_peers=None, reason='当前API或单PC连接未提供对应观测；保留可获得的原始数据')
    target = control = None

    def discover():
        nonlocal target
        devices = ble.scan(args.scan_time)
        evidence['scan'] = [{k: v for k, v in row.items() if k != 'device'} for row in devices]
        matches = [row for row in devices if (row['address'].lower() == args.address.lower()
                   if args.address else ble.SERVICE_UUID in [u.lower() for u in row['service_uuids']])]
        if len(matches) != 1:
            raise RuntimeError(f'目标匹配数量为{len(matches)}，未建立连接')
        target = matches[0]
        evidence['target'] = target['address']
        evidence['broadcast'] = collect_advertisements(target)
        return dict(device_count=len(devices), target=target['address'])

    def read_configuration(meter, transport, phase):
        for name, reader in (('modules', bluetooth.read_modules), ('slaves', bluetooth.read_slaves),
            ('connections', bluetooth.read_connections), ('parameters', bluetooth.read_parameters),
            ('locks', bluetooth.read_locks)):
            result = dict(reader(meter, timeout=args.timeout, quiet=True), transport=transport)
            evidence['configuration'][name] = result
            evidence.setdefault('configuration_reads', []).append(dict(name=name, phase=phase, **result))
        if target:
            evidence['mac'] = collect_addresses(target, meter, args.timeout, args.meter_address)
            evidence.setdefault('mac_samples', []).append(dict(phase=phase, **evidence['mac']))

    def read_control():
        nonlocal control
        control = Meter(port=args.control_port).open()
        row = evidence['control_clock'] = dict(transport='COM', port=args.control_port)
        try:
            read_value(control, p698.OAD_CLOCK, args.timeout, row)
        except Exception as exc:
            row['error'] = f'{type(exc).__name__}: {exc}'
        # 表钟失败仍读取配置，不以预读结果屏蔽后续对象。
        return read_configuration(control, 'COM', '串口配置读取')

    def connection_phase(phase, options, idle=False):
        link = None
        try:
            link = ble.open_link(target['device'], **options)
            services = link.services()
            evidence.setdefault('services_by_phase', []).append(dict(phase=phase, services=services))
            if not evidence['services']:
                evidence['services'] = services
            evidence['link_states'].append(dict(phase=phase, state=link.state()))
            meter = Meter.attach(link)
            record_clock(meter, evidence, phase, args.timeout)
            if idle:
                started_connected = link.is_connected
                start = time.monotonic()
                while link.is_connected and time.monotonic() - start < args.idle_seconds:
                    time.sleep(min(0.2, max(0, args.idle_seconds - (time.monotonic() - start))))
                evidence['idle'] = dict(started_connected=started_connected,
                    observed_seconds=round(time.monotonic() - start, 3), disconnected=not link.is_connected,
                    initiator=None, disconnect_reason=None)
                return
            collect_reads(meter, link, evidence, phase, args.rounds, args.timeout, pin)
            if not args.control_port:
                run_stage(evidence, phase + '配置读取', lambda: read_configuration(meter, 'BLE', phase))
            run_stage(evidence, phase + '连接表采样', lambda: sample_connections(
                control or meter, evidence, phase, args.connection_samples, args.connection_interval, args.timeout))
        finally:
            if link is not None:
                try:
                    link.close()
                finally:
                    evidence['transport'].extend(dict(r, phase=phase) for r in link.records())

    def restore():
        snapshot = evidence['config_snapshot']
        selected = dict(entries={oad: snapshot['entries'][oad] for oad in evidence['config_touched']})
        evidence['config_restore'] = bluetooth.restore_config(control, selected, timeout=args.timeout, quiet=True)
        readers = {p698.OAD_BLE_SLAVES:bluetooth.read_slaves,p698.OAD_BLE_PARAMETERS:bluetooth.read_parameters,p698.OAD_BLE_LOCKS:bluetooth.read_locks}
        evidence['restore_readbacks'] = [readers[oad](control,timeout=args.timeout,quiet=True) for oad in selected['entries']]

    with runlog.run(stem.name, logdir=str(folder)):
        try:
            run_stage(evidence, '串口配置读取', read_control,
                      blocked=None if args.control_port else '未选择独立串口，通过蓝牙读取配置')
            run_stage(evidence, '扫描目标', discover)
            control_missing = '独立控制通道未打开' if control is None else None
            run_stage(evidence, '蓝牙配置写入', lambda: apply_configuration(control, evidence, plan, args.timeout),
                      blocked='未选择配置写入' if plan is None else control_missing)
            missing = None if target else '未选定唯一蓝牙目标'
            run_stage(evidence, '首次连接', lambda: connection_phase('首次连接', link_options), blocked=missing)
            reuse = dict(link_options)  # 后续连接保留显式配对策略。
            run_stage(evidence, '重新连接', lambda: connection_phase('重新连接', reuse), blocked=missing)
            run_stage(evidence, '空闲观察前', lambda: connection_phase('空闲观察前', reuse, idle=True),
                      blocked='空闲观察时间为0，未执行' if args.idle_seconds == 0 else missing)
            if control is not None and not evidence['connection_samples']:
                run_stage(evidence, '串口连接表采样', lambda: sample_connections(control, evidence, 'COM',
                          args.connection_samples, args.connection_interval, args.timeout))
            run_stage(evidence, '蓝牙启停', lambda: switch_cycle(control, target, reuse, args, evidence),
                      blocked='未选择启停试验' if not args.switch_test else control_missing or missing)
            run_stage(evidence, '检验脉冲配置', lambda: calibration_request(control, calibration, args.timeout, evidence),
                      blocked='未选择检定配置' if calibration is None else control_missing)
        finally:
            if control is not None:
                try:
                    if evidence.get('config_touched'):
                        run_stage(evidence, '配置恢复', restore)
                finally:
                    run_stage(evidence, '关闭控制串口', control.close)
            evidence['counts'] = dict(planned_reads=args.rounds * 10, attempted_reads=len(evidence['reads']),
                responses_received=sum('transaction' in r for r in evidence['reads']),
                read_exceptions=sum('error' in r for r in evidence['reads']),
                planned_clock_reads=2 + int(args.idle_seconds > 0), attempted_clock_reads=len(evidence['clock_reads']),
                gatt_write_chunks=sum(r['event'] == 'write_chunk' for r in evidence['transport']),
                notifications=sum(r['event'] == 'notify' for r in evidence['transport']))
            save_report(evidence, stem, pin)
            print(f'数据文件：{stem.with_suffix(".json")}')
    return 0  # 退出码表示采集与保存结束；实际应答及异常见记录。


if __name__ == '__main__':
    raise SystemExit(main())
