"""The errors an action can end with, in the user's language.

Every message lives in translations/<lang>.json, under "exceptions", and is named here by
its key. Home Assistant sends the key and the placeholders with the error, so the
interface shows the text in the user's language; the log gets the English one.

Two kinds of error:
- RuleError: the request breaks one of the charger's rules, or a value is missing. The key
  names the rule ("rfid_mode"), and nothing has been sent to the charger.
- an action refused by Growatt's cloud, or a cloud that cannot be reached: ha_errors()
  reports it with the key of the action ("start_failed"). The {error} placeholder is the
  cloud's own reason, which is not translated.

tests/test_errors.py checks that every key used in the code has its texts.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .api import GrowattThorError
from .const import DOMAIN


class RuleError(ServiceValidationError):
    """A request that the charger's rules do not allow."""

    def __init__(self, key: str, **placeholders: object) -> None:
        """`key` names the message, `placeholders` fill the {names} in its text."""
        super().__init__(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders={name: str(value) for name, value in placeholders.items()},
        )


@contextmanager
def ha_errors(key: str) -> Iterator[None]:
    """Report a cloud failure in this block as the action error named `key`."""
    try:
        yield
    except GrowattThorError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders={"error": str(err)},
        ) from err
