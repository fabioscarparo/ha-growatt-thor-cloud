"""Async client for the Growatt EV charger cloud API (evcharge.growatt.com/ocpp).

Every call is a JSON POST carrying `userId` and `lan`; the server answers
`{"code": 0, "data": ...}` on success and `code: 501` once the token expires.
Commands (/ocpp/cmd/) report their result in `type` instead.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import hashlib
import json
import logging
import time
from typing import Any

import aiohttp

from .const import DEFAULT_BASE_URL, DEFAULT_USER_PREFIX, LIMIT_DURATION

_LOGGER = logging.getLogger(__name__)

LAN = 1  # Response language: 1 = English.
USER_AGENT = "MyApp/8.6.0.0 ShinePhone"
TIMEOUT = aiohttp.ClientTimeout(total=30)
CODE_OK = 0
CODE_NOT_LOGGED_IN = 501
# OCPP commands: start, stop and scheduled start.
CMD_PATH = "/ocpp/cmd/"
# After a failed login, wait before trying again: Growatt's servers are known to
# rate limit repeated logins.
LOGIN_COOLDOWN = 300  # s

# Config fields that hold credentials; never keep them in memory or state.
SECRET_KEYS = frozenset(
    {
        "G_WifiPassword",
        "G_CardPin",
        "G_Authentication",
        "G_4GPassword",
        "G_4GUserName",
        "password",
    }
)
# Masked in the debug log: credentials, the session token, the account and the Wi-Fi name.
LOG_MASKED = SECRET_KEYS | {"token", "userId", "G_WifiSSID"}
# The account name is also masked inside other texts, unless it is so short that it would
# match unrelated ones.
MIN_MASKED_ACCOUNT = 4


class GrowattThorError(Exception):
    """Base error for the Growatt THOR API."""


class GrowattThorAuthError(GrowattThorError):
    """Login was rejected."""


class GrowattThorApiError(GrowattThorError):
    """The API could not be reached or returned an error; worth retrying later."""


def _masked(data: Any, account: str) -> Any:
    """A request or reply for the debug log, without LOG_MASKED fields and account name."""
    if isinstance(data, dict):
        return {
            k: "<masked>" if k in LOG_MASKED else _masked(v, account) for k, v in data.items()
        }
    if isinstance(data, list):
        return [_masked(v, account) for v in data]
    if isinstance(data, str) and len(account) >= MIN_MASKED_ACCOUNT:
        return data.replace(account, "<account>")
    return data


def _result(path: str, data: dict[str, Any]) -> int | None:
    """Result code of a reply: `type` for commands when present, `code` otherwise."""
    raw = data["type"] if path == CMD_PATH and "type" in data else data.get("code")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def hash_password(password: str) -> str:
    """Return Growatt's MD5 variant: single-digit bytes are padded with 'c', not '0'."""
    out = []
    for byte in hashlib.md5(password.encode()).digest():
        hex_byte = format(byte, "x")
        out.append("c" + hex_byte if len(hex_byte) == 1 else hex_byte)
    return "".join(out)


