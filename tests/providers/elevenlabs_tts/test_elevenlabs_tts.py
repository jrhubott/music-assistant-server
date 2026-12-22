"""Tests for the ElevenLabs Text-to-speech provider."""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, Mock

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer
from music_assistant_models.enums import ContentType, FlowStepType, ProviderType, StreamType
from music_assistant_models.errors import (
    InvalidDataError,
    LoginFailed,
    ProviderUnavailableError,
    RetriesExhausted,
)

from music_assistant.models.setup_flow import SetupFlowContext, SetupSession
from music_assistant.providers.elevenlabs_tts import SUPPORTED_FEATURES, ElevenLabsTTSProvider
from music_assistant.providers.elevenlabs_tts.constants import (
    CACHE_MAX_AGE,
    CONF_API_KEY,
    CONF_CUSTOM_STYLE,
    CONF_MODEL,
    CONF_SPEED,
    CONF_STABILITY,
    CONF_VOICES,
    DEFAULT_MODEL,
)
from music_assistant.providers.elevenlabs_tts.helpers import build_speech_payload
from music_assistant.providers.elevenlabs_tts.setup_flow import run_setup

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

INSTANCE_ID = "elevenlabs_tts--test"
API_KEY = "test-key"
AUDIO = b"mp3 audio"


class FakeElevenLabs:
    """A local server that answers like the ElevenLabs API."""

    def __init__(self) -> None:
        """Initialize the server with two pages of voices."""
        self.voice_pages: list[list[dict[str, Any]]] = [
            [{"voice_id": "v2", "name": "Zoe", "category": "professional"}],
            [{"voice_id": "v1", "name": "adam", "category": "premade"}],
        ]
        self.models_status = 200
        # statuses to answer the next speech requests with, 200 once they ran out
        self.speech_statuses: list[int] = []
        self.speech_requests: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    def create_app(self) -> web.Application:
        """Return the web application of the server."""
        app = web.Application()
        app.router.add_get("/v2/voices", self._voices)
        app.router.add_get("/v1/models", self._models)
        app.router.add_post("/v1/text-to-speech/{voice_id}", self._speech)
        return app

    @staticmethod
    def _error(status: int) -> web.Response:
        return web.json_response(
            {"detail": {"code": "some_code", "message": f"error {status}"}}, status=status
        )

    async def _voices(self, request: web.Request) -> web.Response:
        if request.headers.get("xi-api-key") != API_KEY:
            return self._error(401)
        page = int(request.query.get("next_page_token", "0"))
        has_more = page + 1 < len(self.voice_pages)
        return web.json_response(
            {
                "voices": self.voice_pages[page],
                "has_more": has_more,
                "next_page_token": str(page + 1) if has_more else None,
            }
        )

    async def _models(self, _request: web.Request) -> web.Response:
        if self.models_status != 200:
            return self._error(self.models_status)
        return web.json_response(
            [
                {"model_id": "eleven_v3", "name": "Eleven v3", "can_do_text_to_speech": True},
                {"model_id": "scribe", "name": "Scribe", "can_do_text_to_speech": False},
            ]
        )

    async def _speech(self, request: web.Request) -> web.Response:
        self.speech_requests.append(
            (request.match_info["voice_id"], dict(request.query), await request.json())
        )
        if self.speech_statuses and (status := self.speech_statuses.pop(0)) != 200:
            return self._error(status)
        return web.Response(body=AUDIO, content_type="audio/mpeg")


