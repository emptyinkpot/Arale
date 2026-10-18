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
from common import events, runlog
from application.result import announce, recorded, make_operation
from application import energy, operations
from meterlib import ble, p698, transport
from meterlib.session import Session
from scripts.check_698_protocol import Serial, normal, response_frame, OAD, comparison_meter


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
        path = self.folder / 'events.jsonl'
        token = events.bind(path, stamp=runlog.stamp)
        self.assertIsNotNone(token)
        try:
            yield path
        finally:
            events.unbind(token)

    def records(self, path):
        return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]

    def test_frozen_time_names_never_overwrite(self):
        frozen = datetime(2026, 10, 16, 10, 0, 0)
        with patch.object(runlog.datetime, 'datetime') as clock:
            clock.now.return_value = frozen
            with runlog.run('same', self.folder) as first:
                print('first')
                events.emit('first')
            with runlog.run('same', self.folder) as second:
                print('second')
                events.emit('second')
        self.assertNotEqual(first, second)
        for path, word in ((first, 'first'), (second, 'second')):
            self.assertIn(word, Path(path).read_text(encoding='utf-8'))
            self.assertEqual(self.records(Path(path).with_suffix('.jsonl'))[0]['kind'], word)

    def test_existing_event_file_is_preserved(self):
        path = self.folder / 'existing.jsonl'
        path.write_text('original', encoding='utf-8')
        self.assertIsNone(events.bind(path))
        self.assertEqual(path.read_text(encoding='utf-8'), 'original')

    def test_concurrent_sequence_and_reserved_fields(self):
        with self.recording() as path:
            barrier = threading.Barrier(8)
            def produce():
                barrier.wait(timeout=5)
                for number in range(100):
                    events.emit('sample', number=number, seq=-1, t=-1,
                                monotonic=-1, thread='wrong', clock='wrong')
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
        with runlog.run('partial', self.folder) as path:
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
        with runlog.run('outer', self.folder) as outer:
            events.emit('before')
            with runlog.run('inner', self.folder) as inner:
                events.emit('inside')
            events.emit('after')
        self.assertEqual([r['kind'] for r in self.records(Path(outer).with_suffix('.jsonl'))], ['before', 'after'])
        self.assertEqual([r['kind'] for r in self.records(Path(inner).with_suffix('.jsonl'))], ['inside'])

    def test_flush_failure_never_reuses_sequence(self):
        with self.recording() as path:
            token = events._sess()
            original = token.fh
            calls = 0
            def flush():
                nonlocal calls
                calls += 1
                original.flush()
                if calls == 1:
                    raise OSError('offline flush failure')
            token.fh = SimpleNamespace(write=original.write, flush=flush, close=original.close)
            events.emit('first')
            events.emit('second')
            self.assertEqual(token.dropped, 1)
        self.assertEqual([r['seq'] for r in self.records(path)], [1, 2])

    def test_serialization_and_limit_failures_report_to_both_outputs(self):
        with patch.object(events, 'MAX_EVENTS', 1):
            with runlog.run('failure', self.folder) as path:
                events.emit('invalid', value=object())
                events.emit('stored')
                events.emit('overflow')
        text = Path(path).read_text(encoding='utf-8')
        self.assertIn('事件流丢了 2 条', text)
        self.assertIn('事件流丢了 2 条', self.error.getvalue())

    def test_event_close_failure_reported(self):
        with runlog.run('close', self.folder) as path:
            token = events._sess()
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
            self.assertEqual(events._sess().dropped, 0)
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
            with patch.object(events, 'bind', return_value=None), \
                 patch.object(events, 'why_not_bound', return_value='offline bind failure'):
                with runlog.run('unbound', self.folder) as log:
                    events.emit('outer-still-active')
            events.emit('outer-after')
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
                dict(name='error', error={'type': 'OSError', 'message': 'broken\nline'}),
                dict(name='long', response_choice='Data', raw='x' * 1000)]
        before = json.dumps(rows)
        for row in rows:
            announce(row)
        text = self.output.getvalue()
        self.assertEqual(len(text.splitlines()), 5)
        for word in ('null', 'DAR=0', 'DAR=20', 'OSError', '完整数据见文件'):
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
        row = dict(name='offline', response_choice='Data', response=(0, None),
                   request_apdu=b'\x01\x02', transaction={'raw': b'\x03'})
        evidence = dict(reads=[row], transport=[], clock_reads=[], errors=[])
        script['run_stage'](evidence, 'blocked', lambda: self.fail('must not execute'), blocked='offline')
        script['save_report'](evidence, self.folder / '7_1_offline')
        saved = json.loads((self.folder / '7_1_offline.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['reads'][0]['response'], [0, None])
        self.assertEqual(saved['reads'][0]['request_apdu'], '0102')
        self.assertIn('未执行：offline', self.output.getvalue())
        self.assertIn('7-1蓝牙采集记录', (self.folder / '7_1_offline.html').read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
