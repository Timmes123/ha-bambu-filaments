"""Per-spool data the Bambu cloud has no field for: price and own image.

The image is for third-party spools only - Bambu Lab colors have shop photos.

Kept in Home Assistant's storage, keyed by the cloud's spool id. Nothing here
is sent to Bambu, and the public share page does not show it.
"""

from __future__ import annotations

import re
from typing import Any

import voluptuous as vol

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN

STORAGE_VERSION = 1
MAX_PRICE = 100000
# An http(s) address or a path on this Home Assistant (/local/...). Anything
# else (javascript:, data:, //host) is refused; the card checks it again.
_IMAGE_RE = re.compile(r"^(?:https?://[^\s\"'<>\\]+|/[^/\s\"'<>\\][^\s\"'<>\\]*)$")


def valid_image(value: Any) -> str:
    """Normalized image address, "" = none. Raises vol.Invalid if unusable."""
    text = str(value or "").strip().replace(" ", "%20")
    if text and (len(text) > 500 or not _IMAGE_RE.match(text)):
        raise vol.Invalid("image must be an http(s) address or a path like /local/spool.png")
    return text


def is_bambu(vendor: Any) -> bool:
    return str(vendor or "").strip().lower() == "bambu lab"


class SpoolExtras:
    """Price (of the full spool) and image address per spool id."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.extras_{entry_id}"
        )
        self._spools: dict[int, dict[str, Any]] = {}

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        spools = data.get("spools")
        for sid, raw in (spools.items() if isinstance(spools, dict) else ()):
            if str(sid).isdigit() and isinstance(raw, dict):
                self._spools[int(sid)] = {
                    key: raw[key] for key in ("price", "image") if raw.get(key)
                }

    def price(self, spool_id: Any) -> float | None:
        """Price of the full spool in Home Assistant's currency."""
        return self._spools.get(spool_id, {}).get("price")

    def image(self, spool: dict[str, Any]) -> str | None:
        """Own image of a third-party spool."""
        if is_bambu(spool.get("filamentVendor")):
            return None
        return self._spools.get(spool.get("id"), {}).get("image")

    def value(self, spool: dict[str, Any]) -> float | None:
        """What the remaining filament is worth, None without a price."""
        price = self.price(spool.get("id"))
        total = spool.get("totalNetWeight")
        if price is None or not isinstance(total, (int, float)) or total <= 0:
            return None
        share = max(0.0, min(1.0, (spool.get("netWeight") or 0) / total))
        return round(price * share, 2)

    async def async_set(self, spool_id: int, fields: dict[str, Any]) -> None:
        """Write the given fields; 0 / "" clears one."""
        spool = {**self._spools.get(spool_id, {}), **fields}
        spool = {key: value for key, value in spool.items() if value}
        if spool:
            self._spools[spool_id] = spool
        else:
            self._spools.pop(spool_id, None)
        await self._async_save()

    async def async_replace(self, old_id: int, new_id: int) -> None:
        """Stock dedup: the RFID spool takes over the manual entry's price."""
        if (old := self._spools.pop(old_id, None)) is None:
            return
        if (price := old.get("price")) and self.price(new_id) is None:
            self._spools.setdefault(new_id, {})["price"] = price
        await self._async_save()

    async def async_forget(self, spool_id: int) -> None:
        if self._spools.pop(spool_id, None):
            await self._async_save()

    async def _async_save(self) -> None:
        # Written at once, not delayed: a reload of the entry reads the file
        # again and would miss a pending save.
        await self._store.async_save(
            {"spools": {str(sid): data for sid, data in self._spools.items()}}
        )
