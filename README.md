# Bambu Filaments for Home Assistant

[![GitHub release](https://img.shields.io/github/v/release/Timmes123/ha-bambu-filaments)](https://github.com/Timmes123/ha-bambu-filaments/releases/latest)
[![Pre-release](https://img.shields.io/github/v/release/Timmes123/ha-bambu-filaments?include_prereleases&label=pre-release&color=orange)](https://github.com/Timmes123/ha-bambu-filaments/releases)
[![Validate](https://github.com/Timmes123/ha-bambu-filaments/actions/workflows/validate.yml/badge.svg)](https://github.com/Timmes123/ha-bambu-filaments/actions/workflows/validate.yml)
[![HACS Default](https://img.shields.io/badge/HACS-Default-41BDF5.svg)](https://github.com/hacs/default)
[![Downloads](https://img.shields.io/github/downloads/Timmes123/ha-bambu-filaments/total?label=downloads)](https://github.com/Timmes123/ha-bambu-filaments/releases)
[![License](https://img.shields.io/github/license/Timmes123/ha-bambu-filaments)](https://github.com/Timmes123/ha-bambu-filaments/blob/main/LICENSE)
[![Community Forum](https://img.shields.io/badge/community-forum-41BDF5.svg?logo=homeassistant&logoColor=white)](https://community.home-assistant.io/t/bambu-filaments-your-bambu-lab-cloud-filament-library-spools-colors-remaining-weight-in-ha/1022849)
[![Ko-fi](https://img.shields.io/badge/Ko--fi-donate-FF5E5B?logo=kofi&logoColor=white)](https://ko-fi.com/timmes123)
[![PayPal](https://img.shields.io/badge/PayPal-donate-00457C?logo=paypal&logoColor=white)](https://www.paypal.com/paypalme/timmes123)

Your **Bambu Lab cloud filament library** (the *Filament Manager* of Bambu Studio 2.6.1+ and the Bambu app) in Home Assistant: every spool with vendor, material, official color name and remaining weight — as devices, sensors, actions and a dashboard card. With the [Bambu Lab printer integration](https://github.com/greghesp/ha-bambulab) installed it also does what Bambu's apps only do while they are open: registers spools you load into the AMS, keeps remaining weights current and books empty spools.

<img src="https://raw.githubusercontent.com/Timmes123/ha-bambu-filaments/main/images/card-overview.png" width="480" alt="Bambu Filaments card showing the full spool library grouped by filament line">

## ⚠️ Disclaimer

Unofficial, reverse-engineered cloud API — not affiliated with Bambu Lab, may break at any time. Needs a Bambu cloud account (the library only exists in the cloud, no LAN mode). Tokens expire after ~90 days; Home Assistant then asks you to sign in again. Remaining weights are Bambu's estimates, not a scale.

## Features

- **One device per spool** with remaining % and grams, official color name, mount location and a delete button; aggregate sensors for spool count and total remaining.
- **Dashboard card** in the look of Studio's Filament Manager: grouping, sorting, ×n stacks for identical spools, filters, RFID/manual badges, add and edit dialogs — third-party brands and multi-spool stock included.
- **Actions** to create, update, delete and refresh spools; catalog lookup.
- **AMS bridge** (optional, needs ha-bambulab): auto-register loaded spools (only when the color matches the official database exactly), sync AMS remaining weights, book runouts.
- **Stock tracking**: pre-register sealed spools, auto-remove the manual entry when the real spool hits the AMS, deduct print usage from third-party spools.
- **Missing colors**: which colors of the *current* Bambu shop range you don't have yet, per product line — handy when ordering.
- **Share page**: a read-only link for friends showing which colors you have in stock, no Home Assistant login needed.
- Email-code and 2FA login, re-auth, diagnostics, English and German.

## What the Bambu apps don't do — and this integration does

**Register spools you load.** Bambu only adds a freshly loaded official spool to the library when you open the printer page in Handy or Studio. The integration watches the AMS slot sensors and registers missing RFID spools within seconds — brand, color, weight and printer/AMS/slot position included. Spools you deleted on purpose while still loaded are left alone.

**Keep weights current.** The printer never talks to the library; weights only change while an app is open. Enabled, the integration pushes the AMS estimate of official spools whenever it changes (same cloud call as Studio, same 10-minute cooldown while printing) and books a spool as empty when it is removed while a print was drawing from it. Spools removed after a finished print, or mid-print with plenty left, are never touched.

**Book third-party usage.** Nobody deducts consumption for non-RFID spools — not Studio, not the app, not the cloud. Enabled, every finished print job is booked once against the manual spool the library shows in that slot, using the per-slot grams the cloud records (multi-color prints included, wherever the print was started). That includes a manual spool on the external spool holder, when the library shows it there. Jobs are remembered so nothing is booked twice; RFID spools are untouched. If the AMS switches to a backup spool mid-print, the job is split between both spools by the print progress at the switch (an estimate, needs ha-bambulab); a job that cannot be booked shows up as a warning in the log. With the runout rule on, a manual spool whose slot runs empty while a print draws from it is set to 0 g.

**No duplicate stock.** Register sealed spools in one step, without opening the box: type the 5-digit color code printed on the Bambu Lab packaging (e.g. `13504`) and product, slicer profile and official color are filled in for you (code field in the card, `color_code` in `create_spool`; count field for several spools). When the real spool is first loaded, Bambu creates a new RFID entry and your manual one would stay behind — the integration removes exactly one matching full manual spool automatically.

**Know what to order.** The Studio color list still contains every color Bambu ever sold (PETG HF, the old PLA Silk, retired PETG Basic colors). Enabled, the integration reads the current range from the Bambu web shop once a day and the card's *Missing colors* mode lists exactly the colors on sale today that are not in your library, with stock state and a link to the shop page.

**Show friends your colors.** Enabled, a public page lists your in-stock colors as tiles with name, color code and (optionally) remaining weight, filterable by PLA / PETG / other — send the link, no login needed.

All of it is off by default and toggled on the **Features** step after login or later via *Configure*. The AMS features are greyed out until the [Bambu Lab printer integration](https://github.com/greghesp/ha-bambulab) is installed; usage booking and stock dedup work from the cloud alone.

## Installation (HACS)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Timmes123&repository=ha-bambu-filaments&category=integration)

1. Bambu Filaments is in the HACS default store: open HACS, search for **Bambu Filaments** (or click the button above), download it and restart Home Assistant. Requires Home Assistant 2026.8 or newer.
2. Set up the integration and sign in with your Bambu Lab account (email code or 2FA if asked):

   [![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=bambu_filaments)

3. Pick your features on the second step. Everything can be changed later via *Configure*.

## Devices & entities

**Hub "Bambu Filament Library":**

| Entity | State | Notes |
|---|---|---|
| `sensor.…_spools` | Number of spools | Attributes: full spool list, remaining grams per material |
| `sensor.…_total_remaining_filament` | Total remaining grams | |
| `sensor.…_total_remaining_value` | Value of the remaining filament | Only when at least one spool has a price |
| `sensor.…_share_link` | Link of the share page | Only with the share page enabled |
| `button.…_renew_share_link` | Button | New secret link; every link handed out so far stops working |

**Per spool** (e.g. *PLA Matte Charcoal*):

| Entity | State/Action | Notes |
|---|---|---|
| Remaining | Remaining % | Color-swatch picture; attributes: grams, material, color hex + official name/code, vendor, note, mount location, RFID (`rfid` = the tray UUID on the tag), price, image |
| Remaining weight | Remaining grams | |
| Remaining value | Price × remaining share | Only for spools with a price; attribute `used_value` = cost of what is used up |
| Delete from Bambu Cloud | Button | Deletes the spool in the cloud |

## Options

Shown on the **Features** step during setup and behind *Configure*: polling interval (default 15 min; AMS and print changes trigger extra refreshes), one device per spool, auto-remove manual duplicates, auto-register AMS spools, sync remaining weight from the AMS, mark as empty on runout (plus an optional percent rule), deduct print usage, color name language (auto/German/English), compare with the current Bambu shop range, public share page (plus showing remaining weight there).

## Actions

| Action | Fields | Effect |
|---|---|---|
| `bambu_filaments.refresh` | – | Re-fetch the library now |
| `bambu_filaments.set_remaining` | `spool_id`, `remaining_g` | Set remaining grams |
| `bambu_filaments.set_note` | `spool_id`, `note` | Set the note |
| `bambu_filaments.set_filament_id` | `spool_id`, `filament_id` | Link a Bambu slicer profile (`GFA00` = PLA Basic, `GFL99` = Generic PLA); `""` unlinks |
| `bambu_filaments.update_spool` | `spool_id` + any of `vendor`, `material`, `name`, `color`, `total_g`, `remaining_g`, `note`, `filament_id`, `display_name`, `price`, `image` | Change fields; only given fields are written |
| `bambu_filaments.create_spool` | `color_code` **or** `vendor`, `material`, `name`, `color`; plus `total_g`, `remaining_g`, `filament_id`, `display_name`, `note`, `price`, `image`, `count` | Add spool(s); `color_code` = 5-digit code on the Bambu box (fills everything else), `filament_id: ""` for third-party brands, `count` 1–50 |
| `bambu_filaments.delete_spool` | `spool_id` | Delete from the cloud library |
| `bambu_filaments.get_catalog` | – | Vendor/product combinations the cloud accepts, plus your own slicer presets as `presets` (response data) |
| `bambu_filaments.get_shop_range` | – | Colors the Bambu shop currently sells: code, product line, hex, stock state, shop link, plus a product photo per color code (response data; needs the shop comparison option) |
| `bambu_filaments.refresh_shop` | `products` (optional) | Reads the Bambu shop now, in the background: only the pages of the given product lines (about 4 s per page), or the whole range without (about 3 min) |

`spool_id` is the cloud id, shown as attribute on every spool sensor. Write actions are **admin-only** — they change your Bambu account.

### Prices and own images

The Bambu cloud has no field for either, so both are stored in Home Assistant only and never appear on the share page. Set them in the card's add/edit dialog (with a checkbox for all spools of the same product or color) or with the `price` / `image` fields of `create_spool` and `update_spool`; `0` / empty clears them. When stock dedup replaces a manual spool, price and image move to the new RFID spool.

- **Price** is what the full spool cost, in Home Assistant's currency. Each spool with a price gets a *Remaining value* sensor. A statistics graph card of that sensor (*change*) shows the filament cost per day, week or month.
- **Image**: upload one in the dialog (JPG, PNG or GIF; on a phone also straight from the camera) or enter an `http(s)` address or a path like `/local/filament/black-petg.png`. Cards show it with `show_images: true`, ahead of the Bambu shop photo; the spool's entity picture always does. Uploads go to Home Assistant's own image store, which serves an image without login to anyone who knows its random address.

## Dashboard card

Ships with the integration, no extra install. Minimal config:

```yaml
type: custom:bambu-filaments-card
```

**Full library** with `combine: true` — identical spools become one ×n row, click to expand:

```yaml
type: custom:bambu-filaments-card
combine: true
```

<img src="https://raw.githubusercontent.com/Timmes123/ha-bambu-filaments/main/images/card-combine.png" width="400" alt="Card grouped by filament line with combined spools">

**Low-stock watchlist** — colors with at most 500 g left, emptiest first:

```yaml
type: custom:bambu-filaments-card
title: Low stock
group_by: none
combine: true
sort: remaining_asc
max_remaining_g: 500
compact: true
```

<img src="https://raw.githubusercontent.com/Timmes123/ha-bambu-filaments/main/images/card-low-stock.png" width="400" alt="Compact low-stock card filtered to 500 g">

**Loaded right now** — `only_in_printer: true`, locations in Studio notation:

<img src="https://raw.githubusercontent.com/Timmes123/ha-bambu-filaments/main/images/card-loaded.png" width="400" alt="Card filtered to spools loaded in a printer">

**Tiles and shop photos** — `layout: tiles` shows a grid instead of rows (tap works the same: details, stacks expand, cog on the tile). `show_images: true` replaces the color square of Bambu colors with the product photo from the Bambu shop (needs the *Compare with the current Bambu shop range* option; works in both layouts, in the details view and in `mode: missing`, other brands keep their color square):

```yaml
type: custom:bambu-filaments-card
layout: tiles
show_images: true
combine: true
materials: [PLA]
```

<img src="https://raw.githubusercontent.com/Timmes123/ha-bambu-filaments/main/images/card-tiles.png" width="400" alt="Card in tile layout, PLA spools grouped by product line">

The screenshots use color fills; with `show_images` the tiles show Bambu's product photos, loaded straight from Bambu's image server.

**Missing colors** — `mode: missing` lists the colors of the current Bambu shop range you don't own (needs the *Compare with the current Bambu shop range* option). Tap a tile to open it in the shop. The footer shows when the shop was read; *Update now* re-reads just the card's product lines:

```yaml
type: custom:bambu-filaments-card
mode: missing
missing_products: [PETG Basic, PETG Matte]
```

<img src="https://raw.githubusercontent.com/Timmes123/ha-bambu-filaments/main/images/card-missing.png" width="400" alt="Card listing the PETG Basic and PETG Matte colors that are not in the library">

**Add and edit dialogs** — Bambu color code from the box, catalog dropdowns, color picker, count field for stock, custom/third-party brands with a linked slicer profile (official or one of your own Studio presets) so Studio can assign them, and a cog per row to edit or delete:

<img src="https://raw.githubusercontent.com/Timmes123/ha-bambu-filaments/main/images/card-add-dialog.png" width="300" alt="In-card dialog for adding a new spool"> <img src="https://raw.githubusercontent.com/Timmes123/ha-bambu-filaments/main/images/card-add-custom.png" width="300" alt="Custom third-party brand mode of the add dialog"> <img src="https://raw.githubusercontent.com/Timmes123/ha-bambu-filaments/main/images/card-edit-dialog.png" width="300" alt="In-card dialog for editing an existing spool">

A third-party spool created this way shows up in Studio's AMS picker under its own brand, note included:

<img src="https://raw.githubusercontent.com/Timmes123/ha-bambu-filaments/main/images/studio-assign.png" width="600" alt="Bambu Studio AMS dialog listing the custom Flashforge spool under its own brand">

Everything is configurable in the visual editor.

### All options

| Option | Default | Description |
|---|---|---|
| `mode` | `spools` | `spools` (your library) or `missing` (current shop colors you don't own) |
| `layout` | `list` | `list` (rows) or `tiles` (grid) |
| `show_images` | `false` | Photo instead of the color square: the spool's own image, else the Bambu shop product photo (Bambu colors with a known color code; needs the shop comparison option) |
| `entity` | auto | The aggregate spools sensor |
| `title` | "Filament" | Card title ("" hides the header) |
| `group_by` | `line` | `line` (brand + product), `product` (product across brands), `material`, `none` |
| `sort` | `name` | `name`, `remaining_asc`, `remaining_desc`, `color_code` (Bambu color code = palette order; spools without a code follow by name) |
| `combine` | `false` | Merge identical spools into one ×n row with summed remaining; click to expand |
| `stack_dialog` | `false` | With `combine`: tapping a ×n entry opens a dialog listing its spools (type, location, remaining; tap one for its details) instead of expanding it in place - keeps the tile grid from shifting |
| `max_remaining_g` | – | Only entries with at most this many grams left |
| `max_remaining_pct` | – | Only entries at or below this remaining % |
| `min_remaining_pct` | – | Only entries at or above this remaining %, e.g. `100` for full spools |
| `materials` | – | Materials to filter by, e.g. `[PLA, PETG]` |
| `vendors` | – | Brands to filter by, e.g. `[Bambu Lab]` |
| `products` | – | Product lines to filter by, e.g. `[PLA Galaxy, PLA Sparkle]` |
| `materials_mode`, `vendors_mode`, `products_mode` | `include` | `include` shows only the listed values, `exclude` everything else (e.g. all brands except Bambu Lab, or no support filaments) |
| `spool_type` | – | `rfid` or `manual` (manual = entered by hand, e.g. sealed stock) |
| `only_in_printer` | `false` | Only spools loaded in a printer/AMS |
| `max_items` | – | Cap the number of rows after sorting |
| `show_empty` | `true` | Include spools with 0 g left (filtered before `combine`) |
| `show_location` | `true` | Mount location in Studio notation (`A2L · AMS 2 Pro · A1`, second AMS B1–B4, AMS HT `HT-A`, external `External`) |
| `show_code` | `true` | Bambu color code and hex |
| `show_note` | `false` | Spool note |
| `show_type` | `false` | `RFID` / `manual` badge; stacks show the mix |
| `show_edit` | `true` | Cog icon per row (edit, delete) |
| `show_details` | `true` | Tapping a spool row opens a details dialog with a remaining-weight history chart (stacks still expand; expanded spools open it). With `show_edit` it also offers quick actions: enter the weighed remaining grams, or mark the spool as full. Bambu colors the shop sells today get a link to their shop page (needs the shop comparison option); a click next to the dialog closes it |
| `details_days` | `30` | Days shown in the history chart (daily means from HA's long-term statistics) |
| `show_add` | `true` | "Add spool" button below the list and a + in the header |
| `compact` | `false` | Slimmer rows without the meta line |
| `low_threshold` | `20` | Bar turns red below this % |
| `warn_threshold` | `50` | Bar turns orange below this % |
| `max_height` | – | Scroll after this many pixels |
| `missing_products` | – | `mode: missing` only: product lines to check, e.g. `[PLA Basic, PLA Matte]` (none = all) |
| `missing_count_empty` | `true` | `mode: missing` only: a color you only have empty spools of counts as missing |

**Link to a spool's details or edit dialog:** open the dashboard view with `?spool=<spool_id>` for the details dialog or `?edit_spool=<spool_id>` for the edit dialog (e.g. `/dashboard-filament/storage?spool=15040408`, the id is in the `spools` attribute) and the card opens it once. Handy for markdown links, push notifications or QR codes on spool labels.

The history chart needs the per-spool remaining-weight sensors (enabled by default); without them the details dialog shows a hint instead.

**QR labels per spool:** print one label per spool, scan it with your phone and edit that spool right away (weighed grams, full, edit dialog). [`examples/`](https://github.com/Timmes123/ha-bambu-filaments/tree/main/examples) has the label sheet, the scan automation and a complete dashboard with printer, storage and label views.

The quick actions are meant for corrections and for spools whose usage is not booked automatically (see [Options](#options)): with print-usage deduction enabled, manual spools in the AMS are deducted after every print, and RFID spools are kept current by the AMS itself.

## Share page

Turn on *Public share page* under *Configure*. The link appears as the **Share link** sensor on the *Bambu Filament Library* device — copy it and send it to friends. They see the colors you have in stock (spools with filament left, identical spools merged into one tile), filterable by PLA, PETG and other materials (support filaments count as other; filters without any color are hidden); with *Show remaining weight* also grams and spool count. Tap a tile to see the photo or color large. Notes, RFIDs and printer names are never shown.

<img src="https://raw.githubusercontent.com/Timmes123/ha-bambu-filaments/main/images/share-page.png" width="300" alt="Share page on a phone">

- Home Assistant must be reachable from the internet (Nabu Casa or your own reverse proxy); the page lives at `/bambu_filaments/share/<secret>`.
- The secret is long and random; **Renew share link** invalidates every link handed out so far.
- Friends who open the link see your Home Assistant address. To hide it, put the page behind its own (sub)domain on your reverse proxy that forwards only `/bambu_filaments/share/`.
- With the shop comparison on, current Bambu colors are shown with the shop's product photo of that color (a sample print); colors Bambu no longer sells and third-party brands get a plain color tile.

## FAQ

**Does this control my printer?** No — nothing is sent to your printers. AMS information comes from the Bambu Lab printer integration's sensors inside Home Assistant.

**Do I need ha-bambulab?** Only for the AMS features. Library, card, stock dedup and usage booking work with the cloud account alone.

**Is the shop comparison official?** No. The Bambu shop has no API; the integration reads the public sitemap and product pages once a day, slowly (a few seconds between pages), and keeps the last good result if anything fails. A shop redesign can break it. `store.bambulab.com` redirects to your regional shop, so the range is the one you would order from.

**Why sign in again after a few months?** Bambu tokens expire after ~90 days and cannot be refreshed. Your password only goes to Bambu's login endpoint and is never stored.

## Feedback

[Community forum thread](https://community.home-assistant.io/t/bambu-filaments-your-bambu-lab-cloud-filament-library-spools-colors-remaining-weight-in-ha/1022849) or [GitHub issues](https://github.com/Timmes123/ha-bambu-filaments/issues).

## ☕ Support

[![Ko-fi](https://img.shields.io/badge/Ko--fi-Buy%20me%20a%20coffee-FF5E5B?logo=kofi&logoColor=white)](https://ko-fi.com/timmes123)
[![PayPal](https://img.shields.io/badge/PayPal-Donate-00457C?logo=paypal&logoColor=white)](https://www.paypal.com/paypalme/timmes123)

## Credits

Built on the community's documentation of the Bambu cloud API, in particular [OpenBambuAPI](https://github.com/Doridian/OpenBambuAPI) and the open-source [Bambu Studio](https://github.com/bambulab/BambuStudio) code.

## License

[MIT](https://github.com/Timmes123/ha-bambu-filaments/blob/main/LICENSE)
