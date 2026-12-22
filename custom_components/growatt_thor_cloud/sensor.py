"""Sensors for the Growatt THOR integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from .clock import charger_offset, dst_period, time_zone
from .const import ACTIVE_STATES, CONNECTOR_STATUS, SAMPLING_DEVICES, SESSION_STATES
from .coordinator import GrowattThorConfigEntry, ThorCharger
from .entity import ThorEntity, to_float
from .load_balancing import schedule_attributes, turned_on
from .schedule import (
    LIMIT_TYPES,
    boost_params,
    is_boost_on,
    next_reservation,
    reservation_limit_value,
)
from .tariff import tariff_attributes

# Session limit type -> connector field measured against it.
LIMIT_PROGRESS = {"cost": "cost", "energy": "energy", "duration": "ctime"}
NETWORK_CONNECTIONS = ["wifi", "cable"]  # G_NetType
NETWORK_MODES = ["dhcp", "static"]  # G_NetworkMode
# G_WorkingMode, the mode the charger runs: in PV Linkage, "PVlink" may draw on
# the grid import allowance, "PVlink+" uses the surplus only.
WORKING_MODES = {
    "fast": "fast",
    "pvlink": "pv_linkage_grid",
    "pvlink+": "pv_linkage_surplus",
    "off peak": "off_peak",
    "power distribution": "power_distribution",
}
# A running Boost is reported as a suffix, e.g. "PVlink ManualBoost".
BOOST_SUFFIXES = ("manualboost", "smartboost")


def _option(value: object, options: list[str]) -> str | None:
    """A setting matched case-insensitively against enum options; None if unknown."""
    text = str(value or "").lower()
    return text if text in options else None


def _in_slot(slot: str, now: str) -> bool:
    """Whether "HH:MM" `now` falls in an "HH:MM-HH:MM" slot (end included, may wrap midnight)."""
    start, _, end = slot.partition("-")
    if not start or not end:
        return False
    # Zero-padded times compare correctly as strings.
    if start <= end:
        return start <= now <= end
    return now >= start or now <= end


def _tariff(charger: ThorCharger) -> float | None:
    """Price of the time slot in effect now.

    The configured tariff is a list of time slots (priceConf); the connector's
    "rate" is only the price applied to a running session and reads 0 when idle,
    so it is used only during a session when no slot covers the current time.
    """
    now = dt_util.now().strftime("%H:%M")
    for slot in charger.price_conf:
        if _in_slot(str(slot.get("time", "")), now):
            return to_float(slot.get("price"))
    if charger.connector.get("status") in ACTIVE_STATES:
        return to_float(charger.connector.get("rate"))
    return None


def _power(charger: ThorCharger) -> float | None:
    """The API has no power field: phases x V x I, with V and I of one phase (phases.py)."""
    current = to_float(charger.connector.get("current"))
    voltage = to_float(charger.connector.get("voltage"))
    if current is None or voltage is None:
        return None
    return round(charger.phases * current * voltage, 1)


def _session_limit(charger: ThorCharger) -> str:
    """Limit of the current session: none / cost / energy / duration."""
    return LIMIT_TYPES.get(str(charger.connector.get("cKey") or ""), "none")


def _session_limit_attrs(charger: ThorCharger) -> dict[str, Any]:
    if _session_limit(charger) == "none":
        return {}
    return {"value": to_float(charger.connector.get("cValue"))}


def _progress(charger: ThorCharger) -> float | None:
    """Share of the session's target reached, in %.

    The target is the session limit (Fast) or the smart Boost energy; unknown
    outside a session and without a target.
    """
    connector = charger.connector
    if connector.get("status") not in ACTIVE_STATES:
        return None
    limit = LIMIT_TYPES.get(str(connector.get("cKey") or ""))
    if limit:
        target = to_float(connector.get("cValue"))
        done = to_float(connector.get(LIMIT_PROGRESS[limit]))
    elif is_boost_on(charger):
        # Only smart Boost has an energy; a manual window has no target.
        target = to_float(boost_params(charger).get("energy"))
        done = to_float(connector.get("energy"))
    else:
        return None
    if not target or done is None:
        return None
    return round(min(done / target * 100, 100.0), 1)


def _working_mode(charger: ThorCharger) -> str | None:
    """The charger's working mode, without its Boost suffix; None if not known."""
    raw = str(charger.config.get("G_WorkingMode") or "").strip().lower()
    for suffix in BOOST_SUFFIXES:
        raw = raw.removesuffix(suffix).strip()
    return WORKING_MODES.get(raw)


