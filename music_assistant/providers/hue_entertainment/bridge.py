"""
Hue Entertainment bridge — in-process Sendspin visualizer client.

Each light target registers as an external Sendspin client whose
bridge roles run the server's visualizer feature extraction on the group's
audio and receive color palette updates directly — no WebSocket involved.
The analyzer queues features by playback timestamp, converts them to light
colors at render time, and streams them to the target's lights.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from typing import TYPE_CHECKING, cast

from aiosendspin.models.core import ClientHelloPayload
from aiosendspin.models.core import DeviceInfo as SendspinDeviceInfo
from aiosendspin.models.types import UndefinedField
from aiosendspin.models.visualizer import (
    ClientHelloVisualizerSupport,
    VisualizerSpectrum,
    VisualizerStatePayload,
)
from hue_entertainment import LightColorCommand
from music_assistant_models.enums import PlayerType

from music_assistant.controllers.streams.audio_analysis import TRACK_EXPORT_AA_PRIORITY
from music_assistant.helpers.colors import get_palette_for_url
from music_assistant.providers.sendspin.bridge_role import (
    COLOR_BRIDGE_ROLE_ID,
    VISUALIZER_BRIDGE_ROLE_ID,
    BridgeColorRole,
    BridgeVisualizerRole,
)
from music_assistant.providers.sendspin.player import SendspinPlayer
from music_assistant.providers.sendspin_lights.analyzer import AudioAnalyzer
from music_assistant.providers.sendspin_lights.song_map import build_song_map

from .constants import (
    PALETTE_CEILING,
    SPECTRUM_BINS,
    SPECTRUM_F_MAX,
    SPECTRUM_F_MIN,
    SPECTRUM_SCALE,
)
from .settings import (
    get_brightness,
    get_color_mode,
    get_hue_latency_ms,
    get_party_color_hop,
    get_party_full_white,
    get_party_light_range,
    get_party_show,
    get_party_vivid_colors,
)
from .targets import TargetUnavailableError

if TYPE_CHECKING:
    from aiosendspin.models.core import ServerStatePayload
    from aiosendspin.models.visualizer import BeatTiming
    from aiosendspin.server import (
        ExternalStreamStartRequest,
        SendspinClient,
        SendspinServer,
    )
    from aiosendspin.server.roles.visualizer.features import ExtractedFrame
    from music_assistant_models.player_queue import PlayerQueue
    from music_assistant_models.queue_item import QueueItem

    from music_assistant.models.audio_analysis import AudioAnalysisData
    from music_assistant.providers.sendspin.provider import SendspinProvider
    from music_assistant.providers.sendspin_lights.party_show import ShowSettings
    from music_assistant.providers.sendspin_lights.song_map import SongMap

    from .provider import HueEntertainmentProvider
    from .targets import LightTarget

LOGGER = logging.getLogger(__name__)

# Hue Entertainment streams comfortably accept ~30 Hz updates over DTLS.
_RENDER_RATE_HZ = 30
_RENDER_PERIOD_S = 1.0 / _RENDER_RATE_HZ
# Visualizer feature rate requested from the extraction pipeline. Bridge
# filters (channel rise/decay, bass baseline) are tuned for ~20 Hz spectrum
# input; the DTLS render loop runs faster and interpolates.
_VISUALIZER_RATE_HZ = 20

# Session start retries when the bridge is slow to complete the DTLS handshake.
_ENTERTAINMENT_START_ATTEMPTS = 6
_ENTERTAINMENT_START_BACKOFF_S = 1.5

# Render ticks between two looks at which song plays and which one is next.
_FOLLOW_TICKS = 15

_COLOR_FIELDS = (
    "background_dark",
    "background_light",
    "primary",
    "accent",
    "on_dark",
    "on_light",
)

# Furthest a scheduled beat may sit from the analyzed one to belong to the same song.
_BEAT_MATCH_US = 5_000


class HueEntertainmentBridge:
    """
    Manages the Hue Entertainment bridge for a single light target.

    Registers with the local Sendspin server as an external visualizer
    client, receives extracted visualization features keyed to playback
    time, converts them to light colors, and streams them to the target.
    """

    def __init__(
        self,
        provider: HueEntertainmentProvider,
        target: LightTarget,
        sendspin_server: SendspinServer,
    ) -> None:
        """Initialize the bridge."""
        self.provider = provider
        self.mass = provider.mass
        self.target = target
        self.sendspin_server = sendspin_server
        self.logger = LOGGER.getChild(f"bridge.{target.name}")

        self._analyzer: AudioAnalyzer | None = None
        self._sendspin_client: SendspinClient | None = None
        self._is_streaming = False
        self._stop_debounce_task: asyncio.Task[None] | None = None
        self._start_task: asyncio.Task[None] | None = None
        self._render_handle: asyncio.TimerHandle | None = None
        self._entertainment_starting: bool = False
        self._song_map_task: asyncio.Task[None] | None = None
        self._song: tuple[str, AudioAnalysisData, SongMap] | None = None
        self._follow_countdown = 0
        self._next_item_id: str | None = None
        self._next_palette_task: asyncio.Task[None] | None = None
        self._hue_latency_us: int = get_hue_latency_ms(self.provider.config) * 1000

    async def start(self) -> None:
        """Start the bridge — register as an in-process Sendspin visualizer client."""
        self._analyzer = AudioAnalyzer(
            channels=self.target.channels,
            color_mode=get_color_mode(self.provider.config),
            brightness=get_brightness(self.provider.config),
            light_range=get_party_light_range(self.provider.config),
            full_white=get_party_full_white(self.provider.config),
            vivid_colors=get_party_vivid_colors(self.provider.config),
            color_hop=get_party_color_hop(self.provider.config),
            show=get_party_show(self.provider.config),
            palette_ceiling=PALETTE_CEILING,
        )

        client_id = self.target.client_id

        # Register this client as a LIGHT player type with the Sendspin provider
        # so the resulting player shows up correctly in the UI
        sendspin_prov: SendspinProvider | None = self.mass.get_provider("sendspin")  # type: ignore[assignment]
        if sendspin_prov:
            sendspin_prov.register_bridge_player_type(client_id, PlayerType.LIGHT)

        # Beat + small bundle of periodic features. Each periodic frame
        # is ~20-30 bytes; one second's worth fits comfortably under
        # the buffer cap below.
        support = ClientHelloVisualizerSupport(buffer_capacity=2048)
        request = VisualizerStatePayload(
            rate_max=_VISUALIZER_RATE_HZ,
            # Peaks requested as a fallback for when beats aren't computed yet.
            types=["beat", "peak", "spectrum"],
            spectrum=VisualizerSpectrum(
                n_disp_bins=SPECTRUM_BINS,
                scale=SPECTRUM_SCALE,
                f_min=SPECTRUM_F_MIN,
                f_max=SPECTRUM_F_MAX,
            ),
        )
        hello = ClientHelloPayload(
            client_id=client_id,
            name=f"Hue: {self.target.name}",
            version=1,
            supported_roles=[VISUALIZER_BRIDGE_ROLE_ID, COLOR_BRIDGE_ROLE_ID],
            device_info=SendspinDeviceInfo(
                manufacturer="Signify",
                product_name=self.target.product_name,
            ),
            visualizer_support=support,
        )
        self._sendspin_client = self.sendspin_server.register_external_player(
            hello, on_stream_start=self._on_external_stream_start
        )

        if viz_roles := self._sendspin_client.roles_by_family("visualizer"):
            viz_role = cast("BridgeVisualizerRole", viz_roles[0])
            viz_role.set_callbacks(
                on_frame=self._on_visualizer_frame,
                on_beats=self._on_beats,
                on_beats_clear=self._on_beats_clear,
                on_stream_start=self._on_stream_start,
                on_stream_clear=self._on_stream_clear,
                on_stream_end=self._on_stream_end,
            )
            viz_role.setup_visualizer(request)
        if color_roles := self._sendspin_client.roles_by_family("color"):
            color_role = cast("BridgeColorRole", color_roles[0])
            color_role.set_callbacks(on_color=self._on_color)
        # Subscribes the roles to the group's visualizer/color group roles,
        # which beat schedules and palette updates flow through.
        self._sendspin_client.attach_preinitialized_roles()

        self.logger.info(
            "Hue bridge started for '%s' (%d channels)",
            self.target.name,
            len(self.target.channels),
        )
        self.logger.debug(
            "Hue bridge channels for '%s': %s",
            self.target.name,
            [
                f"id={c.channel_id} svc={c.service_id} name={c.name} pos={c.position}"
                for c in self.target.channels
            ],
        )

    async def stop(self) -> None:
        """Stop the bridge."""
        self._cancel_song_map()
        self._forget_next_song()
        self._cancel_render_loop()
        if self._stop_debounce_task and not self._stop_debounce_task.done():
            self._stop_debounce_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._stop_debounce_task
        self._stop_debounce_task = None

        if self._sendspin_client:
            await self.sendspin_server.remove_client(self._sendspin_client.client_id)
            self._sendspin_client = None

        # Cancel an in-flight start so it can't adopt a session after we stop.
        if self._start_task and not self._start_task.done():
            self._start_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._start_task
        self._start_task = None

        await self._stop_entertainment()
        self.logger.debug("Hue bridge stopped for '%s'", self.target.name)

    def update_settings(
        self,
        color_mode: str | None = None,
        brightness: int | None = None,
        hue_latency_ms: int | None = None,
        light_range: str | None = None,
        full_white: bool | None = None,
        vivid_colors: bool | None = None,
        color_hop: bool | None = None,
        show: ShowSettings | None = None,
    ) -> None:
        """Update analyzer/bridge settings without restarting the bridge."""
        if self._analyzer:
            self._analyzer.update_settings(
                color_mode=color_mode,
                brightness=brightness,
                light_range=light_range,
                full_white=full_white,
                vivid_colors=vivid_colors,
                color_hop=color_hop,
                show=show,
            )
        if hue_latency_ms is not None:
            self._hue_latency_us = hue_latency_ms * 1000

    async def _start_entertainment(self) -> None:
        """Open the target's stream, with retry."""
        # The target is only treated as streaming once its start succeeded; until
        # then it is closed in the finally so a failed - or cancelled - start never
        # leaks the stream or leaves the lights in entertainment mode.
        adopted = False
        try:
            for attempt in range(_ENTERTAINMENT_START_ATTEMPTS):
                try:
                    await self.target.start()
                    adopted = True
                    self._is_streaming = True
                    self._start_render_loop()
                    # a target that waits for busy lamps, or was taken over, logs that itself
                    if self.target.is_streaming:
                        self.logger.info(
                            "Entertainment streaming active for '%s'", self.target.name
                        )
                    return
                except TargetUnavailableError as err:
                    self.logger.error(
                        "Cannot start entertainment for '%s': %s", self.target.name, err
                    )
                    return
                except Exception as err:  # noqa: BLE001 - any other failure is retried
                    self.logger.warning(
                        "Entertainment start attempt %d failed for '%s': %s",
                        attempt + 1,
                        self.target.name,
                        err,
                    )
                    if attempt + 1 < _ENTERTAINMENT_START_ATTEMPTS:
                        await asyncio.sleep(_ENTERTAINMENT_START_BACKOFF_S)

            self.logger.error(
                "Failed to start entertainment for '%s' after %d attempts",
                self.target.name,
                _ENTERTAINMENT_START_ATTEMPTS,
            )
        finally:
            self._entertainment_starting = False
            if not adopted:
                await self.target.aclose()

    async def _stop_entertainment(self) -> None:
        """Stop the target's stream and restore its lights."""
        self._is_streaming = False
        self._entertainment_starting = False
        self._cancel_render_loop()
        if self._analyzer is not None:
            self._analyzer.clear_beats()
        await self.target.aclose()

    def _on_external_stream_start(self, request: ExternalStreamStartRequest) -> None:
        """Handle playback dialing this client."""
        self.logger.debug("Sendspin stream start request for '%s'", self.target.name)

    def _on_stream_start(self) -> None:
        """Handle stream start — start entertainment mode + DTLS proactively."""
        # Cancel any pending stop from a previous stream end (track transition)
        if self._stop_debounce_task and not self._stop_debounce_task.done():
            self._stop_debounce_task.cancel()
            self._stop_debounce_task = None
        if not self._is_streaming and not self._entertainment_starting:
            self._entertainment_starting = True
            self.logger.info("Stream starting for '%s', connecting...", self.target.name)
            self._start_task = self.mass.create_task(self._start_entertainment())

    def _on_stream_end(self) -> None:
        """Handle stream end — debounce to survive track transitions."""
        # Also act while a start is still in flight: the stream can end before
        # the target's start() completes, and that late start would otherwise leave
        # a stream that runs forever.
        starting = self._start_task is not None and not self._start_task.done()
        if self._is_streaming or starting:
            if self._stop_debounce_task and not self._stop_debounce_task.done():
                self._stop_debounce_task.cancel()
            self._stop_debounce_task = self.mass.create_task(self._debounced_stop())

    def _on_stream_clear(self) -> None:
        """Handle seek — queued analyzer state belongs to pre-seek audio, drop it."""
        if self._analyzer is not None:
            self._analyzer.clear_beats()

    async def _debounced_stop(self) -> None:
        """Wait briefly before stopping — a new stream may start (track change)."""
        await asyncio.sleep(2.0)
        # Cancel a still-running start first (its finally closes the not-yet-adopted
        # target); if the start already completed, tear the live stream down.
        if self._start_task is not None and not self._start_task.done():
            self._start_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._start_task
        if self._is_streaming:
            self.logger.info("Visualizer stream ended for '%s'", self.target.name)
            await self._stop_entertainment()

    def _on_visualizer_frame(self, frame: ExtractedFrame) -> None:
        """Queue spectrum and onset-peak features for the renderer."""
        # Frames arrive ahead of the playhead (in-process delivery follows the audio push);
        # the analyzer queues them by timestamp and drains at render time. Gated so the
        # queues only fill while the lights are up or coming up: a lost stream or a parked
        # Zigbee target skips the render that drains them.
        if self._analyzer is None or not (self.target.is_streaming or self._entertainment_starting):
            return
        if frame.spectrum is not None:
            self._analyzer.apply_spectrum(frame.spectrum.tolist(), frame.timestamp_us)
        if frame.peak is not None:
            self._analyzer.apply_peak(frame.peak, frame.timestamp_us)

    def _on_beats(self, beats: list[BeatTiming]) -> None:
        """Append a beat schedule segment."""
        # Not gated on streaming: the schedule lands once per track and may arrive while
        # DTLS is still connecting; the renderer prunes past beats and track changes
        # replace the schedule.
        if self._analyzer is not None:
            self._analyzer.push_beats(beats)
            self._cancel_song_map()
            self._song_map_task = self.mass.create_task(self._load_song_map(beats))

    def _on_beats_clear(self) -> None:
        """Drop the beat schedule (a track change re-pushes a fresh one)."""
        self._cancel_song_map()
        if self._analyzer is not None:
            self._analyzer.clear_beat_schedule()

    def _on_color(self, payload: ServerStatePayload) -> None:
        """Forward color palette updates from the Sendspin server to the analyzer."""
        if self._analyzer is None or payload.color is None:
            return
        update: dict[str, tuple[int, int, int] | None] = {}
        for name in _COLOR_FIELDS:
            value = getattr(payload.color, name)
            if isinstance(value, UndefinedField):
                continue
            update[name] = value
        if update:
            self._analyzer.apply_color_palette(update)

    def _cancel_song_map(self) -> None:
        """Stop looking up the map of a song whose beats are gone."""
        if self._song_map_task is not None and not self._song_map_task.done():
            self._song_map_task.cancel()
        self._song_map_task = None

    async def _load_song_map(self, beats: list[BeatTiming]) -> None:
        """Hand the renderer the map of the song these beats belong to."""
        queue = self._get_queue()
        if queue is None or self._analyzer is None:
            return
        # around a track change the queue can still name the song before or after this one
        for item in (queue.current_item, queue.next_item):
            if item is None or (song := await self._get_song(item)) is None:
                continue
            _, analysis, song_map = song
            anchor_us = _match_beats(analysis.beats or [], beats)
            if anchor_us is None:
                continue
            self._song = song
            self._analyzer.set_song_map(song_map, anchor_us)
            self.logger.info(
                "Song map for '%s': %s style (score %.1f), %d sections, %d drops",
                item.name,
                song_map.style,
                song_map.score,
                len(song_map.sections),
                len(song_map.drops),
            )
            return

    async def _get_song(self, item: QueueItem) -> tuple[str, AudioAnalysisData, SongMap] | None:
        """Return a queue item's analysis and song map, or None when it has not been analyzed."""
        if self._song is not None and self._song[0] == item.queue_item_id:
            return self._song
        if (details := item.streamdetails) is None:
            return None
        analysis = await self.mass.streams.audio_analysis.get_audio_analysis(
            details.item_id,
            details.provider,
            media_type=details.media_type,
            priority=TRACK_EXPORT_AA_PRIORITY,
        )
        if analysis is None or not analysis.beats:
            return None
        song_map = build_song_map(analysis, _genres(item))
        return None if song_map is None else (item.queue_item_id, analysis, song_map)

    def _follow_songs(self) -> None:
        """Tell the renderer which song plays, and when the next one takes over."""
        if self._analyzer is None:
            return
        queue = self._get_queue()
        if queue is not None and queue.current_item is not None:
            self._analyzer.set_song(
                queue.current_item.queue_item_id, self.sendspin_server.clock.now_us()
            )
        upcoming = self._get_upcoming_song()
        if upcoming is None:
            self._forget_next_song()
            return
        item, start_us = upcoming
        # a crossfade makes the item start past its beginning, by what was already heard
        overlap_s = item.streamdetails.seek_position if item.streamdetails else 0
        self._analyzer.plan_handoff(item.queue_item_id, start_us, int(overlap_s * 1_000_000))
        if item.queue_item_id != self._next_item_id:
            self._forget_next_palette()
            self._next_item_id = item.queue_item_id
            self._next_palette_task = self.mass.create_task(self._load_next_palette(item))

    def _get_queue(self) -> PlayerQueue | None:
        """Return the queue whose music the lights follow."""
        # the player that Music Assistant shows for the lights can have an id of its own
        player = self.mass.players.get_player_by_protocol(self.target.client_id)
        return None if player is None else self.mass.players.get_active_queue(player)

    def _get_upcoming_song(self) -> tuple[QueueItem, int] | None:
        """Return the queue item that follows the one playing, and when it takes over."""
        if self._sendspin_client is None:
            return None
        for client in self._sendspin_client.group.clients:
            player = self.mass.players.get_protocol(client.client_id)
            if not isinstance(player, SendspinPlayer):
                continue
            if (upcoming := player.playback_session.upcoming_item()) is None:
                continue
            _, media, start_us = upcoming
            if not media.source_id or not media.queue_item_id:
                return None
            item = self.mass.player_queues.get_item(media.source_id, media.queue_item_id)
            return None if item is None else (item, start_us)
        return None

    async def _load_next_palette(self, item: QueueItem) -> None:
        """Hand the renderer the cover colors of the next song."""
        if item.image is None or self._analyzer is None:
            return
        # the same url the players controller warms the palette cache with
        url = self.mass.metadata.get_image_url(item.image, size=512, prefer_stream_server=True)
        palette = await get_palette_for_url(self.mass, url)
        if palette is not None:
            self._analyzer.set_next_palette(
                item.queue_item_id, {name: getattr(palette, name) for name in _COLOR_FIELDS}
            )

    def _forget_next_song(self) -> None:
        """Drop the plan for the next song."""
        self._forget_next_palette()
        if self._analyzer is not None:
            self._analyzer.cancel_handoff()

    def _forget_next_palette(self) -> None:
        """Stop looking up the colors of a song that is no longer next."""
        self._next_item_id = None
        if self._next_palette_task is not None and not self._next_palette_task.done():
            self._next_palette_task.cancel()
        self._next_palette_task = None

    # -- Render loop --

    def _start_render_loop(self) -> None:
        """Begin the fixed-rate render+send loop."""
        if self._render_handle is not None:
            return
        self._render_handle = self.mass.loop.call_later(_RENDER_PERIOD_S, self._render_tick)

    def _cancel_render_loop(self) -> None:
        """Cancel the fixed-rate render+send loop."""
        if self._render_handle is not None:
            self._render_handle.cancel()
            self._render_handle = None

    def _render_tick(self) -> None:
        """One render+send iteration, then reschedule while streaming."""
        self._render_handle = None
        if not self._is_streaming:
            return
        try:
            # Skip this tick when not ready (stream down) but keep the loop
            # alive so it recovers once the connection is back.
            self._follow_countdown -= 1
            if self._follow_countdown < 0:
                self._follow_countdown = _FOLLOW_TICKS
                self._follow_songs()
            if self._analyzer is not None and self.target.is_streaming:
                # Render slightly ahead of the playhead to compensate for the light lag.
                server_now = self.sendspin_server.clock.now_us() + self._hue_latency_us
                colors = self._analyzer.render(server_now)
                if colors:
                    self.target.send(
                        [LightColorCommand(c.channel_id, c.red, c.green, c.blue) for c in colors]
                    )
        except Exception:
            # One bad tick must not kill the loop: log and reschedule below.
            self.logger.exception("Hue render tick failed for '%s'", self.target.name)
        finally:
            if self._is_streaming:
                self._render_handle = self.mass.loop.call_later(_RENDER_PERIOD_S, self._render_tick)


