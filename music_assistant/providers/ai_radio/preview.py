"""Trying out a host before it is saved."""

from __future__ import annotations

from copy import deepcopy
from typing import TYPE_CHECKING, Any

from music_assistant_models.enums import MediaType, StreamType
from music_assistant_models.errors import InvalidDataError

from .constants import (
    NO_WEATHER_DATA_INSTRUCTION,
    PREVIEW_SONGS,
    WEATHER_PLACEHOLDER_TOKENS,
)
from .helpers import format_ai_radio_timestamp, soft_limit_text

if TYPE_CHECKING:
    import datetime

    from music_assistant_models.media_items import AudioFormat

    from music_assistant.mass import MusicAssistant
    from music_assistant.models.plugin import TTSEngine


class AIRadioPreviewMixin:
    """Mixin that writes and speaks a sample break with a host as it is being edited."""

    if TYPE_CHECKING:
        mass: MusicAssistant
        _sections: dict[str, dict[str, Any]]

        def _normalize_host(
            self,
            host: dict[str, Any],
            sections_map: dict[str, dict[str, Any]] | None = None,
        ) -> dict[str, Any]: ...

        def _normalize_section(self, section: dict[str, Any]) -> dict[str, Any]: ...

        def _configured_now(self) -> datetime.datetime: ...

        def _tts_language(self, host_language: str | None = None) -> str | None: ...

        async def _prepare_weather_tokens(self) -> dict[str, str]: ...

        async def _get_tts_engine(self, engine_uid: str | None = None) -> TTSEngine: ...

        async def _generate_text(
            self,
            instructions: str,
            prompt: str,
            web_mode: str,
            language: str | None = None,
            speech_cues: tuple[str, ...] = (),
        ) -> str: ...

        async def _render_tts_media(
            self,
            text: str,
            engine: TTSEngine,
            language: str | None = None,
            options: dict[str, Any] | None = None,
        ) -> tuple[str, StreamType, AudioFormat, bool]: ...

    async def preview_host(
        self,
        host: dict[str, Any],
        sections: list[dict[str, Any]],
        player_id: str,
        section_id: str | None = None,
    ) -> dict[str, str]:
        """
        Speak a sample break on a player with a host that does not have to be saved.

        The music on the player resumes afterwards. Returns once the break has played.

        :param host: The host as it is being edited.
        :param sections: The sections of that host as they are being edited.
        :param player_id: The player to speak on.
        :param section_id: The section to try, omit for the one that links two songs.
        :return: The name of the section and the text that was spoken.
        """
        if self.mass.players.get_player(player_id) is None:
            raise InvalidDataError(f"Unknown player: {player_id}")
        sections_map = deepcopy(self._sections)
        for item in sections:
            section = self._normalize_section(item)
            sections_map[section["id"]] = section
        profile = self._normalize_host(deepcopy(host), sections_map)
        section = self._pick_preview_section(profile, sections_map, section_id)
        engine = await self._get_tts_engine(profile["tts_engine"] or None)
        text = await self._generate_text(
            instructions=profile["instructions"],
            prompt=await self._preview_prompt(section["prompt"], player_id),
            web_mode=section.get("web_search", "disabled"),
            language=profile["language"],
            speech_cues=engine.speech_cues,
        )
        if max_chars := (section.get("constraints") or {}).get("max_chars", 0):
            text = soft_limit_text(text, max_chars=max_chars)
        path, stream_type, _, _ = await self._render_tts_media(
            text, engine, self._tts_language(profile["language"]), profile["options"]
        )
        if stream_type != StreamType.HTTP or not path.startswith("http"):
            raise InvalidDataError(f"The voice of {engine.name} can not be tried out on a player")
        await self.mass.players.play_announcement(player_id, url=path, pre_announce=False)
        return {"section": section["name"], "text": text}

    @staticmethod
    def _pick_preview_section(
        host: dict[str, Any], sections_map: dict[str, dict[str, Any]], section_id: str | None
    ) -> dict[str, Any]:
        """
        Return the section a preview speaks.

        :param host: The normalized host.
        :param sections_map: All sections by id.
        :param section_id: The section that was asked for, None to pick one.
        """
        spoken = [
            sections_map[item]
            for item in host["section_ids"]
            if sections_map[item]["type"] == "ai_text"
        ]
        if section_id:
            spoken = [section for section in spoken if section["id"] == section_id]
        if not spoken:
            raise InvalidDataError("The host has no section to try out")
        return next((item for item in spoken if "<next_songinfo>" in item["prompt"]), spoken[0])

    async def _preview_prompt(self, prompt: str, player_id: str) -> str:
        """
        Return the prompt of a section with its placeholders filled in as if it aired now.

        :param prompt: The prompt of the section.
        :param player_id: The player whose queue names the songs around the break.
        """
        previous, following = PREVIEW_SONGS
        queue = self.mass.player_queues.get_active_queue(player_id)
        if queue is not None and queue.current_index is not None:
            songs = [
                item.name
                for item in self.mass.player_queues.items(
                    queue.queue_id, limit=5, offset=queue.current_index
                )
                if item.media_type == MediaType.TRACK
            ]
            if len(songs) > 1:
                previous, following = songs[:2]
        values = {
            "<prev_songinfo>": previous,
            "<next_songinfo>": following,
            "<very_next_songinfo>": "",
            "<timestamp>": format_ai_radio_timestamp(self._configured_now()),
        }
        if any(token in prompt for token in WEATHER_PLACEHOLDER_TOKENS):
            weather = await self._prepare_weather_tokens()
            for token in WEATHER_PLACEHOLDER_TOKENS:
                values[token] = weather.get(token) or NO_WEATHER_DATA_INSTRUCTION
        for token, value in values.items():
            prompt = prompt.replace(token, value)
        return prompt
