# -*- coding: utf-8 -*-
"""双芯时钟采集和拨钟操作；保留电脑请求、应答时间及实读表钟。"""
import time
from datetime import datetime, timedelta

CHIPS = ('管理芯', '计量芯')


def read_clock_sample(meter, chip, *, timeout=6.0):
    started = datetime.now().isoformat(timespec='milliseconds')
    value = meter.read_clock(chip=chip, timeout=timeout)
    ended = datetime.now().isoformat(timespec='milliseconds')
    print('读取表钟：', chip, value, '电脑请求时间：', started,
          '电脑应答时间：', ended, flush=True)
    return datetime.strptime(value, '%Y-%m-%d %H:%M:%S')



def collect_clock_change(meter, offset, *, timeout=6.0, samples=10):
    # 以管理芯为基准写计量芯；两芯实读相同后执行本组偏移。
    print('拨钟采集：设定偏移%+d秒，重新对齐' % offset, flush=True)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        baseline = read_clock_sample(meter, '管理芯', timeout=timeout)
        response = meter.set_clock(str(baseline), chip='计量芯', timeout=timeout)
        print('对齐写入计量芯：', baseline, '设置返回：', response, flush=True)
        managed = read_clock_sample(meter, '管理芯', timeout=timeout)
        measured = read_clock_sample(meter, '计量芯', timeout=timeout)
        print('对齐现场：管理芯=', managed, '计量芯=', measured, flush=True)
        # 按两芯实际读回的时间放行，设置返回码仅记录。
        if managed == measured:
            break
        time.sleep(0.1)
    else:
        print('对齐等待超时，本组未执行偏移：', offset, flush=True)
        return
    target = measured + timedelta(seconds=offset)
    response = meter.set_clock(target.strftime('%Y-%m-%d %H:%M:%S'), chip='计量芯', timeout=timeout)
    print('写入计量芯目标：', target, '设置返回：', response, flush=True)
    time.sleep(1)
    print('拨钟采集：操作后', flush=True)
    # 每组偏移只写一次，随后连续采集十轮两芯表钟。
    for sample in range(1, samples + 1):
        readings = {chip: read_clock_sample(meter, chip, timeout=timeout) for chip in CHIPS}
        difference = (readings['计量芯'] - readings['管理芯']).total_seconds()
        print('偏移采集：设定=%+d秒 轮次=%d 管理芯=%s 计量芯=%s 原始读数差=%+g秒' %
              (offset, sample, readings['管理芯'], readings['计量芯'], difference), flush=True)
