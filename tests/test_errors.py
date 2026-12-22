"""Every error the integration raises has a text, in every language, with its values.

The keys are read from the source code: each RuleError (or one of its subclasses) and each
ha_errors() block names one as its first argument, with the values its text needs.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
import re

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.growatt_thor_cloud import errors
from custom_components.growatt_thor_cloud.api import GrowattThorApiError
from custom_components.growatt_thor_cloud.const import DOMAIN

from .common import call, set_charge_mode, setup_integration

SOURCES = Path(errors.__file__).parent
LANGUAGES = [path.stem for path in sorted((SOURCES / "translations").glob("*.json"))]
RAISERS = {
    "RuleError",
    "PlanError",
    "ClockError",
    "TariffError",
    "LoadBalancingError",
    "ha_errors",
}


def used_keys() -> dict[str, set[str]]:
    """Keys named in the code, each with the placeholders it is given."""
    found: dict[str, set[str]] = {}
    for path in SOURCES.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in RAISERS
            ):
                continue
            assert isinstance(node.args[0], ast.Constant), f"{path.name}:{node.lineno}"
            given = {keyword.arg for keyword in node.keywords if keyword.arg}
            if node.func.id == "ha_errors":
                given = {"error"}
            assert found.setdefault(node.args[0].value, given) == given, node.args[0].value
    return found


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_error_is_translated(language: str) -> None:
    """Same keys in the code and in the texts, and the same placeholders."""
    texts = json.loads((SOURCES / "translations" / f"{language}.json").read_text("utf-8"))
    in_texts = {
        key: set(re.findall(r"\{(\w+)\}", text["message"]))
        for key, text in texts["exceptions"].items()
    }
    assert in_texts == used_keys()


async def test_rule_reaches_the_interface(hass: HomeAssistant, mock_api) -> None:
    """A broken rule carries its key for the interface, and reads in English in the log."""
    set_charge_mode(mock_api, mode="fast")
    await setup_integration(hass)
    await call(hass, "select", "select_option", "start_mode", option="at_time")
    with pytest.raises(ServiceValidationError) as caught:
        await call(hass, "button", "press", "start_plan")
    assert caught.value.translation_domain == DOMAIN
    assert caught.value.translation_key == "start_time_missing"
    assert str(caught.value) == "Set the start time first"


async def test_cloud_failure_carries_its_reason(hass: HomeAssistant, mock_api) -> None:
    """An action refused by the cloud says which action, and the cloud's own reason."""
    await setup_integration(hass)
    mock_api.async_unlock.side_effect = GrowattThorApiError("rate limited")
    with pytest.raises(HomeAssistantError) as caught:
        await call(hass, "button", "press", "unlock")
    assert not isinstance(caught.value, ServiceValidationError)
    assert caught.value.translation_key == "unlock_failed"
    assert caught.value.translation_placeholders == {"error": "rate limited"}
    assert str(caught.value) == "Could not unlock the connector: rate limited"
