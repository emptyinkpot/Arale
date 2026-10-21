"""Meter API迁移定向离线回归；只加载被测函数/收尾块，禁止启动硬件脚本。

运行：python -B scripts/check_meter_migration.py
"""
import ast
import contextlib
import copy
import datetime
import io
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
sys.dont_write_bytecode = True
from application import meter as clocks, operations as op
from meterlib import p698 as p

STAMP = '2026-10-17 12:00:00'
MINUTE = 'project/tests/_test_4_2_minute_frez.py'


def tree(path):
    return ast.parse((ROOT / path).read_text(encoding='utf-8-sig'))


def function_node(path, name):
    return next(n for n in tree(path).body if isinstance(n, ast.FunctionDef) and n.name == name)


def load_function(path, name, env):
    # 不执行模块顶层imports/入口，真实函数体保持不变。
    namespace = dict(env)
    exec(compile(ast.Module(body=[function_node(path, name)], type_ignores=[]), path, 'exec'), namespace)
    return namespace[name]


def step(dar=0, **extra):
    return dict(response_choice='DAR', dar=dar, error=None, diagnostics=[], **extra)


class FakeMeter:
    """仅内存exchange；没有串口、探针或文件操作。"""
    def __init__(self, dar=20, error=None):
        self.dar, self.error, self.calls = dar, error, []

    def exchange(self, request, **kwargs):
        self.calls.append((request, kwargs))
        if self.error:
            raise self.error
        return {'dar': self.dar}

    def enter_factory(self):
        return {'decoded': True}


def environment(meter):
    return dict(app_ops=op, app_clocks=clocks,
                Meter=NS(attach=lambda ser: meter), dar_reason=p.dar_reason)


class DarProjection(unittest.TestCase):
    def test_success_and_refusals_are_pure_integer_projections(self):
        for dar in (0, 20, 32, 255):
            with self.subTest(dar=dar):
                result = step(dar, tx_frames=[b'request'], rx_frames=[b'response'])
                before = copy.deepcopy(result)
                with patch.object(op, 'operation', side_effect=AssertionError('隐式通信')), \
                     patch.object(op, '_exchange', side_effect=AssertionError('隐式通信')), \
                     patch.object(clocks, 'read_clock', side_effect=AssertionError('隐式读钟')):
                    self.assertIs(type(op.dar_value(result)), int)
                    self.assertEqual(op.dar_value(result), dar)
                self.assertEqual(result, before)
        with self.assertRaises(p.ReadError):
            op.require(step(20))  # require的成功约束保持原样。

    def test_transport_diagnostics_and_stop_still_raise(self):
        cases = [(dict(step(), error={'type': 'TimeoutError', 'message': 'deadline'}), p.ProtocolError),
                 (dict(step(), diagnostics=[{'kind': 'structure', 'message': 'bad'}]), p.ProtocolError),
                 (dict(step(20), diagnostics=[{'kind': 'structure', 'message': 'bad'}]), p.ReadError),
                 (dict(step(), stopped=True, reason='stopped'), p.ProtocolError)]
        for result, error_type in cases:
            with self.subTest(result=result), self.assertRaises(error_type):
                op.dar_value(result)

    def test_missing_or_malformed_dar_is_not_success(self):
        for result in ({}, {'response_choice': 'Data', 'dar': 0}, op.collection([]),
                       *(step(dar) for dar in (None, '20', True, -1, 256))):
            with self.subTest(result=result), self.assertRaises(p.ProtocolError):
                op.dar_value(result)