@pytest.fixture
async def api(monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator[FakeElevenLabs]:
    """Run a fake ElevenLabs API and point the provider at it."""
    fake = FakeElevenLabs()
    async with TestServer(fake.create_app()) as server:
        monkeypatch.setattr(
            "music_assistant.providers.elevenlabs_tts.helpers.API_BASE_URL",
            str(server.make_url("")).rstrip("/"),
        )
        yield fake


@pytest.fixture
async def http_session() -> AsyncGenerator[ClientSession]:
    """Return a real HTTP session."""
    async with ClientSession() as session:
        yield session


def create_provider(
    http_session: ClientSession, cache_path: Path, **config_values: str | int | list[str]
) -> ElevenLabsTTSProvider:
    """Construct a provider with a stubbed mass, manifest and config."""
    mass = MagicMock()
    mass.http_session = http_session
    mass.cache_path = str(cache_path)
    mass.streams.base_url = "http://mass.local:8097"
    # no setup data, so every read resolves through the config values below
    mass.config.get = MagicMock(return_value={})
    mass.config.get_raw_provider_config_value = MagicMock(
        side_effect=lambda _instance_id, key: config_values.get(key)
    )
    manifest = MagicMock(type=ProviderType.PLUGIN, domain="elevenlabs_tts")
    values = {CONF_API_KEY: API_KEY, **config_values}
    config = MagicMock(instance_id=INSTANCE_ID, values={})
    config.get_value = MagicMock(side_effect=lambda key, default=None: values.get(key, default))
    return ElevenLabsTTSProvider(mass, manifest, config, SUPPORTED_FEATURES)


@pytest.fixture
async def provider(
    api: FakeElevenLabs,  # noqa: ARG001
    http_session: ClientSession,
    tmp_path: Path,
) -> ElevenLabsTTSProvider:
    """Return an initialized provider."""
    prov = create_provider(http_session, tmp_path)
    await prov.handle_async_init()
    return prov


async def test_engines_hold_the_voices_of_all_pages(provider: ElevenLabsTTSProvider) -> None:
    """Every voice is an engine, identified by its id and sorted by name."""
    engines = await provider.get_tts_engines()
    assert [(engine.id, engine.name) for engine in engines] == [("v1", "adam"), ("v2", "Zoe")]


@pytest.mark.usefixtures("api")
async def test_init_fails_on_a_refused_key(http_session: ClientSession, tmp_path: Path) -> None:
    """A refused key surfaces as a failed login with the message of the API."""
    prov = create_provider(http_session, tmp_path, **{CONF_API_KEY: "wrong"})
    with pytest.raises(LoginFailed, match="error 401"):
        await prov.handle_async_init()


async def test_model_options(provider: ElevenLabsTTSProvider) -> None:
    """Only the speech models are offered, next to the default one."""
    entry, *_ = await provider.get_config_entries()
    assert [option.value for option in entry.options] == [DEFAULT_MODEL, "eleven_v3"]


async def test_model_options_before_init(http_session: ClientSession, tmp_path: Path) -> None:
    """The stored model is a valid choice when the entries are resolved ahead of the init."""
    prov = create_provider(http_session, tmp_path, **{CONF_MODEL: "eleven_v3"})
    entry, *_ = await prov.get_config_entries()
    assert [option.value for option in entry.options] == [DEFAULT_MODEL, "eleven_v3"]


async def test_model_options_without_a_listing(
    api: FakeElevenLabs, http_session: ClientSession, tmp_path: Path
) -> None:
    """A key that may not list models still loads and keeps the configured model."""
    api.models_status = 403
    prov = create_provider(http_session, tmp_path, **{CONF_MODEL: "eleven_v3"})
    await prov.handle_async_init()
    entry, *_ = await prov.get_config_entries()
    assert [option.value for option in entry.options] == [DEFAULT_MODEL, "eleven_v3"]


@pytest.mark.parametrize(
    ("picked", "expected"),
    [([], ["v1", "v2"]), (["v2"], ["v2"]), (["v2", "gone"], ["v2"]), (["gone"], ["v1", "v2"])],
)
@pytest.mark.usefixtures("api")
async def test_picked_voices(
    http_session: ClientSession, tmp_path: Path, picked: list[str], expected: list[str]
) -> None:
    """Only the picked voices are engines, all of them when no picked voice exists."""
    prov = create_provider(http_session, tmp_path, **{CONF_VOICES: picked})
    await prov.handle_async_init()
    assert [engine.id for engine in await prov.get_tts_engines()] == expected


async def test_voice_options(
    api: FakeElevenLabs, http_session: ClientSession, tmp_path: Path
) -> None:
    """Every voice can be picked, and an earlier pick stays valid before and after the init."""
    prov = create_provider(http_session, tmp_path, **{CONF_VOICES: ["v2", "gone"]})
    _, entry, *_ = await prov.get_config_entries()
    assert [option.value for option in entry.options] == ["v2", "gone"]
    await prov.handle_async_init()
    _, entry, *_ = await prov.get_config_entries()
    assert [(option.value, option.title) for option in entry.options] == [
        ("v1", "adam"),
        ("v2", "Zoe"),
        ("gone", "gone"),
    ]
    assert not api.speech_requests


async def test_message_is_rendered_once(
    api: FakeElevenLabs, provider: ElevenLabsTTSProvider
) -> None:
    """A repeated message is served from the cache, another voice is rendered again."""
    first = await provider.get_tts_message("hello", engine_id="v2")
    again = await provider.get_tts_message("hello", engine_id="v2")
    other = await provider.get_tts_message("hello", engine_id="v1")
    assert first.path == again.path != other.path
    assert first.stream_type == StreamType.HTTP
    assert first.audio_format.content_type == ContentType.MP3
    assert [request[0] for request in api.speech_requests] == ["v2", "v1"]
    assert api.speech_requests[0][1] == {"output_format": "mp3_44100_128"}
    assert api.speech_requests[0][2] == {"text": "hello", "model_id": DEFAULT_MODEL}


async def test_rendered_clip_is_served(provider: ElevenLabsTTSProvider) -> None:
    """The route serves a rendered clip and nothing else."""
    details = await provider.get_tts_message("hello")
    response = await provider._handle_speech_request(Mock(query={"id": details.item_id}))
    assert Path(response._path).read_bytes() == AUDIO
    with pytest.raises(web.HTTPNotFound):
        await provider._handle_speech_request(Mock(query={"id": "0" * 64}))
    for clip_id in ("", "../secret", f"{details.item_id}\n"):
        with pytest.raises(web.HTTPBadRequest):
            await provider._handle_speech_request(Mock(query={"id": clip_id}))


async def test_expired_clips_are_removed(provider: ElevenLabsTTSProvider) -> None:
    """A new render removes the clips that are past the cache age."""
    old = provider._clip_path((await provider.get_tts_message("old")).item_id)
    expired = time.time() - CACHE_MAX_AGE - 60
    os.utime(old, (expired, expired))
    new = provider._clip_path((await provider.get_tts_message("new")).item_id)
    assert not Path(old).exists()
    assert Path(new).exists()


async def test_rate_limit_is_retried(api: FakeElevenLabs, provider: ElevenLabsTTSProvider) -> None:
    """A rate limited render is retried, but not forever."""
    provider.throttler.initial_backoff = 0
    api.speech_statuses = [429, 200]
    await provider.get_tts_message("hello")
    assert len(api.speech_requests) == 2
    api.speech_statuses = [429] * 5
    with pytest.raises(RetriesExhausted):
        await provider.get_tts_message("other")
    assert len(api.speech_requests) == 5


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (400, InvalidDataError),
        (402, InvalidDataError),
        (403, LoginFailed),
        (503, ProviderUnavailableError),
    ],
)
async def test_failed_render(
    api: FakeElevenLabs, provider: ElevenLabsTTSProvider, status: int, error: type[Exception]
) -> None:
    """A failed render raises the message of the API and leaves no clip behind."""
    api.speech_statuses = [status]
    with pytest.raises(error, match=f"error {status}"):
        await provider.get_tts_message("hello")
    assert len(api.speech_requests) == 1
    assert not Path(provider._cache_dir).exists()