class HueEntertainmentBridgeManager:
    """Manages Hue Entertainment bridges for all light targets."""

    def __init__(self, provider: HueEntertainmentProvider) -> None:
        """Initialize the bridge manager."""
        self.provider = provider
        self.mass = provider.mass
        self.logger = LOGGER.getChild("bridge_manager")
        self._bridges: dict[str, HueEntertainmentBridge] = {}

    @property
    def sendspin_server(self) -> SendspinServer | None:
        """Get the Sendspin server if available."""
        provider = cast("SendspinProvider | None", self.mass.get_provider("sendspin"))
        if provider is not None:
            return provider.server_api
        return None

    async def setup_bridges(self, targets: list[LightTarget]) -> None:
        """Set up bridges for all light targets."""
        sendspin_server = self.sendspin_server
        if sendspin_server is None:
            self.logger.warning("Sendspin provider not available, cannot set up Hue bridges")
            return

        # Remove bridges for targets that no longer exist
        current_ids = {target.client_id for target in targets}
        for client_id in list(self._bridges.keys()):
            if client_id not in current_ids:
                bridge = self._bridges.pop(client_id)
                with suppress(Exception):
                    await bridge.stop()

        for target in targets:
            if target.client_id in self._bridges:
                continue
            if not target.channels:
                continue

            bridge = HueEntertainmentBridge(self.provider, target, sendspin_server)
            try:
                await bridge.start()
            except Exception:  # noqa: BLE001 - one failing bridge must not stop the others
                self.logger.warning("Failed to start bridge for '%s'", target.name)
                with suppress(Exception):
                    await bridge.stop()
                continue

            self._bridges[target.client_id] = bridge
            self.logger.info("Bridge created for '%s'", target.name)

    def update_settings(
        self,
        color_mode: str | None = None,
        brightness: int | None = None,
        hue_latency_ms: int | None = None,
        light_range: str | None = None,
        full_white: bool | None = None,
        vivid_colors: bool | None = None,
        color_hop: bool | None = None,
        show: ShowSettings | None = None,
    ) -> None:
        """Update settings on all bridges."""
        for bridge in self._bridges.values():
            bridge.update_settings(
                color_mode=color_mode,
                brightness=brightness,
                hue_latency_ms=hue_latency_ms,
                light_range=light_range,
                full_white=full_white,
                vivid_colors=vivid_colors,
                color_hop=color_hop,
                show=show,
            )

    async def stop_all(self) -> None:
        """Stop all bridges."""
        for bridge in list(self._bridges.values()):
            with suppress(Exception):
                await bridge.stop()
        self._bridges.clear()


def _match_beats(analyzed: list[float], scheduled: list[BeatTiming]) -> int | None:
    """
    Return the playback time of a song's position zero, or None when the beats are of another song.

    :param analyzed: All beats of the song, in seconds.
    :param scheduled: The beats of the playing song that are still ahead.
    """
    tail = analyzed[-len(scheduled) :]
    if not scheduled or len(tail) != len(scheduled):
        return None
    anchor_us = scheduled[-1].timestamp_us - int(tail[-1] * 1_000_000)
    if any(
        abs(anchor_us + beat * 1_000_000 - timing.timestamp_us) > _BEAT_MATCH_US
        for beat, timing in zip(tail, scheduled, strict=True)
    ):
        return None
    return anchor_us


def _genres(item: QueueItem) -> set[str]:
    """Return the genres of a queue item's track, its album and its artists."""
    media = item.media_item
    sources = [media, getattr(media, "album", None), *(getattr(media, "artists", None) or [])]
    genres: set[str] = set()
    for source in sources:
        metadata = getattr(source, "metadata", None)
        genres.update(getattr(metadata, "genres", None) or ())
    return genres
