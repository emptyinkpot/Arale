"""3-2离线回归：真实698编解码、内存表、虚拟时间；禁止打开串口。

运行：python -B scripts/check_rate_schedule.py
"""
import contextlib
import copy
import csv
import importlib
import io
import math
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
sys.dont_write_bytecode = True
from application import meter, objects as o, operations as op, services
from application.services import rates
from application.result import save
from meterlib import p698 as p

script = importlib.import_module('project.tests_com._test_3_2_rate_schedule_blackbox_collect')


class VirtualTime:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now = max(self.now + seconds, math.nextafter(self.now, math.inf))


class MemoryMeter:
    """经真实请求/应答APDU操作内存；只模拟本次使用的对象和定时复制行为。"""
    def __init__(self, clock):
        self.time, self.anchor, self.epoch = clock, 0, datetime(2026, 10, 17, 12)
        self.calls, self.fail = [], None
        self.values = {key: (p.D_Unsigned, n) for key, n in (
            (o.OAD_RATE_COUNT, 4), (o.OAD_DAY_PERIOD_COUNT, 2), (o.OAD_ZONE_COUNT, 2),
            (o.OAD_DAY_TABLE_COUNT, 2), (o.OAD_HOLIDAY_COUNT, 0), (o.OAD_WEEKEND_TABLE, 2))}
        self.values[o.OAD_WEEKEND_MASK] = (p.D_BitString, (8, b'\x7f'))
        for key in (o.OAD_TIME_SWITCH_DATE, o.OAD_ZONE_SWITCH_DATE):
            self.values[key] = (p.D_DateTimeS, (0, 0, 0, 0, 0, 0, 255))
        for keys, rate in ((o.DAY_CURRENT, 1), (o.DAY_BACKUP, 2)):
            table = script.table_raw([(0, 0, rate), (12, 0, rate + 1)])
            table[1].extend([copy.deepcopy(table[1][-1])] * 12)
            for key in keys:
                self.values[key] = copy.deepcopy(table)
        for base, table in ((o.OAD_ZONE_CURRENT, 1), (o.OAD_ZONE_BACKUP, 2)):
            for index in range(1, 15):
                self.values[base[:6] + f'{index:02X}'] = (
                    p.D_Struct, [(p.D_Unsigned, v) for v in (1 if index == 1 else 7, 1, table)])
        self.values[o.OAD_HOLIDAYS[:6] + '01'] = (p.D_Struct, [(p.D_Date, (255,) * 5), (p.D_Unsigned, 255)])

    def stamp(self):
        return self.epoch + timedelta(seconds=self.time.now - self.anchor)

    def tick(self):
        for timer, current, backup in (
            (o.OAD_TIME_SWITCH_DATE, o.DAY_CURRENT, o.DAY_BACKUP),
            (o.OAD_ZONE_SWITCH_DATE,
             [o.OAD_ZONE_CURRENT[:6] + f'{n:02X}' for n in range(1, 15)],
             [o.OAD_ZONE_BACKUP[:6] + f'{n:02X}' for n in range(1, 15)])):
            raw = self.values[timer][1]
            try:
                target = datetime.fromisoformat(raw) if isinstance(raw, str) else datetime(
                    raw[0] * 256 + raw[1], *raw[2:6])
            except ValueError:
                continue
            if self.stamp() >= target:
                for a, b in zip(current, backup):
                    self.values[a] = copy.deepcopy(self.values[b])
                self.values[timer] = (p.D_DateTimeS, (0, 0, 0, 0, 0, 0, 255))

    def read(self, key):
        if key == o.OAD_CLOCK:
            return p.D_DateTimeS, self.stamp().strftime('%Y-%m-%d %H:%M:%S')
        if key in (*o.DAY_CURRENT, *o.DAY_BACKUP):
            return p.D_Array, self.values[key][1][:self.values[o.OAD_DAY_PERIOD_COUNT][1]]
        if key in (o.OAD_ZONE_CURRENT, o.OAD_ZONE_BACKUP):
            return p.D_Array, [self.values[key[:6] + f'{n:02X}'] for n in range(1, self.values[o.OAD_ZONE_COUNT][1] + 1)]
        if key == o.OAD_HOLIDAYS:
            return p.D_Array, [self.values[key[:6] + '01']] * self.values[o.OAD_HOLIDAY_COUNT][1]
        return self.values[key]

    def write(self, key, value):
        if key == o.OAD_CLOCK:
            self.epoch, self.anchor = datetime.fromisoformat(value[1]), self.time.now
            return 0
        if key in (*o.DAY_CURRENT, o.OAD_ZONE_CURRENT):
            return 3
        if key in o.DAY_BACKUP:
            entries = sorted(set(tuple(v for _, v in row) for _, row in value[1]))
            if any(60 * b[0] + b[1] - 60 * a[0] - a[1] < 15 for a, b in zip(entries, entries[1:])):
                return 3
            if len(entries) > 1 and 1440 - entries[-1][0] * 60 - entries[-1][1] + entries[0][0] * 60 + entries[0][1] < 15:
                return 3
            value = script.table_raw(entries + [entries[-1]] * (14 - len(entries)))
        if key == o.OAD_ZONE_BACKUP:
            entries = value[1] + [value[1][-1]] * (14 - len(value[1]))
            for n, raw in enumerate(entries, 1):
                self.values[key[:6] + f'{n:02X}'] = copy.deepcopy(raw)
            return 0
        self.values[key] = copy.deepcopy(value)
        return 0

    def exchange(self, request, **kwargs):
        self.time.now += 0.02
        self.tick()
        # 组帧和校验也经过真实协议函数，不访问任何传输端口。
        frame = p.decode_frame(p.encode_frame(request))
        req = p.decode_request(frame['apdu'])
        self.calls.append(req)
        if self.fail:
            self.fail(req)
        key = req['oad']
        if req['operation'] == 'read':
            response = dict(service_code=p.C_GetResponse, kind=1, piid=req['piid'], values={key: self.read(key)})
        else:
            response = dict(service_code=p.C_SetResponse, kind=1, piid=req['piid'], oad=key,
                            dar=self.write(key, req['value']))
        wire = p.encode_response(response)
        return p.decode_response(wire)


