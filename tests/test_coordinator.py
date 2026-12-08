"""Polling behaviour: rate-limit friendliness, stale data, setup retry and options."""

from __future__ import annotations

from datetime import timedelta

import pytest

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.growatt_thor_cloud.api import GrowattThorApiError

from .common import (
    call,
    entity_id,
    set_charging,
    set_config,
    set_connector,
    setup_integration,
    state,
)
from .conftest import CHARGERS, SN


async def test_outage_keeps_data_then_backs_off(hass: HomeAssistant, mock_api, freezer) -> None:
    """Short outages keep the last values; polling slows down and recovers on success."""
    entry = await setup_integration(hass)
    coordinator = entry.runtime_data
    mock_api.async_get_connector.side_effect = GrowattThorApiError("rate limited")

    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert coordinator.update_interval == timedelta(seconds=120)
    assert state(hass, "sensor", "status").state == "available"

    freezer.tick(timedelta(minutes=6))  # Past the grace period.
    await coordinator.async_refresh()
    assert not coordinator.last_update_success
    assert coordinator.update_interval == timedelta(seconds=300)
    assert state(hass, "sensor", "status").state == "unavailable"

    set_connector(mock_api)
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert coordinator.update_interval == timedelta(seconds=60)
    assert state(hass, "sensor", "status").state == "available"


async def test_settings_read_every_five_minutes(hass: HomeAssistant, mock_api, freezer) -> None:
    """Charger list and settings are re-read on a slow timer, not right after a write from HA."""
    entry = await setup_integration(hass)
    coordinator = entry.runtime_data
    assert mock_api.async_get_chargers.await_count == 1
    assert mock_api.async_get_config.await_count == 1

    await coordinator.async_refresh()
    assert mock_api.async_get_chargers.await_count == 1
    assert mock_api.async_get_config.await_count == 1

    freezer.tick(timedelta(minutes=5))
    await coordinator.async_refresh()
    assert mock_api.async_get_chargers.await_count == 2
    assert mock_api.async_get_config.await_count == 2

    # The charger has not applied a write yet: reading now would show the old value.
    await coordinator.async_refresh_after_write()
    await hass.async_block_till_done()
    assert mock_api.async_get_chargers.await_count == 2
    assert mock_api.async_get_config.await_count == 2


async def test_setup_retries_when_cloud_is_down(hass: HomeAssistant, mock_api) -> None:
    """No data at startup: HA retries the setup later instead of failing for good."""
    mock_api.async_get_chargers.side_effect = GrowattThorApiError("timeout")
    entry = await setup_integration(hass)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_options_polling_interval(hass: HomeAssistant, mock_api) -> None:
    """The polling interval is configurable within bounds and applies after reload."""
    entry = await setup_integration(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {"scan_interval": 10}
        )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"scan_interval": 120}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.runtime_data.update_interval == timedelta(seconds=120)


async def test_data_update_does_not_reload(hass: HomeAssistant, mock_api) -> None:
    """A new password reloads through reauth only: no extra reload (and login) here."""
    entry = await setup_integration(hass)
    calls = mock_api.async_get_chargers.await_count
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "password_hash": "new-hash"}
    )
    await hass.async_block_till_done()
    assert mock_api.async_get_chargers.await_count == calls


async def test_entry_without_serial_is_skipped(hass: HomeAssistant, mock_api) -> None:
    """A malformed charger entry does not break the whole update."""
    mock_api.async_get_chargers.return_value = [
        {"name": "broken"},
        *mock_api.async_get_chargers.return_value,
    ]
    entry = await setup_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert state(hass, "sensor", "status").state == "available"


async def test_start_stop_do_not_reread_settings(hass: HomeAssistant, mock_api) -> None:
    """Start and stop only change the session, so settings are not fetched again."""
    set_charging(mock_api)
    await setup_integration(hass)
    await call(hass, "switch", "turn_on", "charging")
    await call(hass, "switch", "turn_off", "charging")
    await hass.async_block_till_done()
    assert mock_api.async_get_config.await_count == 1


async def test_reservation_list_failure_is_not_fatal(hass: HomeAssistant, mock_api) -> None:
    """The reservation list is secondary: its failure keeps the rest of the data."""
    mock_api.async_get_reservations.side_effect = GrowattThorApiError("code 1")
    entry = await setup_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert state(hass, "sensor", "status").state == "available"
    assert state(hass, "button", "cancel_reservation").state == "unavailable"


