import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from common import runlog
from application import operations as app_ops, meter as app_clocks, energy as app_energy, freezes as app_freezes
from application import services as app_flows
from application.meter import Meter
from meterlib import p698 as p

ENERGY = {
    '0010': '正向有功', '0020': '反向有功',
    '0050': '第一象限无功', '0060': '第二象限无功',
    '0070': '第三象限无功', '0080': '第四象限无功',
    '0110': '正向基波', '0120': '反向基波',
    '0210': '正向谐波', '0220': '反向谐波',
}
MANAGEMENT_FREEZES = (
    ('瞬时', p.FREEZE_SUBCLASS_IMMEDIATE), ('分钟', p.FREEZE_SUBCLASS_MINUTE), ('小时', p.FREEZE_SUBCLASS_HOUR), ('日', p.FREEZE_SUBCLASS_DAY), ('结算日', p.FREEZE_SUBCLASS_SETTLEMENT), ('月', p.FREEZE_SUBCLASS_MONTH),
    ('约定时区', p.FREEZE_SUBCLASS_TIME_ZONE_SWITCH), ('约定时段', p.FREEZE_SUBCLASS_TIME_PERIOD_SWITCH), ('约定费率', p.FREEZE_SUBCLASS_RATE_SWITCH), ('约定阶梯', p.FREEZE_SUBCLASS_LADDER_SWITCH),
    ('阶梯结算', p.FREEZE_SUBCLASS_LADDER_SETTLEMENT),
)


# 测试时刻由脚本明确指定，不读取当前表钟或历史记录来选时间。
MINUTE_DIGITS_TARGET = datetime(2027, 1, 2, 0, 0)
FREEZE_TARGETS = {
    p.FREEZE_SUBCLASS_MINUTE: datetime(2027, 1, 4, 0, 0),
    p.FREEZE_SUBCLASS_HOUR: datetime(2027, 1, 4, 1, 0),
    p.FREEZE_SUBCLASS_DAY: datetime(2027, 1, 5, 0, 0),
    p.FREEZE_SUBCLASS_SETTLEMENT: datetime(2027, 1, 6, 0, 0),
    p.FREEZE_SUBCLASS_MONTH: datetime(2027, 2, 1, 0, 0),
    p.FREEZE_SUBCLASS_TIME_ZONE_SWITCH: datetime(2027, 2, 2, 1, 0),
    p.FREEZE_SUBCLASS_TIME_PERIOD_SWITCH: datetime(2027, 2, 2, 2, 0),
    p.FREEZE_SUBCLASS_RATE_SWITCH: datetime(2027, 2, 2, 3, 0),
    p.FREEZE_SUBCLASS_LADDER_SWITCH: datetime(2027, 2, 2, 4, 0),
    p.FREEZE_SUBCLASS_LADDER_SETTLEMENT: datetime(2027, 2, 3, 0, 0),
}


def digit_values(meter):
    rows = app_ops.require(app_flows.observe(app_energy.read_energy_comparison(meter, ENERGY)))["data"]
    for row in rows:
        row['电类'] = ENERGY[row['oi']]
        runlog.emit("text", '当前精度数据：', row, flush=True, channel='B')
    return rows


def frozen_digits(meter):
    runlog.emit("text", '边界前电量：', digit_values(meter), flush=True, channel='B')
    periods = []
    for chip in ('管理芯', '计量芯'):
        config = app_ops.decoded(app_flows.observe(app_freezes.read_config(meter, p.FREEZE_SUBCLASS_MINUTE, chip=chip)))
        runlog.emit("text", '分钟冻结配置：', chip, config, flush=True, channel='B')
        periods.extend(period for period, oad, _ in config
                       if period > 0)
    boundary = MINUTE_DIGITS_TARGET
    if any(boundary.minute % period for period in periods):
        raise ValueError('固定精度测试时间未对齐分钟冻结配置周期')
    stamp = boundary.strftime('%Y-%m-%d %H:%M:%S')
    runlog.emit("text", '拨钟跨界：', app_ops.require(app_flows.observe(app_flows.cross_time(meter, boundary, chip='计量芯')))["data"], flush=True, channel='B')
    waited = app_flows.observe(app_flows.wait_record(meter, '分钟', p.FREEZE_SUBCLASS_MINUTE, stamp))
    if not waited['stopped'] and waited['data']['record'] is not None:
        runlog.emit("text", '边界后电量：', digit_values(meter), flush=True, channel='B')


