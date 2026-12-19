# Caller SMS

HTTP service (`:8085`) for sending and tracking SMS / SIP text notifications. Supports **three** backends: **Twilio Cloud**, **On-Premise USB GSM/LTE modems** powered by a native Rust engine (`sms_rust_backend` / `rust_engine`), and **Asterisk PJSIP RFC 3428 SIP `MESSAGE`** (`sip_message`).

## Responsibilities
- Expose HTTP routes (`POST /send_sms`, `GET /get_sms`, `POST /sms/inbound`) and health/metrics/OpenAPI endpoints (`/health`, `/ready`, `/metrics`, `/docs/swagger.json`).
- Resolve `phone=oncall` via `caller_address_book` using dual-channel fields (`sms_phone_number` if set, otherwise `phone_number`).
- Deliver messages via Twilio, on-premise GSM modems, or Asterisk ARI SIP `MESSAGE` (including automatic `sip_message_fallback` / `sms_saas_fallback` when enabled, and automatic `"asterisk_sip"` → `"sip_message"` carrier alias normalization).
- Chunk multi-part outbound GSM SMS in **always-UCS-2** mode (`AT+CSCS="UCS2"`, 70 UTF-16 code units per segment).
- Persist and trace all sent and failed SMS transactions in the PostgreSQL `sms` table.

## Backends
- `twilio`: Uses account credentials from `[caller_sms]` in `.secrets.toml`.
- `on_premise`: Uses `sms_rust_backend` (`rust_engine`) to manage the serial modem pool (`/dev/serial/by-id/...`).
- `sip_message`: Dispatches RFC 3428 SIP `MESSAGE` text frames through Asterisk ARI (`/ari/endpoints/sendMessage`).

## Build the Rust engine (on-premise)
The Rust engine (`sms_rust_backend`) lives in `src/py-phone-caller-utils/py_phone_caller_utils/sms/rust_engine` and is built with Maturin (import name: `rust_engine`).

### Local development build
```bash
task verify:build:sms-rust
# Or manually:
cd src/py-phone-caller-utils
PYO3_USE_ABI3_FORWARD_COMPATIBILITY=1 \
uv run maturin develop --manifest-path py_phone_caller_utils/sms/rust_engine/Cargo.toml
```

### Production wheel
```bash
cd src/py-phone-caller-utils
PYO3_USE_ABI3_FORWARD_COMPATIBILITY=1 \
uv run maturin build --release --manifest-path py_phone_caller_utils/sms/rust_engine/Cargo.toml
```

The wheel is written to
`src/py-phone-caller-utils/py_phone_caller_utils/sms/rust_engine/target/wheels/` (`sms_rust_backend-1.2.0-*.whl`).

## Clean install on execution host (recommended)
```bash
uv pip install --force-reinstall sms_rust_backend-1.2.0-*.whl
python3 -c "import rust_engine.rust_engine as m; print(m.__file__)"
```

## Configuration
- Uses `py_phone_caller_utils.config` to load `settings.toml`.
- Set `caller_sms_carrier` to `"on_premise"`, `"twilio"`, or `"sip_message"` (`"asterisk_sip"` is normalized to `"sip_message"`).
- Point it with `CALLER_CONFIG_DIR=src/config` or `CALLER_CONFIG=/path/to/settings.toml`.

## Run locally
```bash
export CALLER_CONFIG_DIR=src/config
uv run python -m caller_sms.caller_sms
# or via entrypoint: ppc-caller-sms
```

## Docker
Build from the **repository root** (`.` context is required for workspace lockfiles):
```bash
docker build -t caller-sms -f src/caller_sms/Dockerfile .
```

## Hardware notes (on-premise)
- Verified with **SimTech SIM7600E-H** (`1e0e:9001`, `-if02-port0`) and **D-Link DWM-222**.
- Always bind persistent `/dev/serial/by-id/...` symlinks (never volatile `/dev/ttyUSB*`), add `ENV{ID_MM_DEVICE_IGNORE}="1"` in udev so `ModemManager` does not claim the AT port, and ensure the service user belongs to `dialout`.
- See **[Hardware & Sovereign Field-Kit BOM Guide](../../docs/hardware-and-field-kit-bom.md)** and **[Services & Endpoints Reference](../../docs/services-and-endpoints.md)**.
