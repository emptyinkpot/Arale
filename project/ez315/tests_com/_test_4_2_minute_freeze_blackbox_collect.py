# -*- coding: utf-8 -*-
"""4-2 分钟冻结：仅采集实际应答和数据，不生成测试结论。"""
import datetime
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from application import operations as app_ops, meter as app_clocks, freezes as app_freezes
from application import services as app_flows
from application.meter import Meter
from application.freezes import set_minute_period
from application.objects import FREEZE_SUBCLASS_MINUTE
from common import runlog

MINUTE_SUBCLASS = FREEZE_SUBCLASS_MINUTE
CHANNEL = 0
PERIODS = (1, 60, 15)
BATCH_SIZE = 3
# 本项目采集目录：电量索引01为总槽，配置、当前读取和冻结列选使用同一OAD。
ITEMS = tuple(zip(
    ('00100401', '00200401', '00300401', '00400401',
     '00500401', '00600401', '00700401', '00800401',
     '01100401', '01200401', '02100401', '02200401',
     '20000200', '20010200', '20010400', '20040200', '20050200', '200A0200'),
    ('正向有功', '反向有功', '组合无功1', '组合无功2',
     '第一象限无功', '第二象限无功', '第三象限无功', '第四象限无功',
     '正向基波', '反向基波', '正向谐波', '反向谐波',
     'A相电压', 'A相电流', '零线电流', '有功功率', '无功功率', '功率因数')))
REQUIRED_OADS = tuple(oad for oad, _ in ITEMS)


def total_value(value):
    """数组仅保留首项；空数组及null保留原样。"""
    return value[0] if isinstance(value, list) and value else value


def prepare_items(meter, original):
    """沿用原通道各项深度；缺项沿用首项周期与深度。"""
    rows = channel_rows(original)
    known = {oad: (period, oad, depth) for period, oad, depth in rows}
    missing = [oad for oad in REQUIRED_OADS if oad not in known]
    runlog.emit("text", {'label': '原配置缺少的采集项', 'value': missing}, flush=True, channel='B')
    if not missing:
        return True
    if not rows:
        runlog.emit("text", '停止补配：没有可沿用的原周期和深度', flush=True, channel='B')
        return False
    period, _, depth = rows[0]
    entries = rows + [(period, oad, depth) for oad in missing]
    result = capture('补齐分钟冻结采集项', lambda: app_ops.decoded(app_ops.require(app_flows.observe(app_freezes.write_config(meter, MINUTE_SUBCLASS, entries, channel=CHANNEL, chip='管理芯')))["data"]["readback"]))
    return 'exception' not in result



def capture(label, func, *args, **kwargs):
    """记录实际返回值和异常，不将读取异常转为零。"""
    result = {"label": label,
              "requested_at": datetime.datetime.now().isoformat(timespec="milliseconds")}
    try:
        result["value"] = func(*args, **kwargs)
    except Exception as exc:
        result.update(exception=type(exc).__name__, detail=str(exc))
        if getattr(exc, "dar", None) is not None:
            result["dar"] = exc.dar
    result["answered_at"] = datetime.datetime.now().isoformat(timespec="milliseconds")
    runlog.emit("text", result, flush=True, channel='B')
    return result


def channel_rows(config):
    return [row for row in config if int(row[1][4:6], 16) >> 5 == CHANNEL]


def read_minute_records(meter, oads, positions=(1, 2), label="测试前"):
    batches = []
    # 按原OAD分批读取，每批保留序号和时标，避免将不同记录拼成一条。
    for pos in positions:
        for start in range(0, len(oads), BATCH_SIZE):
            result = capture(f"{label} 分钟冻结位置{pos} 列{start + 1}起", lambda: app_ops.record_value_rows(app_flows.observe(app_freezes.read_record_values(meter, MINUTE_SUBCLASS, oads[start:start + BATCH_SIZE], pos=pos, chip="管理芯"))))
            batches.append((pos, result))
    return batches


def read_current_values(meter, oads, label):
    readings = {}
    for start in range(0, len(oads), BATCH_SIZE):
        result = capture(f"{label} 当前值 列{start + 1}起", lambda: app_ops.value_map(app_flows.observe(app_ops.read_values(meter, oads[start:start + BATCH_SIZE], chip="管理芯"))))
        for oad in oads[start:start + BATCH_SIZE]:
            readings[oad] = dict(result)
    return readings


