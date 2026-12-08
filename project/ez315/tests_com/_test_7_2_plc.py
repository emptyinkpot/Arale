"""7-2载波：采集端口配置与698收发；默认只读，不生成测试结论。"""
import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from application import objects, plc
from application.meter import Meter
from application.result import capture, json_value
from application.operations import operation
from common import runlog
from meterlib import transport


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port')
    parser.add_argument('--baud', type=int, default=9600)
    parser.add_argument('--link-kind', choices=('rs485', 'plc'), default='rs485',
                        help='记录实际连接用途；脚本无法自动识别接线拓扑')
    parser.add_argument('--port-index', type=int, default=1)
    parser.add_argument('--rounds', type=int, default=3)
    parser.add_argument('--timeout', type=float, default=3.0)
    parser.add_argument('--no-probe', action='store_true', help='跳过打开串口前的自动探活')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args(argv)
    if args.rounds < 1 or args.timeout <= 0 or args.baud <= 0:
        parser.error('轮数、超时、波特率必须大于0')
    port_oad = plc.port_oad(args.port_index)  # 输入错误在打开硬件前报告。
    output = args.output or Path(__file__).parent / 'log' / f'7_2_plc_{datetime.now():%Y%m%d_%H%M%S_%f}.json'
    data = dict(project='7-2', started=datetime.now().isoformat(), arguments=vars(args).copy(), reads=[],
                scope=dict(link_kind=args.link_kind, power_on_t0=None,
                           observation='采集端口Data与所选链路的698应答；未测CCO组网、掉电回落、上电5秒和天线安全'))
    data['arguments']['output'] = str(output)
    meter = Meter(port=args.port, baud=args.baud, probe=not args.no_probe)
    error = None
    with runlog.execute(output.stem, logdir=str(output.parent),
                    result_json=True, result_path=output):
        try:
            start = time.monotonic()
            meter.open()
            data['open_seconds'] = time.monotonic() - start
            data['serial'] = capture(lambda: transport.serial_settings(meter.ser))
            data['actual_port'] = getattr(meter.ser, 'port', None)
            runlog.step('打开采集串口', f"{data['actual_port'] or '-'} ({args.link_kind})", status='ok')
            for number in range(1, args.rounds + 1):
                runlog.step('轮询载波端口与 698 通信', f'第 {number}/{args.rounds} 轮')
                row = dict(round=number, time=datetime.now().isoformat(),
                           ports=plc.read_ports(meter, timeout=args.timeout, quiet=True),
                           port=plc.read_port_config(meter, port_oad, timeout=args.timeout, quiet=True),
                           clock=operation(meter, 'read', objects.OAD_CLOCK, timeout=args.timeout, quiet=True),
                           energy=operation(meter, 'read', objects.OAD_ENERGY_FORWARD_ALL_4,
                                            timeout=args.timeout, quiet=True))
                data['reads'].append(row)
                runlog.step('轮询载波端口与 698 通信', f'第 {number}/{args.rounds} 轮完成', status='ok')
                runlog.emit('result', data=data, channel='B')
                runlog.emit("text", json.dumps(row, ensure_ascii=False, default=json_value), channel='B')
        except Exception as exc:
            error = data['error'] = dict(type=type(exc).__name__, message=str(exc))
        finally:
            data['close'] = capture(meter.close)
            data['finished'] = datetime.now().isoformat()
            runlog.emit('result', data=data, channel='B')
            runlog.emit("text", f'采集文件：{output}', channel='B')
    return 1 if error else 0


if __name__ == '__main__':
    raise SystemExit(main())
