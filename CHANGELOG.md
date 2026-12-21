# Changelog

All notable changes to **py-phone-caller** and **OpenAlert (`openalertd`)** are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [1.2.1] - 2026-12-21

### Added
- **12-Language Localized Asterisk Dialplan Prompts & European/Brazilian Portuguese Support**:
  - Expanded `Flask-Babel` Web UI translations and Asterisk dialplan prompt coverage to **12 locales**: `en`, `es`, `it`, `fr`, `de`, `ru`, `zh`, `hi`, `he`, `ar`, **`pt_PT`** (Portugal), and **`pt_BR`** (Brazil), backed by `py_phone_caller_utils.dialplan_languages` (`SUPPORTED_DIALPLAN_LANGUAGES`, alias normalization mapping bare `pt`/`por` → `pt_PT` and `pt-BR`/Kokoro `p` → `pt_BR`).
  - Added end-to-end `dialplan_lang` propagation across `asterisk_caller` (`PPC_DIALPLAN_LANG` channel variable + `[asterisk_call] dialplan_language = "en"`), `caller_register`, `asterisk_recaller`, `caller_scheduler`, `caller_prometheus_webhook` (query param, JSON key, or Alertmanager label/annotation), Celery tasks, and Web UI (`Dialplan Language` selectors on Home & Schedule Call).
  - Bundled **72 localized 8 kHz 16-bit mono PCM `.wav` prompts** (6 prompts × 12 languages, including localized `goodbye-message` replacing core `vm-goodbye`) plus reproducible synthesizer `assets/scripts/audio/generate_dialplan_prompts.py`, and pre-staged all 72 `.wav` prompts inside both the `asterisk_py_phone_caller` Ansible role and native `py-phone-caller` `.deb` / `.rpm` packages (`/opt/py-phone-caller/assets/generic-audio-for-dialplan/`).
  - Added regional Portuguese voice synthesis across Piper ONNX (`pt_PT` / `pt_BR`), Facebook MMS (`por` with regional `num2words`), AWS Polly (`Ines` vs `Camila`), and Google gTTS (`tld="pt"` vs `"com.br"`).
- **Active-Leg Retry Protection, Multi-Leg Channel Tracking & DTMF Barge-In**:
  - Added `GET /active_channels` (full live Stasis/ARI channel set or single-channel `?channel_id=<id>` membership check) to `asterisk_caller`, expanding the unified OpenAPI 3.0.3 catalog to **`127` HTTP operations across `9` services**.
  - Added `calls.asterisk_channels` JSONB multi-leg channel history with GIN index `idx_calls_asterisk_channels` and formal idempotent Piccolo ORM migration `2026-12-21T10:30:00` (synchronized with `caller_register/migrations.py:repair_existing_schema()`).
  - Hardened `asterisk_recaller` to skip retry dialing whenever any tracked ARI channel leg for a call is still active in Asterisk (bulk snapshot + targeted re-check, failing open if ARI is unreachable) and anchored retry spacing to `GREATEST(first_dial, COALESCE(last_dial, first_dial))`.
  - Enabled immediate DTMF barge-in during menu playback in `extensions.conf.j2` via `Read(get,press-4-for-acknowledgement&beep,1,,,5)` (`basic_menu`) and `Read(get,acknowledgement-extended&beep,1,,,5)` (`adv_menu`).
- **Selective Ansible PBX Partial Updates**:
  - Added `asterisk_managed_partials` plus `asterisk_sounds` and `asterisk_dialplan` tags in `asterisk_py_phone_caller` so operators can update dialplan prompts or `/etc/asterisk/extensions_py_phone_caller.conf` selectively without touching live `pjsip` / `ari` / `iax` configurations.

