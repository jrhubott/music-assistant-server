"""Tests for the radio segue style of the standard crossfade."""

from __future__ import annotations

import inspect
import logging
from typing import Any
from unittest.mock import MagicMock

import numpy as np
import pytest
from music_assistant_models.enums import ContentType, CrossfadeMode, MediaType, StreamType
from music_assistant_models.media_items import AudioFormat
from music_assistant_models.streamdetails import StreamDetails

import music_assistant.controllers.streams.smart_fades.mixer as mixer_module
from music_assistant.constants import (
    CONF_CROSSFADE_STYLE,
    CONF_SEGUE_POINT,
    CROSSFADE_STYLE_OVERLAP,
    CROSSFADE_STYLE_RADIO_SEGUE,
    SEGUE_POINT_EARLY,
    SEGUE_POINT_LATE,
    SEGUE_POINT_NORMAL,
    SEGUE_POINT_THRESHOLDS_DB,
)
from music_assistant.controllers.player_queues.config import _crossfade_entries
from music_assistant.controllers.streams.smart_fades.fades import StandardCrossFade
from music_assistant.controllers.streams.smart_fades.mixer import (
    RADIO_SEGUE_MIN_OVERLAP,
    SmartFadesMixer,
)
from music_assistant.controllers.streams.smart_fades.segue import (
    MAX_LEAD_IN_SECONDS,
    lead_in_seconds,
    quiet_ending_seconds,
)

PCM = AudioFormat(
    content_type=ContentType.PCM_F32LE,
    sample_rate=44100,
    bit_depth=32,
    channels=2,
)
PCM_S16 = AudioFormat(
    content_type=ContentType.PCM_S16LE,
    sample_rate=44100,
    bit_depth=16,
    channels=2,
)
# development builds of the server also ask whether a smart crossfade is planned
BUILD_ARGS: dict[str, Any] = (
    {"with_analysis": True}
    if "with_analysis" in inspect.signature(SmartFadesMixer.build).parameters
    else {}
)
NORMAL_DB = SEGUE_POINT_THRESHOLDS_DB[SEGUE_POINT_NORMAL]


