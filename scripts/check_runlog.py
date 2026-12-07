"""日志离线回归：文件防覆盖、并发、故障留痕及模拟收发，不连接硬件。"""
import contextlib
import io
import json
import runpy
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from common import runlog
from application.result import announce, recorded, make_operation
from application import energy, operations
from meterlib import ble, frame as frame_types, p698, transport
from meterlib.session import Session
from scripts.check_698_protocol import Serial, normal, response_frame, OAD, comparison_meter


def format_selftest():
    """现造反例证明字形**真的**按上面写的那样出 —— 不是"跑过了就算对"。"""
    ok = True

    def chk(label, got, want):
        good = (got == want)
        print("%-34s %s" % (label, "OK" if good else "FAIL\n    实得: %r\n    应为: %r" % (got, want)))
        return good

    f = bytes.fromhex("FEFEFEFE68111111111168" "1104343533371E16")
    ok &= chk("发帧整行",
              runlog.frame_line("发", f, proto=frame_types.PROTO_645, peer="管理芯", what="读表钟"),
              "[645] [发→管理芯] 读表钟 %dB  %s" % (len(f), f.hex(" ").upper()))
    ok &= chk("收帧箭头朝回",
              runlog.frame_line("收", f, proto=frame_types.PROTO_645, peer="管理芯", what="读表钟"),
              "[645] [收←管理芯] 读表钟 %dB  %s" % (len(f), f.hex(" ").upper()))
    ok &= chk("无应答",
              runlog.frame_line("收", b"", proto=frame_types.PROTO_698, peer="计量芯", what="读表钟"),
              "[698] [收←计量芯] 读表钟 (无应答)")
    ok &= chk("无对象时光方向",
              runlog.frame_line("发", f, proto=frame_types.PROTO_645),
              "[645] [发] %dB  %s" % (len(f), f.hex(" ").upper()))
    ok &= chk("三格全空(老调用点)",
              runlog.frame_line("发", f),
              "[发] %dB  %s" % (len(f), f.hex(" ").upper()))

    ok &= chk("判定行", runlog.result_line("读表钟", "值[1B]=01", True, proto=frame_types.PROTO_645),
              "[645] 读表钟 -> 值[1B]=01   [PASS]")
    ok &= chk("判定行无协议(留 ==)",
              runlog.result_line("读表钟", "无应答", None), "== 读表钟 -> 无应答   [TBD]")

    # 反例 1: 方向写错必须当场炸, 不许悄悄出一行看着正常的日志
    try:
        runlog.frame_line("发射", f)
        ok &= chk("方向写错被抓", "没炸", "ValueError")
    except ValueError:
        ok &= chk("方向写错被抓", "ValueError", "ValueError")

    # 反例 2: ok 传了"三态以外"的东西也必须炸(比如把 "FAIL" 这个字符串传进来)
    try:
        runlog.result_line("读表钟", "x", ok="FAIL")
        ok &= chk("ok 非三态被抓", "没炸", "ValueError")
    except ValueError:
        ok &= chk("ok 非三态被抓", "ValueError", "ValueError")

    # 反例 3: 协议词表必须**真的**被当回事 —— 谁绕过常量、自己写个没登记的协议串, 这里要看得出来
    ok &= chk("协议词表长度", len(frame_types.PROTOS), 3)
    ok &= chk("没登记的协议串不在词表里", "645协议" in frame_types.PROTOS, False)

    # ---- frame_types.Frame: 协议随帧走(2026-09-18 加) ----
    fr645 = frame_types.Frame(b"\x68\x11\x16", frame_types.PROTO_645)
    ok &= chk("帧自带协议", runlog.proto_of(fr645), frame_types.PROTO_645)
    ok &= chk("帧没标协议 ⇒ 空串(是『没标』不是『标错』)", runlog.proto_of(frame_types.Frame(b"\x68")), "")
    ok &= chk("手搓的裸 bytes / None ⇒ 空串", runlog.proto_of(b"\x68\x11") + "|" + runlog.proto_of(None), "|")
    ok &= chk("它**就是** bytes(发帧/长度/hex 全照旧)", isinstance(fr645, bytes) and len(fr645) == 3,
              True)
    # 反例 4: 自造第三种协议写法必须当场炸 —— 否则词表只是注释
    try:
        frame_types.Frame(b"\x68", "645协议")
        ok &= chk("自造协议写法被抓", "没炸", "ValueError")
    except ValueError:
        ok &= chk("自造协议写法被抓", "ValueError", "ValueError")

    # ---- 调试行: 一个维度, 来源在格内(2026-09-18 并) ----
    ok &= chk("调试行·gdb", runlog.debug_line(runlog.DEBUG_GDB, "← ^done"), "[调试] [gdb] ← ^done")
    ok &= chk("调试行·srv", runlog.debug_line(runlog.DEBUG_SRV, "Target halted (PC = 0x159FA)"),
              "[调试] [srv] Target halted (PC = 0x159FA)")
    ok &= chk("调试行·SWD", runlog.debug_line(runlog.DEBUG_SWD, "读 0x20009088 长4 → BB C3 33 33"),
              "[调试] [SWD] 读 0x20009088 长4 → BB C3 33 33")
    ok &= chk("调试行·探针", runlog.debug_line(runlog.DEBUG_PROBE, "选中 cmsis-dap 端 DC1C128D…"),
              "[调试] [探针] 选中 cmsis-dap 端 DC1C128D…")
    # 老搜法不作废: 文档里叫人在日志里搜 `[srv] ...Target halted`, 那个子串得原样还在
    ok &= chk("老的 [srv] 搜法仍能命中", "[srv] Target halted" in runlog.debug_line(runlog.DEBUG_SRV, "Target halted"),
              True)
    ok &= chk("来源词表长度", len(runlog.DEBUG_SOURCES), 4)
    # 反例 5: 自造一个来源必须当场炸 —— 否则"来源是格"只是句注释
    #   ⚠ 这里拿 `"jlink"` 当非法串: 它是**探针端**的名字(见 swdbg/probesel.py 的 BACKENDS),
    #     与来源词表是两回事 —— 端名写进来源格正是最容易犯的那一个错。
    try:
        runlog.debug_line("jlink", "x")
        ok &= chk("自造来源被抓", "没炸", "ValueError")
    except ValueError:
        ok &= chk("自造来源被抓", "ValueError", "ValueError")

    print("SELFTEST runlog formats:", "ALL PASS" if ok else "HAS FAILURE")
    return ok


