"""Generic composition of a meter service and optional debug observations."""

from application import operations as op
from application.result import recorded


@recorded
def collect_with_debug(meter_call, meter, *, debug=None, variables=(),
                       symbols=(), quiet=False):
    """Run one meter service and collect named GDB/SWD observations.

    ``meter_call`` is an existing application service function.  The service
    result and all observations are returned together; no pass/fail decision
    is made here.  A missing debug session is represented explicitly as
    ``debug=None`` so black-box runs retain their normal behavior.
    """
    meter_result = meter_call(meter, quiet=quiet)
    data = {"meter": meter_result, "debug": {"variables": None, "symbols": None}}
    steps = list(meter_result.get("steps", [])) if isinstance(meter_result, dict) else [meter_result]
    if debug is None:
        data["debug"] = {"variables": None, "symbols": None,
                          "skipped": "没有提供白盒会话"}
        return op.collection(data, steps)
    if variables:
        data["debug"]["variables"] = debug.read_vars(list(variables))
    if symbols:
        data["debug"]["symbols"] = {
            name: debug.read_symbol(name, size=size)
            for name, size in symbols
        }
    return op.collection(data, steps)
