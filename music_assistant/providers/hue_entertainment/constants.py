"""Config constants for the Hue Lights Sync provider."""

from __future__ import annotations

from typing import Final

from music_assistant.providers.sendspin_lights.analyzer import COLOR_MODES as ANALYZER_COLOR_MODES
from music_assistant.providers.sendspin_lights.party_modes import PARTY_MODES
from music_assistant.providers.sendspin_lights.party_show import PARTY_EFFECTS

CONF_BACKEND: Final[str] = "backend"
CONF_ZIGBEE_NAME: Final[str] = "zigbee_name"
# the ZHA lamps as "<ieee>/<zones>" strings, in the order of their channels
CONF_ZIGBEE_LIGHTS: Final[str] = "zigbee_lights"
CONF_BRIDGE_HOST: Final[str] = "bridge_host"
CONF_BRIDGE_ID: Final[str] = "bridge_id"
CONF_ACTION_PAIR: Final[str] = "pair"
CONF_USERNAME: Final[str] = "hue_username"
CONF_CLIENTKEY: Final[str] = "hue_clientkey"
CONF_BRIGHTNESS: Final[str] = "brightness"
CONF_COLOR_MODE: Final[str] = "color_mode"
CONF_HUE_LATENCY_MS: Final[str] = "hue_latency_ms"
CONF_PARTY_LIGHT_RANGE: Final[str] = "party_light_range"
CONF_PARTY_FULL_WHITE: Final[str] = "party_full_white"
CONF_PARTY_VIVID_COLORS: Final[str] = "party_vivid_colors"
CONF_PARTY_COLOR_HOP: Final[str] = "party_color_hop"
CONF_PARTY_AWESOME: Final[str] = "party_awesome"
CONF_PARTY_STYLE: Final[str] = "party_style"
CONF_PARTY_INTENSITY: Final[str] = "party_intensity"
CONF_PARTY_WHITE_AMOUNT: Final[str] = "party_white_amount"
CONF_PARTY_STROBES: Final[str] = "party_strobes"
CONF_PARTY_BLACKOUTS: Final[str] = "party_blackouts"
CONF_PARTY_COLORS: Final[str] = "party_colors"
CONF_PARTY_HANDOFF: Final[str] = "party_handoff"
CONF_PARTY_NO_FLASH_LIMIT: Final[str] = "party_no_flash_limit"
# one setting per effect, keyed by the name the show knows it by
CONF_PARTY_EFFECTS: Final[dict[str, str]] = {
    effect: f"party_effect_{effect}" for effect in PARTY_EFFECTS
}

# Where the lights are streamed to; an instance without a stored backend uses the Hue bridge.
BACKEND_HUE_BRIDGE: Final[str] = "hue_bridge"
BACKEND_ZHA: Final[str] = "zha"

# Visualization modes; first entry is the default. Used to build the config
# options and to migrate away orphaned stored values from older versions.
# The party modes are offered by Hue only, on top of the shared analyzer modes.
COLOR_MODES: Final[tuple[str, ...]] = (*ANALYZER_COLOR_MODES, *PARTY_MODES)
DEFAULT_COLOR_MODE: Final[str] = COLOR_MODES[0]

# Cap below 1.0 so Hue Color bulbs don't push to the gamut edge where the
# firmware can fall back to off-color (sometimes green) interpolation.
PALETTE_CEILING: Final[float] = 0.85

DEFAULT_BRIGHTNESS: Final[int] = 100

DEFAULT_HUE_LATENCY_MS: Final[int] = 20

HUE_MDNS_TYPE: Final[str] = "_hue._tcp.local."

# The devicetype registered with the Hue bridge during pairing. Shown in the
# Hue app's list of linked apps; keeps Music Assistant's identity on (re)pair.
HUE_DEVICE_TYPE: Final[str] = "music_assistant#hue_entertainment"

# ---- Spectrum config requested from the Sendspin visualizer ----

# 17 mel bins over 20-20kHz: enough resolution to map distinct bands to lights
# while keeping the per-frame payload small (bin ~10 ≈ 3.5kHz is the musical
# ceiling, see _CHANNEL_BIN_MAX in sendspin_lights.analyzer).
SPECTRUM_BINS: Final[int] = 17
SPECTRUM_SCALE: Final = "mel"
SPECTRUM_F_MIN: Final[int] = 20
SPECTRUM_F_MAX: Final[int] = 20000
