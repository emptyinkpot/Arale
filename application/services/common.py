"""复合业务服务使用的时间与结果辅助函数。"""
from common import runlog
from datetime import datetime


def _date(value):
    return datetime.strptime(value, '%Y-%m-%d %H:%M:%S') if isinstance(value, str) else value


def observe(result):
    """脚本投影前记录完整结果。"""
    runlog.emit("text", '服务证据：', result, flush=True, channel='A')
    return result
