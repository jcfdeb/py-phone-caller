# Celery Worker

Background task processor for `py-phone-caller`. It executes scheduled voice call dispatches and queued emergency alerts from Redis/Valkey.

## Responsibilities
- Consume tasks from priority queues (`telephony.p0` emergency, `telephony.p2` scheduled/standard, `telephony.dlq` dead-letter, and default `celery`).
- Trigger outbound calls via `asterisk_caller`, propagating `call_flow` (`"basic"` / `"advanced"`) and `lang` metadata.
- Record unrecoverable failures into the PostgreSQL `dead_letter_queue` table for operator inspection and replay.

## Configuration
- Uses `py_phone_caller_utils.config` and `py_phone_caller_utils.tasks`.
- Shares Redis/Valkey broker configuration under `[queue]` in `settings.toml`.
- Point it with `CALLER_CONFIG_DIR=src/config` or `CALLER_CONFIG=/path/to/settings.toml`.

## Run locally
```bash
export CALLER_CONFIG_DIR=src/config
uv run python -m celery_worker.celery_worker
# or via entrypoint: ppc-celery-worker
```

## Docker
Build from the **repository root** (`.` context is required for workspace lockfiles):
```bash
docker build -t celery-worker -f src/celery_worker/Dockerfile .
```

## Cross-References
- [Architecture & Call Flows Guide](../../docs/architecture-and-call-flows.md)
- [Services & Endpoints Reference](../../docs/services-and-endpoints.md)
