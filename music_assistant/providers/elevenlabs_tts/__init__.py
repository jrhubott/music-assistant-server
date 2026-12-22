"""
ElevenLabs Text-to-speech provider for Music Assistant.

Exposes each voice of an ElevenLabs account as a TTS engine. Rendered clips are cached on
disk and served from a route on the streamserver.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import time
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiofiles
from aiofiles.os import makedirs, remove, replace
from aiofiles.os import path as aiopath
from aiohttp import web
from music_assistant_models.config_entries import ConfigEntry, ConfigValueOption
from music_assistant_models.enums import (
    ConfigEntryType,
    ContentType,
    MediaType,
    ProviderFeature,
    StreamType,
)
from music_assistant_models.errors import InvalidDataError, MusicAssistantError
from music_assistant_models.media_items import AudioFormat
from music_assistant_models.streamdetails import StreamDetails

from music_assistant.helpers.throttle_retry import ThrottlerManager, throttle_with_retries
from music_assistant.models.plugin import PluginProvider, TTSEngine

from .constants import (
    CACHE_MAX_AGE,
    CONF_API_KEY,
    CONF_CUSTOM_STYLE,
    CONF_MODEL,
    CONF_VOICES,
    DEFAULT_MODEL,
    EXPRESSIVE_MODEL_PREFIXES,
    SPEECH_CUES,
    STYLE_SETTINGS,
)
from .helpers import Voice, build_speech_payload, list_models, list_voices, request_speech

if TYPE_CHECKING:
    from collections.abc import Callable

    from music_assistant_models.config_entries import ConfigValueType, ProviderConfig
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant
    from music_assistant.models import ProviderInstanceType

SUPPORTED_FEATURES = {ProviderFeature.TTS}

# clip ids are sha256 hexdigests, anything else in a request is refused
CLIP_ID_PATTERN = re.compile(r"[0-9a-f]{64}")


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> ProviderInstanceType:
    """Initialize provider(instance) with given configuration."""
    return ElevenLabsTTSProvider(mass, manifest, config, SUPPORTED_FEATURES)


class ElevenLabsTTSProvider(PluginProvider):
    """Text-to-speech provider backed by the ElevenLabs API."""

    throttler: ThrottlerManager
    _cache_dir: str
    _render_lock: asyncio.Lock
    # all voices of the account, None until they are listed
    _voices: list[Voice] | None = None
    # names of the speech models by id, None until they are listed
    _models: dict[str, str] | None = None
    _unregister_route: Callable[[], None] | None = None

    async def handle_async_init(self) -> None:
        """Handle async initialization of the provider."""
        self.throttler = ThrottlerManager(
            rate_limit=2, period=1, retry_attempts=3, initial_backoff=2
        )
        self._cache_dir = os.path.join(self.mass.cache_path, self.domain, self.instance_id)
        # one render at a time: every plan limits the number of concurrent requests
        self._render_lock = asyncio.Lock()
        self._voices = await list_voices(self.mass.http_session, self._api_key)
        try:
            self._models = await list_models(self.mass.http_session, self._api_key)
        except MusicAssistantError as err:
            # only needed to offer a choice, speech still renders with the configured model
            self.logger.warning("Could not list the ElevenLabs models: %s", err)
        self._unregister_route = self.mass.streams.register_dynamic_route(
            self._route_path, self._handle_speech_request
        )

    async def unload(self, is_removed: bool = False) -> None:
        """
        Handle unload/close of the provider.

        :param is_removed: True when the provider is removed from the configuration.
        """
        await super().unload(is_removed)
        if unregister := self._unregister_route:
            self._unregister_route = None
            unregister()
        if is_removed:
            await asyncio.to_thread(shutil.rmtree, self._cache_dir, ignore_errors=True)

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return the (options) config entries for this provider instance."""
        # the options are a strict choice, so the model in use must always be one of them. It is
        # read raw: these entries are also resolved before the stored values are loaded
        stored = self.mass.config.get_raw_provider_config_value(self.instance_id, CONF_MODEL)
        model_in_use = str(stored or DEFAULT_MODEL)
        models = {DEFAULT_MODEL: DEFAULT_MODEL, model_in_use: model_in_use} | (self._models or {})
        # likewise for the picked voices, which may have left the account since
        picked = self.mass.config.get_raw_provider_config_value(self.instance_id, CONF_VOICES)
        voices = {voice.id: voice.name for voice in self._voices or []}
        for voice_id in _parse_voice_ids(picked):
            voices.setdefault(voice_id, voice_id)
        return (
            ConfigEntry(
                key=CONF_MODEL,
                type=ConfigEntryType.STRING,
                required=True,
                default_value=DEFAULT_MODEL,
                options=[ConfigValueOption(model, title=name) for model, name in models.items()],
                category="features",
            ),
            ConfigEntry(
                key=CONF_VOICES,
                type=ConfigEntryType.STRING,
                multi_value=True,
                required=False,
                default_value=[],
                options=[
                    ConfigValueOption(voice_id, title=name) for voice_id, name in voices.items()
                ],
                category="features",
            ),
            ConfigEntry(
                key=CONF_CUSTOM_STYLE,
                type=ConfigEntryType.BOOLEAN,
                required=False,
                default_value=False,
                category="features",
            ),
            *(
                ConfigEntry(
                    key=key,
                    type=ConfigEntryType.INTEGER,
                    required=False,
                    default_value=default,
                    range=(lowest, highest),
                    category="features",
                    depends_on=CONF_CUSTOM_STYLE,
                )
                for key, (default, lowest, highest) in STYLE_SETTINGS.items()
            ),
        )

    async def get_tts_engines(self) -> list[TTSEngine]:
        """Return one TTS engine per voice picked in the settings, all voices when none are."""
        speech_cues = SPEECH_CUES if self._model.startswith(EXPRESSIVE_MODEL_PREFIXES) else ()
        return [
            TTSEngine(id=voice.id, name=voice.name, provider=self, speech_cues=speech_cues)
            for voice in self._offered_voices
        ]

    async def get_tts_message(
        self,
        message: str,
        language: str | None = None,
        engine_id: str | None = None,
        options: dict[str, Any] | None = None,
    ) -> StreamDetails:
        """
        Render the given message as speech.

        :param message: The text to convert to speech.
        :param language: Optional language code, ignored by models that detect the language.
        :param engine_id: The id of the voice to render with, defaults to the first voice.
        :param options: Optional voice settings: stability, similarity_boost, style, speed
            and use_speaker_boost. They win over those of the provider settings, other options
            are ignored.
        :return: StreamDetails for the (cached) audio clip.
        """
        if not engine_id:
            if not (voices := self._offered_voices):
                raise InvalidDataError("The ElevenLabs account has no voices")
            engine_id = voices[0].id
        payload = build_speech_payload(
            message, self._model, language, self._style_options | (options or {})
        )
        clip_id = await self._render_clip(engine_id, payload)
        return StreamDetails(
            provider=self.instance_id,
            item_id=clip_id,
            audio_format=AudioFormat(content_type=ContentType.MP3),
            media_type=MediaType.SOUND_EFFECT,
            stream_type=StreamType.HTTP,
            path=f"{self.mass.streams.base_url}{self._route_path}?id={clip_id}",
        )

    @property
    def _route_path(self) -> str:
        """Return the path of this instance's dynamic route on the streamserver."""
        return f"/{self.instance_id}_speech"

    @property
    def _api_key(self) -> str:
        """Return the configured API key."""
        return str(self.get_setup_value(CONF_API_KEY) or "")

    @property
    def _model(self) -> str:
        """Return the id of the configured model."""
        return str(self.get_config_value(CONF_MODEL) or DEFAULT_MODEL)

    @property
    def _style_options(self) -> dict[str, Any]:
        """Return the voice settings of the provider settings, empty to use those of the voice."""
        if not self.get_config_value(CONF_CUSTOM_STYLE):
            return {}
        return {
            key: self.get_config_value(key, default=default, return_type=int) / 100
            for key, (default, _, _) in STYLE_SETTINGS.items()
        }

    @property
    def _offered_voices(self) -> list[Voice]:
        """Return the voices picked in the settings, all voices when none of them exist."""
        voices = self._voices or []
        picked = _parse_voice_ids(self.get_config_value(CONF_VOICES))
        return [voice for voice in voices if voice.id in picked] or voices

    def _clip_path(self, clip_id: str) -> str:
        """Return the path of a clip in the cache directory."""
        return os.path.join(self._cache_dir, f"{clip_id}.mp3")

    async def _handle_speech_request(self, request: web.Request) -> web.FileResponse:
        """Serve a rendered speech clip by its id."""
        clip_id = request.query.get("id", "")
        # the id becomes part of a path, so only accept what this provider generates
        if not CLIP_ID_PATTERN.fullmatch(clip_id):
            raise web.HTTPBadRequest(text="Invalid id")
        clip_path = self._clip_path(clip_id)
        if not await aiopath.isfile(clip_path):
            raise web.HTTPNotFound
        return web.FileResponse(clip_path)

    async def _render_clip(self, voice_id: str, payload: dict[str, Any]) -> str:
        """
        Render speech to a file in the cache directory and return its clip id.

        :param voice_id: The voice to render with.
        :param payload: The body of the speech request.
        """
        identity = json.dumps([voice_id, payload], sort_keys=True)
        clip_id = hashlib.sha256(identity.encode()).hexdigest()
        clip_path = self._clip_path(clip_id)
        async with self._render_lock:
            if await aiopath.isfile(clip_path):
                # a reused clip is played right away, so keep it out of reach of the reaper
                with suppress(OSError):
                    await asyncio.to_thread(os.utime, clip_path, None)
                return clip_id
            audio = await self._request_speech(voice_id, payload)
            await makedirs(self._cache_dir, exist_ok=True)
            # write to a temp file first so an interrupted render leaves no partial clip
            tmp_path = f"{clip_path}.tmp"
            try:
                async with aiofiles.open(tmp_path, "wb") as _file:
                    await _file.write(audio)
                await replace(tmp_path, clip_path)
            except OSError:
                with suppress(OSError):
                    await remove(tmp_path)
                raise
        # housekeeping must never break playback
        with suppress(OSError):
            await asyncio.to_thread(self._reap_cache)
        return clip_id

    @throttle_with_retries
    async def _request_speech(self, voice_id: str, payload: dict[str, Any]) -> bytes:
        """
        Request the rendered audio from ElevenLabs.

        :param voice_id: The voice to render with.
        :param payload: The body of the speech request.
        """
        return await request_speech(self.mass.http_session, self._api_key, voice_id, payload)

    def _reap_cache(self) -> None:
        """Remove rendered clips that are older than the maximum cache age (blocking)."""
        cutoff = time.time() - CACHE_MAX_AGE
        for path in Path(self._cache_dir).iterdir():
            with suppress(OSError):
                if path.stat().st_mtime < cutoff:
                    path.unlink()


def _parse_voice_ids(value: ConfigValueType) -> list[str]:
    """
    Return the voice ids held by a stored selection of voices.

    :param value: The stored value, None when nothing was ever stored.
    """
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []
