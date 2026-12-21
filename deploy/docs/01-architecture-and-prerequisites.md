# 01. Architecture, Prerequisites & Configuration Reference

Before running any installer, use this reference to verify your infrastructure prerequisites, understand the microservice topology and port assignments, and prepare your configuration and secret values.

---

## 1. Suite Architecture & Microservice Inventory

The platform consists of **11 Python microservices** (sharing `py_phone_caller_utils`) plus the **`openalertd` Rust daemon**, backed by **PostgreSQL**, **Redis / Valkey**, and **Asterisk PBX**. See **[Architecture & Call Flows](../../docs/architecture-and-call-flows.md)** for complete end-to-end sequence diagrams (`basic` vs `advanced` DTMF, escalation, dual-channel SMS/SIP `MESSAGE`, and OpenAlert).

```mermaid
flowchart TB
    subgraph Ingress_And_Triggers["Ingress & Alert Triggers"]
        PROM["Prometheus / Zabbix / Nagios"] --> CPW["caller_prometheus_webhook (:8084)"]
        OA["openalertd (:8090 HTTP / :8088 Relay / :19876 UDP)"] --> CPW
        UI["py_phone_caller_ui (:5000)"]
    end

    subgraph Core_Services["Core Python Microservices"]
        CPW --> AC["asterisk_caller (:8081)"]
        CPW --> SMS["caller_sms (:8085)"]
        UI --> SCH["caller_scheduler (:8086)"]
        UI --> CR["caller_register (:8083)"]
        UI --> CAB["caller_address_book (:8087)"]
        SCH --> REDIS[("Redis / Valkey (:6379)")]
        REDIS --> CW["celery_worker"]
        CW --> AC
        AC --> CAB
        AC --> CR
        AR["asterisk_recaller"] --> AC
        AR --> CR
    end

    subgraph Telephony_And_Media["Telephony & Neural TTS"]
        AC --> AST["Asterisk PBX ARI (:8088)"]
        AST --> WSM["asterisk_ws_monitor"]
        WSM --> GA["generate_audio (:8082)"]
        GA --> AC
        WSM --> CR
    end

    CR --> PG[("PostgreSQL (:5432)")]
    CAB --> PG
    UI --> PG
    SMS --> PG
```

### Canonical Service & Port Reference

Every deployment method (Ansible, Docker Compose, Kubernetes, Helm, RPM/DEB, and PyPI) uses the same default internal ports and health probe endpoints (full schemas in **[Services & Endpoints Reference](../../docs/services-and-endpoints.md)** and **[Interactive OpenAPI 3.0 Explorer](../../docs/api-explorer.md)**):

