"""Sensors for the Bambu Filaments integration.

Model: one hub device per account ("Bambu Filament Library") carrying the
aggregate sensors, plus one device per spool (via_device_id -> hub) carrying a
remaining-% and a remaining-weight sensor (and a remaining value once it has a
price).
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfMass
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import BambuFilamentsConfigEntry
from .colors import normalize_hex
from .const import DEFAULT_SPOOL_ENTITIES, DOMAIN, OPT_SPOOL_ENTITIES
from .coordinator import BambuFilamentsCoordinator, spool_remaining_pct
from .entity import (
    async_setup_spool_platform,
    clean_display_name,
    remove_stale_hub_entity,
    spool_device_info,
)


def _spool_colors(spool: dict[str, Any]) -> list[str]:
    """Validated, normalized hex colors of a spool (may be empty)."""
    raw = spool.get("colors") or [spool.get("color")]
    return [h for h in (normalize_hex(c) for c in raw if c) if h]


def _swatch_picture(colors: list[str]) -> str | None:
    """Small SVG color swatch as data URI, used as the entity picture."""
    if not colors:
        return None
    if len(colors) == 1:
        body = f"<circle cx='16' cy='16' r='14' fill='{colors[0]}'/>"
    else:
        body = (
            f"<path d='M16 2 A14 14 0 0 0 16 30 Z' fill='{colors[0]}'/>"
            f"<path d='M16 2 A14 14 0 0 1 16 30 Z' fill='{colors[1]}'/>"
        )
    svg = (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'>"
        f"{body}"
        "<circle cx='16' cy='16' r='14' fill='none' stroke='#7f8c8d' stroke-width='1.5'/>"
        "</svg>"
    )
    return f"data:image/svg+xml,{quote(svg)}"


def spool_attributes(
    spool: dict[str, Any], coordinator: BambuFilamentsCoordinator
) -> dict[str, Any]:
    color_name, color_code = coordinator.color_lookup(spool)
    colors = _spool_colors(spool)
    return {
        "spool_id": spool.get("id"),
        "vendor": spool.get("filamentVendor"),
        "material": spool.get("filamentType"),
        "name": spool.get("filamentName"),
        "display_name": clean_display_name(spool),
        "filament_id": spool.get("filamentId"),
        # Only validated hex values are exposed - raw cloud color strings end
        # up in CSS in the card, so this doubles as the injection guard.
        "color": colors[0] if colors else None,
        "colors": colors or None,
        "color_name": color_name,
        "bambu_color_code": color_code,
        "remaining_g": spool.get("netWeight"),
        "total_g": spool.get("totalNetWeight"),
        "remaining_pct": spool_remaining_pct(spool),
        "status": spool.get("status"),
        "note": spool.get("note"),
        "tray_id_name": spool.get("trayIdName"),
        "create_type": spool.get("createType"),
        "in_printer": spool.get("inPrinter"),
        "device_name": spool.get("deviceName"),
        "ams_id": spool.get("amsId"),
        "ams_type": spool.get("amsType"),
        "slot_id": spool.get("slotId"),
        # The AMS tray uuid from the spool's tags (ha-bambulab: tray_uuid).
        "rfid": spool.get("RFID") or None,
        # Local data, not in the cloud: price of the full spool, own
        # image of a third-party spool.
        "price": coordinator.extras.price(spool.get("id")),
        "image": coordinator.extras.image(spool),
    }


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BambuFilamentsConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up aggregate sensors and dynamically managed per-spool devices."""
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = [
        SpoolCountSensor(coordinator, entry),
        TotalRemainingSensor(coordinator, entry),
    ]
    if coordinator.share is not None:
        entities.append(ShareLinkSensor(coordinator, entry))
    else:
        remove_stale_hub_entity(hass, "sensor", f"{entry.entry_id}-share-link")
    async_add_entities(entities)
    async_setup_spool_platform(
        hass,
        entry,
        async_add_entities,
        lambda coord, ent, sid: [
            SpoolRemainingSensor(coord, ent, sid),
            SpoolWeightSensor(coord, ent, sid),
        ],
    )
    _async_setup_value_sensors(hass, entry, async_add_entities)


