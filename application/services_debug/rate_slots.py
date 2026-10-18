"""Composite rate-slot collection service."""

from application.result import recorded
from application.services.rates import snapshot_rate_config
from .compose import collect_with_debug


@recorded
def collect_rate_slots(meter, *, debug=None, variables=(), symbols=(),
                       full_slots=False, full_period_count=None,
                       timeout=3.0, quiet=False):
    """Collect rate configuration and optional white-box observations.

    Rate configuration remains implemented by ``application.services``.
    This function only composes it with GDB observations and returns one
    collection, so a 3-1 workflow can call a single application entry point.
    """
    def read_rates(current_meter, *, quiet=False):
        return snapshot_rate_config(
            current_meter,
            full_slots=full_slots,
            full_period_count=full_period_count,
            timeout=timeout,
            quiet=quiet,
        )

    return collect_with_debug(
        read_rates,
        meter,
        debug=debug,
        variables=variables,
        symbols=symbols,
        quiet=quiet,
    )


__all__ = ["collect_rate_slots"]