def collect_freezes(meter):
    """按调用方指定的固定时刻配置、拨钟并采集；不根据表钟或历史选时。"""
    results, steps = [], []
    for name, subclass in MANAGEMENT_FREEZES:
        runlog.step(f'冻结精度采集: {name}', f'50{subclass:02X}0200')
        saved = None
        local = []
        item = dict(name=name, subclass=subclass, collection=None, restore=None, error=None)
        try:
            if subclass == p.FREEZE_SUBCLASS_IMMEDIATE:
                clock = app_clocks.read_clock(meter, chip='管理芯')
                local.append(clock)
                app_ops.require(clock)
                stamp = datetime.strptime(clock['decoded'], '%Y-%m-%d %H:%M:%S').replace(second=0)
                trigger = app_freezes.trigger_instant(meter, timetag=(clock['decoded'], (1, 1)))
                local.append(trigger)
                app_ops.require(trigger)
                if trigger['dar'] != 0:
                    raise p.ReadError('瞬时冻结动作未返回DAR=0', trigger['dar'])
                result = app_flows.wait_record(meter, name, subclass, stamp.strftime('%Y-%m-%d %H:%M:%S'))
                local.extend(result['steps'])
                item['collection'] = result
                continue

            boundary = FREEZE_TARGETS[subclass]
            if not isinstance(boundary, datetime) or boundary.second or boundary.microsecond:
                raise ValueError('冻结目标时间必须精确到分钟')
            stamp = str(boundary)
            item['target'] = stamp
            runlog.emit("text", '冻结固定目标：', name, stamp, flush=True, channel='B')
            # 先将表钟放到目标前，避免写入切换参数时目标已过期。
            prepared = app_clocks.set_clock(meter, boundary - timedelta(minutes=2), chip='计量芯')
            local.append(prepared)
            app_ops.require(prepared)
            if subclass in (p.FREEZE_SUBCLASS_TIME_ZONE_SWITCH, p.FREEZE_SUBCLASS_TIME_PERIOD_SWITCH, p.FREEZE_SUBCLASS_RATE_SWITCH, p.FREEZE_SUBCLASS_LADDER_SWITCH):
                    switch = f'40{subclass:02X}0200'
                    pairs = {p.FREEZE_SUBCLASS_TIME_ZONE_SWITCH: [('40140200', '40150200')],
                             p.FREEZE_SUBCLASS_TIME_PERIOD_SWITCH: [(f'401602{i:02X}', f'401702{i:02X}') for i in range(1, 9)],
                             p.FREEZE_SUBCLASS_RATE_SWITCH: [('40180300', '40190300')], p.FREEZE_SUBCLASS_LADDER_SWITCH: [('401A0200', '401B0200')]}[subclass]
                    snapshot = app_flows.snapshot_state(meter, chips=(), parameters=tuple(('管理芯', key) for key in [switch] + [b for _, b in pairs]))
                    local.extend(snapshot['steps'])
                    saved = app_ops.require(snapshot)['data']
                    for current, backup in pairs:
                        read = app_ops.operation(meter, 'read', current)
                        local.append(read)
                        value = app_ops.require(read)['raw']
                        configured = app_flows.write_parameter(meter, backup, value)
                        local.extend(configured['steps'])
                        app_ops.require(configured)
                    configured = app_flows.write_parameter(meter, switch, (0x1C, str(boundary)))
                    local.extend(configured['steps'])
                    app_ops.require(configured)
            elif subclass == p.FREEZE_SUBCLASS_LADDER_SETTLEMENT:
                    snapshot = app_flows.snapshot_state(meter, chips=(), parameters=(('管理芯', '401A0200'),))
                    local.extend(snapshot['steps'])
                    saved = app_ops.require(snapshot)['data']
                    fields = list(app_flows.parameter(saved, '管理芯', '401A0200')[1])
                    fields[2] = (1, [(2, [(0x11, boundary.month), (0x11, boundary.day), (0x11, boundary.hour)])] * 4)
                    configured = app_flows.write_parameter(meter, '401A0200', (2, fields))
                    local.extend(configured['steps'])
                    app_ops.require(configured)
            elif subclass == p.FREEZE_SUBCLASS_SETTLEMENT:
                    snapshot = app_flows.snapshot_state(meter, chips=(), parameters=(('管理芯', '41160200'),))
                    local.extend(snapshot['steps'])
                    saved = app_ops.require(snapshot)['data']
                    value = (1, [(2, [(0x11, boundary.day), (0x11, boundary.hour)]), (2, [(0x11, 99), (0x11, 99)]), (2, [(0x11, 99), (0x11, 99)])])
                    configured = app_flows.write_parameter(meter, '41160200', value)
                    local.extend(configured['steps'])
                    app_ops.require(configured)
            elif subclass == p.FREEZE_SUBCLASS_MINUTE:
                    config = app_freezes.read_config(meter, 2)
                    local.append(config)
                    entries = app_ops.decoded(config)
                    if not entries:
                        raise p.ReadError('分钟冻结配置为空')
                    if any(boundary.minute % period for period, _, _ in entries if period > 0):
                        raise ValueError('固定目标未对齐分钟冻结配置周期')
            stamp = str(boundary)
            crossing = app_flows.cross_time(meter, boundary, read_chips=('管理芯', '计量芯'))
            local.extend(crossing['steps'])
            app_ops.require(crossing)
            result = app_flows.wait_record(meter, name, subclass, stamp)
            local.extend(result['steps'])
            item['collection'] = result
        except (ValueError, TypeError, KeyError, IndexError, TimeoutError, RuntimeError, p.ProtocolError) as exc:
            item['error'] = dict(type=type(exc).__name__, message=str(exc))
        finally:
            if saved is not None:
                saved['parameters'].reverse()
                item['restore'] = app_flows.restore_state(meter, saved)
                local.extend(item['restore']['steps'])
            steps.extend(local)
            results.append(item)
            ok_item = item['error'] is None and not (item['collection'] and item['collection'].get('stopped'))
            col_d = (item['collection'] or {}).get('data') if isinstance(item['collection'], dict) else {}
            rec_obj = col_d.get('record') if isinstance(col_d, dict) else None
            st_str = (rec_obj.get('stamp') if isinstance(rec_obj, dict) else None) or item.get('target') or '-'
            res_str = item['error']['message'] if item['error'] else (
                (item['collection'] or {}).get('reason') if (item['collection'] and item['collection'].get('stopped'))
                else (f"序号 #{rec_obj.get('sequence', '-')} · 共 {len(rec_obj.get('values') or {})} 项" if isinstance(rec_obj, dict) else '采集完成')
            )
            runlog.sheet('freezes', f'50{subclass:02X}', {'stamp': str(st_str), 'result': str(res_str)}, status='ok' if ok_item else 'fail')
            runlog.step(f'冻结精度采集: {name}', item['error']['message'] if item['error'] else '完成', status='ok' if ok_item else 'fail')
            runlog.emit("text", '冻结采集证据：', item, flush=True, channel='B')
    return app_ops.collection(results, steps)


