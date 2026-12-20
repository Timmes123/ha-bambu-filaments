"""Constants for the Bambu Filaments integration."""

from __future__ import annotations

DOMAIN = "bambu_filaments"

CONF_REGION = "region"
CONF_EMAIL = "email"
CONF_TOKEN = "token"

REGION_GLOBAL = "global"
REGION_CHINA = "china"
REGIONS = [REGION_GLOBAL, REGION_CHINA]

OPT_SCAN_INTERVAL = "scan_interval"
OPT_SPOOL_ENTITIES = "spool_entities"
OPT_AUTO_DEDUP = "auto_dedup_manual"
OPT_COLOR_LANG = "color_language"
OPT_AUTO_REGISTER = "auto_register_ams"
# Shown read-only in the options flow while the printer integration is missing.
OPT_AUTO_REGISTER_UNAVAILABLE = "auto_register_ams_unavailable"
OPT_SYNC_REMAINING = "sync_ams_remaining"
OPT_SYNC_REMAINING_UNAVAILABLE = "sync_ams_remaining_unavailable"
OPT_EMPTY_ON_RUNOUT = "empty_on_runout"
OPT_EMPTY_ON_RUNOUT_UNAVAILABLE = "empty_on_runout_unavailable"
OPT_EMPTY_PCT = "empty_on_removal_pct"
OPT_EMPTY_PCT_UNAVAILABLE = "empty_on_removal_pct_unavailable"
OPT_DEDUCT_USAGE = "deduct_print_usage"

# Current Bambu shop range (missing-colors card mode, swatch images) and the
# public read-only share page.
OPT_SHOP_SYNC = "shop_sync"
OPT_SHARE_PAGE = "share_page"
OPT_SHARE_REMAINING = "share_show_remaining"
DEFAULT_SHOP_SYNC = False
DEFAULT_SHARE_PAGE = False
DEFAULT_SHARE_REMAINING = False
SHARE_URL_BASE = "/bambu_filaments/share"

DEFAULT_SCAN_INTERVAL_MIN = 15
DEFAULT_SPOOL_ENTITIES = True
DEFAULT_AUTO_DEDUP = False
DEFAULT_COLOR_LANG = "auto"
DEFAULT_AUTO_REGISTER = False
DEFAULT_SYNC_REMAINING = False
DEFAULT_EMPTY_ON_RUNOUT = False
DEFAULT_EMPTY_PCT = 0  # 0 = off (optional extra rule next to the runout rule)
# Sanity cap for the runout rule: a spool pulled mid-print with more than
# this left was a deliberate filament change, not a runout.
RUNOUT_MAX_REMAIN_PCT = 20
DEFAULT_DEDUCT_USAGE = False
# Studio pushes AMS weights at most every 10 min per spool while the printer is busy.
REMAINING_PUSH_COOLDOWN_S = 600

# Domain of the Bambu Lab printer integration (github.com/greghesp/ha-bambulab)
# whose AMS slot sensors feed the auto-register feature.
BAMBULAB_DOMAIN = "bambu_lab"
# ha-bambulab AMS device model string -> cloud amsType (see AMS_TYPE_NAMES in the card).
AMS_TYPE_BY_MODEL = {
    "AMS": 1, "AMS Lite": 2, "AMS 2 Pro": 3, "AMS HT": 4, "AMS 3H": 6, "AMS 3P": 7,
}
# Cloud amsId of the AMS built into a printer (H3C: AMS 3H with 9 slots, P3C:
# AMS 3P with 7). One per printer; ids as seen in the cloud library (H3C) and
# in ha-bambulab's P3C capture.
BUILTIN_AMS_ID = {"AMS 3H": 32, "AMS 3P": 33}
COLOR_LANGS = ["auto", "de", "en"]

SERVICE_REFRESH = "refresh"

CARD_URL_BASE = "/bambu_filaments_files"
CARD_FILENAME = "bambu-filaments-card.js"