class RateScheduleChecks(unittest.TestCase):
    def setUp(self):
        self.clock = VirtualTime()
        self.device = MemoryMeter(self.clock)
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch('time.monotonic', self.clock.monotonic))
        self.stack.enter_context(patch('time.sleep', self.clock.sleep))
        self.stack.enter_context(patch('serial.Serial', side_effect=AssertionError('离线验证禁止打开串口')))
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))

    def snapshot(self):
        result = services.snapshot_rate_config(self.device, full_slots=True, full_period_count=14, full_config=True)
        op.require(result)
        return result['data']

    def test_wire_values_and_sunday_follow_current_firmware(self):
        op.require(meter.write_holiday(self.device, 1, '2027-06-20', 3, quiet=True))
        req = self.device.calls[-1]
        self.assertEqual(req['value'], (p.D_Struct, [(p.D_Date, (7, 235, 6, 20, 0)), (p.D_Unsigned, 3)]))
        result = meter.write_weekend_config(self.device, 0x7f, 4, quiet=True)
        op.require(result)
        self.assertEqual(self.device.values[o.OAD_WEEKEND_MASK], (p.D_BitString, (8, b'\x7f')))

    def test_full_snapshot_and_restore_preserve_both_sets_and_hidden_entries(self):
        original = copy.deepcopy(self.device.values)
        state = self.snapshot()
        self.assertEqual(self.device.values, original)
        for n in script.TABLE_NUMBERS:
            op.require(meter.write_day_table(self.device, n, script.DAY_TABLES[n], quiet=True))
        op.require(meter.write_zone_table(self.device, script.ZONE_ENTRIES, quiet=True))
        op.require(meter.write_holiday(self.device, 1, '2027-06-15', 3, quiet=True))
        for func in (services.activate_day_tables, services.activate_zone_table):
            op.require(func(self.device, self.device.stamp().replace(second=0) + timedelta(minutes=2), quiet=True))
        result = services.restore_rate_config(self.device, state)
        self.assertFalse(result['stopped'], result['data'])
        self.assertEqual(self.device.values, original)
        self.assertEqual([r['oad'] for r in self.device.calls[-4:] if r['operation'] == 'write'],
                         [o.OAD_TIME_SWITCH_DATE, o.OAD_ZONE_SWITCH_DATE])

    def test_snapshot_cleanup_continues_after_one_restore_error(self):
        def fail(req):
            if req['operation'] == 'write' and req['oad'] == o.OAD_HOLIDAY_COUNT and req['value'][1] == 0:
                raise OSError('模拟恢复假日数量时通信中断')
        self.device.fail = fail
        result = services.snapshot_rate_config(self.device, full_slots=True, full_period_count=14, full_config=True)
        self.assertTrue(result['stopped'])
        self.assertEqual(self.device.values[o.OAD_DAY_PERIOD_COUNT], (p.D_Unsigned, 2))
        self.assertEqual(len(result['data']['snapshot_restore']), 2)

    def test_existing_day_only_restore_accepts_repeated_tail(self):
        original = copy.deepcopy(self.device.values)
        snapshot = services.snapshot_rate_config(self.device, full_slots=True, full_period_count=14)
        state = op.require(snapshot)['data']
        op.require(meter.write_day_table(self.device, 1, script.DAY_TABLES[1], quiet=True))
        result = services.restore_rate_config(self.device, state)
        self.assertFalse(result['stopped'], result['data'])
        self.assertEqual(self.device.values, original)

    def test_unrecoverable_baseline_stops_before_test_writes(self):
        self.device.values[o.DAY_CURRENT[0]] = script.table_raw([(255, 255, 255)] * 14)
        result = services.snapshot_rate_config(self.device, full_slots=True, full_period_count=14, full_config=True)
        self.assertTrue(result['stopped'])
        self.assertEqual(self.device.values[o.OAD_DAY_PERIOD_COUNT], (p.D_Unsigned, 2))
        self.assertFalse(any(r['operation'] == 'write' and r['oad'].startswith('4017') for r in self.device.calls))

    def test_full_collector_records_all_tables_boundaries_weekdays_and_restores(self):
        original = copy.deepcopy(self.device.values)
        output = io.StringIO()
        collector = script.Collector(self.device, Path('unused.json'), csv.writer(output), output, measure_seconds=1)
        def energy(*args, **kwargs):
            self.assertEqual(kwargs['slots'], tuple(range(1, 14)))
            items = {base[:6] + f'{slot:02X}': dict(value=Decimal(str(self.clock.now)), diagnostics=[])
                     for base in script.ENERGY_OADS for slot in range(1, 14)}
            return op.collection(dict(items=items))
        with patch.object(script, 'save'), patch.object(script.energy, 'read_slots', side_effect=energy):
            collector.collect()
        measurements = collector.evidence['measurements']
        self.assertEqual(len(measurements), 294)
        csv_rows = list(csv.reader(io.StringIO(output.getvalue())))
        self.assertEqual(len(csv_rows), 294 * 26)
        self.assertTrue(all(len(row) == len(script.CSV_COLUMNS) for row in csv_rows))
        self.assertEqual(self.device.values, original)
        refusals = [r['result']['dar'] for r in collector.evidence['operations'] if r['label'].endswith('原始SET')]
        self.assertEqual(refusals, [0, 3, 0, 3])
        probes = collector.evidence['current_writes']
        self.assertEqual({row['oad'] for row in probes}, {o.OAD_ZONE_CURRENT, *o.DAY_CURRENT})
        self.assertTrue(all(row['before']['result']['raw'] != row['requested'] for row in probes))
        self.assertTrue(all(row['write']['result']['dar'] == 3 and row['after'] for row in probes))
        daily = [row for row in measurements if row['case_id'].startswith('day-')]
        self.assertEqual(len(daily), 224)
        self.assertEqual({(row['reference_table'], row['period'], row['phase']) for row in daily},
                         {(n, period, phase) for n in range(1, 9) for period in range(1, 15)
                          for phase in ('分界前', '分界后')})
        self.assertEqual(len({row['boundary'] for row in daily}), 112)
        zones = [row for row in measurements if row['case_id'].startswith('zone-')]
        self.assertEqual(len(zones), 24)
        rollover = [row for row in zones if row['case_id'] == 'zone-1-edge']
        self.assertEqual([(row['reference_table'], row['boundary']) for row in rollover],
                         [(8, '2028-01-01 00:00:00'), (1, '2028-01-01 00:00:00')])
        weekday_noons = [row for row in measurements if row['case_id'].startswith('week-')
                         and row['case_id'].endswith('-noon')]
        self.assertEqual(len(weekday_noons), 7)
        for row in weekday_noons:
            weekday = int(row['case_id'].split('-')[1])
            clock = datetime.fromisoformat(row['first']['clocks']['管理芯']['result']['decoded'])
            self.assertEqual(clock.isoweekday() % 7, weekday)
            self.assertEqual(row['reference_table'], 4)
        masks = [r['value'][1][1][0] for r in self.device.calls
                 if r['operation'] == 'write' and r['oad'] == o.OAD_WEEKEND_MASK]
        self.assertTrue({0x7f ^ (1 << n) for n in range(7)}.issubset(masks))
        operations = {r['label']: r['result'] for r in collector.evidence['operations'] if 'result' in r}
        def day_values(prefix):
            return {key: step['raw'] for key, step in operations[prefix + ' 当前8张日时段表']['data'].items()}
        zone_before, zone_after = '年时区表独立切换切换前', '年时区表独立切换切换后'
        day_before, day_after = '日时段表独立切换切换前', '日时段表独立切换切换后'
        self.assertEqual(day_values(zone_before), day_values(zone_after))
        self.assertNotEqual(operations[zone_before + ' ' + o.OAD_ZONE_CURRENT]['raw'],
                            operations[zone_after + ' ' + o.OAD_ZONE_CURRENT]['raw'])
        self.assertNotEqual(day_values(day_before), day_values(day_after))
        self.assertEqual(operations[day_before + ' ' + o.OAD_ZONE_CURRENT]['raw'],
                         operations[day_after + ' ' + o.OAD_ZONE_CURRENT]['raw'])
        self.assertFalse(any(k in collector.evidence for k in ('passed', 'verdict')))
        with tempfile.TemporaryDirectory(dir=ROOT / 'scripts') as folder:
            path = Path(folder) / 'evidence.json'
            save(path, collector.evidence)
            self.assertIn('公共假日与周休日重合', path.read_text(encoding='utf-8'))

    def test_unexpected_current_write_acceptance_is_kept_and_restored(self):
        original = copy.deepcopy(self.device.values)
        output = io.StringIO()
        collector = script.Collector(self.device, Path('unused.json'), csv.writer(output), output, measure_seconds=1)
        write = self.device.write
        def accept_one(key, value):
            if key == o.DAY_CURRENT[4]:
                self.device.values[key] = copy.deepcopy(value)
                return 0
            return write(key, value)
        with patch.object(script, 'save'), patch.object(self.device, 'write', side_effect=accept_one), \
                patch.object(collector, 'measure'):
            collector.collect()
        rows = collector.evidence['current_writes']
        self.assertEqual(len(rows), 9)
        accepted = next(row for row in rows if row['oad'] == o.DAY_CURRENT[4])
        self.assertEqual(accepted['write']['result']['dar'], 0)
        self.assertEqual(accepted['after']['result']['raw'], accepted['requested'])
        self.assertEqual(self.device.values, original)

    def test_backup_readback_mismatch_stops_before_runtime_and_restores(self):
        original = copy.deepcopy(self.device.values)
        output = io.StringIO()
        collector = script.Collector(self.device, Path('unused.json'), csv.writer(output), output, measure_seconds=1)
        write = self.device.write
        def drop_one(key, value):
            if key == o.DAY_BACKUP[6] and value == script.table_raw(script.DAY_TABLES[7]):
                return 0  # 模拟应答成功却未保存，后续不得按此表安排运行场景。
            return write(key, value)
        with patch.object(script, 'save'), patch.object(self.device, 'write', side_effect=drop_one):
            with self.assertRaisesRegex(RuntimeError, '读回内容与本轮配置不符'):
                collector.collect()
        self.assertEqual(collector.evidence['measurements'], [])
        self.assertIn('读回内容', collector.evidence['interruption']['message'])
        self.assertEqual(self.device.values, original)

    def test_exception_still_restores_and_null_is_kept(self):
        original = copy.deepcopy(self.device.values)
        output = io.StringIO()
        collector = script.Collector(self.device, Path('unused.json'), csv.writer(output), output, measure_seconds=1)
        with patch.object(script, 'save'), patch.object(collector, 'abnormal_inputs', side_effect=RuntimeError('采集中断')):
            with self.assertRaisesRegex(RuntimeError, '采集中断'):
                collector.collect()
        self.assertEqual(self.device.values, original)
        item = dict(value=None, diagnostics=[])
        sample = dict(at='clock', clocks={}, energy=dict(result=op.collection(dict(items={
            script.ENERGY_OADS[0][:6] + '01': item}))))
        with patch.object(script, 'save'), patch.object(collector, 'slots', return_value=sample):
            collector.measure('null原样')
        values_at = script.CSV_COLUMNS.index('开始电量')
        self.assertEqual(list(csv.reader(io.StringIO(output.getvalue())))[0][values_at:values_at + 3],
                         ['null', 'null', 'null'])
        output.seek(0)
        output.truncate()
        sample['energy'] = dict(error=dict(type='TimeoutError', message='模拟超时'))
        with patch.object(script, 'save'), patch.object(collector, 'slots', return_value=sample):
            collector.measure('读取失败')
        row = list(csv.reader(io.StringIO(output.getvalue())))[0]
        self.assertEqual(row[values_at:values_at + 3], ['', '', ''])
        self.assertIn('TimeoutError', row[-1])


if __name__ == '__main__':
    unittest.main(verbosity=2)
