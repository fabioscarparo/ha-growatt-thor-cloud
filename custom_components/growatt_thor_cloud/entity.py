"""Base entity for the Growatt THOR integration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.restore_state import ExtraStoredData
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import GrowattThorCoordinator, ThorCharger


class ThorEntity(CoordinatorEntity[GrowattThorCoordinator]):
    """Entity bound to one charger (device), identified by its serial number."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: GrowattThorCoordinator, sn: str, key: str) -> None:
        super().__init__(coordinator)
        self._sn = sn
        self._attr_unique_id = f"{sn}_{key}"
        # The same key names the entity through translations/<lang>.json.
        self._attr_translation_key = key
        charger = coordinator.data[sn]
        config = charger.config
        mac = config.get("mac")
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, sn)},
            # The MAC lets HA merge this device with ones found by other integrations.
            connections={(CONNECTION_NETWORK_MAC, mac)} if mac else set(),
            name=charger.summary.get("name") or sn,
            manufacturer=charger.summary.get("vendor") or "Growatt",
            model=config.get("deviceModel") or config.get("model") or None,
            sw_version=config.get("version") or None,
            serial_number=sn,
        )

    @property
    def charger(self) -> ThorCharger:
        """Latest snapshot of this entity's charger."""
        return self.coordinator.data[self._sn]

    @property
    def charger_or_none(self) -> ThorCharger | None:
        """Latest snapshot of this entity's charger, or None once removed."""
        return (self.coordinator.data or {}).get(self._sn)

    @property
    def available(self) -> bool:
        # A charger removed from the account disappears from the next poll.
        return super().available and self.charger_or_none is not None


def check_owner(charger: ThorCharger) -> None:
    """Refuse setting changes on a charger only shared with this account."""
    if charger.shared:
        raise ServiceValidationError("Only the charger's owner can change its settings")


def to_float(value: object) -> float | None:
    """Parse numbers the API returns as int, float or string; None if not numeric."""
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def plain_number(value: float, decimals: int = 4) -> str:
    """A number as Growatt takes it in text fields: "1.4", "20", "0.215".

    At most `decimals` decimals, no trailing zeros and never scientific notation
    (Python's "g" format writes 0.00001 as "1e-05", which the cloud does not read).
    """
    text = f"{value:.{decimals}f}".rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


@dataclass
class PlanStoredData(ExtraStoredData):
    """A staged plan value as saved across restarts (None = never set).

    Stored under its own key: values saved by older versions, which invented
    defaults, lack it and are ignored instead of coming back.
    """

    value: str | None

    def as_dict(self) -> dict[str, Any]:
        return {"plan_value": self.value}

    @classmethod
    def restore(cls, extra: ExtraStoredData | None) -> str | None:
        """The saved value, or None if unset or saved by an older version."""
        if extra is None:
            return None
        return extra.as_dict().get("plan_value")