| Service / Binary | CLI Entrypoint | Default Port | Health Probe | Responsibility |
| :--- | :--- | :--- | :--- | :--- |
| `asterisk_caller` | `ppc-asterisk-caller` | `8081/tcp` | `GET /health` | Originates outbound calls (`call_flow` `basic`/`advanced`, `dialplan_lang` resolution & `PPC_DIALPLAN_LANG` ARI injection), inspects live ARI channels (`GET /active_channels`), manages ARI Circuit Breaker & WAV playback |
| `generate_audio` | `ppc-generate-audio` | `8082/tcp` | `GET /health` | Synthesizes 8 kHz mono WAV audio via Piper, Kokoro, Silero (with `num2words` digit normalization), MMS, Polly, or gTTS |
| `caller_register` | `ppc-caller-register` | `8083/tcp` | `GET /health` | Central call/event registry (`/register_call`, `/heard`, `/ack`, `GET/POST /escalate` preserving `dialplan_lang` & resolving any leg via `calls.asterisk_channels` JSONB); runs PostgreSQL schema migrations (`2026-12-13T14:00:00` + `repair_existing_schema()`) |
| `caller_prometheus_webhook` | `ppc-caller-prometheus-webhook` | `8084/tcp` | `GET /health` | Receives Prometheus Alertmanager / OpenAlert webhooks (`call_flow`, `lang`, `dialplan_lang`, coalescing, M2M auth) and dispatches calls/SMS |
| `caller_sms` | `ppc-caller-sms` | `8085/tcp` | `GET /health` | Dispatches always-UCS-2 (70-unit chunked) SMS via USB GSM (`rust_engine` / `sms_rust_backend`), RFC 3428 SIP `MESSAGE` (`sip_message`), or Twilio |
| `caller_scheduler` | `ppc-caller-scheduler` | `8086/tcp` | `GET /health` | Schedules future and recurring calls (`call_flow`, `lang`, `dialplan_lang`) into Redis for Celery execution |
| `caller_address_book` | `ppc-caller-address-book` | `8087/tcp` | `GET /health` | Manages dual-channel contacts (`phone_number` + `sms_phone_number`), priority schedules (`/contacts_on_call`), and indexed `/contact_check_phone` |
| `py_phone_caller_ui` | `ppc-ui` | `5000/tcp` | `GET /health` | Multilingual (12-locale) Flask operator console, `Dialplan Language` & `Call Flow Mode` selectors, shared-phone warnings/badges, `Advanced`/`Escalated` status, audio preview & `/api/docs` |
| `asterisk_ws_monitor` | `ppc-asterisk-ws-monitor` | *(worker)* | Process / systemd | Connects to Asterisk ARI WebSocket (`StasisStart`), logs events, requests TTS & triggers `POST /play` (DTMF is captured in dialplan) |
| `asterisk_recaller` | `ppc-asterisk-recaller` | *(worker)* | Process / systemd | Polls PostgreSQL for unacknowledged calls (spaced from `GREATEST(first_dial, last_dial)`, skipping live-escalated closed rows and checking live Asterisk ARI channels via `GET /active_channels` before dialing) and dispatches retries or backup escalation preserving `lang`, `dialplan_lang`, and `call_flow` |
| `celery_worker` | `ppc-celery-worker` | *(worker)* | Process / systemd | Executes queued priority (`telephony.p0`, `celery`, `telephony.p2`, `telephony.dlq`) and scheduled call jobs from Redis |
| `openalertd` | `/usr/local/bin/openalertd` | `8090/tcp` (`HTTP`)<br>`8088/tcp` (`Nostr`)<br>`19876/udp` (`Peer`) | `GET /health`<br>`GET /api/v1/status` | Decentralized Nostr (`NIP-ALERT`), Captive Portal (`/sos`), LoRa RF, and BLE mesh daemon ([OpenAlert Manual](../../docs/openalert/README.md) · [Config Guide](../../docs/openalert/CONFIGURATION_GUIDE.md)) |

> [!WARNING]
> **Port `8088` Co-Location Note**: Both Asterisk's built-in HTTP/ARI server and `openalertd`'s embedded Nostr Micro-Relay default to port `8088`. When running Asterisk and `openalertd` on the **same host** (as in the Ansible combined topology), bind `openalertd`'s relay to a distinct port (e.g., `127.0.0.1:8089` or disable `[nostr.relay_server]` if unused) so it does not collide with Asterisk ARI on `8088`.

---

## 2. System & Infrastructure Requirements

### Compute & Operating System
- **Supported Linux Distributions**:
  - **Debian 13 (`trixie`)** or **Debian 12 (`bookworm`)**
  - **Ubuntu 26.04 LTS (`resolute`)** or **Ubuntu 24.04 LTS (`noble`)**
  - **Rocky Linux 10.2 / 9**, **RHEL 10 / 9**, or **AlmaLinux 10 / 9** (`SELinux Enforcing` supported)
- **Hardware Sizing**:
  - **Minimum** (Piper TTS or Cloud TTS): 2 vCPUs, 4 GB RAM, 20 GB SSD.
  - **Recommended** (Kokoro-82M / Multi-Engine Neural TTS or Enterprise Gateway): 4 vCPUs, 8–16 GB RAM, 50–100 GB SSD.
- **System Dependencies**:
  - `ffmpeg` (required on hosts running `generate_audio` to resample neural TTS output to Asterisk-compatible `8000 Hz` mono WAV).
  - `espeak-ng` (required when using `kokoro_tts` phonemization).
  - **Python 3.14+** (for native systemd, PyPI, or DEB/RPM deployments).

