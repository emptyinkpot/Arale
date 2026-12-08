"""4-1 瞬时冻结：采集配置、当前值及四次触发记录，不作功能判定。"""
import datetime
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from application import operations as app_ops, meter as app_clocks, freezes as app_freezes, energy as app_energy
from application import services as app_flows
from application.meter import Meter
from application.freezes import trigger_instant
from application.objects import FREEZE_SUBCLASS_IMMEDIATE
from common import runlog

TRIGGERS = 4  # 采集四次触发，观察最近三条的轮换
TRIGGER_INTERVAL = 60.0  # 上次动作应答后至少等待60秒再触发
WRITE_SETTLE = 3.0  # 动作应答后等待写入，再读取记录
BATCH_SIZE = 3  # 每批独立保存序号、时标和数据


def capture(label, func, *args, **kwargs):
    result = {"label": label, "requested_at": datetime.datetime.now().isoformat(timespec="milliseconds")}
    try:
        result["value"] = func(*args, **kwargs)
    except Exception as exc:
        result.update(exception=type(exc).__name__, detail=str(exc))
    result["answered_at"] = datetime.datetime.now().isoformat(timespec="milliseconds")
    runlog.emit("text", result, flush=True, channel='B')
    return result


def print_slots(stage, result, *, records=False):
    """展开实表返回的数组；不补齐槽位，不将null或错误改成零。"""
    if "value" not in result:
        return
    groups = result["value"] if records else [{"values": result["value"]}]
    for group in groups:
        for oad, value in group["values"].items():
            energy = int(oad[:4], 16) < 0x1000
            if energy and isinstance(value, dict) and "slots" in value:
                items = [(item["index"], item["name"], item["value"]) for item in value["slots"]]
            else:
                items = [(index, app_energy.slot_name(index) if index else "整体返回", actual)
                         for index, actual in (enumerate(value, 1) if energy and isinstance(value, list)
                                               else [(int(oad[-2:], 16) if energy else None, value)])]
            for index, slot, actual in items:
                runlog.emit("text", {"label": stage, "oad": oad, "slot": slot if energy else "测量量",
                       "seq": group.get("seq"), "stamp": group.get("stamp"),
                       "requested_at": result["requested_at"], "answered_at": result["answered_at"],
                       "value": actual}, flush=True, channel='B')


def read_current(meter, columns, stage):
    for start in range(0, len(columns), BATCH_SIZE):
        result = capture(f"{stage} 当前值 列{start + 1}起", lambda: app_ops.value_map(app_flows.observe(app_ops.read_values(meter, columns[start:start + BATCH_SIZE], chip="管理芯"))))
        print_slots(stage + " 当前值槽位", result)


def read_positions(meter, stage):
    for pos in range(1, 5):
        result = capture(
            f"{stage} 瞬时冻结第{pos}条完整记录",
            app_flows.read_freeze_all_data,
            meter, FREEZE_SUBCLASS_IMMEDIATE, position=pos, chip="管理芯",
        )
        collection = result.get("value")
        if not isinstance(collection, dict):
            continue
        # 完整Collection已保存；此处只展开数据方便查阅，不作测试判定。
        for record in collection["data"]["records"]:
            values = {oad: item if "slots" in item else item["value"]
                      for oad, item in record["values"].items()}
            projection = dict(result, value=[dict(
                seq=record["sequence"], stamp=record["stamp"], values=values)])
            print_slots(f"{stage} 瞬时冻结第{pos}条槽位", projection, records=True)


