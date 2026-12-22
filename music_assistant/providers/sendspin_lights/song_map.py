"""
Section map of a whole song for the party lights.

Built from the stored audio analysis: where the song is quiet, moving or at its peak, where
its drops land, where someone sings, and which style of light show suits it.
"""

from __future__ import annotations

import bisect
import itertools
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from music_assistant.models.audio_analysis import AudioAnalysisData

BREAKDOWN: Final[str] = "breakdown"
CALM: Final[str] = "calm"
GROOVE: Final[str] = "groove"
PEAK: Final[str] = "peak"

_MIN_BARS: Final[int] = 8
_WINDOW_BARS: Final[int] = 4
_MIN_SECTION_BARS: Final[int] = 4
_BREAKDOWN_LEVEL: Final[float] = 0.4
_CALM_LEVEL: Final[float] = 0.6
_PEAK_LEVEL: Final[float] = 0.82

# A drop lifts the next bars this much over the ones before it, as a part of the song's loud level.
_DROP_STEP: Final[float] = 0.2
_DROP_LEVEL: Final[float] = 0.75
_DROP_SPACING_BARS: Final[int] = 8
_LEAD_IN_MARGIN: Final[float] = 0.15
_SHORT_LEAD_IN_BARS: Final[int] = 8
_BUILD_BARS: Final[tuple[int, ...]] = (16, 8, 4, 2)

_VOCAL_LEVEL: Final[float] = 0.5

# Genre words with their nudge on the style score; the strongest match counts.
_GENRE_SCORES: Final[tuple[tuple[float, tuple[str, ...]], ...]] = (
    (
        1.2,
        (
            "techno",
            "trance",
            "hardstyle",
            "drum and bass",
            "drum & bass",
            "drum'n'bass",
            "dubstep",
            "big room",
            "edm",
            "electro house",
            "rave",
            "gabber",
            "jungle",
        ),
    ),
    (0.75, ("house", "dance", "electronic", "electro", "disco", "club", "garage", "metal")),
    (
        -1.2,
        (
            "ambient",
            "acoustic",
            "ballad",
            "folk",
            "classical",
            "jazz",
            "lounge",
            "chill",
            "downtempo",
            "singer/songwriter",
            "new age",
            "lo-fi",
        ),
    ),
)
_GROOVE_SCORE: Final[float] = -0.75
_CLUB_SCORE: Final[float] = 1.75
_RAVE_SCORE: Final[float] = 3.5


@dataclass(frozen=True, slots=True)
class SongSection:
    """A stretch of the song, in seconds of the track."""

    kind: str
    start_s: float
    end_s: float
    # loudness and bass against the song's own loudest section, 0-1
    level: float


@dataclass(frozen=True, slots=True)
class SongDrop:
    """A sudden lift in the song, with the build that leads into it."""

    build_start_s: float
    at_s: float
    # size against the song's biggest drop, 0-1
    impact: float


@dataclass(frozen=True, slots=True)
class SongMap:
    """What the lights know about a whole song."""

    style: str
    score: float
    sections: tuple[SongSection, ...]
    drops: tuple[SongDrop, ...]
    vocals: tuple[tuple[float, float], ...]

    def section_at(self, position_s: float) -> SongSection:
        """
        Return the section playing at a position; the first or last one outside the song.

        :param position_s: Position in the track, in seconds.
        """
        index = bisect.bisect_right(self.sections, position_s, key=lambda item: item.start_s) - 1
        return self.sections[max(0, index)]

    @property
    def biggest_drop(self) -> SongDrop | None:
        """Return the drop with the most impact, the first one of equals."""
        return max(self.drops, key=lambda drop: drop.impact, default=None)

    def next_loud(self, position_s: float) -> float | None:
        """
        Return the first position from here on that is in a groove or peak section, if any.

        :param position_s: Position in the track, in seconds.
        """
        return next(
            (
                max(position_s, section.start_s)
                for section in self.sections
                if section.kind in (GROOVE, PEAK) and section.end_s > position_s
            ),
            None,
        )

    def next_drop(self, position_s: float) -> SongDrop | None:
        """
        Return the first drop still ahead of a position.

        :param position_s: Position in the track, in seconds.
        """
        index = bisect.bisect_right(self.drops, position_s, key=lambda item: item.at_s)
        return self.drops[index] if index < len(self.drops) else None

    def has_vocals_at(self, position_s: float) -> bool:
        """
        Return whether someone sings at a position.

        :param position_s: Position in the track, in seconds.
        """
        index = bisect.bisect_right(self.vocals, position_s, key=lambda item: item[0]) - 1
        return index >= 0 and position_s < self.vocals[index][1]