### Data Stores
1. **PostgreSQL (`16+`, `17+`, or `18` qualified)**:
   - Container stacks (`Docker Compose`, `Kubernetes`, `Helm`) ship **`postgres:17-alpine`**; native Linux/ARM64 appliance deployments on Ubuntu 26.04 LTS qualify **PostgreSQL `18`**.
   - Database name: `py_phone_caller` (default)
   - User: `py_phone_caller` (default)
   - You do **not** need to run SQL migrations manually: when `caller_register` starts, it automatically creates and migrates all **7** PostgreSQL tables (`calls`, `address_book`, `scheduled_calls`, `sms`, `asterisk_ws_events`, `users`, `dead_letter_queue`), including `v1.2.0` migration `2026-12-13T14:00:00` (`calls.{call_flow,escalated,escalated_to}`, `scheduled_calls.call_flow`, `idx_address_book_phone_number`), `v1.2.1` migration `2026-12-21T10:30:00` (`calls.dialplan_lang`, `scheduled_calls.dialplan_lang`, `calls.asterisk_channels` JSONB backfill + GIN index `idx_calls_asterisk_channels`), and idempotent `repair_existing_schema()` startup upgrades.
2. **Redis (`7+` / `8+`) or Valkey (`8+`)**:
   - Container stacks ship **`redis:7-alpine`**; Ubuntu 26.04 LTS / ARM64 appliance qualifies **Redis `8`**; Rocky Linux 10 qualifies **Valkey `8`**.
   - Used as the Celery message broker (`redis://<host>:6379/7` by default) and distributed lock store.

---

## 3. Asterisk PBX Prerequisites (ARI, Stasis & Dialplan)

If you use the **[Native Ansible Installer](02-ansible-deployment.md)** with `stack_deploy_asterisk: true`, Ansible installs and configures Asterisk automatically.

If you connect `py-phone-caller` to an **existing/external Asterisk or FreePBX server** (Docker Compose, Kubernetes, Helm, or DEB/RPM), see **[Asterisk PBX Configuration & Examples](../../docs/asterisk-pbx-configuration-guide.md)**, **[FreePBX & Asterisk Setup Guide](../../docs/freepbx-asterisk-setup-guide.md)**, and the **[5-Minute Local Quickstart](../../docs/quickstart-5-minutes.md)** for full `/etc/asterisk/*.conf` + Extension `1000` examples and ensure your Asterisk server has:

1. **HTTP Server Enabled (`/etc/asterisk/http.conf`)**:
   ```ini
   [general]
   enabled = yes
   bindaddr = 0.0.0.0 ; or your private management IP (127.0.0.1 for single-node)
   bindport = 8088
   ```
2. **ARI Enabled (`/etc/asterisk/ari.conf`)**:
   ```ini
   [general]
   enabled = yes
   pretty = yes

   [py-phone-caller]
   type = user
   read_only = no
   password = <PASSWORD>
   ```
