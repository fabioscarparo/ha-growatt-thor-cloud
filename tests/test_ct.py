"""CT or meter: from the `ct` field of charge/info, as the default setting cannot tell."""

from __future__ import annotations

from typing import Any

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er, issue_registry as ir

from custom_components.growatt_thor_cloud.const import DOMAIN
from custom_components.growatt_thor_cloud.coordinator import grid_sensor_connected

from .common import (
    call,
    set_charge_mode,
    set_config,
    set_connector,
    setup_integration,
    state,
    track_charge_mode,
)
from .conftest import CHARGERS, SN

ISSUE_ID = f"pv_linkage_without_ct_{SN}"


def no_ct(mock_api) -> None:
    """The default CT 2000:1 setting, with no CT connected."""
    set_config(mock_api, G_ExternalSamplingCurWring="0")
    set_connector(mock_api, ct=False)


@pytest.mark.parametrize(
    ("sampling", "connector", "connected"),
    [
        ("0", {"ct": True}, True),  # CT 2000:1 connected.
        ("0", {"ct": False}, False),  # The default setting, nothing connected.
        (0, {"ct": "false"}, False),
        ("2", {"ct": False}, False),  # CT 3000:1 set, but not connected.
        ("1", {"ct": False}, True),  # A meter is not the default: set up on purpose.
        ("0", {}, True),  # No ct field: the setting alone.
        ("-1", {"ct": True}, False),  # No grid sampling device set.
        (None, {}, False),
    ],
)
def test_grid_sensor_connected(sampling: Any, connector: dict, connected: bool) -> None:
    assert grid_sensor_connected(sampling, connector) is connected


async def test_ct_connected(hass: HomeAssistant, mock_api) -> None:
    """With a CT connected, Grid power is read and PV Linkage is offered."""
    set_config(mock_api, G_ExternalSamplingCurWring="0")
    set_connector(mock_api, ct=True)
    await setup_integration(hass)
    assert state(hass, "sensor", "grid_power").state == "1250.0"
    assert "pv_linkage" in state(hass, "select", "charge_mode").attributes["options"]
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_no_ct_connected(hass: HomeAssistant, mock_api) -> None:
    """No CT: no Grid power, no meterInfo requests, and PV Linkage is not offered."""
    no_ct(mock_api)
    set_charge_mode(mock_api, mode="fast")
    entry = await setup_integration(hass)
    await entry.runtime_data.async_refresh()
    assert er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{SN}_grid_power") is None
    mock_api.async_get_meter_power.assert_not_awaited()
    assert state(hass, "select", "charge_mode").attributes["options"] == ["fast", "off_peak"]
    with pytest.raises(ServiceValidationError):
        await call(hass, "select", "select_option", "charge_mode", option="pv_linkage")
    mock_api.async_set_charge_mode.assert_not_awaited()
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_ct_sensor(hass: HomeAssistant, mock_api) -> None:
    """The diagnostic CT or meter sensor follows what the charger reports."""
    no_ct(mock_api)
    entry = await setup_integration(hass)
    assert state(hass, "binary_sensor", "grid_sensor").state == "off"
    set_connector(mock_api, ct=True)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert state(hass, "binary_sensor", "grid_sensor").state == "on"


async def test_ct_connected_later(hass: HomeAssistant, mock_api) -> None:
    """A CT connected while the integration runs adds Grid power, once."""
    no_ct(mock_api)
    set_charge_mode(mock_api, mode="fast")
    entry = await setup_integration(hass)
    set_connector(mock_api, ct=True)
    for _ in range(2):
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
    assert float(state(hass, "sensor", "grid_power").state) == 1250
    assert "pv_linkage" in state(hass, "select", "charge_mode").attributes["options"]


async def test_pv_linkage_without_ct_warns_until_changed(hass: HomeAssistant, mock_api) -> None:
    """A charger left in PV Linkage without a CT is flagged in Repairs until Fast is chosen."""
    no_ct(mock_api)
    track_charge_mode(mock_api)  # Fixture mode: PV Linkage.
    entry = await setup_integration(hass)
    issues = ir.async_get(hass)
    issue = issues.async_get_issue(DOMAIN, ISSUE_ID)
    assert issue is not None
    assert issue.translation_key == "pv_linkage_without_ct"
    assert issue.translation_placeholders == {"name": SN}
    assert not issue.is_fixable
    # The current mode stays listed, so it can be changed.
    charge_mode = state(hass, "select", "charge_mode")
    assert charge_mode.state == "pv_linkage"
    assert charge_mode.attributes["options"] == ["fast", "pv_linkage", "off_peak"]

    await call(hass, "select", "select_option", "charge_mode", option="fast")
    await entry.runtime_data.async_refresh()
    assert issues.async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_pv_linkage_warning_withdrawn_on_unload(hass: HomeAssistant, mock_api) -> None:
    """Unloading the integration withdraws the warning."""
    no_ct(mock_api)
    entry = await setup_integration(hass)
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, ISSUE_ID) is not None
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert issues.async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_shared_charger_not_flagged(hass: HomeAssistant, mock_api) -> None:
    """A shared charger's mode is the owner's to change: no warning."""
    no_ct(mock_api)
    mock_api.async_get_chargers.return_value = [{**CHARGERS[0], "type": 1}]
    entry = await setup_integration(hass)
    assert entry.runtime_data.data[SN].shared
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is None
