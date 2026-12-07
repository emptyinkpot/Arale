"""应用层迁移离线检查：检查依赖、导入和统一调试接口，不连接设备。"""
import ast
import contextlib
import importlib
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
sys.dont_write_bytecode = True

import project
from application.debug import gdb, swd
from application.services_debug.compose import collect_with_debug
from application.services import parameters
from application import freezes
from common import judge, runlog
from meterlib import p645


def source_files():
    for folder in ('application', 'project/tests', 'project/tests_com'):
        yield from sorted((ROOT / folder).glob('**/*.py'))


class ApplicationLayoutChecks(unittest.TestCase):
    def test_aa80_watch_lives_in_application_and_reuses_protocol(self):
        from application.services_debug import watch
        self.assertEqual(watch.__name__, 'application.services_debug.watch')
        self.assertFalse((ROOT / 'src/meterlib/watch.py').exists())
        self.assertIs(watch.read_aa80_645, p645.read_aa80_645)
        self.assertIs(watch.decode_645_reply, p645.decode_645_reply)
        self.assertIs(watch.abs_to_aa80, p645.abs_to_aa80)

    def test_aa80_watch_snapshot_and_diff_preserve_raw_bytes(self):
        from application.services_debug import watch
        bank = watch.WatchBank('offline')
        point = bank.add('counter', region=1, offset=0x20, length=2)
        payload = b'\x01\x02'
        reply = p645.frame_645(0x91, b'\x00' * 4 + payload)
        channel = object()
        with patch.object(watch, 'exchange_bytes', return_value=reply) as exchange:
            shot = bank.snapshot(channel)
        self.assertEqual(shot, {'counter': payload})
        self.assertIs(exchange.call_args.args[0], channel)
        self.assertEqual(exchange.call_args.args[1],
                         p645.read_aa80_645(point.region, point.offset, point.length))
        self.assertEqual(bank.diff(shot, {'counter': b'\x01\x03'}),
                         {'counter': (True, [(1, 2, 3)])})

    def test_aa80_watch_vars_keeps_symbol_resolution_in_business(self):
        from application.services_debug import watch
        channel = object()
        address = watch.RAM_BASE + 0x20
        with patch.object(watch, '_pvar_addr', return_value=(address, 2)), patch.object(
                watch, 'aa80_ram_snapshots', return_value={'counter': b'\x01\x02'}) as snapshots:
            values = watch.watch_vars(channel, ['counter'], tag='offline', wait=0.2)
        self.assertEqual(values, {'counter': b'\x01\x02'})
        snapshots.assert_called_once_with(channel, [('counter', address, 2)],
                                          tag='watch_counter', wait=0.2)

    def test_all_freeze_data_batches_lock_record_and_preserve_failures(self):
        from application.services import freezes as service
        from meterlib import p698 as protocol
        keys = [f'{i:04X}0200' for i in range(18)]
        config = dict(decoded=[(15, key, 35040) for key in keys])
        calls = []
        def read(meter, subclass, batch, **kwargs):
            calls.append(kwargs)
            return dict(decoded=[dict(seq=7, stamp='2026-10-19 12:00:00',
                                      values={key: (6, 123) for key in batch})])
        with patch.object(service.freezes, 'read_config', return_value=config), patch.object(
                service.freezes, 'read_record', side_effect=read):
            result = service.read_freeze_all_data(object(), protocol.FREEZE_SUBCLASS_MINUTE,
                                                   decode_values=False)
        self.assertFalse(result['stopped'])
        self.assertEqual(len(result['data']['records'][0]['values']), 18)
        self.assertEqual(len(calls), 3)
        self.assertIsNone(calls[0]['stamp'])
        self.assertIsNone(calls[1]['stamp'])
        self.assertEqual(calls[1]['sequence'], 7)
        def changed(meter, subclass, batch, **kwargs):
            row = read(meter, subclass, batch, **kwargs)
            if kwargs['sequence'] is not None:
                row['decoded'][0]['seq'] = 8
            return row
        with patch.object(service.freezes, 'read_config', return_value=config), patch.object(
                service.freezes, 'read_record', side_effect=changed):
            result = service.read_freeze_all_data(object(), protocol.FREEZE_SUBCLASS_MINUTE,
                                                   decode_values=False)
        self.assertTrue(result['stopped'])
        self.assertEqual(len(result['data']['records'][0]['values']), 6)
        self.assertEqual(len(result['steps']), 4)

    def test_all_freeze_data_empty_failure_and_minute_channels(self):
        from application.services import freezes as service
        from meterlib import p698 as protocol
        for config, stopped in [(dict(decoded=[]), False),
                                (dict(decoded=None, error={'message': 'timeout'}), True)]:
            with patch.object(service.freezes, 'read_config', return_value=config), patch.object(
                    service.freezes, 'read_record') as read:
                result = service.read_freeze_all_data(object(), protocol.FREEZE_SUBCLASS_HOUR)
            self.assertEqual(result['stopped'], stopped)
            read.assert_not_called()
        config = dict(decoded=[(15, '00100200', 35040), (60, '00202200', 100)])
        with patch.object(service.freezes, 'read_config', return_value=config), patch.object(
                service.freezes, 'read_record', return_value=dict(decoded=[])) as read:
            result = service.read_freeze_all_data(object(), protocol.FREEZE_SUBCLASS_MINUTE,
                                                   decode_values=False)
        self.assertFalse(result['stopped'])
        self.assertEqual([row['channel'] for row in result['data']['records']], [0, 1])
        self.assertTrue(all(row['empty'] for row in result['data']['records']))
        self.assertEqual(read.call_count, 2)

    def test_all_freeze_data_same_timestamp_keeps_sequence_and_reuses_metadata(self):
        from application.services import freezes as service
        from application import operations as op
        from meterlib import p698 as protocol
        from decimal import Decimal
        keys = [f'{i:03X}00401' for i in range(1, 8)]
        config = dict(decoded=[(0, key, 12) for key in keys])
        metadata = {key[:4] + '0500': (89, (-4, 33)) for key in keys}
        events = []
        def read(meter, subclass, batch, **kwargs):
            events.append(('record', kwargs))
            # 同一时标下有149、150两条记录；按时标会取到150。
            seq = kwargs['sequence']
            if seq is None:
                seq = 150 if kwargs['stamp'] else 149
            return dict(decoded=[dict(seq=seq, stamp='2030-02-01 00:00:00',
                                      values={key: (21, seq * 10000) for key in batch})])
        def meta(*args, **kwargs):
            events.append(('metadata', None))
            return op.collection(metadata)
        with patch.object(service.freezes, 'read_config', return_value=config), \
             patch.object(service.op, 'read_metadata', side_effect=meta) as metadata_read, \
             patch.object(service.freezes, 'read_record', side_effect=read):
            result = service.read_freeze_all_data(object(), protocol.FREEZE_SUBCLASS_SETTLEMENT,
                                                   position=2)
            self.assertEqual(events[0][0], 'metadata')
            self.assertEqual(events[2][1]['sequence'], 149)
            self.assertIsNone(events[2][1]['stamp'])
            self.assertFalse(result['stopped'], result)
            row = result['data']['records'][0]
            self.assertEqual(row['sequence'], 149)
            self.assertEqual(len(row['values']), 7)
            self.assertTrue(all(item['value'] == Decimal('149') for item in row['values'].values()))
            metadata_read.assert_called_once()
        with patch.object(service.freezes, 'read_config') as config_read, \
             patch.object(service.op, 'read_metadata') as metadata_read, \
             patch.object(service.freezes, 'read_record', side_effect=read):
            for position in (1, 2):
                result = service.read_freeze_all_data(object(), protocol.FREEZE_SUBCLASS_SETTLEMENT,
                    position=position, config=config, metadata=metadata)
                self.assertFalse(result['stopped'], result)
            config_read.assert_not_called()
            metadata_read.assert_not_called()

    def test_state_file_preserves_parameter_types_and_elapsed_time(self):
        import tempfile
        from application.services import state as service
        state = dict(started=10.0, clocks={'计量芯': '2026-10-20 18:00:00'},
                     parameters=[dict(chip='管理芯', oad='41160200',
                                      value=(1, [(2, [(17, 1), (17, 0)])])),
                                 dict(value=(9, b'\x00\xff'))], freezes=[])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'settlement.state'
            with patch.object(service.time, 'monotonic', return_value=20.0), \
                 patch.object(service.time, 'time', return_value=1000.0):
                service.save_state(path, state)
            with patch.object(service.time, 'monotonic', return_value=7.0), \
                 patch.object(service.time, 'time', return_value=1060.0):
                restored = service.load_state(path)
        self.assertEqual(restored['parameters'], state['parameters'])
        self.assertIsInstance(restored['parameters'][0]['value'], tuple)
        self.assertEqual(restored['clocks'], state['clocks'])
        self.assertEqual(7.0 - restored['started'], 70.0)

    def test_settlement_power_cycle_finishes_reads_releases_port_and_reenters_factory(self):
        script = importlib.import_module('project.tests_com._test_4_6_settlement_freeze_blackbox_collect')
        events = []
        def event(label, result=None):
            def call(*args, **kwargs):
                events.append(label)
                return result
            return call
        with contextlib.ExitStack() as stack:
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            for name in ('configure', 'cross', 'current', 'history'):
                stack.enter_context(patch.object(script, name, side_effect=event(name)))
            write = stack.enter_context(patch.object(script.clocks, 'set_clock', side_effect=event('write', {})))
            stack.enter_context(patch.object(script.clocks, 'read_clock',
                side_effect=event('clock', dict(decoded='2031-01-31 23:58:31'))))
            read = stack.enter_context(patch.object(script.freezes, 'read_record',
                side_effect=event('record', dict(decoded=[dict(seq=149, stamp='2031-01-01 00:00:00', values={})]))))
            meter = type('MeterStub', (), {
                'close': lambda self: events.append('close'),
                'open': lambda self: events.append('open'),
                'enter_factory': lambda self: events.append('enter_factory') or {'decoded': True},
            })()
            stack.enter_context(patch('builtins.input', side_effect=event('input')))
            script.poweroff(meter, {})
        self.assertEqual(events, ['configure', 'cross', 'current', 'history', 'write',
                                  'clock', 'clock', 'record', 'close', 'input', 'open', 'enter_factory'])
        write.assert_called_once()
        read.assert_called_once()
        self.assertEqual(read.call_args.args[1:], (script.FREEZE_SUBCLASS_SETTLEMENT,))

    def test_settlement_bulk_reads_allow_six_seconds(self):
        script = importlib.import_module('project.tests_com._test_4_6_settlement_freeze_blackbox_collect')
        meter = object()
        context = dict(oads=('00100400',), config={}, metadata={})
        with contextlib.redirect_stdout(io.StringIO()), \
             patch.object(script.op, 'read_values', return_value={}) as current, \
             patch.object(script.flows, 'read_freeze_all_data', return_value={}) as record, \
             patch.object(script.flows, 'cross_time', return_value={}) as crossing, \
             patch.object(script.freezes, 'read_record', return_value={}):
            script.cross(meter, context, script.HOUR_TARGETS[0], '整点结算')
        self.assertEqual(current.call_args.kwargs['timeout'], 6.0)
        self.assertEqual(crossing.call_args.kwargs['request_timeout'], 6.0)
        self.assertEqual(record.call_count, 3)
        self.assertTrue(all(call.kwargs['timeout'] == 6.0 for call in record.call_args_list))

    def test_settlement_main_runs_one_complete_linear_flow(self):
        script = importlib.import_module('project.tests_com._test_4_6_settlement_freeze_blackbox_collect')
        from application import operations as op
        with contextlib.ExitStack() as stack:
            events = []
            state = dict(started=0.0, clocks={}, parameters=[], freezes=[])
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            def execute(name, callback, **kwargs):
                with contextlib.nullcontext('linear.log') as log:
                    return callback(log)
            stack.enter_context(patch.object(script.runlog, 'execute',
                                              side_effect=execute))
            factory = stack.enter_context(patch.object(script, 'Meter'))
            meter = factory.return_value.__enter__.return_value
            meter.enter_factory.return_value = dict(decoded=True)
            meter.exit_factory.side_effect = lambda: events.append('exit_factory') or {}
            stack.enter_context(patch.object(script.flows, 'snapshot_state',
                return_value=op.collection(state)))
            stack.enter_context(patch.object(script, 'setup', side_effect=lambda *a: events.append('setup') or {}))
            stack.enter_context(patch.object(script, 'collect', side_effect=lambda *a: events.append('collect')))
            stack.enter_context(patch.object(script, 'poweroff', side_effect=lambda *a: events.append('poweroff') or True))
            stack.enter_context(patch.object(script, 'poweron', side_effect=lambda *a: events.append('poweron')))
            stack.enter_context(patch.object(script.flows, 'restore_state',
                side_effect=lambda *a, **kw: events.append('restore') or {}))
            script.main()
        self.assertEqual(events, ['setup', 'collect', 'poweroff', 'poweron', 'restore', 'exit_factory'])
        factory.assert_called_once_with()
        factory.return_value.__exit__.assert_called_once()
        meter.exit_factory.assert_called_once()

    def test_freeze_time_helpers_use_one_business_implementation(self):
        now = freezes.datetime(2026, 10, 18, 12, 34, 20)
        self.assertEqual(freezes.frez_abs_min(freezes.FREEZE_EPOCH), 0)
        boundary = freezes.frez_boundary(freezes.frez_abs_min(now), 15)
        self.assertEqual(freezes.FREEZE_EPOCH + freezes.timedelta(minutes=boundary),
                         freezes.datetime(2026, 10, 18, 12, 45))
        self.assertEqual(freezes.frez_target(now, boundary, sec=35),
                         '2026-10-18 12:44:35')
        self.assertEqual(freezes.frez_step_target(now, 60),
                         (freezes.datetime(2026, 10, 18, 13, 0), '2026-10-18 13:00:59'))
        self.assertEqual(freezes.frez_expect_ts(bytes((0, 45, 12, 18, 10, 26))),
                         '2026-10-18 12:45:00')
        self.assertIsNone(freezes.frez_expect_ts(bytes((0, 0, 0, 31, 2, 26))))
        self.assertEqual(freezes.frez_ts_gap(
            {'ts': '2026-10-18 12:45:00'}, {'ts': '2026-10-18 12:30:00'}), 15)
        self.assertTrue(freezes.frez_crossed('2026-10-18 12:34:59', '2026-10-18 12:35:01'))
        self.assertFalse(freezes.frez_crossed('2026-10-18 12:34:10', '2026-10-18 12:34:50'))
        self.assertIsNone(freezes.frez_crossed('bad', '2026-10-18 12:35:01'))

    def test_freeze_row_preserves_record_empty_refusal_and_no_response(self):
        operation = dict(decoded=[dict(seq=7, stamp='2026-10-18 12:00:00')],
                         response={'rows': []}, response_choice='Data', rx_frames=[b'frame'],
                         dar=None, diagnostics=[], error=None)
        with patch('application.freezes.read_record', return_value=operation):
            row = freezes.read_record_row(object(), 2)
        self.assertEqual((row['seq'], row['ts']), (7, '2026-10-18 12:00:00'))
        self.assertTrue(row['answered'])
        self.assertFalse(row['empty'])
        self.assertIs(row['operation'], operation)

        for result, answered, empty, dar in (
                (dict(decoded=[], response={'rows': []}, response_choice='Data', rx_frames=[b'f'], dar=None), True, True, None),
                (dict(decoded=None, response=None, response_choice='DAR', rx_frames=[b'f'], dar=20), True, False, 20),
                (dict(decoded=None, response=None, response_choice=None, rx_frames=[], dar=None), False, False, None)):
            result.setdefault('diagnostics', [])
            result.setdefault('error', None)
            with self.subTest(answered=answered, empty=empty, dar=dar), patch(
                    'application.freezes.read_record', return_value=result):
                row = freezes.read_record_row(object(), 2)
            self.assertEqual((row['answered'], row['empty'], row['dar']), (answered, empty, dar))

    def test_parameter_service_preserves_data_refusal_and_transport_evidence(self):
        class Session:
            _lock = __import__('threading').RLock()

        session = Session()
        di = 0x04000B01
        wire_di = di.to_bytes(4, 'little')

        with patch('application.services.parameters.transport.exchange_bytes',
                   return_value=p645.frame_645(0x91, wire_di + b'\\x12\\x34')) as exchange:
            result = parameters.read_di(session, di, quiet=True)
        self.assertEqual(result['decoded'], b'\\x12\\x34')
        self.assertEqual(result['response']['command'], 0x91)
        self.assertEqual(exchange.call_args.args[1], result['request_apdu'])
        self.assertEqual(result['tx_frames'], [result['request_apdu']])
        self.assertEqual(result['rx_frames'][0], p645.frame_645(0x91, wire_di + b'\\x12\\x34'))

        with patch('application.services.parameters.transport.exchange_bytes',
                   return_value=p645.frame_645(0x91, (di + 1).to_bytes(4, 'little') + b'\\x12')):
            mismatch = parameters.read_di(session, di, quiet=True)
        self.assertIsNone(mismatch['decoded'])
        self.assertIn('DI回显不匹配', mismatch['diagnostics'][0]['message'])

        for command, expected in ((0x94, True), (0xD4, False)):
            with self.subTest(command=command), patch(
                    'application.services.parameters.transport.exchange_bytes',
                    return_value=p645.frame_645(command, b'\\x01' if command == 0xD4 else b'')):
                result = parameters.write_di(session, di, b'\\x01', quiet=True)
            self.assertIs(result['decoded'], expected)
            self.assertEqual(result['response']['command'], command)
            self.assertEqual(result['tx_frames'], [result['request_apdu']])

        timeout = TimeoutError('收发超时')
        timeout.transaction = {'tx_frames': [b'actual-tx'], 'rx_frames': [b'partial-rx']}
        with patch('application.services.parameters.transport.exchange_bytes', side_effect=timeout):
            result = parameters.read_di(session, di, quiet=True)
        self.assertEqual(result['error']['type'], 'TimeoutError')
        self.assertEqual(result['tx_frames'], [b'actual-tx'])
        self.assertEqual(result['rx_frames'], [b'partial-rx'])

    def test_sources_have_direct_imports_and_correct_dependencies(self):
        retired = ('application.mixed', 'application.workflows', 'project.flows',
                   'common.orchestrator', 'application.configs',
                   'application.clocks', 'application.clearing',
                   'common.console', 'common.events', 'common.loglabel', 'common.faultlog')
        for path in source_files():
            with self.subTest(path=path.relative_to(ROOT)):
                tree = ast.parse(path.read_text(encoding='utf-8-sig'))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        names = [a.name for a in node.names]
                    elif isinstance(node, ast.ImportFrom):
                        self.assertTrue(all(a.name != '*' for a in node.names))
                        names = [node.module or '']
                    else:
                        continue
                    for name in names:
                        self.assertFalse(any(name == r or name.startswith(r + '.') for r in retired), name)
                        if path.is_relative_to(ROOT / 'application'):
                            self.assertFalse(name == 'project' or name.startswith('project.'), name)

    def test_all_application_and_test_modules_import_without_hardware(self):
        targets = ('meterlib.transport.open_com', 'meterlib.transport.exchange_bytes',
                   'meterlib.session.Session.open', 'swdbg.breakpoint.Session.open',
                   'swdbg.probe.Probe.open', 'serial.Serial', 'subprocess.Popen')
        with contextlib.ExitStack() as stack:
            guards = [stack.enter_context(patch(t, side_effect=AssertionError('导入时访问设备: ' + t)))
                      for t in targets]
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            for path in source_files():
                module = '.'.join(path.relative_to(ROOT).with_suffix('').parts)
                if module.endswith('.__init__'):
                    module = module[:-9]
                with self.subTest(module=module):
                    importlib.import_module(module)
            for guard in guards:
                guard.assert_not_called()

    def test_retired_modules_and_files_are_absent(self):
        for path in ('application/mixed', 'project/flows', 'src/common/orchestrator.py',
                     'application/configs.py', 'application/clocks.py',
                     'application/clearing.py', 'application/meter.py',
                     'src/common/console.py', 'src/common/events.py',
                     'src/common/loglabel.py', 'src/common/faultlog.py'):
            self.assertFalse((ROOT / path).exists(), path)
        for module in ('application.mixed', 'project.flows', 'common.orchestrator',
                       'application.configs', 'application.clocks', 'application.clearing',
                       'common.console', 'common.events', 'common.loglabel', 'common.faultlog'):
            with self.subTest(module=module), self.assertRaises(ModuleNotFoundError):
                importlib.import_module(module)

    def test_removed_aliases_are_absent(self):
        from application.services_debug import commands, clock_sync
        from swdbg import breakpoint, restore
        for name in ('_FREEZE_SUBCLASS_NAME', '_EVENT_CODE_NAME', '_REC_SEQ_OAD',
                     '_REC_TIME_OAD', '_ENE_COMB_FULL_OAD', '_ENE_FWD_FULL_OAD'):
            self.assertFalse(hasattr(commands, name), name)
        self.assertFalse(hasattr(clock_sync, 'INJECT_ASSIGNS'))
        for name in ('break_at', 'break_at_func', 'break_at_anchor', '_kill_server'):
            self.assertFalse(hasattr(breakpoint.Session, name), name)
        self.assertFalse(hasattr(restore, 'kill_stray'))
        for name in ('PHASE_OBSERVE', 'PHASE_ENFORCE', 'PHASE_DEFAULT'):
            self.assertFalse(hasattr(judge, name), name)
        self.assertFalse(hasattr(judge.Judge, 'status_without_degradations'))

    def test_gdb_and_swd_symbol_reads_use_the_same_service_contract(self):
        with patch.object(gdb, 'Session') as session, patch.object(swd, 'Probe') as probe:
            session.return_value.read_symbol.return_value = b'\x01\x02'
            probe.return_value.read_symbol.return_value = b'\x03\x04'
            for debug, expected in ((gdb.open_gdb(out='sample.out'), b'\x01\x02'),
                                    (swd.open_swd(out='sample.out'), b'\x03\x04')):
                service = Mock(return_value={'data': {'sample': 1}, 'steps': []})
                result = collect_with_debug(service, object(), debug=debug,
                                            symbols=(('g_CurkWh', 2),))
                self.assertEqual(result['data']['debug']['symbols']['g_CurkWh'], expected)
            session.return_value.read_symbol.assert_called_once_with('g_CurkWh', size=2)
            probe.return_value.read_symbol.assert_called_once_with('g_CurkWh', 'sample.out', size=2)

    def test_degradation_changes_both_verdict_and_exit_code(self):
        result = judge.Judge('离线', {'1': '目标条件'})
        result.add('观察', True, crit='1', falsify='条件未满足时失败')
        self.assertEqual(result.status(), judge.STATUS_PASS)
        result.degradations.append({'what': '调试观测不可用', 'detail': '离线模拟'})
        self.assertEqual(result.status(), judge.STATUS_TBD)
        self.assertEqual(result.exit_code(), 2)
        with self.assertRaises(TypeError):
            judge.Judge('离线', {}, phase='observe')

    def test_serial_evidence_requires_a_probe_result(self):
        self.assertIsNone(runlog.real_run_of('真串口 COM3'))
        self.assertIsNone(runlog.proof_level('真串口 COM3'))
        self.assertTrue(runlog.real_run_of('真串口 COM3 | 探活: 应了'))
        self.assertFalse(runlog.real_run_of('真串口 COM3 | 探活: 无应答'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