class OperationRefusals(unittest.TestCase):
    def test_hour_freeze_refusal_returns_reason_without_waiting(self):
        meter = FakeMeter()
        read_clock = Mock(return_value={'decoded': STAMP})
        common = NS(frez_boundary=lambda *a: 60, frez_abs_min=lambda dt: 0,
                    frez_target=lambda *a, **kw: STAMP)
        freeze_time = NS(frez_boundary=Mock(return_value=60),
                         frez_abs_min=Mock(return_value=0),
                         frez_target=Mock(return_value=STAMP))
        env = environment(meter)
        env.update(commands=NS(read_freeze_row=lambda *a, **kw: {'seq': 7}),
                   app_clocks=NS(set_clock=clocks.set_clock, read_clock=read_clock),
                   datetime=datetime, SUB=3, WAIT=3.0, RING_LEAD=50,
                   _defs_frez_hour=NS(HOURFREZ_UNIT_MIN=60),
                   application=NS(freezes=freeze_time,
                                  services_debug=NS(frez_common=common)),
                   time=NS(sleep=Mock(side_effect=AssertionError('拒绝后不得等待冻结'))))
        run = load_function('project/tests/_test_4_3_hour_frez.py', '_fill_one', env)
        row, reason = run(object(), 1, 1, 12)
        self.assertIsNone(row)
        self.assertIn('被拒', reason)
        self.assertIn('DAR=20', reason)
        self.assertEqual(read_clock.call_count, 1)
        self.assertEqual(len(meter.calls), 1)

    def test_settlement_refusal_logs_and_returns_none(self):
        meter = FakeMeter()
        run = load_function('application/services_debug/billfrez.py', 'settle_across_master', environment(meter))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertIsNone(run(object(), STAMP))
        self.assertIn('DAR=20', output.getvalue())
        self.assertIn('拒写', output.getvalue())
        self.assertEqual(len(meter.calls), 1)  # 拒绝后不继续读钟/等待边界。

    def test_restore_script_preserves_abort_log_and_exit_code(self):
        meter, serial = FakeMeter(), Mock()
        env = environment(meter)
        env.update(ensure_utf8_stdout=lambda: None, guard_argv=lambda *a, **kw: None,
                   sys=NS(argv=['restore']), _has=lambda flag: flag in ('--no-debug', '--no-relay', '--no-smoke'),
                   _target_time=lambda: STAMP, open_com=lambda: serial, time=NS(sleep=Mock()))
        run = load_function('scripts/_restore_all.py', 'main', env)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(run(), 2)
        self.assertIn('[ABORT]', output.getvalue())
        self.assertIn('计量芯拒写 dar=20', output.getvalue())
        serial.close.assert_called_once_with()
        self.assertEqual(len(meter.calls), 1)

    def test_poweroff_refusal_saves_result_before_abort(self):
        path = 'project/tests/_test_4_6_aa80.py'
        meter, data = FakeMeter(), {'poweroff': {}}
        env = environment(meter)
        env.update(_D=lambda ctx: data, _abort=load_function(path, '_abort', {}),
                   datetime=datetime, POWER_CROSS_LEAD=25, SUB_SETTLE=5,
                   commands=NS(read_billday=lambda ser: (0, 5),
                               read_freeze_row=lambda *a, **kw: {'seq': 7},
                               next_billday_eve=lambda *a: (STAMP,),
                               clock_dt=lambda value: datetime.datetime.strptime(value, '%Y-%m-%d %H:%M:%S')),
                   app_clocks=NS(set_clock=clocks.set_clock, read_clock=lambda *a, **kw: {'decoded': STAMP}),
                   input=Mock(side_effect=AssertionError('拒绝后不得等待人工操作')))
        run = load_function(path, 'step_poweroff_real', env)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(run(NS(ser=object(), state={'d0': 5})))
        self.assertEqual(data['poweroff']['set_result'][0], 'FAIL')
        self.assertIn('DAR=20', data['poweroff']['set_result'][1])
        self.assertIs(data['poweroff']['abort'][0], False)
        self.assertIn('Set=FAIL', data['poweroff']['abort'][1])


class BreakpointCallbacks(unittest.TestCase):
    def test_all_three_callbacks_preserve_dar_and_raise_transport_error(self):
        paths = [MINUTE, 'project/tests/_test_4_6_aa80.py', 'application/services_debug/clock_sync.py']
        for path in paths:
            nodes = [n for n in ast.walk(tree(path)) if isinstance(n, ast.Lambda)
                     and any(isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                             and c.func.attr == 'set_clock' for c in ast.walk(n))]
            self.assertEqual(len(nodes), 1, path)
            for error in (None, TimeoutError('callback deadline')):
                with self.subTest(path=path, error=error):
                    meter = FakeMeter(error=error)
                    env = dict(environment(meter), meter=meter, ser=object(), wait=3.0)
                    callback = eval(compile(ast.Expression(nodes[0]), path, 'eval'), env)
                    if error:
                        with self.assertRaisesRegex(p.ProtocolError, 'callback deadline'):
                            callback(STAMP)
                    else:
                        self.assertEqual(callback(STAMP), 20)
                    self.assertEqual(len(meter.calls), 1)
                    self.assertEqual(meter.calls[0][1]['chip'], '计量芯')