def collect(meter, columns):
    runlog.step('读取触发前表钟与历史瞬时冻结', '位置 1..4')
    capture("触发前管理芯表钟", lambda: app_ops.decoded(app_flows.observe(app_clocks.read_clock(meter, chip="管理芯"))))
    read_positions(meter, "触发前")
    runlog.step('读取触发前表钟与历史瞬时冻结', '完成', status='ok')
    next_trigger = None
    for number in range(1, TRIGGERS + 1):
        if next_trigger is not None:
            remaining = next_trigger - time.monotonic()
            if remaining > 0:
                runlog.step(f'等待第 {number}/{TRIGGERS} 次触发间隔', f'{remaining:.0f}s')
                runlog.emit("text", {"label": "等待下次触发", "seconds": remaining}, flush=True, channel='B')
                while remaining > 0:
                    time.sleep(min(remaining, 1.0))
                    remaining = next_trigger - time.monotonic()
        stage = f"第{number}次触发"
        runlog.step(f'执行瞬时冻结触发 ({number}/{TRIGGERS})', '50000100')
        # 时钟读取失败时停止发动作，保留已采集的数据。
        clock = capture(stage + "前管理芯表钟", lambda: app_ops.decoded(app_flows.observe(app_clocks.read_clock(meter, chip="管理芯"))))
        if "exception" in clock or clock.get('value') is None:
            runlog.step(f'执行瞬时冻结触发 ({number}/{TRIGGERS})', '表钟读取失败', status='fail')
            return False
        action = capture(stage + "瞬时冻结动作", lambda: app_flows.observe(trigger_instant(
            meter, timetag=(clock['value'], (1, 1)))))
        next_trigger = time.monotonic() + TRIGGER_INTERVAL
        if "exception" in action or app_ops.failed(action['value']) or action['value']['dar'] != 0:
            runlog.step(f'执行瞬时冻结触发 ({number}/{TRIGGERS})', '动作未返回 DAR=0', status='fail')
            return False
        # 与新表格一致，每次触发后采集一次当前值；时间随实际请求记录。
        read_current(meter, columns, stage + "后")
        time.sleep(WRITE_SETTLE)
        capture(stage + "后管理芯表钟", lambda: app_ops.decoded(app_flows.observe(app_clocks.read_clock(meter, chip="管理芯"))))
        read_positions(meter, stage + "后")
        runlog.step(f'执行瞬时冻结触发 ({number}/{TRIGGERS})', '完成', status='ok')
    return True


def main():
    with runlog.execute("4_1_immediate_freeze_com", logdir=str(Path(__file__).resolve().parent / "log")) as log:
        runlog.emit("text", "详细日志：", log, flush=True, channel='B')
        runlog.emit("text", "保留原瞬时冻结配置；自然等待，四次触发间隔至少60秒；不修改表钟。", flush=True, channel='B')
        with Meter() as meter:
            entered = False
            try:
                entered = capture("进入厂内模式", lambda: app_ops.decoded(app_flows.observe(meter.enter_factory()))).get("value") is True
                if not entered:
                    return 1
                runlog.step('读取瞬时冻结关联配置', '50000300')
                config = capture("原瞬时冻结配置", lambda: app_ops.decoded(app_flows.observe(app_freezes.read_config(meter, FREEZE_SUBCLASS_IMMEDIATE))))
                if "exception" in config:
                    runlog.step('读取瞬时冻结关联配置', '读取异常', status='fail')
                    return 1
                columns = tuple(dict.fromkeys(oad for _, oad, _ in config["value"]))
                if not columns:
                    runlog.step('读取瞬时冻结关联配置', '配置为空', status='fail')
                    runlog.emit("text", "未读到关联对象配置，停止触发。", flush=True, channel='B')
                    return 1
                runlog.step('读取瞬时冻结关联配置', f'共 {len(columns)} 项对象', status='ok')
                runlog.emit("text", {"label": "本轮采集对象OAD", "value": columns}, flush=True, channel='B')
                return 0 if collect(meter, columns) else 1
            finally:
                if entered:
                    capture("结束时瞬时冻结配置", lambda: app_ops.decoded(app_flows.observe(app_freezes.read_config(meter, FREEZE_SUBCLASS_IMMEDIATE))))
                    capture("退出厂内模式", lambda: app_ops.decoded(app_flows.observe(meter.exit_factory())))


if __name__ == "__main__":
    raise SystemExit(main() or 0)
