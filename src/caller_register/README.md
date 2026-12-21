# Caller Register

HTTP service (`:8083`) that stores call attempts, message payloads, multi-leg ARI channel history (`asterisk_channels` JSONB), `call_flow` / `lang` / `dialplan_lang` metadata, escalation lineage (`escalated`, `escalated_to`), and call status (`acknowledged`, `heard`). It owns PostgreSQL Piccolo schema initialization and migrations (including `2026-12-13T14:00:00` and `2026-12-21T10:30:00` plus idempotent `repair_existing_schema()`).

## Responsibilities
- Register new calls and link them to voice messages (`calls` table), appending every originated ARI channel ID into `calls.asterisk_channels` (indexed via GIN index `idx_calls_asterisk_channels`).
- Track retries, `heard_at`, `acknowledge_at`, `dialplan_lang`, and `call_flow` (`"basic"` / `"advanced"`), matching callbacks across either `asterisk_chan` or `asterisk_channels`.
- Handle live DTMF `6` escalation via `/escalate`, resolving the next distinct on-call responder from `caller_address_book`, marking the current call `cycle_done=true` / `escalated=true` / `escalated_to`, and dispatching a fresh cycle via `asterisk_caller` (preserving `call_flow`, `lang`, and `dialplan_lang`).
- Store scheduled call metadata (`scheduled_calls` table with `call_flow`, `lang`, & `dialplan_lang`).
- Initialize and migrate all 7 Piccolo ORM tables.

## HTTP API
Routes are configured in `settings.toml` under `[call_register]`:
- `POST /<call_register_app_route_register_call>` (`register_call`)
- `POST /<call_register_app_route_voice_message>` (`voice_message`)
- `POST /<call_register_scheduled_call_app_route>` (`scheduled_call`)
- `GET /<call_register_app_route_acknowledge>` (`acknowledge`)
- `GET /<call_register_app_route_heard>` (`heard`)
- `GET` / `POST /<call_register_app_route_escalate>` (`escalate?asterisk_chan=...&format=text` → returns `ESCALATED` or `NO_BACKUP`, or JSON when `format` is omitted)
- `GET /health`, `GET /ready`, `GET /metrics`, `GET /docs/swagger.json`

## Configuration
- Uses `py_phone_caller_utils.config` to load `settings.toml`.
- Point it with `CALLER_CONFIG_DIR=src/config` or `CALLER_CONFIG=/path/to/settings.toml`.

## Run locally
```bash
export CALLER_CONFIG_DIR=src/config
uv run python -m caller_register.caller_register
# or via entrypoint: ppc-caller-register
```

## Docker
Build from the **repository root** (`.` context is required for workspace lockfiles):
```bash
docker build -t caller-register -f src/caller_register/Dockerfile .
```

## Cross-References
- [Services & Endpoints Reference](../../docs/services-and-endpoints.md)
- [Architecture & Call Flows Guide](../../docs/architecture-and-call-flows.md)
