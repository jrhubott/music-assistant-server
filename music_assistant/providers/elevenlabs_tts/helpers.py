"""Client helpers for the ElevenLabs API."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from aiohttp import ClientError, ClientTimeout
from music_assistant_models.errors import (
    InvalidDataError,
    LoginFailed,
    ProviderUnavailableError,
    RateLimited,
)

from music_assistant.helpers.json import JSON_DECODE_EXCEPTIONS, json_loads
from music_assistant.helpers.throttle_retry import parse_retry_after
from music_assistant.helpers.tts import LANGUAGE_ALIASES

from .constants import (
    API_BASE_URL,
    LIST_TIMEOUT_SECONDS,
    MAX_VOICES_PAGES,
    OUTPUT_FORMAT,
    SPEECH_TIMEOUT_SECONDS,
    V4_UNSUPPORTED_SETTINGS,
    VOICES_PAGE_SIZE,
)

if TYPE_CHECKING:
    from aiohttp import ClientSession

NUMERIC_VOICE_SETTINGS = ("stability", "similarity_boost", "style", "speed")
SPEAKER_BOOST_SETTING = "use_speaker_boost"


@dataclass(frozen=True, slots=True)
class Voice:
    """A voice of the ElevenLabs account."""

    id: str
    name: str
    category: str


async def list_voices(http_session: ClientSession, api_key: str) -> list[Voice]:
    """
    Return the voices of the account, sorted by name.

    :param http_session: The HTTP session to request with.
    :param api_key: The API key to authenticate with.
    """
    voices: dict[str, Voice] = {}
    params = {"page_size": str(VOICES_PAGE_SIZE), "include_total_count": "false"}
    for _ in range(MAX_VOICES_PAGES):
        data = _parse_json(
            await _request(
                http_session, "GET", "/v2/voices", api_key, LIST_TIMEOUT_SECONDS, params=params
            )
        )
        if not isinstance(data, dict) or not isinstance(data.get("voices"), list):
            raise InvalidDataError("ElevenLabs returned an unexpected list of voices")
        for item in data["voices"]:
            if isinstance(item, dict) and (voice_id := item.get("voice_id")):
                voices[voice_id] = Voice(
                    id=voice_id,
                    name=item.get("name") or voice_id,
                    category=item.get("category") or "",
                )
        if not data.get("has_more") or not (page_token := data.get("next_page_token")):
            break
        params["next_page_token"] = page_token
    return sorted(voices.values(), key=lambda voice: voice.name.casefold())


async def list_models(http_session: ClientSession, api_key: str) -> dict[str, str]:
    """
    Return the names of the models that can render speech, keyed by model id.

    :param http_session: The HTTP session to request with.
    :param api_key: The API key to authenticate with.
    """
    data = _parse_json(
        await _request(http_session, "GET", "/v1/models", api_key, LIST_TIMEOUT_SECONDS)
    )
    if not isinstance(data, list):
        raise InvalidDataError("ElevenLabs returned an unexpected list of models")
    return {
        item["model_id"]: item.get("name") or item["model_id"]
        for item in data
        if isinstance(item, dict) and item.get("model_id") and item.get("can_do_text_to_speech")
    }


async def request_speech(
    http_session: ClientSession, api_key: str, voice_id: str, payload: dict[str, Any]
) -> bytes:
    """
    Return the rendered audio for a speech request.

    :param http_session: The HTTP session to request with.
    :param api_key: The API key to authenticate with.
    :param voice_id: The voice to render with.
    :param payload: The body of the request, see build_speech_payload.
    """
    audio = await _request(
        http_session,
        "POST",
        f"/v1/text-to-speech/{voice_id}",
        api_key,
        SPEECH_TIMEOUT_SECONDS,
        params={"output_format": OUTPUT_FORMAT},
        json=payload,
    )
    if not audio:
        raise InvalidDataError("ElevenLabs returned no audio")
    return audio


def build_speech_payload(
    message: str,
    model: str,
    language: str | None = None,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Return the body of a speech request.

    :param message: The text to convert to speech.
    :param model: The id of the model to render with.
    :param language: Optional language code, a bare one like 'nl' or a regional one like 'nl-NL'.
    :param options: Optional voice settings that override those stored with the voice.
    """
    payload: dict[str, Any] = {"text": message, "model_id": model}
    # the multilingual v2 models do not support the parameter and detect the language from
    # the text, every other model ignores a language it does not know
    if language and "multilingual_v2" not in model:
        code = language.replace("_", "-").partition("-")[0].lower()
        payload["language_code"] = LANGUAGE_ALIASES.get(code, code)
    voice_settings = _parse_voice_settings(options or {})
    if "stability" in voice_settings and model.startswith("eleven_v3"):
        # this model refuses any other value than 0, 0.5 and 1
        voice_settings["stability"] = round(voice_settings["stability"] * 2) / 2
    if model.startswith("eleven_v4"):
        for key in V4_UNSUPPORTED_SETTINGS:
            voice_settings.pop(key, None)
    if voice_settings:
        payload["voice_settings"] = voice_settings
    return payload


