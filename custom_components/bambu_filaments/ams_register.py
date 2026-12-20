"""Auto-register RFID spools that sit in an AMS but are missing from the cloud library.

Bambu's own apps only register a freshly loaded official spool when someone
opens the printer page in Bambu Handy or Bambu Studio. This module closes that
gap using the AMS slot sensors of the *Bambu Lab* printer integration
(github.com/greghesp/ha-bambulab): every slot sensor carries the tray's
`tray_uuid`, which is exactly the `RFID` value the cloud library stores for
AMS-registered spools (verified live 2026-09-03).

Missing spools are pushed through `POST /my/filament/v2/ams/sync` - the same
call Bambu Studio makes after an AMS read. Verified live: the server creates
unknown RFIDs (`createdRFIDs` in the response), stores the mount position
(printer / AMS / slot, even the cloud-side printer name) and leaves every
other slot mapping alone. The plain create endpoint ignores position fields.

Nothing here talks to the printer - all data comes from Home Assistant's
state machine, so the feature is inert without the printer integration.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
import re
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .colors import BambuColorDB, normalize_hex
from .const import AMS_TYPE_BY_MODEL, BAMBULAB_DOMAIN, BUILTIN_AMS_ID

_LOGGER = logging.getLogger(__name__)

BAMBULAB_REPO_URL = "https://github.com/greghesp/ha-bambulab"

# unique_id shape of ha-bambulab's AMS tray sensors (sensor.py):
#   {device_type}_{printer_serial}_AMS_{ams_serial}_tray_{1..4}  (AMS 3H: 1..9, AMS 3P: 1..7)
# External-spool holders have no RFID reader on current printers and the
# ams/sync endpoint needs an AMS serial, so those sensors are not considered.
_AMS_TRAY_RE = re.compile(r"^(?P<dev>[^_]+)_(?P<serial>[^_]+)_AMS_(?P<ams>[^_]+)_tray_(?P<n>\d+)$")
_AMS_DEVICE_INDEX_RE = re.compile(r"_AMS_(?P<n>\d+)$")
_HEX32_RE = re.compile(r"^[0-9A-F]{32}$")


def bambulab_available(hass: HomeAssistant) -> bool:
    """True when at least one Bambu Lab printer config entry is loaded."""
    return any(
        entry.state.name == "LOADED"
        for entry in hass.config_entries.async_entries(BAMBULAB_DOMAIN)
    )


_PRINT_STATUS_RE = re.compile(r"^(?P<serial>[^_]+)_print_status$")
_BUSY_STATES = {"running", "pause", "prepare", "slicing", "init"}


def _entity_by_unique_id(hass: HomeAssistant, unique_id: str) -> str | None:
    return er.async_get(hass).async_get_entity_id("sensor", BAMBULAB_DOMAIN, unique_id)


def printer_busy(hass: HomeAssistant, printer_serial: str) -> bool:
    """Printing/pausing/preparing - Studio applies its push cooldown only then."""
    entity_id = _entity_by_unique_id(hass, f"{printer_serial}_print_status")
    state = hass.states.get(entity_id) if entity_id else None
    return bool(state and state.state in _BUSY_STATES)


def printer_running(hass: HomeAssistant, printer_serial: str) -> bool:
    """Actively printing (not paused) - a slot that runs empty now is a runout."""
    entity_id = _entity_by_unique_id(hass, f"{printer_serial}_print_status")
    state = hass.states.get(entity_id) if entity_id else None
    return bool(state and state.state == "running")


def printer_progress(hass: HomeAssistant, printer_serial: str) -> int | None:
    """Current print progress in percent, if the printer integration knows it."""
    entity_id = _entity_by_unique_id(hass, f"{printer_serial}_print_progress")
    state = hass.states.get(entity_id) if entity_id else None
    try:
        return int(float(state.state)) if state else None
    except (TypeError, ValueError):
        return None


def watched_entity_ids(hass: HomeAssistant) -> dict[str, tuple[str, str]]:
    """Bambu Lab entities worth reacting to: tray sensors + print status.

    Returns {entity_id: (printer_serial, kind)} with kind "tray" or "status".
    """
    found: dict[str, tuple[str, str]] = {}
    for entry in er.async_get(hass).entities.values():
        if entry.platform != BAMBULAB_DOMAIN or entry.domain != "sensor" or entry.disabled:
            continue
        uid = entry.unique_id or ""
        if m := _AMS_TRAY_RE.match(uid):
            found[entry.entity_id] = (m.group("serial"), "tray")
        elif m := _PRINT_STATUS_RE.match(uid):
            found[entry.entity_id] = (m.group("serial"), "status")
    return found


def _valid_uid(value: Any) -> bool:
    """Bambu's own rule (FilamentSpool::is_valid_tag_uid): non-empty, not all zeros."""
    return isinstance(value, str) and bool(value) and any(c != "0" for c in value)


