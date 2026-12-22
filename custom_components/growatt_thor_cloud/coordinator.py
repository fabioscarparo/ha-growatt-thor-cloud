"""Data update coordinator for the Growatt THOR integration."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import GrowattThorApi, GrowattThorApiError, GrowattThorAuthError, GrowattThorError
from .clock import (
    ClockError,
    charger_offset,
    daylight_saving_for,
    format_offset,
    time_zone,
    zone_for,
)
from .const import (
    ACTIVE_STATES,
    BACKOFF_INTERVALS,
    CONF_SCAN_INTERVAL,
    CONFIG_REFRESH_INTERVAL,
    CONNECTOR_ID,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_LOGIN_REJECTIONS,
    MODE_PV_LINKAGE,
    RESERVATION_STATES,
    SAMPLING_DEVICES,
    SAMPLING_METER,
    SESSION_STATES,
    STALE_DATA_GRACE,
    STALE_DATA_POLLS,
)
from .phases import PhaseTracker

_LOGGER = logging.getLogger(__name__)

TIME_ZONE_HELP_URL = "https://github.com/fabioscarparo/ha-growatt-thor-cloud#time-zone"
# Sessions read from the history: enough for a day of charging, plus the newest one
# in case it has not ended yet.
SESSIONS_READ = 20
# A write is confirmed by the charger about a minute later: read the settings again then.
CONFIRM_DELAY = timedelta(seconds=90)
# Automatic clock alignment sends the same values again only after this long, in case the
# charger did not take them.
CLOCK_RETRY = timedelta(days=1)
# Firmware availability changes rarely: check at most a few times a day.
FIRMWARE_REFRESH_INTERVAL = timedelta(hours=6)
# Poll the reservation list on every update while a scheduled start is within this window.
RESERVATION_DUE_WINDOW = timedelta(minutes=5)
# Consecutive /ocpp/meterInfo failures before dropping the reading and backing off.
METER_FAILURE_THRESHOLD = 3

type GrowattThorConfigEntry = ConfigEntry[GrowattThorCoordinator]


def clock_issue_id(sn: str) -> str:
    """Repairs issue raised while a charger's clock is off."""
    return f"time_zone_{sn}"


def pv_linkage_issue_id(sn: str) -> str:
    """Repairs issue raised while a charger is in PV Linkage without a CT or meter."""
    return f"pv_linkage_without_ct_{sn}"


def grid_sensor_connected(sampling: Any, connector: dict[str, Any]) -> bool:
    """Whether a CT or meter is connected to the charger, to measure the grid.

    `sampling` is the G_ExternalSamplingCurWring setting, `connector` the
    /ocpp/charge/info data. The setting alone cannot tell: it reads "0" (CT 2000:1)
    by default, also with nothing connected. The `ct` field of charge/info can: true
    with a CT clamp connected, false without. A meter ("1") is not the default, so
    it counts as connected: `ct` may concern CT clamps only. Chargers whose
    charge/info has no `ct` field go by the setting alone.
    """
    if str(sampling) not in SAMPLING_DEVICES:
        return False
    if "ct" not in connector or str(sampling) == SAMPLING_METER:
        return True
    return str(connector["ct"]).lower() in ("true", "1")


def supports(config: dict[str, Any], feature: str) -> bool:
    """A feature flag of the settings (isSupport...); a missing flag means supported."""
    value = config.get(feature)
    return value is None or str(value).lower() in ("true", "1")


def _reservation_due(reservations: list[dict[str, Any]], now: datetime) -> bool:
    """True when any listed reservation is due soon or already past its start."""
    for reservation in reservations:
        if str(reservation.get("loopType")) == "0":
            raw_time = str(reservation.get("loopValue", "")).strip()
            try:
                hours, minutes = raw_time.split(":")[:2]
                target = now.replace(
                    hour=int(hours), minute=int(minutes), second=0, microsecond=0
                )
            except ValueError:
                return True
            if (
                min(abs(now - (target + timedelta(days=day))) for day in (-1, 0, 1))
                <= RESERVATION_DUE_WINDOW
            ):
                return True
        else:
            raw = str(reservation.get("expiryDate", ""))[:16]
            try:
                start = datetime.strptime(raw, "%Y-%m-%dT%H:%M").replace(tzinfo=now.tzinfo)
            except ValueError:
                return True
            if start <= now + RESERVATION_DUE_WINDOW:
                return True
    return False


