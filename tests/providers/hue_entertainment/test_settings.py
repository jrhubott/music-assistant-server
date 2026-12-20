"""
Tests for the Hue Lights Sync settings readers.

Brightness and latency both accept 0 as a valid value (the config entries
declare ranges of 0-100 and 0-3000), so the readers must fall back to the
default only when nothing is configured.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from music_assistant_models.config_entries import ConfigEntry, ConfigValueType, ProviderConfig
from music_assistant_models.enums import ConfigEntryType, ProviderType

from music_assistant.providers.hue_entertainment.constants import (
    CONF_BRIGHTNESS,
    CONF_COLOR_MODE,
    CONF_HUE_LATENCY_MS,
    CONF_PARTY_COLOR_HOP,
    CONF_PARTY_FULL_WHITE,
    CONF_PARTY_LIGHT_RANGE,
    CONF_PARTY_VIVID_COLORS,
    DEFAULT_BRIGHTNESS,
    DEFAULT_COLOR_MODE,
    DEFAULT_HUE_LATENCY_MS,
)
from music_assistant.providers.hue_entertainment.settings import (
    get_brightness,
    get_color_mode,
    get_hue_latency_ms,
    get_party_color_hop,
    get_party_full_white,
    get_party_light_range,
    get_party_vivid_colors,
)


def _config(**values: ConfigValueType) -> ProviderConfig:
    """Build a ProviderConfig holding only the given settings."""
    entries = {}
    for key, value in values.items():
        entry = ConfigEntry(key=key, type=ConfigEntryType.STRING)
        entry.value = value
        entries[key] = entry
    return ProviderConfig(
        type=ProviderType.PLUGIN,
        domain="hue_entertainment",
        instance_id="hue_entertainment--test",
        values=entries,
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [(0, 0), (50, 50), (100, 100), ("75", 75), (62.5, 62)],
    ids=["zero", "mid", "max", "string", "float"],
)
def test_get_brightness(value: ConfigValueType, expected: int) -> None:
    """Brightness is read as-is, including 0."""
    assert get_brightness(_config(**{CONF_BRIGHTNESS: value})) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [(0, 0), (120, 120), ("250", 250)],
    ids=["zero", "mid", "string"],
)
def test_get_hue_latency_ms(value: ConfigValueType, expected: int) -> None:
    """Latency is read as-is, including 0."""
    assert get_hue_latency_ms(_config(**{CONF_HUE_LATENCY_MS: value})) == expected


def test_get_color_mode() -> None:
    """Colour mode is read as-is."""
    assert get_color_mode(_config(**{CONF_COLOR_MODE: "ambient"})) == "ambient"


@pytest.mark.parametrize(
    ("reader", "default"),
    [
        (get_brightness, DEFAULT_BRIGHTNESS),
        (get_hue_latency_ms, DEFAULT_HUE_LATENCY_MS),
        (get_color_mode, DEFAULT_COLOR_MODE),
    ],
    ids=["brightness", "latency", "color_mode"],
)
def test_unset_setting_falls_back_to_default(
    reader: Callable[[ProviderConfig], int | str], default: int | str
) -> None:
    """An unconfigured setting yields the default."""
    assert reader(_config()) == default


@pytest.mark.parametrize(
    ("stored", "expected"),
    [("bright", "bright"), ("moody", "moody"), ("removed", "balanced"), (None, "balanced")],
)
def test_get_party_light_range(stored: str | None, expected: str) -> None:
    """A missing or unknown light range reads as Balanced."""
    assert get_party_light_range(_config(**{CONF_PARTY_LIGHT_RANGE: stored})) == expected


@pytest.mark.parametrize(
    ("stored", "expected"),
    [(True, True), (False, False), ("true", True), ("false", False), (None, False)],
)
def test_get_party_full_white(stored: ConfigValueType, expected: bool) -> None:
    """Full-power white is off unless it was turned on."""
    assert get_party_full_white(_config(**{CONF_PARTY_FULL_WHITE: stored})) is expected


@pytest.mark.parametrize(
    ("stored", "expected"),
    [(True, True), (False, False), ("true", True), ("false", False), (None, False)],
)
def test_get_party_vivid_colors(stored: ConfigValueType, expected: bool) -> None:
    """Vivid colors are off unless they were turned on."""
    assert get_party_vivid_colors(_config(**{CONF_PARTY_VIVID_COLORS: stored})) is expected


@pytest.mark.parametrize(
    ("stored", "expected"),
    [(True, True), (False, False), ("true", True), ("false", False), (None, False)],
)
def test_get_party_color_hop(stored: ConfigValueType, expected: bool) -> None:
    """Color hop is off unless it was turned on."""
    assert get_party_color_hop(_config(**{CONF_PARTY_COLOR_HOP: stored})) is expected
