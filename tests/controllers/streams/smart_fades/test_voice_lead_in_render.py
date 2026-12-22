"""End-to-end render checks of a voice that starts over the end of a track."""

from __future__ import annotations

import logging

import numpy as np
import pytest
from music_assistant_models.enums import ContentType
from music_assistant_models.media_items import AudioFormat

from music_assistant.controllers.streams.constants import VOICE_LEAD_IN_DIP, VOICE_OVER_RAMP
from music_assistant.controllers.streams.smart_fades.fades import VoiceLeadInFade, VoiceOverFade
from music_assistant.controllers.streams.smart_fades.models import VoiceOverStyle

SR = 44100
PCM = AudioFormat(content_type=ContentType.PCM_F32LE, sample_rate=SR, bit_depth=32, channels=2)
TAIL = 6.0
OVERLAP = 4.0
LEVEL = 0.2
STYLE = VoiceOverStyle(duck_depth=0.5, ease_in_seconds=1.0)


def _constant(level: float, seconds: float) -> bytes:
    """Return a stereo square wave whose RMS equals its level."""
    mono = np.where(np.arange(int(SR * seconds)) % 100 < 50, level, -level).astype(np.float32)
    return np.repeat(mono, 2).tobytes()


def _rms(mix: np.ndarray, start_s: float, end_s: float) -> float:
    """Return the RMS of the mix between two points in seconds."""
    window = mix[int(start_s * SR) * 2 : int(end_s * SR) * 2]
    return float(np.sqrt(np.mean(window.astype(np.float64) ** 2)))


async def _render(
    fade: VoiceLeadInFade | VoiceOverFade, fade_out: bytes, fade_in: bytes, silence: int = 0
) -> np.ndarray:
    """Build and apply a fade, returning the rendered mix."""
    fade.build(len(fade_out) - silence, len(fade_in), PCM)
    chunks = [chunk async for chunk in fade.apply(fade_out, fade_in, PCM)]
    return np.frombuffer(b"".join(chunks), dtype=np.float32)


async def test_the_track_dips_before_the_voice_and_fades_out_under_it() -> None:
    """The music is at full level, then ducked when the voice starts, then gone at its end."""
    fade = VoiceLeadInFade(logging.getLogger(), STYLE)
    mix = await _render(fade, _constant(LEVEL, TAIL), _constant(0.0, OVERLAP))

    voice_start = TAIL - OVERLAP
    assert len(mix) == int(SR * TAIL) * 2
    assert fade.timing_info.pre_crossfade_duration == pytest.approx(voice_start)
    assert fade.timing_info.crossfade_duration == pytest.approx(OVERLAP)
    assert _rms(mix, 0.0, voice_start - VOICE_LEAD_IN_DIP) == pytest.approx(LEVEL, abs=0.01)
    ducked = _rms(mix, voice_start + 0.1, voice_start + OVERLAP / 2 - 0.1)
    assert ducked == pytest.approx(LEVEL / 2, abs=0.01)
    assert _rms(mix, TAIL - 0.2, TAIL) < LEVEL * 0.05


async def test_the_voice_starts_on_time_and_untouched() -> None:
    """The voice enters exactly at the overlap, at its own level."""
    fade = VoiceLeadInFade(logging.getLogger(), STYLE)
    mix = await _render(fade, _constant(0.0, TAIL), _constant(0.3, OVERLAP))

    voice_start = TAIL - OVERLAP
    assert _rms(mix, 0.0, voice_start - 0.01) == 0.0
    assert _rms(mix, voice_start, TAIL) == pytest.approx(0.3, abs=0.005)


async def test_trailing_silence_of_the_track_is_left_out() -> None:
    """The voice overlaps music instead of the silence a track ends with."""
    silence = _constant(0.0, 1.0)
    fade = VoiceLeadInFade(logging.getLogger(), STYLE, trailing_silence_bytes=len(silence))
    mix = await _render(
        fade, _constant(LEVEL, TAIL) + silence, _constant(0.0, OVERLAP), silence=len(silence)
    )

    assert len(mix) == int(SR * TAIL) * 2


async def test_a_voice_longer_than_the_music_plays_out() -> None:
    """A track too short for the whole overlap does not cut the voice off."""
    fade = VoiceLeadInFade(logging.getLogger(), STYLE)
    mix = await _render(fade, _constant(LEVEL, 2.0), _constant(0.3, OVERLAP))

    assert len(mix) == int(SR * OVERLAP) * 2
    assert _rms(mix, 2.5, OVERLAP) == pytest.approx(0.3, abs=0.005)


async def test_the_next_track_eases_in_and_swells_after_the_voice() -> None:
    """A styled voice over brings the next track up from silence, then to full level."""
    fade = VoiceOverFade(logging.getLogger(), STYLE)
    mix = await _render(
        fade, _constant(0.0, OVERLAP), _constant(LEVEL, OVERLAP + VOICE_OVER_RAMP + 1.0)
    )

    assert _rms(mix, 0.0, 0.1) < LEVEL * 0.1
    assert _rms(mix, 1.2, OVERLAP - 0.2) == pytest.approx(LEVEL / 2, abs=0.01)
    after = OVERLAP + VOICE_OVER_RAMP
    assert _rms(mix, after + 0.1, after + 0.9) == pytest.approx(LEVEL, abs=0.01)


async def test_a_bed_stays_ducked_until_its_short_fade() -> None:
    """A track that stays under the voice keeps its ducked level until the last moments."""
    style = VoiceOverStyle(duck_depth=0.5, ease_in_seconds=1.0, fade_out_seconds=1.0)
    fade = VoiceLeadInFade(logging.getLogger(), style)
    mix = await _render(fade, _constant(LEVEL, 20.0), _constant(0.0, 18.0))

    assert _rms(mix, 2.1, 18.9) == pytest.approx(LEVEL / 2, abs=0.005)
    assert _rms(mix, 19.9, 20.0) < LEVEL * 0.1


@pytest.mark.parametrize(("fade", "lost_seconds"), [(4.0, 3.9), (0.5, 0.6), (0.0, 0.15)])
async def test_shorter_fades_keep_the_music_up_between_the_songs(
    fade: float, lost_seconds: float
) -> None:
    """The music under a voice is only gone for as long as the two fades take."""
    style = VoiceOverStyle(duck_depth=0.0, ease_in_seconds=fade, fade_out_seconds=fade)
    ending = await _render(
        VoiceLeadInFade(logging.getLogger(), style), _constant(LEVEL, 20.0), _constant(0.0, 18.0)
    )
    following = await _render(
        VoiceOverFade(logging.getLogger(), style), _constant(0.0, 10.0), _constant(LEVEL, 12.0)
    )
    mix = np.concatenate([ending, following])

    quiet = sum(_rms(mix, at / 20, (at + 1) / 20) < LEVEL / 2 for at in range(20 * 30))

    assert quiet / 20 <= lost_seconds + 0.1