@dataclass
class ThorCharger:
    """Snapshot of one charger, one raw API payload per endpoint."""

    sn: str
    summary: dict[str, Any]  # /ocpp/api/list entry
    config: dict[str, Any] = field(default_factory=dict)  # /ocpp/api/configInfo
    connector: dict[str, Any] = field(default_factory=dict)  # /ocpp/charge/info
    reservations: list[dict[str, Any]] = field(default_factory=list)  # /ocpp/api/ReserveNow
    charge_mode: dict[str, Any] = field(default_factory=dict)  # /ocpp/chargeMode
    # Newest ended session of /ocpp/api/chargeRecord; the live data resets after a session.
    last_session: dict[str, Any] = field(default_factory=dict)
    # Ended sessions of /ocpp/api/chargeRecord, newest first.
    sessions: list[dict[str, Any]] = field(default_factory=list)
    # Load balancing schedule (selectLimitPower); empty where load balancing is not supported.
    load_balancing: dict[str, Any] = field(default_factory=dict)
    # Firmware check (/ocpp/tcharg/tfirmware/ f_charger_version): nowVersion, newVersion, needUpdate.
    firmware: dict[str, Any] = field(default_factory=dict)
    # Power measured by the CT or meter (/ocpp/meterInfo), W; None when unavailable.
    meter_power: float | None = None
    # Phases the session draws on, for the power (phases.py): measured, else guessed.
    phases: int = 1

    @property
    def price_conf(self) -> list[dict[str, Any]]:
        """Tariff time slots set by the user: [{"time": "HH:MM-HH:MM", "price": "0.21"}]."""
        return self.config.get("priceConf") or self.summary.get("priceConf") or []

    @property
    def rated_power_kw(self) -> float | None:
        """Charger rating in kW (config "power" is in W, e.g. 7000 for a THOR 07AS)."""
        try:
            return float(self.config["power"]) / 1000
        except (KeyError, TypeError, ValueError):
            return None

    @property
    def shared(self) -> bool:
        """Shared with this account by its owner: settings and modes stay read-only."""
        return str(self.summary.get("type")) == "1"

    @property
    def rfid_only(self) -> bool:
        """RFID authorization: sessions start and stop with a card, not remotely."""
        return str(self.config.get("G_ChargerMode")) == "2"

    @property
    def in_session(self) -> bool:
        """A session is open or closing (see SESSION_STATES)."""
        return self.connector.get("status") in SESSION_STATES

    @property
    def has_meter(self) -> bool:
        """Whether a CT or meter is connected to the charger (see grid_sensor_connected)."""
        return grid_sensor_connected(self.config.get("G_ExternalSamplingCurWring"), self.connector)

    def supports(self, feature: str) -> bool:
        """A feature flag of the settings (isSupport...); a missing flag means supported."""
        return supports(self.config, feature)


@dataclass
class ChargePlan:
    """Values staged in HA for the next scheduled start, Boost and grid import.

    The charger only learns them when a start is requested or Boost or grid
    import is turned on; until then they live here (and in the entities'
    restored state).
    None means "not set yet": the charger keeps no such values, so none are
    invented; using an unset value is reported as an error.
    """

    limit: str = "none"  # none / cost / energy / duration
    limit_cost: float | None = None  # currency
    limit_energy: float | None = None  # kWh
    limit_duration: int | None = None  # minutes
    start: str = "now"  # now / at_time / every_day
    start_time: time | None = None
    boost_type: str = "manual"  # manual / smart
    boost_from: time | None = None  # manual: full power in this window
    boost_to: time | None = None
    boost_departure: time | None = None  # smart: energy guaranteed by this time
    boost_energy: float | None = None  # smart: kWh
    # PV Linkage: grid power topping up the surplus while grid import is on, kW.
    import_grid: float | None = None
    # Off-peak slots; a slot whose start equals its end is unused ("00:00-00:00").
    off_peak_1_from: time = time(0, 0)
    off_peak_1_to: time = time(0, 0)
    off_peak_2_from: time = time(0, 0)
    off_peak_2_to: time = time(0, 0)
    off_peak_3_from: time = time(0, 0)
    off_peak_3_to: time = time(0, 0)
    # Slots beyond the third, set outside HA ("HH:MM-HH:MM"), kept as they are.
    off_peak_extra: list[str] = field(default_factory=list)
    # True once the user staged slots in HA; until then they follow the charger.
    off_peak_staged: bool = False
    # The scheduled start that the start and limit fields last followed, and whether the
    # user staged their own values since (see schedule._sync_start).
    start_followed: str | None = None
    start_staged: bool = False