def _parse_voice_settings(options: dict[str, Any]) -> dict[str, float | bool]:
    """
    Return the voice settings held by the given options, leaving out unknown ones.

    :param options: The options as entered by the user, so the values can be strings.
    """
    settings: dict[str, float | bool] = {}
    for key in NUMERIC_VOICE_SETTINGS:
        if (value := options.get(key)) in (None, ""):
            continue
        try:
            settings[key] = float(value)
        except (TypeError, ValueError) as err:
            raise InvalidDataError(f"Voice setting '{key}' must be a number") from err
    if (boost := options.get(SPEAKER_BOOST_SETTING)) not in (None, ""):
        settings[SPEAKER_BOOST_SETTING] = str(boost).strip().lower() in ("true", "1", "yes", "on")
    return settings


async def _request(
    http_session: ClientSession,
    method: str,
    path: str,
    api_key: str,
    timeout: int,
    *,
    params: dict[str, str] | None = None,
    json: dict[str, Any] | None = None,
) -> bytes:
    """Perform one API request and return the response body."""
    try:
        async with http_session.request(
            method,
            f"{API_BASE_URL}{path}",
            headers={"xi-api-key": api_key},
            params=params,
            json=json,
            timeout=ClientTimeout(total=timeout),
        ) as response:
            status = response.status
            retry_after = response.headers.get("Retry-After")
            body = await response.read()
    except TimeoutError as err:
        raise ProviderUnavailableError(
            f"ElevenLabs did not answer within {timeout} seconds"
        ) from err
    except ClientError as err:
        raise ProviderUnavailableError(f"Could not reach ElevenLabs: {err}") from err
    if status < 400:
        return body
    detail = _error_detail(body) or f"HTTP {status}"
    if status in (401, 403):
        raise LoginFailed(detail)
    if status == 429:
        raise RateLimited(detail, backoff_time=parse_retry_after(retry_after))
    if status >= 500:
        raise ProviderUnavailableError(f"ElevenLabs is unavailable: {detail}")
    raise InvalidDataError(detail)


def _parse_json(body: bytes) -> Any:
    """Return the parsed response body."""
    try:
        return json_loads(body)
    except JSON_DECODE_EXCEPTIONS as err:
        raise InvalidDataError("ElevenLabs returned a malformed response") from err


def _error_detail(body: bytes) -> str:
    """Return the message of an error response, empty when it holds none."""
    try:
        detail = _parse_json(body).get("detail")
    except InvalidDataError, AttributeError:
        return ""
    # a rejected request body yields a list of validation errors instead of a single error
    if isinstance(detail, list) and detail:
        detail = detail[0]
    if isinstance(detail, dict):
        detail = detail.get("message") or detail.get("msg")
    return detail[:200] if isinstance(detail, str) else ""