class LogChecks(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.folder = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.output, self.error = io.StringIO(), io.StringIO()
        self.stack.enter_context(contextlib.redirect_stdout(self.output))
        self.stack.enter_context(contextlib.redirect_stderr(self.error))

    @contextlib.contextmanager
    def recording(self):
        path = self.folder / 'runlog.jsonl'
        token = runlog._bind_events(path, stamp=runlog.stamp)
        self.assertIsNotNone(token)
        try:
            yield path
        finally:
            runlog._unbind_events(token)

    def records(self, path):
        return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]

    def test_default_channels_route_text_and_keep_both_structured_formats(self):
        with runlog.execute('channels', logdir=self.folder) as log:
            runlog.emit('text', '详细数据A', channel='A')
            runlog.emit('text', '手动播报B', channel='B')
            live = self.records(Path(log).with_suffix('.jsonl'))
            self.assertEqual([r['channel'] for r in live], ['A', 'B'])
        text = Path(log).read_text(encoding='utf-8')
        self.assertIn('详细数据A', text)
        self.assertNotIn('手动播报B', text)
        self.assertNotIn('详细数据A', self.output.getvalue())
        self.assertEqual(self.output.getvalue().count('手动播报B'), 1)
        self.assertEqual(json.loads(Path(log).with_suffix('.log.json').read_text(encoding='utf-8')), live)
        self.assertEqual([r['message'] for r in live], ['详细数据A', '手动播报B'])

    def test_each_channel_can_select_both_file_console_or_neither(self):
        for channel in ('A', 'B'):
            for console, text_log in ((True, True), (True, False), (False, True), (False, False)):
                with self.subTest(channel=channel, console=console, text_log=text_log):
                    self.output.seek(0)
                    self.output.truncate()
                    routes = {c: dict(console=False, text_log=False) for c in ('A', 'B')}
                    routes[channel] = dict(console=console, text_log=text_log)
                    with runlog.execute('routes', logdir=self.folder, channels=routes) as log:
                        runlog.emit('text', '指定去向', channel=channel)
                    self.assertEqual('指定去向' in self.output.getvalue(), console)
                    self.assertEqual(Path(log).exists(), text_log)
                    if text_log:
                        self.assertEqual(Path(log).read_text(encoding='utf-8').count('指定去向'), 1)
                    self.assertEqual(self.records(Path(log).with_suffix('.jsonl'))[0]['channel'], channel)

    def test_structured_file_switches_are_independent_of_text_routes(self):
        for event_json, event_jsonl in ((True, True), (True, False), (False, True), (False, False)):
            with self.subTest(event_json=event_json, event_jsonl=event_jsonl):
                with runlog.execute('formats', logdir=self.folder,
                                    channels={c: dict(console=False, text_log=False) for c in ('A', 'B')},
                                    event_json=event_json, event_jsonl=event_jsonl) as log:
                    runlog.emit('text', 'A数据', channel='A')
                    runlog.emit('text', 'B数据', channel='B')
                path = Path(log)
                self.assertFalse(path.exists())
                self.assertEqual(path.with_suffix('.jsonl').exists(), event_jsonl)
                self.assertEqual(path.with_suffix('.log.json').exists(), event_json)
                if event_json:
                    self.assertEqual(len(json.loads(path.with_suffix('.log.json').read_text(encoding='utf-8'))), 2)
                if event_jsonl:
                    self.assertEqual(len(self.records(path.with_suffix('.jsonl'))), 2)

    def test_result_json_stays_separate_from_log_json(self):
        def collect(log):
            runlog.emit('text', '采集完成', channel='B')
            return {'value': 7}
        self.assertEqual(runlog.execute('results', collect, self.folder, result_json=True), {'value': 7})
        path = next(self.folder.glob('results_*.log'))
        self.assertEqual(json.loads(path.with_suffix('.json').read_text(encoding='utf-8')), {'value': 7})
        rows = json.loads(path.with_suffix('.log.json').read_text(encoding='utf-8'))
        self.assertEqual(rows, self.records(path.with_suffix('.jsonl')))
        self.assertEqual(rows[0]['channel'], 'B')

    def test_business_text_remains_when_structured_files_are_disabled(self):
        @recorded
        def business():
            return {'steps': []}
        with runlog.execute('business_text', logdir=self.folder,
                            event_json=False, event_jsonl=False) as log:
            business()
        self.assertIn('业务结果', Path(log).read_text(encoding='utf-8'))
        self.assertNotIn('业务结果', self.output.getvalue())
        self.assertFalse(Path(log).with_suffix('.jsonl').exists())
        self.assertFalse(Path(log).with_suffix('.log.json').exists())

    def test_raw_stdout_stderr_are_captured_once_as_channel_a(self):
        with runlog.execute('raw', logdir=self.folder) as log:
            print('第三方输出')
            print('第三方错误', file=sys.stderr)
            runlog.emit('text', '脚本进度', channel='B')
        rows = self.records(Path(log).with_suffix('.jsonl'))
        self.assertEqual([(r['channel'], r['message']) for r in rows],
                         [('A', '第三方输出'), ('A', '第三方错误'), ('B', '脚本进度')])
        self.assertEqual(self.error.getvalue(), '')
        self.assertNotIn('第三方', self.output.getvalue())
        text = Path(log).read_text(encoding='utf-8')
        self.assertEqual(text.count('第三方输出'), 1)
        self.assertEqual(text.count('第三方错误'), 1)

    def test_worker_channels_share_routes_and_keep_event_order(self):
        def worker(index):
            runlog.emit('text', f'详细_{index}', channel='A')
            runlog.emit('text', f'进度_{index}', channel='B')
        with runlog.execute('threads', logdir=self.folder,
                            channels={'B': dict(text_log=True)}) as log:
            workers = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
            for thread in workers:
                thread.start()
            for thread in workers:
                thread.join()
        rows = self.records(Path(log).with_suffix('.jsonl'))
        self.assertEqual(len(rows), 20)
        self.assertEqual([r['seq'] for r in rows], list(range(1, 21)))
        text_lines = Path(log).read_text(encoding='utf-8').splitlines()[1:-1]
        self.assertEqual([runlog.strip_ts(line)[1] for line in text_lines], [r['message'] for r in rows])
        self.assertEqual(len(self.output.getvalue().splitlines()), 10)
        self.assertNotIn('详细_', self.output.getvalue())

    def test_nested_runs_restore_routes_and_keep_each_runs_records(self):
        with runlog.execute('outer', logdir=self.folder) as outer:
            runlog.emit('text', '外层A', channel='A')
            with runlog.execute('inner', logdir=self.folder,
                                channels={'A': dict(console=True, text_log=False),
                                          'B': dict(console=False, text_log=True)}) as inner:
                runlog.emit('text', '内层A', channel='A')
                runlog.emit('text', '内层B', channel='B')
            runlog.emit('text', '外层B', channel='B')
        self.assertEqual([r['message'] for r in self.records(Path(outer).with_suffix('.jsonl'))], ['外层A', '外层B'])
        self.assertEqual([r['message'] for r in self.records(Path(inner).with_suffix('.jsonl'))], ['内层A', '内层B'])
        self.assertNotIn('内层', Path(outer).read_text(encoding='utf-8'))
        self.assertNotIn('内层A', Path(inner).read_text(encoding='utf-8'))
        self.assertIn('内层B', Path(inner).read_text(encoding='utf-8'))
        self.assertIn('内层A', self.output.getvalue())
        self.assertIn('外层B', self.output.getvalue())

    def test_exception_is_saved_as_channel_a_in_both_formats(self):
        with self.assertRaisesRegex(ValueError, '模拟错误'):
            with runlog.execute('exception', logdir=self.folder) as log:
                raise ValueError('模拟错误')
        rows = self.records(Path(log).with_suffix('.jsonl'))
        self.assertEqual(rows[0]['channel'], 'A')
        self.assertEqual(rows[0]['kind'], 'exception')
        self.assertIn('ValueError: 模拟错误', Path(log).read_text(encoding='utf-8'))
        self.assertEqual(json.loads(Path(log).with_suffix('.log.json').read_text(encoding='utf-8')), rows)

    def test_formats_and_protocol_frames(self):
        self.assertTrue(format_selftest())

    def test_fault_pairing_keeps_worker_context_and_full_exception(self):
        with runlog.execute('fault', logdir=self.folder, channels={c: dict(console=False, text_log=True) for c in ("A", "B")}) as log:
            with runlog.pairing('触发冻结') as outer:
                with runlog.pairing('收发帧') as inner:
                    worker = threading.Thread(target=lambda: runlog.emit('serial.tx', hex='6816', channel='A'))
                    worker.start()
                    worker.join()
                    try:
                        raise OSError('第一行\n第二行')
                    except OSError as exc:
                        brief = runlog.record('SERIAL-PORT', subsystem='serial', exc=exc)
                runlog.emit('after.inner', channel='A')
            runlog.emit('after.outer', channel='A')
        rows = self.records(Path(log).with_suffix('.jsonl'))
        fault = next(row for row in rows if row['kind'] == 'fault')
        wire = next(row for row in rows if row['kind'] == 'serial.tx')
        self.assertEqual((wire['pair'], fault['pair']), (inner.no, inner.no))
        self.assertEqual(fault['text'], 'OSError: 第一行\n第二行')
        self.assertTrue(fault['where'].startswith('check_runlog.py:'))
        self.assertTrue(fault['raised_at'].startswith('check_runlog.py:'))
        self.assertEqual(brief, '[SERIAL-PORT] OSError: 第一行')
        self.assertEqual(next(row for row in rows if row['kind'] == 'after.inner')['pair'], outer.no)
        self.assertNotIn('pair', next(row for row in rows if row['kind'] == 'after.outer'))
        begins = [row for row in rows if row['kind'] == 'pair.begin']
        self.assertEqual([row['parent'] for row in begins], [None, outer.no])
        faults, bad = runlog.read_faults(logdir=self.folder)
        self.assertEqual((len(faults), bad), (1, []))
        self.assertEqual(faults[0]['text'], fault['text'])
        ledger, count, bad = runlog.ledger(logdir=self.folder)
        self.assertEqual((count, bad), (1, []))
        self.assertIn('SERIAL-PORT', Path(ledger).read_text(encoding='utf-8'))

    def test_unified_cli_reads_run_and_faults(self):
        with runlog.execute('cli', logdir=self.folder, channels={c: dict(console=False, text_log=True) for c in ("A", "B")}) as log:
            runlog.emit('text', '采集完成', channel='A')
        self.assertEqual(runlog._main([str(log)]), 0)
        self.assertEqual(runlog._main(['--codes']), 0)
        with patch.object(runlog, 'default_logdir', return_value=str(self.folder)):
            self.assertEqual(runlog._main(['--show', Path(log).stem]), 0)
            self.assertEqual(runlog._main(['--ledger']), 0)
        self.assertIn('运行日志盘点', self.output.getvalue())
        self.assertIn('SERIAL-PORT', self.output.getvalue())
        self.assertTrue((self.folder / '故障台账.log').is_file())

    def test_unified_emitter_displays_without_event_file(self):
        runlog.emit('text', '电量', 1, sep='=', end=';', channel='A')
        runlog.emit('operation', name='读表钟', frame=None, detail='无应答', ok=None, channel='A')
        runlog.emit('serial.tx', hex='6816', display=dict(
            kind='frame', direction='发', frame=b'\x68\x16',
            protocol='698', peer='管理芯', what='读表钟'), channel='A')
        runlog.emit('sample', display=dict(kind='observation', name='当前值', detail='Data=1'), channel='A')
        runlog.emit('debug', source='gdb', message='已连接', channel='A')
        self.assertEqual(self.output.getvalue().splitlines(), [
            '电量=1;== 读表钟 -> 无应答   [TBD]',
            '[698] [发→管理芯] 读表钟 2B  68 16',
            '当前值：Data=1',
            '   [调试] [gdb] 已连接'])

    def test_quiet_operation_keeps_serializable_event(self):
        frame = frame_types.Frame(b'\x68\x16', frame_types.PROTO_645)
        with self.recording() as path:
            runlog.emit('operation', name='读表钟', frame=frame, detail='值=1', quiet=True, channel='A')
        row = self.records(path)[0]
        self.assertEqual((row['kind'], row['name'], row['protocol']),
                         ('operation', '读表钟', '645'))
        self.assertNotIn('frame', row)
        self.assertNotIn('quiet', row)
        self.assertEqual(self.output.getvalue(), '')

    def test_debug_stderr_multiline_keeps_original_message(self):
        with self.recording() as path:
            runlog.emit('debug', source='gdb', message='原因: 第一行\n第二行',
                        indent_lines=True, stream='stderr', channel='A')
        row = self.records(path)[0]
        self.assertEqual(row['message'], '原因: 第一行\n第二行')
        self.assertNotIn('stream', row)
        self.assertNotIn('indent_lines', row)
        self.assertEqual(self.output.getvalue(), '')
        self.assertEqual(self.error.getvalue(),
                         '   [调试] [gdb] 原因: 第一行\n   [调试] [gdb]    第二行\n')

    def test_emitter_console_and_file_outputs_are_written_once(self):
        with runlog.execute('unified', logdir=self.folder, channels={c: dict(console=False, text_log=True) for c in ("A", "B")}) as log:
            runlog.emit('text', '只进文件的文字', channel='A')
            runlog.emit('debug', source='SWD', message='调试记录', channel='A')
            runlog.emit('operation', name='读参数', frame=None, detail='值=1', channel='A')
            runlog.emit('text', '错误说明', stream='stderr', channel='A')
        text = Path(log).read_text(encoding='utf-8')
        for message in ('只进文件的文字', '调试记录', '读参数', '错误说明'):
            self.assertEqual(text.count(message), 1)
        self.assertEqual(self.output.getvalue(), '')
        self.assertEqual(self.error.getvalue(), '')
        self.assertEqual([row['kind'] for row in self.records(Path(log).with_suffix('.jsonl'))],
                         ['text', 'debug', 'operation', 'text'])

    def test_text_emitter_keeps_explicit_output_stream(self):
        stream = io.StringIO()
        runlog.emit('text', '槽位', 2, stream=stream, sep=':', end='', channel='A')
        self.assertEqual(stream.getvalue(), '槽位:2')
        self.assertEqual(self.output.getvalue(), '')

    def test_frozen_time_names_never_overwrite(self):
        frozen = datetime(2026, 10, 16, 10, 0, 0)
        with patch.object(runlog.datetime, 'datetime') as clock:
            clock.now.return_value = frozen
            with runlog.execute('same', logdir=self.folder) as first:
                print('first')
                runlog.emit('first', channel='A')
            with runlog.execute('same', logdir=self.folder) as second:
                print('second')
                runlog.emit('second', channel='A')
        self.assertNotEqual(first, second)
        for path, word in ((first, 'first'), (second, 'second')):
            self.assertIn(word, Path(path).read_text(encoding='utf-8'))
            self.assertEqual(self.records(Path(path).with_suffix('.jsonl'))[-1]['kind'], word)

    def test_output_controls_and_result_path(self):
        result = self.folder / 'chosen-result.json'
        report = {'sample': '采集数据'}
        with runlog.execute('controlled', logdir=self.folder, channels={c: dict(console=False, text_log=False) for c in ("A", "B")},
                        event_json=False, event_jsonl=False, result_json=True, result_path=result):
            print('hidden')
            runlog.emit('result', data=report, channel='B')
        self.assertEqual(json.loads(result.read_text(encoding='utf-8')), report)
        self.assertEqual(list(self.folder.iterdir()), [result])

    def test_report_emitter_uses_requested_encoding(self):
        path = self.folder / 'report.html'
        target = runlog.emit('report', text='<meta charset="utf-8">采集', path=path,
                             encoding='utf-16', channel='B')
        self.assertEqual(target, str(path))
        self.assertEqual(path.read_text(encoding='utf-16'), '<meta charset="utf-8">采集')

    def test_result_snapshots_are_immediate_and_survive_callback_failure(self):
        path = self.folder / 'snapshots.json'
        report = {'stage': 1, 'raw': b'\x01\x02'}

        def collect(context):
            self.assertEqual(runlog.emit('result', data=report, channel='B'), str(path))
            self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['stage'], 1)
            report['stage'] = 2
            runlog.emit('result', data=report, channel='B')
            self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['stage'], 2)
            raise RuntimeError('采集中断')

        with self.assertRaisesRegex(RuntimeError, '采集中断'):
            runlog.execute('snapshots', collect, self.folder, result_json=True, result_path=path)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8')),
                         {'stage': 2, 'raw': {'hex': '0102'}})
        log = next(self.folder.glob('snapshots_*.log'))
        events = self.records(log.with_suffix('.jsonl'))
        self.assertEqual([r['kind'] for r in events], ['result', 'result', 'exception'])
        self.assertTrue(all(r['path'] == str(path) and r['channel'] == 'B' for r in events[:2]))
        self.assertEqual(json.loads(log.with_suffix('.log.json').read_text(encoding='utf-8')), events)

    def test_report_uses_execute_path_and_records_destination(self):
        path = self.folder / 'configured.html'
        with runlog.execute('report', logdir=self.folder, report_path=path) as log:
            target = runlog.emit('report', text='<h1>采集</h1>', channel='B')
            self.assertEqual(path.read_text(encoding='utf-8'), '<h1>采集</h1>')
        self.assertEqual(target, str(path))
        rows = self.records(Path(log).with_suffix('.jsonl'))
        self.assertEqual([(r['kind'], r['path'], r['channel']) for r in rows],
                         [('report', str(path), 'B')])
        self.assertEqual(self.output.getvalue(), '')

    def test_execute_runs_callback_and_saves_returned_result(self):
        result_path = self.folder / 'execute-result.json'
        report = {'sample': '主流程结果'}
        called = []

        def main(context):
            called.append(context)
            print('execute callback')
            return report

        result = runlog.execute(
            'execute', main, self.folder, channels={c: dict(console=False, text_log=True) for c in ("A", "B")},
            event_json=False, event_jsonl=False, result_json=True, result_path=result_path)

        self.assertEqual(result, report)
        self.assertEqual(len(called), 1)
        self.assertEqual(json.loads(result_path.read_text(encoding='utf-8')), report)
        log_path = next(self.folder.glob('execute_*.log'))
        self.assertIn('execute callback', log_path.read_text(encoding='utf-8'))
        self.assertNotIn('execute callback', self.output.getvalue())

    def test_execute_context_uses_same_output_controls(self):
        result_path = self.folder / 'execute-context.json'
        report = {'sample': '上下文结果'}
        with runlog.execute(
                'execute-context', logdir=self.folder, channels={c: dict(console=False, text_log=True) for c in ("A", "B")},
                event_json=False, event_jsonl=False, result_json=True, result_path=result_path):
            print('context output')
            runlog.emit('result', data=report, channel='B')
        self.assertEqual(json.loads(result_path.read_text(encoding='utf-8')), report)
        log_path = next(self.folder.glob('execute-context_*.log'))
        self.assertIn('context output', log_path.read_text(encoding='utf-8'))
        self.assertNotIn('context output', self.output.getvalue())

    def test_existing_event_file_is_preserved(self):
        path = self.folder / 'existing.jsonl'
        path.write_text('original', encoding='utf-8')
        self.assertIsNone(runlog._bind_events(path))
        self.assertEqual(path.read_text(encoding='utf-8'), 'original')

    def test_concurrent_sequence_and_reserved_fields(self):
        with self.recording() as path:
            barrier = threading.Barrier(8)
            def produce():
                barrier.wait(timeout=5)
                for number in range(100):
                    runlog.emit('sample', number=number, seq=-1, t=-1,
                                monotonic=-1, thread='wrong', clock='wrong', channel='A')
            threads = [threading.Thread(target=produce) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
                self.assertFalse(thread.is_alive())
        records = self.records(path)
        self.assertEqual([row['seq'] for row in records], list(range(1, 801)))
        self.assertTrue(all(row['monotonic'] > 0 and row['thread'] != 'wrong'
                            and row['clock'] != 'wrong' for row in records))

    def test_stdout_stderr_partial_lines_do_not_interleave(self):
        file, out, err = io.StringIO(), io.StringIO(), io.StringIO()
        writer = runlog._LineWriter(file)
        stdout, stderr = runlog._Tee(out, file, writer), runlog._Tee(err, file, writer)
        partial, complete = threading.Event(), threading.Event()
        def first():
            stdout.write('A-start')
            partial.set()
            if complete.wait(timeout=5):
                stdout.write('-end\n')
        def second():
            if partial.wait(timeout=5):
                stderr.write('B-line\n')
            complete.set()
        threads = [threading.Thread(target=first), threading.Thread(target=second)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=8)
            self.assertFalse(thread.is_alive())
        self.assertEqual([runlog.strip_ts(line)[1] for line in file.getvalue().splitlines()],
                         ['B-line', 'A-start-end'])
        self.assertEqual(out.getvalue(), 'A-start-end\n')
        self.assertEqual(err.getvalue(), 'B-line\n')

    def test_flush_and_exit_preserve_unterminated_lines(self):
        with runlog.execute('partial', logdir=self.folder) as path:
            self.assertEqual(sys.stdout.write('partial'), 7)
            sys.stdout.flush()
            sys.stderr.write('error-tail')
        text = Path(path).read_text(encoding='utf-8')
        self.assertIn('partial\n', text)
        self.assertIn('error-tail\n==== END', text)

    def test_stdout_stderr_remain_separate_when_console_is_shared(self):
        file, console = io.StringIO(), io.StringIO()
        writer = runlog._LineWriter(file)
        stdout = runlog._Tee(console, file, writer)
        stderr = runlog._Tee(console, file, writer)
        stdout.write('stdout-half')
        stderr.write('stderr-line\n')
        stderr.flush()
        self.assertEqual(console.getvalue(), 'stderr-line\n')
        stdout.write('-end\n')
        self.assertEqual(console.getvalue(), 'stderr-line\nstdout-half-end\n')

    def test_nested_run_restores_outer_event_sink(self):
        with runlog.execute('outer', logdir=self.folder) as outer:
            runlog.emit('before', channel='A')
            with runlog.execute('inner', logdir=self.folder) as inner:
                runlog.emit('inside', channel='A')
            runlog.emit('after', channel='A')
        self.assertEqual([r['kind'] for r in self.records(Path(outer).with_suffix('.jsonl'))], ['before', 'after'])
        self.assertEqual([r['kind'] for r in self.records(Path(inner).with_suffix('.jsonl'))], ['inside'])

    def test_flush_failure_never_reuses_sequence(self):
        with self.recording() as path:
            token = runlog._event_session()
            original = token.fh
            calls = 0
            def flush():
                nonlocal calls
                calls += 1
                original.flush()
                if calls == 1:
                    raise OSError('offline flush failure')
            token.fh = SimpleNamespace(write=original.write, flush=flush, close=original.close)
            runlog.emit('first', channel='A')
            runlog.emit('second', channel='A')
            self.assertEqual(token.dropped, 1)
        self.assertEqual([r['seq'] for r in self.records(path)], [1, 2])

    def test_serialization_and_limit_failures_report_to_both_outputs(self):
        with patch.object(runlog, 'MAX_EVENTS', 1):
            with runlog.execute('failure', logdir=self.folder) as path:
                runlog.emit('invalid', value=object(), channel='A')
                runlog.emit('stored', channel='A')
                runlog.emit('overflow', channel='A')
        text = Path(path).read_text(encoding='utf-8')
        self.assertIn('事件流丢了 2 条', text)
        self.assertIn('事件流丢了 2 条', self.error.getvalue())

    def test_event_close_failure_reported(self):
        with runlog.execute('close', logdir=self.folder) as path:
            token = runlog._event_session()
            original = token.fh
            def close():
                original.close()
                raise OSError('offline close failure')
            token.fh = SimpleNamespace(write=original.write, flush=original.flush, close=close)
        self.assertIn('关闭失败', Path(path).read_text(encoding='utf-8'))
        self.assertIn('关闭失败', self.error.getvalue())

    def meter(self, respond):
        serial = Serial(respond)
        serial.port = 'OFFLINE485'
        serial.transport_kind = 'serial'
        return Session.attach(serial)

    def test_session_correlates_short_writes_and_chunked_response(self):
        def respond(serial, frame):
            request = p698.decode_request(frame['apdu'])
            return [response_frame(normal(piid=request['piid']))]
        meter = self.meter(respond)
        with self.recording() as path:
            response = meter.exchange(p698.encode_request('read', 0, OAD), timeout=0.5, quiet=True)
        records = self.records(path)
        trace = response['transaction']
        self.assertTrue(all(row['transaction_id'] == trace['transaction_id'] for row in records))
        kinds = [row['kind'] for row in records]
        self.assertLess(kinds.index('serial.tx.attempt'), kinds.index('serial.tx'))
        self.assertEqual(kinds[-1], 'transaction.complete')
        self.assertGreater(kinds.count('serial.rx'), 1)
        tx = next(row for row in records if row['kind'] == 'serial.tx')
        self.assertEqual((tx['transport'], tx['port'], tx['service'], tx['objects']),
                         ('serial', 'OFFLINE485', 5, [OAD]))
        self.assertEqual(trace['tx_attempts'][0]['written'], tx['n'])
        self.assertEqual(self.output.getvalue(), '')

    def test_session_write_failure_preserves_known_written_count(self):
        meter = self.meter(lambda *args: [])
        writes = iter([3, OSError('offline write failure')])
        def write(data):
            result = next(writes)
            if isinstance(result, Exception):
                raise result
            return result
        meter.ser.write = write
        with self.recording() as path:
            with self.assertRaises(OSError) as caught:
                meter.exchange(p698.encode_request('read', 0, OAD), timeout=0.5, quiet=True)
        records = self.records(path)
        self.assertNotIn('serial.tx', [r['kind'] for r in records])
        error = next(r for r in records if r['kind'] == 'serial.tx.error')
        self.assertEqual(error['written'], 3)
        self.assertEqual(caught.exception.transaction['tx_attempts'][0]['written'], 3)
        self.assertEqual(records[-1]['kind'], 'transaction.error')

    def test_session_timeout_visible_while_quiet(self):
        meter = self.meter(lambda *args: [])
        with self.recording() as path:
            with self.assertRaises(p698.CommunicationError):
                meter.exchange(p698.encode_request('read', 0, OAD), timeout=0.015, quiet=True)
        records = self.records(path)
        self.assertIn('serial.rx.timeout', [r['kind'] for r in records])
        self.assertEqual(records[-1]['received_bytes'], 0)
        self.assertEqual(self.output.getvalue(), '')

    def test_receive_error_preserves_partial_input(self):
        meter = self.meter(lambda *args: [])
        chunks = iter([b'\x68\x20', OSError('offline read failure')])
        def read(size):
            chunk = next(chunks)
            if isinstance(chunk, Exception):
                raise chunk
            return chunk
        meter.ser.read = read
        with self.recording() as path:
            with self.assertRaises(OSError):
                meter.exchange(p698.encode_request('read', 0, OAD), timeout=0.5, quiet=True)
        records = self.records(path)
        error = next(r for r in records if r['kind'] == 'serial.rx.error')
        self.assertEqual(error['partial_hex'], '6820')
        self.assertEqual(records[-1]['received_bytes'], 2)

    def test_corrupt_frame_timeout_keeps_serializable_validation_errors(self):
        damaged = bytearray(response_frame(normal()))
        damaged[-3] ^= 1
        meter = self.meter(lambda *args: [bytes(damaged)])
        with self.recording() as path:
            with self.assertRaises(p698.ProtocolError):
                meter.exchange(p698.encode_request('read', 0, OAD), timeout=0.03, quiet=True)
            self.assertEqual(runlog._event_session().dropped, 0)
        records = self.records(path)
        timeout = next(row for row in records if row['kind'] == 'serial.rx.timeout')
        self.assertTrue(timeout['validation_errors'])
        self.assertEqual(timeout['validation_errors'][0]['type'], 'ProtocolError')
        self.assertTrue(timeout['validation_errors'][0]['message'])
        self.assertEqual(records[-1]['kind'], 'transaction.error')

    def test_generic_exchange_timeout_has_context(self):
        serial = SimpleNamespace(port='OFFLINE', write=lambda data: len(data),
                                 flush=lambda: None, read=lambda size: b'')
        with self.recording() as path:
            self.assertEqual(transport.exchange_bytes(serial, b'abc', wait=0.01, quiet=True), b'')
        records = self.records(path)
        self.assertEqual(records[-1]['kind'], 'serial.rx.timeout')
        self.assertTrue(records[0]['transaction_id'])
        self.assertTrue(all(r['transaction_id'] == records[0]['transaction_id'] for r in records))

    def test_generic_exchange_write_failure_is_recorded_before_any_success(self):
        def write(data):
            raise OSError('offline write failure')
        serial = SimpleNamespace(port='OFFLINE', write=write, flush=lambda: None)
        with self.recording() as path:
            with self.assertRaises(OSError):
                transport.exchange_bytes(serial, b'abc', wait=0.1, quiet=True)
        records = self.records(path)
        self.assertEqual([r['kind'] for r in records], ['serial.tx.attempt', 'serial.tx.error'])
        self.assertEqual(records[-1]['written'], 0)

    def test_bind_failure_reports_without_unbinding_outer(self):
        with self.recording() as path:
            with patch.object(runlog, '_bind_events', return_value=None), \
                 patch.object(runlog, '_why_events_unbound', return_value='offline bind failure'):
                with runlog.execute('unbound', logdir=self.folder) as log:
                    runlog.emit('outer-still-active', channel='A')
            runlog.emit('outer-after', channel='A')
        self.assertEqual([r['kind'] for r in self.records(path)], ['outer-still-active', 'outer-after'])
        self.assertIn('offline bind failure', Path(log).read_text(encoding='utf-8'))
        self.assertIn('offline bind failure', self.error.getvalue())

    def test_ble_records_live_with_reserved_source_fields_and_bytes(self):
        link = ble.BleLink.__new__(ble.BleLink)
        link._lock, link._records = threading.RLock(), []
        link._generation, link._stage, link._connect_started = 2, 'offline', time.monotonic()
        link.port = 'OFFLINE-BLE'
        link._meter_session = SimpleNamespace(_transaction_trace={'transaction_id': 'offline-tx'})
        with self.recording() as path:
            link._record('pairing_requested', kind=3, payload=b'\x01\x02')
            records = self.records(path)  # 退出绑定前即可读到。
        self.assertEqual(records[0]['kind'], 'ble.pairing_requested')
        self.assertEqual(records[0]['observation']['kind'], 3)
        self.assertEqual(records[0]['observation']['payload'], {'hex': '0102'})
        self.assertEqual(records[0]['active_transaction_id'], 'offline-tx')
        self.assertEqual(link._records[0]['payload'], b'\x01\x02')

    def test_console_reports_null_dar_errors_without_verdict(self):
        rows = [dict(name='null', response_choice='Data', raw=(0, None)),
                dict(name='dar0', response_choice='DAR', dar=0),
                dict(name='dar20', response_choice='DAR', dar=20),
                dict(name='native', response_choice='ErrorResponse', dar=None,
                     error=dict(type='ErrorResponse', code=1, message='APDU无法解析')),
                dict(name='error', error={'type': 'OSError', 'message': 'broken\nline'}),
                dict(name='long', response_choice='Data', raw='x' * 1000)]
        before = json.dumps(rows)
        for row in rows:
            announce(row)
        text = self.output.getvalue()
        self.assertEqual(len(text.splitlines()), 6)
        for word in ('null', 'DAR=0', 'DAR=20', 'ErrorResponse error=1(APDU无法解析)', 'OSError', '完整数据见文件'):
            self.assertIn(word, text)
        self.assertFalse('PASS' in text or 'FAIL' in text)
        self.assertEqual(json.dumps(rows), before)

    def test_direct_business_call_logs_once_and_links_raw_frames(self):
        with self.recording() as path:
            result = energy.read_energy_comparison(comparison_meter(), ['0010'], quiet=True)
        records = self.records(path)
        business = [row for row in records if row['kind'] == 'application.result']
        self.assertEqual(len(business), 1)
        self.assertEqual(business[0]['name'], 'application.energy.read_energy_comparison')
        self.assertEqual(business[0]['result']['data'][0]['energy_6_composed'], '1.234575')
        for step in result['steps']:
            tid = step['transaction']['transaction_id']
            saved = next(row for row in business[0]['result']['steps'] if row['transaction_id'] == tid)
            self.assertNotIn('tx_frames', saved)
            wire = [row for row in records if row.get('transaction_id') == tid]
            self.assertTrue(any(row['kind'] == 'serial.tx' and row.get('hex') for row in wire))
            self.assertTrue(any(row['kind'] == 'serial.rx.frame' and row.get('hex') for row in wire))
        self.assertNotIn('业务结果', self.output.getvalue())

    def test_refusal_and_exception_keep_actual_error_and_reset_logging_depth(self):
        with self.recording() as path:
            meter = comparison_meter({'00100401': p698.ReadError('拒绝', 20)})
            result = operations.operation(meter, 'read', OAD, quiet=True)
            with self.assertRaises(ValueError):
                energy.read_energy_comparison(meter, ['0010'], slots=(), quiet=True)
            operations.operation(meter, 'read', OAD, quiet=True)
        business = [row for row in self.records(path) if row['kind'].startswith('application.')]
        self.assertEqual([row['kind'] for row in business],
                         ['application.result', 'application.error', 'application.result'])
        self.assertEqual(result['dar'], 20)
        self.assertEqual(business[0]['result']['dar'], 20)
        self.assertEqual(business[1]['error']['error'], 'ValueError')

    def test_native_error_response_keeps_code_and_wire_evidence(self):
        def respond(_, frame):
            request = p698.decode_request(frame['apdu'])
            return [response_frame(dict(service_code=p698.C_ErrorResponse, piid=request['piid'], error=1))]
        meter = Session()
        meter.ser = Serial(respond)
        with self.recording() as path:
            result = operations.operation(meter, 'read', OAD, quiet=True)
        records = self.records(path)
        saved = next(row['result'] for row in records if row['kind'] == 'application.result')
        self.assertEqual(saved['response_choice'], 'ErrorResponse')
        self.assertEqual(saved['error']['code'], 1)
        self.assertIsNone(saved['dar'])
        self.assertNotIn('dar', result['response'])
        wire = [row for row in records if row.get('transaction_id') == saved['transaction_id']]
        received = next(row for row in wire if row['kind'] == 'serial.rx.frame')
        response = p698.decode_response(p698.decode_frame(bytes.fromhex(received['hex']))['apdu'])
        self.assertEqual(response['error'], 1)
        self.assertNotIn('dar', response)

    def test_unlinked_operation_keeps_frames_in_business_log(self):
        @recorded
        def unlinked_operation():
            result = make_operation('enter_factory', 'AAAAAAAAAAAA', chip='管理芯',
                                    requested_at='offline', request_apdu=b'\x0F\x55\xFF')
            result['tx_frames'] = [b'\x68\x01']
            result['rx_frames'] = [b'\x68\x02']
            return result
        with self.recording() as path:
            unlinked_operation()
        saved = self.records(path)[0]['result']
        self.assertEqual(saved['tx_frames'], [{'hex': '6801'}])
        self.assertEqual(saved['rx_frames'], [{'hex': '6802'}])

    def test_7_1_console_and_saved_evidence_keep_actual_data(self):
        script = runpy.run_path(str(ROOT / 'project/tests_com/_test_7_1_bluetooth.py'))
        row = dict(address='40000200', requested_at='2026-10-22T10:00:00',
                   response_choice='Data', raw=(0, None), dar=None, elapsed=0.1,
                   request_apdu=b'\x01\x02', transaction={'raw': b'\x03'})
        evidence = dict(communication=dict(data=dict(first_connection=dict(
            data=dict(reads=[dict(round=1, operation=row)])))))
        with runlog.execute('7_1_offline', logdir=self.folder, channels={c: dict(console=False, text_log=False) for c in ("A", "B")},
                        event_json=False, event_jsonl=False, result_json=True,
                        result_path=self.folder / '7_1_offline.json'):
            script['save_report'](evidence, self.folder / '7_1_offline')
        saved = json.loads((self.folder / '7_1_offline.json').read_text(encoding='utf-8'))
        actual = saved['communication']['data']['first_connection']['data']['reads'][0]['operation']
        self.assertEqual(actual['raw'], [0, None])
        self.assertEqual(actual['request_apdu'], '0102')
        self.assertIn('7-1蓝牙采集记录', (self.folder / '7_1_offline.html').read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
