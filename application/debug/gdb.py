"""Application-facing GDB helpers.

Parsing stays in ``common.gdbvalue`` because it is independent of a meter
service and can be reused by scripts and debug sessions.  Session lifecycle
and target access stay in ``swdbg.breakpoint``.  This module gives application
code one stable import path without reimplementing GDB/MI.
"""

from swdbg.breakpoint import GdbError, Session


class GdbSession:
    """Small application facade over :class:`swdbg.breakpoint.Session`.

    The facade only forwards operations that already exist in the lower layer.
    It keeps application services independent from the module layout of
    ``swdbg`` while preserving the lower-level Session object for advanced
    callers through ``raw``.
    """

    def __init__(self, *, out, watchdog=None, inject_allow=(), **kwargs):
        self.raw = Session(out=out, watchdog=watchdog,
                           inject_allow=inject_allow, **kwargs)

    def __enter__(self):
        self.raw.open()
        return self

    def __exit__(self, exc_type, exc, tb):
        return self.raw.__exit__(exc_type, exc, tb)

    def close(self):
        return self.raw.close()

    def set_breakpoint(self, spec):
        return self.raw.set_break(spec)

    def continue_run(self, settle=True):
        return self.raw.go(settle=settle)

    def wait_breakpoint(self, timeout=10.0):
        return self.raw.wait_hit(timeout)

    def resume(self, settle=True):
        return self.raw.resume(settle=settle)

    def read_vars(self, names):
        return self.raw.read_vars(names)

    def read_symbol(self, name, size=None):
        return self.raw.read_symbol(name, size=size)

    def feed_watchdog(self):
        return self.raw.feed_watchdog()

    def inject(self, expression, value):
        return self.raw.inject(expression, value)


def open_gdb(*, out, watchdog=None, inject_allow=(), **kwargs):
    """Return an application GDB context manager.

    No connection is opened until the returned object enters a ``with``
    block, matching the lifecycle of the existing ``swdbg`` session.
    """
    return GdbSession(out=out, watchdog=watchdog,
                      inject_allow=inject_allow, **kwargs)


__all__ = [
    "GdbError",
    "GdbSession",
    "open_gdb",
]