@pytest.mark.parametrize(
    ("model", "language", "expected"),
    [
        ("eleven_v4", "nl-NL", "nl"),
        ("eleven_v4", "nb_NO", "no"),
        ("eleven_v4", None, None),
        ("eleven_multilingual_v2", "nl", None),
    ],
)
def test_payload_language(model: str, language: str | None, expected: str | None) -> None:
    """The bare language code is sent, except to models that do not support it."""
    assert build_speech_payload("hi", model, language).get("language_code") == expected


def test_payload_voice_settings() -> None:
    """Known options become voice settings, whether entered as text or not."""
    options = {
        "speed": "1.1",
        "style": 0,
        "use_speaker_boost": "false",
        "voice": "x",
        "stability": "",
    }
    assert build_speech_payload("hi", "eleven_v3", None, options)["voice_settings"] == {
        "style": 0.0,
        "speed": 1.1,
        "use_speaker_boost": False,
    }
    assert "voice_settings" not in build_speech_payload("hi", "eleven_v4", None, {"voice": "x"})
    with pytest.raises(InvalidDataError, match="speed"):
        build_speech_payload("hi", "eleven_v4", None, {"speed": "fast"})


@pytest.mark.parametrize("model", ["eleven_v4", "eleven_v4_turbo"])
def test_payload_leaves_out_the_settings_v4_lacks(model: str) -> None:
    """The v4 models get no style and speed, and no voice settings when nothing else is set."""
    options = {"stability": 0.7, "similarity_boost": 0.8, "style": 0.2, "speed": 1.1}
    assert build_speech_payload("Hi", model, None, options)["voice_settings"] == {
        "stability": 0.7,
        "similarity_boost": 0.8,
    }
    assert "voice_settings" not in build_speech_payload("Hi", model, None, {"speed": 1.1})


