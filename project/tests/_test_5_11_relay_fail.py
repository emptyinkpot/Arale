"""5-11 混测：698发送命令、读取事件，SWD逐次模拟反馈异常。

不预填历史采样，不修改电压许可或故障状态，不直接调用事件保存函数。
采样次数不等于准确秒数；每次保留表内时间及检测前后状态。
"""
from common import runlog

from application import events, execution, meter as meter_operations, objects, operations
from application import services
from application.services_debug import relay_feedback
from project import CURRENT
from swdbg import breakpoint, gdbinit


SHORT_SAMPLES = 3
LONG_SAMPLES = 8
RECOVERY_SAMPLES = 6
CAPACITY_ROUNDS = 11


def part_relayfail(ctx):
    ctx.session()
    if ctx.g is None:
        raise execution.Stop('本流程需要SWD逐次模拟反馈，本次没有调试会话')
    gdbinit.build(ctx.g)
    meter = ctx.meter

    def log(name, value):
        runlog.emit('text', '%s：%r' % (name, value), channel='B')
        return value

    def records(name):
        return log(name, events.read_event_snapshot(
            meter, objects.EVENT_CODE_RELAY_MALFUNCTION, positions=10))

    def action_tag():
        return services.read_timetag(meter)['data']

    def feedback(name, closed, samples):
        log(name, relay_feedback.sample_feedback(ctx.g, [(closed, samples)]))

    log('进入厂内', meter.enter_factory())
    try:
        log('解除保电', operations.operation(
            meter, 'action', '80018000', timetag=action_tag()))
        records('测试前事件次数与最近10条记录')
        for closed, direction in ((True, '合闸'), (False, '拉闸')):
            log('发送%s命令' % direction, meter_operations.operate_relay(
                meter, closed, timetag=action_tag()))
            feedback('%s方向建立一致反馈' % direction, closed, RECOVERY_SAMPLES)
            records('%s方向起始记录' % direction)

            log('%s方向短暂异常及连续恢复采样' % direction,
                relay_feedback.sample_feedback(ctx.g, [
                    (not closed, SHORT_SAMPLES), (closed, RECOVERY_SAMPLES)]))
            records('%s方向短暂异常及恢复后记录' % direction)

            feedback('%s方向持续异常，8次采样' % direction,
                     not closed, LONG_SAMPLES)
            records('%s方向持续异常后记录（撤点后真实反馈已恢复采样）' % direction)
            feedback('%s方向恢复一致反馈' % direction, closed, RECOVERY_SAMPLES)
            records('%s方向恢复后记录' % direction)

        # 合闸方向用于连续采集；保留真实againrcd及限次状态，拒记同样记录。
        log('容量采集前发送合闸命令', meter_operations.operate_relay(
            meter, True, timetag=action_tag()))
        feedback('容量采集前建立一致反馈', True, RECOVERY_SAMPLES)
        records('连续11次采集前记录')
        for index in range(1, CAPACITY_ROUNDS + 1):
            log('第%d次异常及连续恢复采样' % index,
                relay_feedback.sample_feedback(ctx.g, [
                    (False, LONG_SAMPLES), (True, RECOVERY_SAMPLES)]))
            records('第%d次异常及恢复后的最近10条记录' % index)
    finally:
        log('退出厂内', meter.exit_factory())
    ctx.J.note('仅采集数据，不自动判定；逐次现场含g_MeterTime、历史位、故障状态及电压许可。')
    ctx.J.note('断点影响走时，3次/8次采样不能直接证明3秒/8秒；精确5秒边界未验证。')
    ctx.J.note('保留固件againrcd和故障限次，11次为尝试次数，实际新增数量以698记录为准。')
    ctx.J.note('撤除采样断点后，真实反馈可能使事件恢复；串口读取前已可能产生结束时间。')


if __name__ == '__main__':
    raise SystemExit(execution.run_subitem(
        '5-11 负荷开关误动作逐次反馈混测采集', lambda: {},
        name='5_11_relay_fail', parts=[('5-11', part_relayfail)],
        gdb=breakpoint,
        session_kw=dict(out=CURRENT.OUT_PATH, watchdog=CURRENT.IWDT_SERV,
                        inject_allow=relay_feedback.INJECT_ALLOW)))