3. **Multi-Language Dual-Mode Stasis Dialplan & Immediate DTMF Barge-In (`/etc/asterisk/extensions.conf`)**:
   When `asterisk_caller` originates a call, it resolves the effective dialplan language across all **12 supported languages** (`en`, `es`, `it`, `fr`, `de`, `ru`, `zh`, `hi`, `he`, `ar`, `pt_PT`, `pt_BR`; bare `pt`/`por` → `pt_PT`, while `pt_BR`/`pt-BR`/`p` → `pt_BR`) via `dialplan_lang` > normalized `lang` > `[asterisk_call].dialplan_language` > `"en"`, injects `PPC_DIALPLAN_LANG` (when non-default or explicitly overridden), `PPC_CALL_FLOW` (`"basic"` | `"advanced"`, defaulting to `[asterisk_call].call_flow_mode = "basic"`), and `PPC_MAX_REPEATS` (`call_flow_max_repeats = 3`) onto the channel, and drops the answered call into `Stasis(py-phone-caller)`. At call start the dialplan executes `Set(CHANNEL(language)=${DIALPLAN_LANG})` once; Asterisk's native `fileexists_core()` resolves every prompt in order **`<lang>` → dialect base → root (no language) → `en` (`DEFAULT_LANGUAGE`)**, so all **6 localized `.wav` prompts** (**72 `.wav` files** across all 12 languages) play from `<sounds_base>/<lang>/` while the utility tone (`beep`) falls back cleanly to English with no temporary channel language switches or symlinks. `Playback(greeting-message)` and `Stasis(py-phone-caller)` stay uninterruptible; afterward the dialplan invokes `GET /heard` and runs either `basic_menu` (`Read(get,press-4-for-acknowledgement&beep,1,,,5)`, DTMF `4` = ACK via `/ack`) or `adv_menu` (`Read(get,acknowledgement-extended&beep,1,,,5)`, DTMF `4` = ACK, `5` = Repeat alert audio without replaying greeting up to `MAX_REPEATS`, `6` = Live Escalation via `GET /escalate?format=text` with `NO_BACKUP` fallback to `basic_menu`) with immediate DTMF barge-in and `NoOp` tracing (`${get}`, `${READSTATUS}`, `${RES}`, `${ESC_RES}`), matching [`extensions.conf.j2`](../ansible/roles/asterisk_py_phone_caller/templates/extensions.conf.j2). Ensure all **6 custom 8 kHz 16-bit mono PCM `.wav` prompts** (`greeting-message.wav`, `press-4-for-acknowledgement.wav`, `acknowledgement-extended.wav`, `no-other-oncall-contact.wav`, `escalating-to-next-contact.wav`, `goodbye-message.wav`) are installed under `<sounds_base>/<lang>/` (see [`assets/generic-audio-for-dialplan/README.md`](../../assets/generic-audio-for-dialplan/README.md)):
   ```ini
   [py-phone-caller]
   exten => 3216,1,NoOp(Py-Phone-Caller Start)
    same => n,Set(DIALPLAN_LANG=${IF($["${PPC_DIALPLAN_LANG}"!=""]?${PPC_DIALPLAN_LANG}:en)})
    same => n,Set(CHANNEL(language)=${DIALPLAN_LANG})
    same => n,Set(FLOW_MODE=${IF($["${PPC_CALL_FLOW}"!=""]?${PPC_CALL_FLOW}:basic)})
    same => n,Set(MAX_REPEATS=${IF($["${PPC_MAX_REPEATS}"!=""]?${PPC_MAX_REPEATS}:3)})
    same => n,Set(REPEAT_COUNT=0)
    same => n,Set(INVALID_COUNT=0)
    same => n,Playback(greeting-message)
    same => n(play_alert),Stasis(py-phone-caller)
    same => n,Set(RES=${CURL(http://127.0.0.1:8083/heard?asterisk_chan=${CHANNEL(uniqueid)})})
    same => n,GotoIf($["${FLOW_MODE}" = "advanced"]?adv_menu)
    same => n(basic_menu),Read(get,press-4-for-acknowledgement&beep,1,,,5)
    same => n,NoOp(Py-Phone-Caller Basic DTMF=${get} READSTATUS=${READSTATUS})
    same => n,Set(gotdigit=${ISNULL(${get})})
    same => n,GotoIf(${gotdigit}=1?no_ack)
    same => n,GotoIf($[ "${get}" = "4" ]?ack_ok:no_ack)
    same => n(adv_menu),Read(get,acknowledgement-extended&beep,1,,,5)
    same => n,NoOp(Py-Phone-Caller Advanced DTMF=${get} READSTATUS=${READSTATUS})
    same => n,Set(gotdigit=${ISNULL(${get})})
    same => n,GotoIf(${gotdigit}=1?no_ack)
    same => n,GotoIf($[ "${get}" = "4" ]?ack_ok)
    same => n,GotoIf($[ "${get}" = "5" ]?repeat_req)
    same => n,GotoIf($[ "${get}" = "6" ]?escalate_req)
    same => n,Set(INVALID_COUNT=$[${INVALID_COUNT} + 1])
    same => n,GotoIf($[ ${INVALID_COUNT} <= 1 ]?adv_menu:no_ack)
    same => n(repeat_req),Set(REPEAT_COUNT=$[${REPEAT_COUNT} + 1])
    same => n,GotoIf($[ ${REPEAT_COUNT} <= ${MAX_REPEATS} ]?play_alert:basic_menu)
    same => n(escalate_req),Set(ESC_RES=${CURL(http://127.0.0.1:8083/escalate?asterisk_chan=${CHANNEL(uniqueid)}&format=text)})
    same => n,NoOp(Py-Phone-Caller ESCALATE_RES=${ESC_RES})
    same => n,GotoIf($["${ESC_RES}" = "ESCALATED"]?escalated_ok)
    same => n,Playback(no-other-oncall-contact)
    same => n,Goto(basic_menu)
    same => n(escalated_ok),Playback(escalating-to-next-contact)
    same => n,Playback(goodbye-message)
    same => n,Hangup()
    same => n(no_ack),Set(NOTIFYACK=2)
    same => n,Playback(goodbye-message)
    same => n,Hangup()
    same => n(ack_ok),Set(RES=${CURL(http://127.0.0.1:8083/ack?asterisk_chan=${CHANNEL(uniqueid)})})
    same => n,NoOp(Py-Phone-Caller ACK_RES=${RES})
    same => n,Playback(goodbye-message)
    same => n,Hangup()
   ```
