"""7-3 RS485：采集五档速率及正反接698应答，保存原值，不生成测试结论。"""
import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from application import operations as app_ops
from application import rs485, objects
from application.meter import Meter
from application.result import announce, capture
from application.operations import operation
from common import runlog
from meterlib import p698 as p, transport

BAUDS = (p.COMDCB_BAUD_1200, p.COMDCB_BAUD_2400, p.COMDCB_BAUD_4800,
         p.COMDCB_BAUD_9600, p.COMDCB_BAUD_19200)  # 第3项规定的五档速率。
READS = (objects.OAD_CLOCK, objects.OAD_CURRENT, objects.OAD_ENERGY_FORWARD_ALL_4)


def record(data, output, phase, name, row):
    """每次操作立即保存，终端只播报实际返回内容。"""
    row.update(phase=phase, name=name)
    data['operations'].append(row)
    runlog.emit('result', data=data, channel='B')
    announce(row)
    return row


def read_port(meter, args, data, output, phase):
    return record(data, output, phase, '读取RS485端口', rs485.read_ports(
        meter, index=args.port_index, timeout=args.timeout, quiet=True))


def collect(meter, args, data, output, phase, *, requested_baudrate=None):
    """各阶段使用相同对象；拒读和超时均保存后继续下一次读取。"""
    stage = dict(phase=phase, started=datetime.now().isoformat(),
                 serial=capture(lambda: transport.serial_settings(meter.ser)),
                 requested_baudrate=requested_baudrate, reads=[])
    data['stages'].append(stage)
    for number in range(1, args.rounds + 1):
        row = dict(round=number, time=datetime.now().isoformat(), values=[])
        stage['reads'].append(row)
        for oad in READS:
            value = operation(meter, 'read', oad, timeout=args.timeout, quiet=True)
            row['values'].append(value)
            record(data, output, phase, f'第{number}轮读取', value)
    stage['finished'] = datetime.now().isoformat()
    runlog.emit('result', data=data, channel='B')


def local_baud(meter, baud, data, output, phase):
    """仅在实际变速时清除旧速率的会话碎片；原始事务已单独保存。"""
    with meter.locked():
        if transport.serial_settings(meter.ser)['baudrate'] == baud:
            return
        row = capture(lambda: transport.set_baudrate(meter.ser, baud))
        record(data, output, phase, f'电脑串口切换到{baud}bps', row)
        if not row['ok']:
            raise OSError(f'电脑串口切速异常：{row["message"]}')
        meter.reset_link_state()


def locate(meter, candidates, args, data, output, phase):
    """有限次数只读探测；完整匹配的Data或DAR应答均可确认该速率有通信。"""
    for baud in dict.fromkeys(candidates):
        local_baud(meter, baud, data, output, phase)
        row = read_port(meter, args, data, output, phase)
        row['probe_baudrate'] = baud
        runlog.emit('result', data=data, channel='B')
        if row['response'] is not None and row['error'] is None:
            return baud, row
    return None, None


def configure(meter, target, args, data, output, phase):
    """发送一次配置；应答丢失时查找实际速率，不重复写命令。"""
    current = transport.serial_settings(meter.ser)['baudrate']
    requested = p.COMDCB_BAUD_RATES[target['comdcb'][0]]
    change = dict(phase=phase, requested=target, previous_local_baudrate=current)
    data['changes'].append(change)
    runlog.emit('result', data=data, channel='B')  # 发送前先保存意图，异常退出仍可追溯。
    with meter.locked():
        result = rs485.write_port(meter, args.port_index, target['comdcb'],
            target['function'], timeout=args.timeout, quiet=True)
        change['write'] = record(data, output, phase, f'配置{requested}bps', result)
        refused = (result['response_choice'] == 'DAR' and result['dar'] is not None
                   and result['dar'] != 0 and result['error'] is None)
        # 固件在处理方法时更新参数，应答发送后重新初始化接收口。
        # 完整成功应答后尝试新速率；应答异常时也保留已生效的可能性。
        candidates = [current] if refused else [requested, current, args.baud, *(
            p.COMDCB_BAUD_RATES[enum] for enum in BAUDS)]
        baud, readback = locate(meter, candidates, args, data, output, phase + '读回')
    change.update(observed_baudrate=baud, readback=readback)
    runlog.emit('result', data=data, channel='B')
    if baud is None:
        raise RuntimeError('候选速率均未收到完整匹配应答，停止后续配置并尝试恢复')
    return readback