def _record_time(charger: ThorCharger, session: dict[str, Any], key: str) -> datetime | None:
    """A time of a history session, "YYYY-MM-DD HH:MM:SS" on the charger's clock.

    The epoch fields next to it (sysStartTime / sysEndTime) read that wall-clock
    time as UTC+8, so they are not used.
    """
    parsed = dt_util.parse_datetime(str(session.get(key) or ""))
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        offset = charger_offset(charger.config, parsed.date())
        parsed = parsed.replace(
            tzinfo=dt_util.get_default_time_zone() if offset is None else timezone(offset)
        )
    return dt_util.as_utc(parsed)


def _session_time(charger: ThorCharger, key: str) -> datetime | None:
    """A time of the last session."""
    return _record_time(charger, charger.last_session, key)


def _time_zone_attrs(charger: ThorCharger) -> dict[str, Any]:
    """Daylight saving start and end as "MM-DD", None when not set."""
    period = dst_period(charger.config)
    start, end = (f"{month:02d}-{day:02d}" for month, day in period) if period else (None, None)
    return {"daylight_saving_start": start, "daylight_saving_end": end}


def _meter_attrs(charger: ThorCharger) -> dict[str, Any]:
    """Bus address of the meter, when one is set up."""
    if not charger.config.get("G_PowerMeterType"):
        return {}
    return {"address": charger.config.get("G_PowerMeterAddr")}


def _next_reservation_attrs(charger: ThorCharger) -> dict[str, Any]:
    if (upcoming := next_reservation(charger)) is None:
        return {}
    reservation = upcoming[1]
    limit = LIMIT_TYPES.get(str(reservation.get("cKey") or ""), "none")
    return {
        "every_day": str(reservation.get("loopType")) == "0",
        "limit": limit,
        # cValue2 is the value to display; cValue is echoed back to cancel.
        "limit_value": None if limit == "none" else reservation_limit_value(reservation),
    }


@dataclass(frozen=True, kw_only=True)
class ThorSensorDescription(SensorEntityDescription):
    """Sensor description with value and attribute getters over the charger snapshot."""

    value_fn: Callable[[ThorCharger], StateType | datetime]
    attrs_fn: Callable[[ThorCharger], dict[str, Any]] | None = None
    # When set, the unit is the charger currency (e.g. "EUR") plus this suffix.
    currency_unit: str | None = None
    # When set, the sensor is available only while this returns True.
    available_fn: Callable[[ThorCharger], bool] | None = None
    # When set, the sensor is created only for chargers where this returns True, at setup
    # or as soon as it does.
    supported_fn: Callable[[ThorCharger], bool] | None = None