def build_song_map(analysis: AudioAnalysisData, genres: Iterable[str] = ()) -> SongMap | None:
    """
    Map a song from its stored analysis, or return None when that holds too little.

    :param analysis: The merged audio analysis of the track.
    :param genres: Genre names of the track, used as a nudge for the style.
    """
    bars = sorted(set(analysis.downbeats or ()))
    if len(bars) < _MIN_BARS or not analysis.rms_energy or not analysis.duration:
        return None
    edges = [*bars, bars[-1] + (bars[-1] - bars[0]) / (len(bars) - 1)]
    energy = _bar_levels(analysis.rms_energy, edges, analysis.duration)
    if energy is None:
        return None
    bass = (
        _bar_levels(analysis.band_rms_low, edges, analysis.duration)
        if analysis.band_rms_low
        else None
    )
    levels = [(first + second) / 2 for first, second in zip(energy, bass or energy, strict=True)]
    score = _style_score(analysis, energy, bass, genres)
    return SongMap(
        style=_style(score),
        score=score,
        sections=_find_sections(levels, edges),
        drops=_find_drops(levels, edges),
        vocals=_find_vocals(analysis.vocal_activity, analysis.duration),
    )


def _bar_levels(series: Sequence[float], edges: list[float], duration: float) -> list[float] | None:
    """Return a series averaged per bar, against its own loud level; None for silence."""
    per_second = len(series) / duration
    levels: list[float] = []
    for start, end in itertools.pairwise(edges):
        first = min(len(series) - 1, int(start * per_second))
        last = max(first + 1, min(len(series), int(end * per_second)))
        levels.append(sum(series[first:last]) / (last - first))
    loud = _percentile(levels, 0.9)
    if loud <= 0.0:
        return None
    return [min(1.2, level / loud) for level in levels]


def _find_sections(levels: list[float], edges: list[float]) -> tuple[SongSection, ...]:
    """Split the bars into breakdown, calm, groove and peak sections."""
    # a median evens out single bars without moving the edges between sections
    smooth = [
        _percentile(levels[max(0, index - 1) : index + 2], 0.5) for index in range(len(levels))
    ]
    # a song that is loud all the way still gets its louder half as peaks
    peak_level = max(_PEAK_LEVEL, _percentile(smooth, 0.5))
    kinds: list[str] = []
    for level in smooth:
        if level >= peak_level:
            kinds.append(PEAK)
        elif level >= _CALM_LEVEL:
            kinds.append(GROOVE)
        elif level >= _BREAKDOWN_LEVEL:
            kinds.append(CALM)
        else:
            kinds.append(BREAKDOWN)
    runs: list[list[int]] = []
    for index, kind in enumerate(kinds):
        if runs and kinds[runs[-1][0]] == kind:
            runs[-1][1] = index + 1
        else:
            runs.append([index, index + 1])
    merged: list[tuple[str, int, int]] = []
    for start, end in runs:
        if merged and (end - start < _MIN_SECTION_BARS or merged[-1][0] == kinds[start]):
            merged[-1] = (merged[-1][0], merged[-1][1], end)
        else:
            merged.append((kinds[start], start, end))
    means = [_mean(levels[start:end]) for _, start, end in merged]
    top = max(means)
    return tuple(
        SongSection(kind, edges[start], edges[end], mean / top if top > 0.0 else 0.0)
        for (kind, start, end), mean in zip(merged, means, strict=True)
    )