class MinuteCleanup(unittest.TestCase):
    def run_cleanup(self, result, *, restore_error=None, exit_error=None):
        actions, checks = [], []

        def restore(*args):
            actions.append('restore')
            if restore_error:
                raise restore_error
            return result

        def exit_factory():
            actions.append('exit_factory')
            if exit_error:
                raise exit_error
            return {'decoded': True}

        meter = NS(ser=object(), exit_factory=exit_factory, close=lambda: actions.append('close'))
        main = function_node(MINUTE, 'main')
        finalbody = next(n.finalbody for n in main.body if isinstance(n, ast.Try) and n.finalbody)
        wrapper = ast.parse('def cleanup(): pass').body[0]
        wrapper.body = finalbody
        env = dict(app_ops=op, app_flows=NS(restore_state=restore), meter=meter,
                   state={}, checks=checks, terminal=io.StringIO(),
                   g=NS(close=lambda: actions.append('debug_close')))
        exec(compile(ast.fix_missing_locations(ast.Module(body=[wrapper], type_ignores=[])), MINUTE, 'exec'), env)
        return env['cleanup'], actions, checks

    def test_failure_rows_are_recorded_without_skipping_factory_exit(self):
        rows = [dict(kind='freeze', result=None, errors=[{'message': 'restore failed'}]),
                dict(kind='freeze', result=None),
                dict(kind='parameter', readback=None, original={'value': (6, 1)}),
                dict(kind='clock', gap_seconds=None)]
        for row in rows:
            with self.subTest(row=row):
                cleanup, actions, checks = self.run_cleanup(op.collection([row], stopped=True))
                cleanup()
                self.assertEqual(checks, [(False, '恢复实际配置和表钟')])
                self.assertEqual(actions, ['debug_close', 'restore', 'exit_factory', 'close'])

    def test_row_errors_and_missing_results_fail_even_without_stop_flag(self):
        for row in (dict(kind='freeze', result=None),
                    dict(kind='freeze', result={'data': {'readback_equal': True}}, errors=[{'message': 'bad'}]),
                    dict(kind='parameter', readback=None, original={'value': (6, 1)})):
            with self.subTest(row=row):
                cleanup, actions, checks = self.run_cleanup(op.collection([row]))
                cleanup()
                self.assertFalse(checks[0][0])
                self.assertEqual(actions[-2:], ['exit_factory', 'close'])

    def test_restore_stop_flag_is_not_ignored(self):
        cleanup, actions, checks = self.run_cleanup(op.collection([dict(kind='clock', gap_seconds=0)], stopped=True))
        cleanup()
        self.assertFalse(checks[0][0])
        self.assertEqual(actions[-2:], ['exit_factory', 'close'])

    def test_original_clock_tolerance_and_successful_rows(self):
        for gap, expected in ((-11, False), (-1, False), (0, True), (10, True), (11, False), (None, False)):
            with self.subTest(gap=gap):
                rows = [dict(kind='freeze', result={'data': {'readback_equal': True}}),
                        dict(kind='parameter', readback={'raw': (6, 1)}, original={'value': (6, 1)}),
                        dict(kind='clock', gap_seconds=gap)]
                cleanup, actions, checks = self.run_cleanup(op.collection(rows))
                cleanup()
                self.assertIs(checks[0][0], expected)
                self.assertEqual(actions[-2:], ['exit_factory', 'close'])

    def test_restore_or_validation_exception_still_exits_and_closes(self):
        cases = [(op.collection([]), ValueError('restore failure'), ValueError),
                 (op.collection([dict(kind='freeze', result={'data': 42})]), None, AttributeError)]
        for result, error, expected in cases:
            with self.subTest(error=expected):
                cleanup, actions, _ = self.run_cleanup(result, restore_error=error)
                with self.assertRaises(expected):
                    cleanup()
                self.assertEqual(actions, ['debug_close', 'restore', 'exit_factory', 'close'])

    def test_exit_exception_still_closes_connection(self):
        cleanup, actions, _ = self.run_cleanup(op.collection([]), exit_error=OSError('exit failed'))
        with self.assertRaisesRegex(OSError, 'exit failed'):
            cleanup()
        self.assertEqual(actions[-2:], ['exit_factory', 'close'])


class ClockProjectionAudit(unittest.TestCase):
    def test_no_direct_clock_dar_subscripts_remain(self):
        bad = []
        for folder in ('application', 'project', 'scripts', 'src'):
            for path in (ROOT / folder).rglob('*.py'):
                for node in ast.walk(ast.parse(path.read_text(encoding='utf-8-sig'))):
                    if not isinstance(node, ast.Subscript) or not isinstance(node.slice, ast.Constant) or node.slice.value != 'dar':
                        continue
                    if any(isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                           and c.func.attr == 'set_clock' for c in ast.walk(node.value)):
                        bad.append(f'{path.relative_to(ROOT)}:{node.lineno}')
        self.assertEqual(bad, [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
