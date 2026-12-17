"""7-4模组交互：默认全流程采集实际应答及上报，不生成测试结论。"""
import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from application import operations as app_ops, modules as app_modules
from application import objects
from application.meter import Meter
from application.result import announce, capture
from application.operations import operation
from common import runlog
from meterlib import p698 as p, transport

DEFAULT_BAUD = 9600  # 当前RS485采集链路速率。
DEFAULT_ROUNDS = 3  # 每个目标的重复读取轮数。
DEFAULT_TIMEOUT = 3.0  # 单次请求超时，单位秒。
DEFAULT_REPORT_SECONDS = 30.0  # 主动上报观察窗口，单位秒。
DEFAULT_LOGICS = (0, 1)  # 固定目标；扩展目标从管理芯列表取得。


def record(data, output, phase, name, row):
    """单次采集立即落盘，播报原值和异常。"""
    row.update(phase=phase, name=name)
    data['operations'].append(row)
    runlog.emit('result', data=data, channel='B')
    announce(row)
    return row


def targets(listing, requested):
    """仅对调度去重；原始列表、重复逻辑地址和异常项目始终保留。"""
    rows = listing.get('decoded')
    found = [row['logic'] for row in rows] if isinstance(rows, list) else []
    return list(dict.fromkeys([*DEFAULT_LOGICS, *requested, *found]))


def module_change(report):
    """识别3030记录或3320所携带的3030 OAD，避免把任意数据当事件地址。"""
    event = objects.OI_MODULE_CHANGE
    if any(p.oad_bytes(key)[:2] == event.to_bytes(2, 'big')
           for key in report.get('values', {})):
        return True
    if any(p.oad_bytes(row['oad'])[:2] == event.to_bytes(2, 'big')
           for row in report.get('records', [])):
        return True

    def contains(value):
        if isinstance(value, p.ReadError):
            return False
        tag, item = value
        if tag == p.D_OAD:
            return p.oad_bytes(item)[:2] == event.to_bytes(2, 'big')
        return tag in (p.D_Array, p.D_Struct) and any(contains(child) for child in item)

    value = report.get('values', {}).get(objects.OAD_PENDING_EVENTS)
    return contains(value) if value is not None else False


