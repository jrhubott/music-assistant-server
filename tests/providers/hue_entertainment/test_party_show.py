"""Tests for the song map, the white hits and the show settings of Party Auto."""

from __future__ import annotations

import asyncio
import colorsys
import random
from collections.abc import Callable
from dataclasses import replace
from itertools import pairwise
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from aiosendspin.models.visualizer import BeatTiming
from hue_entertainment import LightChannel

from music_assistant.models.audio_analysis import AudioAnalysisData
from music_assistant.providers.hue_entertainment import settings
from music_assistant.providers.hue_entertainment.bridge import (
    HueEntertainmentBridge,
    _genres,
    _match_beats,
)
from music_assistant.providers.sendspin.player import SendspinPlayer
from music_assistant.providers.sendspin_lights.analyzer import AudioAnalyzer
from music_assistant.providers.sendspin_lights.party_modes import (
    RGB,
    BeatEvent,
    Handoff,
    PartyEngine,
    _Section,
)
from music_assistant.providers.sendspin_lights.party_show import (
    PARTY_EFFECTS,
    ShowSettings,
    resolve_show,
)
from music_assistant.providers.sendspin_lights.song_map import SongMap, build_song_map

_BEAT_S = 60 / 126
_BAR_S = 4 * _BEAT_S
_TICK_US = 33_333
_PALETTE: list[RGB] = [(0.85, 0.0, 0.0), (0.0, 0.0, 0.85), (0.0, 0.85, 0.0)]
# loudness per eight bars: intro, verse, breakdown, drop, drop, verse, breakdown, drop, outro
_SONG = (0.3, 0.6, 0.25, 1.0, 1.0, 0.65, 0.3, 0.95, 0.3)


def _row(count: int = 6) -> list[LightChannel]:
    """Create lights in a left-to-right row."""
    return [
        LightChannel(
            channel_id=i,
            service_id=f"svc_{i}",
            name=f"Light {i}",
            position=(i / max(1, count - 1) * 2 - 1, 0.0, 0.0),
        )
        for i in range(count)
    ]