def restore(meter, original, args, data, output):
    """恢复前先只读寻找链路；恢复配置最多发送一次，并保存实际读回。"""
    row = data['restore'] = dict(started=datetime.now().isoformat(), original=original)
    runlog.emit('result', data=data, channel='B')
    current = transport.serial_settings(meter.ser)['baudrate']
    baud, before = locate(meter, [current, args.baud, *(
        p.COMDCB_BAUD_RATES[enum] for enum in BAUDS)], args, data, output, '恢复前探测')
    row['before'] = before
    if baud is None:
        row.update(executed=False, reason='未找到有完整应答的速率，恢复写入未发送')
    elif before['decoded'] == original:
        row.update(executed=False, reason='读回配置与原配置相同', readback=before)
    else:
        row['executed'] = True
        runlog.emit('result', data=data, channel='B')
        row['readback'] = configure(meter, original, args, data, output, '恢复原配置')
    row['finished'] = datetime.now().isoformat()
    runlog.emit('result', data=data, channel='B')


def wait_for_reverse(data, output):
    """等待期间不发帧；回车仅作为操作员确认，不证明物理换线。"""
    row = data['wiring_wait'] = dict(started=datetime.now().isoformat(),
        monotonic_started=time.monotonic(), resumed=False, source='终端回车确认')
    runlog.emit('result', data=data, channel='B')
    try:
        runlog.emit('text', '正接采集结束。等待切换为反接，完成后按回车继续（Ctrl+C结束）：', channel='B', end='')
        answer = input()
        while answer.strip():
            runlog.emit('text', '等待回车继续反接采集（Ctrl+C结束）：', channel='B', end='')
            answer = input()
        row.update(resumed=True, confirmed_orientation='reverse')
    except (EOFError, KeyboardInterrupt) as exc:
        row['error'] = dict(type=type(exc).__name__, message=str(exc))
        raise
    finally:
        row.update(finished=datetime.now().isoformat(), monotonic_finished=time.monotonic())
        runlog.emit('result', data=data, channel='B')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port')
    parser.add_argument('--baud', type=int, default=9600, help='开始采集时电脑和被测口的速率')
    parser.add_argument('--port-index', type=int, default=1, help='实际接线对应的电表端口序号')
    parser.add_argument('--rounds', type=int, default=3)
    parser.add_argument('--timeout', type=float, default=3.0)
    parser.add_argument('--read-only', action='store_true', help='只采集当前配置，不执行五档配置写入')
    parser.add_argument('--wiring', choices=('interactive', 'current'), default='interactive',
                        help='默认正接采集后等待回车再采集反接；current只记录当前接线')
    parser.add_argument('--no-probe', action='store_true', help='跳过打开串口前的自动探活')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args(argv)
    if args.rounds < 1 or args.timeout <= 0 or args.baud <= 0:
        parser.error('轮数、超时、波特率必须大于0')
    try:
        rs485.port_oad(args.port_index)
    except ValueError as exc:
        parser.error(str(exc))
    output = args.output or Path(__file__).parent / 'log' / f'7_3_rs485_{datetime.now():%Y%m%d_%H%M%S_%f}.json'
    data = dict(project='7-3', started=datetime.now().isoformat(), arguments=vars(args).copy(),
        operations=[], stages=[], changes=[], scope=dict(
            initial_wiring='正接（操作员初始接线约定）' if args.wiring == 'interactive' else '当前接线，方向未确认',
            wiring_source='操作员约定及终端确认，未使用物理换线传感器',
            port_source='--port-index指定，程序无法自动确认接线端口',
            default_baud=dict(executed=False, reason='当前配置不作为出厂缺省值证据'),
            power_on=dict(executed=False, t0=None, reason='无电表供电控制和上电完成触发工具，未采集上电3秒'),
            electrical=dict(executed=False, reason='未采集耐压、电气隔离和失效保护')))
    data['arguments']['output'] = str(output)
    meter = Meter(port=args.port, baud=args.baud, probe=not args.no_probe)
    error = None
    factory_attempted = False
    with runlog.execute('7_3_rs485', logdir=str(output.parent),
                    result_json=True, result_path=output) as log_path:
        data['log'] = log_path
        try:
            start = time.monotonic()
            meter.open()
            data['open_seconds'] = time.monotonic() - start
            data['serial'] = capture(lambda: transport.serial_settings(meter.ser))
            data['actual_port'] = getattr(meter.ser, 'port', None)
            runlog.step('打开采集串口', f"{data['actual_port'] or '-'} @ {args.baud}bps", status='ok')
            factory_attempted = True  # 命令可能已生效但应答丢失，收尾仍尝试退出。
            data['factory_enter'] = record(data, output, '采集准备', '进入厂内模式',
                capture(lambda: meter.enter_factory(timeout=args.timeout)))
            if (not data['factory_enter']['ok'] or app_ops.failed(data['factory_enter']['data'])
                    or data['factory_enter']['data']['decoded'] is not True):
                raise RuntimeError('进入厂内模式未得到确认，停止后续采集，实际异常已保存')
            runlog.step('读取 RS485 原配置与基准采集', f'端口 {args.port_index}')
            data['ports'] = record(data, output, '原配置', '读取全部RS485端口',
                rs485.read_ports(meter, timeout=args.timeout, quiet=True))
            baseline = data['port'] = read_port(meter, args, data, output, '原配置')
            collect(meter, args, data, output, '正接' if args.wiring == 'interactive' else '当前接线')
            runlog.step('读取 RS485 原配置与基准采集', f'{args.rounds} 轮基准采集完成', status='ok')
            original = baseline['decoded']
            reason = None
            if args.read_only:
                reason = '已选择只读采集'
            elif original is None or baseline['diagnostics'] or baseline['error']:
                reason = '原端口配置未完整读到，未发送配置命令'
            elif original['comdcb'][0] not in p.COMDCB_BAUD_RATES:
                reason = '原配置为自适应速率，当前流程无法原样恢复，未发送配置命令'
            elif p.COMDCB_BAUD_RATES[original['comdcb'][0]] != args.baud:
                reason = '所选端口配置速率与当前电脑速率不同，未发送配置命令'
            if reason:
                data['speed_collection'] = dict(executed=False, reason=reason)
                runlog.step('五档速率切换采集', f'跳过: {reason}', status='ok')
                runlog.emit("text", reason, flush=True, channel='B')
            else:
                data['speed_collection'] = dict(executed=True)
                try:
                    for enum in BAUDS:
                        target = dict(original, comdcb=(enum, *original['comdcb'][1:]))
                        requested = p.COMDCB_BAUD_RATES[enum]
                        phase = f'请求{requested}bps后'
                        runlog.step('五档速率切换采集', f'切换至 {requested}bps')
                        configure(meter, target, args, data, output, phase)
                        collect(meter, args, data, output, phase, requested_baudrate=requested)
                    runlog.step('五档速率切换采集', '5 档波特率采集完成', status='ok')
                finally:
                    runlog.step('恢复 RS485 原波特率', f'{args.baud}bps')
                    try:
                        restore(meter, original, args, data, output)
                    finally:
                        local_baud(meter, args.baud, data, output, '恢复电脑原速率')
                    runlog.step('恢复 RS485 原波特率', f'已恢复 {args.baud}bps', status='ok')
            if args.wiring == 'interactive':
                runlog.step('等待人工换线反接', '正接完成，等待回车确认')
                wait_for_reverse(data, output)
                runlog.step('反接通信采集', f'{args.rounds} 轮')
                data['reverse_port'] = read_port(meter, args, data, output, '反接')
                collect(meter, args, data, output, '反接')
                runlog.step('反接通信采集', '反接采集完成', status='ok')
            else:
                data['wiring_wait'] = dict(resumed=False, reason='已选择只采集当前接线')
        except (Exception, KeyboardInterrupt) as exc:
            error = data['error'] = dict(type=type(exc).__name__, message=str(exc))
            runlog.emit("text", f'采集停止：{error["type"]}：{error["message"]}', flush=True, channel='B')
        finally:
            try:
                if meter.ser is not None:
                    data['local_restore'] = capture(lambda: local_baud(meter, args.baud, data, output, '关闭前恢复电脑速率'))
                    if factory_attempted:
                        data['factory_exit'] = record(data, output, '收尾', '退出厂内模式',
                            capture(lambda: meter.exit_factory(timeout=args.timeout)))
                        if (not data['factory_exit']['ok'] or app_ops.failed(data['factory_exit']['data'])
                                or data['factory_exit']['data']['decoded'] is not True) and error is None:
                            error = data['error'] = dict(type='RuntimeError',
                                message='退出厂内模式未得到确认，实际异常已保存')
            finally:
                data['close'] = capture(meter.close)
                data['finished'] = datetime.now().isoformat()
                runlog.emit('result', data=data, channel='B')
                runlog.emit("text", f'采集文件：{output}', flush=True, channel='B')
    return (130 if error['type'] == 'KeyboardInterrupt' else 1) if error else 0


if __name__ == '__main__':
    raise SystemExit(main())