async def test_history_failure_is_not_fatal(hass: HomeAssistant, mock_api) -> None:
    """The charge history is secondary too: its failure keeps the rest of the data."""
    mock_api.async_get_sessions.side_effect = GrowattThorApiError("code 1")
    entry = await setup_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert state(hass, "sensor", "last_session").state == "unknown"


async def test_settings_confirmed_after_write(hass: HomeAssistant, mock_api, freezer) -> None:
    """After a write the settings are read again once the charger has confirmed it."""
    entry = await setup_integration(hass)
    coordinator = entry.runtime_data
    await coordinator.async_refresh_after_write()
    await hass.async_block_till_done()
    reads = mock_api.async_get_config.await_count

    freezer.tick(timedelta(seconds=60))
    await coordinator.async_refresh()
    assert mock_api.async_get_config.await_count == reads  # Not confirmed yet.

    freezer.tick(timedelta(seconds=60))
    await coordinator.async_refresh()
    assert mock_api.async_get_config.await_count == reads + 1  # Confirmed.

    freezer.tick(timedelta(seconds=60))
    await coordinator.async_refresh()
    assert mock_api.async_get_config.await_count == reads + 1  # Back to every 5 minutes.


async def test_written_setting_kept_until_confirmed(
    hass: HomeAssistant, mock_api, freezer
) -> None:
    """A written setting shows at once and is checked against the charger later."""
    entry = await setup_integration(hass)
    coordinator = entry.runtime_data
    await call(hass, "switch", "turn_on", "warm_up")
    await hass.async_block_till_done()
    assert state(hass, "switch", "warm_up").state == "on"  # Not reverted by the refresh.

    # The charger never applied it: the confirming read shows the real value.
    freezer.tick(timedelta(seconds=120))
    await coordinator.async_refresh()
    assert state(hass, "switch", "warm_up").state == "off"


async def test_write_near_config_refresh_keeps_optimistic_value(
    hass: HomeAssistant, mock_api, freezer
) -> None:
    """A write just as the 5-minute settings timer expires still waits for confirmation."""
    entry = await setup_integration(hass)
    coordinator = entry.runtime_data
    assert mock_api.async_get_config.await_count == 1

    freezer.tick(timedelta(minutes=5))
    await call(hass, "switch", "turn_on", "warm_up")
    await hass.async_block_till_done()
    assert mock_api.async_get_config.await_count == 1
    assert state(hass, "switch", "warm_up").state == "on"

    freezer.tick(timedelta(seconds=120))
    await coordinator.async_refresh()
    assert mock_api.async_get_config.await_count == 2
    assert state(hass, "switch", "warm_up").state == "off"


async def test_removed_charger_turns_unavailable_without_errors(
    hass: HomeAssistant, mock_api, freezer
) -> None:
    """A charger disappearing from /ocpp/api/list turns all its entities unavailable cleanly."""
    entry = await setup_integration(hass)
    coordinator = entry.runtime_data
    mock_api.async_get_chargers.return_value = []

    freezer.tick(timedelta(minutes=5))
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    for domain, key in (
        ("sensor", "status"),
        ("sensor", "grid_power"),
        ("sensor", "session_cost"),
        ("number", "limit_cost"),
        ("number", "tariff_all_day"),
        ("select", "charge_mode"),
        ("select", "time_zone"),
        ("update", "firmware"),
    ):
        assert state(hass, domain, key).state == "unavailable"


async def test_history_read_again_when_finishing_ends(hass: HomeAssistant, mock_api) -> None:
    """Charge history is refreshed both when charging pauses/stops and when Finishing ends."""
    set_charging(mock_api)
    entry = await setup_integration(hass)
    coordinator = entry.runtime_data
    assert mock_api.async_get_sessions.await_count == 1

    set_connector(mock_api, status="Finishing")
    await coordinator.async_refresh()
    assert mock_api.async_get_sessions.await_count == 2

    set_connector(mock_api, status="Available")
    await coordinator.async_refresh()
    assert mock_api.async_get_sessions.await_count == 3


async def test_firmware_check_failure_is_not_fatal(hass: HomeAssistant, mock_api) -> None:
    """Firmware version checks are secondary and never block setup or updates."""
    mock_api.async_get_firmware.side_effect = GrowattThorApiError("code 1")
    entry = await setup_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert state(hass, "update", "firmware").state == "unknown"


async def test_meter_power_skipped_without_sampling_device(hass: HomeAssistant, mock_api) -> None:
    """Chargers without a CT or meter never call /ocpp/meterInfo."""
    set_config(mock_api, G_ExternalSamplingCurWring=-1)
    entry = await setup_integration(hass)
    await entry.runtime_data.async_refresh()
    mock_api.async_get_meter_power.assert_not_awaited()


