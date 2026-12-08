"""Numeric settings for the Growatt THOR integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import (
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .api import GrowattThorError
from .charge_mode import MODE_PV_LINKAGE
from .coordinator import GrowattThorConfigEntry, ThorCharger
from .entity import PlanStoredData, ThorEntity, check_owner, to_float
from .load_balancing import (
    MAX_POWER,
    MIN_POWER,
    all_day_limit,
    async_set_all_day_limit,
    in_use as load_balancing_in_use,
)
from .schedule import (
    LIVE_BOOST,
    LIVE_IMPORT_GRID,
    MAX_DURATION_MINUTES,
    async_update_plan,
    effective_plan,
    ha_errors,
)
from .tariff import MAX_PRICE, TariffSlot, all_day_price, async_set_tariff
from .time_slots import WHOLE_DAY

# Upper bound for power settings when the charger does not report its rating.
DEFAULT_MAX_POWER_KW = 22.0


def max_current(charger: ThorCharger) -> int:
    """Highest current the charger's rating allows: 16 or 32 A per phase.

    Ratings above 7.4 kW are three-phase: 3.6 and 11 kW chargers stop at 16 A,
    7.4 and 22 kW ones at 32 A. Unknown ratings keep 32 A.
    """
    rated = charger.rated_power_kw
    if not rated:
        return 32
    phases = 3 if rated > 7.4 else 1
    return 16 if rated * 1000 / (230 * phases) <= 16.5 else 32


@dataclass(frozen=True, kw_only=True)
class ThorNumberDescription(NumberEntityDescription):
    """A numeric charger setting."""

    config_key: str
    to_api: Callable[[float], Any]  # Converts HA's float to the setting's wire format.
    # Upper bound from the charger's data, instead of native_max_value.
    max_fn: Callable[[ThorCharger], float] | None = None
    # When set, the number is available only while this returns True.
    available_fn: Callable[[ThorCharger], bool] | None = None


NUMBERS: tuple[ThorNumberDescription, ...] = (
    ThorNumberDescription(
        key="max_current",
        device_class=NumberDeviceClass.CURRENT,
        entity_category=EntityCategory.CONFIG,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        native_min_value=6,  # IEC 61851 minimum charging current.
        native_step=1,
        mode=NumberMode.SLIDER,
        config_key="G_MaxCurrent",
        to_api=lambda v: str(int(v)),  # Sent as a string.
        max_fn=max_current,
    ),
    # Low-level grid import used by the ECO solar mode (manual, parameter 21), and
    # only by it. Hidden by default: the PV Linkage grid import below is the
    # everyday control.
    ThorNumberDescription(
        key="solar_limit_power",
        device_class=NumberDeviceClass.POWER,
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        native_min_value=0,
        native_step=0.01,
        mode=NumberMode.BOX,
        config_key="G_SolarLimitPower",
        to_api=lambda v: round(v, 2),
        max_fn=lambda c: c.rated_power_kw or DEFAULT_MAX_POWER_KW,
        available_fn=lambda c: str(c.config.get("G_SolarMode")) == "1",  # ECO
    ),
)


@dataclass(frozen=True, kw_only=True)
class ThorPlanNumberDescription(NumberEntityDescription):
    """A value staged in HA for the next scheduled start or for Boost."""

    plan_field: str
    currency: bool = False  # Unit is the charger currency.
    integer: bool = False  # Whole numbers only (minutes).
    live: str | None = None  # Live setting it belongs to (resent while in use).
    # Upper bound from the charger's data, instead of native_max_value.
    max_fn: Callable[[ThorCharger], float] | None = None
    # When set, the number is available only while this returns True.
    available_fn: Callable[[ThorCharger], bool] | None = None


# Any cost or energy above 0 is valid, with no upper bound; HA needs one, so it
# is set well above any real session.
MAX_PLAN_VALUE = 9999

PLAN_NUMBERS: tuple[ThorPlanNumberDescription, ...] = (
    ThorPlanNumberDescription(
        key="limit_cost",
        plan_field="limit_cost",
        native_min_value=0.01,
        native_max_value=MAX_PLAN_VALUE,
        native_step=0.01,
        mode=NumberMode.BOX,
        currency=True,
    ),
    ThorPlanNumberDescription(
        key="limit_energy",
        plan_field="limit_energy",
        device_class=NumberDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        native_min_value=0.1,
        native_max_value=MAX_PLAN_VALUE,
        native_step=0.1,
        mode=NumberMode.BOX,
    ),
    ThorPlanNumberDescription(
        key="limit_duration",
        plan_field="limit_duration",
        device_class=NumberDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        native_min_value=1,
        native_max_value=MAX_DURATION_MINUTES,  # Up to 23 h 59 min.
        native_step=1,
        mode=NumberMode.BOX,
        integer=True,
    ),
    ThorPlanNumberDescription(
        key="boost_energy",
        plan_field="boost_energy",
        device_class=NumberDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        native_min_value=0.1,
        native_max_value=MAX_PLAN_VALUE,
        native_step=0.1,
        mode=NumberMode.BOX,
        live=LIVE_BOOST,
    ),
    # PV Linkage: grid power topping up the surplus while *Grid import* is on.
    # With P below the minimum charging power (1.4 kW single-phase, 4.1 kW
    # three-phase) charging starts at the minimum once the surplus exceeds the
    # minimum minus P; with P at or above it, it starts right away at P.
    ThorPlanNumberDescription(
        key="import_grid_power",
        plan_field="import_grid",
        device_class=NumberDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        native_min_value=0.1,
        native_step=0.1,
        mode=NumberMode.BOX,
        live=LIVE_IMPORT_GRID,
        max_fn=lambda c: c.rated_power_kw or DEFAULT_MAX_POWER_KW,
        available_fn=lambda c: c.charge_mode.get("mode") == MODE_PV_LINKAGE,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GrowattThorConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Per charger: numeric settings and staged plan values."""
    coordinator = entry.runtime_data
    entities: list[NumberEntity] = []
    for sn in coordinator.data:
        entities.extend(ThorNumber(coordinator, sn, description) for description in NUMBERS)
        entities.extend(
            ThorPlanNumber(coordinator, sn, description) for description in PLAN_NUMBERS
        )
        entities.append(ThorLoadBalancingNumber(coordinator, sn))
        entities.append(ThorTariffNumber(coordinator, sn))
    async_add_entities(entities)