def _analysis(blocks: tuple[float, ...] = _SONG, **values: Any) -> AudioAnalysisData:
    """Create the stored analysis of a song with eight bars per block."""
    bars = 8 * len(blocks)
    duration = bars * _BAR_S
    series = [blocks[min(len(blocks) - 1, i * len(blocks) // 1800)] for i in range(1800)]
    fields: dict[str, Any] = {
        "duration": duration,
        "bpm": 126.0,
        "beats": [i * _BEAT_S for i in range(4 * bars)],
        "downbeats": [i * _BAR_S for i in range(bars)],
        "rms_energy": series,
        "band_rms_low": [0.8 * value for value in series],
        "band_rms_low_mid": [0.4 * value for value in series],
        "band_rms_mid": [0.4 * value for value in series],
        "band_rms_high": [0.2 * value for value in series],
        "loudness_integrated": -7.0,
    }
    return AudioAnalysisData(**{**fields, **values})


def _song_map(**values: Any) -> SongMap:
    """Return the map of the test song."""
    song = build_song_map(_analysis(**values))
    assert song is not None
    return song


def _play(
    show: ShowSettings,
    *,
    song: SongMap | None = None,
    section: _Section | None = None,
    seconds: float = 60.0,
    interval_us: int = int(_BEAT_S * 1_000_000),
    count: int = 6,
    palette: list[RGB] = _PALETTE,
    on_tick: Callable[[PartyEngine, int], None] | None = None,
) -> list[list[RGB]]:
    """Render Party Auto from the start of a song, with full-power white."""
    engine = PartyEngine(_row(count), random.Random(1), full_white=True, show=show)  # noqa: S311
    if song is not None:
        engine.set_song_map(song, 0)
    if section is not None:
        engine._update_section = lambda _now_us: None  # type: ignore[assignment,method-assign]
        engine._section = engine._steady = section
    frames = []
    for tick in range(int(seconds * 1_000_000 / _TICK_US)):
        now = tick * _TICK_US
        index = now // interval_us
        beat = BeatEvent(index * interval_us, index % 4 == 0, interval_us)
        frames.append(engine.render("party_auto", now, palette, [], beat, None))
        if on_tick:
            on_tick(engine, now)
    return frames


def _white_part(frames: list[list[RGB]]) -> float:
    """Return the part of the time the lights are clearly white."""
    return sum(min(color) > 0.6 for frame in frames for color in frame) / sum(map(len, frames))


def _rises(values: list[float]) -> list[int]:
    """Return the frames where the light starts to rise by at least the limiter's flash size."""
    rises: list[int] = []
    low = peak = values[0]
    rising = False
    for index, value in enumerate(values):
        if rising:
            peak = max(peak, value)
            if value <= peak - 0.1:
                rising, low = False, value
        else:
            low = min(low, value)
            if value >= low + 0.1:
                rises.append(index)
                rising, peak = True, value
    return rises


def _most_flashes(frames: list[list[RGB]]) -> int:
    """Return the most flashes any light starts within one second."""
    measures: list[Callable[[RGB], float]] = [max, lambda color: max(color) + 0.5 * min(color)]
    most = 0
    for measure in measures:
        for light in range(len(frames[0])):
            rises = _rises([measure(frame[light]) for frame in frames])
            for first in rises:
                most = max(most, sum(first <= rise < first + 30 for rise in rises))
    return most


def test_song_map_finds_the_drops_and_their_builds() -> None:
    """Both lifts out of a breakdown are drops on their exact bar, with a build before them."""
    song = _song_map()
    assert [round(drop.at_s / _BAR_S) for drop in song.drops] == [24, 56]
    assert all(drop.build_start_s < drop.at_s for drop in song.drops)
    assert max(drop.impact for drop in song.drops) == 1.0


def test_song_map_orders_the_sections() -> None:
    """The quiet parts, the verse and the drops land in different sections."""
    song = _song_map()
    kinds = [song.section_at((8 * block + 4) * _BAR_S).kind for block in range(len(_SONG))]
    assert kinds[2] == "breakdown"
    assert kinds[3] == kinds[4] == "peak"
    assert kinds[1] == kinds[5] == "groove"


def test_song_map_works_without_the_bands_of_older_analyses() -> None:
    """A song analyzed before the band envelopes existed still gets sections and drops."""
    song = _song_map(band_rms_low=None, band_rms_low_mid=None, band_rms_mid=None)
    assert len(song.drops) == 2


@pytest.mark.parametrize(
    "values",
    [{"downbeats": None}, {"rms_energy": None}, {"duration": None}, {"rms_energy": [0.0] * 1800}],
    ids=["no_bars", "no_energy", "no_duration", "silent"],
)
def test_song_map_needs_a_usable_analysis(values: dict[str, Any]) -> None:
    """A song that cannot be mapped returns None."""
    assert build_song_map(_analysis(**values)) is None


def test_song_style_follows_the_sound_and_the_genre() -> None:
    """A loud club track, the same track tagged techno and a soft ballad get their own style."""
    ballad = _analysis(
        (0.2, 0.3, 0.7, 0.3, 0.8, 0.2),
        bpm=72.0,
        loudness_integrated=-14.0,
        band_rms_low=[0.05] * 1800,
    )
    styles = [
        build_song_map(_analysis(loudness_integrated=-10.0), ["Pop"]),
        build_song_map(_analysis(), ["Techno"]),
        build_song_map(ballad, ["Acoustic"]),
    ]
    assert [song.style for song in styles if song] == ["club", "rave", "chill"]


def test_vocals_are_joined_over_breaths() -> None:
    """A short breath does not split a sung line, and the rest of the song has no vocals."""
    activity = [0.0] * 1800
    activity[200:260] = [0.9] * 60
    activity[263:300] = [0.9] * 37
    song = _song_map(vocal_activity=activity)
    assert len(song.vocals) == 1
    assert song.has_vocals_at(song.vocals[0][0] + 1.0)
    assert not song.has_vocals_at(1.0)


def test_harder_intensities_add_white() -> None:
    """In a peak every intensity shows more white than the one before."""
    parts = [
        _white_part(_play(ShowSettings(style="groove", intensity=level), section=_Section.PEAK))
        for level in ("classic", "normal", "hard")
    ]
    assert parts == sorted(set(parts))
    assert parts[2] > 0.05


def test_chill_songs_stay_soft_at_brutal() -> None:
    """A chill song has no effects, strobes or blackouts, however hard the show is set."""
    show = resolve_show(ShowSettings(intensity="brutal", strobes="peaks"), "chill")
    assert not show.effects
    assert show.strobes == "off"
    assert not show.slam
    assert show.blackout_beats == 0


def test_chill_songs_get_no_white() -> None:
    """A drop in a chill song changes the color without a white flash."""
    show = ShowSettings(style="chill", intensity="brutal")
    frames = _play(show, song=_song_map(), seconds=72 * _BAR_S)
    assert max(min(color) for frame in frames for color in frame) < 0.3


def test_a_build_leaves_the_verse_before_it_alone() -> None:
    """The build covers the eight quiet bars before the drop, and half of a longer breakdown."""
    assert round(_song_map().drops[0].build_start_s / _BAR_S) == 16
    long = build_song_map(_analysis((0.65, 0.65, 0.25, 0.25, 0.25, 0.25, 1.0, 1.0)))
    assert long is not None
    assert [round(drop.build_start_s / _BAR_S) for drop in long.drops] == [32]


def test_a_set_style_beats_the_song_style() -> None:
    """The song only picks the style on Automatic."""
    assert resolve_show(ShowSettings(style="club"), "chill").style == "club"
    assert resolve_show(ShowSettings(), "rave").style == "rave"


def test_effect_choices_override_the_show() -> None:
    """Always forces an effect into a classic show, Never takes it out of a rave."""
    always = ShowSettings(intensity="classic", effects={"backbeat": "always"})
    assert resolve_show(always, None).effects == {"backbeat"}
    never = ShowSettings(style="rave", intensity="brutal", effects={"backbeat": "never"})
    assert resolve_show(never, None).effects == set(PARTY_EFFECTS) - {"backbeat"}


@pytest.mark.parametrize(
    ("style", "effects", "strobes", "blackout_beats"),
    [
        ("chill", set(), "off", 0),
        ("groove", {"backbeat", "double_tap", "white_ring", "white_build"}, "big_drops", 1),
        ("club", set(PARTY_EFFECTS), "drops", 2),
        ("rave", set(PARTY_EFFECTS), "peaks", 2),
    ],
)
def test_awesome_pushes_each_style_to_its_limit(
    style: str, effects: set[str], strobes: str, blackout_beats: int
) -> None:
    """Awesome follows the song or the set style, and ignores every other choice."""
    turned_down = ShowSettings(
        intensity="classic",
        white_amount="low",
        strobes="off",
        blackouts="off",
        effects=dict.fromkeys(PARTY_EFFECTS, "never"),
        awesome=True,
    )
    show = resolve_show(turned_down, style)
    assert show.effects == effects
    assert (show.style, show.strobes, show.blackout_beats) == (style, strobes, blackout_beats)
    assert show.restrained is (style != "rave")
    assert resolve_show(replace(turned_down, style=style), "club") == show


def test_awesome_treats_an_unknown_song_as_club() -> None:
    """Without an analysis Awesome goes for more than the usual groove."""
    assert resolve_show(ShowSettings(awesome=True), None).style == "club"
    assert resolve_show(ShowSettings(intensity="hard"), None).style == "groove"


def test_an_awesome_chill_song_swells_to_white_once() -> None:
    """Only the biggest drop turns white, slowly, and the rest of the song stays in color."""
    song = _song_map()
    frames = _play(ShowSettings(style="chill", awesome=True), song=song, seconds=130)
    white = [i * _TICK_US / 1e6 for i, frame in enumerate(frames) if min(map(min, frame)) > 0.5]
    biggest = song.biggest_drop
    assert biggest is not None
    assert white
    assert biggest.at_s + _BEAT_S / 2 < white[0]
    assert white[-1] < biggest.at_s + 8 * _BEAT_S
    assert _most_flashes(frames) <= 3
    assert not _white_part(_play(ShowSettings(style="chill", intensity="brutal"), song=song))


def test_awesome_groove_strobes_on_big_drops_only() -> None:
    """A smaller drop hits without a strobe."""
    show = ShowSettings(style="groove", awesome=True)
    engine = PartyEngine(_row(2), random.Random(1), show=show)  # noqa: S311
    engine._drop_impact = 0.6
    assert engine._drop_strobe_beats() == 0
    engine._drop_impact = 0.9
    assert engine._drop_strobe_beats() == 4


@pytest.mark.parametrize("effect", PARTY_EFFECTS)
def test_every_effect_changes_the_lights(effect: str) -> None:
    """Each effect forced on alone shows up somewhere in a song."""
    song = _song_map()
    seconds = 72 * _BAR_S
    base = ShowSettings(
        style="club", intensity="normal", effects=dict.fromkeys(PARTY_EFFECTS, "never")
    )
    forced = ShowSettings(
        style="club",
        intensity="normal",
        effects={**dict.fromkeys(PARTY_EFFECTS, "never"), effect: "always"},
    )

    def render(show: ShowSettings) -> list[list[RGB]]:
        engine = PartyEngine(_row(), random.Random(1), show=show)  # noqa: S311
        engine.set_song_map(song, 0)
        interval = int(_BEAT_S * 1_000_000)
        frames = []
        for tick in range(int(seconds * 1_000_000 / _TICK_US)):
            now = tick * _TICK_US
            index = now // interval
            # a soft kick on each beat, and a hard one every seventh
            loud = 0.9 if index % 7 == 3 else 0.45
            spectrum = [loud if now - index * interval < 100_000 else 0.3] * 17
            beat = BeatEvent(index * interval, index % 4 == 0, interval)
            frames.append(engine.render("party_auto", now, _PALETTE, spectrum, beat, None))
        return frames

    assert render(forced) != render(base)


def test_the_drop_comes_out_of_a_blackout_into_full_white() -> None:
    """The last beat before a mapped drop is dark, then the whole room holds full white."""
    song = _song_map()
    frames = _play(ShowSettings(style="club", intensity="hard"), song=song, seconds=50.0)
    drop = int(song.drops[0].at_s * 1_000_000 / _TICK_US) + 1
    assert max(max(color) for frame in frames[drop - 10 : drop - 2] for color in frame) < 0.05
    assert all(min(color) == 1.0 for frame in frames[drop + 1 : drop + 5] for color in frame)


def test_a_mapped_build_starts_bars_ahead() -> None:
    """The build runs well past the six seconds the queued audio can show."""
    song = _song_map()
    sections: list[tuple[int, _Section]] = []
    _play(
        ShowSettings(style="club", intensity="hard"),
        song=song,
        seconds=50.0,
        on_tick=lambda engine, now: sections.append((now, engine._section)),
    )
    first = next(now for now, section in sections if section is _Section.BUILD)
    assert song.drops[0].at_s - first / 1_000_000 > 12.0


@pytest.mark.parametrize("interval_us", [250_000, 333_000, 476_190, 700_000])
@pytest.mark.parametrize("style", ["club", "rave"])
def test_hard_shows_stay_within_the_flash_limit(style: str, interval_us: int) -> None:
    """At any tempo no light flashes more than three times in a second, on and off drops."""
    bar_s = 4 * interval_us / 1_000_000
    analysis = _analysis()
    scale = bar_s / _BAR_S
    assert analysis.duration
    assert analysis.beats
    assert analysis.downbeats
    analysis.duration *= scale
    analysis.beats = [beat * scale for beat in analysis.beats]
    analysis.downbeats = [bar * scale for bar in analysis.downbeats]
    song = build_song_map(analysis)
    show = ShowSettings(style=style, intensity="brutal", white_amount="max", strobes="peaks")
    frames = _play(show, song=song, seconds=46 * bar_s, interval_us=interval_us, count=3)
    assert _most_flashes(frames[int(14 * bar_s * 1_000_000 / _TICK_US) :]) <= 3


def test_white_hits_go_before_colors() -> None:
    """The limiter dims colors, not the white backbeat of a busy peak."""
    show = ShowSettings(style="club", intensity="hard", effects={"white_ring": "never"})
    engine_hits: list[bool] = []
    frames: list[list[RGB]] = []

    def check(engine: PartyEngine, now: int) -> None:
        elapsed = now - engine._beat_us
        due = engine._beat_hits(engine._bar, engine._bar_beat) == (0.0,)
        engine_hits.append(due and elapsed < 90_000)

    frames = _play(show, section=_Section.PEAK, on_tick=check)
    hit_frames = [frame for frame, due in zip(frames, engine_hits, strict=True) if due]
    assert len(hit_frames) > 100
    assert all(min(color) > 0.95 for frame in hit_frames for color in frame)


def test_removing_the_flash_limit_speeds_up_the_strobe() -> None:
    """Without the limit a drop strobes faster than three times per second."""
    song = _song_map()
    start = int(song.drops[0].at_s * 1_000_000 / _TICK_US)
    limited, free = (
        _play(ShowSettings(awesome=True, flash_limit=limit), song=song, seconds=49.0)[start:]
        for limit in (True, False)
    )
    assert _most_flashes(limited) <= 3
    assert _most_flashes(free) > 5


def test_vocals_hold_back_the_phrase_strobe() -> None:
    """A peak phrase that is sung over ends without a strobe."""
    quiet, sung = _song_map(), _song_map(vocal_activity=[1.0] * 1800)
    show = ShowSettings(style="rave", intensity="hard", strobes="peaks")
    strobes = []
    for song in (quiet, sung):
        lit: list[bool] = []
        _play(
            show,
            song=song,
            seconds=80.0,
            on_tick=lambda engine, now, lit=lit: lit.append(  # type: ignore[misc]
                engine._phrase_strobe(now) is not None
            ),
        )
        strobes.append(any(lit))
    assert strobes == [True, False]


def test_a_track_change_forgets_the_song() -> None:
    """The next track does not run on the map and style of the one before."""
    engine = PartyEngine(_row(), show=ShowSettings(intensity="hard"))
    engine.set_song_map(_song_map(), 0)
    style = engine._show.style
    engine.clear_schedule()
    assert engine._song is None
    assert engine._show.style == "groove" != style


def test_match_beats_places_the_song_and_rejects_another_one() -> None:
    """The beats still ahead give the start of the song, unless they are of a different song."""
    analyzed = [0.5 + i * _BEAT_S for i in range(100)]
    ahead = [BeatTiming(timestamp_us=int(9_000_000 + b * 1e6), is_downbeat=False) for b in analyzed]
    anchor = _match_beats(analyzed, ahead[40:])
    assert anchor is not None
    assert abs(anchor - 9_000_000) < 10
    assert _match_beats([i * 0.6 for i in range(100)], ahead[40:]) is None
    assert _match_beats(analyzed[:10], ahead) is None
    assert _match_beats([], []) is None


async def test_bridge_hands_over_the_map_of_the_next_song() -> None:
    """Beats that already belong to the next queue item find that item's map."""
    analysis = _analysis()
    assert analysis.beats
    item = SimpleNamespace(
        queue_item_id="b",
        name="Song",
        media_item=SimpleNamespace(metadata=SimpleNamespace(genres={"House"})),
        streamdetails=SimpleNamespace(item_id="1", provider="test", media_type="track"),
    )
    other = SimpleNamespace(queue_item_id="a", name="Old", media_item=None, streamdetails=None)
    bridge = HueEntertainmentBridge.__new__(HueEntertainmentBridge)
    bridge._song = None
    bridge._analyzer = Mock()
    bridge.logger = Mock()
    bridge.target = Mock(client_id="hue")
    get_analysis = AsyncMock(return_value=analysis)
    bridge.mass = Mock()
    bridge.mass.players.get_active_queue.return_value = Mock(current_item=other, next_item=item)
    bridge.mass.streams.audio_analysis.get_audio_analysis = get_analysis
    beats = [BeatTiming(int(5_000_000 + b * 1e6), is_downbeat=False) for b in analysis.beats]
    await bridge._load_song_map(beats)
    song, anchor_us = bridge._analyzer.set_song_map.call_args.args
    assert song.drops
    assert abs(anchor_us - 5_000_000) < 10
    # a seek re-pushes the beats of the same song without another lookup
    await bridge._load_song_map(beats[20:])
    get_analysis.assert_awaited_once()


def test_genres_come_from_the_track_album_and_artists() -> None:
    """Every level of a queue item adds its genres; a missing one is skipped."""

    def media(*genres: str, **extra: Any) -> SimpleNamespace:
        return SimpleNamespace(metadata=SimpleNamespace(genres=set(genres) or None), **extra)

    track = media("Pop", album=media("Dance"), artists=[media("Electro"), SimpleNamespace()])
    assert _genres(Mock(media_item=track)) == {"Pop", "Dance", "Electro"}
    assert _genres(Mock(media_item=None)) == set()


def _config(**values: Any) -> Any:
    """Return a provider config holding these stored values."""
    return SimpleNamespace(get_value=values.get)


def test_awesome_overrides_the_stored_light_settings() -> None:
    """Awesome runs Party Auto at full brightness; vivid colors, latency and flash limit stay."""
    config = _config(
        party_awesome=True,
        color_mode="ambient",
        brightness=20,
        party_light_range="moody",
        party_full_white=False,
        party_vivid_colors=False,
        party_color_hop=False,
        hue_latency_ms=150,
    )
    assert settings.get_color_mode(config) == "party_auto"
    assert settings.get_brightness(config) == 100
    assert settings.get_party_light_range(config) == "bright"
    assert settings.get_party_full_white(config)
    assert not settings.get_party_vivid_colors(config)
    assert settings.get_party_color_hop(config)
    assert settings.get_hue_latency_ms(config) == 150
    show = settings.get_party_show(config)
    assert show.awesome
    assert show.flash_limit


def test_show_settings_fall_back_to_their_defaults() -> None:
    """Missing and no longer offered values read as the defaults."""
    show = settings.get_party_show(_config(party_style="gone", party_effect_backbeat="gone"))
    assert (show.style, show.intensity, show.strobes) == ("auto", "hard", "drops")
    assert show.effects["backbeat"] == "auto"
    assert show.flash_limit
    assert not settings.get_party_show(_config(party_no_flash_limit=True)).flash_limit


def _hues(frames: list[list[RGB]]) -> set[int]:
    """Return which of the red, green and blue test colors show up, white left aside."""
    return {
        color.index(max(color))
        for frame in frames
        for color in frame
        if max(color) > 0.3 and sorted(color)[1] < 0.3 * max(color)
    }


@pytest.mark.parametrize(("colors", "expected"), [("auto", 2), ("one", 1), ("two", 2), ("all", 3)])
def test_a_song_keeps_to_its_colors(colors: str, expected: int) -> None:
    """Party Auto uses no more colors than set, from the first bar to the last."""
    show = ShowSettings(intensity="hard", colors=colors)
    assert len(_hues(_play(show, song=_song_map(), seconds=130))) == expected


def test_classic_keeps_the_whole_palette() -> None:
    """The original look has no color limit and no handoff, unless a limit is set."""
    show = resolve_show(ShowSettings(intensity="classic"), "club")
    assert show.colors is None
    assert not show.handoff
    assert resolve_show(ShowSettings(intensity="classic", colors="one"), "club").colors == 1


def test_the_second_color_contrasts_with_the_first() -> None:
    """The color furthest from the lead color is kept, not just the next one."""
    engine = PartyEngine(_row(2), random.Random(1), show=ShowSettings(intensity="hard"))  # noqa: S311
    orange: RGB = (0.85, 0.3, 0.0)
    assert engine._song_colors([_PALETTE[0], orange, _PALETTE[1]]) == _PALETTE[:2]


@pytest.mark.parametrize("count", [1, 2, 6])
def test_a_handoff_ends_on_the_new_colors(count: int) -> None:
    """The room starts in the old color and is all in the new one at the end."""
    engine = PartyEngine(_row(count), random.Random(1), show=ShowSettings(intensity="hard"))  # noqa: S311
    red, green = [_PALETTE[0]], [_PALETTE[2]]
    beat = BeatEvent(0, True, 500_000)
    seen = [
        engine.render("party_auto", tick * _TICK_US, red, [], beat, None, Handoff(green, tick / 90))
        for tick in range(91)
    ]
    assert all(color[0] > color[1] for color in seen[0])
    assert all(color[1] > color[0] for color in seen[-1])
    if count > 2:
        middle = [color[1] > color[0] for color in seen[45]]
        assert any(middle)
        assert not all(middle)


def _opening_drops(song: SongMap | None, *, show: ShowSettings, start_us: int = 0) -> list[int]:
    """Return when drops start in a loud song that follows another one."""
    drops: list[int] = []

    def watch(engine: PartyEngine, now_us: int) -> None:
        if now_us == 0:
            engine.start_song(start_us)
        if engine._drop_start_us and engine._drop_start_us not in drops:
            drops.append(engine._drop_start_us)

    _play(show, song=song, seconds=50, on_tick=watch)
    return drops


def test_a_new_song_opens_on_its_first_loud_bar() -> None:
    """The hit comes where the map says the song gets loud, once."""
    song = build_song_map(_analysis((0.2, 0.2, 0.9, 0.9, 0.9, 0.9)))
    assert song is not None
    # without its own drop there, only the opening can hit
    song = replace(song, drops=())
    loud_s = song.next_loud(0.0)
    assert loud_s is not None
    drops = _opening_drops(song, show=ShowSettings(style="club", intensity="hard"))
    assert len(drops) == 1
    assert abs(drops[0] - max(loud_s, _BAR_S) * 1_000_000) < _BEAT_S * 1_000_000
    assert not _opening_drops(song, show=ShowSettings(style="chill", intensity="hard"))
    assert not _opening_drops(
        song, show=ShowSettings(style="club", intensity="hard", handoff=False)
    )
    assert not _opening_drops(song, show=ShowSettings(style="club", intensity="classic"))


def test_a_drop_close_by_takes_the_opening_hit() -> None:
    """A song whose own drop follows within eight bars does not get two hits."""
    song = _song_map()
    first = song.drops[0].at_s * 1_000_000
    drops = _opening_drops(song, show=ShowSettings(style="club", intensity="hard"))
    gaps = [later - earlier for earlier, later in pairwise(drops)]
    assert all(gap >= 8 * _BAR_S * 1_000_000 - _TICK_US for gap in gaps)
    assert any(abs(at - first) < _BEAT_S * 1_000_000 for at in drops)


def test_the_opening_stays_within_the_flash_limit() -> None:
    """Blending into a song and hitting on its opening keeps to three flashes per second."""
    engine = PartyEngine(
        _row(),
        random.Random(1),  # noqa: S311
        full_white=True,
        show=ShowSettings(intensity="brutal", white_amount="max", strobes="peaks", style="rave"),
    )
    engine.set_song_map(_song_map(), -60_000_000)
    interval_us = int(_BEAT_S * 1_000_000)
    frames = []
    for tick in range(1200):
        now = tick * _TICK_US
        if tick == 300:
            engine.start_song(now)
            engine.clear_schedule()
            engine.set_song_map(_song_map(), now)
        index = now // interval_us
        beat = BeatEvent(index * interval_us, index % 4 == 0, interval_us)
        handoff = Handoff(_PALETTE[::-1], tick / 300) if tick < 300 else None
        palette = _PALETTE if tick < 300 else _PALETTE[::-1]
        frames.append(engine.render("party_auto", now, palette, [], beat, None, handoff))
    assert _most_flashes(frames) <= 3


def _party_analyzer(**values: Any) -> AudioAnalyzer:
    """Return an analyzer that runs Party Auto while the song "a" plays."""
    analyzer = AudioAnalyzer(_row(2), color_mode="party_auto", seed=1, **values)
    analyzer.set_song("a", 0)
    return analyzer


def test_the_colors_last_until_the_next_song() -> None:
    """A seek keeps the colors, the next song brings the ones it was announced with."""
    analyzer = _party_analyzer(vivid_colors=True)
    first = analyzer._vivid_party_palette()
    analyzer.clear_beats()
    analyzer.set_song("a", 1_000_000)
    assert analyzer._vivid_party_palette() == first
    analyzer.plan_handoff("b", 10_000_000, 4_000_000)
    assert analyzer._handoff(5_000_000, vivid=True) is None
    handoff = analyzer._handoff(8_000_000, vivid=True)
    assert handoff is not None
    assert handoff.progress == 0.5
    analyzer.render(10_000_000)
    assert analyzer._vivid_party_palette() == handoff.palette
    assert handoff.palette != first
    # the queue still names the old song for a moment, and is late to announce the new one
    analyzer.set_song("a", 10_500_000)
    analyzer.plan_handoff("b", 10_000_000, 4_000_000)
    analyzer.clear_beat_schedule()
    analyzer.set_song("b", 11_000_000)
    assert analyzer._vivid_party_palette() == handoff.palette
    # going back to the old song later on is a real change
    analyzer.set_song("a", 60_000_000)
    assert analyzer._vivid_party_palette() != handoff.palette


def test_album_colors_blend_once_they_are_known() -> None:
    """Without the next cover's colors there is no blend; late answers are ignored."""
    analyzer = _party_analyzer()
    analyzer.plan_handoff("b", 10_000_000, 4_000_000)
    assert analyzer._handoff(8_000_000, vivid=False) is None
    analyzer.set_next_palette("c", {"primary": (255, 0, 0)})
    assert analyzer._handoff(8_000_000, vivid=False) is None
    analyzer.set_next_palette("b", {"primary": (255, 0, 0)})
    assert analyzer._handoff(8_000_000, vivid=False) is not None
    analyzer.render(10_000_000)
    assert analyzer._server_palette["primary"] == (255, 0, 0)


def test_a_cover_with_one_hue_stays_close_to_it() -> None:
    """The cover's hue leads, and the other colors are its neighbors."""
    analyzer = _party_analyzer()
    analyzer.apply_color_palette({"primary": (20, 40, 160), "on_dark": (240, 240, 255)})
    palette = analyzer._album_party_palette()
    assert palette is not None
    hues = [colorsys.rgb_to_hsv(*color)[0] for color in palette]
    assert len(palette) == 3
    assert hues[0] == pytest.approx(colorsys.rgb_to_hsv(20, 40, 160)[0])
    assert all(abs(hue - hues[0]) < 0.1 for hue in hues)


@pytest.mark.parametrize("style", ["chill", "groove", "club", "rave"])
def test_a_cover_with_one_hue_gets_the_same_white(style: str) -> None:
    """Awesome hits a song with white as often with one hue as with a colorful cover."""
    analyzer = _party_analyzer()
    analyzer.apply_color_palette({"primary": (20, 40, 160)})
    palette = analyzer._album_party_palette()
    assert palette is not None
    show = ShowSettings(style=style, awesome=True)
    song = _song_map()
    seconds = len(_SONG) * 8 * _BAR_S
    one_hue = _white_part(_play(show, song=song, seconds=seconds, palette=palette))
    assert one_hue > 0
    colorful = _white_part(_play(show, song=song, seconds=seconds))
    assert one_hue == pytest.approx(colorful, rel=0.15)


def test_a_cover_without_color_gets_the_vivid_colors() -> None:
    """A black and white cover has nothing to match, also while its song blends in."""
    grey: dict[str, tuple[int, int, int] | None] = {
        "primary": (120, 120, 120),
        "on_dark": (250, 250, 250),
    }
    analyzer = _party_analyzer()
    analyzer.apply_color_palette(grey)
    assert analyzer._album_party_palette() is None
    analyzer.plan_handoff("b", 10_000_000, 4_000_000)
    analyzer.set_next_palette("b", grey)
    handoff = analyzer._handoff(8_000_000, vivid=False)
    assert handoff is not None
    assert len(handoff.palette) == 12
    analyzer.render(10_000_000)
    assert analyzer._vivid_party_palette() == handoff.palette


def test_a_song_without_crossfade_does_not_blend() -> None:
    """The colors change at once where the songs do not overlap, or the plan is dropped."""
    analyzer = _party_analyzer(vivid_colors=True)
    first = analyzer._vivid_party_palette()
    analyzer.plan_handoff("b", 10_000_000, 0)
    assert analyzer._handoff(9_999_999, vivid=True) is None
    analyzer.cancel_handoff()
    analyzer.render(10_000_000)
    assert analyzer._vivid_party_palette() == first


async def test_bridge_announces_the_next_song(monkeypatch: pytest.MonkeyPatch) -> None:
    """The bridge passes on when the next song starts, the overlap and its cover colors."""
    names = ("background_dark", "background_light", "primary", "accent", "on_dark", "on_light")
    palette = SimpleNamespace(**dict.fromkeys(names, (1, 2, 3)))
    get_palette = AsyncMock(return_value=palette)
    monkeypatch.setattr(
        "music_assistant.providers.hue_entertainment.bridge.get_palette_for_url", get_palette
    )
    item = SimpleNamespace(
        queue_item_id="b", image=Mock(), streamdetails=SimpleNamespace(seek_position=8)
    )
    player = Mock(spec=SendspinPlayer)
    player.playback_session = Mock()
    media = Mock(source_id="queue", queue_item_id="b")
    player.playback_session.upcoming_item.return_value = (Mock(), media, 5_000_000)
    bridge = HueEntertainmentBridge.__new__(HueEntertainmentBridge)
    bridge._analyzer = analyzer = Mock()
    bridge._next_item_id = bridge._next_palette_task = None
    bridge._sendspin_client = Mock()
    bridge._sendspin_client.group.clients = [Mock(client_id="hue"), Mock(client_id="speaker")]
    bridge.provider = bridge.sendspin_server = Mock()
    bridge.target = Mock(client_id="hue")
    bridge.mass = Mock()
    bridge.mass.create_task = asyncio.ensure_future
    bridge.mass.players.get_protocol.side_effect = {"hue": Mock(), "speaker": player}.get
    bridge.mass.players.get_active_queue.return_value.current_item.queue_item_id = "a"
    bridge.mass.player_queues.get_item.return_value = item
    bridge._follow_songs()
    bridge._follow_songs()
    assert analyzer.set_song.call_args.args[0] == "a"
    analyzer.plan_handoff.assert_called_with("b", 5_000_000, 8_000_000)
    task: Any = bridge._next_palette_task
    await task
    get_palette.assert_awaited_once()
    analyzer.set_next_palette.assert_called_once_with("b", dict.fromkeys(names, (1, 2, 3)))
    player.playback_session.upcoming_item.return_value = None
    bridge._follow_songs()
    analyzer.cancel_handoff.assert_called_once()


def test_color_and_handoff_settings() -> None:
    """Both settings are read, and a missing or unknown value is the default."""
    show = settings.get_party_show(_config(party_colors="one", party_handoff=False))
    assert (show.colors, show.handoff) == ("one", False)
    show = settings.get_party_show(_config(party_colors="gone"))
    assert (show.colors, show.handoff) == ("auto", True)
    awesome = resolve_show(ShowSettings(colors="all", handoff=False, awesome=True), None)
    assert (awesome.colors, awesome.handoff) == (2, True)