def test_payload_rounds_the_stability_of_v3() -> None:
    """Eleven v3 refuses a stability between its three steps, other models take any."""
    options = {"stability": 0.7}
    assert build_speech_payload("Hi", "eleven_v3", None, options)["voice_settings"] == {
        "stability": 0.5
    }
    assert build_speech_payload("Hi", "eleven_v4", None, options)["voice_settings"] == options


@pytest.mark.parametrize(
    ("model", "expressive"),
    [("eleven_v3", True), ("eleven_v4_turbo", True), ("eleven_multilingual_v2", False)],
)
@pytest.mark.usefixtures("api")
async def test_speech_cues(
    http_session: ClientSession, tmp_path: Path, model: str, expressive: bool
) -> None:
    """Only the voices of an expressive model take delivery cues."""
    prov = create_provider(http_session, tmp_path, **{CONF_MODEL: model})
    await prov.handle_async_init()
    assert all(bool(engine.speech_cues) is expressive for engine in await prov.get_tts_engines())


async def test_voice_style_settings(
    api: FakeElevenLabs, http_session: ClientSession, tmp_path: Path
) -> None:
    """The style of the settings applies once turned on, and yields to the caller's options."""
    prov = create_provider(http_session, tmp_path, **{CONF_STABILITY: 30, CONF_SPEED: 110})
    await prov.handle_async_init()
    await prov.get_tts_message("Hi", engine_id="v1")
    config_values: dict[str, str | int | list[str]] = {
        CONF_MODEL: "eleven_multilingual_v2",
        CONF_CUSTOM_STYLE: 1,
        CONF_STABILITY: 30,
        CONF_SPEED: 110,
    }
    prov = create_provider(http_session, tmp_path, **config_values)
    await prov.handle_async_init()
    await prov.get_tts_message("Hi", engine_id="v1", options={"speed": "0.9"})
    before, after = (payload for _, _, payload in api.speech_requests)
    assert "voice_settings" not in before
    assert after["voice_settings"] == {
        "stability": 0.3,
        "similarity_boost": 0.75,
        "style": 0.0,
        "speed": 0.9,
    }


async def test_setup_flow(api: FakeElevenLabs, http_session: ClientSession) -> None:
    """Setup reports a refused key and a failed render, and finishes once a render works."""
    finished: dict[str, Any] = {}

    async def finish_handler(_session: SetupSession, values: dict[str, Any]) -> dict[str, str]:
        finished.update(values)
        return {"instance_id": INSTANCE_ID}

    context = SetupFlowContext(kind="setup", reason="user", domain="elevenlabs_tts", setup_data={})
    session = SetupSession(Mock(http_session=http_session), "flow-test", context, finish_handler)
    api.voice_pages[0][0]["name"] = "Aaron"
    api.speech_statuses = [402]
    task = asyncio.create_task(run_setup(session))
    step = await _wait_for_form(session)
    session.handle_submit({CONF_API_KEY: "wrong"})
    step = await _wait_for_form(session, step)
    assert "error 401" in str(step.errors)
    session.handle_submit({CONF_API_KEY: API_KEY})
    step = await _wait_for_form(session, step)
    assert "error 402" in str(step.errors)
    assert not finished
    session.handle_submit({CONF_API_KEY: f" {API_KEY} "})
    await asyncio.wait_for(task, 5)
    assert finished == {CONF_API_KEY: API_KEY}
    # the test phrase is rendered with a stock voice, although another one sorts first
    assert {request[0] for request in api.speech_requests} == {"v1"}


async def _wait_for_form(session: SetupSession, previous: object = None) -> Any:
    """Wait until the flow publishes a form step other than the previous one."""
    async with asyncio.timeout(5):
        while True:
            step = session.current_step
            if step and step.type == FlowStepType.FORM and step is not previous:
                return step
            await asyncio.sleep(0.01)