def tray_has_rfid(attrs: Any) -> bool:
    """The tray sensor reports an official spool's 32-hex cloud uuid."""
    # Official spools carry both a 16-hex NFC tag id and a 32-hex cloud
    # uuid; third-party spools report all zeros for both.
    tray_uuid = str(attrs.get("tray_uuid") or "").upper()
    return bool(_HEX32_RE.match(tray_uuid)) and _valid_uid(tray_uuid)


@dataclass
class MountedTray:
    """One physical RFID spool currently sitting in an AMS slot."""

    entity_id: str
    tray_uuid: str
    filament_id: str
    tray_name: str
    material: str
    color: str
    tray_weight: int
    remain: int  # percent, -1 = unknown
    printer_serial: str
    printer_name: str
    ams_serial: str
    ams_model: str
    ams_id: int
    slot_id: str
    active: bool = False
    # Exact grams, only reported by newer printers (H3C, P3C); None otherwise.
    remain_g: int | None = None
    # All colors of the spool (multi-color spools carry several); the tray
    # sensor's `cols` attribute, falling back to the single `color`.
    colors: list[str] = field(default_factory=list)

    @property
    def location(self) -> str:
        return f"{self.printer_name} {self.ams_model or 'AMS'} slot {int(self.slot_id) + 1}"

    def net_weight(self, total: int) -> int | None:
        """Remaining grams of a spool holding `total` g, None when unknown.

        Same rule as Studio: the printer's own gram value when it reports
        one, else derived from the percentage.
        """
        if self.remain_g is not None:
            return max(0, min(total, self.remain_g))
        if self.remain < 0:
            return None
        return max(0, min(total, round(total * self.remain / 100)))

    @property
    def all_colors(self) -> list[str]:
        return self.colors or ([self.color] if self.color else [])


def official_tray_code(tray: MountedTray, colordb: BambuColorDB) -> str | None:
    """Bambu's tray color code ("R0") when filament id + colors match the
    color database exactly, else None.

    The printer integration does not pass on the tray code from the RFID
    tag, so this exact match is the only way to know which official color a
    tray holds. Auto-register only creates spools it can identify this way.
    """
    if not tray.filament_id or not tray.all_colors:
        return None
    return colordb.tray_code(tray.filament_id, tray.all_colors)