SENSORS: tuple[ThorSensorDescription, ...] = (
    ThorSensorDescription(
        key="status",
        device_class=SensorDeviceClass.ENUM,
        options=list(dict.fromkeys(CONNECTOR_STATUS.values())),  # "reserved" appears 3 times
        # Unknown values (including "None", still loading) read as unknown.
        value_fn=lambda c: CONNECTOR_STATUS.get(c.connector.get("status", "")),
    ),
    ThorSensorDescription(
        key="power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        value_fn=_power,
        attrs_fn=lambda c: {"phases": c.phases},
    ),
    # Grid power measured by the charger's CT or meter (/ocpp/meterInfo), W.
    ThorSensorDescription(
        key="grid_power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=0,
        value_fn=lambda c: c.meter_power,
        available_fn=lambda c: c.has_meter,
        supported_fn=lambda c: c.has_meter,
    ),
    ThorSensorDescription(
        key="current",
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        value_fn=lambda c: to_float(c.connector.get("current")),
    ),
    ThorSensorDescription(
        key="voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        value_fn=lambda c: to_float(c.connector.get("voltage")),
    ),
    # Resets to 0 at each session; TOTAL_INCREASING treats the drop as a new cycle,
    # so long-term statistics (and the Energy dashboard) keep adding up correctly.
    ThorSensorDescription(
        key="session_energy",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        value_fn=lambda c: to_float(c.connector.get("energy")),
    ),
    ThorSensorDescription(
        key="session_duration",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        value_fn=lambda c: to_float(c.connector.get("ctime")),
    ),
    ThorSensorDescription(
        key="session_cost",
        device_class=SensorDeviceClass.MONETARY,
        suggested_display_precision=2,
        currency_unit="",
        value_fn=lambda c: to_float(c.connector.get("cost")),
    ),
    # The price in effect now; the tariff's time slots in the attributes (see tariff.py).
    ThorSensorDescription(
        key="tariff",
        currency_unit="/kWh",
        value_fn=_tariff,
        attrs_fn=tariff_attributes,
    ),
    ThorSensorDescription(
        key="session_limit",
        device_class=SensorDeviceClass.ENUM,
        options=["none", *LIMIT_TYPES.values()],
        value_fn=_session_limit,
        attrs_fn=_session_limit_attrs,
    ),
    ThorSensorDescription(
        key="session_progress",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        value_fn=_progress,
    ),
    # The last ended session, from the charge history: the session sensors
    # above reset once a session is over.
    ThorSensorDescription(
        key="last_session",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda c: _session_time(c, "endtime"),
    ),
    ThorSensorDescription(
        key="last_session_start",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda c: _session_time(c, "starttime"),
    ),
    ThorSensorDescription(
        key="last_session_duration",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        value_fn=lambda c: to_float(c.last_session.get("ctime")),
    ),
    ThorSensorDescription(
        key="last_session_energy",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        value_fn=lambda c: to_float(c.last_session.get("energy")),
    ),
    ThorSensorDescription(
        key="last_session_cost",
        device_class=SensorDeviceClass.MONETARY,
        suggested_display_precision=2,
        currency_unit="",
        value_fn=lambda c: to_float(c.last_session.get("cost")),
    ),
    # The household limit of load balancing, as the charger applies it; the schedule
    # behind it in the attributes. Available while load balancing is on.
    ThorSensorDescription(
        key="load_balancing_limit",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=1,
        value_fn=lambda c: to_float(c.config.get("G_ExternalLimitPower")),
        attrs_fn=schedule_attributes,
        available_fn=turned_on,
    ),
    ThorSensorDescription(
        key="next_reservation",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda c: upcoming[0] if (upcoming := next_reservation(c)) else None,
        attrs_fn=_next_reservation_attrs,
    ),
    ThorSensorDescription(
        key="error_code",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda c: c.connector.get("errorCode") or None,
    ),
    ThorSensorDescription(
        key="vendor_error_code",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda c: c.connector.get("vendorErrorCode") or None,
    ),
    # Grid measurement used by PV Linkage and load balancing: set up with the
    # installation, so read-only here.
    ThorSensorDescription(
        key="sampling_device",
        device_class=SensorDeviceClass.ENUM,
        entity_category=EntityCategory.DIAGNOSTIC,
        options=list(SAMPLING_DEVICES.values()),
        value_fn=lambda c: SAMPLING_DEVICES.get(str(c.config.get("G_ExternalSamplingCurWring"))),
    ),
    ThorSensorDescription(
        key="meter_type",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda c: c.config.get("G_PowerMeterType") or None,
        attrs_fn=_meter_attrs,
    ),
    ThorSensorDescription(
        key="ip_address",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda c: c.config.get("ip") or None,
    ),
    ThorSensorDescription(
        key="network_connection",
        device_class=SensorDeviceClass.ENUM,
        entity_category=EntityCategory.DIAGNOSTIC,
        options=NETWORK_CONNECTIONS,
        value_fn=lambda c: _option(c.config.get("G_NetType"), NETWORK_CONNECTIONS),
    ),
    ThorSensorDescription(
        key="network_mode",
        device_class=SensorDeviceClass.ENUM,
        entity_category=EntityCategory.DIAGNOSTIC,
        options=NETWORK_MODES,
        value_fn=lambda c: _option(c.config.get("G_NetworkMode"), NETWORK_MODES),
    ),
    # What the charger actually runs, as confirmed by it after a change.
    ThorSensorDescription(
        key="working_mode",
        device_class=SensorDeviceClass.ENUM,
        entity_category=EntityCategory.DIAGNOSTIC,
        options=list(WORKING_MODES.values()),
        value_fn=_working_mode,
    ),
    # The charger's clock; it must match Home Assistant's (see clock.py).
    ThorSensorDescription(
        key="time_zone",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda c: time_zone(c.config),
        attrs_fn=_time_zone_attrs,
    ),
    # Internal temperature at which the charger protects itself.
    ThorSensorDescription(
        key="protection_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda c: to_float(c.config.get("G_MaxTemperature")),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GrowattThorConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """One set of sensors per charger found at setup."""
    coordinator = entry.runtime_data
    async_add_entities(ThorTodayEnergySensor(coordinator, sn) for sn in coordinator.data)
    # Sensors still to create, by charger: those it does not support stay here, since a CT
    # can be connected later.
    missing = {sn: list(SENSORS) for sn in coordinator.data}

    @callback
    def add_supported() -> None:
        """Create the missing sensors that their charger supports by now."""
        entities: list[ThorSensor] = []
        for sn, descriptions in missing.items():
            if (charger := coordinator.data.get(sn)) is None:
                continue
            for description in list(descriptions):
                if description.supported_fn is None or description.supported_fn(charger):
                    descriptions.remove(description)
                    entities.append(ThorSensor(coordinator, sn, description))
        if entities:
            async_add_entities(entities)

    add_supported()
    entry.async_on_unload(coordinator.async_add_listener(add_supported))


class ThorSensor(ThorEntity, SensorEntity):
    """Sensor whose value comes from its description's value_fn."""

    entity_description: ThorSensorDescription

    def __init__(self, coordinator, sn: str, description: ThorSensorDescription) -> None:
        super().__init__(coordinator, sn, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        available_fn = self.entity_description.available_fn
        return super().available and (available_fn is None or available_fn(self.charger))

    @property
    def native_value(self) -> StateType | datetime:
        return self.entity_description.value_fn(self.charger)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.charger)

    @property
    def native_unit_of_measurement(self) -> str | None:
        # Monetary units follow the currency configured on the charger.
        suffix = self.entity_description.currency_unit
        if suffix is None:
            return super().native_unit_of_measurement
        if (charger := self.charger_or_none) is None:
            return None
        currency = charger.config.get("unit") or charger.summary.get("unit")
        return f"{currency}{suffix}" if currency else None


# Starts again at midnight; it can dip slightly when a session moves from the live data
# to the history, so it is a total and not an increasing one.
TODAY_ENERGY = SensorEntityDescription(
    key="today_energy",
    device_class=SensorDeviceClass.ENERGY,
    state_class=SensorStateClass.TOTAL,
    native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    suggested_display_precision=2,
)


@dataclass
class TodayEnergyData(ExtraStoredData):
    """What Energy charged today needs besides the history, kept across restarts.

    day: the local date being counted. carried: kWh of sessions that were open at
    midnight, by transaction, already counted on the day before. open_session: the
    session open at the last update, with its kWh so far.
    """

    day: date | None = None
    carried: dict[str, float] = field(default_factory=dict)
    open_session: tuple[str, float] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "day": self.day.isoformat() if self.day else None,
            "carried": self.carried,
            "open_session": list(self.open_session) if self.open_session else None,
        }

    @classmethod
    def restore(cls, extra: ExtraStoredData | None) -> TodayEnergyData:
        """The saved data; a new count if there is none or it cannot be read."""
        if extra is None:
            return cls()
        saved = extra.as_dict()
        try:
            day = date.fromisoformat(saved["day"]) if saved.get("day") else None
            carried = {str(k): float(v) for k, v in (saved.get("carried") or {}).items()}
            open_session = saved.get("open_session")
            return cls(
                day,
                carried,
                (str(open_session[0]), float(open_session[1])) if open_session else None,
            )
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            return cls()


class ThorTodayEnergySensor(ThorEntity, SensorEntity, RestoreEntity):
    """Energy charged since local midnight, kWh.

    It adds the sessions that ended today and the one open now. A session that was
    open at midnight was partly counted on the day before: that part is left out.
    Once a session is in the history, its live value is not added again.
    """

    entity_description = TODAY_ENERGY

    def __init__(self, coordinator, sn: str) -> None:
        super().__init__(coordinator, sn, TODAY_ENERGY.key)
        self._data = TodayEnergyData()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._data = TodayEnergyData.restore(await self.async_get_last_extra_data())
        self._count()
        self.async_on_remove(
            async_track_time_change(
                self.hass, self._handle_midnight, hour=0, minute=0, second=0
            )
        )

    @callback
    def _handle_midnight(self, _now: datetime) -> None:
        """Start a new day at local midnight without waiting for the next poll."""
        self._count()
        self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._count()
        super()._handle_coordinator_update()

    @property
    def extra_restore_state_data(self) -> TodayEnergyData:
        return self._data

    @property
    def last_reset(self) -> datetime | None:
        return dt_util.start_of_local_day(self._data.day) if self._data.day else None

    def _count(self) -> None:
        if (charger := self.charger_or_none) is None:
            return
        data = self._data
        today = dt_util.now().date()
        if data.day != today:
            # What the session open at the last update had charged was counted before.
            data.carried = dict([data.open_session]) if data.day and data.open_session else {}
            data.day = today

        def since_midnight(transaction: str, energy: object) -> float:
            return max(0.0, (to_float(energy) or 0.0) - data.carried.get(transaction, 0.0))

        total = 0.0
        recorded: set[str] = set()
        for session in charger.sessions:
            transaction = str(session.get("transactionId") or "")
            recorded.add(transaction)
            end = _record_time(charger, session, "endtime")
            if end is not None and dt_util.as_local(end).date() == today:
                total += since_midnight(transaction, session.get("energy"))
        connector = charger.connector
        transaction = str(connector.get("transactionId") or "")
        data.open_session = None
        if (
            connector.get("status") in SESSION_STATES
            and transaction not in ("", "0")
            and transaction not in recorded
        ):
            total += since_midnight(transaction, connector.get("energy"))
            data.open_session = (transaction, to_float(connector.get("energy")) or 0.0)
        self._attr_native_value = round(total, 3)
