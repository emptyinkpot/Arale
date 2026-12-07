
import application.services_debug.frez_common as _defs_frez_common
import application.services_debug.frez_minute as _defs_frez_minute
# -*- coding: utf-8 -*-
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from common import runlog

from meterlib.p698 import FREEZE_SUBCLASS_MINUTE
from application import operations as app_ops, meter as app_clocks, freezes as app_freezes
from application import services as app_flows
from application import objects as _objects698
from application.meter import Meter
import datetime
import time
from project import CURRENT
from swdbg import gdbinit
import application.services_debug.frez_common
import application.services_debug.frez_obj



def main():
    checks = []  # 收集各项核对结果，结束时汇总是否通过
    runlog.emit('text', '初始化 GDB 指令地图：', CURRENT.OUT_PATH, flush=True, channel='B')
    g = gdbinit.open_session(CURRENT.OUT_PATH, CURRENT.IWDT_SERV)  # 打开 GDB 并扫描建图
    meter = Meter()
    state = None
    try:
        meter.open()
        table = g.read_symbol('TAB_FrezObj')  # 按 ELF 符号读取板上冻结对象配置表
        symbols = g.read_symbol('TAB_SelObj')  # 读取对象编号与 OAD 的映射表
        ser = meter.ser
        app_ops.decoded(meter.enter_factory())  # 进入厂内模式
        state = app_ops.require(app_flows.snapshot_state(meter, chips=('计量芯',), freezes=(('管理芯',2),)))["data"]  # 统一保存可恢复状态
        original_clock = state['clocks']['计量芯']
        now = datetime.datetime.strptime(original_clock, '%Y-%m-%d %H:%M:%S')  # 将原表钟转换为日期时间，计算冻结边界
        objects = application.services_debug.frez_obj.freobj_row(table, symbols, 1)  # 将 TAB_FrezObj 第1行对象号转换成 OAD
        object_check = application.services_debug.frez_obj.freobj_check(objects, 1)  # 核对默认18项电量和测量对象
        checks.append(object_check)
        runlog.emit('text', "对象：", objects, "核对：", object_check, flush=True, channel='B')
        store = application.services_debug.frez_common.frez_store_read(  # 读取0号通道的间隔、深度、记录长和区首
            ser, _defs_frez_common.FREZ_STORE_BLOCK, [_defs_frez_minute.MINFREZ_CHANNEL0],
            clamp=_defs_frez_common.FREZ_STORE_CLAMP)
        depth_check = application.services_debug.frez_common.frez_store_depth_evidence(  # 核对默认15分钟、35040条
            store, _defs_frez_minute.MINFREZ_CHANNEL0, want_prd=15, want_depth=35040)
        checks.append(depth_check)
        checks.append(application.services_debug.frez_common.frez_store_capacity(  # 按记录长、扇区大小和区末离线核算容量
            store, _defs_frez_minute.MINFREZ_CHANNEL0, 35040,
            _defs_frez_common.FREZ_PAGE_SIZE, _defs_frez_common.FREZ_END_ADDR))
        runlog.emit('text', "存储：", store, "容量：", checks[-1], flush=True, channel='B')
        boundary = app_freezes.frez_boundary(app_freezes.frez_abs_min(now), 15)
        for index in range(2):  # 分别取得两次相邻15分钟边界的现场
            target = app_freezes.frez_target(now, boundary + index * 15, sec=35)  # 拨到边界前25秒；第二次也通过拨钟准备
            runlog.emit('text', f'第{index + 1}次拨钟：{target}，等待自然边界', flush=True, channel='B')
            runlog.emit('text', f'等待断点，最长 {_defs_frez_minute.MINFREZ_WAIT:g} 秒', flush=True, channel='B')
            scene = application.services_debug.frez_common.wait_freeze_write(  # 先设置断点，后台拨钟，命中后读取现场并撤断点放行
                g,
                ('prev', 'Check_MinuteFrez', 'Write_FrezData', 1), _defs_frez_minute.MINFREZ_WAIT,
                trigger=lambda target, **kw: app_ops.dar_value(app_clocks.set_clock(meter, target, **kw)), trigger_args=(target,),
                trigger_kwargs={'chip': '计量芯'},
                fields={'normal': ('normal', 'int'), 'typ': ('typ', 'int'),
                        'count': ('frezNum', 'int'), 'period': ('stInfo.u16Period', 'int'),
                        'buff': ('buff', 'bytes')})
            clock_result = scene.get('result')  # 触发函数返回值和异常随现场一起返回
            clock_ok = (not scene.get('error') and not scene.get('trigger_alive')
                        and clock_result == 0)
            runlog.emit('text', '拨钟返回：', clock_result, '异常：', scene.get('error'), flush=True, channel='B')
            checks.append((clock_ok, f'第{index + 1}次拨钟'))
            if not clock_ok or not scene['fields_ok']:
                checks.append((None, f'第{index + 1}次未取得有效触发或完整现场，无法核对写库数据'))
                runlog.emit('text', '跳过本次核对，继续下一步：', scene['field_errors'], flush=True, channel='B')
                continue
            normal, typ, count, period, buff = (scene[key] for key in ('normal', 'typ', 'count', 'period', 'buff'))  # 使用库已解析的现场数据
            runlog.emit('text', 'normal, typ, frezNum, prd, buff =', normal, typ, count, period, buff, channel='B')
            runlog.emit('text', f'断点{index + 1}：normal={normal} typ={typ} frezNum={count} prd={period} 时标={app_freezes.frez_expect_ts(buff)}', flush=True, channel='B')
            checks.append((normal == 170 and typ == 0 and count == 1 and period == 15,
                           '自然边界写库'))
            time.sleep(3)  # 放行后等待记录落库
            row = app_freezes.read_record_row(meter, FREEZE_SUBCLASS_MINUTE, 1)  # 698读取50020200最新记录的序号、时标
            runlog.emit('text', "最新记录：", row, flush=True, channel='B')
            checks.append((bool(row) and row.get('ts') == app_freezes.frez_expect_ts(buff),
                           '读回时标'))
            checks.append(application.services_debug.frez_obj.minfrez_energy_match(ser, buff, pos=1))  # 逐列核对12项电量的预期转换值、读回值和类型
            runlog.emit('text', "电量核对：", checks[-1], flush=True, channel='B')
            if index == 1:
                previous = app_freezes.read_record_row(meter, FREEZE_SUBCLASS_MINUTE, 2)  # 读上一条，与最新条核对序号连续及15分钟间隔
                sequence_check, gap = application.services_debug.frez_common.check_record_sequence(row, previous, 15)
                checks.append((sequence_check, '时标间隔和序号'))
                runlog.emit('text', '上一条：', previous, '相差分钟：', gap, '核对：', checks[-1], flush=True, channel='B')
        g.close()
        oads = application.services_debug.frez_obj.MINFREZ_ROW_OADS
        ok, detail = application.services_debug.frez_obj.minfrez_clear_channel(ser, oads)  # 逐个删除18项对象以放开间隔；同时清除历史冻结记录
        runlog.emit('text', "删空通道：", ok, detail, flush=True, channel='B')
        checks.append((ok, detail))
        if ok is not True:
            runlog.emit('text', '通道未删空，跳过间隔配置测试，继续恢复', flush=True, channel='B')
        for period in ((1, 60) if ok is True else ()):  # 通道删空后测试合法间隔的两个端点
            checks.append(application.services_debug.frez_obj.minfrez_set_period(ser, oads[0], period, 35040))  # 添加一个对象，写入间隔并回读核对
            runlog.emit('text', "设置间隔：", period, checks[-1], flush=True, channel='B')
            for bad in ((0, 61) if checks[-1][0] is True else ()):
                _, note, dar = application.services_debug.frez_obj.set_minfrez_obj(ser, oads[0], bad, 35040, mod=0)  # 尝试写入0或61，记录拒绝码
                after = application.services_debug.frez_common.frez_store_read(  # 回读间隔，确认拒写后原值保留
                    ser, _defs_frez_common.FREZ_STORE_BLOCK, [_defs_frez_minute.MINFREZ_CHANNEL0],
                    clamp=_defs_frez_common.FREZ_STORE_CLAMP)
                read_period = (after or {}).get(_defs_frez_minute.MINFREZ_CHANNEL0, {}).get('prd')
                checks.append((dar == 3 and read_period == period,
                               (bad, note)))
                runlog.emit('text', "写间隔：", bad, "DAR：", dar, "写前：", period, "回读：", read_period, "核对：", checks[-1][0], flush=True, channel='B')
            ok, detail = application.services_debug.frez_obj.minfrez_clear_channel(ser, [oads[0]])  # 删除测试对象，让下次配置从空通道开始
            checks.append((ok, detail))
            if ok is not True:
                runlog.emit('text', '测试对象未删空，跳过剩余间隔配置测试，继续恢复', flush=True, channel='B')
                break
        for bad in ((0, 61) if ok is True else ()):  # 空通道验证越界拒写，排除已有间隔禁止修改的干扰
            _, note, dar = application.services_debug.frez_obj.set_minfrez_obj(ser, oads[0], bad, 35040, mod=0)  # 尝试写入0或61，记录拒绝码
            after = application.services_debug.frez_common.frez_store_read(  # 回读间隔，确认拒写后原值保留
                ser, _defs_frez_common.FREZ_STORE_BLOCK, [_defs_frez_minute.MINFREZ_CHANNEL0],
                clamp=_defs_frez_common.FREZ_STORE_CLAMP)
            read_period = (after or {}).get(_defs_frez_minute.MINFREZ_CHANNEL0, {}).get('prd')
            checks.append((dar == 3 and read_period == 0, (bad, note)))
            runlog.emit('text', '空通道写间隔：', bad, 'DAR：', dar, '回读：', read_period, '核对：', checks[-1][0], flush=True, channel='B')

    finally:
        try:
            g.close()
            if state is not None:
                restoration = app_flows.restore_state(meter, state)
                restored = restoration['data']
                runlog.emit('text', '恢复状态：', restored, flush=True, channel='B')
                restored_ok = (bool(restored) and not restoration['stopped']
                               and not any(app_ops.failed(step) for step in restoration['steps']))
                for item in restored:
                    if item.get('errors'):
                        restored_ok = False
                        continue
                    if item['kind'] == 'freeze':
                        result = item.get('result')
                        restored_ok = (restored_ok and bool(result)
                                       and (result.get('data') or {}).get('readback_equal') is True)
                    elif item['kind'] == 'clock':
                        gap = item.get('gap_seconds')
                        restored_ok = restored_ok and gap is not None and 0 <= gap <= 10
                    else:
                        readback = item.get('readback')
                        restored_ok = (restored_ok and bool(readback)
                                       and readback['raw'] == item['original']['value'])
                checks.append((restored_ok, '恢复实际配置和表钟'))
        finally:
            try:
                if meter.ser is not None:
                    app_ops.decoded(meter.exit_factory())
            finally:
                meter.close()
    for ok, detail in checks:
        runlog.emit('text', ok, detail, channel='B')
    return all(ok is True for ok, _ in checks)


if __name__ == '__main__':
    with runlog.execute('4_2_minute_frez') as log:
        runlog.emit('text', '开始4-2测试，详细日志：', log, channel='B')
        try:
            passed = main()
        except Exception as exc:
            runlog.emit('text', '测试退出：', type(exc).__name__, str(exc), channel='B')
            raise
        runlog.emit('text', '测试全部通过' if passed else '测试结束：存在失败或未完成的检查，详细信息见日志', channel='B')
