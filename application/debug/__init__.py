"""Reusable white-box debug operations.

This package owns the application-facing GDB/SWD boundary.  The actual
probe, GDB/MI and target protocol implementations remain in ``src/swdbg``.
"""

from .gdb import (
    GdbSession,
    open_gdb,
)
from .swd import SwdProbe, open_swd

__all__ = [
    "GdbSession",
    "SwdProbe",
    "open_gdb",
    "open_swd",
]
