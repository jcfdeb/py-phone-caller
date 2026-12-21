# Asterisk Caller

HTTP service (`:8081`) that places outbound calls through Asterisk ARI, queues calls for background processing, and plays synthesized TTS audio on active channels.

## Responsibilities
- Place calls immediately or enqueue them for a Celery worker cycle (`telephony.p0` / `telephony.p2`).
- Register call attempts and `call_flow` / `lang` / `dialplan_lang` metadata with `caller_register`.
- Support dual-mode call flows (`"basic"` vs `"advanced"`) and 12 localized dialplan prompt languages, passing `PPC_CALL_FLOW`, `PPC_MAX_REPEATS`, and `PPC_DIALPLAN_LANG` channel variables into Asterisk Stasis.
- Expose live Asterisk ARI channel liveness (`GET /active_channels` and `?channel_id=<id>`) so `asterisk_recaller` never places overlapping retry calls while a leg is still active.
- Fetch and play generated audio from `generate_audio` with strict URI encoding and path-traversal validation on `asterisk_chan` and `audio_file`.
- Resolve on-call contacts (`phone=oncall`) via `caller_address_book`.
- Guard ARI requests with an integrated circuit breaker (`py_phone_caller_utils.circuit_breaker`).

## HTTP API
Routes are configured in `settings.toml` under `[asterisk_call]`:
- `POST /<asterisk_call_app_route_place_call>` (`place_call`, accepts `phone`, `message`, optional `lang`, `dialplan_lang`, and `call_flow`: `"basic"` or `"advanced"`)
- `POST /<asterisk_call_app_route_call_to_queue>` (`call_to_queue`, accepts `phone`, `message`, optional `lang`, `dialplan_lang`, and `call_flow`)
- `POST /<asterisk_call_app_route_play>` (`play`, validates `asterisk_chan` & `audio_file` and returns HTTP `400` on invalid tokens)
- `GET /<asterisk_call_app_route_active_channels>` (`active_channels`, optional `?channel_id=<id>` single-leg check)
- `GET /health`, `GET /ready`, `GET /metrics`, `GET /docs/swagger.json`

## Configuration
- Uses `py_phone_caller_utils.config` to load `settings.toml`.
- Key `[asterisk_call]` settings include `call_flow_mode` (`"basic"` or `"advanced"`), `call_flow_max_repeats` (`3`), `dialplan_language` (`"en"`, or any of the 12 supported codes including `"pt_PT"` / `"pt_BR"`), `asterisk_chan_type` (`"PJSIP"` or `"PJSIP/<trunk>"`), and `asterisk_caller_id`.
- Point it with `CALLER_CONFIG_DIR=src/config` or `CALLER_CONFIG=/path/to/settings.toml`.

## Run locally
```bash
export CALLER_CONFIG_DIR=src/config
uv run python -m asterisk_caller.asterisk_caller
# or via entrypoint: ppc-asterisk-caller
```

## Docker
Build from the **repository root** (`.` context is required for workspace lockfiles):
```bash
docker build -t asterisk-caller -f src/asterisk_caller/Dockerfile .
```

## Cross-References
- [Services & Endpoints Reference](../../docs/services-and-endpoints.md)
- [Architecture & Call Flows Guide](../../docs/architecture-and-call-flows.md)
