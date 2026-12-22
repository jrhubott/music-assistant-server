# Hue Lights Sync Plugin

Syncs Philips Hue lights to music using the Entertainment API. Each entertainment area on a paired Hue bridge reacts to music in real time when joined to a playing group. Without a Hue bridge, Hue lamps on Home Assistant's ZHA (running on Ziggurat) can be synced too (experimental).

## Architecture

```
Sendspin Server (PushStream → group visualizer/color roles → FFT/spectrum + beats + palette)
       │
       ▼ (in-process bridge roles subscribe to the group's visualizer/color roles)
Bridge visualizer + color roles (features keyed to playback timestamp)
       │
       ▼ (frame / beats / color callbacks)
AudioAnalyzer (queues by timestamp; bass beat detection, color cycling, energy pulse)   ← sendspin_lights (shared)
       │
       ▼ (30 Hz render loop drains at server-clock + Hue-latency lead → LightColor frames → LightColorCommand)
LightTarget (targets.py)   ← this provider
       │
       ├─ HueAreaTarget → EntertainmentSession → HueDtlsStreamer (DTLS 1.2 PSK + HueStream v2)   ← hue-entertainment lib
       │        ▼ (encrypted UDP port 2100)
       │  Hue Bridge → Entertainment Area Lights
       │
       └─ ZigbeeTarget → ZigbeeEntertainmentSession (websocket, Zigbee frames via a proxy lamp)   ← hue-entertainment lib
                ▼
          Ziggurat (ZHA's Zigbee stack) → Hue lamps
```

The bridge registers with the local Sendspin server as an **in-process external visualizer client** (`register_external_player`) — no WebSocket is involved. Its bridge visualizer and color roles subscribe directly to the playing group's visualizer/color roles and receive extracted features (spectrum, onset peaks, beat schedule, colour palette) through callbacks. Because in-process delivery follows the audio push, features arrive **ahead of the playhead** (audio is buffered seconds in advance); the analyzer queues them by playback timestamp and drains them at render time. A fixed-rate 30 Hz render loop samples the analyzer at the current server clock plus a configurable Hue-latency lead and sends one frame per tick to the light target.

On the Hue bridge backend, entertainment areas are discovered at plugin (re)load from the Hue bridge REST API. Each area gets its own in-process Sendspin client and `EntertainmentSession`. A ZHA instance has one in-process Sendspin client for its chosen lamps.

## Light targets

The bridge (`bridge.py`) streams to a `LightTarget` and does not know which backend it talks to. The target owns the session: `start()` opens the stream (raising `TargetUnavailableError` when a retry will not help), `send()` queues a frame and `aclose()` restores the lights. The backend is chosen once in the setup flow and stored as `backend` in the setup data; an instance without it uses the Hue bridge.

- `HueAreaTarget`: one per entertainment area of the paired bridge. Its client id derives from the area id.
- `ZigbeeTarget`: one per plugin instance, for the Hue lamps chosen in the setup flow (stored as `"<ieee>/<zones>"`). Its client id derives from the instance id, so choosing other lamps keeps the player. The channels sit on an evenly spaced row on the x axis, the zones of a gradient lamp next to each other. Ziggurat's URL and the lamps' network addresses come from ZHA on every start, through the Home Assistant plugin's connection (`zigbee.py`).

Music Assistant runs one Zigbee stream at a time: a start takes it over from the target that has it, which restores its lamps and stays parked until its playback stops. A lost Zigbee stream is restarted in place while music plays; the Hue bridge path does not do this.

### ZHA requirements

- The Home Assistant plugin, connected.
- ZHA running on Ziggurat. ZHA names Ziggurat by its add-on host name, which only resolves for add-ons; elsewhere Music Assistant connects to the same port (9999) on Home Assistant's host, so that port must be reachable.
- Hue lamps that support Zigbee entertainment (the Hue colour lamps), within radio range of each other: one of them relays the frames to the others.
- One streamer per lamp: while another app streams to one of the lamps, the player waits and starts once they are free.

## Effect Modes