def _tone(seconds: float, level_db: float, pcm_format: AudioFormat = PCM) -> bytes:
    """Return a stereo 440 Hz tone at the given RMS level in dBFS."""
    count = int(seconds * pcm_format.sample_rate)
    t = np.arange(count, dtype=np.float64) / pcm_format.sample_rate
    # a sine's RMS is its peak over sqrt(2)
    peak = 10 ** (level_db / 20) * np.sqrt(2)
    mono = (peak * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    stereo = np.repeat(mono, pcm_format.channels)
    if pcm_format.content_type == ContentType.PCM_S16LE:
        return (stereo * 32767).astype("<i2").tobytes()
    return stereo.astype("<f4").tobytes()


def _silence(seconds: float, pcm_format: AudioFormat = PCM) -> bytes:
    """Return digital silence."""
    return (
        b"\x00"
        * int(seconds * pcm_format.sample_rate)
        * pcm_format.channels
        * (pcm_format.bit_depth // 8)
    )


def _streamdetails(item_id: str, audio_buffer: object | None = None) -> StreamDetails:
    """Return minimal StreamDetails, optionally with a prepared buffer."""
    details = StreamDetails(
        provider="test",
        item_id=item_id,
        audio_format=PCM,
        media_type=MediaType.TRACK,
        stream_type=StreamType.HTTP,
    )
    details.buffer = audio_buffer
    return details


class _StubBuffer:
    """Stand-in for an AudioBuffer holding the start of a track in 1 second chunks."""

    def __init__(self, audio: bytes, pcm_format: AudioFormat) -> None:
        self.pcm_format = pcm_format
        size = pcm_format.pcm_sample_size
        self._chunks = [audio[i : i + size] for i in range(0, len(audio), size)]
        self.is_playable = True
        self.first_buffered_chunk = 0

    @property
    def seconds_available(self) -> int:
        return len(self._chunks)

    async def read_chunk_for_analysis(self, chunk_number: int) -> bytes:
        return self._chunks[chunk_number]


def _make_mixer(style: str, segue_point: str = SEGUE_POINT_NORMAL) -> SmartFadesMixer:
    """Build a mixer whose server config holds the given crossfade style."""
    values = {CONF_CROSSFADE_STYLE: style, CONF_SEGUE_POINT: segue_point}
    streams = MagicMock()
    streams.logger = logging.getLogger("test_radio_segue")

    def _get_raw(_core: str, key: str, default: Any = None) -> Any:
        return values.get(key, default)

    streams.mass.config.get_raw_core_config_value = MagicMock(side_effect=_get_raw)
    return SmartFadesMixer(streams)


async def _no_strip(audio_data: bytes, **_kwargs: object) -> bytes:
    return audio_data


class TestQuietEnding:
    """Finding where the outgoing track has gone quiet."""

    def test_cold_ending_has_no_quiet_run(self) -> None:
        """A track that is loud to its last sample is not quiet at all."""
        assert quiet_ending_seconds(_tone(8, -14), PCM, NORMAL_DB) == pytest.approx(0, abs=0.11)

    def test_fade_out_is_measured_from_where_it_drops(self) -> None:
        """A drop of 20 dB for the last 3 seconds counts as 3 seconds of quiet ending."""
        tail = _tone(5, -14) + _tone(3, -34)
        assert quiet_ending_seconds(tail, PCM, NORMAL_DB) == pytest.approx(3.0, abs=0.11)

    def test_segue_point_sets_how_deep_the_drop_must_be(self) -> None:
        """An 8 dB drop is quiet for the early segue point but not the normal one."""
        tail = _tone(5, -14) + _tone(3, -22)
        early = SEGUE_POINT_THRESHOLDS_DB[SEGUE_POINT_EARLY]
        assert quiet_ending_seconds(tail, PCM, early) == pytest.approx(3.0, abs=0.11)
        assert quiet_ending_seconds(tail, PCM, NORMAL_DB) == pytest.approx(0, abs=0.11)

    def test_a_dip_before_a_loud_ending_does_not_count(self) -> None:
        """Only the quiet run at the very end counts, not a break earlier in the tail."""
        tail = _tone(3, -14) + _tone(2, -40) + _tone(3, -14)
        assert quiet_ending_seconds(tail, PCM, NORMAL_DB) == pytest.approx(0, abs=0.11)

    def test_whole_tail_below_the_floor_is_quiet(self) -> None:
        """A tail that is already near silence is quiet throughout."""
        assert quiet_ending_seconds(_tone(6, -50), PCM, NORMAL_DB) == pytest.approx(6, abs=0.11)

    def test_s16_audio_is_measured(self) -> None:
        """16 bit PCM is measured the same as float."""
        tail = _tone(5, -14, PCM_S16) + _tone(2, -34, PCM_S16)
        assert quiet_ending_seconds(tail, PCM_S16, NORMAL_DB) == pytest.approx(2.0, abs=0.11)


class TestLeadIn:
    """Finding the leading silence of the incoming track."""

    def test_leading_silence_is_measured(self) -> None:
        """Half a second of silence before the music reads as 0.5 seconds."""
        head = _silence(0.5) + _tone(2, -14)
        assert lead_in_seconds(head, PCM) == pytest.approx(0.5, abs=0.01)

    def test_lead_in_is_capped(self) -> None:
        """A long silent start is only counted up to the cap."""
        head = _silence(5) + _tone(1, -14)
        assert lead_in_seconds(head, PCM) == pytest.approx(MAX_LEAD_IN_SECONDS)


class TestRadioSegueBuild:
    """The mixer's choice of overlap for the radio segue style."""

    @pytest.mark.asyncio
    async def test_overlap_style_keeps_the_fixed_crossfade(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The default style still overlaps for the configured duration with equal-power fades."""
        monkeypatch.setattr(mixer_module, "strip_silence", _no_strip)
        fade = await _make_mixer(CROSSFADE_STYLE_OVERLAP).build(
            fade_in_streamdetails=_streamdetails("in"),
            fade_out_streamdetails=_streamdetails("out"),
            pcm_format=PCM,
            standard_crossfade_duration=8,
            mode=CrossfadeMode.STANDARD_CROSSFADE,
            fade_out_data=_tone(8, -14),
            fade_in_bytes_len=PCM.pcm_sample_size * 8,
            **BUILD_ARGS,
        )
        assert isinstance(fade, StandardCrossFade)
        assert fade.timing_info.crossfade_duration == pytest.approx(8.0)
        assert fade.fadein_curve == "qsin"

    @pytest.mark.asyncio
    async def test_fade_out_ending_overlaps_its_quiet_part(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The next track starts at full level where the outgoing one went quiet."""
        monkeypatch.setattr(mixer_module, "strip_silence", _no_strip)
        fade = await _make_mixer(CROSSFADE_STYLE_RADIO_SEGUE).build(
            fade_in_streamdetails=_streamdetails("in"),
            fade_out_streamdetails=_streamdetails("out"),
            pcm_format=PCM,
            standard_crossfade_duration=8,
            mode=CrossfadeMode.STANDARD_CROSSFADE,
            fade_out_data=_tone(5, -14) + _tone(3, -34),
            fade_in_bytes_len=PCM.pcm_sample_size * 8,
            **BUILD_ARGS,
        )
        assert isinstance(fade, StandardCrossFade)
        assert fade.timing_info.crossfade_duration == pytest.approx(3.0, abs=0.11)
        assert fade.timing_info.pre_crossfade_duration == pytest.approx(5.0, abs=0.11)
        assert fade.fadein_curve == "nofade"
        assert fade.fadeout_curve == "nofade"

    @pytest.mark.asyncio
    async def test_cold_ending_is_joined_tightly(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A loud ending gets only the short click-free overlap."""
        monkeypatch.setattr(mixer_module, "strip_silence", _no_strip)
        fade = await _make_mixer(CROSSFADE_STYLE_RADIO_SEGUE).build(
            fade_in_streamdetails=_streamdetails("in"),
            fade_out_streamdetails=_streamdetails("out"),
            pcm_format=PCM,
            standard_crossfade_duration=8,
            mode=CrossfadeMode.STANDARD_CROSSFADE,
            fade_out_data=_tone(8, -14),
            fade_in_bytes_len=PCM.pcm_sample_size * 8,
            **BUILD_ARGS,
        )
        assert fade.timing_info.crossfade_duration == pytest.approx(
            RADIO_SEGUE_MIN_OVERLAP, abs=0.01
        )
        assert isinstance(fade, StandardCrossFade)
        assert fade.fadeout_curve == "qsin"

    @pytest.mark.asyncio
    async def test_incoming_silence_starts_it_earlier(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The incoming track's leading silence is overlapped so its music lands on time."""
        monkeypatch.setattr(mixer_module, "strip_silence", _no_strip)
        audio_buffer = _StubBuffer(_silence(0.6) + _tone(3, -14), PCM)
        fade = await _make_mixer(CROSSFADE_STYLE_RADIO_SEGUE).build(
            fade_in_streamdetails=_streamdetails("in", audio_buffer),
            fade_out_streamdetails=_streamdetails("out"),
            pcm_format=PCM,
            standard_crossfade_duration=8,
            mode=CrossfadeMode.STANDARD_CROSSFADE,
            fade_out_data=_tone(6, -14) + _tone(2, -34),
            fade_in_bytes_len=PCM.pcm_sample_size * 8,
            **BUILD_ARGS,
        )
        assert fade.timing_info.crossfade_duration == pytest.approx(2.6, abs=0.11)
        # the incoming track is not trimmed, so its playback position stays exact
        assert fade.timing_info.fadein_trimmed_duration == 0.0

    @pytest.mark.asyncio
    async def test_long_quiet_ending_is_capped_and_faded(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A quiet ending longer than the crossfade duration is cut to it and faded out."""
        monkeypatch.setattr(mixer_module, "strip_silence", _no_strip)
        fade = await _make_mixer(CROSSFADE_STYLE_RADIO_SEGUE).build(
            fade_in_streamdetails=_streamdetails("in"),
            fade_out_streamdetails=_streamdetails("out"),
            pcm_format=PCM,
            standard_crossfade_duration=4,
            mode=CrossfadeMode.STANDARD_CROSSFADE,
            fade_out_data=_tone(2, -14) + _tone(6, -34),
            fade_in_bytes_len=PCM.pcm_sample_size * 4,
            **BUILD_ARGS,
        )
        assert fade.timing_info.crossfade_duration == pytest.approx(4.0)
        assert isinstance(fade, StandardCrossFade)
        assert fade.fadeout_curve == "qsin"

    @pytest.mark.asyncio
    async def test_smart_fallback_keeps_the_plain_crossfade(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A smart crossfade without analysis falls back to the plain overlap, not the segue."""
        monkeypatch.setattr(mixer_module, "strip_silence", _no_strip)
        mixer = _make_mixer(CROSSFADE_STYLE_RADIO_SEGUE)
        monkeypatch.setattr(
            mixer, "_build_smart_crossfade", _async_return((None, None)), raising=True
        )
        # not every server version has this step before the plain crossfade
        monkeypatch.setattr(mixer, "_build_fitted_crossfade", _async_return(None), raising=False)
        fade = await mixer.build(
            fade_in_streamdetails=_streamdetails("in"),
            fade_out_streamdetails=_streamdetails("out"),
            pcm_format=PCM,
            standard_crossfade_duration=8,
            mode=CrossfadeMode.SMART_CROSSFADE,
            fade_out_data=_tone(5, -14) + _tone(3, -34),
            fade_in_bytes_len=PCM.pcm_sample_size * 8,
            **BUILD_ARGS,
        )
        assert isinstance(fade, StandardCrossFade)
        assert fade.fadein_curve == "qsin"
        assert fade.timing_info.crossfade_duration == pytest.approx(8.0)


class TestRadioSegueMix:
    """The rendered radio segue."""

    @pytest.mark.asyncio
    async def test_mix_keeps_both_tracks_at_their_own_level(self) -> None:
        """Rendered through ffmpeg, the outgoing quiet ending and the incoming start are not faded."""
        mixer = _make_mixer(CROSSFADE_STYLE_RADIO_SEGUE, SEGUE_POINT_LATE)
        fade_out = _tone(5, -14) + _tone(3, -40)
        fade_in = _tone(8, -14)
        fade = await mixer.build(
            fade_in_streamdetails=_streamdetails("in"),
            fade_out_streamdetails=_streamdetails("out"),
            pcm_format=PCM,
            standard_crossfade_duration=8,
            mode=CrossfadeMode.STANDARD_CROSSFADE,
            fade_out_data=fade_out,
            fade_in_bytes_len=len(fade_in),
            **BUILD_ARGS,
        )
        mixed = bytearray()
        async for chunk in mixer.mix(
            fade, fade_in_part=fade_in, fade_out_part=fade_out, pcm_format=PCM
        ):
            mixed += chunk
        samples = np.frombuffer(bytes(mixed), dtype="<f4").reshape(-1, 2)[:, 0]
        timing = fade.timing_info
        start = int(timing.pre_crossfade_duration * PCM.sample_rate)
        # the first 100 ms of the overlap already carries the incoming track at full level
        window = samples[start + 441 : start + 4410]
        rms_db = 20 * np.log10(np.sqrt(np.mean(np.square(window))))
        assert rms_db == pytest.approx(-14, abs=1.0)


class TestSettings:
    """The settings of the radio segue."""

    def test_global_crossfade_entries_offer_the_style(self) -> None:
        """The global crossfade settings carry the style and segue point."""
        mass = MagicMock()
        mass.streams.smart_fades_available = False
        keys = [entry.key for entry in _crossfade_entries(mass, per_queue=False)]
        assert CONF_CROSSFADE_STYLE in keys
        assert CONF_SEGUE_POINT in keys

    def test_per_queue_entries_leave_the_style_global(self) -> None:
        """Like the duration, the style is only a global setting."""
        mass = MagicMock()
        mass.streams.smart_fades_available = False
        keys = [entry.key for entry in _crossfade_entries(mass, per_queue=True)]
        assert CONF_CROSSFADE_STYLE not in keys

    def test_every_segue_point_has_a_threshold(self) -> None:
        """Each segue point option maps to a drop in dB, earlier meaning smaller."""
        early, normal, late = (
            SEGUE_POINT_THRESHOLDS_DB[key]
            for key in (SEGUE_POINT_EARLY, SEGUE_POINT_NORMAL, SEGUE_POINT_LATE)
        )
        assert 0 > early > normal > late


def _async_return(value: object) -> Any:
    async def _inner(*_args: object, **_kwargs: object) -> object:
        return value

    return _inner
