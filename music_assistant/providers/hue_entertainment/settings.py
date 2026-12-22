"""Readers for the Hue Lights Sync playback settings."""

from __future__ import annotations

from typing import TYPE_CHECKING

from music_assistant.providers.sendspin_lights.party_modes import (
    DEFAULT_PARTY_COLOR_HOP,
    DEFAULT_PARTY_FULL_WHITE,
    DEFAULT_PARTY_LIGHT_RANGE,
    DEFAULT_PARTY_VIVID_COLORS,
    PARTY_LIGHT_RANGES,
)
from music_assistant.providers.sendspin_lights.party_show import (
    DEFAULT_PARTY_BLACKOUTS,
    DEFAULT_PARTY_COLORS,
    DEFAULT_PARTY_EFFECT,
    DEFAULT_PARTY_HANDOFF,
    DEFAULT_PARTY_INTENSITY,
    DEFAULT_PARTY_STROBES,
    DEFAULT_PARTY_STYLE,
    DEFAULT_PARTY_WHITE_AMOUNT,
    PARTY_BLACKOUTS,
    PARTY_COLORS,
    PARTY_EFFECT_CHOICES,
    PARTY_INTENSITIES,
    PARTY_STROBES,
    PARTY_STYLES,
    PARTY_WHITE_AMOUNTS,
    ShowSettings,
)

from .constants import (
    CONF_BRIGHTNESS,
    CONF_COLOR_MODE,
    CONF_HUE_LATENCY_MS,
    CONF_PARTY_AWESOME,
    CONF_PARTY_BLACKOUTS,
    CONF_PARTY_COLOR_HOP,
    CONF_PARTY_COLORS,
    CONF_PARTY_EFFECTS,
    CONF_PARTY_FULL_WHITE,
    CONF_PARTY_HANDOFF,
    CONF_PARTY_INTENSITY,
    CONF_PARTY_LIGHT_RANGE,
    CONF_PARTY_NO_FLASH_LIMIT,
    CONF_PARTY_STROBES,
    CONF_PARTY_STYLE,
    CONF_PARTY_VIVID_COLORS,
    CONF_PARTY_WHITE_AMOUNT,
    DEFAULT_BRIGHTNESS,
    DEFAULT_COLOR_MODE,
    DEFAULT_HUE_LATENCY_MS,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from music_assistant_models.config_entries import ProviderConfig


def is_party_awesome(config: ProviderConfig) -> bool:
    """
    Return whether Awesome mode overrides the other light settings.

    :param config: Provider config to read the setting from.
    """
    return _is_on(config, CONF_PARTY_AWESOME)


def get_color_mode(config: ProviderConfig) -> str:
    """
    Return the configured visualization mode.

    :param config: Provider config to read the setting from.
    """
    if is_party_awesome(config):
        return "party_auto"
    value = config.get_value(CONF_COLOR_MODE)
    return DEFAULT_COLOR_MODE if value is None else str(value)


def get_brightness(config: ProviderConfig) -> int:
    """
    Return the configured brightness percentage.

    :param config: Provider config to read the setting from.
    """
    if is_party_awesome(config):
        return 100
    value = config.get_value(CONF_BRIGHTNESS)
    # stored numbers can come back as float or str, so normalize before truncating
    return DEFAULT_BRIGHTNESS if value is None else int(float(str(value)))


def get_hue_latency_ms(config: ProviderConfig) -> int:
    """
    Return the configured latency compensation in milliseconds.

    :param config: Provider config to read the setting from.
    """
    value = config.get_value(CONF_HUE_LATENCY_MS)
    return DEFAULT_HUE_LATENCY_MS if value is None else int(float(str(value)))


def get_party_light_range(config: ProviderConfig) -> str:
    """
    Return how bright Party Auto runs.

    :param config: Provider config to read the setting from.
    """
    if is_party_awesome(config):
        return "bright"
    value = str(config.get_value(CONF_PARTY_LIGHT_RANGE))
    return value if value in PARTY_LIGHT_RANGES else DEFAULT_PARTY_LIGHT_RANGE


def get_party_full_white(config: ProviderConfig) -> bool:
    """
    Return whether Party Auto's white flashes and blinders run at full power.

    :param config: Provider config to read the setting from.
    """
    if is_party_awesome(config):
        return True
    value = config.get_value(CONF_PARTY_FULL_WHITE)
    return DEFAULT_PARTY_FULL_WHITE if value is None else str(value).lower() == "true"


def get_party_vivid_colors(config: ProviderConfig) -> bool:
    """
    Return whether Party Auto uses vivid random colors instead of the album colors.

    :param config: Provider config to read the setting from.
    """
    if is_party_awesome(config):
        return True
    value = config.get_value(CONF_PARTY_VIVID_COLORS)
    return DEFAULT_PARTY_VIVID_COLORS if value is None else str(value).lower() == "true"


def get_party_color_hop(config: ProviderConfig) -> bool:
    """
    Return whether Party Auto adds the color hop look to its grooves and peaks.

    :param config: Provider config to read the setting from.
    """
    if is_party_awesome(config):
        return True
    value = config.get_value(CONF_PARTY_COLOR_HOP)
    return DEFAULT_PARTY_COLOR_HOP if value is None else str(value).lower() == "true"


def get_party_show(config: ProviderConfig) -> ShowSettings:
    """
    Return the style, intensity and effects of Party Auto.

    :param config: Provider config to read the settings from.
    """
    return ShowSettings(
        style=_choice(config, CONF_PARTY_STYLE, PARTY_STYLES, DEFAULT_PARTY_STYLE),
        intensity=_choice(config, CONF_PARTY_INTENSITY, PARTY_INTENSITIES, DEFAULT_PARTY_INTENSITY),
        white_amount=_choice(
            config, CONF_PARTY_WHITE_AMOUNT, PARTY_WHITE_AMOUNTS, DEFAULT_PARTY_WHITE_AMOUNT
        ),
        strobes=_choice(config, CONF_PARTY_STROBES, PARTY_STROBES, DEFAULT_PARTY_STROBES),
        blackouts=_choice(config, CONF_PARTY_BLACKOUTS, PARTY_BLACKOUTS, DEFAULT_PARTY_BLACKOUTS),
        effects={
            effect: _choice(config, key, PARTY_EFFECT_CHOICES, DEFAULT_PARTY_EFFECT)
            for effect, key in CONF_PARTY_EFFECTS.items()
        },
        colors=_choice(config, CONF_PARTY_COLORS, PARTY_COLORS, DEFAULT_PARTY_COLORS),
        handoff=_is_on(config, CONF_PARTY_HANDOFF, default=DEFAULT_PARTY_HANDOFF),
        awesome=is_party_awesome(config),
        flash_limit=not _is_on(config, CONF_PARTY_NO_FLASH_LIMIT),
    )


def _is_on(config: ProviderConfig, key: str, *, default: bool = False) -> bool:
    """Return a stored switch, or the default when it was never set."""
    value = config.get_value(key)
    return default if value is None else str(value).lower() == "true"


def _choice(config: ProviderConfig, key: str, options: Sequence[str], default: str) -> str:
    """Return a stored option, or the default when it is missing or no longer offered."""
    value = str(config.get_value(key))
    return value if value in options else default