@callback
def _async_setup_value_sensors(
    hass: HomeAssistant,
    entry: BambuFilamentsConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Remaining-value sensors, only for spools that have a price.

    The hub total exists as soon as one spool has a price. Prices come and go
    at runtime, so the set is compared on every update.
    """
    coordinator = entry.runtime_data
    per_spool = entry.options.get(OPT_SPOOL_ENTITIES, DEFAULT_SPOOL_ENTITIES)
    total_uid = f"{entry.entry_id}-total-value"
    added: set[int] = set()
    has_total = False

    @callback
    def _sync() -> None:
        nonlocal has_total
        priced = {
            sid for sid in coordinator.data or {} if coordinator.extras.price(sid) is not None
        }
        entities: list[SensorEntity] = []
        if priced and not has_total:
            entities.append(TotalValueSensor(coordinator, entry, total_uid))
        elif not priced:
            remove_stale_hub_entity(hass, "sensor", total_uid)
        has_total = bool(priced)
        if per_spool:
            entities.extend(SpoolValueSensor(coordinator, entry, sid) for sid in priced - added)
            for sid in added - priced:
                remove_stale_hub_entity(hass, "sensor", f"{entry.entry_id}-spool-{sid}-value")
            added.clear()
            added.update(priced)
        if entities:
            async_add_entities(entities)

    _sync()
    entry.async_on_unload(coordinator.async_add_listener(_sync))


class BambuFilamentsEntity(CoordinatorEntity[BambuFilamentsCoordinator]):
    """Base entity bound to the account-level Filament Library hub device."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: BambuFilamentsCoordinator, entry: BambuFilamentsConfigEntry
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Bambu Filament Library",
            manufacturer="Bambu Lab",
            model="Filament Manager",
            configuration_url="https://bambulab.com",
        )

    def _spools(self) -> list[dict[str, Any]]:
        return list((self.coordinator.data or {}).values())


class SpoolCountSensor(BambuFilamentsEntity, SensorEntity):
    """Number of active spools; full inventory in the attributes."""

    _attr_translation_key = "spool_count"
    _attr_icon = "mdi:counter"
    # The spool list is live data for the card, not history - keeping it out
    # of the recorder avoids writing the full inventory to the DB every poll.
    _unrecorded_attributes = frozenset({"spools", "remaining_g_by_material", "version"})

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}-spool-count"

    @property
    def native_value(self) -> int:
        return len(self._spools())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        spools = self._spools()
        by_material: dict[str, int] = {}
        for spool in spools:
            material = spool.get("filamentType") or "unknown"
            by_material[material] = by_material.get(material, 0) + (
                spool.get("netWeight") or 0
            )
        return {
            "total_spools": len(spools),
            "remaining_g_by_material": by_material,
            "spools": [spool_attributes(s, self.coordinator) for s in spools],
            # Integration version - the card compares it with its own
            # CARD_VERSION and offers a page reload when they differ.
            "version": self.hass.data.get(DOMAIN, {}).get("version"),
        }


class TotalRemainingSensor(BambuFilamentsEntity, SensorEntity):
    """Total remaining filament weight across active spools."""

    _attr_translation_key = "total_remaining"
    _attr_icon = "mdi:weight-gram"
    _attr_native_unit_of_measurement = UnitOfMass.GRAMS
    _attr_device_class = SensorDeviceClass.WEIGHT
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}-total-remaining"

    @property
    def native_value(self) -> int:
        return sum(s.get("netWeight") or 0 for s in self._spools())