| Mode | Description |
|------|-------------|
| **Smooth** (default) | Spectrum-driven brightness with a slowly drifting palette. |
| **Ambient** | Colour cycling only, no brightness modulation — relaxing, smooth transitions. |
| **Flashing** | Brightness pulse on every beat, stronger on downbeats. |
| **Energetic** | Large brightness swings on hits plus fast palette rotation. |
| **Party** | Ignores the album colours: vivid random colours, a different one per light, changing every few beats. |
| **Party Auto** | Follows the song: calm intros, rising builds, a dip, then a big hit on the drop. |
| **Chase** | Colour runs across the room on the beat and bounces back. |
| **Shockwave** | Each beat bursts from the center of the room outward. |
| **Color Slam** | One bold colour per bar, with a hard change on the downbeat. |
| **Two-Tone Clash** | Alternating lights swap two contrasting album colours. |
| **Rhythm Section** | Separate lights follow the kick, the snare and the hi-hats. |
| **Confetti** | Random lights sparkle on hi-hats over a darker base colour. |
| **Warm-Up** | Slow, soft colour movement for arrivals and dinner, with no flashing. |

The modes from Party Auto on live in `sendspin_lights/party_modes.py`, next to the shared analyzer; only Hue offers them. They limit each light to three flashes per second (unless `party_no_flash_limit` is on) and keep a dim floor so the room never goes fully dark. Party Auto reads the audio features queued ahead of the playhead to see a drop coming, cancels a drop whose jump in energy does not last, and ignores the jump at the start of a new track.

Party Auto ties brightness to the song's energy: dark breakdowns with one slow accent, grooves that alternate bright and dark phrases, bright peaks with a short blinder every 16 bars, and a drop that holds the room in a contrasting color before easing into Shockwave. The `party_light_range` setting shifts these levels. With `party_vivid_colors` on, every Party Auto look draws from the Party mode's twelve vivid colors instead of the album colors. A cover with a single hue gives that hue and its two neighbors, and a cover without any color falls back to the vivid colors. With `party_color_hop` on, Party Auto also rotates through a color hop look in grooves and peaks, like the Party mode but within Party Auto's section levels, blinders and flash limit.

### The Party Auto show

`sendspin_lights/party_show.py` turns the settings into the effects that run, `sendspin_lights/song_map.py` maps the song, and the engine in `party_modes.py` lays the white hits over its looks.

- **Song map**: built from the stored Smart Fades analysis (beats, bars, loudness and bass over the whole song, vocals). It gives the sections, the drops with their builds and relative size, and a style: Chill, Groove, Club or Rave. The bridge looks it up when a beat schedule arrives and places it by matching the beats. A song without an analysis runs as Groove, with the drops found in the queued audio.
- **Style and intensity** pick the effects; a Chill song stays soft at every intensity. Each `party_effect_*` setting forces one effect on or off.
- **White hits** sit on the beat grid. The flash limiter keeps room for the hits of the next second, so it dims colors before white.
- **Colors**: a song keeps the same one or two colors from start to end, also through a seek. The bridge follows the queue item that plays to know when to change them.
- **Handoff**: the Sendspin playback session tells when the next song takes over and how long the crossfade is. During it the next song's colors sweep across the room. The song then opens with a blackout and a hit on its first loud bar, unless a drop follows within eight bars or the style is chill.
- **Awesome** (`party_awesome`) pushes the style of each song to its limit. It overrides the other light settings, including the mode and brightness, but not the style, the vivid colors, the latency and the flash limit. A song without an analysis runs as Club. Chill stays without strobes and blackouts and swells to white once, on its biggest drop. Groove gets the backbeat, double tap, white ring and white build, strobes on big drops and one beat of blackout. Club gets every effect, strobes on every drop and two beats of blackout. Rave adds strobes at the end of peak phrases, also over vocals, and no longer spares small sections and drops.
- **Remove the flash limit** (`party_no_flash_limit`) is a separate switch because fast flashing can cause seizures. No other setting turns it on.

## Hue streaming layer