class ThorNumber(ThorEntity, NumberEntity):
    """Number backed by a single charger setting."""

    entity_description: ThorNumberDescription

    def __init__(self, coordinator, sn: str, description: ThorNumberDescription) -> None:
        super().__init__(coordinator, sn, description.key)
        self.entity_description = description
        if description.max_fn is not None:
            self._attr_native_max_value = description.max_fn(self.charger)

    @property
    def available(self) -> bool:
        available_fn = self.entity_description.available_fn
        return super().available and (available_fn is None or available_fn(self.charger))

    @property
    def native_value(self) -> float | None:
        return to_float(self.charger.config.get(self.entity_description.config_key))

    async def async_set_native_value(self, value: float) -> None:
        """Write the setting, show it right away, then confirm with a refresh."""
        check_owner(self.charger)
        key = self.entity_description.config_key
        api_value = self.entity_description.to_api(value)
        try:
            await self.coordinator.api.async_set_config(self._sn, key, api_value)
        except GrowattThorError as err:
            raise HomeAssistantError(f"Could not set {key}: {err}") from err
        self.charger.config[key] = api_value
        self.async_write_ha_state()
        await self.coordinator.async_refresh_after_write()


class ThorPlanNumber(ThorEntity, NumberEntity, RestoreEntity):
    """Number for a staged plan value; the value survives restarts."""

    entity_description: ThorPlanNumberDescription
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator, sn: str, description: ThorPlanNumberDescription) -> None:
        super().__init__(coordinator, sn, description.key)
        self.entity_description = description
        if description.max_fn is not None:
            self._attr_native_max_value = description.max_fn(self.charger)

    @property
    def available(self) -> bool:
        available_fn = self.entity_description.available_fn
        return super().available and (available_fn is None or available_fn(self.charger))

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        saved = PlanStoredData.restore(await self.async_get_last_extra_data())
        if saved is None:
            return
        try:
            value = self._convert(float(saved))
        except ValueError:
            return  # Unreadable: start unset rather than fail.
        plan = self.coordinator.plan(self._sn)
        setattr(plan, self.entity_description.plan_field, value)
        plan.synced = False

    @property
    def extra_restore_state_data(self) -> PlanStoredData:
        value = getattr(self.coordinator.plan(self._sn), self.entity_description.plan_field)
        return PlanStoredData(None if value is None else str(value))

    def _convert(self, value: float) -> float | int:
        return int(value) if self.entity_description.integer else float(value)

    @property
    def native_unit_of_measurement(self) -> str | None:
        if self.entity_description.currency:
            if (charger := self.charger_or_none) is None:
                return None
            return charger.config.get("unit") or charger.summary.get("unit")
        return super().native_unit_of_measurement

    @property
    def native_value(self) -> float | None:
        # None until set by the user: shown as unknown.
        return getattr(
            effective_plan(self.coordinator, self._sn), self.entity_description.plan_field
        )

    async def async_set_native_value(self, value: float) -> None:
        with ha_errors("Could not update the setting"):
            await async_update_plan(
                self.coordinator,
                self._sn,
                self.entity_description.plan_field,
                self._convert(value),
                self.entity_description.live,
            )


