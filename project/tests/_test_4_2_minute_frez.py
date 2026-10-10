# -*- coding: utf-8 -*-
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
import machine
from common.test_imports import *



def main():
    checks = []  # 收集各项核对结果，结束时汇总是否通过
    print('初始化 GDB 指令地图：', CURRENT.OUT_PATH, file=terminal, flush=True)
    g = gdbinit.open_session(CURRENT.OUT_PATH, CURRENT.IWDT_SERV)  # 打开 GDB 并扫描建图
    table = g.read_symbol('TAB_FrezObj')  # 按 ELF 符号读取板上冻结对象配置表
    symbols = g.read_symbol('TAB_SelObj')  # 读取对象编号与 OAD 的映射表
    meter = MeterSession().open()  # 统一管理串口生命周期和表钟操作
    ser = meter.ser
    meter.enter_factory()  # 进入厂内模式
    state = meter.snapshot(chips=('计量芯',))  # 统一保存可恢复状态
    original_clock = state['clocks']['计量芯']
    now = datetime.datetime.strptime(original_clock, '%Y-%m-%d %H:%M:%S')  # 将原表钟转换为日期时间，计算冻结边界
    objects = application.frez_obj.freobj_row(table, symbols, 1)  # 将 TAB_FrezObj 第1行对象号转换成 OAD
    object_check = application.frez_obj.freobj_check(objects, 1)  # 核对默认18项电量和测量对象
    checks.append(object_check)
    print("对象：", objects, "核对：", object_check, file=terminal, flush=True)
    store = application.frez_common.frez_store_read(  # 读取0号通道的间隔、深度、记录长和区首
        ser, CURRENT.FREZ_STORE_BLOCK, [CURRENT.MINFREZ_CHANNEL0],
        clamp=CURRENT.FREZ_STORE_CLAMP)
    depth_check = application.frez_common.frez_store_depth_evidence(  # 核对默认15分钟、35040条
        store, CURRENT.MINFREZ_CHANNEL0, want_prd=15, want_depth=35040)
    checks.append(depth_check)
    checks.append(application.frez_common.frez_store_capacity(  # 按记录长、扇区大小和区末离线核算容量
        store, CURRENT.MINFREZ_CHANNEL0, 35040,
        CURRENT.FREZ_PAGE_SIZE, CURRENT.FREZ_END_ADDR))
    print("存储：", store, "容量：", checks[-1], file=terminal, flush=True)
    boundary = application.frez_common.frez_boundary(
        application.frez_common.frez_abs_min(now), 15)
    for index in range(2):  # 分别取得两次相邻15分钟边界的现场
        target = application.frez_common.frez_target(now, boundary + index * 15, sec=35)  # 拨到边界前25秒；第二次也通过拨钟准备
        print(f'第{index + 1}次拨钟：{target}，等待自然边界', file=terminal, flush=True)
        print(f'等待断点，最长 {CURRENT.MINFREZ_WAIT:g} 秒', file=terminal, flush=True)
        scene = g.wait_at(  # 先设置断点，后台拨钟，命中后读取现场并撤断点放行
            ('prev', 'Check_MinuteFrez', 'Write_FrezData', 1), CURRENT.MINFREZ_WAIT,
            trigger=meter.set_clock, trigger_args=(target,),
            trigger_kwargs={'chip': '计量芯'},
            fields={'normal': ('normal', 'int'), 'typ': ('typ', 'int'),
                    'count': ('frezNum', 'int'), 'period': ('stInfo.u16Period', 'int'),
                    'buff': ('buff', 'bytes')})
        clock_result = scene.get('result')  # 触发函数返回值和异常随现场一起返回
        clock_ok = (not scene.get('error') and not scene.get('trigger_alive')
                    and bool(clock_result) and clock_result[0] == 'PASS')
        print('拨钟返回：', clock_result, '异常：', scene.get('error'), file=terminal, flush=True)
        checks.append((clock_ok, f'第{index + 1}次拨钟'))
        if not clock_ok or not scene['fields_ok']:
            checks.append((None, f'第{index + 1}次未取得有效触发或完整现场，无法核对写库数据'))
            print('跳过本次核对，继续下一步：', scene['field_errors'], file=terminal, flush=True)
            continue
        normal, typ, count, period, buff = (scene[key] for key in ('normal', 'typ', 'count', 'period', 'buff'))  # 使用库已解析的现场数据
        print('normal, typ, frezNum, prd, buff =', normal, typ, count, period, buff)
        print(f'断点{index + 1}：normal={normal} typ={typ} frezNum={count} prd={period} 时标={application.frez_common.frez_expect_ts(buff)}', file=terminal, flush=True)
        checks.append((normal == 170 and typ == 0 and count == 1 and period == 15,
                       '自然边界写库'))
        time.sleep(3)  # 放行后等待记录落库
        row = cmd_bank.read_freeze_row(ser, CURRENT.MINFREZ_SUBCLASS, 1)  # 698读取50020200最新记录的序号、时标
        print("最新记录：", row, file=terminal, flush=True)
        checks.append((bool(row) and row.get('ts') == application.frez_common.frez_expect_ts(buff),
                       '读回时标'))
        checks.append(application.frez_obj.minfrez_energy_match(ser, buff, pos=1, terminal=terminal))  # 逐列核对12项电量的预期转换值、读回值和类型
        print("电量核对：", checks[-1], file=terminal, flush=True)
        if index == 1:
            previous = cmd_bank.read_freeze_row(ser, CURRENT.MINFREZ_SUBCLASS, 2)  # 读上一条，与最新条核对序号连续及15分钟间隔
            checks.append((bool(row) and bool(previous)
                           and application.frez_common.frez_ts_gap(row, previous) == 15
                           and row.get('seq') is not None and previous.get('seq') is not None
                           and row['seq'] == previous['seq'] + 1, '时标间隔和序号'))
            print('上一条：', previous, '相差分钟：', application.frez_common.frez_ts_gap(row, previous), '核对：', checks[-1], file=terminal, flush=True)
    g.close()
    oads = application.frez_obj.MINFREZ_ROW_OADS
    ok, detail = application.frez_obj.minfrez_clear_channel(ser, oads)  # 逐个删除18项对象以放开间隔；同时清除历史冻结记录
    print("删空通道：", ok, detail, file=terminal, flush=True)
    checks.append((ok, detail))
    if ok is not True:
        print('通道未删空，跳过间隔配置测试，继续恢复', file=terminal, flush=True)
    for period in ((1, 60) if ok is True else ()):  # 通道删空后测试合法间隔的两个端点
        checks.append(application.frez_obj.minfrez_set_period(ser, oads[0], period, 35040))  # 添加一个对象，写入间隔并回读核对
        print("设置间隔：", period, checks[-1], file=terminal, flush=True)
        for bad in ((0, 61) if checks[-1][0] is True else ()):
            _, note, dar = application.frez_obj.set_minfrez_obj(ser, oads[0], bad, 35040, mod=0)  # 尝试写入0或61，记录拒绝码
            after = application.frez_common.frez_store_read(  # 回读间隔，确认拒写后原值保留
                ser, CURRENT.FREZ_STORE_BLOCK, [CURRENT.MINFREZ_CHANNEL0],
                clamp=CURRENT.FREZ_STORE_CLAMP)
            read_period = (after or {}).get(CURRENT.MINFREZ_CHANNEL0, {}).get('prd')
            checks.append((dar == 3 and read_period == period,
                           (bad, note)))
            print("写间隔：", bad, "DAR：", dar, "写前：", period, "回读：", read_period, "核对：", checks[-1][0], file=terminal, flush=True)
        ok, detail = application.frez_obj.minfrez_clear_channel(ser, [oads[0]])  # 删除测试对象，让下次配置从空通道开始
        checks.append((ok, detail))
        if ok is not True:
            print('测试对象未删空，跳过剩余间隔配置测试，继续恢复', file=terminal, flush=True)
            break
    for bad in ((0, 61) if ok is True else ()):  # 空通道验证越界拒写，排除已有间隔禁止修改的干扰
        _, note, dar = application.frez_obj.set_minfrez_obj(ser, oads[0], bad, 35040, mod=0)  # 尝试写入0或61，记录拒绝码
        after = application.frez_common.frez_store_read(  # 回读间隔，确认拒写后原值保留
            ser, CURRENT.FREZ_STORE_BLOCK, [CURRENT.MINFREZ_CHANNEL0],
            clamp=CURRENT.FREZ_STORE_CLAMP)
        read_period = (after or {}).get(CURRENT.MINFREZ_CHANNEL0, {}).get('prd')
        checks.append((dar == 3 and read_period == 0, (bad, note)))
        print('空通道写间隔：', bad, 'DAR：', dar, '回读：', read_period, '核对：', checks[-1][0], file=terminal, flush=True)

    ok, detail = application.frez_obj.minfrez_restore_channel(ser, 15, 35040)  # 恢复默认18项对象、15分钟间隔和35040条深度
    print("恢复配置：", ok, detail, file=terminal, flush=True)
    checks.append((ok, detail))
    restored = meter.restore_safely(state, chips=('计量芯',))
    print('恢复状态：', restored, file=terminal, flush=True)
    checks.append((bool(restored) and all(item[1] for item in restored), '恢复表钟'))
    meter.close()  # 释放串口
    for ok, detail in checks:
        print(ok, detail)
    return all(ok is True for ok, _ in checks)


if __name__ == '__main__':
    terminal = sys.stdout  # 保留终端输出通道，关键值实时显示
    sys.stdout = sys.stderr = open(ROOT / "log" / f"4_2_minute_frez_{datetime.datetime.now():%Y%m%d_%H%M%S}.log", "w", encoding="utf-8", buffering=1)  # 详细输出和异常堆栈写入本次日志
    print("开始4-2测试，详细日志：", sys.stdout.name, file=terminal, flush=True)
    try:
        passed = main()
    except Exception as exc:
        print('测试退出：', type(exc).__name__, str(exc), file=terminal, flush=True)
        raise
    print('测试全部通过' if passed else '测试结束：存在失败或未完成的检查，详细信息见日志', file=terminal, flush=True)

