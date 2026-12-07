"""7-1操作编排与数据采集；功能结论在结果文档中另行记录。"""
import argparse
import html
import json
import os
import sys
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from application import objects as _objects698
from application.meter import Meter
from application import bluetooth
from application.services import bluetooth as bluetooth_service
from common import runlog
from meterlib import ble, p698


# 7-1默认执行参数。脚本可用--config-file和--calibration-file覆盖，
# 未提供文件时直接使用这些规范字段，不再靠手动开关决定是否执行阶段。
DEFAULT_CONFIG_PLAN = dict(
    slaves=[],
    locks=[],
    parameters=[dict(port=bluetooth.OAD_BLE_PORT, power=bluetooth.BLE_POWER_4_DBM,
                      advertising_ms=100, scanning_ms=100)],
)
# 蒙西表 EZ315-8611 默认值，依据固件 TaskBluet.c 的 Blue_ConfigInit()。
MENGXI_EZ315_8611_DEFAULT_MAC = 'C0:00:00:00:00:01'
MENGXI_EZ315_8611_DEFAULT_SLAVE_1_MAC = 'C4:00:00:00:00:01'
MENGXI_EZ315_8611_DEFAULT_SLAVE_2_MAC = 'C4:00:00:00:00:02'
MENGXI_EZ315_8611_DEFAULT_SLAVE_3_MAC = 'C4:00:00:00:00:03'
MENGXI_EZ315_8611_DEFAULT_PAIRING_MODE = ble.BLE_PAIR_PASSKEY_ENTRY
MENGXI_EZ315_8611_DEFAULT_PASSKEY = '123456'
# Q/ND 10902 39-2023 F.5 特殊配置值，不用于扫描连接。
SLAVE_AUTO_PAIR = bytes.fromhex('FFFFFFFFFFFF')  # 首从机自动配对
SLAVE_UNUSED = bytes.fromhex('FFFFFFFFFFF1')  # 不建立连接
DEFAULT_ENABLE_MINUTES = 1
DEFAULT_PULSE_OBSERVE_SECONDS = 3
DEFAULT_CALIBRATION_PLAN = dict(
    pulse=bluetooth.BLE_PULSE_SECOND,
    meter_address='000000000001',
    channels=[2402],
    port=bluetooth.OAD_BLE_PORT,
    interval_ms=2,
    power=bluetooth.BLE_POWER_0_DBM,
)


def encode(value):
    if isinstance(value, bytes):
        return value.hex().upper()
    return str(value)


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


def save_report(evidence, stem, pin=None):
    """JSON和HTML只展示采集数据及执行记录，共用一次脱敏结果。"""
    saved = evidence_json(evidence, pin, indent=2)
    runlog.emit('result', data=json.loads(saved), path=stem.with_suffix('.json'), channel='B')
    evidence = json.loads(saved)
    communication = evidence.get('communication', {}).get('data', {})
    reads, clocks = [], []
    for phase in ('first_connection', 'reconnection', 'idle'):
        data = communication.get(phase, {}).get('data', {})
        reads.extend(dict(row, **dict(row['operation'], phase=phase,
                          oad=row['operation']['address'], time=row['operation']['requested_at'],
                          response=row['operation']['raw'])) for row in data.get('reads', []))
        if data.get('clock_read'):
            clocks.append(dict(data['clock_read'], phase=phase, oad=data['clock_read']['address'],
                               time=data['clock_read']['requested_at'], response=data['clock_read']['raw']))
    transport = list(communication.get('transport_records', []))
    for phase in ('disable', 'enable'):
        data = evidence.get('switch', {}).get('data', {}).get(phase, {}).get('connection', {}).get('data', {})
        transport.extend(dict(row, phase=phase) for row in data.get('transport_records', []))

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
    stages = [dict(name=name, stopped=value['stopped'], reason=value['reason'])
              for name, value in evidence.items() if isinstance(value, dict) and 'steps' in value]
    page += table('业务动作执行记录', ['动作', '采集中断', '原因'],
                  stages, ('name', 'stopped', 'reason'))
    page += table('表钟读取记录', ['阶段', '电脑时间', 'OAD', '实际返回', 'DAR', '异常', '耗时s'],
                  clocks, ('phase', 'time', 'oad', 'response', 'dar', 'error', 'elapsed'))
    page += table('逐轮读取数据', ['阶段', '轮次', '电脑时间', 'OAD', '实际返回', 'DAR', '异常', '耗时s'],
                  reads, ('phase', 'round', 'time', 'oad', 'response', 'dar', 'error', 'elapsed'))
    page += '<h2>完整采集记录</h2><pre>' + html.escape(saved) + '</pre>'
    page += '<h2>完整收发记录</h2><pre>'
    page += html.escape(json.dumps(transport, ensure_ascii=False, indent=2)) + '</pre>'
    runlog.emit('report', text=page, path=stem.with_suffix('.html'), channel='B')