class ThorLoadBalancingNumber(ThorEntity, NumberEntity):
    """One load balancing limit for the whole day, kept as a single all-day slot.

    Shows the limit while the schedule is that single slot, and unknown while it has
    other slots; setting a value replaces them (see load_balancing.py).
    """

    _attr_entity_category = EntityCategory.CONFIG
    _attr_device_class = NumberDeviceClass.POWER
    _attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
    _attr_native_min_value = MIN_POWER
    _attr_native_max_value = MAX_POWER
    _attr_native_step = 0.1
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator, sn: str) -> None:
        super().__init__(coordinator, sn, "load_balancing_all_day")

    @property
    def available(self) -> bool:
        return super().available and load_balancing_in_use(self.charger)

    @property
    def native_value(self) -> float | None:
        return all_day_limit(self.charger)

    async def async_set_native_value(self, value: float) -> None:
        with ha_errors("Could not set the load balancing limit"):
            await async_set_all_day_limit(self.coordinator, self._sn, round(value, 1))
        # The limit sensor shows the new schedule too.
        self.coordinator.async_update_listeners()
        await self.coordinator.async_refresh_after_write()


class ThorTariffNumber(ThorEntity, NumberEntity):
    """One price for the whole day, kept as a single tariff slot from 00:00 to 23:59.

    Shows the price while the tariff is a single slot covering the whole day, and unknown
    while it has several slots; setting a value replaces them (see tariff.py).
    """

    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min_value = 0
    _attr_native_max_value = MAX_PRICE
    _attr_native_step = 0.001
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator, sn: str) -> None:
        super().__init__(coordinator, sn, "tariff_all_day")

    @property
    def native_unit_of_measurement(self) -> str | None:
        # Per kWh in the charger's currency, like the "Tariff" sensor.
        if (charger := self.charger_or_none) is None:
            return None
        currency = charger.config.get("unit") or charger.summary.get("unit")
        return f"{currency}/kWh" if currency else None

    @property
    def native_value(self) -> float | None:
        return all_day_price(self.charger)

    async def async_set_native_value(self, value: float) -> None:
        with ha_errors("Could not set the tariff"):
            await async_set_tariff(
                self.coordinator, self._sn, [TariffSlot(*WHOLE_DAY, round(value, 4))]
            )
        # The "Tariff" sensor shows the new price too.
        self.coordinator.async_update_listeners()
        await self.coordinator.async_refresh_after_write()
