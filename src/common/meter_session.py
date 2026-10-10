# -*- coding: utf-8 -*-
import time

from common.portsel import open_com
from meterlib import cmd_bank


class MeterSession(object):
    def __init__(self, port=None, baud=None, raw=False, probe=True):
        self.port = port
        self.baud = baud
        self.raw = raw
        self.probe = probe
        self.ser = None

    @classmethod
    def attach(cls, ser):
        session = cls()
        session.ser = ser
        return session

    def __enter__(self):
        self.open()
        return self

    def open(self):
        if self.ser is None:
            self.ser = open_com(self.port, self.baud, raw=self.raw, probe=self.probe)
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def close(self):
        if self.ser is not None:
            self.ser.close()
            self.ser = None

    def require_open(self):
        if self.ser is None:
            raise RuntimeError('串口会话尚未打开')
        return self.ser

    def snapshot(self, chips=('计量芯', '管理芯')):
        """保存可通过协议恢复的会话状态。读不到某颗芯片时保留错误，不中断收尾。"""
        state = {'started': time.monotonic(), 'clocks': {}, 'errors': []}
        for chip in chips:
            try:
                state['clocks'][chip] = self.read_clock(chip=chip, quiet=True)
            except Exception as exc:
                state['errors'].append('%s表钟: %s' % (chip, exc))
        return state

    def restore(self, state, chips=None):
        """恢复快照中的表钟，按实际耗时推进目标时间并返回逐项结果。"""
        results = []
        elapsed = int(max(0, time.monotonic() - state.get('started', time.monotonic())))
        wanted = chips or tuple(state.get('clocks', {}))
        for chip in wanted:
            original = state.get('clocks', {}).get(chip)
            if not original:
                results.append((chip, False, '没有可恢复的原始表钟'))
                continue
            try:
                from datetime import datetime, timedelta
                target = datetime.strptime(original, '%Y-%m-%d %H:%M:%S')
                target += timedelta(seconds=elapsed)
                self.set_clock(target.strftime('%Y-%m-%d %H:%M:%S'), chip=chip)
                results.append((chip, True, target.strftime('%Y-%m-%d %H:%M:%S')))
            except Exception as exc:
                results.append((chip, False, str(exc)))
        return results

    def restore_safely(self, state, chips=None):
        try:
            return self.restore(state, chips=chips)
        except Exception as exc:
            return [('restore', False, str(exc))]

    def enter_factory(self):
        result = cmd_bank.enter_factory(self.require_open())
        verdict = result[0] if isinstance(result, tuple) and result else result
        if verdict not in ('PASS', True):
            raise RuntimeError('进入厂内模式失败: %r' % (result,))
        return result

    def read_clock(self, chip='计量芯', **kwargs):
        value = cmd_bank.read_clock(self.require_open(), chip=chip, **kwargs)
        if not value:
            raise RuntimeError('读取%s表钟失败' % chip)
        return value

    def set_clock(self, target, chip='计量芯', **kwargs):
        result = cmd_bank.set_meter_clock_set(self.require_open(), target, chip=chip, **kwargs)
        if not result or result[0] != 'PASS':
            raise RuntimeError('设置%s表钟失败: %r' % (chip, result))
        return result