def collect(meter, args, data, output, base, logics, phase):
    """脚本调度基础读取工具；不遍历对象权限表中的任意对象。"""
    for number in range(1, args.rounds + 1):
        for logic in logics:
            row = dict(phase=phase, round=number, logic=logic,
                       time=datetime.now().isoformat(), address=meter.logical_address(logic, base))
            data['modules'].append(row)
            for key, name, read in (
                ('modules', '模组列表', lambda *args, **kwargs: app_modules.read_modules(meter, *args, **kwargs)),
                ('versions', '模组版本列表', lambda *args, **kwargs: app_modules.read_module_versions(meter, *args, **kwargs)),
                ('objects', '对象及访问权限', lambda *args, **kwargs: app_modules.read_module_objects(meter, *args, **kwargs))):
                row[key] = record(data, output, phase, f'逻辑地址{logic}第{number}轮{name}',
                    read(logic, base=base, timeout=args.timeout, quiet=True))
            row['version'] = record(data, output, phase, f'逻辑地址{logic}自身版本',
                operation(meter, 'read', objects.OAD_MODULE_VERSION,
                          chip=row['address'], timeout=args.timeout, quiet=True))
            if logic == 1:
                row['routing'] = []
                for oad in (objects.OAD_CLOCK, objects.OAD_ENERGY_FORWARD_ALL_4):
                    row['routing'].append(record(data, output, phase, '计量芯路由读取',
                        operation(meter, 'read', oad, chip=row['address'],
                                  timeout=args.timeout, quiet=True)))
            runlog.emit('result', data=data, channel='B')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port')
    parser.add_argument('--baud', type=int, default=DEFAULT_BAUD)
    parser.add_argument('--logic', nargs='+', type=int, default=list(DEFAULT_LOGICS),
                        help='额外指定目标0..255；固定读取0、1及管理芯列出的扩展地址')
    parser.add_argument('--rounds', type=int, default=DEFAULT_ROUNDS)
    parser.add_argument('--timeout', type=float, default=DEFAULT_TIMEOUT)
    parser.add_argument('--report-seconds', type=float, default=DEFAULT_REPORT_SECONDS,
                        help='默认监听30秒并确认上报；0跳过观察窗口')
    parser.add_argument('--no-probe', action='store_true', help='跳过打开串口前的自动探活')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args(argv)
    if args.timeout <= 0 or args.baud <= 0 or args.rounds < 1 or args.report_seconds < 0:
        parser.error('超时、波特率、轮数必须大于0；观察时间应大于等于0')
    if any(not 0 <= logic <= 255 for logic in args.logic):
        parser.error('逻辑地址应在0..255内')
    output = args.output or Path(__file__).parent / 'log' / f'7_4_modules_{datetime.now():%Y%m%d_%H%M%S_%f}.json'
    data = dict(project='7-4', started=datetime.now().isoformat(), arguments=vars(args).copy(),
                operations=[], modules=[], reports=[], report_waits=[], scope=dict(
        external_link='PC经RS485访问管理芯及其转发目标，未接入内部模组总线探针',
        registration=dict(executed=False, t0=None, reason='未控制首次上电或插入，无注册及5秒起点记录'),
        reset=dict(executed=False, reason='未制造无应答模组，未采集3次重试及/RST波形'),
        conflict=dict(executed=False, reason='未接入逻辑地址冲突的模组'),
        removal=dict(executed=False, reason='未执行物理移除及内部链路停止观测'),
        module_client=dict(executed=False, reason='未接入可作为客户机发起请求的模组或模拟器'),
        computing_config=dict(executed=False, reason='未观察计算模组发起的表钟及采样配置请求'),
        spi=dict(executed=False, reason='未接入SPI波形、速率及256点采样观测工具'),
        raw_ad=dict(executed=False, reason='未采集原始AD及归一化系数')))
    data['arguments']['output'] = str(output)
    meter = Meter(port=args.port, baud=args.baud, probe=not args.no_probe)
    error, factory_attempted = None, False
    with runlog.execute('7_4_modules', logdir=str(output.parent),
                    result_json=True, result_path=output) as log_path:
        data['log'] = log_path
        try:
            start = time.monotonic()
            meter.open()
            data['open_seconds'] = time.monotonic() - start
            data['serial'] = capture(lambda: transport.serial_settings(meter.ser))
            data['actual_port'] = getattr(meter.ser, 'port', None)
            runlog.step('打开采集串口', f"{data['actual_port'] or '-'} @ {args.baud}bps", status='ok')
            factory_attempted = True  # 应答丢失也可能已经进厂，收尾仍尝试退出。
            data['factory_enter'] = record(data, output, '准备', '进入厂内模式',
                capture(lambda: meter.enter_factory(timeout=args.timeout)))
            if (not data['factory_enter']['ok'] or app_ops.failed(data['factory_enter']['data'])
                    or data['factory_enter']['data']['decoded'] is not True):
                raise RuntimeError('进入厂内模式未得到确认，停止后续采集')
            runlog.step('读取通信地址与模组列表', '管理芯 0/1 及扩展目标')
            address = data['communication_address'] = record(data, output, '准备', '读取通信地址',
                operation(meter, 'read', objects.OAD_COMMUNICATION_ADDRESS,
                          chip=meter.logical_address(0), timeout=args.timeout, quiet=True))
            # 应答头中的服务器地址已经协议层校验，直接使用线序字节，避免反转对象值。
            actual = (address.get('response') or {}).get('frame', {}).get('address')
            base = actual if actual is not None else p.default_address()
            data['base_address'] = dict(value=base, fields=p.decode_address(base),
                source='通信地址读取的实际应答地址域' if actual is not None else '当前工程配置地址；本次未读到实际地址域')
            initial = data['initial_modules'] = record(data, output, '初始列表', '管理芯模组列表',
                app_modules.read_modules(meter, 0, base=base, timeout=args.timeout, quiet=True))
            logics = data['targets'] = targets(initial, args.logic)
            data['discovery'] = dict(list_available=isinstance(initial['decoded'], list),
                reason=None if isinstance(initial['decoded'], list) else '模组列表未完整解析，仍采集固定及显式目标')
            runlog.step('读取通信地址与模组列表', f'目标逻辑地址 {logics}', status='ok')
            runlog.step('多轮读取模组版本与权限', f'{args.rounds} 轮 × {len(logics)} 个逻辑地址')
            collect(meter, args, data, output, base, logics, '重复读取')
            runlog.step('多轮读取模组版本与权限', f'已完成 {len(data["modules"])} 项采集', status='ok')
            data['report_window'] = dict(started=datetime.now().isoformat(), seconds=args.report_seconds,
                                        executed=args.report_seconds > 0)
            runlog.emit('result', data=data, channel='B')
            runlog.step('监听模组主动上报', f'窗口 {args.report_seconds:g}s')
            runlog.emit("text", f'主动上报观察：{args.report_seconds:g}秒；收到上报后保存原帧并发送确认', flush=True, channel='B')
            deadline = time.monotonic() + args.report_seconds
            while time.monotonic() < deadline:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                received = capture(lambda: meter.receive_report(chip=None,
                    timeout=min(left, args.timeout), quiet=True))
                stamp = datetime.now().isoformat()
                if not received['ok']:
                    data['report_waits'].append(dict(time=stamp, result=received))
                    runlog.emit('result', data=data, channel='B')
                    continue
                report = received['data']
                row = dict(time=stamp, result=received,
                           source=p.decode_address(report['frame']['address']),
                           piid=report['piid_raw'])
                data['reports'].append(row)
                runlog.emit('result', data=data, channel='B')
                row['ack'] = record(data, output, '上报观察', '发送上报确认',
                    capture(lambda: meter.acknowledge_report(report, quiet=True)))
                is_chg = module_change(report)
                if is_chg:
                    listing = row['manager_modules'] = record(data, output, '模块变更通知后', '重读管理芯列表',
                        app_modules.read_modules(meter, 0, base=base, timeout=args.timeout, quiet=True))
                    # 事件未必携带目标逻辑地址，重读已知目标及新列表目标，不猜源端口。
                    logics = row['targets'] = targets(listing, logics)
                    collect(meter, args, data, output, base, logics, '模块变更通知后')
                runlog.sheet('reports', f'rpt_{len(data["reports"])}', {
                    'ts': stamp[11:19],
                    'src': f"L{row['source'].get('logic', '-')}",
                    'piid': str(row['piid']),
                    'ev': '命中 3030 模组变更' if is_chg else '普通主动上报',
                    'ack': '已确认' if row['ack'].get('ok') else '确认失败',
                    'reload': f'目标={logics}' if is_chg else '-',
                }, status='ok' if row['ack'].get('ok') else 'warn', create=True)
                runlog.emit('result', data=data, channel='B')
            data['report_window']['finished'] = datetime.now().isoformat()
            runlog.step('监听模组主动上报', f'收到 {len(data["reports"])} 条上报', status='ok')
            runlog.step('收尾重读模组列表', '核对最终模组状态')
            data['final_modules'] = record(data, output, '收尾列表', '管理芯模组列表',
                app_modules.read_modules(meter, 0, base=base, timeout=args.timeout, quiet=True))
            runlog.step('收尾重读模组列表', '完成', status='ok')
        except (Exception, KeyboardInterrupt) as exc:
            error = data['error'] = dict(type=type(exc).__name__, message=str(exc))
            runlog.emit("text", f'采集停止：{error["type"]}：{error["message"]}', flush=True, channel='B')
        finally:
            try:
                if factory_attempted and meter.ser is not None:
                    data['factory_exit'] = record(data, output, '收尾', '退出厂内模式',
                        capture(lambda: meter.exit_factory(timeout=args.timeout)))
                    if (not data['factory_exit']['ok'] or app_ops.failed(data['factory_exit']['data'])
                            or data['factory_exit']['data']['decoded'] is not True) and error is None:
                        error = data['error'] = dict(type='RuntimeError', message='退出厂内模式未得到确认')
            finally:
                data['close'] = capture(meter.close)
                if not data['close']['ok'] and error is None:
                    error = data['error'] = dict(type=data['close']['error'], message=data['close']['message'])
                data['finished'] = datetime.now().isoformat()
                runlog.emit('result', data=data, channel='B')
                runlog.emit("text", f'采集文件：{output}', flush=True, channel='B')
    return (130 if error['type'] == 'KeyboardInterrupt' else 1) if error else 0


if __name__ == '__main__':
    raise SystemExit(main())
