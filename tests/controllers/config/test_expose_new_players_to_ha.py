"""
Tests for the global setting that decides whether new players are exposed to Home Assistant.

With the setting off, a player that gets its config from now on starts hidden from Home
Assistant. Players that already have a config keep what they had, and with the setting on
(or never set) a new player follows the default of its protocol as before.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from music_assistant_models.enums import PlayerType

from music_assistant.constants import (
    CONF_EXPOSE_NEW_PLAYERS_TO_HA,
    CONF_EXPOSE_PLAYER_TO_HA,
    CONF_PLAYERS,
)

if TYPE_CHECKING:
    from music_assistant.mass import MusicAssistant

EXISTING_ID = "pl0000000000aa"
NEW_ID = "pl0000000000bb"


def _create(mass: MusicAssistant, player_id: str) -> None:
    """Store the config of a new player."""
    mass.config.create_player_record(
        player_id,
        provider="test_instance",
        player_type=PlayerType.PLAYER,
        default_name="Kitchen",
        values={"created_at": 1},
    )


def _stored_values(mass: MusicAssistant, player_id: str) -> dict[str, object]:
    """Return the values stored with a player."""
    return dict(mass.config.get(f"{CONF_PLAYERS}/{player_id}/values"))


async def test_unset_setting_stores_nothing(mass_minimal: MusicAssistant) -> None:
    """A new player follows the default of its protocol when the setting was never set."""
    _create(mass_minimal, NEW_ID)

    assert CONF_EXPOSE_PLAYER_TO_HA not in _stored_values(mass_minimal, NEW_ID)


async def test_setting_on_stores_nothing(mass_minimal: MusicAssistant) -> None:
    """A new player follows the default of its protocol when the setting is on."""
    mass_minimal.config.set_raw_core_config_value("players", CONF_EXPOSE_NEW_PLAYERS_TO_HA, True)

    _create(mass_minimal, NEW_ID)

    assert CONF_EXPOSE_PLAYER_TO_HA not in _stored_values(mass_minimal, NEW_ID)


async def test_setting_off_hides_new_player(mass_minimal: MusicAssistant) -> None:
    """A new player starts hidden from Home Assistant when the setting is off."""
    mass_minimal.config.set_raw_core_config_value("players", CONF_EXPOSE_NEW_PLAYERS_TO_HA, False)

    _create(mass_minimal, NEW_ID)

    values = _stored_values(mass_minimal, NEW_ID)
    assert values[CONF_EXPOSE_PLAYER_TO_HA] is False
    assert values["created_at"] == 1


async def test_setting_off_keeps_existing_players(mass_minimal: MusicAssistant) -> None:
    """Turning the setting off leaves the players that already have a config alone."""
    _create(mass_minimal, EXISTING_ID)

    mass_minimal.config.set_raw_core_config_value("players", CONF_EXPOSE_NEW_PLAYERS_TO_HA, False)
    _create(mass_minimal, NEW_ID)

    assert CONF_EXPOSE_PLAYER_TO_HA not in _stored_values(mass_minimal, EXISTING_ID)
    assert _stored_values(mass_minimal, NEW_ID)[CONF_EXPOSE_PLAYER_TO_HA] is False


async def test_explicit_value_wins(mass_minimal: MusicAssistant) -> None:
    """A value the caller passes for the player is kept over the global setting."""
    mass_minimal.config.set_raw_core_config_value("players", CONF_EXPOSE_NEW_PLAYERS_TO_HA, False)

    mass_minimal.config.create_player_record(
        NEW_ID,
        provider="test_instance",
        player_type=PlayerType.PLAYER,
        default_name="Kitchen",
        values={CONF_EXPOSE_PLAYER_TO_HA: True},
    )

    assert _stored_values(mass_minimal, NEW_ID)[CONF_EXPOSE_PLAYER_TO_HA] is True


async def test_caller_values_not_mutated(mass_minimal: MusicAssistant) -> None:
    """The values dict the caller passes is not changed."""
    mass_minimal.config.set_raw_core_config_value("players", CONF_EXPOSE_NEW_PLAYERS_TO_HA, False)
    values = {"created_at": 1}

    mass_minimal.config.create_player_record(
        NEW_ID,
        provider="test_instance",
        player_type=PlayerType.PLAYER,
        default_name="Kitchen",
        values=values,
    )

    assert values == {"created_at": 1}
