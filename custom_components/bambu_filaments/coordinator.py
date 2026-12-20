"""Data update coordinator for Bambu Filaments."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.core import Event, EventStateChangedData, State, callback
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import AuthExpired, BambuCloudClient, BambuCloudError
from .ams_register import (
    MountedTray,
    TraySlot,
    bambulab_available,
    build_ams_sync_item,
    official_tray_code,
    printer_busy,
    printer_progress,
    printer_running,
    TraySlotState,
    scan_mounted_rfid_trays,
    scan_tray_slots,
    tray_has_rfid,
    tray_slot,
    watched_entity_ids,
)
from .usage import (
    BackupSwitch,
    PendingRunout,
    UsageDeductor,
    find_mounted_manual_spool,
    is_external,
    slot_from_mapping,
    split_usage,
    switches_for_task,
)
from .colors import BambuColorDB
from .extras import SpoolExtras
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .share import ShareLink
    from .shop import BambuShopRange
from .const import (
    BUILTIN_AMS_ID,
    DEFAULT_AUTO_DEDUP,
    DEFAULT_COLOR_LANG,
    DEFAULT_SCAN_INTERVAL_MIN,
    DOMAIN,
    OPT_AUTO_DEDUP,
    OPT_AUTO_REGISTER,
    DEFAULT_AUTO_REGISTER,
    OPT_SYNC_REMAINING,
    DEFAULT_SYNC_REMAINING,
    OPT_EMPTY_PCT,
    DEFAULT_EMPTY_PCT,
    OPT_EMPTY_ON_RUNOUT,
    DEFAULT_EMPTY_ON_RUNOUT,
    RUNOUT_MAX_REMAIN_PCT,
    OPT_DEDUCT_USAGE,
    DEFAULT_DEDUCT_USAGE,
    REMAINING_PUSH_COOLDOWN_S,
    OPT_COLOR_LANG,
    OPT_SCAN_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)


def _hex6(color: Any) -> str:
    """Normalize a cloud color to bare RRGGBB (AMS spools may lack '#' or carry alpha)."""
    if not isinstance(color, str):
        return ""
    return color.lstrip("#").upper()[:6]


def _cloud_slot(spool: dict[str, Any]) -> tuple[Any, int | None, str] | None:
    """(devId, amsId, slotId) the cloud library shows for a spool, or None."""
    if not spool.get("inPrinter"):
        return None
    try:
        ams_id = int(spool.get("amsId"))
    except (TypeError, ValueError):
        ams_id = None
    return spool.get("devId"), ams_id, str(spool.get("slotId"))


def _cloud_slot_label(spool: dict[str, Any]) -> str:
    if not spool.get("inPrinter"):
        return "not loaded"
    name = spool.get("deviceName") or "?"
    slot = str(spool.get("slotId"))
    slot = str(int(slot) + 1) if slot.isdigit() else slot
    return f"{name} AMS {spool.get('amsId')} slot {slot}"


def spool_remaining_pct(spool: dict[str, Any]) -> int:
    """Derive remaining percent; the cloud only stores gram values."""
    net = spool.get("netWeight") or 0
    total = spool.get("totalNetWeight") or 0
    if not isinstance(net, (int, float)) or not isinstance(total, (int, float)) or total <= 0:
        return 0
    return max(0, min(100, round(net / total * 100)))


class BambuFilamentsCoordinator(DataUpdateCoordinator[dict[int, dict[str, Any]]]):
    """Polls the cloud filament inventory. Data is a dict keyed by spool id."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: BambuCloudClient,
        colordb: BambuColorDB,
    ) -> None:
        minutes = entry.options.get(OPT_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL_MIN)
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=timedelta(minutes=minutes),
        )
        self.client = client
        self.colordb = colordb
        # Registry id of the "Bambu Filament Library" hub device (set in
        # async_setup_entry before the platforms load).
        self.hub_device_id: str | None = None
        # Shared shop-range snapshot (None = option off) and this entry's
        # share link (None = share page off); both set in async_setup_entry.
        self.shop: BambuShopRange | None = None
        self.share: ShareLink | None = None
        self._catalog_cache: list[dict[str, Any]] | None = None
        self._catalog_cached_at: float = 0.0
        self._presets_cache: list[dict[str, Any]] | None = None
        self._presets_cached_at: float = 0.0
        # Auto-register bookkeeping: uuids we created ourselves (until the
        # cloud lists them) and uuids the user deleted while the spool was
        # still mounted (never re-create those until the spool is removed).
        self._registered_uuids: set[str] = set()
        self._skip_uuids: set[str] = set()
        self._uncertain_uuids: set[str] = set()
        self._mounted_known: set[str] = set()
        # Remaining-weight sync: last pushed (net, monotonic time) per uuid,
        # last seen AMS percent per uuid (for the empty-on-removal rule).
        self._last_push: dict[str, tuple[int, float]] = {}
        self._last_remain: dict[str, tuple[int, MountedTray]] = {}
        # uuids seen as the active tray while the printer was busy - kept
        # until the print ends, so a spool that ran out (and was possibly
        # switched away from by AMS backup) is still recognised on removal.
        self._printing_from: set[str] = set()
        # Progress snapshot per printer taken when a print stops - lets a
        # cancelled job be booked proportionally.
        self._last_progress: dict[str, tuple[int, datetime]] = {}
        # Tray sensors of slots without RFID that ran empty under a running
        # print, until the next AMS pass: slot + id of the manual spool the
        # library showed there at that moment.
        self._manual_runouts: dict[str, tuple[TraySlot, int]] = {}
        self.usage = UsageDeductor(hass, entry.entry_id)
        # Price and own image per spool - local data, the cloud has no field.
        self.extras = SpoolExtras(hass, entry.entry_id)
        self._unsub_listener = None
        self._listener_ids: set[str] = set()
        self._watched: dict[str, tuple[str, str]] = {}
        self._event_debouncer = Debouncer(
            hass, _LOGGER, cooldown=20, immediate=False,
            function=self.async_request_refresh,
        )

    @property
    def color_language(self) -> str:
        """Language of the official color names (option, else HA language)."""
        lang = (self.config_entry.options or {}).get(OPT_COLOR_LANG, DEFAULT_COLOR_LANG)
        return self.hass.config.language if lang == "auto" else lang

    def color_lookup(self, spool: dict[str, Any]) -> tuple[str | None, str | None]:
        """Localized official color name + Bambu color code for a spool."""
        colors = [c for c in (spool.get("colors") or [spool.get("color")]) if c]
        return self.colordb.lookup(
            spool.get("filamentId"), colors, self.color_language, spool.get("trayIdName")
        )

    def strict_color_code(self, spool: dict[str, Any]) -> str | None:
        """Bambu color code for an exact match (tray code or filament + colors)."""
        colors = [c for c in (spool.get("colors") or [spool.get("color")]) if c]
        return self.colordb.strict_code(spool.get("filamentId"), colors, spool.get("trayIdName"))

    async def _async_update_data(self) -> dict[int, dict[str, Any]]:
        try:
            spools = await self.hass.async_add_executor_job(self.client.get_spools)
        except AuthExpired as err:
            raise ConfigEntryAuthFailed(
                "Bambu cloud token expired - re-authentication required"
            ) from err
        except BambuCloudError as err:
            raise UpdateFailed(str(err)) from err
        data = {
            s["id"]: _sanitize_spool(s) for s in spools if isinstance(s.get("id"), int)
        }
        # Auto-dedup only acts on spools that are NEW relative to the previous
        # sync - the first refresh after (re)load establishes the baseline and
        # never deletes, so a restart can't mass-match the whole library.
        # AMS-driven steps first: a spool registered here is "new vs. the
        # previous sync" for the dedup step below, so pre-entered manual stock
        # gets consumed exactly as it would after Studio/Handy registered it.
        data = await self._async_ams_pass(data)
        if self.data is not None and self.config_entry.options.get(
            OPT_AUTO_DEDUP, DEFAULT_AUTO_DEDUP
        ):
            await self._async_dedup_manual(data)
        await self._async_deduct_usage(data)
        self.async_update_listener()
        return data

    # ------------------------------------------------------------ AMS bridge

    def _opt(self, key: str, default: Any) -> Any:
        return self.config_entry.options.get(key, default)

    async def _async_ams_pass(
        self, data: dict[int, dict[str, Any]]
    ) -> dict[int, dict[str, Any]]:
        """Everything that needs the Bambu Lab printer integration's AMS sensors."""
        want_register = self._opt(OPT_AUTO_REGISTER, DEFAULT_AUTO_REGISTER)
        want_remaining = self._opt(OPT_SYNC_REMAINING, DEFAULT_SYNC_REMAINING)
        empty_pct = int(self._opt(OPT_EMPTY_PCT, DEFAULT_EMPTY_PCT) or 0)
        runout = bool(self._opt(OPT_EMPTY_ON_RUNOUT, DEFAULT_EMPTY_ON_RUNOUT))
        if not (want_register or want_remaining or empty_pct or runout):
            return data
        if not bambulab_available(self.hass):
            return data
        trays = scan_mounted_rfid_trays(self.hass)
        if want_register:
            data = await self._async_register_ams(data, trays)
        if empty_pct or runout:
            await self._async_mark_removed_empty(data, trays, empty_pct, runout)
        if want_remaining and await self._async_sync_remaining(data, trays):
            data = await self._async_refetch(data)
        self._last_remain = {t.tray_uuid: (t.remain, t) for t in trays}
        self._track_printing_from(trays)
        manual_runouts, self._manual_runouts = self._manual_runouts, {}
        if runout and manual_runouts:
            await self._async_mark_manual_runout(data, manual_runouts)
        if want_remaining and await self._async_clear_stale_slots(data):
            data = await self._async_refetch(data)
        return data

    async def _async_refetch(
        self, data: dict[int, dict[str, Any]]
    ) -> dict[int, dict[str, Any]]:
        """Re-read the library after a write that moved spools around."""
        try:
            spools = await self.hass.async_add_executor_job(self.client.get_spools)
        except (AuthExpired, BambuCloudError) as err:
            _LOGGER.debug("Re-fetch after AMS sync failed: %s", err)
            return data
        return {
            s["id"]: _sanitize_spool(s) for s in spools if isinstance(s.get("id"), int)
        }

    async def _async_clear_stale_slots(self, data: dict[int, dict[str, Any]]) -> bool:
        """Free cloud slots whose spool is no longer in that AMS slot.

        The cloud keeps a spool's slot until Studio or Handy (when open)
        report it unplugged. When the printer integration says the slot is
        empty - or, for an RFID spool, holds a different spool - the slot is
        freed the way Studio does it. The spool, its weight and its library
        entry stay; only the slot assignment goes. Slots with an unclear
        state (sensor unavailable, unknown spool) are left alone, and so are
        manual spools: their slot is set by hand in Studio/Handy and usage
        booking relies on it.
        """
        slots = {
            (s.slot.printer_serial, s.slot.ams_id, s.slot.slot_id): s
            for s in scan_tray_slots(self.hass)
        }
        if not slots:
            return False
        by_printer: dict[str, list[tuple[dict[str, Any], TraySlotState]]] = {}
        for spool in data.values():
            rfid = str(spool.get("RFID") or "").upper()
            if not rfid or not spool.get("inPrinter") or not spool.get("amsSn"):
                continue
            key = _cloud_slot(spool)
            state = slots.get(key) if key else None
            if state is None:
                continue
            if state.empty or state.tray_uuid != rfid:
                by_printer.setdefault(key[0], []).append((spool, state))
        cleared = False
        for dev_id, entries in by_printer.items():
            mappings = [
                {
                    "amsSn": spool["amsSn"],
                    "slotId": str(spool["slotId"]),
                    "amsId": int(spool["amsId"]),
                    "amsType": int(spool.get("amsType") or 0),
                    "spoolId": None,
                }
                for spool, _ in entries
            ]
            try:
                await self.hass.async_add_executor_job(
                    self.client.slot_mappings_sync, dev_id, mappings
                )
            except (AuthExpired, BambuCloudError) as err:
                _LOGGER.warning(
                    "Freeing stale AMS slots of %s failed: %s",
                    entries[0][1].slot.printer_name, err,
                )
                continue
            cleared = True
            for spool, state in entries:
                _LOGGER.info(
                    "Slot sync: %s %s %s is no longer in %s (%s) - slot freed in the "
                    "cloud library, spool and weight kept",
                    spool.get("filamentVendor"), spool.get("filamentName"), spool.get("color"),
                    state.slot.location, "slot empty" if state.empty else "other spool loaded",
                )
        return cleared

    def _track_printing_from(self, trays: list[MountedTray]) -> None:
        """Remember which mounted spools a running/paused print draws from."""
        busy_serials = {t.printer_serial for t in trays if printer_busy(self.hass, t.printer_serial)}
        for tray in trays:
            if tray.printer_serial in busy_serials:
                if tray.active:
                    self._printing_from.add(tray.tray_uuid)
            else:
                # Print over: a spool still sitting in an idle printer was not
                # consumed to the end - forget it.
                self._printing_from.discard(tray.tray_uuid)

    @callback
    def async_update_listener(self) -> None:
        """(Re)subscribe to the printer integration's tray/status sensors.

        A change there (spool inserted/removed, AMS weight step, print ended)
        triggers a debounced refresh instead of waiting for the next poll.
        """
        wanted: dict[str, tuple[str, str]] = {}
        if bambulab_available(self.hass) and (
            self._opt(OPT_AUTO_REGISTER, DEFAULT_AUTO_REGISTER)
            or self._opt(OPT_SYNC_REMAINING, DEFAULT_SYNC_REMAINING)
            or int(self._opt(OPT_EMPTY_PCT, DEFAULT_EMPTY_PCT) or 0)
            or self._opt(OPT_EMPTY_ON_RUNOUT, DEFAULT_EMPTY_ON_RUNOUT)
            or self._opt(OPT_DEDUCT_USAGE, DEFAULT_DEDUCT_USAGE)
        ):
            wanted = watched_entity_ids(self.hass)
        if set(wanted) == self._listener_ids:
            return
        if self._unsub_listener is not None:
            self._unsub_listener()
            self._unsub_listener = None
        self._listener_ids = set(wanted)
        self._watched = wanted
        if wanted:
            self._unsub_listener = async_track_state_change_event(
                self.hass, list(wanted), self._handle_bambulab_event
            )

    @callback
    def _handle_bambulab_event(self, event: Event[EventStateChangedData]) -> None:
        new = event.data.get("new_state")
        old = event.data.get("old_state")
        if new is None:
            return
        serial, kind = self._watched.get(event.data["entity_id"], ("", ""))
        if kind == "tray" and old is not None:
            self._note_manual_runout(event.data["entity_id"], serial, old, new)
            self._track_backup_switch(event.data["entity_id"], serial, old, new)
        if kind == "status" and old is not None and old.state != new.state:
            # A print just stopped: remember how far it got, so a cancelled
            # job can be booked proportionally (the cloud only knows the plan).
            if old.state in ("running", "pause") and new.state not in ("running", "pause"):
                progress = printer_progress(self.hass, serial)
                if progress is not None:
                    self._last_progress[serial] = (progress, dt_util.utcnow())
                self.usage.drop_pending(serial)
        elif old is not None and old.state == new.state and old.attributes == new.attributes:
            return
        self.hass.async_create_task(self._event_debouncer.async_call())

    @callback
    def _note_manual_runout(self, entity_id: str, serial: str, old: State, new: State) -> None:
        """Remember a slot without RFID that runs empty under a running print.

        The AMS reports no remaining percentage for these spools, so the
        active slot turning empty while the printer prints is the runout
        signal; a removal while the print is paused counts as a filament
        change. The spool is looked up now: Bambu Studio, when open, drops
        the slot assignment of an emptied slot within seconds.
        """
        if not (
            self._opt(OPT_EMPTY_ON_RUNOUT, DEFAULT_EMPTY_ON_RUNOUT)
            and new.attributes.get("empty")
            and not old.attributes.get("empty")
            and old.attributes.get("active")
            and not tray_has_rfid(old.attributes)
            and printer_running(self.hass, serial)
        ):
            return
        slot = tray_slot(self.hass, entity_id)
        if slot is None:
            return
        spool = find_mounted_manual_spool(
            self.data or {}, slot.printer_serial, slot.ams_id, slot.slot_id
        )
        if spool is None:
            _LOGGER.debug("Runout in %s, but the library shows no manual spool there", slot.location)
            return
        self._manual_runouts[entity_id] = (slot, spool["id"])

    @callback
    def _track_backup_switch(self, entity_id: str, serial: str, old: State, new: State) -> None:
        """Notice an AMS backup switch, so usage booking can split the job.

        Step 1: the active slot of a running print reports empty. Step 2:
        another slot with the same profile and color becomes the active one -
        the AMS continues from its backup spool. The print progress at step 2
        is where the job's grams move from one spool to the other (the slot
        reports empty while the tube still holds filament).
        """
        if not self._opt(OPT_DEDUCT_USAGE, DEFAULT_DEDUCT_USAGE):
            return
        was_empty = bool(old.attributes.get("empty"))
        is_empty = bool(new.attributes.get("empty"))
        if is_empty and not was_empty:
            if not (old.attributes.get("active") and printer_running(self.hass, serial)):
                return
            slot = tray_slot(self.hass, entity_id)
            if slot is None:
                return
            spool = find_mounted_manual_spool(
                self.data or {}, slot.printer_serial, slot.ams_id, slot.slot_id
            )
            self.usage.set_pending(serial, PendingRunout(
                pos=(slot.ams_id, int(slot.slot_id)),
                filament_id=str(old.attributes.get("filament_id") or ""),
                color=_hex6(old.attributes.get("color")),
                spool_id=spool["id"] if spool is not None else None,
                when=dt_util.utcnow(),
            ))
            return
        pending = self.usage.pending.get(serial)
        if pending is None or is_empty:
            return
        if not (new.attributes.get("active") and not old.attributes.get("active")):
            return
        slot = tray_slot(self.hass, entity_id)
        if slot is None:
            return
        pos = (slot.ams_id, int(slot.slot_id))
        if pos == pending.pos:
            # The run-out slot was refilled and feeds again - no backup switch.
            self.usage.drop_pending(serial)
            return
        if (
            str(new.attributes.get("filament_id") or "") != pending.filament_id
            or _hex6(new.attributes.get("color")) != pending.color
        ):
            return  # another filament of a multi-color print, not the backup
        self.usage.drop_pending(serial)
        progress = printer_progress(self.hass, serial)
        if progress is None:
            _LOGGER.debug("Backup switch to %s seen, but the print progress is unknown", slot.location)
            return
        self.usage.add_switch(
            BackupSwitch(
                printer_serial=serial,
                from_pos=pending.pos,
                to_pos=pos,
                fraction=max(0.0, min(1.0, progress / 100)),
                when=dt_util.utcnow(),
                spool_id=pending.spool_id,
            )
        )
        _LOGGER.info(
            "AMS backup switch at %s %%: the print continues from %s - the job "
            "will be booked against both spools", progress, slot.location,
        )

    async def async_shutdown(self) -> None:
        if self._unsub_listener is not None:
            self._unsub_listener()
            self._unsub_listener = None
        self._event_debouncer.async_shutdown()  # @callback, not a coroutine
        await super().async_shutdown()

    async def _async_sync_remaining(
        self, data: dict[int, dict[str, Any]], trays: list[MountedTray]
    ) -> bool:
        """Push the AMS remaining weight and slot of known RFID spools to the cloud.

        Mirrors Studio's auto push: skip when unchanged, 10 min cooldown per
        spool while the printer is busy, immediate when idle or at 0 %. A
        spool the cloud shows in another slot (moved, or not loaded at all)
        is pushed right away, weight changed or not - the cloud then also
        frees that slot for whatever spool it showed there before. Returns
        True when a slot changed, so the caller re-reads the library.
        """
        by_rfid = {
            str(s.get("RFID") or "").upper(): s for s in data.values() if s.get("RFID")
        }
        now = self.hass.loop.time()
        by_printer: dict[str, list[tuple[MountedTray, dict[str, Any], int, bool]]] = {}
        for tray in trays:
            spool = by_rfid.get(tray.tray_uuid)
            if spool is None:
                continue
            moved = _cloud_slot(spool) != (tray.printer_serial, tray.ams_id, tray.slot_id)
            stored = int(spool.get("netWeight") or 0)
            total = spool.get("totalNetWeight")
            if not isinstance(total, (int, float)) or total <= 0:
                total = tray.tray_weight if tray.tray_weight > 0 else 1000
            net = tray.net_weight(int(total))
            if net is None:
                net = stored  # AMS weight unknown: keep the library's
            if not moved:
                if net == stored:
                    continue
                last = self._last_push.get(tray.tray_uuid)
                if last is not None and last[0] == net:
                    continue
                if (
                    net > 0
                    and last is not None
                    and now - last[1] < REMAINING_PUSH_COOLDOWN_S
                    and printer_busy(self.hass, tray.printer_serial)
                ):
                    continue
            by_printer.setdefault(tray.printer_serial, []).append((tray, spool, net, moved))
        if not by_printer:
            return False
        any_moved = False
        try:
            catalog = await self.async_get_catalog()
        except (AuthExpired, BambuCloudError):
            catalog = []
        for dev_id, entries in by_printer.items():
            items = []
            for tray, spool, net, _moved in entries:
                item = build_ams_sync_item(tray, catalog, self.colordb)
                # Keep the library's identity/total - only the weight comes from the AMS.
                item.update(
                    filamentVendor=spool.get("filamentVendor") or item["filamentVendor"],
                    filamentType=spool.get("filamentType") or item["filamentType"],
                    filamentName=spool.get("filamentName") or item["filamentName"],
                    netWeight=net,
                    totalNetWeight=int(spool.get("totalNetWeight") or item["totalNetWeight"]),
                    note=spool.get("note") or "",
                )
                if spool.get("trayIdName"):
                    item["trayIdName"] = spool["trayIdName"]
                if not _moved and spool.get("amsSn"):
                    # The cloud keys slots by amsSn + slotId: a weight update
                    # must never point at another slot than the stored one.
                    item["amsSn"] = spool["amsSn"]
                items.append(item)
            try:
                await self.hass.async_add_executor_job(self.client.ams_sync, dev_id, items)
            except (AuthExpired, BambuCloudError) as err:
                _LOGGER.warning("Remaining sync for %s failed: %s", entries[0][0].printer_name, err)
                continue
            for tray, spool, net, moved in entries:
                if moved:
                    any_moved = True
                    _LOGGER.info(
                        "Slot sync: %s %s %s is now in %s (library showed: %s)",
                        spool.get("filamentVendor"), spool.get("filamentName"),
                        spool.get("color"), tray.location, _cloud_slot_label(spool),
                    )
                if net == int(spool.get("netWeight") or 0):
                    continue
                self._last_push[tray.tray_uuid] = (net, now)
                _LOGGER.info(
                    "Remaining sync: %s %s %s in %s -> %s g (AMS %s %%, was %s g)%s",
                    spool.get("filamentVendor"), spool.get("filamentName"), spool.get("color"),
                    tray.location, net, tray.remain, spool.get("netWeight"),
                    " - spool is now empty" if net == 0 else "",
                )
                spool["netWeight"] = net
                if net == 0:
                    spool["depleted"] = True
        return any_moved

    async def _async_mark_removed_empty(
        self,
        data: dict[int, dict[str, Any]],
        trays: list[MountedTray],
        pct: int,
        runout: bool,
    ) -> None:
        """Book a spool as empty when it leaves the AMS under a runout condition.

        Runout rule: the spool was the active tray of a running/paused print
        (and stays remembered until that print ends, so an AMS backup switch
        does not hide it) and is now gone from the AMS. Real leftovers survive
        because a spool removed after the print finished is never touched;
        a spool pulled mid-print with plenty left is a filament change.
        Percent rule (optional, off by default): last reading <= pct %.
        """
        mounted = {t.tray_uuid for t in trays}
        by_rfid = {
            str(s.get("RFID") or "").upper(): s for s in data.values() if s.get("RFID")
        }
        for uuid, (remain, tray) in self._last_remain.items():
            if uuid in mounted:
                continue
            was_printing = uuid in self._printing_from
            self._printing_from.discard(uuid)
            reason = None
            if runout and was_printing:
                if 0 <= remain <= RUNOUT_MAX_REMAIN_PCT or remain < 0:
                    reason = f"removed while a print was drawing from it (last reading {remain} %)"
                else:
                    _LOGGER.info(
                        "Spool %s %s %s was removed from %s mid-print with %s %% left - "
                        "treated as a filament change, not a runout",
                        tray.tray_name, tray.material, tray.color, tray.location, remain,
                    )
            if reason is None and pct and 0 <= remain <= pct:
                reason = f"removed with {remain} % left (<= {pct} %)"
            if reason is None:
                continue
            spool = by_rfid.get(uuid)
            if spool is None or int(spool.get("netWeight") or 0) == 0:
                continue
            try:
                await self.hass.async_add_executor_job(
                    self.client.update_spool,
                    {"id": spool["id"], "filamentName": spool.get("filamentName") or "", "netWeight": 0},
                )
            except (AuthExpired, BambuCloudError) as err:
                _LOGGER.warning("Could not mark removed spool %s as empty: %s", spool["id"], err)
                continue
            spool["netWeight"] = 0
            spool["depleted"] = True
            _LOGGER.info(
                "Spool %s %s %s %s from %s - marked empty",
                spool.get("filamentVendor"), spool.get("filamentName"), spool.get("color"),
                reason, tray.location,
            )

    async def _async_mark_manual_runout(
        self,
        data: dict[int, dict[str, Any]],
        runouts: dict[str, tuple[TraySlot, int]],
    ) -> None:
        """Runout rule for spools without RFID (slots noted by the tray listener).

        The manual spool the library showed in the slot is set to 0 g if the
        slot is still empty (a short sensor dropout is no runout) and the
        spool is not assigned to another slot by now. An assignment Studio
        dropped in the meantime does not matter.
        """
        for entity_id, (slot, spool_id) in runouts.items():
            state = self.hass.states.get(entity_id)
            if state is None or not state.attributes.get("empty"):
                _LOGGER.debug("%s is no longer empty - not treated as a runout", slot.location)
                continue
            spool = data.get(spool_id)
            if spool is None or spool.get("RFID") or int(spool.get("netWeight") or 0) == 0:
                continue
            same_slot = (
                spool.get("devId") == slot.printer_serial
                and str(spool.get("amsId")) == str(slot.ams_id)
                and str(spool.get("slotId")) == slot.slot_id
            )
            if spool.get("inPrinter") and not same_slot:
                continue
            try:
                await self.hass.async_add_executor_job(
                    self.client.update_spool,
                    {"id": spool["id"], "filamentName": spool.get("filamentName") or "", "netWeight": 0},
                )
            except (AuthExpired, BambuCloudError) as err:
                _LOGGER.warning("Could not mark run-out spool %s as empty: %s", spool["id"], err)
                continue
            _LOGGER.info(
                "Spool %s %s %s ran out in %s during a print - marked empty (was %s g)",
                spool.get("filamentVendor"), spool.get("filamentName"),
                spool.get("displayName") or spool.get("color"), slot.location,
                spool.get("netWeight"),
            )
            spool["netWeight"] = 0
            spool["depleted"] = True

    # ------------------------------------------------------- usage booking

    async def _async_deduct_usage(self, data: dict[int, dict[str, Any]]) -> None:
        """Book finished cloud print jobs against mounted manual spools."""
        enabled = bool(self._opt(OPT_DEDUCT_USAGE, DEFAULT_DEDUCT_USAGE))
        await self.usage.async_set_enabled(enabled)
        if not enabled:
            return
        await self.usage.async_prune(dt_util.utcnow())
        try:
            tasks = await self.hass.async_add_executor_job(self.client.get_tasks, 30)
        except (AuthExpired, BambuCloudError) as err:
            _LOGGER.debug("Usage booking: fetching print jobs failed: %s", err)
            return
        self.usage.forget_parts_except({t.get("id") for t in tasks})
        for task in self.usage.select_tasks(tasks):
            factor = 1.0
            if task.get("status") != 2:
                factor = self._cancelled_factor(task)
                if factor is None:
                    _LOGGER.info(
                        "Usage booking: skipped cancelled job %s (%s) - progress unknown",
                        task.get("id"), task.get("title"),
                    )
                    await self.usage.async_mark_done(task["id"])
                    continue
            # The cloud only knows the planned slot; an AMS backup switch
            # seen during the job moves the rest of it to the backup slot.
            switches = switches_for_task(task, self.usage.switches)
            # Parts settled in an earlier attempt (the cloud rejected another
            # part of this job then) are not booked a second time.
            settled = self.usage.settled_parts(task["id"])
            booked = True
            for index, item in enumerate(task.get("amsDetailMapping") or []):
                if not isinstance(item, dict):
                    continue
                try:
                    planned = float(item.get("weight") or 0)
                except (TypeError, ValueError):
                    continue
                if planned <= 0 or factor <= 0:
                    continue
                position = slot_from_mapping(item)
                if position is None:
                    _LOGGER.debug("Usage booking: job %s entry without slot: %s", task.get("id"), item)
                    continue
                parts = split_usage(position, factor, switches)
                for pos, share, fallback_id in parts:
                    key = f"{index}:{pos[0]}:{pos[1]}"
                    if key in settled:
                        continue
                    if await self._async_book_usage(
                        data, task, item, pos, planned * share, fallback_id,
                        cancelled_at=None if factor == 1.0 else factor,
                        split=len(parts) > 1 or pos != position,
                    ):
                        settled.add(key)
                    else:
                        booked = False
            if booked:
                await self.usage.async_mark_done(task["id"], switches)
            else:
                await self.usage.async_set_settled_parts(task["id"], settled)

    async def _async_book_usage(
        self,
        data: dict[int, dict[str, Any]],
        task: dict[str, Any],
        item: dict[str, Any],
        pos: tuple[int, int],
        grams: float,
        fallback_id: int | None,
        *,
        cancelled_at: float | None,
        split: bool,
    ) -> bool:
        """Book `grams` of a job against the manual spool in one slot.

        Returns False only when the cloud rejected the update (that part
        is retried with the next sync); everything else is settled, and
        what could not be booked is logged.
        """
        where = f"{task.get('deviceName') or 'printer'} {_pos_label(pos)}"
        spool = find_mounted_manual_spool(data, task.get("deviceId"), *pos)
        if spool is None and fallback_id is not None:
            # Studio unbinds a run-out slot within seconds; the spool noted
            # at the runout is still the one this part came from.
            candidate = data.get(fallback_id)
            if candidate and not candidate.get("RFID") and not candidate.get("inPrinter"):
                spool = candidate
        if spool is None:
            if self._slot_holds_rfid(data, task.get("deviceId"), pos):
                _LOGGER.log(
                    # Nobody tracks an RFID spool on the external holder, so
                    # that one is worth a visible line.
                    logging.INFO if is_external(pos[0]) else logging.DEBUG,
                    "Usage booking: job %s used an RFID spool in %s - only manual spools are booked",
                    task.get("id"), where,
                )
            else:
                _LOGGER.warning(
                    "Usage booking: job %s (%s) used %s g from %s, but the library "
                    "shows no spool in that slot - not booked",
                    task.get("id"), task.get("title"), round(grams, 1), where,
                )
            return True
        fid_task, fid_spool = item.get("filamentId") or "", spool.get("filamentId") or ""
        if fid_task and fid_spool and fid_task != fid_spool:
            _LOGGER.warning(
                "Usage booking: job %s used %s in %s but the library has %s "
                "(%s %s) there - not booked",
                task.get("id"), fid_task, where,
                fid_spool, spool.get("filamentVendor"), spool.get("filamentName"),
            )
            return True
        previous = (self.data or {}).get(spool["id"])
        if self.usage.foreign_change_detected(previous, spool, grams):
            _LOGGER.info(
                "Usage booking: spool %s already lost ~%s g since the last sync - "
                "job %s not booked twice",
                spool["id"], round(grams), task.get("id"),
            )
            return True
        old_net = int(round(float(spool.get("netWeight") or 0)))
        new_net = max(0, int(round(float(spool.get("netWeight") or 0) - grams)))
        if new_net != old_net:
            try:
                await self.hass.async_add_executor_job(
                    self.client.update_spool,
                    {"id": spool["id"], "filamentName": spool.get("filamentName") or "", "netWeight": new_net},
                )
            except (AuthExpired, BambuCloudError) as err:
                _LOGGER.warning("Usage booking: cloud rejected update for spool %s: %s", spool["id"], err)
                return False
        notes = []
        if cancelled_at is not None:
            notes.append(f"cancelled at {int(cancelled_at * 100)} %")
        if split:
            notes.append("split at the AMS backup switch, estimated from the print progress")
        _LOGGER.info(
            "Usage booking: job %s (%s) used %s g of %s %s %s in %s - %s g -> %s g%s",
            task.get("id"), task.get("title"), round(grams, 1),
            spool.get("filamentVendor"), spool.get("filamentName"), spool.get("displayName") or spool.get("color"),
            where, spool.get("netWeight"), new_net,
            f" ({'; '.join(notes)})" if notes else "",
        )
        spool["netWeight"] = new_net
        if new_net == 0:
            spool["depleted"] = True
        return True

    def _slot_holds_rfid(
        self, data: dict[int, dict[str, Any]], dev_id: Any, pos: tuple[int, int]
    ) -> bool:
        """An RFID spool sits in that slot.

        In an AMS the printer side tracks its weight. The external holder has
        no RFID reader: there only the library knows, by slotId alone.
        """
        external = is_external(pos[0])
        for spool in data.values():
            if (
                spool.get("RFID")
                and spool.get("inPrinter")
                and spool.get("devId") == dev_id
                and (external or str(spool.get("amsId")) == str(pos[0]))
                and str(spool.get("slotId")) == str(pos[1])
            ):
                return True
        if external or not bambulab_available(self.hass):
            return False
        return any(
            tray.printer_serial == dev_id and tray.ams_id == pos[0] and str(tray.slot_id) == str(pos[1])
            for tray in scan_mounted_rfid_trays(self.hass)
        )

    def _cancelled_factor(self, task: dict[str, Any]) -> float | None:
        """Share of a cancelled job that was printed, from the progress snapshot."""
        from .usage import parse_task_time

        ended = parse_task_time(task.get("endTime"))
        for serial, (progress, when) in self._last_progress.items():
            if task.get("deviceId") != serial:
                continue
            if ended is not None and abs((ended - when).total_seconds()) > 900:
                continue
            return max(0.0, min(1.0, progress / 100))
        return None

    async def _async_register_ams(
        self, data: dict[int, dict[str, Any]], trays: list[MountedTray]
    ) -> dict[int, dict[str, Any]]:
        """Create library entries for RFID spools that sit in an AMS but are unknown.

        Data comes from the Bambu Lab printer integration's slot sensors; the
        cloud RFID equals the tray uuid. Spools the user deleted while they
        were still loaded are remembered and left alone until unloaded.
        """
        mounted = {t.tray_uuid for t in trays}
        known = {
            str(s.get("RFID") or "").upper() for s in data.values() if s.get("RFID")
        }
        # A uuid that was mounted AND in the library last time but is gone
        # from the library now was deleted on purpose - do not resurrect it.
        self._skip_uuids |= (self._mounted_known & mounted) - known
        self._skip_uuids &= mounted
        self._registered_uuids &= mounted - known
        self._mounted_known = mounted & known
        missing = [
            t for t in trays
            if t.tray_uuid not in known
            and t.tray_uuid not in self._skip_uuids
            and t.tray_uuid not in self._registered_uuids
        ]
        # Only spools whose official color is certain: the printer
        # integration does not pass on the tag's tray code, and some tags
        # carry a hex that differs from the color database (PLA Wood
        # Rosewood). Such a spool is left to Bambu Handy / Studio, which read
        # the tray code from the printer.
        self._uncertain_uuids &= mounted - known
        certain = []
        for tray in missing:
            if official_tray_code(tray, self.colordb):
                certain.append(tray)
            elif tray.tray_uuid not in self._uncertain_uuids:
                self._uncertain_uuids.add(tray.tray_uuid)
                _LOGGER.info(
                    "Auto-register: %s %s in %s is not in the official color database "
                    "(filament %s, colors %s) - not added; Bambu Handy or Studio will "
                    "add it with the exact color",
                    tray.tray_name, tray.color, tray.location, tray.filament_id,
                    ", ".join(tray.all_colors),
                )
        missing = certain
        if not missing:
            return data
        try:
            catalog = await self.async_get_catalog()
        except (AuthExpired, BambuCloudError):
            catalog = []
        created = 0
        by_printer: dict[str, list[MountedTray]] = {}
        for tray in missing:
            by_printer.setdefault(tray.printer_serial, []).append(tray)
        for dev_id, dev_trays in by_printer.items():
            items = [build_ams_sync_item(t, catalog, self.colordb) for t in dev_trays]
            try:
                result = await self.hass.async_add_executor_job(
                    self.client.ams_sync, dev_id, items
                )
            except (AuthExpired, BambuCloudError) as err:
                _LOGGER.warning(
                    "Auto-register: AMS sync for %s rejected (%s): %s",
                    dev_trays[0].printer_name,
                    ", ".join(t.location for t in dev_trays),
                    err,
                )
                continue
            made = {str(r).upper() for r in (result.get("createdRFIDs") or [])}
            for tray, item in zip(dev_trays, items):
                self._registered_uuids.add(tray.tray_uuid)
                if tray.tray_uuid in made:
                    created += 1
                    _LOGGER.info(
                        "Auto-register: added RFID spool %s %s %s (%s, %s/%s g) found in %s "
                        "to the cloud library",
                        item["filamentVendor"], item["filamentName"], item["color"],
                        item["filamentId"], item["netWeight"], item["totalNetWeight"],
                        tray.location,
                    )
                else:
                    _LOGGER.debug(
                        "Auto-register: cloud did not report %s in %s as created: %s",
                        tray.tray_uuid, tray.location, result,
                    )
        if not created:
            return data
        try:
            spools = await self.hass.async_add_executor_job(self.client.get_spools)
        except (AuthExpired, BambuCloudError) as err:
            _LOGGER.debug("Auto-register: re-fetch after create failed: %s", err)
            return data
        return {
            s["id"]: _sanitize_spool(s) for s in spools if isinstance(s.get("id"), int)
        }

    async def _async_dedup_manual(self, data: dict[int, dict[str, Any]]) -> None:
        """For each newly appeared AMS spool, delete ONE matching full manual spool.

        The cloud creates a fresh spool keyed by RFID whenever an official
        spool is first loaded into an AMS; a manually pre-created entry for
        that spool can never be matched by Bambu and would stay behind as a
        duplicate. This removes exactly one full manual twin per new AMS spool.
        """
        new_ams = [
            spool
            for sid, spool in data.items()
            if sid not in self.data and spool.get("createType") == "ams"
        ]
        for ams_spool in new_ams:
            twin = self._find_manual_twin(ams_spool, data)
            if twin is None:
                continue
            try:
                await self.hass.async_add_executor_job(
                    self.client.delete_spools, [twin["id"]]
                )
            except (AuthExpired, BambuCloudError) as err:
                _LOGGER.warning(
                    "Auto-dedup: could not delete manual spool %s: %s", twin["id"], err
                )
                continue
            data.pop(twin["id"], None)
            await self.extras.async_replace(twin["id"], ams_spool["id"])
            _LOGGER.info(
                "Auto-dedup: new AMS spool %s (%s %s %s) adopted manual spool %s - "
                "deleted the manual duplicate",
                ams_spool.get("id"),
                ams_spool.get("filamentVendor"),
                ams_spool.get("filamentName"),
                ams_spool.get("color"),
                twin["id"],
            )

    def _find_manual_twin(
        self, ams_spool: dict[str, Any], data: dict[int, dict[str, Any]]
    ) -> dict[str, Any] | None:
        """A full, manually created spool of the same product and color.

        Same color = same hex, or the same Bambu color code: the RFID tag of
        some official spools carries a hex that differs from the database
        (PLA Wood Rosewood), so a manual entry created by color code would
        never match by hex alone.
        """

        def _norm(value: Any) -> str:
            return str(value or "").strip().lower()

        ams_code = self.strict_color_code(ams_spool)

        def _same_color(spool: dict[str, Any]) -> bool:
            if _hex6(spool.get("color")) == _hex6(ams_spool.get("color")):
                return True
            return ams_code is not None and self.strict_color_code(spool) == ams_code

        candidates = [
            spool
            for spool in data.values()
            if spool.get("createType") == "manual"
            and _norm(spool.get("filamentVendor")) == _norm(ams_spool.get("filamentVendor"))
            and _norm(spool.get("filamentId")) == _norm(ams_spool.get("filamentId"))
            and _same_color(spool)
            and isinstance(spool.get("totalNetWeight"), (int, float))
            and (spool.get("totalNetWeight") or 0) > 0
            and (spool.get("netWeight") or 0) >= spool["totalNetWeight"]
        ]
        if not candidates:
            return None
        # Prefer an untouched entry (no note, no custom name); oldest id first
        # so personalized spools survive the longest.
        candidates.sort(
            key=lambda s: (bool(s.get("note")), bool(s.get("displayName")), s.get("id", 0))
        )
        return candidates[0]

    async def async_get_catalog(self) -> list[dict[str, Any]]:
        """Normalized create-catalog entries, cached for an hour."""
        now = self.hass.loop.time()
        if self._catalog_cache is None or now - self._catalog_cached_at > 3600:
            raw = await self.hass.async_add_executor_job(self.client.get_catalog)
            self._catalog_cache = [
                {
                    "vendor": e.get("filamentVendor"),
                    "material": e.get("filamentType"),
                    "name": e.get("filamentName"),
                    "filament_id": e.get("filamentId"),
                }
                for e in raw.get("filamentSettings") or []
                if isinstance(e, dict)
            ]
            self._catalog_cached_at = now
        return self._catalog_cache

    async def async_get_user_presets(self) -> list[dict[str, Any]]:
        """The account's own filament presets (Studio user presets), cached for an hour.

        Only offered as slicer profiles in the card; never used for the
        vendor/product validation of the official catalog. A failure is not
        fatal: the card then simply shows no own presets.
        """
        now = self.hass.loop.time()
        if self._presets_cache is not None and now - self._presets_cached_at <= 3600:
            return self._presets_cache
        try:
            raw = await self.hass.async_add_executor_job(self.client.get_user_presets)
        except AuthExpired:
            raise
        except BambuCloudError as err:
            _LOGGER.debug("Own filament presets unavailable: %s", err)
            return self._presets_cache or []
        filament = raw.get("filament") if isinstance(raw, dict) else None
        private = filament.get("private") if isinstance(filament, dict) else None
        presets: dict[str, dict[str, Any]] = {}
        for entry in private or []:
            if not isinstance(entry, dict):
                continue
            filament_id = str(entry.get("filament_id") or "")
            # One preset exists per printer/nozzle variant ("Name @BBL P2S"),
            # all sharing the filament_id the spool links to - keep one.
            if not filament_id or filament_id in presets:
                continue
            name = str(entry.get("name") or filament_id).split(" @")[0].strip()
            presets[filament_id] = {
                "vendor": _first(entry.get("filament_vendor")),
                "material": _first(entry.get("filament_type")),
                "name": name or filament_id,
                "filament_id": filament_id,
            }
        self._presets_cache = sorted(presets.values(), key=lambda p: p["name"].lower())
        self._presets_cached_at = now
        return self._presets_cache