The Hue bridge REST API (pairing, area discovery, entertainment start/stop) and the
pure-Python DTLS 1.2 PSK + HueStream v2 streaming live in the standalone
[`hue-entertainment`](https://github.com/music-assistant/hue-entertainment) library
(published on PyPI, pinned in `manifest.json`). This provider drives it through the
library's `EntertainmentSession` facade, which opens the stream on demand, runs the
blocking DTLS handshake in an executor, and enforces the bridge's single-active-stream
constraint.

Only the Sendspin-specific glue lives here: the visualizer client wiring (`bridge.py`) and
the light targets (`targets.py`, `zigbee.py`). The audio-to-color analyzer is shared with the
other Sendspin light plugins in `sendspin_lights/analyzer.py`; this provider only caps its
palette (`PALETTE_CEILING`) to stay inside the Hue gamut.

## File Structure

```
hue_entertainment/
├── __init__.py                Provider entry point
├── setup_flow.py              Backend choice, bridge pairing, ZHA lamp choice
├── provider.py                mDNS discovery, lifecycle management
├── bridge.py                  Sendspin visualizer client → analyzer → LightTarget
├── targets.py                 Hue bridge area and ZHA lamp targets
├── zigbee.py                  ZHA lookups through the Home Assistant plugin
├── constants.py               MA config keys + Sendspin spectrum request config
└── manifest.json              Plugin manifest (requires hue-entertainment)
```

The Hue REST API, DTLS streamer, `EntertainmentSession`, `ZigbeeEntertainmentSession` and
data models (`EntertainmentArea`, `LightChannel`, `LightColorCommand`, `ZigbeeLight`) are
imported from the `hue-entertainment` library.

## Configuration

The setup flow asks for the backend (`backend`: `hue_bridge` or `zha`), then pairs the Hue bridge (`bridge_host`, auto-discovered via mDNS, plus the credentials it returns) or takes the ZHA lamps (`zigbee_lights`) and an optional player name (`zigbee_name`). These are stored as setup data. The settings:

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `brightness` | Integer | 100 | Overall light brightness (0-100) |
| `color_mode` | String | smooth | Visualization mode (smooth / ambient / flashing / energetic / party / party_auto / chase / shockwave / color_slam / two_tone / rhythm_section / confetti / warm_up) |
| `party_light_range` | String | balanced | How bright Party Auto runs (moody / balanced / bright) |
| `party_full_white` | Boolean | false | Run Party Auto's white flashes and blinders at 100% instead of 85% |
| `party_vivid_colors` | Boolean | false | Party Auto uses the Party mode's vivid colors in a random order, new for every track, instead of the album colors |
| `party_color_hop` | Boolean | false | Party Auto adds a color hop look to its grooves and peaks: a color per light, fading to the next every 8 beats, with a beat pulse |
| `party_awesome` | Boolean | false | Push the style of each song to its limit, overriding the other light settings except the style, the vivid colors, the latency and the flash limit |
| `party_style` | String | auto | Party Auto style (auto / chill / groove / club / rave) |
| `party_intensity` | String | hard | How hard Party Auto hits (classic / normal / hard / brutal) |
| `party_white_amount` | String | high | How often it hits with white (low / medium / high / max) |
| `party_strobes` | String | drops | When it strobes (off / drops / peaks) |
| `party_blackouts` | String | short | Darkness before a drop (off / short / long) |
| `party_effect_*` | String | auto | One effect: backbeat, double_tap, kick_hits, white_ring, white_build, hard_cut, white_swap or dark_gaps (auto / always / never) |
| `party_colors` | String | auto | Colors per song (auto / one / two / all); auto is two, or all at the classic intensity |
| `party_handoff` | Boolean | true | Sweep to the next song's colors during a crossfade, then hit on its first loud bar |
| `party_no_flash_limit` | Boolean | false | Remove the limit of three flashes per second per light |
| `hue_latency_ms` | Integer | 20 | Lead time lights render ahead of the playhead (0-3000) |

## Quick Setup

1. In Music Assistant, go to Settings → Plugins → Add a plugin → Hue Lights Sync
2. Choose the backend: Hue Bridge, or ZHA via Ziggurat (greyed out unless the Home Assistant plugin is connected and ZHA runs on Ziggurat)
3. Hue Bridge: create an Entertainment Area in the Philips Hue app first. Enter the bridge IP (filled in when mDNS found it), press the link button on the bridge and continue within 30 seconds. Each entertainment area appears as a Light player
4. ZHA: tick the Hue lamps (only lamps that support Zigbee entertainment are listed) and optionally a name. The lamps appear together as one Light player
5. Join a Hue light player to any playing group — the lights start reacting to music

## Status

Working and tested on Hue Bridge V2, Hue Bridge Pro and Hue lamps in ZHA via Ziggurat. The current implementation provides a solid foundation with four effect modes and bass-driven beat detection. There is room for future improvements:

- More precise beat detection using the MA audio analyzer controller
- Genre/mood-aware effects using track metadata
- Additional effect modes (strobe, rainbow, color wash)
- Per-light position-aware effects using entertainment area spatial data
- Cover art color extraction for mood-matched lighting

## Known Limitations

- Beat detection uses bass energy spikes from the visualizer spectrum data — works well for beat-heavy music, less precise for acoustic/vocal tracks.
- Entertainment areas are discovered at plugin (re)load — adding a new area in the Hue app requires reloading the plugin.
- The Hue bridge only allows one entertainment area active at a time.
