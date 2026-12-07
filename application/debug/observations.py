"""调试触发和观测结果整理。"""
from common import runlog
from swdbg import breakpoint

def direct_trigger(bpno, fn, *a, **kw):
    """执行触发动作，返回动作结果、异常和空调试观测。"""
    kw.pop("timeout", None)
    for k in [k for k in kw if k.startswith("_")]:
        kw.pop(k)
    try:
        return {"hit": None, "vars": {}, "result": fn(*a, **kw), "error": None, "trigger_alive": False}
    except Exception as exc:
        return {"hit": None, "vars": {}, "result": None, "error": exc, "trigger_alive": False}

def report_trigger(tag, r, hit_expected=True):
    """输出一次断点观测，返回命中信息和变量值。"""
    hit, vals = r.get("hit"), r.get("vars") or {}
    if r.get("error") is not None:
        runlog.emit("text", "   == 断点取证 %s: FAIL(触发动作自己报错: %s)" % (tag, r["error"]), channel='A')
        return None, vals
    if hit is None:
        runlog.emit("text", "   == 断点取证 %s: %s%s" % (tag, "TBD(没命中)" if hit_expected else "未命中(期望如此)",
                                       "(触发线程仍在跑)" if r.get("trigger_alive") else ""), channel='A')
        return None, vals
    body = "  ".join("%s=%s" % (k, v if v is not None else "(该行读不到)") for k, v in vals.items())
    runlog.emit("text", "   == 断点取证 %s: 命中 %s bkpt=%s  |  %s" % (tag, hit.where(), hit.bkptno, body), channel='A')
    return hit, vals

def is_breakpoint(spec):
    """检查规范断点输入，非法输入返回False。"""
    try:
        breakpoint.normalize(spec)
        return True
    except (TypeError, ValueError):
        return False

