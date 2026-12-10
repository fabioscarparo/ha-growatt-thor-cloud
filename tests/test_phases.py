"""Charging phases: the rating's guess, and the phases measured from the session energy."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from homeassistant.core import HomeAssistant

from custom_components.growatt_thor_cloud.phases import PhaseTracker, rated_phases

from .common import set_charging, set_config, setup_integration, state

T0 = datetime(2026, 12, 10, 20, 0, tzinfo=UTC)


def charge(
    tracker: PhaseTracker,
    *,
    phases: int,
    until: int,
    since: int = 0,
    voltage: float = 230.0,
    current: float = 16.0,
    transaction: int = 1,
    start: datetime = T0,
) -> None:
    """Poll a session once a minute, from minute `since` to `until` after `start`.

    The car draws `phases` x V x I; the session energy is rounded to 0.01 kWh, as the
    charger reports it.
    """
    for minute in range(since, until + 1):
        connector = {
            "status": "Charging",
            "transactionId": transaction,
            "voltage": voltage,
            "current": current,
            "energy": round(minute * phases * voltage * current / 60_000, 2),
        }
        tracker.update(connector, start + timedelta(minutes=minute))


@pytest.mark.parametrize(
    ("rated_kw", "phases"),
    [(None, 1), (0, 1), (3.6, 1), (7.0, 1), (7.4, 1), (11.0, 3), (22.0, 3)],
)
def test_rated_phases(rated_kw: float | None, phases: int) -> None:
    """Above 7.4 kW a charger is three-phase; unknown ratings count as single-phase."""
    assert rated_phases(rated_kw) == phases


@pytest.mark.parametrize("phases", [1, 2, 3])
def test_phases_found_from_session_energy(phases: int) -> None:
    """Without a rating, the ratio of energy to V x I finds 1, 2 or 3 phases."""
    tracker = PhaseTracker()
    charge(tracker, phases=phases, until=12)
    assert tracker.phases(None) == phases


def test_three_phase_car_as_reported() -> None:
    """225 V, 15.87 A on three phases: one phase until 0.5 kWh is measured, then three."""
    tracker = PhaseTracker()
    charge(tracker, phases=3, until=2, voltage=225.0, current=15.87)
    assert tracker.phases(None) == 1  # 0.36 kWh so far: the guess still holds.
    charge(tracker, phases=3, since=3, until=4, voltage=225.0, current=15.87)
    assert tracker.phases(None) == 3


def test_single_phase_car_on_three_phase_charger() -> None:
    """An 11 kW charger starts on three phases and follows a single-phase car once measured."""
    tracker = PhaseTracker()
    assert tracker.phases(11.0) == 3
    charge(tracker, phases=1, until=10)
    assert tracker.phases(11.0) == 1


def test_last_session_is_the_next_guess() -> None:
    """The phases found in a session are the guess for the next one, also while idle."""
    tracker = PhaseTracker()
    charge(tracker, phases=1, until=10)
    tracker.update({"status": "Available", "transactionId": 0}, T0 + timedelta(minutes=11))
    assert tracker.phases(11.0) == 1

    later = T0 + timedelta(hours=2)
    charge(tracker, phases=3, until=1, transaction=2, start=later)
    assert tracker.phases(11.0) == 1  # Not measured yet: the last session's value.
    charge(tracker, phases=3, since=2, until=6, transaction=2, start=later)
    assert tracker.phases(11.0) == 3


def test_long_intervals_are_left_out() -> None:
    """Energy across a gap longer than 15 minutes is not counted."""
    tracker = PhaseTracker()
    connector = {"status": "Charging", "transactionId": 1, "voltage": 230, "current": 16}
    tracker.update({**connector, "energy": 0}, T0)
    tracker.update({**connector, "energy": 3.0}, T0 + timedelta(minutes=20))
    assert tracker.phases(None) == 1  # 3 kWh in 20 min at 3.7 kW would read as 2 phases.


async def test_power_of_a_three_phase_charger(hass: HomeAssistant, mock_api) -> None:
    """An 11 kW charger shows three times V x I before anything is measured."""
    set_config(mock_api, power=11000)
    set_charging(mock_api, voltage=230, current=16)
    await setup_integration(hass)
    power = state(hass, "sensor", "power")
    assert power.state == "11040.0"
    assert power.attributes["phases"] == 3


async def test_power_follows_the_measured_phases(
    hass: HomeAssistant, mock_api, freezer
) -> None:
    """A single-phase car on an 11 kW charger: the power drops to V x I once measured."""
    freezer.move_to(T0)
    set_config(mock_api, power=11000)
    set_charging(mock_api, voltage=230, current=16, energy=0)
    entry = await setup_integration(hass)
    coordinator = entry.runtime_data
    assert state(hass, "sensor", "power").state == "11040.0"

    for minute in range(1, 11):
        set_charging(mock_api, voltage=230, current=16, energy=round(minute * 3.68 / 60, 2))
        freezer.tick(timedelta(minutes=1))
        await coordinator.async_refresh()
    power = state(hass, "sensor", "power")
    assert power.state == "3680.0"
    assert power.attributes["phases"] == 1