4. **Audio Playback Access**:
   `asterisk_ws_monitor` requests `generate_audio` (`:8082`) to synthesize the alert WAV file and instructs Asterisk ARI to play `sound:http://<generate_audio_host>:8082/audio/<file>.wav` (or local shared volume path). Ensure Asterisk can reach `generate_audio:8082` over HTTP or shares the audio directory.

---

## 4. Configuration & Secrets Contract (`settings.toml` & `.secrets.toml`)

All 11 Python services load their configuration via **Dynaconf** using `src/py-phone-caller-utils/py_phone_caller_utils/config.py`.

### How Services Locate Configuration (`get_config_dir()`)
Configuration files are resolved in the following priority order:
1. Explicit `CALLER_CONFIG` environment variable (`export CALLER_CONFIG=/path/to/settings.toml`).
2. Explicit `CALLER_CONFIG_DIR` environment variable (`export CALLER_CONFIG_DIR=/etc/py-phone-caller`).
3. Relative `./config/settings.toml`, `./py-phone-caller/config/settings.toml` (production layout), or `./src/config/settings.toml` (local dev layout) from the working directory.
4. System fallback `/etc/py-phone-caller/settings.toml` (used automatically by `.deb` and `.rpm` packages).

### Canonical Filesystem Layout by Deployment Method
Because each packaging pillar follows its platform's native conventions, file locations differ intentionally across guides (wired automatically via `CALLER_CONFIG_DIR` or container mounts):

| Deployment Method | Application Directory | `settings.toml` & `.secrets.toml` Path | Synthesized Audio Directory |
| :--- | :--- | :--- | :--- |
| **Native Ansible (`02`, `09`, `10`)** | `/opt/py-phone-caller/app/` | `/opt/py-phone-caller/app/config/` (`CALLER_CONFIG_DIR`) | `/opt/py-phone-caller/app/generate_audio/audio/` |
| **Native `.deb`/`.rpm` & PyPI/Systemd (`05`, `06`)** | `/opt/py-phone-caller/py-phone-caller/` | `/etc/py-phone-caller/` (`CALLER_CONFIG_DIR`) | `/opt/py-phone-caller/py-phone-caller/generate_audio/audio/` |
| **Docker Compose & Kubernetes/Helm (`03`, `04`)** | `/app/py-phone-caller/` *(in-container)* | `/app/py-phone-caller/config/` *(ConfigMap/Secret mount + `DYNACONF_*` env)* | `/app/audio/` *(Compose volume)* / `/app/py-phone-caller/generate_audio/audio/` *(`audio-pvc`)* |
| **Local Development (`uv`)** | `./src/` | `./src/config/` | `./src/generate_audio/audio/` |

In addition, **any setting** in `settings.toml` or `.secrets.toml` can be overridden via environment variables using the pattern:
```text
DYNACONF_<SECTION>__<KEY>=<value>
```
For example:

- `[commons] asterisk_host` → `DYNACONF_COMMONS__ASTERISK_HOST`
- `[asterisk_call] dialplan_language` → `DYNACONF_ASTERISK_CALL__DIALPLAN_LANGUAGE` *(default `"en"`; also `DYNACONF_ASTERISK_CALL__CALL_FLOW_MODE` and `DYNACONF_ASTERISK_CALL__CALL_FLOW_MAX_REPEATS`)*
- `[database] db_password` → `DYNACONF_DATABASE__DB_PASSWORD`
- `[py_phone_caller_ui] ui_admin_password` → `DYNACONF_PY_PHONE_CALLER_UI__UI_ADMIN_PASSWORD`