class GrowattThorApi:
    """Session-token client; logs in lazily and again whenever the token expires."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password_hash: str,
        base_url: str = DEFAULT_BASE_URL,
        user_prefix: str = DEFAULT_USER_PREFIX,
    ) -> None:
        self._session = session
        self._username = username
        self._user_id = user_prefix + username
        self._password_hash = password_hash
        self._base_url = base_url.rstrip("/")
        self._token: str | None = None
        # One login at a time: concurrent calls that all see an expired token
        # must not each log in.
        self._login_lock = asyncio.Lock()
        self._login_retry_at = 0.0  # time.monotonic() before which login is paused

    async def login(self) -> None:
        """Get a fresh token; raises GrowattThorAuthError if credentials are rejected."""
        async with self._login_lock:
            await self._login()

    # --- Read -------------------------------------------------------------

    async def async_get_chargers(self) -> list[dict[str, Any]]:
        """Chargers bound to the account, with a summary of their settings."""
        return (await self._call("/ocpp/api/list", {})).get("data") or []

    async def async_get_config(self, sn: str) -> dict[str, Any]:
        """Full charger settings, minus credential fields."""
        data = (await self._call("/ocpp/api/configInfo", {"sn": sn})).get("data") or {}
        return {k: v for k, v in data.items() if k not in SECRET_KEYS}

    async def async_get_connector(self, sn: str, connector_id: int) -> dict[str, Any]:
        """Live connector data: status, V/A, session energy, cost and transaction id."""
        payload = {"sn": sn, "connectorId": connector_id}
        return (await self._call("/ocpp/charge/info", payload)).get("data") or {}

    async def async_get_reservations(
        self, sn: str, connector_id: int
    ) -> list[dict[str, Any]]:
        """Scheduled starts (reservations) of a connector, with their limits."""
        payload = {"chargeId": sn, "connectorId": str(connector_id)}
        return (await self._call("/ocpp/api/ReserveNow", payload)).get("data") or []

    async def async_get_charge_mode(self, sn: str, connector_id: int) -> dict[str, Any]:
        """Active charge mode (fast / offPeak / pvLinkage) and its parameters."""
        payload = {"cmd": "select", "chargeId": sn, "connectorId": connector_id}
        return (await self._call("/ocpp/chargeMode", payload)).get("data") or {}

    async def async_get_sessions(self, sn: str, count: int) -> list[dict[str, Any]]:
        """The charger's latest sessions from its charge history, newest first."""
        payload = {"sn": sn, "page": 1, "psize": count}
        return (await self._call("/ocpp/api/chargeRecord", payload)).get("data") or []

    async def async_get_time_zones(self) -> list[str]:
        """Time zones a charger accepts in sysTimeZone ("UTC+1", "UTC+5:30"...), in order."""
        data = (await self._call("/ocpp/api/timeZoneList2", {})).get("data") or []
        return [str(entry["zone"]) for entry in data if isinstance(entry, dict) and entry.get("zone")]

    async def async_get_load_balancing(self, sn: str) -> dict[str, Any]:
        """Load balancing schedule: isEnable, cid and the time slots with their power limit."""
        payload = {"cmd": "selectLimitPower", "chargeId": sn}
        data = (await self._call("/ocpp/api/", payload)).get("data") or {}
        # userId is the account name: not needed, so not kept.
        return {k: v for k, v in data.items() if k != "userId"}

    async def async_get_firmware(self, sn: str) -> dict[str, Any]:
        """Installed and available firmware version (nowVersion, newVersion, needUpdate)."""
        payload = {"cmd": "f_charger_version", "chargeId": sn}
        data = (await self._call("/ocpp/tcharg/tfirmware/", payload)).get("data")
        if isinstance(data, list):
            return data[0] if data and isinstance(data[0], dict) else {}
        return data if isinstance(data, dict) else {}

    async def async_get_meter_power(self, sn: str) -> float | None:
        """Power measured by the charger's CT or meter, in W (None when not reported)."""
        payload = {"cmd": "meterInfo", "chargeId": sn}
        data = (await self._call("/ocpp/meterInfo", payload)).get("data")
        if isinstance(data, bool):
            return None
        try:
            return float(data)
        except (TypeError, ValueError):
            return None

    # --- Write ------------------------------------------------------------

    async def async_set_config(self, sn: str, key: str, value: Any) -> None:
        """Change one setting; `value` must already be in the wire format for `key`."""
        await self._call("/ocpp/api/config", {"chargeId": sn, key: value})

    async def async_set_load_balancing(
        self, sn: str, enabled: bool, cid: Any, slots: list[dict[str, str]]
    ) -> None:
        """Replace the load balancing schedule; `slots` in the format selectLimitPower returns."""
        payload: dict[str, Any] = {
            "cmd": "updateLimitPower",
            "chargeId": sn,
            "isEnable": "1" if enabled else "0",
            "config": slots,
        }
        if cid is not None:  # Missing until a schedule has been saved once.
            payload["cid"] = str(cid)
        await self._call("/ocpp/api/", payload)

    async def async_set_tariff(self, sn: str, price_conf: list[dict[str, str]]) -> None:
        """Replace the tariff; `price_conf` as priceConf entries ({"time", "price", "name"})."""
        await self._call("/ocpp/api/", {"cmd": "addPrice", "chargeId": sn, "priceConf": price_conf})

    async def async_set_charge_mode(
        self, sn: str, connector_id: int, fields: dict[str, Any]
    ) -> None:
        """Switch charge mode; `fields` is the whole mode object (mode, boost, importGrid...)."""
        await self._call(
            "/ocpp/chargeMode",
            {"cmd": "update", "chargeId": sn, "connectorId": str(connector_id), **fields},
        )

    async def async_start_charging(
        self,
        sn: str,
        connector_id: int,
        limit_key: str | None = None,
        limit_value: str | None = None,
    ) -> None:
        """Send an OCPP RemoteStartTransaction, optionally stopping at a limit.

        `limit_key` is G_SetAmount (cost), G_SetEnergy (kWh) or G_SetTime (minutes).
        """
        payload: dict[str, Any] = {
            "action": "remoteStartTransaction",
            "chargeId": sn,
            "connectorId": str(connector_id),
        }
        if limit_key:
            payload |= {"cKey": limit_key, "cValue": limit_value}
            if limit_key == LIMIT_DURATION:
                # A duration start also carries it as "h:m" (not zero-padded).
                minutes = int(float(limit_value or 0))
                payload |= {"loopType": -1, "loopValue": f"{minutes // 60}:{minutes % 60}"}
        await self._call(CMD_PATH, payload)

    async def async_reserve_charging(
        self,
        sn: str,
        connector_id: int,
        start: datetime,
        every_day: bool,
        limit_key: str | None = None,
        limit_value: str | None = None,
    ) -> None:
        """Schedule a start at `start` (charger local time), once or every day."""
        payload: dict[str, Any] = {
            "action": "ReserveNow",
            # Local wall-clock time with a literal "Z" (not UTC).
            "expiryDate": start.strftime("%Y-%m-%dT%H:%M:00.000Z"),
            "connectorId": str(connector_id),
            "chargeId": sn,
            "loopType": 0 if every_day else -1,
            "loopValue": start.strftime("%H:%M"),
        }
        if limit_key:
            payload |= {"cKey": limit_key, "cValue": limit_value}
        await self._call(CMD_PATH, payload)

    async def async_cancel_reservation(self, sn: str, reservation: dict[str, Any]) -> None:
        """Delete a reservation, echoing it back as returned by async_get_reservations."""
        fields = {
            key: reservation.get(key)
            for key in (
                "cKey",
                "cValue",
                "connectorId",
                "expiryDate",
                "loopValue",
                "loopType",
                "reservationId",
            )
        }
        await self._call("/ocpp/api/updateReserve", {**fields, "sn": sn, "ctype": "2"})

    async def async_stop_charging(
        self, sn: str, connector_id: int, transaction_id: str
    ) -> None:
        """Send an OCPP RemoteStopTransaction for the running transaction."""
        await self._call(
            CMD_PATH,
            {
                "action": "remoteStopTransaction",
                "chargeId": sn,
                "connectorId": str(connector_id),
                "transactionId": transaction_id,
            },
        )

    async def async_unlock(self, sn: str, connector_id: int) -> None:
        """Unlock the connector's electronic cable lock."""
        await self._call(
            "/ocpp/api/",
            {"cmd": "unlock", "chargeId": sn, "connectorId": str(connector_id)},
        )

    # --- Transport --------------------------------------------------------

    async def _login(self) -> None:
        """Log in; the caller holds the login lock. Failures pause further logins."""
        wait = self._login_retry_at - time.monotonic()
        if wait > 0:
            raise GrowattThorApiError(f"Login paused after a failure, retry in {wait:.0f} s")
        try:
            data = await self._request(
                "/ocpp/user",
                {
                    "cmd": "shineLogin",
                    "userId": self._user_id,
                    "password": self._password_hash,
                    "lan": LAN,
                },
                include_auth=False,
            )
        except GrowattThorApiError:
            self._login_retry_at = time.monotonic() + LOGIN_COOLDOWN
            raise
        # The login request carries the password hash: only the reply is logged.
        _LOGGER.debug("POST /ocpp/user (login) -> %s", _masked(data, self._username))
        token = data.get("token")
        if _result("/ocpp/user", data) != CODE_OK or not token:
            self._login_retry_at = time.monotonic() + LOGIN_COOLDOWN
            raise GrowattThorAuthError(str(data.get("data") or "Login failed"))
        self._login_retry_at = 0.0
        self._token = token

    async def _refresh_token(self, stale: str | None) -> None:
        """Log in unless a concurrent call already replaced the `stale` token."""
        async with self._login_lock:
            if self._token is None or self._token == stale:
                await self._login()

    async def _call(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Authenticated call; logs in again once if the token has expired."""
        payload = {"userId": self._user_id, "lan": LAN, **payload}
        if self._token is None:
            await self._refresh_token(None)
        used_token = self._token
        data = await self._request(path, payload)
        self._log_call(path, payload, data)
        if _result(path, data) == CODE_NOT_LOGGED_IN:
            await self._refresh_token(used_token)
            data = await self._request(path, payload)
            self._log_call(path, payload, data)
        if _result(path, data) != CODE_OK:
            raise GrowattThorApiError(f"{path} failed: {data.get('data')}")
        return data

    def _log_call(self, path: str, payload: dict[str, Any], data: dict[str, Any]) -> None:
        """Write a request and its reply to the debug log."""
        if _LOGGER.isEnabledFor(logging.DEBUG):
            sent, reply = _masked(payload, self._username), _masked(data, self._username)
            _LOGGER.debug("POST %s %s -> %s", path, sent, reply)

    async def _request(
        self, path: str, payload: dict[str, Any], *, include_auth: bool = True
    ) -> dict[str, Any]:
        """POST JSON and decode the reply; any transport or format problem is an API error."""
        headers = {"User-Agent": USER_AGENT}
        if include_auth and self._token:
            headers["Authorization"] = self._token  # Raw token, no "Bearer" prefix.
        try:
            async with self._session.post(
                self._base_url + path, json=payload, headers=headers, timeout=TIMEOUT
            ) as resp:
                if resp.status == 429:
                    raise GrowattThorApiError(f"{path}: rate limited by Growatt (HTTP 429)")
                resp.raise_for_status()
                body = await resp.text()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise GrowattThorApiError(f"{path} request failed: {err}") from err
        try:
            data = json.loads(body)
        except ValueError as err:
            raise GrowattThorApiError(f"{path} returned a non-JSON response") from err
        if not isinstance(data, dict):
            raise GrowattThorApiError(f"{path} returned an unexpected response")
        return data