class GrowattThorCoordinator(DataUpdateCoordinator[dict[str, ThorCharger]]):
    """Polls every charger on the account; data is keyed by serial number.

    Growatt rate-limits its cloud, so polling is gentle: settings are read
    every few minutes, failures slow polling down, and the last data is kept
    for a while before entities turn unavailable.
    """

    config_entry: GrowattThorConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: GrowattThorConfigEntry, api: GrowattThorApi
    ) -> None:
        interval = timedelta(
            seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=interval,
        )
        self.api = api
        self.plans: dict[str, ChargePlan] = {}
        self._base_interval = interval
        self._failures = 0
        # Logins rejected since the last successful update.
        self._login_rejections = 0
        self._last_success: datetime | None = None
        self._config_fetched_at: datetime | None = None
        self._firmware_fetched_at: datetime | None = None
        # When to read the settings again after a write, once the charger has confirmed it.
        self._confirm_at: datetime | None = None
        # Read the reservations on the next update: a write may have changed them.
        self._reservations_stale = False
        # Time zones the chargers accept (timeZoneList2), read once.
        self.time_zones: list[str] = []
        # Chargers whose clock follows Home Assistant's (General - Clock from Home Assistant).
        self.clock_sync: set[str] = set()
        # Last automatic alignment per charger: the values sent and when.
        self._clock_sent: dict[str, tuple[tuple[str, str], datetime]] = {}
        # Consecutive /ocpp/meterInfo failures per charger, and chargers where it has worked.
        self._meter_failures: dict[str, int] = {}
        self._meter_seen: set[str] = set()
        # Phases of each charger's sessions, measured from the session energy.
        self._phases: dict[str, PhaseTracker] = {}

    @property
    def base_interval(self) -> timedelta:
        """Polling interval from the options, before any back-off."""
        return self._base_interval

    def plan(self, sn: str) -> ChargePlan:
        """Staged schedule and Boost values for a charger."""
        return self.plans.setdefault(sn, ChargePlan())

    async def async_refresh_after_write(self) -> None:
        """Refresh soon to show a change, and read the settings once it is confirmed.

        The charge mode and the reservations show a change right away; the
        settings only once the charger has applied it, about a minute later.
        Reading them sooner would bring back the old value, so they are read on
        the first poll after CONFIRM_DELAY; until then entities keep the value
        they wrote.
        """
        self._reservations_stale = True
        self._confirm_at = dt_util.utcnow() + CONFIRM_DELAY
        await self.async_request_refresh()

    async def _async_update_data(self) -> dict[str, ThorCharger]:
        try:
            chargers = await self._async_fetch()
        except GrowattThorAuthError as err:
            # The meaning of Growatt's login errors is not documented: with credentials
            # that have worked, a first rejection counts as a failed poll. The next login
            # comes after the pause that follows a failed one (api.LOGIN_COOLDOWN).
            self._login_rejections += 1
            if self.data and self._login_rejections < MAX_LOGIN_REJECTIONS:
                return self._failed_poll(err)
            # Starts the reauth flow and stops polling with bad credentials.
            raise ConfigEntryAuthFailed(str(err)) from err
        except GrowattThorApiError as err:
            return self._failed_poll(err)
        self._failures = 0
        self._login_rejections = 0
        self.update_interval = self._base_interval
        self._last_success = dt_util.utcnow()
        self._sync_devices(chargers)
        self._check_clocks(chargers)
        self._check_pv_linkage(chargers)
        self._keep_clocks_aligned(chargers)
        return chargers

    def _failed_poll(self, err: GrowattThorError) -> dict[str, ThorCharger]:
        """Slow polling down after a failed poll; the last data while it is recent enough.

        Raises UpdateFailed once the data is too old, which makes the entities unavailable.
        """
        self._failures += 1
        step = BACKOFF_INTERVALS[min(self._failures, len(BACKOFF_INTERVALS)) - 1]
        self.update_interval = max(self._base_interval, timedelta(seconds=step))
        retry = int(self.update_interval.total_seconds())
        grace = max(STALE_DATA_GRACE, self._base_interval * STALE_DATA_POLLS)
        if self.data and self._last_success and dt_util.utcnow() - self._last_success < grace:
            # Brief outage or rate limit: keep entities on the last values.
            _LOGGER.warning("Growatt cloud error, keeping last data, retry in %s s: %s", retry, err)
            return self.data
        raise UpdateFailed(f"{err} (retry in {retry} s)") from err

    def _meter_sensor_disabled(self, sn: str) -> bool:
        """Whether the user disabled this charger's Grid power entity in Home Assistant."""
        registry = er.async_get(self.hass)
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{sn}_grid_power")
        if entity_id is None:
            return False
        entry = registry.async_get(entity_id)
        return entry is not None and entry.disabled

    def _sync_devices(self, chargers: dict[str, ThorCharger]) -> None:
        """Keep the device registry in step when a charger is renamed or updated."""
        registry = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(registry, self.config_entry.entry_id):
            sn = next((ident for domain, ident in device.identifiers if domain == DOMAIN), None)
            if sn is None or (charger := chargers.get(sn)) is None:
                continue
            config = charger.config
            name = charger.summary.get("name") or sn
            model = config.get("deviceModel") or config.get("model") or None
            sw_version = config.get("version") or None
            if (device.name, device.model, device.sw_version) != (name, model, sw_version):
                registry.async_update_device(
                    device.id, name=name, model=model, sw_version=sw_version
                )

    def clock_target(self) -> tuple[str, str]:
        """The sysTimeZone and G_DaylightSavingTime that match Home Assistant's clock."""
        tz = dt_util.get_default_time_zone()
        today = dt_util.now().date()
        return zone_for(tz, today, self.time_zones), daylight_saving_for(tz, today)

    async def async_clock_target(self) -> tuple[str, str]:
        """clock_target, reading the time zone list first if it is not loaded yet."""
        if not self.time_zones:
            self.time_zones = await self.api.async_get_time_zones()
        return self.clock_target()

    async def async_align_clock(self, sn: str) -> None:
        """Set a charger's time zone and daylight saving to Home Assistant's clock.

        Raises ClockError when the charger is shared or no time zone matches, and
        GrowattThorApiError when the cloud refuses a write.
        """
        charger = self.data[sn]
        if charger.shared:
            raise ClockError("Only the charger's owner can change its clock")
        target = await self.async_clock_target()
        written = False
        for key, value in zip(("sysTimeZone", "G_DaylightSavingTime"), target, strict=True):
            if str(charger.config.get(key)) != value:
                await self.api.async_set_config(sn, key, value)
                charger.config[key] = value
                written = True
        self._clock_sent[sn] = (target, dt_util.utcnow())
        if written:
            self.async_update_listeners()
            await self.async_refresh_after_write()

    def _keep_clocks_aligned(self, chargers: dict[str, ThorCharger]) -> None:
        """Align the clocks that follow Home Assistant's when they differ from it.

        Runs after every update, so the daylight saving dates move on to the next year
        once a period is over. Values already sent are sent again only after CLOCK_RETRY.
        """
        for sn in self.clock_sync & chargers.keys():
            if chargers[sn].shared:
                continue
            try:
                target = self.clock_target()
            except ClockError:
                continue  # Reported when the alignment is turned on.
            config = chargers[sn].config
            if (str(config.get("sysTimeZone")), str(config.get("G_DaylightSavingTime"))) == target:
                continue
            sent = self._clock_sent.get(sn)
            if sent and sent[0] == target and dt_util.utcnow() - sent[1] < CLOCK_RETRY:
                continue
            self._clock_sent[sn] = (target, dt_util.utcnow())  # One alignment at a time.
            self.config_entry.async_create_background_task(
                self.hass, self._async_align_in_background(sn), f"{DOMAIN} clock {sn}"
            )

    async def _async_align_in_background(self, sn: str) -> None:
        try:
            await self.async_align_clock(sn)
        except (ClockError, GrowattThorApiError) as err:
            _LOGGER.warning("Could not align the clock of %s with Home Assistant: %s", sn, err)

    def _check_clocks(self, chargers: dict[str, ThorCharger]) -> None:
        """Warn in Repairs while a charger's clock differs from Home Assistant's.

        Compared at noon, away from the hour daylight saving changes; on the
        charger's own switch days the warning is left as it is.
        """
        noon = dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0)
        ha_offset = noon.utcoffset()
        for sn, charger in chargers.items():
            offset = charger_offset(charger.config, noon.date())
            if offset is None or ha_offset is None:
                continue
            issue_id = clock_issue_id(sn)
            if offset == ha_offset or charger.shared:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)
                continue
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                # The fix sets Home Assistant's clock on the charger (repairs.py).
                is_fixable=True,
                data={"entry_id": self.config_entry.entry_id, "sn": sn},
                severity=ir.IssueSeverity.WARNING,
                learn_more_url=TIME_ZONE_HELP_URL,
                translation_key="time_zone_mismatch",
                translation_placeholders={
                    "name": charger.summary.get("name") or sn,
                    "zone": time_zone(charger.config) or "",
                    "charger_offset": format_offset(offset),
                    "ha_offset": format_offset(ha_offset),
                },
            )

    def _check_pv_linkage(self, chargers: dict[str, ThorCharger]) -> None:
        """Warn in Repairs while a charger is in PV Linkage without a CT or meter.

        PV Linkage charges from the surplus a CT or meter measures: without one the
        charger does not charge, and Charge mode no longer offers it. The mode can
        still have been set elsewhere, or before the CT was removed.
        """
        for sn, charger in chargers.items():
            issue_id = pv_linkage_issue_id(sn)
            if (
                charger.charge_mode.get("mode") != MODE_PV_LINKAGE
                or charger.has_meter
                or charger.shared  # Only the owner can change its mode.
            ):
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)
                continue
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="pv_linkage_without_ct",
                translation_placeholders={"name": charger.summary.get("name") or sn},
            )

    async def _async_fetch(self) -> dict[str, ThorCharger]:
        # Sequential on purpose, to keep the load on Growatt's cloud low.
        now = dt_util.utcnow()
        confirm_due = self._confirm_at is not None and now >= self._confirm_at
        waiting_confirm = self._confirm_at is not None and now < self._confirm_at
        refresh_config = (
            confirm_due
            or self._config_fetched_at is None
            or (not waiting_confirm and now - self._config_fetched_at >= CONFIG_REFRESH_INTERVAL)
        )
        refresh_firmware = (
            self._firmware_fetched_at is None
            or now - self._firmware_fetched_at >= FIRMWARE_REFRESH_INTERVAL
        )
        if refresh_config and not self.time_zones:
            try:
                self.time_zones = await self.api.async_get_time_zones()
            except GrowattThorApiError as err:
                # Only needed to set the time zone: try again with the next settings.
                _LOGGER.debug("Time zone list not available: %s", err)
        # The charger list holds mostly static metadata: read it with the settings,
        # and reuse the known chargers on the fast polls in between.
        if refresh_config or not self.data:
            summaries = await self.api.async_get_chargers()
        else:
            summaries = [charger.summary for charger in self.data.values()]
        local_now = dt_util.now()
        chargers: dict[str, ThorCharger] = {}
        for summary in summaries:
            sn = summary.get("chargeId")
            if not sn:
                continue  # Malformed entry: nothing to address it by.
            previous = (self.data or {}).get(sn)
            if refresh_config or previous is None:
                config = await self.api.async_get_config(sn)
            else:
                config = previous.config
            connector = await self.api.async_get_connector(sn, CONNECTOR_ID)
            tracker = self._phases.setdefault(sn, PhaseTracker())
            tracker.update(connector, dt_util.utcnow())
            prev_status = previous.connector.get("status") if previous else None
            cur_status = connector.get("status")
            reservations = previous.reservations if previous else []
            # Reservations have their own request: read them with the settings, right
            # after a write, when entering or leaving a reserved state (or while reserved
            # without a list yet), or near a listed start time.
            reservation_changed = previous is not None and (
                (cur_status in RESERVATION_STATES) != (prev_status in RESERVATION_STATES)
            )
            reservation_due = bool(
                previous and previous.reservations and _reservation_due(previous.reservations, local_now)
            )
            if (
                refresh_config
                or self._reservations_stale
                or previous is None
                or reservation_changed
                or reservation_due
                or (cur_status in RESERVATION_STATES and not reservations)
            ):
                try:
                    reservations = await self.api.async_get_reservations(sn, CONNECTOR_ID)
                except GrowattThorApiError as err:
                    # Secondary data: keep the last list instead of failing the update.
                    _LOGGER.debug("Reservation list not available for %s: %s", sn, err)
            last_session = previous.last_session if previous else {}
            sessions = previous.sessions if previous else []
            # The history changes when a session ends: read it with the settings, when
            # charging stops, and again when a closing (Finishing) session leaves SESSION_STATES
            # (some firmwares upload the session record only once the connector returns to Available).
            ended = previous is not None and (
                (prev_status in ACTIVE_STATES and cur_status not in ACTIVE_STATES)
                or (prev_status in SESSION_STATES and cur_status not in SESSION_STATES)
            )
            if refresh_config or previous is None or ended:
                try:
                    history = await self.api.async_get_sessions(sn, SESSIONS_READ)
                except GrowattThorApiError as err:
                    # Secondary data, like the reservations.
                    _LOGGER.debug("Charge history not available for %s: %s", sn, err)
                else:
                    sessions = [s for s in history if s.get("sysEndTime") or s.get("endtime")]
                    last_session = sessions[0] if sessions else last_session
            load_balancing = previous.load_balancing if previous else {}
            # A setting like the others: read with them, and after a confirmed write.
            if (refresh_config or previous is None) and supports(config, "isSupportLoadBalancing"):
                try:
                    load_balancing = await self.api.async_get_load_balancing(sn)
                except GrowattThorApiError as err:
                    # Secondary data, like the reservations.
                    _LOGGER.debug("Load balancing schedule not available for %s: %s", sn, err)
            firmware = previous.firmware if previous else {}
            if refresh_firmware or previous is None:
                try:
                    firmware = await self.api.async_get_firmware(sn)
                except GrowattThorApiError as err:
                    # Secondary data: keep the last check instead of failing the update.
                    _LOGGER.debug("Firmware version check not available for %s: %s", sn, err)
            meter_power: float | None = None
            # Grid power is only polled on chargers with a CT or meter while the sensor is
            # enabled. Transient failures keep the last value; after METER_FAILURE_THRESHOLD
            # failures in a row, back off to 5 min (or 6 h if it has never answered).
            if (
                not grid_sensor_connected(config.get("G_ExternalSamplingCurWring"), connector)
                or self._meter_sensor_disabled(sn)
            ):
                self._meter_failures.pop(sn, None)
            else:
                failures = self._meter_failures.get(sn, 0)
                backoff_due = refresh_config if sn in self._meter_seen else refresh_firmware
                if failures < METER_FAILURE_THRESHOLD or backoff_due:
                    try:
                        reading = await self.api.async_get_meter_power(sn)
                    except GrowattThorApiError as err:
                        _LOGGER.debug("Meter power not available for %s: %s", sn, err)
                        reading = None
                    if reading is not None:
                        meter_power = reading
                        self._meter_failures.pop(sn, None)
                        self._meter_seen.add(sn)
                    else:
                        failures += 1
                        self._meter_failures[sn] = failures
                        if failures < METER_FAILURE_THRESHOLD and previous is not None:
                            meter_power = previous.meter_power
            charger = ThorCharger(
                sn=sn,
                summary=summary,
                config=config,
                connector=connector,
                reservations=reservations,
                charge_mode=await self.api.async_get_charge_mode(sn, CONNECTOR_ID),
                last_session=last_session,
                sessions=sessions,
                load_balancing=load_balancing,
                firmware=firmware,
                meter_power=meter_power,
            )
            charger.phases = tracker.phases(charger.rated_power_kw)
            chargers[sn] = charger
        self._meter_failures = {k: v for k, v in self._meter_failures.items() if k in chargers}
        self._meter_seen &= chargers.keys()
        if refresh_config:
            self._config_fetched_at = now
        if refresh_firmware:
            self._firmware_fetched_at = now
        if confirm_due:
            self._confirm_at = None
        self._reservations_stale = False
        return chargers
