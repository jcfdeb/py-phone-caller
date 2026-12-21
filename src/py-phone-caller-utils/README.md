# py_phone_caller_utils

Shared utility library for the `py-phone-caller` workspace. This package provides configuration management, Piccolo ORM models and migrations, speech/TTS synthesis wrappers, SMS/SIP drivers (`sms_rust_backend`), authentication, circuit breakers, Redis distributed locks, Celery tasks, and OpenTelemetry instrumentation.

## Modules & Subpackages
- `config`: Dynaconf-based settings loader (uses `CALLER_CONFIG_DIR` / `CALLER_CONFIG` / `/etc/py-phone-caller`).
- `dialplan_languages`: Canonical 12-language Asterisk dialplan prompt catalog (`en`, `es`, `it`, `fr`, `de`, `ru`, `zh`, `hi`, `he`, `ar`, `pt_PT`, `pt_BR`), alias normalization (`pt`/`por` → `pt_PT`, `pt-BR`/`p` → `pt_BR`), and precedence resolver.
- `py_phone_caller_db`: Piccolo ORM tables (`calls`, `scheduled_calls`, `address_book`, `sms`, `asterisk_ws_events`, `users`, `dead_letter_queue`), migrations (including `2026-12-13T14:00:00` adding `call_flow`/`escalated`/`escalated_to` + `idx_address_book_phone_number` and `2026-12-21T10:30:00` adding `dialplan_lang` + `calls.asterisk_channels` JSONB + GIN index `idx_calls_asterisk_channels`), and async query helpers.
- `py_phone_caller_voices`: TTS engine wrappers (including `silero_tts.normalize_numbers_for_silero()` via `num2words`, `kokoro_tts`, `piper_tts`, `facebook_mms`, `aws_polly`, `google_gtts`).
- `sms`: SMS & RFC 3428 SIP `MESSAGE` helpers plus the native `sms_rust_backend` (`rust_engine`) modem crate using **always-UCS-2** (`AT+CSCS="UCS2"`, 70 UTF-16 code units/segment) chunking.
- `tasks`: Celery task definitions and priority queue routing (`telephony.p0`, `telephony.p2`, `telephony.dlq`).
- `telemetry`: OpenTelemetry tracing and Prometheus metrics setup.
- `auth`, `login`, `web`, `models`, `env_validator`, `redis_lock`, `event_bus`, `checksums`: OIDC/auth, HTTP middleware, validation schemas, distributed Redis `call_mutex`, circuit breakers, and checksum helpers.

## Install (Python only)
```bash
uv sync --package py-phone-caller-utils
```

## Build with Rust engine (`sms_rust_backend` / `rust_engine`)
The on-premise USB GSM modem backend ships as a Rust extension built with Maturin:

```bash
task verify:build:sms-rust
# Or manually:
cd src/py-phone-caller-utils
PYO3_USE_ABI3_FORWARD_COMPATIBILITY=1 uv run maturin develop --manifest-path py_phone_caller_utils/sms/rust_engine/Cargo.toml
```

See [`py_phone_caller_utils/sms/rust_engine/BUILD.md`](py_phone_caller_utils/sms/rust_engine/BUILD.md) for wheel compilation and installation details.

## Configuration
- Local development can use `CALLER_CONFIG=src/config/settings.toml`.
- Container and systemd deployments should inject generated `DYNACONF_*` environment files or Ansible-rendered `/opt/py-phone-caller/app/config/` / `/etc/py-phone-caller/` TOML files.

## Cross-References
- [UV Workspace & Packaging Guide](../../docs/uv-migration-and-workspace-guide.md)
- [Services & Endpoints Reference](../../docs/services-and-endpoints.md)
- [Architecture & Call Flows Guide](../../docs/architecture-and-call-flows.md)
