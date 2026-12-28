"""Level measurements for the radio segue style of the standard crossfade."""

from __future__ import annotations

from typing import TYPE_CHECKING

from music_assistant_models.enums import ContentType

if TYPE_CHECKING:
    import numpy as np
    from music_assistant_models.media_items import AudioFormat

# length of one level measurement window of the outgoing tail
SEGUE_WINDOW_SECONDS = 0.1
# a window this quiet counts as faded out, whatever the track's own level
SEGUE_QUIET_FLOOR_DB = -45.0
# windows below this are left out of the outgoing track's reference level
_REFERENCE_FLOOR_DB = -60.0
# the reference level is this percentile of the tail's windows, so one peak does not set it
_REFERENCE_PERCENTILE = 90
# the incoming track's audio starts at its first sample above this level
LEAD_IN_THRESHOLD_DB = -40.0
# at most this much leading silence of the incoming track is overlapped
MAX_LEAD_IN_SECONDS = 3.0

_FULL_SCALE = {
    ContentType.PCM_S16LE: 2**15,
    ContentType.PCM_S24LE: 2**23,
    ContentType.PCM_S32LE: 2**31,
}


def supports_level_measurement(pcm_format: AudioFormat) -> bool:
    """
    Return whether the levels of audio in this format can be measured.

    :param pcm_format: The format of the audio.
    """
    return pcm_format.content_type == ContentType.PCM_F32LE or (
        pcm_format.content_type in _FULL_SCALE
    )


def quiet_ending_seconds(tail: bytes, pcm_format: AudioFormat, threshold_db: float) -> float:
    """
    Return how long the outgoing track has been quiet at the end of its tail, in seconds.

    Quiet is a level at least ``threshold_db`` below the tail's own reference level, or
    below an absolute floor. A tail that ends loud (a cold ending) returns 0.

    :param tail: PCM audio of the outgoing track's tail, trailing silence already removed.
    :param pcm_format: The format of the tail.
    :param threshold_db: How far below its reference level the track counts as quiet,
        a negative number of dB.
    """
    # numpy is imported here to keep it off the server startup path
    import numpy as np  # noqa: PLC0415

    levels = _window_levels_db(tail, pcm_format, SEGUE_WINDOW_SECONDS)
    if levels.size == 0:
        return 0.0
    audible = levels[levels > _REFERENCE_FLOOR_DB]
    if audible.size == 0:
        return levels.size * SEGUE_WINDOW_SECONDS
    reference = float(np.percentile(audible, _REFERENCE_PERCENTILE))
    threshold = max(reference + threshold_db, SEGUE_QUIET_FLOOR_DB)
    loud = np.flatnonzero(levels >= threshold)
    if loud.size == 0:
        return levels.size * SEGUE_WINDOW_SECONDS
    # the last window may be partial: measure the run back from the tail's end
    tail_seconds = len(tail) / pcm_format.pcm_sample_size
    return max(0.0, tail_seconds - (int(loud[-1]) + 1) * SEGUE_WINDOW_SECONDS)


def lead_in_seconds(head: bytes, pcm_format: AudioFormat) -> float:
    """
    Return how long the incoming track is silent before its audio starts, in seconds.

    The result is capped at ``MAX_LEAD_IN_SECONDS``; a head that is silent throughout
    returns the cap or its own length, whichever is shorter.

    :param head: PCM audio of the start of the incoming track.
    :param pcm_format: The format of the head.
    """
    # numpy is imported here to keep it off the server startup path
    import numpy as np  # noqa: PLC0415

    samples = _to_mono(head, pcm_format)
    if samples.size == 0:
        return 0.0
    limit = int(MAX_LEAD_IN_SECONDS * pcm_format.sample_rate)
    samples = samples[:limit]
    above = np.flatnonzero(np.abs(samples) >= 10 ** (LEAD_IN_THRESHOLD_DB / 20))
    first = int(above[0]) if above.size else samples.size
    return first / pcm_format.sample_rate


def _window_levels_db(audio: bytes, pcm_format: AudioFormat, window_seconds: float) -> np.ndarray:
    """Return the RMS level in dBFS of each window of the audio."""
    # numpy is imported here to keep it off the server startup path
    import numpy as np  # noqa: PLC0415

    samples = _to_mono(audio, pcm_format)
    window = max(1, int(window_seconds * pcm_format.sample_rate))
    count = -(-samples.size // window)
    if count == 0:
        return np.empty(0, dtype=np.float32)
    padded = np.zeros(count * window, dtype=np.float32)
    padded[: samples.size] = samples
    squares = np.square(padded).reshape(count, window)
    # a partial last window is measured over its own samples only
    lengths = np.full(count, window, dtype=np.float32)
    lengths[-1] = samples.size - (count - 1) * window
    rms = np.sqrt(squares.sum(axis=1) / lengths)
    levels: np.ndarray = 20 * np.log10(np.maximum(rms, 1e-10))
    return levels


def _to_mono(audio: bytes, pcm_format: AudioFormat) -> np.ndarray:
    """Return the audio as mono float32 samples in the range -1..1."""
    # numpy is imported here to keep it off the server startup path
    import numpy as np  # noqa: PLC0415

    content_type = pcm_format.content_type
    channels = max(1, pcm_format.channels)
    if content_type == ContentType.PCM_F32LE:
        width = 4
        values = np.frombuffer(audio[: len(audio) - len(audio) % width], dtype="<f4")
    elif content_type == ContentType.PCM_S24LE:
        usable = len(audio) - len(audio) % 3
        packed = np.frombuffer(audio[:usable], dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        ints = packed[:, 0] | (packed[:, 1] << 8) | (packed[:, 2] << 16)
        ints = np.where(ints & 0x800000, ints - 0x1000000, ints)
        values = ints.astype(np.float32) / np.float32(_FULL_SCALE[content_type])
    elif content_type in _FULL_SCALE:
        width = 2 if content_type == ContentType.PCM_S16LE else 4
        dtype = "<i2" if width == 2 else "<i4"
        ints = np.frombuffer(audio[: len(audio) - len(audio) % width], dtype=dtype)
        values = ints.astype(np.float32) / np.float32(_FULL_SCALE[content_type])
    else:
        return np.empty(0, dtype=np.float32)
    frames = values.size // channels
    if frames == 0:
        return np.empty(0, dtype=np.float32)
    mono: np.ndarray = (
        values[: frames * channels].reshape(frames, channels).mean(axis=1, dtype=np.float32)
    )
    return mono