For Docker Compose and systemd env-file deployments, generate the complete `DYNACONF_*` file directly from your TOML configuration (`DYNACONF_ASTERISK_CALL__DIALPLAN_LANGUAGE="en"`, `DYNACONF_ASTERISK_CALL__CALL_FLOW_MODE="basic"`, `DYNACONF_ASTERISK_CALL__CALL_FLOW_MAX_REPEATS=3`, etc.):
```bash
python3 assets/scripts/config/toml_to_dynaconf_env.py \
  --input src/config/settings.toml \
  --input src/config/.secrets.toml \
  --output deploy/compose/env/py-phone-caller.env
```
For Kubernetes and Helm deployments, set `dialplan_language` under `[asterisk_call]` in `deploy/k8s/04_caller_config.yml` or pass Helm values `asterisk.dialplanLanguage` (`"en"`), `asterisk.callFlowMode` (`"basic"`), and `asterisk.callFlowMaxRepeats` (`3`) in `deploy/helm/py-phone-caller/values.yaml`. Always keep `[asterisk_call].dialplan_language` aligned with your Asterisk dialplan default (`asterisk_dialplan_language` in Ansible — automatically wired by `deploy/ansible/tasks/combined_pbx.yml` in combined stacks; note that Ansible preflight requires exact canonical casing `pt_PT`/`pt_BR`, whereas application APIs/settings also accept aliases such as `pt`, `por`, `pt-BR`, and `p`).

### Required Secrets Checklist (`.secrets.toml`)
Never commit real secrets to Git. Whether you provide `.secrets.toml` on disk, Kubernetes `Secret`, Helm `--set secrets.*`, or Ansible Vault, you must configure these keys:

```toml
[commons]
# Password matching the [py-phone-caller] user in Asterisk's /etc/asterisk/ari.conf
asterisk_pass = "REPLACE_WITH_ARI_PASSWORD"

[database]
# PostgreSQL password for db_user (default user: py_phone_caller)
db_password = "REPLACE_WITH_POSTGRES_PASSWORD"

[caller_sms]
# Required only when caller_sms_carrier = "twilio" (leave empty "" for on_premise USB GSM or sip_message)
twilio_account_sid = ""
twilio_auth_token = ""

[py_phone_caller_ui]
# Random 32+ character string used to sign Flask session cookies
ui_secret_key = "REPLACE_WITH_RANDOM_SESSION_SECRET"
# Initial bootstrap password for ui_admin_user (default: admin@py-phone-caller.link)
ui_admin_password = "REPLACE_WITH_ADMIN_PASSWORD"
```

---

## 5. Choosing Your TTS Engine & SMS Backend

### Text-to-Speech (`[generate_audio] tts_engine`)
- **`piper_tts`** *(Fastest offline CPU synthesis, default in Docker/K8s/Helm)*: Uses ONNX voice models in `pre_trained_models/piper_tts`. Low RAM (~200 MB), sub-second synthesis on 2 vCPUs.
- **`kokoro_tts`** *(Highest natural quality offline neural TTS)*: Uses `kokoro-v1_0.pth` (~320 MB) + `espeak-ng`. Recommended on hosts with 4+ vCPUs and 8+ GB RAM.
- **`silero_tts` / `facebook_mms`**: Offline PyTorch/HuggingFace multi-language models (`silero_tts` includes `v1.2.0` `num2words` normalization for integers, decimals, and dotted IPv4 addresses via `normalize_numbers_for_silero()`).
- **`aws_polly` / `google_gtts`**: Online cloud synthesis (requires internet access; `aws_polly` requires AWS credentials).

### SMS & Messaging Backend (`[caller_sms] caller_sms_carrier`)
- **`twilio`**: Cloud delivery via Twilio REST API (`twilio_account_sid`, `twilio_auth_token`, `twilio_sms_from`).
- **`on_premise`**: Air-gapped hardware delivery via USB GSM/3G/4G LTE modems (always-UCS-2 UTF-16BE with 70-unit multipart chunking) powered by the native Rust `rust_engine` extension (`sms_rust_backend`). Requires the service user (`py-phone-caller`) to belong to the `dialout` group — see **[Hardware & Field-Kit BOM](../../docs/hardware-and-field-kit-bom.md)** for SIM7600/Quectel `udev` rules.
- **`sip_message`**: Air-gapped RFC 3428 SIP `MESSAGE` delivery to local SIP extensions (`1000`, `sip:`/`pjsip:` URIs) via Asterisk ARI, plus automatic SIP failover when `sms_sip_message_enabled = true` and a dual-channel `oncall` contact has both `sms_phone_number` and a local SIP `phone_number`.
