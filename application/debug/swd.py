"""Application-facing SWD read operations."""

from swdbg.probe import Probe


class SwdProbe:
    """Thin facade over the existing non-halting SWD probe session."""

    def __init__(self, *, out, **kwargs):
        self.out = out
        self.raw = Probe(**kwargs)

    def __enter__(self):
        self.raw.open()
        return self

    def __exit__(self, exc_type, exc, tb):
        return self.raw.__exit__(exc_type, exc, tb)

    def close(self):
        return self.raw.close()

    def read(self, address, size):
        return self.raw.read_abs(address, size)

    def read_symbol(self, name, size=None):
        return self.raw.read_symbol(name, self.out, size=size)

    def read_many(self, blocks):
        return self.raw.read_many(blocks)

    def read_stable(self, address, size, tries=3, gap=0.02):
        return self.raw.read_stable(address, size, tries=tries, gap=gap)

    def halted(self):
        return self.raw.halted()


def open_swd(*, out, **kwargs):
    """Return an application SWD context manager."""
    return SwdProbe(out=out, **kwargs)


__all__ = ["SwdProbe", "open_swd"]