def _pos_label(pos: tuple[int, int]) -> str:
    """'AMS 1 slot 2' / 'AMS HT 1' / 'AMS 3H slot 5' / 'external spool' from a cloud (amsId, slotId) position."""
    ams, slot = pos
    for model, ams_id in BUILTIN_AMS_ID.items():
        if ams == ams_id:
            return f"{model} slot {slot + 1}"
    if is_external(ams):
        return "external spool" if slot == 255 else "external spool 2"
    if ams >= 128:
        return f"AMS HT {ams - 127}"
    return f"AMS {ams + 1} slot {slot + 1}"


def _first(value: Any) -> str:
    """Studio preset fields may be a plain string or a one-element list."""
    if isinstance(value, list):
        value = value[0] if value else ""
    return str(value or "")


def _sanitize_spool(spool: dict[str, Any]) -> dict[str, Any]:
    """Coerce cloud weight fields to numbers so sums and sensors never throw.

    Also settles what kind of spool it is: one with an RFID is an RFID spool,
    Studio's own rule. Spools first loaded into an AMS 3H / AMS 3P arrive with
    createType "manual" although they carry an RFID, which would hide them
    from stock dedup - or offer them to it as a manual duplicate to delete.
    The cloud's original value stays visible in the diagnostics.
    """
    if spool.get("createType") == "manual" and str(spool.get("RFID") or "").strip("0 "):
        spool["createType"] = "ams"
        spool["createTypeCloud"] = "manual"
    for key, default in (("netWeight", 0), ("totalNetWeight", None)):
        value = spool.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            try:
                spool[key] = int(value)
            except (TypeError, ValueError):
                spool[key] = default
    return spool
