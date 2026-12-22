"""Constants for the ElevenLabs Text-to-speech provider."""

from __future__ import annotations

from typing import Final

CONF_API_KEY: Final[str] = "api_key"
CONF_MODEL: Final[str] = "model"
CONF_VOICES: Final[str] = "voices"

API_BASE_URL: Final[str] = "https://api.elevenlabs.io"
DEFAULT_MODEL: Final[str] = "eleven_multilingual_v2"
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