def next_boundary(clock, period):
    """按表钟当天零点对齐周期，返回严格晚于当前时间的边界。"""
    current = datetime.datetime.strptime(clock, "%Y-%m-%d %H:%M:%S")
    midnight = current.replace(hour=0, minute=0, second=0, microsecond=0)
    minutes = (current - midnight).total_seconds() / 60
    return midnight + datetime.timedelta(minutes=(int(minutes // period) + 1) * period)


def collect_period(meter, period):
    runlog.step(f'分钟冻结周期 {period}min 采集', '配置间隔并跨点 2 次')
    capture(f"设置{period}分钟前配置", lambda: app_ops.decoded(app_flows.observe(app_freezes.read_config(meter, MINUTE_SUBCLASS, chip="管理芯"))))
    configured = capture(f"设置分钟冻结间隔{period}分钟", lambda:
                         app_ops.require(app_flows.observe(set_minute_period(meter, period, channel=CHANNEL))))
    readback = capture(f"回读{period}分钟配置", lambda: app_ops.decoded(app_flows.observe(app_freezes.read_config(meter, MINUTE_SUBCLASS, chip="管理芯"))))
    # 以下条件仅保护后续操作，防止在配置拒绝或回读异常时继续拨钟。
    if "exception" in configured or "exception" in readback:
        runlog.step(f'分钟冻结周期 {period}min 采集', '配置操作异常', status='fail')
        runlog.emit("text", "该周期停止后续采集：配置操作异常", flush=True, channel='B')
        return False
    rows = channel_rows(readback["value"])
    if not rows or any(row[0] != period for row in rows):
        runlog.step(f'分钟冻结周期 {period}min 采集', '实读周期不一致', status='fail')
        runlog.emit("text", "该周期停止后续采集：实读周期与请求不一致", flush=True, channel='B')
        return False
    oads = REQUIRED_OADS
    if period == 15:
        runlog.emit("text", {'label': '15分钟配置容量', 'required_records': 35040,
               'value': rows, 'actual_full_records': None}, flush=True, channel='B')
    for index in range(1, 3):
        pre_cur = read_current_values(meter, oads, f"{period}分钟第{index}次跨界前")
        if index == 1 and period == PERIODS[0]:
            en_vals = [total_value((pre_cur.get(o) or {}).get('value', {}).get(o)) for o in oads[:12]]
            if en_vals and all(str(v) in ('0', '0.0', '0.00', '0.0000', 'None') for v in en_vals):
                warn_msg = "⚠ 当前 12 类基础电量底度均为 0（空载），正/反基波与正谐波冻结归零缺陷无分辨力"
                runlog.emit("text", warn_msg, flush=True, channel='B')
                runlog.sheet("periods", str(period), {}, preserve_status=True, subtitle=warn_msg)
        clock = None
        for attempt in range(3):  # 读计量芯表钟偶发透传超时重试
            clock = capture("读取计量芯表钟用于计算边界", lambda: app_ops.decoded(app_flows.observe(app_clocks.read_clock(meter, chip="计量芯"))))
            if "exception" not in clock and clock.get("value"):
                break
            if attempt < 2:
                time.sleep(0.3)
        if "exception" in clock or not clock.get("value"):
            runlog.step(f'分钟冻结周期 {period}min 采集', '表钟读取异常', status='fail')
            return False
        target = next_boundary(clock["value"], period)
        crossed = capture(f"{period}分钟第{index}次跨界", lambda: app_ops.require(app_flows.observe(app_flows.cross_time(meter, target, before=10, after=5, chip="计量芯", read_chips=("计量芯", "管理芯"))))["data"])
        if "exception" in crossed:
            runlog.step(f'分钟冻结周期 {period}min 采集', '跨点异常', status='fail')
            return False
        time.sleep(3)
        label = f"{period}分钟第{index}次冻结"
        current = read_current_values(meter, oads, label)
        batches = read_minute_records(meter, oads, label=label)
        for pos, batch in batches:
            if pos != 1 or not isinstance(batch.get('value'), list):
                continue
            for record in batch['value']:
                for oad, frozen in record['values'].items():
                    source = current[oad]
                    data = source.get('value', {})
                    row = dict(period=period, trigger=index,
                               boundary=target.strftime('%Y-%m-%d %H:%M:%S'),
                               clock_evidence=crossed['value'],
                               seq=record['seq'], stamp=record['stamp'],
                               oad=oad, name=dict(ITEMS)[oad],
                               unit=('kvarh' if oad[:4] in ('0030', '0040', '0050', '0060', '0070', '0080')
                                     else 'kWh' if oad[:2] in ('00', '01', '02')
                                     else {'20000200': 'V', '20010200': 'A', '20010400': 'A',
                                           '20040200': 'W', '20050200': 'var', '200A0200': '1'}[oad]),
                               slot='总槽' if oad[:2] in ('00', '01', '02') else '测量值',
                               current_requested_at=source['requested_at'],
                               current_answered_at=source['answered_at'],
                               frozen_requested_at=batch['requested_at'],
                               frozen_answered_at=batch['answered_at'],
                               frozen=total_value(frozen))
                    if oad in data:
                        row['current'] = total_value(data[oad])
                    else:
                        row['current_error'] = source
                    runlog.emit("text", {'label': '冻结采集数据', **row}, flush=True, channel='B')
    runlog.step(f'分钟冻结周期 {period}min 采集', '完成', status='ok')
    return True


def probe_interval_boundary(meter, period):
    """直接发送边界周期，记录电表应答和回读，再恢复到15分钟。"""
    runlog.step(f'探测异常分钟间隔 ({period}min)', '写配置并回读确认')
    current = capture(f"设置{period}分钟前读取分钟冻结配置",
                      lambda: app_ops.decoded(app_flows.observe(
                          app_freezes.read_config(meter, MINUTE_SUBCLASS, chip="管理芯"))))
    if "exception" in current or not isinstance(current.get("value"), list):
        runlog.emit("text", f"停止{period}分钟边界尝试：未取得可用配置", flush=True, channel='B')
        return

    rows = channel_rows(current["value"])
    if not rows:
        runlog.emit("text", f"停止{period}分钟边界尝试：0号通道没有配置项", flush=True, channel='B')
        return

    entries = [(period, oad, depth) for _, oad, depth in rows]
    capture(f"尝试写入{period}分钟间隔并记录电表应答", lambda:
            app_flows.observe(app_freezes.write_config(
                meter, MINUTE_SUBCLASS, entries, channel=CHANNEL, chip="管理芯")))
    capture(f"回读{period}分钟尝试后的配置", lambda:
            app_ops.decoded(app_flows.observe(
                app_freezes.read_config(meter, MINUTE_SUBCLASS, chip="管理芯"))))
    capture("边界尝试后恢复15分钟间隔", lambda:
            app_flows.observe(set_minute_period(meter, 15, channel=CHANNEL)))
    capture("回读边界尝试后的15分钟配置", lambda:
            app_ops.decoded(app_flows.observe(
                app_freezes.read_config(meter, MINUTE_SUBCLASS, chip="管理芯"))))
    runlog.step(f'探测异常分钟间隔 ({period}min)', '完成', status='ok')


def main():
    def collect(log):
        runlog.emit("text", "详细日志：", log, flush=True, channel='B')
        runlog.emit("text", "修改配置会清空分钟冻结历史，恢复配置无法恢复旧记录。", flush=True, channel='B')
        had_error = False
        with Meter() as meter:
            state = None
            entered = False
            try:
                entry = capture("进入厂内模式", lambda: app_ops.decoded(app_flows.observe(meter.enter_factory())))
                entered = entry.get("value") is True
                if not entered:
                    return 1
                saved = capture("保存原分钟冻结配置和计量芯表钟", lambda: app_ops.require(app_flows.observe(app_flows.snapshot_state(meter, chips=("计量芯",), freezes=(("管理芯", MINUTE_SUBCLASS),))))["data"])  # 管理芯表钟只随计量芯同步，不直接写管理芯避免 DAR=255
                state = saved.get("value")
                if state is None:
                    return 1
                original = next(row['entries'] for row in state['freezes']
                                if row['chip'] == '管理芯' and row['subclass'] == MINUTE_SUBCLASS)
                runlog.emit("text", "原管理芯分钟冻结配置：", original, flush=True, channel='B')
                capture("原计量芯分钟冻结配置", lambda: app_ops.decoded(app_flows.observe(app_freezes.read_config(meter, MINUTE_SUBCLASS, chip="计量芯"))))
                rows = channel_rows(original)
                if not rows:
                    runlog.emit("text", "停止修改：指定通道没有原配置", flush=True, channel='B')
                    return 1
                runlog.step('读取测试前分钟冻结记录并补齐采集项', f'通道 {CHANNEL}')
                read_minute_records(meter, tuple(row[1] for row in rows))
                runlog.emit("text", '出厂默认15分钟、实际存满35040条：本次未采集。', flush=True, channel='B')
                if not prepare_items(meter, original):
                    runlog.step('读取测试前分钟冻结记录并补齐采集项', '补配失败', status='fail')
                    return 1
                runlog.step('读取测试前分钟冻结记录并补齐采集项', '完成', status='ok')
                for period in PERIODS:
                    if not collect_period(meter, period):
                        had_error = True
                for period in (0, 61):
                    probe_interval_boundary(meter, period)
            finally:
                if state is not None:
                    capture("恢复原配置和两芯表钟", lambda: app_ops.require(app_flows.observe(app_flows.restore_state(meter, state)))["data"])
                    capture("恢复后管理芯分钟冻结配置", lambda: app_ops.decoded(app_flows.observe(app_freezes.read_config(meter, MINUTE_SUBCLASS, chip="管理芯"))))
                    for chip in ("计量芯", "管理芯"):
                        capture(f"{chip}恢复后表钟", lambda: app_ops.decoded(app_flows.observe(app_clocks.read_clock(meter, chip=chip))))
                if entered:
                    capture("退出厂内模式", lambda: app_ops.decoded(app_flows.observe(meter.exit_factory())))
        return 1 if had_error else 0
    return runlog.execute(
        "4_2_minute_freeze_blackbox_collect", collect,
        logdir=str(Path(__file__).resolve().parent / "log"))


if __name__ == "__main__":
    raise SystemExit(main() or 0)

