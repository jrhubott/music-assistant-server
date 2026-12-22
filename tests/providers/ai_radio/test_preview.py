"""Tests for trying out an AI Radio host before it is saved."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from music_assistant_models.enums import MediaType, StreamType
from music_assistant_models.errors import InvalidDataError

from music_assistant.providers.ai_radio.constants import (
    NO_WEATHER_DATA_INSTRUCTION,
    PREVIEW_SONGS,
)
from music_assistant.providers.ai_radio.provider import AIRadioProvider

CLIP_URL = "http://mass.local/clip.mp3"
LINK = {"id": "link", "name": "Link", "prompt": "From <prev_songinfo> to <next_songinfo>."}
WEATHER = {"id": "weather", "name": "Weather", "prompt": "It is <weather_hourly>."}
HOST = {
    "name": "Rick",
    "instructions": "Be brief.",
    "language": "nl_NL",
    "options": {"speed": 1.1},
    "section_ids": ["weather", "link"],
    "section_order": [{"when": "between_songs", "flow": [{"MUST": "link"}]}],
}


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Return a provider whose engines and player are recorded."""
    instance: Any = AIRadioProvider.__new__(AIRadioProvider)
    instance._sections = {}
    instance._hosts = {}
    instance.mass = MagicMock()
    instance.mass.players.play_announcement = AsyncMock()
    instance.mass.player_queues.get_active_queue.return_value = None
    engine = SimpleNamespace(uid="tts--x/voice", name="Voice", speech_cues=("laughs",))
    for name, value in {
        "_validate_section_order": MagicMock(),
        "_configured_now": MagicMock(return_value=datetime(2026, 7, 30, 18, 30, tzinfo=UTC)),
        "_tts_language": MagicMock(return_value="nl-NL"),
        "_prepare_weather_tokens": AsyncMock(return_value={}),
        "_get_tts_engine": AsyncMock(return_value=engine),
        "_generate_text": AsyncMock(return_value="Up next, a great one."),
        "_render_tts_media": AsyncMock(return_value=(CLIP_URL, StreamType.HTTP, None, True)),
    }.items():
        monkeypatch.setattr(instance, name, value, raising=False)
    return instance


async def test_preview_speaks_the_unsaved_host_on_the_player(provider: Any) -> None:
    """The host on screen is used as it is, spoken on the player, and nothing is stored."""
    result = await provider.preview_host(deepcopy(HOST), [LINK, WEATHER], "kitchen")

    assert result == {"section": "Link", "text": "Up next, a great one."}
    request = provider._generate_text.await_args.kwargs
    assert request["instructions"] == "Be brief."
    assert request["prompt"] == f"From {PREVIEW_SONGS[0]} to {PREVIEW_SONGS[1]}."
    assert request["speech_cues"] == ("laughs",)
    assert provider._render_tts_media.await_args.args[2:] == ("nl-NL", {"speed": 1.1})
    provider.mass.players.play_announcement.assert_awaited_once_with(
        "kitchen", url=CLIP_URL, pre_announce=False
    )
    assert provider._sections == {}
    assert provider._hosts == {}


async def test_preview_talks_about_the_songs_of_the_player(provider: Any) -> None:
    """The songs around the break come from the queue, without the breaks in it."""
    provider.mass.player_queues.get_active_queue.return_value = SimpleNamespace(
        queue_id="kitchen", current_index=3
    )
    provider.mass.player_queues.items.return_value = [
        SimpleNamespace(name="A - One", media_type=MediaType.TRACK),
        SimpleNamespace(name="Link", media_type=MediaType.SOUND_EFFECT),
        SimpleNamespace(name="B - Two", media_type=MediaType.TRACK),
    ]

    await provider.preview_host(deepcopy(HOST), [LINK, WEATHER], "kitchen")

    assert provider._generate_text.await_args.kwargs["prompt"] == "From A - One to B - Two."


async def test_preview_of_one_section(provider: Any) -> None:
    """A section can be asked for, and missing weather is not made up."""
    await provider.preview_host(deepcopy(HOST), [LINK, WEATHER], "kitchen", "weather")

    prompt = provider._generate_text.await_args.kwargs["prompt"]
    assert prompt == f"It is {NO_WEATHER_DATA_INSTRUCTION}."


async def test_preview_needs_an_existing_player(provider: Any) -> None:
    """No engine is called when there is no player to speak on."""
    provider.mass.players.get_player.return_value = None

    with pytest.raises(InvalidDataError, match="Unknown player"):
        await provider.preview_host(deepcopy(HOST), [LINK, WEATHER], "gone")

    provider._generate_text.assert_not_awaited()
