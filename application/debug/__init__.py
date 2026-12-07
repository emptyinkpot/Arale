"""Reusable white-box debug operations.

This package owns the application-facing GDB/SWD boundary.  The actual
probe, GDB/MI and target protocol implementations remain in ``src/swdbg``.
"""

from .compose import collect_with_debug
from .gdb import (
    GdbSession,
    open_gdb,
)
from .swd import SwdProbe, open_swd

__all__ = [
    "GdbSession",
    "SwdProbe",
    "collect_with_debug",
    "open_gdb",
    "open_swd",
]