def main():
    had_error = False
    with Meter() as meter:
        state = None
        try:
            entered = app_ops.decoded(app_flows.observe(meter.enter_factory())) is True
            runlog.emit("text", '进入厂内：', entered, flush=True, channel='B')
            if not entered:
                raise RuntimeError('未确认进入厂内模式，停止后续修改')
            state = app_ops.require(app_flows.observe(app_flows.snapshot_state(meter, chips=('计量芯',))))["data"]
            runlog.step('读取 11 类冻结原关联配置', f'共 {len(MANAGEMENT_FREEZES)} 类')
            for name, sub in MANAGEMENT_FREEZES:
                try:
                    runlog.emit("text", '冻结原关联配置：', name, app_ops.decoded(app_flows.observe(app_freezes.read_config(meter, sub))), flush=True, channel='B')
                except (ValueError, TimeoutError) as exc:
                    had_error = True
                    runlog.emit("text", '冻结配置读取异常：', name, str(exc), flush=True, channel='B')
            runlog.step('读取 11 类冻结原关联配置', '完成', status='ok')
            runlog.step('读取双芯 6 位高精度电量与脉冲常数', f'{len(ENERGY)} 类电量')
            digit_values(meter)
            pulses = app_ops.value_map(app_flows.observe(app_ops.read_values(meter, ('41090200', '410A0200'))))
            runlog.emit("text", '脉冲常数：', pulses, flush=True, channel='B')
            runlog.step('读取双芯 6 位高精度电量与脉冲常数', '完成', status='ok')
            try:
                runlog.step('分钟冻结边界精度比对', str(MINUTE_DIGITS_TARGET))
                frozen_digits(meter)
                runlog.step('分钟冻结边界精度比对', '完成', status='ok')
            except (ValueError, TimeoutError, RuntimeError) as exc:
                had_error = True
                runlog.step('分钟冻结边界精度比对', str(exc), status='fail')
                runlog.emit("text", '分钟冻结采集异常：', str(exc), flush=True, channel='B')
            res = app_flows.observe(collect_freezes(meter))
            if any(item.get('error') for item in (res.get('data') or [])):
                had_error = True
        except (ValueError, TimeoutError, RuntimeError) as exc:
            had_error = True
            runlog.emit("text", '采集异常：', type(exc).__name__, str(exc), flush=True, channel='B')
        finally:
            try:
                if state is not None:
                    for row in app_flows.observe(app_flows.restore_state(meter, state))["data"]:
                        runlog.emit("text", '恢复回读：', row, flush=True, channel='B')
            finally:
                runlog.emit("text", '退出厂内：', app_ops.decoded(app_flows.observe(meter.exit_factory())), flush=True, channel='B')
    return 1 if had_error else 0


def _run(log):
    runlog.emit("text", '详细日志：', log, channel='B')
    return main()


if __name__ == '__main__':
    raise SystemExit(runlog.execute(
        '1_3_energy_digits_com', _run,
        logdir=str(Path(__file__).resolve().parent / 'log')) or 0)
