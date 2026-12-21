"""Tests for the guest Wi-Fi QR code on the party screen."""

from __future__ import annotations

from typing import Any, cast
from unittest.mock import MagicMock, patch

import pytest
from music_assistant_models.auth import UserRole
from music_assistant_models.errors import InsufficientPermissions

from music_assistant.controllers.dashboard.controller import DASHBOARD_VIEWER_USERNAME
from music_assistant.providers.party import (
    CONF_ENABLE_GUEST_ACCESS,
    CONF_PARTY_WIFI_NAME,
    CONF_PARTY_WIFI_PASSWORD,
    PARTY_GUEST_USER,
    PartyPlugin,
    PartyWifi,
)


async def _get_wifi(
    username: str | None = "owner", role: UserRole = UserRole.ADMIN, **overrides: Any
) -> PartyWifi | None:
    """Ask for the Wi-Fi details as the given user, None for no user."""
    plugin = PartyPlugin.__new__(PartyPlugin)
    plugin.config = MagicMock()
    values: dict[str, Any] = {
        CONF_ENABLE_GUEST_ACCESS: True,
        CONF_PARTY_WIFI_NAME: "Guests",
        CONF_PARTY_WIFI_PASSWORD: "example-pass",
        **overrides,
    }
    cast("MagicMock", plugin.config.get_value).side_effect = values.get
    user = MagicMock(username=username, role=role) if username else None
    with patch("music_assistant.providers.party.get_current_user", return_value=user):
        return await plugin.get_party_wifi()


@pytest.mark.parametrize(
    ("name", "password", "expected"),
    [
        ("Guests", "example-pass", "WIFI:T:WPA;S:Guests;P:example-pass;;"),
        ("Guests", None, "WIFI:T:nopass;S:Guests;;"),
        ('A;B,"C"', "a:b\\c", 'WIFI:T:WPA;S:A\\;B\\,\\"C\\";P:a\\:b\\\\c;;'),
    ],
)
async def test_qr_data(name: str, password: str | None, expected: str) -> None:
    """The QR text follows the Wi-Fi format and escapes its special characters."""
    wifi = await _get_wifi(wifi_name=name, wifi_password=password)

    assert wifi == PartyWifi(name=name, qr_data=expected)


@pytest.mark.parametrize("overrides", [{"wifi_name": " "}, {"enable_guest_access": False}])
async def test_nothing_to_show(overrides: dict[str, Any]) -> None:
    """No network is returned without a name or while guest access is off."""
    assert await _get_wifi(**overrides) is None


async def test_party_screen_can_read_wifi() -> None:
    """A TV signed in as the dashboard viewer gets the network, though its role is guest."""
    assert await _get_wifi(DASHBOARD_VIEWER_USERNAME, UserRole.GUEST) is not None


@pytest.mark.parametrize("username", [PARTY_GUEST_USER, None])
async def test_guests_cannot_read_wifi(username: str | None) -> None:
    """A party guest, or a call without a user, never gets the password."""
    with pytest.raises(InsufficientPermissions):
        await _get_wifi(username, UserRole.GUEST)
