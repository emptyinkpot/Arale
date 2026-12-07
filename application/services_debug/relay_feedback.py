"""5-11：在反馈采样入口注入单次输入，保留固件的历史累积和事件检测。"""
from common import runlog
import time

from swdbg import breakpoint


SAMPLE_POINT = ('line', 'TaskRelay.c', 409)
DETECTED_POINT = ('line', 'TaskRelay.c', 533)
INJECT_ALLOW = ('g_RelayCnt', 'g_CompFlg[5]')
FIELDS = ('g_MeterTime', 'g_RelayCmd[0]', 'g_RelayCnt', 'g_RelayFlg',
          'g_RelaySta', 'g_FailStat[0]', 'g_CompFlg[2]', 'g_CompFlg[3]',
          'TAB_MeterSty.rlychk', 'TAB_Function.againrcd')


def sample_feedback(session, phases):
    """逐次强制反馈输入；返回每次检测前后现场，不输出测试判定。

    phases为(反馈是否导通, 采样次数)序列，阶段之间保持断点连续。
    True 模拟导通计数充足；False 模拟无导通脉冲。
    不修改命令、历史位、故障状态、电压许可或记录内容。
    次数代表采样次数；停核耗时和主机耗时均不能直接作为5秒判据。
    撤点后恢复真实采样，后续串口读数可能已经包含自然恢复事件。
    """
    sample_bp, _ = breakpoint.to_bpno(session, SAMPLE_POINT)
    detected_bp = None
    rows = []
    try:
        detected_bp, _ = breakpoint.to_bpno(session, DETECTED_POINT)
        session.ensure_running()
        for phase, (closed, samples) in enumerate(phases, 1):
            for index in range(1, samples + 1):
                hit, before = session.wait_break(sample_bp, timeout=15, vars=FIELDS)
                if hit is None:
                    raise RuntimeError('反馈采样入口未命中，第%d次' % index)
                started = time.monotonic()
                injections = [session.inject('g_CompFlg[5]', 'g_CompFlg[5] & ~1'),
                              # 当前工程 UserCfg.h：C_SysTick=64Hz。
                              session.inject('g_RelayCnt', '64' if closed else '0')]
                session.resume(settle=False)
                hit, after = session.wait_break(detected_bp, timeout=3, vars=FIELDS)
                if hit is None:
                    raise RuntimeError('误动作检测出口未命中，第%d次' % index)
                row = dict(phase=phase, sample=index, feedback_closed=closed, before=before,
                           after=after, injections=injections,
                           host_elapsed=time.monotonic() - started)
                rows.append(row)
                runlog.emit("text", '反馈采样：%r' % row, channel='A')
                session.resume(settle=False)
    finally:
        session.ensure_stopped()
        session._drop_bp(sample_bp)
        if detected_bp is not None:
            session._drop_bp(detected_bp)
        session.ensure_running()
    return rows