### Fixed & Security
- **Asterisk ARI Input & Query Hardening**: Validated `asterisk_chan` and `audio_file` against path traversal and URI delimiter injection on `POST /play` (returning structured JSON HTTP `400`) and URL-encoded `endpoint`, `extension`, `context`, and `callerId` parameters in `build_asterisk_query_string()`.
- **Kubernetes HAProxy Route Alignment**: Updated `deploy/k8s/16_haproxy.yml` ACLs to route `/escalate` to `caller_register`, `/get_sms` and `/sms/inbound` to `caller_sms`, `/contacts_on_call` and `/contact_check_phone` to `caller_address_book`, and `/languages` to `generate_audio` while keeping `/active_channels` internal-only.
- **Multi-Engine TTS Startup Preloading & Silero V4 Discovery**: Fixed `src/generate_audio/preloading.py` to resolve `SILERO_MODELS[lang]["filename"]` (supporting `v4_ru.pt` alongside `v3_<lang>.pt`) and preload every secondary engine configured under `[generate_audio.preload]`.
- **Ansible Gateway Credential Preservation & Standalone Pages OpenAPI Export**: Preserved existing `/etc/py-phone-caller/credentials.env` tokens when `py_phone_caller_apisix_admin_token` is omitted, omitted `null` keys in `settings.toml.j2`, fixed pure-stdlib `deploy/pages/export_openapi.py` loading of `SUPPORTED_DIALPLAN_LANGUAGES` outside `.venv`, and enforced privacy/PII boundaries in `tests/test_docs_coherence.py`.

---

## [1.2.0] - 2026-12-13

### Added
- **Dual-Mode Alerting Dialplan (`basic` & `advanced`)**:
  - Added backward-compatible `call_flow` propagation (`"basic"` | `"advanced"`, default `"basic"` preserving legacy behavior) across `asterisk_caller` (`POST /place_call`, `POST /call_to_queue`), `caller_register` (`POST /register_call`, `POST /scheduled_call`), `asterisk_recaller`, `caller_scheduler`, `caller_prometheus_webhook` (query param, payload key, or alert label/annotation), Celery tasks, Web UI (`Home` & `Schedule Call`), and the `asterisk_py_phone_caller` Ansible role (`asterisk_call_flow_mode`, `asterisk_call_flow_max_repeats`).
  - Extended Asterisk `[py-phone-caller]` dialplan (`extensions.conf.j2`) with `basic_menu` (DTMF `'4'` ACK) and `adv_menu` (DTMF `'4'` ACK, `'5'` Repeat alert audio without replaying greeting up to `PPC_MAX_REPEATS`, `'6'` Live Escalation with `NO_BACKUP` fallback to `basic_menu`), plus 8 kHz 16-bit mono PCM female-voice prompts (`acknowledgement-extended`, `escalating-to-next-contact`, `no-other-oncall-contact`).
- **Live On-Call Responder Escalation & Full Retry-Cycle Reset**:
  - Added `GET/POST /escalate` on `caller_register` (`format=text` returning `ESCALATED` or `NO_BACKUP`, plus structured JSON) and `GET /contacts_on_call` on `caller_address_book` (priority-sorted active responders).
  - Closes the escalating responder's current call row (`cycle_done=true`, `escalated=true`, `escalated_to`) and asynchronously dispatches a brand-new `times_to_dial` retry cycle for the next available on-call contact via `asterisk_caller`, preventing multi-phone ping-pong loops while supporting multi-contact schedules sharing a phone number.
  - Added Piccolo ORM PostgreSQL migration `2026-12-13T14:00:00` (`calls.{call_flow,escalated,escalated_to}`, `scheduled_calls.call_flow`, and B-tree index `idx_address_book_phone_number`).
- **Indexed Shared-Phone Detection & Web UI Upgrades**:
  - Added `O(log N)` `GET /contact_check_phone` on `caller_address_book` + BFF proxy `GET /address_book/api/check_phone` with non-blocking modal warnings, post-save `duplicate_phone_warning` toasts, and `Shared` contact badges in the Address Book.
  - Added `Call Flow Mode` controls on Home & Schedule Call, `Advanced` and amber `Escalated` badges in Managed Calls & Incident Audit Report, and `-infinity` sentinel timestamp filtering (`< year 2000` → `-`).
- **Silero Neural TTS Number Normalization**:
  - Added `normalize_numbers_for_silero()` (`num2words` with digit-by-digit fallback for integers, decimals, and dotted IPv4/version tokens) in `src/py-phone-caller-utils/py_phone_caller_utils/py_phone_caller_voices/silero_tts.py` so offline Silero V3 synthesis speaks numbers clearly.

