"""Constants for the ElevenLabs Text-to-speech provider."""

from __future__ import annotations

from typing import Final

CONF_API_KEY: Final[str] = "api_key"
CONF_MODEL: Final[str] = "model"
CONF_VOICES: Final[str] = "voices"
CONF_CUSTOM_STYLE: Final[str] = "custom_style"
CONF_STABILITY: Final[str] = "stability"
CONF_SIMILARITY: Final[str] = "similarity_boost"
CONF_STYLE: Final[str] = "style"
CONF_SPEED: Final[str] = "speed"

API_BASE_URL: Final[str] = "https://api.elevenlabs.io"
DEFAULT_MODEL: Final[str] = "eleven_v4"
# the voice settings by key, as percentages: (default, lowest, highest)
STYLE_SETTINGS: Final[dict[str, tuple[int, int, int]]] = {
    CONF_STABILITY: (50, 0, 100),
    CONF_SIMILARITY: (75, 0, 100),
    CONF_STYLE: (0, 0, 100),
    CONF_SPEED: (100, 70, 120),
}
# the voice settings that the Eleven v4 models do not have
V4_UNSUPPORTED_SETTINGS: Final[tuple[str, ...]] = (CONF_STYLE, CONF_SPEED)
# models that perform a cue in square brackets, every other one may read it out loud
EXPRESSIVE_MODEL_PREFIXES: Final[tuple[str, ...]] = ("eleven_v3", "eleven_v4")
# the documented cues that suit a voice speaking to listeners
SPEECH_CUES: Final[tuple[str, ...]] = (
    "excited",
    "happy",
    "laughs",
    "chuckles",
    "mischievously",
    "sarcastic",
    "curious",
    "surprised",
    "thoughtful",
    "whispers",
    "sighs",
    "short pause",
)
# mp3 at 128 kbps is the best format that is available on every ElevenLabs plan
OUTPUT_FORMAT: Final[str] = "mp3_44100_128"

# listing runs during provider load so it must give up quickly, while a long text
# can legitimately take a while to render
LIST_TIMEOUT_SECONDS: Final[int] = 10
SPEECH_TIMEOUT_SECONDS: Final[int] = 120

VOICES_PAGE_SIZE: Final[int] = 100
MAX_VOICES_PAGES: Final[int] = 10

# rendered clips older than this are removed from the on-disk cache
CACHE_MAX_AGE: Final[int] = 24 * 3600
