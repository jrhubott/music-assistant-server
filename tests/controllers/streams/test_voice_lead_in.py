"""Tests for a spoken item that starts over the end of the track before it."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock

import pytest
from music_assistant_models.enums import CrossfadeMode, MediaType
from music_assistant_models.errors import QueueEmpty
from music_assistant_models.streamdetails import TailOverlap

from music_assistant.controllers.streams.audio import voice_lead_in_limit, voice_over_style
from music_assistant.controllers.streams.constants import (
    ATTR_VOICE_BED,
    ATTR_VOICE_DUCK_DB,
    ATTR_VOICE_FADE_IN,
    ATTR_VOICE_FADE_OUT,
    ATTR_VOICE_LEAD_IN,
    VOICE_BED_FADE,
    VOICE_BED_MIN_REST,
    VOICE_EASE_IN,
)
from music_assistant.controllers.streams.smart_fades.mixer import SmartFadesMixer
from music_assistant.controllers.streams.smart_fades.models import VoiceOverStyle
from tests.controllers.streams.transition_rig import (
    CLIP_SECONDS,
    FRAME_SIZE,
    SAMPLE_SIZE,
    STANDARD_CROSSFADE_DURATION,
    TEST_PCM_FORMAT,
    TRACK_SECONDS,
    drain_flow_stream,
    flow_queue_item,
    install_item_streams,
    open_item_stream,
    track_without_overlap,
    voice_over_flow_audio,
)

if TYPE_CHECKING:
    from music_assistant.controllers.streams.audio import StreamsAudio

TAIL_OVERLAP = 4.0
# half the clip: the crossfade allows more, and so does what the tail overlap leaves
LEAD_IN = CLIP_SECONDS / 2
# what trimming trailing silence takes off the end of any track
TRIM_SIZE = int(0.2 * TEST_PCM_FORMAT.sample_rate) * FRAME_SIZE


def _show(lead_in: int | None = 0) -> tuple[SimpleNamespace, SimpleNamespace, SimpleNamespace]:
    """Build a track, a clip that blends with both of its neighbours, and the next track."""
    first = track_without_overlap("item-0", "First")
    first.streamdetails.duration = TRACK_SECONDS
    clip = flow_queue_item("item-1", "Clip", duration=CLIP_SECONDS)
    clip.media_type = MediaType.SOUND_EFFECT
    clip.streamdetails.media_type = MediaType.SOUND_EFFECT
    clip.streamdetails.tail_overlap = TailOverlap(
        duration=TAIL_OVERLAP, next_queue_item_id="item-2"
    )
    if lead_in is not None:
        clip.extra_attributes = {ATTR_VOICE_LEAD_IN: lead_in, ATTR_VOICE_DUCK_DB: 10}
    second = track_without_overlap("item-2", "Second")
    second.streamdetails.duration = TRACK_SECONDS
    for track in (first, second):
        track.streamdetails.media_type = MediaType.TRACK
    return first, clip, second


def _show_audio(
    monkeypatch: pytest.MonkeyPatch,
    clip: SimpleNamespace,
    second: SimpleNamespace,
    crossfade_mode: CrossfadeMode = CrossfadeMode.STANDARD_CROSSFADE,
) -> tuple[StreamsAudio, SimpleNamespace, Any]:
    """Build the audio side for the show, mixed by the real mixer."""
    audio, queue, mass = voice_over_flow_audio(
        monkeypatch,
        next_item=clip,
        load_next=[clip, second, QueueEmpty],
        crossfade_mode=crossfade_mode,
    )
    following = {"item-0": clip, "item-1": second}
    mass.player_queues.get_next_item.side_effect = lambda _queue_id, item_id: following.get(item_id)
    mixer = SmartFadesMixer(cast("Any", mass.streams))
    monkeypatch.setattr(
        audio.smart_fades_mixer, "build", AsyncMock(side_effect=mixer.build), raising=False
    )
    monkeypatch.setattr(audio.smart_fades_mixer, "mix", mixer.mix, raising=False)
    install_item_streams(monkeypatch, audio)
    return audio, queue, mass


async def test_the_flow_stream_blends_a_voice_with_both_tracks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The voice starts over the end of one track and ends over the start of the next."""
    first, clip, second = _show()
    audio, queue, mass = _show_audio(monkeypatch, clip, second)

    output = await drain_flow_stream(
        audio.get_queue_flow_stream(
            cast("Any", queue), cast("Any", first), TEST_PCM_FORMAT, session_id="session-1"
        )
    )

    lead_in, tail = cast("Any", audio.smart_fades_mixer.build).await_args_list
    assert lead_in.kwargs["mode"] == tail.kwargs["mode"] == CrossfadeMode.VOICE_OVER
    assert lead_in.kwargs["fade_in_bytes_len"] == LEAD_IN * SAMPLE_SIZE
    assert (
        lead_in.kwargs["voice_style"]
        == tail.kwargs["voice_style"]
        == voice_over_style(cast("Any", clip))
    )
    # every overlap is heard once and nothing but the trim is lost
    seconds = 2 * TRACK_SECONDS + CLIP_SECONDS - LEAD_IN - TAIL_OVERLAP
    assert len(output) == pytest.approx(seconds * SAMPLE_SIZE - TRIM_SIZE, abs=FRAME_SIZE)
    flow_log = mass.player_queues.queue_data.return_value.flow_mode_stream_log
    assert [entry.seconds_streamed for entry in flow_log[:2]] == [
        pytest.approx(TRACK_SECONDS - TRIM_SIZE / SAMPLE_SIZE, abs=0.001),
        pytest.approx(CLIP_SECONDS - LEAD_IN, abs=0.001),
    ]


