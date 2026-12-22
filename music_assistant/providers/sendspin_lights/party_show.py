"""Settings of a Party Auto light show, and the rules that turn them into active effects."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final

PARTY_STYLES: Final[tuple[str, ...]] = ("auto", "chill", "groove", "club", "rave")
PARTY_INTENSITIES: Final[tuple[str, ...]] = ("classic", "normal", "hard", "brutal")
PARTY_WHITE_AMOUNTS: Final[tuple[str, ...]] = ("low", "medium", "high", "max")
PARTY_STROBES: Final[tuple[str, ...]] = ("off", "drops", "peaks")
PARTY_BLACKOUTS: Final[tuple[str, ...]] = ("off", "short", "long")
# how many colors a song gets, white hits aside
PARTY_COLORS: Final[tuple[str, ...]] = ("auto", "one", "two", "all")
PARTY_EFFECTS: Final[tuple[str, ...]] = (
    "backbeat",
    "double_tap",
    "kick_hits",
    "white_ring",
    "white_build",
    "hard_cut",
    "white_swap",
    "dark_gaps",
)
PARTY_EFFECT_CHOICES: Final[tuple[str, ...]] = ("auto", "always", "never")

DEFAULT_PARTY_STYLE: Final[str] = "auto"
DEFAULT_PARTY_INTENSITY: Final[str] = "hard"
DEFAULT_PARTY_WHITE_AMOUNT: Final[str] = "high"
DEFAULT_PARTY_STROBES: Final[str] = "drops"
DEFAULT_PARTY_BLACKOUTS: Final[str] = "short"
DEFAULT_PARTY_COLORS: Final[str] = "auto"
DEFAULT_PARTY_HANDOFF: Final[bool] = True
DEFAULT_PARTY_EFFECT: Final[str] = "auto"

# The style of a song that has not been analyzed yet.
_UNKNOWN_STYLE: Final[str] = "groove"
_UNKNOWN_AWESOME_STYLE: Final[str] = "club"
_TIERS: Final[tuple[frozenset[str], ...]] = (
    frozenset({"double_tap", "white_ring"}),
    frozenset({"double_tap", "white_ring", "backbeat"}),
    frozenset({"double_tap", "white_ring", "backbeat", "white_build"}),
    frozenset({"double_tap", "white_ring", "backbeat", "white_build", "kick_hits", "dark_gaps"}),
    frozenset(PARTY_EFFECTS),
)
_STYLE_TIERS: Final[dict[str, dict[str, int]]] = {
    "groove": {"normal": 0, "hard": 1, "brutal": 3},
    "club": {"normal": 2, "hard": 3, "brutal": 4},
    "rave": {"normal": 3, "hard": 4, "brutal": 4},
}
_COLOR_COUNTS: Final[dict[str, int | None]] = {"one": 1, "two": 2, "all": None}
_BLACKOUT_BEATS: Final[dict[str, int]] = {"off": 0, "short": 1, "long": 2}


@dataclass(frozen=True, slots=True)
class ShowSettings:
    """What the user asked of Party Auto; the defaults keep its original look."""

    style: str = DEFAULT_PARTY_STYLE
    intensity: str = "classic"
    white_amount: str = DEFAULT_PARTY_WHITE_AMOUNT
    strobes: str = DEFAULT_PARTY_STROBES
    blackouts: str = DEFAULT_PARTY_BLACKOUTS
    # choice per effect of PARTY_EFFECTS, a missing effect is on auto
    effects: Mapping[str, str] = field(default_factory=dict)
    colors: str = DEFAULT_PARTY_COLORS
    handoff: bool = DEFAULT_PARTY_HANDOFF
    awesome: bool = False
    flash_limit: bool = True


@dataclass(frozen=True, slots=True)
class Show:
    """The effects that run for the current song."""

    style: str
    effects: frozenset[str]
    # index into PARTY_WHITE_AMOUNTS
    amount: int
    # one of PARTY_STROBES, or "big_drops"
    strobes: str
    # beats of darkness before a drop, 0 keeps the original dip
    blackout_beats: int
    # hold full white on a drop instead of fading from it right away
    slam: bool
    # follow the sections and drops of the analyzed song
    use_song_map: bool
    # spend less white on the smaller sections, and strobe less over vocals
    restrained: bool
    # colors per song, None for the whole palette
    colors: int | None
    # carry the lights from one song into the next
    handoff: bool
    # let a song without other white swell to white once, on its biggest drop
    swell: bool = False

    @property
    def soft(self) -> bool:
        """Return whether the song gets no white at all by itself."""
        return self.style == "chill" and self.use_song_map


def _awesome_show(
    style: str, *, effects: frozenset[str], strobes: str, blackouts: str, restrained: bool = True
) -> Show:
    """Return a show that pushes a style as far as its songs can take."""
    return Show(
        style=style,
        effects=effects,
        amount=len(PARTY_WHITE_AMOUNTS) - 1,
        strobes=strobes,
        blackout_beats=_BLACKOUT_BEATS[blackouts],
        slam=style != "chill",
        use_song_map=True,
        restrained=restrained,
        colors=2,
        handoff=True,
        swell=style == "chill",
    )


_AWESOME_SHOWS: Final[dict[str, Show]] = {
    "chill": _awesome_show("chill", effects=frozenset(), strobes="off", blackouts="off"),
    "groove": _awesome_show("groove", effects=_TIERS[2], strobes="big_drops", blackouts="short"),
    "club": _awesome_show("club", effects=_TIERS[4], strobes="drops", blackouts="long"),
    "rave": _awesome_show(
        "rave", effects=_TIERS[4], strobes="peaks", blackouts="long", restrained=False
    ),
}


def resolve_show(settings: ShowSettings, song_style: str | None) -> Show:
    """
    Return the effects to run.

    :param settings: What the user asked for.
    :param song_style: The style the song analysis suggests, None while it is unknown.
    """
    unknown = _UNKNOWN_AWESOME_STYLE if settings.awesome else _UNKNOWN_STYLE
    style = settings.style if settings.style != "auto" else song_style or unknown
    if settings.awesome:
        return _AWESOME_SHOWS[style]
    classic = settings.intensity == "classic"
    colors = settings.colors
    if colors == "auto":
        colors = "all" if classic else "two"
    plain = classic or style == "chill"
    automatic = frozenset() if plain else _TIERS[_STYLE_TIERS[style][settings.intensity]]
    effects = frozenset(
        effect
        for effect in PARTY_EFFECTS
        if (choice := settings.effects.get(effect, DEFAULT_PARTY_EFFECT)) == "always"
        or (choice == "auto" and effect in automatic)
    )
    return Show(
        style=style,
        effects=effects,
        amount=PARTY_WHITE_AMOUNTS.index(settings.white_amount),
        strobes="off" if plain else settings.strobes,
        blackout_beats=0 if plain else _BLACKOUT_BEATS[settings.blackouts],
        slam=not plain,
        use_song_map=not classic,
        restrained=True,
        colors=_COLOR_COUNTS[colors],
        handoff=settings.handoff and not classic,
    )
