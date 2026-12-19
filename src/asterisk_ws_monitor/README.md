# Asterisk WS Monitor

WebSocket listener for Asterisk ARI events (`Stasis(py-phone-caller)`). It reacts to `StasisStart` and call lifecycle events, ensures TTS audio is synthesized, triggers playback before releasing the channel back to the dialplan interactive DTMF menu, and logs ARI events.

## Responsibilities
- Connect to the Asterisk ARI WebSocket and consume events (`asterisk_ws_events` table).
- Fetch message and language metadata from `caller_register` (`unique_id`).
- Ask `generate_audio` to synthesize and verify `.wav` audio when needed.
- Trigger `asterisk_caller` playback; once playback finishes, Asterisk `extensions.conf` handles `${CURL(...)}` callbacks for `/heard`, DTMF `4` (`/ack`), DTMF `5` (repeat), and DTMF `6` (`/escalate`).

## Configuration
- Uses `py_phone_caller_utils.config` to load `settings.toml`.
- WebSocket settings live under `[asterisk_ws_monitor]` and `[commons]`.
- Point it with `CALLER_CONFIG_DIR=src/config` or `CALLER_CONFIG=/path/to/settings.toml`.

## Run locally
```bash
export CALLER_CONFIG_DIR=src/config
uv run python -m asterisk_ws_monitor.asterisk_ws_monitor
# or via entrypoint: ppc-asterisk-ws-monitor
```

## Docker
Build from the **repository root** (`.` context is required for workspace lockfiles):
```bash
docker build -t asterisk-ws-monitor -f src/asterisk_ws_monitor/Dockerfile .
```

## Cross-References
- [Architecture & Call Flows Guide](../../docs/architecture-and-call-flows.md)
- [Asterisk PBX Configuration & Examples](../../docs/asterisk-pbx-configuration-guide.md)
