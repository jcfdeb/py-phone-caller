# Caller Scheduler

HTTP service (`:8086`) that schedules future calls using Celery tasks backed by Redis/Valkey.

## Responsibilities
- Accept schedule requests with a target datetime, `call_flow` (`"basic"` / `"advanced"`), `lang`, and `dialplan_lang`.
- Convert local time to UTC and enqueue Celery tasks (`celery_worker`).
- Record scheduled call metadata (including `call_flow`, `lang`, and `dialplan_lang`) in `caller_register` (`scheduled_calls`).
- Return scheduling status to the caller.

## HTTP API
Routes are configured in `settings.toml` under `[scheduled_calls]`:
- `POST /<scheduled_call_app_route>` (`scheduled_call`)
- `GET /health`, `GET /metrics`, `GET /docs/swagger.json`

## Configuration
- Uses `py_phone_caller_utils.config` to load `settings.toml`.
- Celery broker and routing settings are loaded from `[queue]` and `[scheduled_calls]`.
- Point it with `CALLER_CONFIG_DIR=src/config` or `CALLER_CONFIG=/path/to/settings.toml`.

## Run locally
```bash
export CALLER_CONFIG_DIR=src/config
uv run python -m caller_scheduler.caller_scheduler
# or via entrypoint: ppc-caller-scheduler
```

## Docker
Build from the **repository root** (`.` context is required for workspace lockfiles):
```bash
docker build -t caller-scheduler -f src/caller_scheduler/Dockerfile .
```

## Cross-References
- [Services & Endpoints Reference](../../docs/services-and-endpoints.md)
- [Architecture & Call Flows Guide](../../docs/architecture-and-call-flows.md)