async def test_item_streams_blend_a_voice_with_both_tracks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A player that plays item by item gets the same blend across its requests."""
    first, clip, second = _show()
    audio, _queue, mass = _show_audio(monkeypatch, clip, second)
    audio.select_pcm_format = AsyncMock(return_value=TEST_PCM_FORMAT)  # type: ignore[method-assign]
    mass.player_queues.index_by_id.return_value = 1

    modes = (
        CrossfadeMode.STANDARD_CROSSFADE,
        CrossfadeMode.VOICE_OVER,
        CrossfadeMode.DISABLED,
    )
    lengths = [
        len(await drain_flow_stream(open_item_stream(audio, item, mode)))
        for item, mode in zip((first, clip, second), modes, strict=True)
    ]

    assert lengths == [
        pytest.approx(TRACK_SECONDS * SAMPLE_SIZE - TRIM_SIZE, abs=FRAME_SIZE),
        pytest.approx((CLIP_SECONDS - LEAD_IN) * SAMPLE_SIZE, abs=FRAME_SIZE),
        (TRACK_SECONDS - TAIL_OVERLAP) * SAMPLE_SIZE,
    ]


@pytest.mark.parametrize(
    ("lead_in", "crossfade_mode"),
    [(None, CrossfadeMode.STANDARD_CROSSFADE), (0, CrossfadeMode.DISABLED)],
    ids=["the clip does not blend", "crossfade is off"],
)
async def test_a_voice_waits_for_the_end_of_the_track(
    monkeypatch: pytest.MonkeyPatch, lead_in: int | None, crossfade_mode: CrossfadeMode
) -> None:
    """Without the opt-in or without crossfade, the track plays out before the voice."""
    first, clip, second = _show(lead_in)
    audio, queue, _mass = _show_audio(monkeypatch, clip, second, crossfade_mode)

    output = await drain_flow_stream(
        audio.get_queue_flow_stream(
            cast("Any", queue), cast("Any", first), TEST_PCM_FORMAT, session_id="session-1"
        )
    )

    assert len(output) == (2 * TRACK_SECONDS + CLIP_SECONDS - TAIL_OVERLAP) * SAMPLE_SIZE


@pytest.mark.parametrize(("wanted", "expected"), [(0, 8), (3, 3), (15, 8)])
def test_the_crossfade_bounds_the_lead_in(wanted: int, expected: int) -> None:
    """The lead-in follows the crossfade duration unless a shorter one is set."""
    first, clip, _second = _show(wanted)

    limit = voice_lead_in_limit(cast("Any", first), cast("Any", clip), STANDARD_CROSSFADE_DURATION)

    assert limit == expected


def test_the_music_dip_sets_the_style() -> None:
    """The configured dip is a gain, and a blended voice eases the next track in."""
    _first, clip, second = _show()
    clip.extra_attributes[ATTR_VOICE_DUCK_DB] = 20

    style = voice_over_style(cast("Any", clip))
    assert style.duck_depth == pytest.approx(0.9)
    assert style.ease_in_seconds == VOICE_EASE_IN
    assert voice_over_style(cast("Any", second)) == VoiceOverStyle()


@pytest.mark.parametrize("bed", [False, True])
def test_the_fades_of_the_voice_set_the_style(bed: bool) -> None:
    """The configured fades win over the defaults, also when they are zero."""
    _first, clip, _second = _show()
    clip.extra_attributes |= {ATTR_VOICE_BED: bed, ATTR_VOICE_FADE_OUT: 3.5, ATTR_VOICE_FADE_IN: 0}

    style = voice_over_style(cast("Any", clip))

    assert (style.fade_out_seconds, style.ease_in_seconds) == (3.5, 0)


def _bed_show(
    clip_seconds: int, tail_overlap: float
) -> tuple[SimpleNamespace, SimpleNamespace, SimpleNamespace]:
    """Build a show whose first track stays under the whole clip."""
    first, clip, second = _show()
    clip.extra_attributes[ATTR_VOICE_BED] = True
    clip.duration = clip.streamdetails.duration = clip_seconds
    clip.streamdetails.tail_overlap = (
        TailOverlap(duration=tail_overlap, next_queue_item_id="item-2") if tail_overlap else None
    )
    return first, clip, second


@pytest.mark.parametrize("flow", [True, False], ids=["flow stream", "item streams"])
@pytest.mark.parametrize(
    ("clip_seconds", "tail_overlap", "expected"),
    [
        # far past the crossfade: everything the next track does not play under
        (20, TAIL_OVERLAP, 20 - TAIL_OVERLAP),
        # no more than half of the track
        (60, TAIL_OVERLAP, TRACK_SECONDS / 2 - TRIM_SIZE / SAMPLE_SIZE),
        # nothing plays under the end of the voice
        (15, 0, 15 - VOICE_BED_MIN_REST),
    ],
    ids=["until the next track", "half the track", "no track after it"],
)
async def test_a_track_stays_under_the_whole_voice(
    monkeypatch: pytest.MonkeyPatch,
    clip_seconds: int,
    tail_overlap: float,
    expected: float,
    flow: bool,
) -> None:
    """The overlap follows the length of the break instead of the crossfade duration."""
    first, clip, second = _bed_show(clip_seconds, tail_overlap)
    audio, queue, mass = _show_audio(monkeypatch, clip, second)

    if flow:
        output = len(
            await drain_flow_stream(
                audio.get_queue_flow_stream(
                    cast("Any", queue), cast("Any", first), TEST_PCM_FORMAT, session_id="session-1"
                )
            )
        )
    else:
        audio.select_pcm_format = AsyncMock(return_value=TEST_PCM_FORMAT)  # type: ignore[method-assign]
        mass.player_queues.index_by_id.return_value = 1
        clip_mode = CrossfadeMode.VOICE_OVER if tail_overlap else CrossfadeMode.DISABLED
        modes = (CrossfadeMode.STANDARD_CROSSFADE, clip_mode, CrossfadeMode.DISABLED)
        lengths = [
            len(await drain_flow_stream(open_item_stream(audio, item, mode)))
            for item, mode in zip((first, clip, second), modes, strict=True)
        ]
        assert all(lengths)
        output = sum(lengths)

    lead_in = cast("Any", audio.smart_fades_mixer.build).await_args_list[0].kwargs
    assert lead_in["fade_in_bytes_len"] / SAMPLE_SIZE == pytest.approx(expected, abs=0.21)
    assert lead_in["voice_style"].fade_out_seconds == VOICE_BED_FADE
    overlaps = min(expected, lead_in["fade_in_bytes_len"] / SAMPLE_SIZE) + tail_overlap
    seconds = 2 * TRACK_SECONDS + clip_seconds - overlaps - TRIM_SIZE / SAMPLE_SIZE
    assert output / SAMPLE_SIZE == pytest.approx(seconds, abs=0.001)


async def test_a_voice_queued_while_the_track_plays_still_gets_its_bed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The longer tail is held from the moment the break is next in the queue."""
    first, clip, second = _bed_show(20, TAIL_OVERLAP)
    audio, queue, mass = _show_audio(monkeypatch, clip, second)
    following = mass.player_queues.get_next_item.side_effect
    asked: list[str] = []

    def _next_item(queue_id: str, item_id: str) -> SimpleNamespace | None:
        asked.append(item_id)
        # the break is not planned yet for the first ten looks at the queue
        return second if len(asked) <= 10 else following(queue_id, item_id)

    mass.player_queues.get_next_item.side_effect = _next_item

    await drain_flow_stream(
        audio.get_queue_flow_stream(
            cast("Any", queue), cast("Any", first), TEST_PCM_FORMAT, session_id="session-1"
        )
    )

    lead_in = cast("Any", audio.smart_fades_mixer.build).await_args_list[0].kwargs
    assert lead_in["fade_in_bytes_len"] == (20 - TAIL_OVERLAP) * SAMPLE_SIZE


