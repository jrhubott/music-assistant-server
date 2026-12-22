"""Setup flow for the ElevenLabs Text-to-speech provider."""

from __future__ import annotations

from typing import TYPE_CHECKING

from music_assistant_models.config_entries import ConfigEntry
from music_assistant_models.enums import ConfigEntryType
from music_assistant_models.errors import (
    LoginFailed,
    MusicAssistantError,
    ProviderUnavailableError,
)

from music_assistant.models.setup_flow import SetupFlowError

from .constants import CONF_API_KEY, CONF_MODEL, DEFAULT_MODEL
from .helpers import build_speech_payload, list_voices, request_speech

if TYPE_CHECKING:
    from music_assistant.models.setup_flow import SetupSession

# short throwaway phrase, only rendered to verify the key may render speech
VALIDATION_MESSAGE = "Hello"


async def run_setup(session: SetupSession) -> None:
    """
    Run the ElevenLabs Text-to-speech setup flow.

    Collects the API key and verifies it by rendering a short phrase.

    :param session: The setup session driving the flow.
    """
    api_key = str(session.context.setup_data.get(CONF_API_KEY) or "")
    model = str(session.context.values.get(CONF_MODEL) or DEFAULT_MODEL)
    errors: dict[str, str | SetupFlowError] | None = None
    while True:
        values = await session.form(
            [
                ConfigEntry(
                    key=CONF_API_KEY,
                    type=ConfigEntryType.SECURE_STRING,
                    # the stored key is never sent to the client, so an empty field on a
                    # reconfigure means "keep the current one"
                    required=not api_key,
                )
            ],
            step_id="user",
            errors=errors,
            last_step=True,
        )
        api_key = str(values.get(CONF_API_KEY) or "").strip() or api_key
        try:
            await _validate_api_key(session, api_key, model)
            await session.finish({CONF_API_KEY: api_key})
            return
        except SetupFlowError as err:
            errors = {"base": err}


async def _validate_api_key(session: SetupSession, api_key: str, model: str) -> None:
    """
    Verify that the API key can list voices and render speech.

    :param session: The setup session driving the flow.
    :param api_key: The API key to verify.
    :param model: The model to render the test phrase with.
    """
    http_session = session.mass.http_session
    try:
        voices = await list_voices(http_session, api_key)
        if not voices:
            raise SetupFlowError("No voices found", "no_voices")
        # prefer a stock voice: a plan may not allow every other voice over the API
        voice = next((voice for voice in voices if voice.category == "premade"), voices[0])
        await request_speech(
            http_session, api_key, voice.id, build_speech_payload(VALIDATION_MESSAGE, model)
        )
    except LoginFailed as err:
        raise SetupFlowError(f"API key refused: {err}", "invalid_auth", [str(err)]) from err
    except ProviderUnavailableError as err:
        raise SetupFlowError(str(err), "cannot_connect") from err
    except MusicAssistantError as err:
        raise SetupFlowError(f"Test render failed: {err}", "render_failed", [str(err)]) from err