def _find_drops(levels: list[float], edges: list[float]) -> tuple[SongDrop, ...]:
    """Find the bars where the song suddenly lifts, strongest first, then in song order."""
    steps: list[tuple[float, int]] = []
    for index in range(_WINDOW_BARS, len(levels) - 1):
        after = _mean(levels[index : index + _WINDOW_BARS])
        before = _mean(levels[index - _WINDOW_BARS : index])
        if after >= _DROP_LEVEL and after - before >= _DROP_STEP:
            # the lift between the two bars themselves pins the drop to the right one
            steps.append((after - before + 0.5 * (levels[index] - levels[index - 1]), index))
    chosen: list[tuple[float, int]] = []
    for step, index in sorted(steps, reverse=True):
        if all(abs(index - other) >= _DROP_SPACING_BARS for _, other in chosen):
            chosen.append((step, index))
    if not chosen:
        return ()
    biggest = chosen[0][0]
    drops: list[SongDrop] = []
    previous = 0
    for step, index in sorted(chosen, key=lambda item: item[1]):
        loud = _mean(levels[index : index + _WINDOW_BARS])
        # the lead-in is the quiet part right before the drop, not the verse before that
        ceiling = min(0.9 * loud, _mean(levels[index - _WINDOW_BARS : index]) + _LEAD_IN_MARGIN)
        quiet = 0
        while index - quiet > previous and levels[index - quiet - 1] < ceiling:
            quiet += 1
        # a long one stays dark for its first half
        limit = max(quiet // 2, min(quiet, _SHORT_LEAD_IN_BARS))
        length = next((bars for bars in _BUILD_BARS if bars <= limit), 1)
        drops.append(SongDrop(edges[index - length], edges[index], step / biggest))
        previous = index
    return tuple(drops)


def _find_vocals(
    activity: Sequence[float] | None, duration: float
) -> tuple[tuple[float, float], ...]:
    """Return the stretches with vocals, in seconds."""
    if not activity:
        return ()
    step = duration / len(activity)
    windows: list[tuple[float, float]] = []
    for index, value in enumerate(activity):
        if value < _VOCAL_LEVEL:
            continue
        start, end = index * step, (index + 1) * step
        # breaths between words do not end a line
        if windows and start - windows[-1][1] < 1.0:
            windows[-1] = (windows[-1][0], end)
        else:
            windows.append((start, end))
    return tuple(windows)


def _style_score(
    analysis: AudioAnalysisData,
    energy: list[float],
    bass: list[float] | None,
    genres: Iterable[str],
) -> float:
    """Score how hard the song hits: tempo, loudness, bass, dynamics, then a genre nudge."""
    score = 0.0
    if (loudness := analysis.loudness_integrated) is not None:
        score += max(-1.5, min(1.5, (loudness + 12.0) / 3.0))
    if (bpm := analysis.bpm) is not None:
        if 118.0 <= bpm <= 150.0:
            score += 1.0
        elif bpm > 150.0:
            score += 0.5
        elif bpm < 90.0:
            score -= 0.5
    if (share := _bass_share(analysis)) is not None:
        score += max(-1.0, min(1.0, (share - 0.35) * 4.0))
    if bass is not None and sum(level >= 0.5 for level in bass) >= 0.7 * len(bass):
        score += 0.5
    if _percentile(energy, 0.25) < 0.45:
        score -= 0.75
    if (level := analysis.energy_level) is not None:
        score += (level - 5.5) / 3.0
    if (danceability := analysis.danceability) is not None:
        score += (danceability - 0.5) * 2.0
    return score + _genre_score(genres)


def _style(score: float) -> str:
    """Return the style of light show for a score."""
    if score < _GROOVE_SCORE:
        return "chill"
    if score < _CLUB_SCORE:
        return "groove"
    return "club" if score < _RAVE_SCORE else "rave"


def _bass_share(analysis: AudioAnalysisData) -> float | None:
    """Return the part of the song's power that sits in its bass."""
    bands = (
        analysis.band_rms_low,
        analysis.band_rms_low_mid,
        analysis.band_rms_mid,
        analysis.band_rms_high,
    )
    powers = [sum(value * value for value in band or ()) for band in bands]
    total = sum(powers)
    return powers[0] / total if powers[0] > 0.0 and total > 0.0 else None


def _genre_score(genres: Iterable[str]) -> float:
    """Return the strongest nudge among the genres."""
    names = [genre.lower() for genre in genres]
    matches = [
        score for score, words in _GENRE_SCORES for word in words if any(word in n for n in names)
    ]
    return max(matches, key=abs, default=0.0)


def _mean(values: Sequence[float]) -> float:
    """Return the average."""
    return sum(values) / len(values)


def _percentile(values: Sequence[float], fraction: float) -> float:
    """Return the value below which this fraction of the values lies."""
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(fraction * len(ordered)))]