### Fixed & Changed
- **Rust Cleanliness & Supply-Chain Security**: Removed unused `anyhow` from `src/openalert/Cargo.toml`, resolved all 15 `cargo clippy -- -D warnings` diagnostics in `sms_rust_backend/src/lib.rs`, added `sms_rust_backend` clippy + unit checks to `Taskfile.yml` (`sec:sast:rust`, `verify:rust`), upgraded `serde_json` (`1.0.157`), `snow` (`0.9.7`), `serde`/`serde_core`/`serde_derive` (`1.0.230`), and `pin-project-lite` (`0.2.19`) across Rust lockfiles, and recorded a time-boxed policy entry for upstream-pinned `RUSTSEC-2026-0620` (mitigated on stable `rustc`).
- **Test Harness & Documentation Coherence**: Normalized `1.2.0` service catalogs, container defaults, active deployment guides, `docs/services-and-endpoints.md`, OpenAPI 3.0.3 specs (`126` operations across `9` services), and portable Ansible gateway provisioning test shims (`deploy/ansible/tests/test_python_roles.py` and `tests/test_python_roles.py`).

---

## [1.1.0] - 2026-11-28

### Added
- **Unified Suite Release (`v1.1.0`)**: Synchronized release versioning across all 13 Python packages (`py-phone-caller` workspace & meta-package), `openalertd` (`src/openalert`), `rust_engine` SMS native extension, Helm v3 chart (`py-phone-caller-1.1.0.tgz`), native `.deb`/`.rpm` packages, standalone `openalertd` Linux bundle, and container tags.
- **Automated GHCR Container Registry & Hardened Release Pipeline**:
  - Added `.github/workflows/container-images.yml` building and publishing all 12 service images (`asterisk_caller` … `py_phone_caller_ui` + `openalertd`) to `ghcr.io/jcfdeb/<service>:1.1.0` and `:latest`.
  - Hardened `.github/workflows/release-packaging.yml` to compile stripped `openalertd` ELF64 binaries, build all 33 suite artifacts + standalone `openalertd` tarball + CycloneDX `SBOM.cdx.json`, verify `SHA256SUMS`, and publish structured release notes automatically on tag push.
- **Interactive OpenAPI 3.0 Explorer & Operations Guides**:
  - Shipped zero-CDN interactive OpenAPI 3.0.3 Explorer (`/manual/api-explorer/`) covering 122 HTTP operations across 9 services with concrete parameter/payload/response examples and 1-click `curl` copy.
  - Added Native Asterisk 22 PBX Configuration & Examples (`docs/asterisk-pbx-configuration-guide.md`), 5-Minute Linphone Quickstart (`docs/quickstart-5-minutes.md`), Hardware & Field-Kit BOM (`docs/hardware-and-field-kit-bom.md`), SRE Day-2 Operations & Watchdog Guide (`docs/sre-day2-operations-and-watchdog.md`), and animated signal-flow SVG (`docs/assets/live-signal-flow.svg`).
- **AlmaLinux 10 First-Class Qualification**: Enabled and live-qualified AlmaLinux 10 AMD64 (`SELinux Enforcing`) alongside Debian 13, Ubuntu 26.04 LTS, and Rocky Linux 10 across `deploy/ansible` (`site.yml`, `verify.yml`, Tucny Asterisk `22.9.0-1.el10`).
- **OpenAlert (`openalertd`) Off-Grid Mesh & Nostr Bridge**:
  - LoRa 868 MHz RF SLIP framing with ETSI EN 300 220 1.0% duty-cycle pacing, in-band RSSI/SNR link-cost routing, and 3-tier authenticated off-grid time sync.
  - BitChat Bluetooth LE mesh (`Noise_XX_25519_ChaChaPoly_SHA256`) with BlueZ/Spreadtrum HCI self-healing watchdog and clean `SIGTERM` GATT teardown.
  - Emergency `/sos` Web & Wi-Fi Captive Portal (`OpenAlert-SOS`) with offline HMAC-SHA256 distorted SVG CAPTCHA, one-tap GPS coordinates, and optional NIP-57 Lightning Zap receipt verifier (`Kind 9735`).
  - Embedded Nostr tactical micro-relay (`:8088`, native TLS `wss://` support), `NIP-ALERT` (`Kind 30000` with `XChaCha20-Poly1305` group encryption), and 0xChat NIP-17/59/44 encrypted C2 & thread-aware ACK.
