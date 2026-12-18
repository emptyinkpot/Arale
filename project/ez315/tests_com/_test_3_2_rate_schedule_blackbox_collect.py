"""3-2 纯串口数据采集：两套费率、年时区、时段、特殊日及实际分费率计量。

修改配置和两芯表钟，结束时恢复原当前/备用表、数量、特殊日和切换日期。
编程、校时和跨界产生的历史记录保留。无项目通过/失败判定，无调试器访问。
分费率电量观测需要负载；零增量按实际值记录，不能据此确认费率切换。
"""
import argparse
import csv
import math
import sys
import time
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from application import energy, meter as rates, objects, operations as op, services
from application.meter import Meter

from common import runlog
from meterlib import p698 as p

RATE_COUNT = 12  # 本轮采集T1～T12，槽位1另为总电量
TABLE_NUMBERS = tuple(range(1, 9))  # 当前、备用各8张日时段表
PERIOD_MINUTES = (*range(0, 181, 15), 23 * 60)  # 每张表14段，含15分钟间隔和跨零点时段
DAY_TABLES = {number: tuple((minute // 60, minute % 60, (index + number - 1) % RATE_COUNT + 1)
                           for index, minute in enumerate(PERIOD_MINUTES)) for number in TABLE_NUMBERS}
ZONE_ENTRIES = tuple((number, 1, number) for number in TABLE_NUMBERS)  # 1～8月1日起依次采用表1～8
HOLIDAY_MONTH_DAY = (6, 15)
HOLIDAY_TABLE = 3  # 公共假日引用当前日时段表3
WEEKEND_TABLE = 4  # 周休日引用当前日时段表4
ENERGY_SLOTS = tuple(range(1, RATE_COUNT + 2))  # OAD索引1总槽，2～13为T1～T12
ENERGY_OADS = (objects.OAD_ENERGY_FORWARD_ALL_4, objects.OAD_ENERGY_REVERSE_ALL_4)
CSV_COLUMNS = ('场景编号', '场景', '配置引用的日时段表', '配置中的时段序号', '交界时间', '采集阶段',
               'OAD', '电量槽位', '开始电量', '结束电量', '增量', '单位', '实际等待秒数',
               '开始采集时间', '结束采集时间', '开始两芯表钟', '结束两芯表钟', '开始读取异常', '结束读取异常')
PAUSED_SWITCH_DATE = (p.D_DateTimeS, (8, 51, 12, 31, 23, 59, 255))  # 2099-12-31 23:59，固件读回的秒字段为FF


def table_raw(entries):
    """仅组织测试输入；编码与组帧仍由p698完成，包括异常业务数据。"""
    return (p.D_Array, [(p.D_Struct, [(p.D_Unsigned, v) for v in row]) for row in entries])


class Collector:
    def __init__(self, meter, writer, csv_file, *, measure_seconds=60, timeout=3):
        self.meter, self.writer, self.csv_file = meter, writer, csv_file
        self.measure_seconds, self.timeout = measure_seconds, timeout
        self.evidence = dict(started_at=datetime.now().isoformat(), operations=[], measurements=[], snapshot=None,
                             plan=dict(rate_count=RATE_COUNT, day_tables=DAY_TABLES, zones=ZONE_ENTRIES,
                                       holiday_month_day=HOLIDAY_MONTH_DAY, holiday_table=HOLIDAY_TABLE,
                                       weekend_table=WEEKEND_TABLE, energy_slots=ENERGY_SLOTS,
                                       measure_seconds=measure_seconds,
                                       table_reference_note='表号为配置引用；实际计量依据各槽原值和增量查看'),
                             current_writes=[])

    def record(self, label, func, *args, **kwargs):
        row = dict(label=label, requested_at=datetime.now().isoformat(timespec='milliseconds'))
        try:
            row['result'] = func(*args, **kwargs)
        except Exception as exc:
            row['error'] = dict(type=type(exc).__name__, message=str(exc), dar=getattr(exc, 'dar', None))
        row['answered_at'] = datetime.now().isoformat(timespec='milliseconds')
        self.evidence['operations'].append(row)
        runlog.emit('result', data=self.evidence, channel='B')
        result = row.get('result', {})
        runlog.emit("text", label, 'DAR=', result.get('dar'), 'error=', row.get('error') or result.get('error'),
              '停止原因=', result.get('reason'), flush=True, channel='B')
        return row

    def needed(self, label, func, *args, **kwargs):
        """检查后续操作所需的通信条件；拒绝应答已落盘，不形成项目判定。"""
        row = self.record(label, func, *args, **kwargs)
        if 'error' in row:
            raise RuntimeError(f'{label}: {row["error"]}')
        result = op.require(row['result'])
        for step in result.get('steps', []):
            op.require(step)
        return result

    def read(self, label, key):
        return self.record(label, op.operation, self.meter, 'read', key, timeout=self.timeout)

    def write(self, label, key, raw):
        return self.needed(label, services.write_parameter, self.meter, key, raw, timeout=self.timeout)

    def config(self, label):
        for key in (objects.OAD_ZONE_COUNT, objects.OAD_DAY_TABLE_COUNT, objects.OAD_DAY_PERIOD_COUNT,
                    objects.OAD_RATE_COUNT, objects.OAD_HOLIDAY_COUNT, objects.OAD_ZONE_SWITCH_DATE,
                    objects.OAD_TIME_SWITCH_DATE, objects.OAD_WEEKEND_MASK, objects.OAD_WEEKEND_TABLE,
                    objects.OAD_ZONE_CURRENT, objects.OAD_ZONE_BACKUP, objects.OAD_HOLIDAYS):
            self.read(f'{label} {key}', key)
        for backup in (False, True):
            self.record(f'{label} {"备用" if backup else "当前"}8张日时段表',
                        rates.read_day_tables, self.meter, backup=backup, timeout=self.timeout)

    def slots(self, label):
        clocks = {chip: self.record(label + chip + '表钟', rates.read_clock, self.meter, chip=chip,
                                    timeout=self.timeout) for chip in ('管理芯', '计量芯')}
        result = self.record(label + '正反向有功总槽和T1～T12', energy.read_slots,
                             self.meter, ENERGY_OADS, slots=ENERGY_SLOTS, timeout=self.timeout)
        return dict(at=datetime.now().isoformat(timespec='milliseconds'), clocks=clocks, energy=result)

    def measure(self, label, *, case_id='', table=None, period=None, boundary=None, phase='观察'):
        first = self.slots(label + '开始')
        started = time.monotonic()
        while (remaining := self.measure_seconds - (time.monotonic() - started)) > 0:
            runlog.emit("text", f'{label}：计量等待剩余{remaining:.0f}秒', flush=True, channel='B')
            time.sleep(min(10, remaining))
        waited = time.monotonic() - started
        last = self.slots(label + '结束')
        stamp = boundary.isoformat(sep=' ') if boundary else ''
        row = dict(label=label, case_id=case_id, reference_table=table, period=period, boundary=stamp,
                   phase=phase, first=first, last=last, waited_seconds=waited, increments=[])

        def items(sample):
            return ((sample['energy'].get('result') or {}).get('data') or {}).get('items', {})

        def error(sample, item):
            result = sample['energy'].get('result') or {}
            return sample['energy'].get('error') or result.get('error') or (
                item.get('diagnostics') if item else result.get('reason') or '未取得此项数据') or ''

        def clocks(sample):
            return str({c: r.get('result', {}).get('decoded') for c, r in sample['clocks'].items()})

        a, b = items(first), items(last)
        for base in ENERGY_OADS:
            for slot in ENERGY_SLOTS:
                key = base[:6] + f'{slot:02X}'
                av, bv = a.get(key), b.get(key)
                ae, be = error(first, av), error(last, bv)
                x, y = (av.get('value') if av and not ae else ''), (bv.get('value') if bv and not be else '')
                delta = None if x is None or y is None else ''
                if av and bv and not av.get('diagnostics') and not bv.get('diagnostics') and all(
                    isinstance(v, (Decimal, int)) and not isinstance(v, bool) for v in (x, y)):
                    delta = y - x
                slot_name = '总槽' if slot == 1 else f'T{slot - 1}'
                row['increments'].append(dict(oad=key, slot=slot, first=av, last=bv, increment=delta))
                values = (case_id, label, '' if table is None else table, '' if period is None else period,
                          stamp, phase, key, slot_name, x, y, delta, 'kWh', round(waited, 3),
                          first['at'], last['at'], clocks(first), clocks(last), ae, be)
                self.writer.writerow(['null' if v is None else v for v in values])
        self.csv_file.flush()
        self.evidence['measurements'].append(row)
        runlog.emit('result', data=self.evidence, channel='B')

    def cross(self, label, boundary, *, before=10):
        return self.needed(label, services.cross_time, self.meter, boundary, before=before, after=5,
                           wait_timeout=before + 40, request_timeout=self.timeout,
                           read_chips=('计量芯', '管理芯'))

    def at(self, label, target, *, case_id='', table=None, boundary=None, phase='观察'):
        self.cross(label + '拨钟并等待分界', target)
        period = next((index for index, minute in reversed(list(enumerate(PERIOD_MINUTES, 1)))
                       if minute <= target.hour * 60 + target.minute), None) if table is not None else None
        self.measure(label, case_id=case_id, table=table, period=period, boundary=boundary, phase=phase)

    def boundary(self, label, target, *, case_id, before_table, after_table):
        # 给两轮逐槽读取预留通信时间；实际起止表钟仍随每个窗口保存。
        lead = self.measure_seconds + 2 * len(ENERGY_OADS) * len(ENERGY_SLOTS) * self.timeout + 60
        self.at(label + '分界前', target - timedelta(seconds=lead), case_id=case_id,
                table=before_table, boundary=target, phase='分界前')
        self.at(label + '分界后', target, case_id=case_id,
                table=after_table, boundary=target, phase='分界后')

    def switch(self, label, activate):
        clock = self.needed(label + '读取表钟', rates.read_clock, self.meter, chip='管理芯', timeout=self.timeout)
        boundary = datetime.fromisoformat(clock['decoded']).replace(second=0) + timedelta(minutes=5)
        self.config(label + '切换前')
        self.needed(label + '设置未来日期并自然跨过切换时刻', activate, self.meter, boundary,
                    before=15, after=5, wait_timeout=55, request_timeout=self.timeout)
        self.config(label + '切换后')

    def abnormal_inputs(self):
        for label, entries in (
            ('15分钟间隔', [(0, 0, 1), (0, 15, 2)]),
            ('14分钟间隔', [(0, 0, 1), (0, 14, 2)]),
            ('时段输入乱序', [(0, 30, 2), (0, 0, 1)]),
            ('跨零点间隔14分钟', [(0, 0, 1), (23, 46, 2)])):
            w_rec = self.record(label + '原始SET', op.operation, self.meter, 'write', objects.DAY_BACKUP[0],
                        table_raw(entries), timeout=self.timeout)
            rb_rec = self.read(label + 'SET后读回', objects.DAY_BACKUP[0])
            w_res = w_rec.get('result') or {}
            rb_res = rb_rec.get('result') or {}
            w_dar = w_res.get('dar')
            want_ok = label == '15分钟间隔'
            abn_ok = (w_dar in (0, None)) if want_ok else (w_dar not in (0, None) or label == '时段输入乱序')
            runlog.sheet('abnormal', label, {
                'dar': f'DAR={w_dar}' if w_dar is not None else 'OK',
                'rb': f"读回 {len(rb_res.get('decoded') or [])} 段" if isinstance(rb_res.get('decoded'), list) else str(rb_res.get('dar') or '已读回'),
            }, status='ok' if abn_ok else 'fail', detail={'kind': 'kv', 'oad': objects.DAY_BACKUP[0], 'title': f'{label} 探测明细', 'items': [{'k': '写DAR', 'v': str(w_dar)}, {'k': '回读raw', 'v': str(rb_res.get('raw'))[:120]}]})
            self.write(label + '恢复备用日时段表1并读回', objects.DAY_BACKUP[0], table_raw(DAY_TABLES[1]))

    def probe_current_tables(self):
        """对当前9张表逐一发送有改动的合法内容；任何拒绝均继续保留写后读取。"""
        alternate_zones = tuple((month, day, table % len(TABLE_NUMBERS) + 1)
                                for month, day, table in ZONE_ENTRIES)
        probes = [('当前年时区表', objects.OAD_ZONE_CURRENT,
                   table_raw(ZONE_ENTRIES), table_raw(alternate_zones))]
        for number in TABLE_NUMBERS:
            alternate = tuple((hour, minute, rate % RATE_COUNT + 1)
                              for hour, minute, rate in DAY_TABLES[number])
            probes.append((f'当前日时段表{number}', objects.DAY_CURRENT[number - 1],
                           table_raw(DAY_TABLES[number]), table_raw(alternate)))
        for label, key, primary, alternate in probes:
            before = self.read(label + '写前', key)
            row = dict(oad=key, before=before, requested=None, write=None, after=None)
            self.evidence['current_writes'].append(row)
            result = before.get('result')
            if result is None or op.failed(result) or result.get('raw') in (None, (p.D_NULL, None)):
                row['reason'] = '未取得写前内容，无法安排有改动的写入请求'
            else:
                row['requested'] = alternate if result['raw'] == primary else primary
                row['write'] = self.record(label + '写入不同内容', op.operation, self.meter, 'write', key,
                                           row['requested'], timeout=self.timeout)
                row['after'] = self.read(label + '写后', key)
                w_dar = (row['write'].get('result') or {}).get('dar')
                same = (row['after'].get('result') or {}).get('raw') == result['raw']
                ro_ok = (w_dar not in (0, None)) and same
                runlog.sheet('ro_protect', key, {
                    'dar': f'DAR={w_dar}' if w_dar is not None else 'OK',
                    'unchanged': '一致 (未改写)' if same else '内容被改写!',
                }, status='ok' if ro_ok else 'fail')
            runlog.emit('result', data=self.evidence, channel='B')

    def expect_config(self, label, key, raw):
        """后续场景依赖此配置；内容不符时保存实际值并中止编排，进入恢复。"""
        result = self.needed(label, op.operation, self.meter, 'read', key, timeout=self.timeout)
        if result.get('raw') != raw:
            raise RuntimeError(f'{label}: 读回内容与本轮配置不符，停止后续场景采集')

    def configure_backup_tables(self):
        for number in TABLE_NUMBERS:
            self.needed(f'写备用日时段表{number} 共14段', rates.write_day_table,
                        self.meter, number, DAY_TABLES[number], timeout=self.timeout)
            self.expect_config(f'读回备用日时段表{number}', objects.DAY_BACKUP[number - 1],
                               table_raw(DAY_TABLES[number]))
        self.needed('写备用年时区表 8个时区', rates.write_zone_table,
                    self.meter, ZONE_ENTRIES, timeout=self.timeout)
        self.expect_config('读回备用年时区表', objects.OAD_ZONE_BACKUP, table_raw(ZONE_ENTRIES))

    def set_weekend(self, label, mask):
        self.needed(label, rates.write_weekend_config, self.meter, mask, WEEKEND_TABLE, timeout=self.timeout)
        self.expect_config(label + '读回星期特征字', objects.OAD_WEEKEND_MASK,
                           (p.D_BitString, (8, bytes((mask,)))))
        self.expect_config(label + '读回引用表号', objects.OAD_WEEKEND_TABLE, (p.D_Unsigned, WEEKEND_TABLE))

    def collect_day_tables(self, year):
        for number in TABLE_NUMBERS:
            for index, minute in enumerate(PERIOD_MINUTES, 1):
                self.boundary(f'日时段表{number} 第{index}/14段交界',
                              datetime(year, number, 4) + timedelta(minutes=minute),
                              case_id=f'day-{number}-{index:02d}', before_table=number, after_table=number)

    def collect_zone_boundaries(self, year):
        for index, (month, day, table) in enumerate(ZONE_ENTRIES):
            self.at(f'第{index + 1}年时区内 普通日采用表{table}', datetime(year, month, 3, 12),
                    case_id=f'zone-{index + 1}-inside', table=table)
            # 第1时区的交界取下一年元旦，同时记录年底表8到新年表1的引用关系。
            target = datetime(year + (index == 0), month, day)
            self.boundary(f'第{index + 1}年时区起用交界', target, case_id=f'zone-{index + 1}-edge',
                          before_table=ZONE_ENTRIES[index - 1][2], after_table=table)

    def collect_special_days(self, year):
        holiday = datetime(year, *HOLIDAY_MONTH_DAY, 12)
        ordinary_table = next(table for month, day, table in reversed(ZONE_ENTRIES)
                              if (month, day) <= HOLIDAY_MONTH_DAY)
        self.at('启用假日前的普通日', holiday, case_id='holiday-disabled-before', table=ordinary_table)
        self.needed('公共假日第1项采用日时段表3', rates.write_holiday,
                    self.meter, 1, holiday.date(), HOLIDAY_TABLE, timeout=self.timeout)
        self.record('公共假日第1项读回', rates.read_holidays, self.meter, index=1, timeout=self.timeout)
        self.write('启用1个公共假日', objects.OAD_HOLIDAY_COUNT, (p.D_Unsigned, 1))
        self.boundary('进入公共假日', holiday.replace(hour=0), case_id='holiday-start',
                      before_table=ordinary_table, after_table=HOLIDAY_TABLE)
        self.at('公共假日当天', holiday, case_id='holiday-noon', table=HOLIDAY_TABLE)
        self.boundary('离开公共假日', holiday.replace(hour=0) + timedelta(days=1), case_id='holiday-end',
                      before_table=HOLIDAY_TABLE, after_table=ordinary_table)
        self.write('停用公共假日 逐个采集周休日', objects.OAD_HOLIDAY_COUNT, (p.D_Unsigned, 0))
        self.at('停用假日后的同一天', holiday, case_id='holiday-disabled-after', table=ordinary_table)

        # 当前固件星期日为bit0；位值0启用该周休日。逐位测试，覆盖每个星期位。
        anchor = holiday.replace(day=8, hour=0)  # 七个测试日期及前后一天均留在6月同一年时区
        sunday = anchor + timedelta(days=(6 - anchor.weekday()) % 7)
        for weekday in range(7):
            target = sunday + timedelta(days=weekday)
            mask = 0x7F ^ (1 << weekday)
            self.set_weekend(f'只启用星期位{weekday} 特征字{mask:02X}', mask)
            case_id = f'week-{weekday}'
            self.boundary(f'进入星期位{weekday}对应的周休日', target, case_id=case_id + '-start',
                          before_table=ordinary_table, after_table=WEEKEND_TABLE)
            self.at(f'星期位{weekday}对应的周休日当天', target.replace(hour=12),
                    case_id=case_id + '-noon', table=WEEKEND_TABLE)
            self.boundary(f'离开星期位{weekday}对应的周休日', target + timedelta(days=1),
                          case_id=case_id + '-end', before_table=WEEKEND_TABLE, after_table=ordinary_table)

        self.set_weekend('启用全部七个周休日', 0x00)
        self.at('全部星期位启用后的周休日', holiday + timedelta(days=1),
                case_id='week-all', table=WEEKEND_TABLE)
        self.write('重新启用公共假日 采集重合日期', objects.OAD_HOLIDAY_COUNT, (p.D_Unsigned, 1))
        # 两个配置同时引用3、4；实际采用哪个表由计量原值与增量提供证据。
        self.at('公共假日与周休日重合', holiday, case_id='special-overlap', table=(HOLIDAY_TABLE, WEEKEND_TABLE))
        self.write('停用公共假日 保留周休日', objects.OAD_HOLIDAY_COUNT, (p.D_Unsigned, 0))
        self.at('停用假日后仍为周休日', holiday, case_id='special-week-only', table=WEEKEND_TABLE)
        self.set_weekend('停用全部周休日', 0x7F)
        self.at('特殊日全部停用后的普通日', holiday, case_id='special-disabled', table=ordinary_table)

    def collect(self):
        snapshot = self.needed('保存原配置及两芯表钟', services.snapshot_rate_config, self.meter,
                               full_slots=True, full_period_count=14, full_config=True, timeout=self.timeout)
        state = self.evidence['snapshot'] = snapshot['data']
        try:
            runlog.emit('result', data=self.evidence, channel='B')
            runlog.step('读取初始费率配置与写保护探测', '当前/备用表与参数')
            self.config('初始配置')
            for key in (objects.OAD_TIME_SWITCH_DATE, objects.OAD_ZONE_SWITCH_DATE):
                self.write('暂缓原约定切换任务', key, PAUSED_SWITCH_DATE)
            for key, count in ((objects.OAD_RATE_COUNT, RATE_COUNT), (objects.OAD_DAY_TABLE_COUNT, len(TABLE_NUMBERS)),
                               (objects.OAD_DAY_PERIOD_COUNT, len(PERIOD_MINUTES)), (objects.OAD_ZONE_COUNT, len(ZONE_ENTRIES)),
                               (objects.OAD_HOLIDAY_COUNT, 0)):
                self.write('设置本轮数量', key, (p.D_Unsigned, count))
            self.set_weekend('停用周休日 设置引用表4', 0x7F)
            self.probe_current_tables()
            runlog.step('读取初始费率配置与写保护探测', '完成', status='ok')
            runlog.step('配置备用套并测试异常输入', '8 张日表 + 8 时区 + 4 组异常输入')
            self.configure_backup_tables()
            self.abnormal_inputs()
            runlog.step('配置备用套并测试异常输入', '完成', status='ok')
            year = min(datetime.fromisoformat(state['clocks']['管理芯']).year + 1, 2098)
            self.cross('定位测试日期', datetime(year, 1, 2, 12))
            self.switch('年时区表独立切换', services.activate_zone_table)
            self.expect_config('确认本轮年时区表已启用', objects.OAD_ZONE_CURRENT, table_raw(ZONE_ENTRIES))
            self.switch('日时段表独立切换', services.activate_day_tables)
            for number in TABLE_NUMBERS:
                self.expect_config(f'确认本轮当前日时段表{number}已启用', objects.DAY_CURRENT[number - 1],
                                   table_raw(DAY_TABLES[number]))
            runlog.step('采集 8 张日时段表交界计量', f'年份 {year}')
            n0 = len(self.evidence['measurements'])
            self.collect_day_tables(year)
            w_sub = self.evidence['measurements'][n0:]
            runlog.sheet('phases', 'day_tables', {'windows': f'{len(w_sub)}/{len(w_sub)}', 'status': f'已采 {len(w_sub)} 窗口'}, status='ok')
            runlog.step('采集 8 张日时段表交界计量', '完成', status='ok')
            runlog.step('采集 8 个年时区边界计量', f'年份 {year}')
            n1 = len(self.evidence['measurements'])
            self.collect_zone_boundaries(year)
            w_sub = self.evidence['measurements'][n1:]
            runlog.sheet('phases', 'zone_bounds', {'windows': f'{len(w_sub)}/{len(w_sub)}', 'status': f'已采 {len(w_sub)} 窗口'}, status='ok')
            runlog.step('采集 8 个年时区边界计量', '完成', status='ok')
            runlog.step('采集公共假日与周休日优先级计量', f'年份 {year}')
            n2 = len(self.evidence['measurements'])
            self.collect_special_days(year)
            w_sub = self.evidence['measurements'][n2:]
            runlog.sheet('phases', 'special_days', {'windows': f'{len(w_sub)}/{len(w_sub)}', 'status': f'已采 {len(w_sub)} 窗口'}, status='ok')
            runlog.step('采集公共假日与周休日优先级计量', '完成', status='ok')
        except Exception as exc:
            self.evidence['interruption'] = dict(type=type(exc).__name__, message=str(exc))
            runlog.emit('result', data=self.evidence, channel='B')
            raise
        finally:
            self.needed('恢复原费率配置和表钟', services.restore_rate_config,
                        self.meter, state, request_timeout=self.timeout)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--measure-seconds', type=float, default=60, help='每个费率观测窗口实际等待秒数，默认60')
    parser.add_argument('--timeout', type=float, default=3, help='单次通信超时秒数')
    args = parser.parse_args(argv)
    if not (math.isfinite(args.measure_seconds) and 0 < args.measure_seconds <= 300
            and math.isfinite(args.timeout) and args.timeout > 0):
        parser.error('计量等待应为0～300秒（不含0），通信超时应为有限正数')
    logdir = Path(__file__).resolve().parent / 'log'
    logdir.mkdir(parents=True, exist_ok=True)
    with runlog.execute('3_2_rate_schedule_com', logdir=str(logdir), result_json=True) as log:
        evidence_path, csv_path = Path(log).with_suffix('.json'), Path(log).with_suffix('.csv')
        runlog.emit("text", '日志：', log, '原始证据：', evidence_path, '电量表：', csv_path, flush=True, channel='B')
        runlog.emit("text", '将写费率配置并拨钟，结束时恢复；8张日时段表×14个交界、8个年时区和特殊日，共294个观测窗口。', flush=True, channel='B')
        runlog.emit("text", '每个窗口等待', args.measure_seconds, '秒；仅观测等待约', round(294 * args.measure_seconds / 3600, 2),
              '小时，另需拨钟跨界及通信时间。零负载仍记录实际数据。', flush=True, channel='B')
        with csv_path.open('w', encoding='utf-8-sig', newline='') as file, Meter() as meter:
            writer = csv.writer(file)
            writer.writerow(CSV_COLUMNS)
            collector = Collector(meter, writer, file,
                                  measure_seconds=args.measure_seconds, timeout=args.timeout)
            try:
                entered = collector.needed('进入厂内模式', meter.enter_factory, timeout=args.timeout)
                if entered.get('decoded') is not True:
                    raise RuntimeError('未确认进入厂内模式，停止修改')
                collector.collect()
            finally:
                collector.record('退出厂内模式', meter.exit_factory, timeout=args.timeout)


if __name__ == '__main__':
    main()