def main():
    parser = argparse.ArgumentParser(description='7-1蓝牙黑盒测试：独立采集广播、698通信、重连、配置及空闲状态')
    parser.add_argument('--address')
    parser.add_argument('--control-port', help='控制通道串口；省略时自动选择唯一可用串口')
    parser.add_argument('--scan-time', type=float, default=8)
    parser.add_argument('--timeout', type=float, default=3)
    parser.add_argument('--rounds', type=int, default=3)
    parser.add_argument('--idle-seconds', type=float, default=15)  # 默认15s便于日常验证，长测可传120
    parser.add_argument('--pin-env', help='从环境变量读取6位PIN；输出脱敏')
    parser.add_argument('--pair-timeout', type=float, default=20)
    parser.add_argument('--connect-timeout', type=float, default=18)  # 预留Windows冷连与GATT发现耗时
    parser.add_argument('--write-timeout', type=float, default=3)
    parser.add_argument('--use-module-routing', action='store_true', help='经40310200扩展模组路由访问（默认直连管理芯0x43）')
    parser.add_argument('--pair-policy', type=int, choices=(ble.PAIR_NONE,ble.PAIR_IF_NEEDED,ble.PAIR_REQUIRE_EXISTING), default=ble.PAIR_IF_NEEDED, help='0不配对，1需要时配对，2要求已有配对')
    parser.add_argument('--pairing-mode',type=int,choices=(ble.BLE_PAIR_JUST_WORKS, ble.BLE_PAIR_PASSKEY_ENTRY),default=MENGXI_EZ315_8611_DEFAULT_PAIRING_MODE)
    parser.add_argument('--cached-services', action='store_true')
    parser.add_argument('--config-file', type=Path, help='JSON：slaves/parameters/locks；省略时使用内置预设并自动执行')
    parser.add_argument('--calibration-file', type=Path, help='JSON：pulse/meter_address/channels；省略时使用内置预设并自动执行')
    parser.add_argument('--connection-samples', type=int, default=1)
    parser.add_argument('--connection-interval', type=float, default=1)
    args = parser.parse_args()
    if args.rounds < 1 or min(args.scan_time, args.timeout, args.pair_timeout, args.connect_timeout, args.write_timeout) <= 0 or args.idle_seconds < 0:
        parser.error('轮数和超时必须为正，空闲观察时间不能为负')
    if args.connection_samples < 1 or not 0 <= args.connection_interval <= 60:
        parser.error('连接表采样次数应为正，采样间隔应为0～60秒')
    pin = (os.environ.get(args.pin_env) if args.pin_env else
           MENGXI_EZ315_8611_DEFAULT_PASSKEY
           if args.pairing_mode == ble.BLE_PAIR_PASSKEY_ENTRY else None)
    if args.pin_env and (not pin or len(pin) != 6 or not pin.isascii() or not pin.isdecimal()):
        parser.error('PIN环境变量应包含6位ASCII数字')
    if pin is not None and args.pairing_mode != ble.BLE_PAIR_PASSKEY_ENTRY:
        parser.error('PIN仅用于--pairing-mode 2')
    if args.pair_policy != ble.PAIR_NONE and args.pairing_mode == ble.BLE_PAIR_PASSKEY_ENTRY and pin is None:
        parser.error('口令输入模式缺少PIN')
    plan = json.loads(args.config_file.read_text(encoding='utf-8')) if args.config_file else DEFAULT_CONFIG_PLAN
    if args.config_file and (not isinstance(plan, dict) or not plan or set(plan) - {'slaves', 'parameters', 'locks'}):
        parser.error('配置JSON仅接受非空slaves、parameters、locks字段')
    calibration = json.loads(args.calibration_file.read_text(encoding='utf-8')) if args.calibration_file else DEFAULT_CALIBRATION_PLAN
    if args.calibration_file:
        if not isinstance(calibration, dict) or not {'pulse', 'meter_address', 'channels'} <= calibration.keys() or set(calibration) - {'pulse', 'meter_address', 'channels', 'port', 'interval_ms', 'power'}:
            parser.error('检定JSON要求pulse、meter_address、channels，可选port、interval_ms、power')
        if calibration['pulse'] == bluetooth.BLE_PULSE_EXIT:
            parser.error('检定试验pulse使用0～6')
        bluetooth.calibration_value(**calibration)
    link_options = dict(pin=pin, pairing_mode=args.pairing_mode, pair_timeout=args.pair_timeout,
                        connect_timeout=args.connect_timeout, write_timeout=args.write_timeout,
                        pair_policy=args.pair_policy,
                        use_cached_services=args.cached_services)
    folder = Path(__file__).parent / 'log'
    folder.mkdir(exist_ok=True)
    evidence = dict(parameters=vars(args), address_input=dict(
        source='显式MAC参数' if args.address else '业务层7-1测试目标常量'))
    evidence['dependencies'] = {name: version(name) for name in ('bleak','winrt-Windows.Devices.Bluetooth','winrt-Windows.Devices.Enumeration') if sys.platform == 'win32' or name == 'bleak'}
    evidence['capabilities'] = dict(link_encryption=None, phy=None, throughput=None, pulse_waveform=None,
        concurrent_peers=None, reason='当前API或单PC连接未提供对应观测；保留可获得的原始数据')
    # 编排层只确定测试参数、调用完整业务动作并展示结果。
    oads = [_objects698.OAD_CLOCK, p698.compose_oad(0x2000, 2),
            _objects698.OAD_CURRENT, _objects698.OAD_ENERGY_FORWARD_ALL_2,
            _objects698.OAD_ENERGY_FORWARD_ALL_4]
    control = None
    original = {}
    issues = []
    with runlog.execute('7_1_bluetooth', logdir=str(folder), result_json=True) as log_path:
        stem = Path(log_path).with_suffix('') if log_path and log_path != '(未落盘)' else folder / '7_1_bluetooth_nolog'
        try:
            control = Meter(port=args.control_port).open()
            evidence['state'] = bluetooth_service.read_bluetooth_state(
                control, timeout=args.timeout, quiet=True)
            st_data = evidence['state']['data']
            st_summary = ', '.join(
                f"{k}=Data" if v.get('response_choice') == 'Data' else f"{k}=DAR={v.get('dar')}"
                for k, v in st_data.items() if isinstance(v, dict)
            )
            runlog.emit('text', f'[阶段1·状态] {st_summary}', channel='B')
            for k, v in st_data.items():
                if isinstance(v, dict) and v.get('response_choice') != 'Data':
                    issues.append(f"读{k}失败(DAR={v.get('dar')})")

            target_mac = args.address or MENGXI_EZ315_8611_DEFAULT_MAC
            evidence['address_input'].update(target_mac=target_mac,
                source='显式MAC参数' if args.address else '脚本层蒙西EZ315-8611默认MAC常量')
            evidence['configuration'] = bluetooth_service.configure_bluetooth(
                control, plan, timeout=args.timeout, quiet=True)
            cfg_data = evidence['configuration']['data']
            original = cfg_data['original']
            cfg_summary = ', '.join(
                f"{k}=一致" if cfg_data['comparison'].get(k) is True else f"{k}=写DAR={cfg_data['writes'][k].get('dar')}"
                for k in cfg_data['writes']
            )
            runlog.emit('text', f'[阶段2·配置] {cfg_summary}', channel='B')
            for k, eq in cfg_data['comparison'].items():
                if eq is not True:
                    issues.append(f"配置{k}未生效(DAR={cfg_data['writes'][k].get('dar')})")

            evidence['communication'] = bluetooth_service.collect_bluetooth_communication(
                control, target_mac, oads, rounds=args.rounds,
                idle_seconds=args.idle_seconds, scan_seconds=args.scan_time,
                link_options=link_options, timeout=args.timeout, quiet=True,
                connection_samples=args.connection_samples,
                connection_interval=args.connection_interval,
                use_module_routing=args.use_module_routing)
            communication = evidence['communication']['data']
            runlog.emit('text',
                f"[阶段3~4·BLE通信] 扫描{len(communication.get('scan', []))}台 · 目标 {communication.get('target')} · "
                f"{'全部正常' if not evidence['communication']['stopped'] else evidence['communication']['reason']}",
                channel='B')
            if evidence['communication']['stopped']:
                issues.append(f"BLE通信: {evidence['communication']['reason']}")

            evidence['switch'] = bluetooth_service.collect_bluetooth_switch(
                control, communication['target'], enable_minutes=DEFAULT_ENABLE_MINUTES,
                scan_seconds=args.scan_time, link_options=link_options,
                timeout=args.timeout, quiet=True,
                use_module_routing=args.use_module_routing)
            runlog.emit('text',
                f"[阶段5·启停] {'正常' if not evidence['switch']['stopped'] else evidence['switch']['reason']}",
                channel='B')
            if evidence['switch']['stopped']:
                issues.append(f"蓝牙启停: {evidence['switch']['reason']}")

            evidence['calibration'] = bluetooth_service.collect_bluetooth_pulse(
                control, calibration, observe_seconds=DEFAULT_PULSE_OBSERVE_SECONDS,
                timeout=args.timeout, quiet=True)
            cal_data = evidence['calibration']['data']
            runlog.emit('text',
                f"[阶段6·检定脉冲] 启动DAR={cal_data['command'].get('dar')} · 退出DAR={cal_data['exit'].get('dar')}",
                channel='B')
            if evidence['calibration']['stopped']:
                issues.append(f"检定脉冲: {evidence['calibration']['reason']}")
        finally:
            try:
                if control is not None:
                    try:
                        if original:
                            evidence['restore'] = bluetooth_service.restore_bluetooth_config(
                                control, original, timeout=args.timeout, quiet=True)
                            runlog.emit('text',
                                f"[阶段7·恢复] {'全部已恢复' if not evidence['restore']['stopped'] else evidence['restore']['reason']}",
                                channel='B')
                    finally:
                        control.close()
            finally:
                save_report(evidence, stem, pin)
                if log_path != '(未落盘)':
                    runlog.emit('text', f'数据文件：{stem.with_suffix(".json")}', channel='B')
                if issues:
                    runlog.emit('text', f'[7-1 汇总] 存在 {len(issues)} 项未通过/固件不支持：' + '；'.join(issues[:4]), channel='B')
                else:
                    runlog.emit('text', '[7-1 汇总] 全部阶段通信与采集正常', channel='B')
    return 2 if issues else 0


if __name__ == '__main__':
    raise SystemExit(main())