def scan_mounted_rfid_trays(hass: HomeAssistant) -> list[MountedTray]:
    """Collect every AMS slot that holds an official RFID spool right now."""
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    trays: list[MountedTray] = []
    for entry in ent_reg.entities.values():
        if entry.platform != BAMBULAB_DOMAIN or entry.domain != "sensor" or entry.disabled:
            continue
        match = _AMS_TRAY_RE.match(entry.unique_id or "")
        if match is None:
            continue
        state = hass.states.get(entry.entity_id)
        if state is None or state.state in ("unavailable", "unknown"):
            continue
        attrs = state.attributes
        if attrs.get("empty") or attrs.get("unknown"):
            continue
        if not tray_has_rfid(attrs) or not _valid_uid(attrs.get("tag_uid")):
            continue
        tray_uuid = str(attrs.get("tray_uuid") or "").upper()
        filament_id = str(attrs.get("filament_id") or "")
        if not filament_id:
            continue

        location = _tray_location(dev_reg, entry, match, attrs)
        if location is None:
            continue
        ams_id, slot_id, printer_name, ams_model = location
        try:
            tray_weight = int(float(attrs.get("tray_weight") or 0))
        except (TypeError, ValueError):
            tray_weight = 0
        try:
            remain = int(attrs.get("remain", -1))
        except (TypeError, ValueError):
            remain = -1
        try:
            remain_g = round(float(attrs.get("remaining_weight_g")))
        except (TypeError, ValueError):
            remain_g = None  # printer reports percent only
        cols = attrs.get("cols")
        colors = [str(c) for c in cols if c] if isinstance(cols, (list, tuple)) else []
        trays.append(
            MountedTray(
                entity_id=entry.entity_id,
                tray_uuid=tray_uuid,
                filament_id=filament_id,
                tray_name=str(attrs.get("name") or ""),
                material=str(attrs.get("type") or ""),
                color=str(attrs.get("color") or ""),
                tray_weight=tray_weight,
                remain=remain,
                printer_serial=match.group("serial"),
                printer_name=printer_name,
                ams_serial=match.group("ams"),
                ams_model=ams_model,
                ams_id=ams_id,
                slot_id=slot_id,
                active=bool(attrs.get("active")),
                remain_g=remain_g if remain_g is not None and remain_g >= 0 else None,
                colors=colors,
            )
        )
    return trays


def _tray_location(
    dev_reg: dr.DeviceRegistry,
    entry: er.RegistryEntry,
    match: re.Match[str],
    attrs: Any,
) -> tuple[int, str, str, str] | None:
    """(cloud amsId, 0-based slotId, printer name, AMS model) of a tray sensor."""
    # The AMS index (cloud amsId) comes from ha-bambulab's device name:
    # regular units are named 1-based (AMS_1 -> 0), AMS HT keeps 128+. An AMS
    # built into the printer is named after its model (AMS_3H) instead.
    device = dev_reg.async_get(entry.device_id) if entry.device_id else None
    if device is None:
        return None
    ams_id = BUILTIN_AMS_ID.get(device.model or "")
    if ams_id is None:
        index_match = _AMS_DEVICE_INDEX_RE.search(device.name or "")
        if index_match is None:
            _LOGGER.debug("Cannot derive the AMS index for %s", entry.entity_id)
            return None
        n = int(index_match.group("n"))
        ams_id = n - 1 if n < 128 else n
    printer_name = match.group("dev")
    printer_dev = dev_reg.async_get(device.via_device_id) if device.via_device_id else None
    if printer_dev is not None:
        printer_name = printer_dev.name_by_user or printer_dev.name or printer_name
    try:
        slot_id = str(max(0, int(attrs.get("slot") or match.group("n")) - 1))
    except (TypeError, ValueError):
        slot_id = str(int(match.group("n")) - 1)
    return ams_id, slot_id, printer_name, device.model or ""


@dataclass(frozen=True)
class TraySlot:
    """Cloud position of one AMS tray sensor, whatever spool it holds."""

    printer_serial: str
    printer_name: str
    ams_model: str
    ams_id: int
    slot_id: str

    @property
    def location(self) -> str:
        return f"{self.printer_name} {self.ams_model or 'AMS'} slot {int(self.slot_id) + 1}"


@dataclass(frozen=True)
class TraySlotState:
    """What an AMS slot holds right now, per the printer integration."""

    slot: TraySlot
    empty: bool
    tray_uuid: str  # 32-hex uuid of an official spool, "" otherwise