- **Dual-Channel Contact Routing & Always-UCS-2 GSM SMS**:
  - Separate voice (`phone_number`) and cellular (`sms_phone_number`) fields in Address Book, `phone=oncall` dynamic resolution, RFC 3428 SIP `MESSAGE` (`sip_message`, alias `asterisk_sip`) delivery/failover, and ready-to-use local SIP Extension `1000` provisioning in Ansible.
  - Always-UCS-2 16-bit Unicode encoding with 70 UTF-16 code-unit multipart splitting across both `rust_engine` and `openalertd` USB GSM modem drivers.
- **Hybrid GitHub Pages & Documentation Portal**:
  - Automated `.github/workflows/pages.yml` publishing unified product showcase pages (`/`, `/openalert/`) and a searchable MkDocs Material documentation manual (`/manual/`) covering both `docs/` and `deploy/docs/`.
- **AppSec, Supply-Chain & Coherence Gates**:
  - Unified `Taskfile.yml` + `mise.toml` security tiers (`sec:fast`, `sec:ci`, `sec:release`), CycloneDX SBOM generation, transactional CVE auto-rollback (`sec:fix:py`, `sec:fix:rust`), and `tests/test_docs_coherence.py` link/version enforcement.

### Changed
- **Kubernetes `EndpointSlice` Migration**: Replaced deprecated `v1 Endpoints` with `discovery.k8s.io/v1 EndpointSlice` in `deploy/k8s/01_asterisk_endpoint.yml` and `deploy/helm/py-phone-caller/templates/asterisk-endpoint.yaml` for warning-free Kubernetes `1.33+` / `1.36+` deployments.
- **Docker Compose Gateway & BuildKit Defaults**: Mounted `deploy/gateway/apisix/dashboard_conf.yaml` so `apisix-dashboard` connects directly to `apisix-etcd:2379`, bound APISIX Admin API strictly to loopback `127.0.0.1:9180`, and defaulted `DOCKER_BUILDKIT=1` in `src/build_all_images.sh`.
- **Air-Gap Build Determinism**: Pinned exact `cython==3.0.12` build constraint in `pyproject.toml` and `uv.lock` for strict `stack_airgap_check.py` compliance, and updated `openalert_contract.py` to support nullable git provenance fields on `prebuilt: true` release bundles.

---

## [1.0.1] - 2026-11-21

### Added
- Strategy-pattern modular refactor of `generate_audio` (`enums`, `languages`, `runners`, `discovery`, `strategies`, `preloading`).
- Offline **Silero TTS** (PyTorch V3) engine support alongside Kokoro-82M, Piper ONNX, Facebook MMS, AWS Polly, and gTTS, plus `GET /languages` live model discovery and cross-engine language fallback.
- Multilingual Web UI (`Flask-Babel`) supporting English, Spanish, German, French, Italian, Arabic, and Hebrew (with full RTL layout stylesheets), browser TTS preview, bulk call ACK, and incident audit reports.
- Asterisk ARI circuit breakers, Redis distributed locks (`redis_lock`), and Celery `p0_emergency` priority queue routing.
- See [1.0.1 Release Notes](docs/1.0.1-release.md) for full details.

---

## [1.0.0] - 2026-08-22

### Added
- Production 11-microservice Python architecture (`uv` workspace on Python 3.14), Piccolo ORM PostgreSQL persistence, Celery/Redis scheduling, Apache APISIX + Keycloak OIDC Enterprise Gateway, OpenTelemetry metrics/tracing, and native Rust on-premise GSM SMS engine (`rust_engine`).
- See [1.0.0 Archived Release Notes](docs/archive/1.0.0-release.md).

---

## [0.0.2] - 2023-05-01

### Added
- Initial multi-service Asterisk ARI outbound voice caller, Prometheus Alertmanager webhook, recaller retry loop, address book, and Flask management UI.
