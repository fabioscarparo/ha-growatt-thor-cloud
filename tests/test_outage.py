"""Cloud outages and refused logins: what is kept, and when the password is asked for.

An outage makes the entities unavailable, not the choices behind them: what the user set in
Home Assistant (the plan of the next start, the clock switch) must come back with the
integration, also when it is reloaded, or Home Assistant restarted, before the cloud answers
again. And one failed poll or one refused login is not an outage yet.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.growatt_thor_cloud.api import GrowattThorApiError, GrowattThorAuthError

from .common import call, set_charge_mode, set_connector, setup_integration, state


async def reload_during_outage(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Reload the integration while its entities are unavailable."""
    entry.runtime_data.async_set_update_error(GrowattThorApiError("outage"))
    await hass.async_block_till_done()
    assert state(hass, "sensor", "status").state == "unavailable"
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize("interval", [30, 60, 200, 300, 600])
async def test_one_failed_poll_keeps_data(
    hass: HomeAssistant, mock_api, freezer, interval: int
) -> None:
    """Whatever the polling interval, the entities keep their values through one failed poll."""
    entry = await setup_integration(hass, {"scan_interval": interval})
    mock_api.async_get_connector.side_effect = GrowattThorApiError("timeout")
    freezer.tick(timedelta(seconds=interval + 2))  # Polls run a little late.
    await entry.runtime_data.async_refresh()
    assert state(hass, "sensor", "status").state == "available"


async def test_long_interval_second_failure_is_an_outage(
    hass: HomeAssistant, mock_api, freezer
) -> None:
    """With a 10 minute interval, a second failed poll makes the entities unavailable."""
    entry = await setup_integration(hass, {"scan_interval": 600})
    mock_api.async_get_connector.side_effect = GrowattThorApiError("timeout")
    for expected in ("available", "unavailable"):
        freezer.tick(timedelta(seconds=600))
        await entry.runtime_data.async_refresh()
        assert state(hass, "sensor", "status").state == expected


async def test_clock_switch_survives_reload_during_outage(hass: HomeAssistant, mock_api) -> None:
    """Clock from Home Assistant stays as it was left, on or off."""
    await hass.config.async_set_time_zone("Europe/Rome")
    entry = await setup_integration(hass)
    await call(hass, "switch", "turn_on", "clock_from_ha")
    await reload_during_outage(hass, entry)
    assert state(hass, "switch", "clock_from_ha").state == "on"

    await call(hass, "switch", "turn_off", "clock_from_ha")
    await reload_during_outage(hass, entry)
    assert state(hass, "switch", "clock_from_ha").state == "off"


async def test_choices_survive_reload_during_outage(hass: HomeAssistant, mock_api) -> None:
    """The limit, start and Boost type choices come back with the values next to them."""
    set_charge_mode(mock_api, mode="fast")
    entry = await setup_integration(hass)
    await call(hass, "select", "select_option", "charge_limit", option="energy")
    await call(hass, "select", "select_option", "start_mode", option="every_day")
    await call(hass, "select", "select_option", "boost_type", option="smart")
    await call(hass, "number", "set_value", "limit_energy", value=20)
    await reload_during_outage(hass, entry)
    assert state(hass, "select", "charge_limit").state == "energy"
    assert state(hass, "select", "start_mode").state == "every_day"
    assert state(hass, "select", "boost_type").state == "smart"
    assert float(state(hass, "number", "limit_energy").state) == 20


async def test_password_asked_after_second_refused_login(
    hass: HomeAssistant, mock_api, freezer
) -> None:
    """A first refused login is retried; the second in a row asks for the password."""
    entry = await setup_integration(hass)
    coordinator = entry.runtime_data
    mock_api.async_get_connector.side_effect = GrowattThorAuthError("refused")
    await coordinator.async_refresh()
    assert not hass.config_entries.flow.async_progress()
    assert state(hass, "sensor", "status").state == "available"

    # The polls until the next login fail because it is paused: they do not count.
    mock_api.async_get_connector.side_effect = GrowattThorApiError("Login paused")
    freezer.tick(timedelta(minutes=2))
    await coordinator.async_refresh()
    assert not hass.config_entries.flow.async_progress()

    mock_api.async_get_connector.side_effect = GrowattThorAuthError("refused")
    freezer.tick(timedelta(minutes=5))
    await coordinator.async_refresh()
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]


async def test_refused_login_forgotten_after_success(hass: HomeAssistant, mock_api) -> None:
    """Refused logins with a successful update in between are not in a row."""
    entry = await setup_integration(hass)
    for _ in range(3):
        mock_api.async_get_connector.side_effect = GrowattThorAuthError("refused")
        await entry.runtime_data.async_refresh()
        set_connector(mock_api)
        await entry.runtime_data.async_refresh()
    assert not hass.config_entries.flow.async_progress()
