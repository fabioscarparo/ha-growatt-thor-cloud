"""Charging phases: how many phases a session draws on, for the Power sensor.

Why it is needed
----------------
`/ocpp/charge/info` has no power field, only one `voltage` and one `current`. On a
three-phase charger they are the values of one phase, so the charging power is

    power = phases x voltage x current

The phases in use depend on the car as well as on the charger: a three-phase charger
charging a single-phase car (many plug-in hybrids) uses one phase, and a few cars
charge on two. The charger does not report which.

How it is found
---------------
1. Until a session has been measured, the guess is the number found in the
   charger's last session, else the charger's rating: above 7.4 kW (32 A on one
   phase) a charger is three-phase (`rated_phases`).
2. While a session runs, its `energy` grows at phases x voltage x current. On every
   poll `PhaseTracker` adds up, since the previous poll, the energy the charger
   reports and the energy one phase would give (voltage x current, averaged between
   the two polls, times the time in between). Once the charger has reported
   MIN_ENERGY_KWH, the ratio of the two, rounded to 1, 2 or 3, is the number of
   phases. It is refined on every poll until the session ends.

Intervals longer than MAX_INTERVAL (missed polls, an outage) are left out: the values
at their two ends say little about the time in between.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .const import SESSION_STATES

# Above this rating (kW) a charger is three-phase: 7.4 kW is 32 A on one phase.
THREE_PHASE_ABOVE_KW = 7.4
# Energy to measure before trusting the ratio: about 3 minutes at 11 kW, 8 at 3.7 kW.
# It keeps the rounding of the session energy (0.01 kWh) well below half a phase.
MIN_ENERGY_KWH = 0.5
# Intervals between two polls longer than this are left out (the polling interval
# can be set up to 10 minutes).
MAX_INTERVAL = timedelta(minutes=15)


def rated_phases(rated_kw: float | None) -> int:
    """Phases of a charger from its rating: 3 above 7.4 kW, else (or unknown) 1."""
    return 3 if rated_kw and rated_kw > THREE_PHASE_ABOVE_KW else 1


def _number(value: object) -> float | None:
    """A number the API returns as int, float or text; None if not numeric.

    Same as entity.to_float, which cannot be imported here: entity.py imports the
    coordinator, which imports this module.
    """
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


@dataclass
class PhaseTracker:
    """The phases of one charger's sessions, found from the session energy.

    The coordinator calls `update` with every `/ocpp/charge/info` reply and reads
    `phases` for the Power sensor (see the module docstring).
    """

    # Phases found in the charger's last measured session: the guess for the next one.
    last: int | None = None
    # The session being measured (its transactionId) and its phases once found.
    _transaction: str | None = None
    _found: int | None = None
    # The previous poll of this session: when, session energy (kWh), voltage x current (W).
    _previous: tuple[datetime, float, float] | None = None
    # Over the intervals counted so far: the energy the charger reported, and the
    # energy voltage x current gives (both kWh).
    _reported: float = 0.0
    _one_phase: float = 0.0

    def phases(self, rated_kw: float | None) -> int:
        """This session's phases once measured, else the last session's, else the rating's."""
        return self._found or self.last or rated_phases(rated_kw)

    def update(self, connector: dict[str, Any], now: datetime) -> None:
        """Count the time since the previous poll of the running session."""
        transaction = str(connector.get("transactionId") or "")
        if connector.get("status") not in SESSION_STATES or transaction in ("", "0"):
            self._start(None)  # No session: nothing to measure.
            return
        if transaction != self._transaction:
            self._start(transaction)
        energy = _number(connector.get("energy"))
        voltage = _number(connector.get("voltage"))
        current = _number(connector.get("current"))
        if energy is None or voltage is None or current is None:
            self._previous = None  # A gap: count again from the next complete poll.
            return
        one_phase_power = voltage * current
        if self._previous is not None:
            then, then_energy, then_power = self._previous
            elapsed = now - then
            if energy < then_energy:
                # The session energy went back: start measuring again.
                self._reported = self._one_phase = 0.0
            elif timedelta(0) < elapsed <= MAX_INTERVAL:
                self._reported += energy - then_energy
                hours = elapsed.total_seconds() / 3600
                self._one_phase += (then_power + one_phase_power) / 2 * hours / 1000
        self._previous = (now, energy, one_phase_power)
        if self._reported >= MIN_ENERGY_KWH and self._one_phase > 0:
            self._found = min(3, max(1, round(self._reported / self._one_phase)))
            self.last = self._found

    def _start(self, transaction: str | None) -> None:
        """Forget the measured session and start on `transaction` (None: no session)."""
        self._transaction = transaction
        self._found = None
        self._previous = None
        self._reported = self._one_phase = 0.0