def scan_tray_slots(hass: HomeAssistant) -> list[TraySlotState]:
    """Every AMS slot with a definite state (empty or loaded).

    Slots whose sensor is unavailable/unknown, or that report an unknown
    spool, are left out - nothing is concluded from them.
    """
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    slots: list[TraySlotState] = []
    for entry in ent_reg.entities.values():
        if entry.platform != BAMBULAB_DOMAIN or entry.domain != "sensor" or entry.disabled:
            continue
        match = _AMS_TRAY_RE.match(entry.unique_id or "")
        if match is None:
            continue
        state = hass.states.get(entry.entity_id)
        if state is None or state.state in ("unavailable", "unknown"):
            continue
        attrs = state.attributes
        if attrs.get("unknown"):
            continue
        location = _tray_location(dev_reg, entry, match, attrs)
        if location is None:
            continue
        ams_id, slot_id, printer_name, ams_model = location
        empty = bool(attrs.get("empty"))
        uuid = str(attrs.get("tray_uuid") or "").upper()
        slots.append(
            TraySlotState(
                TraySlot(match.group("serial"), printer_name, ams_model, ams_id, slot_id),
                empty,
                uuid if not empty and tray_has_rfid(attrs) else "",
            )
        )
    return slots


def tray_slot(hass: HomeAssistant, entity_id: str) -> TraySlot | None:
    """Position of an AMS tray sensor as the cloud stores it for a spool.

    The printer serial from the sensor's unique_id is the cloud `devId`
    (auto-register's ams/sync calls rely on the same identity).
    """
    entry = er.async_get(hass).async_get(entity_id)
    match = _AMS_TRAY_RE.match(entry.unique_id or "") if entry is not None else None
    if entry is None or match is None:
        return None
    state = hass.states.get(entity_id)
    location = _tray_location(
        dr.async_get(hass), entry, match, state.attributes if state is not None else {}
    )
    if location is None:
        return None
    ams_id, slot_id, printer_name, ams_model = location
    return TraySlot(match.group("serial"), printer_name, ams_model, ams_id, slot_id)


def build_ams_sync_item(
    tray: MountedTray, catalog: list[dict[str, Any]], colordb: BambuColorDB
) -> dict[str, Any]:
    """One `items[]` entry for ams/sync, mirroring Studio's AmsSyncItem.

    Field set verified live (2026-09-03): the server insists on `isSupport`
    and happily creates the spool with mount position from this shape.
    """
    entry = next((c for c in catalog if c.get("filament_id") == tray.filament_id), None)
    if entry is not None:
        vendor = entry.get("vendor") or "Bambu Lab"
        material = entry.get("material") or tray.material
        name = entry.get("name") or tray.material
    else:
        vendor = "Bambu Lab"
        material = tray.material
        name = re.sub(r"^Bambu\s+", "", tray.tray_name).strip() or material
    total = tray.tray_weight if tray.tray_weight > 0 else 1000
    net = tray.net_weight(total)
    if net is None:
        net = total
    color8 = normalize_hex(tray.color)
    color6 = color8[:7] or "#FFFFFF"
    colors8 = [h for h in (normalize_hex(c) for c in tray.all_colors) if h]
    item: dict[str, Any] = {
        "RFID": tray.tray_uuid,
        "createType": "ams",
        "filamentVendor": vendor,
        "filamentType": material,
        "filamentName": name,
        "filamentId": tray.filament_id,
        "isSupport": "support" in name.lower() or material.upper().endswith("-S"),
        "color": color6,
        "colorType": 2,
        "colors": colors8 or [color8 or color6],
        "rolls": 1,
        "netWeight": net,
        "totalNetWeight": total,
        "note": "",
        "amsSn": tray.ams_serial,
        "slotId": tray.slot_id,
        "amsId": tray.ams_id,
        "amsType": AMS_TYPE_BY_MODEL.get(tray.ams_model, 0),
    }
    # Studio derives trayIdName as "<filamentId minus GF prefix>-<color code>"
    # from the official color database (e.g. GFG00 + dark green -> "G00-G01").
    tray_code = official_tray_code(tray, colordb)
    if tray_code and len(tray.filament_id) > 2:
        item["trayIdName"] = f"{tray.filament_id[2:]}-{tray_code}"
    return item