class TotalValueSensor(BambuFilamentsEntity, SensorEntity):
    """What the remaining filament of all spools with a price is worth."""

    _attr_translation_key = "total_value"
    _attr_icon = "mdi:cash-multiple"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator, entry, unique_id: str) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = unique_id
        self._attr_native_unit_of_measurement = coordinator.hass.config.currency

    def _values(self) -> list[float]:
        values = (self.coordinator.extras.value(s) for s in self._spools())
        return [v for v in values if v is not None]

    @property
    def native_value(self) -> float:
        return round(sum(self._values()), 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        priced = len(self._values())
        return {
            "spools_with_price": priced,
            "spools_without_price": len(self._spools()) - priced,
        }


class ShareLinkSensor(BambuFilamentsEntity, SensorEntity):
    """The secret link of the public share page (state = full URL)."""

    _attr_translation_key = "share_link"
    _attr_icon = "mdi:link-variant"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}-share-link"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if share := self.coordinator.share:
            self.async_on_remove(share.async_add_listener(self.async_write_ha_state))

    @property
    def available(self) -> bool:
        # The link works independently of the cloud polling.
        return self.coordinator.share is not None

    @property
    def native_value(self) -> str | None:
        share = self.coordinator.share
        return share.url() if share else None


class SpoolEntityBase(CoordinatorEntity[BambuFilamentsCoordinator], SensorEntity):
    """Base for per-spool sensors; each spool is its own HA device."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: BambuFilamentsCoordinator,
        entry: BambuFilamentsConfigEntry,
        spool_id: int,
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._spool_id = spool_id
        self._attr_device_info = spool_device_info(coordinator, entry, spool_id)

    @property
    def _spool(self) -> dict[str, Any] | None:
        return (self.coordinator.data or {}).get(self._spool_id)

    @property
    def available(self) -> bool:
        return super().available and self._spool is not None


class SpoolRemainingSensor(SpoolEntityBase):
    """Remaining percent of one spool, with the full details as attributes."""

    _attr_translation_key = "spool_remaining_pct"
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(self, coordinator, entry, spool_id: int) -> None:
        super().__init__(coordinator, entry, spool_id)
        # Keeps the unique_id of the former single per-spool sensor (< v0.3.0).
        self._attr_unique_id = f"{entry.entry_id}-spool-{spool_id}"

    @property
    def entity_picture(self) -> str | None:
        if spool := self._spool:
            return self.coordinator.extras.image(spool) or _swatch_picture(
                _spool_colors(spool)
            )
        return None

    @property
    def native_value(self) -> int | None:
        if spool := self._spool:
            return spool_remaining_pct(spool)
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if spool := self._spool:
            return spool_attributes(spool, self.coordinator)
        return {}


class SpoolWeightSensor(SpoolEntityBase):
    """Remaining filament weight of one spool in grams."""

    _attr_translation_key = "spool_remaining_g"
    _attr_native_unit_of_measurement = UnitOfMass.GRAMS
    _attr_device_class = SensorDeviceClass.WEIGHT
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, entry, spool_id: int) -> None:
        super().__init__(coordinator, entry, spool_id)
        self._attr_unique_id = f"{entry.entry_id}-spool-{spool_id}-weight"

    @property
    def native_value(self) -> int | None:
        if spool := self._spool:
            return spool.get("netWeight") or 0
        return None


class SpoolValueSensor(SpoolEntityBase):
    """What the filament left on one spool is worth (price x remaining share).

    State class total: its long-term statistics show how much value a period
    used up, i.e. the filament cost.
    """

    _attr_translation_key = "spool_value"
    _attr_icon = "mdi:cash"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator, entry, spool_id: int) -> None:
        super().__init__(coordinator, entry, spool_id)
        self._attr_unique_id = f"{entry.entry_id}-spool-{spool_id}-value"
        self._attr_native_unit_of_measurement = coordinator.hass.config.currency

    @property
    def native_value(self) -> float | None:
        if spool := self._spool:
            return self.coordinator.extras.value(spool)
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        price = self.coordinator.extras.price(self._spool_id)
        value = self.native_value
        return {
            "price": price,
            "used_value": round(price - value, 2)
            if price is not None and value is not None
            else None,
        }