async def test_meter_power_keeps_value_on_brief_errors_then_backs_off(
    hass: HomeAssistant, mock_api, freezer
) -> None:
    """1-2 transient errors keep the last value; 3 in a row drop it and back off to 5 min."""
    entry = await setup_integration(hass)
    coordinator = entry.runtime_data
    assert state(hass, "sensor", "grid_power").state == "1250.0"
    assert mock_api.async_get_meter_power.await_count == 1

    # First two failures preserve the last reading and keep polling on the next refresh.
    mock_api.async_get_meter_power.side_effect = GrowattThorApiError("timeout")
    await coordinator.async_refresh()
    assert state(hass, "sensor", "grid_power").state == "1250.0"
    assert mock_api.async_get_meter_power.await_count == 2

    await coordinator.async_refresh()
    assert state(hass, "sensor", "grid_power").state == "1250.0"
    assert mock_api.async_get_meter_power.await_count == 3

    # Third consecutive failure drops the value to unknown and starts the 5-minute back-off.
    await coordinator.async_refresh()
    assert state(hass, "sensor", "grid_power").state == "unknown"
    assert mock_api.async_get_meter_power.await_count == 4

    # Fast poll skips the failing endpoint while backed off.
    await coordinator.async_refresh()
    assert mock_api.async_get_meter_power.await_count == 4

    # Next 5-minute settings refresh retries and recovers to fast polling.
    mock_api.async_get_meter_power.side_effect = lambda sn: 2150.0
    freezer.tick(timedelta(minutes=5))
    await coordinator.async_refresh()
    assert mock_api.async_get_meter_power.await_count == 5
    assert state(hass, "sensor", "grid_power").state == "2150.0"

    await coordinator.async_refresh()
    assert mock_api.async_get_meter_power.await_count == 6


async def test_meter_power_never_seen_backs_off_to_firmware_interval(
    hass: HomeAssistant, mock_api, freezer
) -> None:
    """When /ocpp/meterInfo never answers (e.g. default CT=0 without clamp), back off to 6 h."""
    mock_api.async_get_meter_power.side_effect = GrowattThorApiError("code 1")
    entry = await setup_integration(hass)
    coordinator = entry.runtime_data
    assert state(hass, "sensor", "grid_power").state == "unknown"

    # Second and third attempts hit the failure threshold.
    await coordinator.async_refresh()
    await coordinator.async_refresh()
    assert mock_api.async_get_meter_power.await_count == 3

    # Skipped even on 5-minute settings refreshes.
    freezer.tick(timedelta(minutes=5))
    await coordinator.async_refresh()
    assert mock_api.async_get_meter_power.await_count == 3

    # Retried on the 6-hour firmware cycle.
    mock_api.async_get_meter_power.side_effect = lambda sn: 900.0
    freezer.tick(timedelta(hours=6))
    await coordinator.async_refresh()
    assert mock_api.async_get_meter_power.await_count == 4
    assert state(hass, "sensor", "grid_power").state == "900.0"


async def test_meter_power_skipped_when_entity_disabled(hass: HomeAssistant, mock_api) -> None:
    """Disabling Grid power in Home Assistant stops polling /ocpp/meterInfo."""
    entry = await setup_integration(hass)
    assert mock_api.async_get_meter_power.await_count == 1

    er.async_get(hass).async_update_entity(
        entity_id(hass, "sensor", "grid_power"), disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await entry.runtime_data.async_refresh()
    assert mock_api.async_get_meter_power.await_count == 1


async def test_device_registry_updates_on_rename_and_firmware_change(
    hass: HomeAssistant, mock_api, freezer
) -> None:
    """Renaming a charger or updating its firmware updates the HA device registry."""
    entry = await setup_integration(hass)
    coordinator = entry.runtime_data
    registry = dr.async_get(hass)
    [device] = dr.async_entries_for_config_entry(registry, entry.entry_id)
    assert device.name == SN
    assert device.sw_version == "THOR_07ASB-VA1.2.3.0-NOVO"

    mock_api.async_get_chargers.return_value = [{**CHARGERS[0], "name": "Garage Wallbox"}]
    set_config(mock_api, version="THOR_07ASB-VA1.3.0.0-NOVO")
    freezer.tick(timedelta(minutes=5))
    await coordinator.async_refresh()

    [updated] = dr.async_entries_for_config_entry(registry, entry.entry_id)
    assert updated.name == "Garage Wallbox"
    assert updated.sw_version == "THOR_07ASB-VA1.3.0.0-NOVO"
