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
from common import judge, runlog


def source_files():
    for folder in ('application', 'project/tests', 'project/tests_com'):
        yield from sorted((ROOT / folder).glob('**/*.py'))


class ApplicationLayoutChecks(unittest.TestCase):
    def test_sources_have_direct_imports_and_correct_dependencies(self):
        retired = ('application.mixed', 'application.workflows', 'project.flows',
                   'common.orchestrator', 'application.configs',
                   'application.clocks', 'application.clearing')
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
                     'application/clearing.py', 'application/meter.py'):
            self.assertFalse((ROOT / path).exists(), path)
        for module in ('application.mixed', 'project.flows', 'common.orchestrator',
                       'application.configs', 'application.clocks', 'application.clearing'):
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