async def test_a_bed_is_not_held_with_crossfade_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """With crossfade off the host still waits for the track to end."""
    first, clip, second = _bed_show(20, TAIL_OVERLAP)
    audio, queue, _mass = _show_audio(monkeypatch, clip, second, CrossfadeMode.DISABLED)

    output = await drain_flow_stream(
        audio.get_queue_flow_stream(
            cast("Any", queue), cast("Any", first), TEST_PCM_FORMAT, session_id="session-1"
        )
    )

    assert len(output) == (2 * TRACK_SECONDS + 20 - TAIL_OVERLAP) * SAMPLE_SIZE


def _item_streams(
    monkeypatch: pytest.MonkeyPatch, clip_seconds: int = 20
) -> tuple[StreamsAudio, list[SimpleNamespace]]:
    """Build the show with a bed, for a player that asks for each item by itself."""
    show = _bed_show(clip_seconds, TAIL_OVERLAP)
    audio, _queue, mass = _show_audio(monkeypatch, *show[1:])
    audio.select_pcm_format = AsyncMock(return_value=TEST_PCM_FORMAT)  # type: ignore[method-assign]
    mass.player_queues.index_by_id.return_value = 1
    return audio, list(show)


async def test_a_voice_that_already_started_is_not_mixed_into_the_track(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A player that asks for the break before the track is read out hears the break once."""
    audio, (first, clip, _second) = _item_streams(monkeypatch)
    track = open_item_stream(audio, first, CrossfadeMode.STANDARD_CROSSFADE)
    track_size = len(await anext(track))

    # nothing is mixed yet, so the break plays from its start
    clip_size = len(await drain_flow_stream(open_item_stream(audio, clip, CrossfadeMode.DISABLED)))
    track_size += len(await drain_flow_stream(track))

    assert clip_size == 20 * SAMPLE_SIZE
    assert track_size == TRACK_SECONDS * SAMPLE_SIZE
    cast("Any", audio.smart_fades_mixer.build).assert_not_awaited()
    assert not audio.fade_pending("queue-1")


async def test_a_voice_blends_again_when_the_queue_repeats(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A break that once started by itself still blends the next time its track plays."""
    audio, (first, clip, _second) = _item_streams(monkeypatch)
    await drain_flow_stream(open_item_stream(audio, clip, CrossfadeMode.DISABLED))

    await drain_flow_stream(open_item_stream(audio, first, CrossfadeMode.STANDARD_CROSSFADE))

    cast("Any", audio.smart_fades_mixer.build).assert_awaited_once()
    assert audio.fade_into_pending("queue-1", clip.queue_item_id)


async def test_a_voice_waits_as_long_as_its_mix_takes(monkeypatch: pytest.MonkeyPatch) -> None:
    """A mix that plays out slower than the usual wait still ends in one break."""
    monkeypatch.setattr("music_assistant.controllers.streams.audio.CROSSFADE_HANDOFF_WAIT", 0.01)
    audio, (first, clip, _second) = _item_streams(monkeypatch)
    track = open_item_stream(audio, first, CrossfadeMode.STANDARD_CROSSFADE)
    while not audio.fade_pending("queue-1"):
        await anext(track)

    request = asyncio.create_task(
        drain_flow_stream(open_item_stream(audio, clip, CrossfadeMode.DISABLED))
    )
    await asyncio.sleep(0.05)
    await drain_flow_stream(track)

    lead_in = cast("Any", audio.smart_fades_mixer.build).await_args_list[0].kwargs
    assert len(await request) == 20 * SAMPLE_SIZE - lead_in["fade_in_bytes_len"]
