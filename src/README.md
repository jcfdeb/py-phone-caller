# 🚀 py-phone-caller Source Code

Welcome to the **py-phone-caller** microservices architecture—a production-ready emergency alert and notification platform built with Python, Asterisk PBX, and modern cloud-native technologies.

---

## 📐 Architecture Overview

The `src/` directory contains **11 Python microservices**, the shared **`py-phone-caller-utils`** library (with the native **`sms_rust_backend`** crate), and the decentralized **`openalert` (`openalertd`)** Rust mesh router. Each service is independently deployable via Docker/Podman or runs as a systemd unit, communicating through REST APIs and Redis/Valkey message queues.

```
┌─────────────────────────────────────────────────────────────────┐
│                    Emergency Alert Flow                         │
├─────────────────────────────────────────────────────────────────┤
│                                                                 │
│  Trigger (Prometheus/UI/API)                                    │
│         │                                                       │
│         ▼                                                       │
│  ┌──────────────────┐      ┌──────────────────┐                 │
│  │ caller_scheduler │◄─────┤ Celery Worker    │                 │
│  │   (Future)       │      │   (Background)   │                 │
│  └────────┬─────────┘      └──────────────────┘                 │
│           │                                                     │
│           ▼                                                     │
│  ┌──────────────────┐                                           │
│  │ asterisk_caller  │──────► Asterisk PBX ──► Phone Network     │
│  │  (Initiate Call) │                                           │
│  └────────┬─────────┘                                           │
│           │                                                     │
│           ▼                                                     │
│  ┌──────────────────────┐                                       │
│  │ asterisk_ws_monitor  │◄─── WebSocket Events                  │
│  │   (Call Lifecycle)   │                                       │
│  └────────┬─────────────┘                                       │
│           │                                                     │
│           ▼                                                     │
│  ┌──────────────────┐      ┌──────────────────┐                 │
│  │ generate_audio   │      │ caller_register  │                 │
│  │   (TTS Engine)   │      │   (Call History) │                 │
│  └──────────────────┘      └──────────────────┘                 │
│           │                          │                          │
│           ▼                          ▼                          │
│  ┌──────────────────────────────────────────┐                   │
│  │      asterisk_recaller (Retry Logic)     │                   │
│  └──────────────────────────────────────────┘                   │
│                                                                 │
└─────────────────────────────────────────────────────────────────┘
```

---

## 🧩 Microservices

### Call Management & Asterisk Integration

#### **asterisk_caller**
> **Outbound Call Orchestrator**

HTTP service that places phone calls through Asterisk ARI, manages call queues, and plays generated audio on active channels.

- **Port:** `8081`
- **Key Responsibilities:**
  - Place immediate or queued calls (`basic` or `advanced` call flows + 12 localized `dialplan_lang` prompts)
  - Expose live Asterisk ARI channel liveness (`GET /active_channels`) for active-leg retry protection
  - Register calls with `caller_register`
  - Fetch and play TTS audio from `generate_audio`
  - Resolve on-call contacts via `caller_address_book`

📄 [Learn more](asterisk_caller/README.md)

---

#### **asterisk_recaller**
> **Intelligent Retry & Escalation Engine**

Background worker that retries failed or unacknowledged calls and escalates to backup contacts when the primary call window expires.

- **Key Responsibilities:**
  - Query database for retry candidates
  - Enforce retry windows and backoff timing
  - Trigger calls via `asterisk_caller`
  - Escalate to on-call backup contacts

📄 [Learn more](asterisk_recaller/README.md)

---

#### **asterisk_ws_monitor**
> **Real-Time Event Listener**

WebSocket client for Asterisk ARI events. Reacts to call lifecycle events, requests audio generation, and triggers playback on active channels.

- **Key Responsibilities:**
  - Connect to Asterisk ARI WebSocket
  - Fetch message data from `caller_register`
  - Request `generate_audio` to create audio on-demand
  - Trigger playback and log events to database

📄 [Learn more](asterisk_ws_monitor/README.md)

---

### Core Services

#### **caller_register**
> **Call Registry & Persistence**

HTTP service that stores call attempts, message payloads, and call status (acknowledged, heard, retry count).

- **Port:** `8083`
- **Key Responsibilities:**
  - Register new calls and link to voice messages
  - Track acknowledgement and retry status
  - Store scheduled call metadata
  - Initialize and migrate database schema (Piccolo ORM)

📄 [Learn more](caller_register/README.md)

---

#### **generate_audio**
> **Text-to-Speech Engine**

HTTP service that converts text messages into audio files using multiple TTS engines.

- **Port:** `8082`
- **Supported TTS Engines:**
  - **Kokoro TTS** _(Offline-capable, 82M neural)_
  - **Silero TTS** _(Offline-capable, PyTorch V3 compact multilingual)_
  - **Piper TTS** _(Offline-capable, ONNX)_
  - **Facebook MMS** _(Offline-capable, 1,000+ languages)_
  - **AWS Polly** _(AWS Cloud Text-to-Speech)_
  - **gTTS** _(Google Cloud Text-to-Speech)_
- **Key Responsibilities:**
  - Generate `.wav` audio for call messages
  - Serve audio readiness checks
  - Cache generated audio files

📄 [Learn more](generate_audio/README.md)

---

#### **caller_scheduler**
> **Celery-Powered Scheduling**

HTTP service that schedules future calls using Celery tasks backed by Redis.

- **Port:** `8086`
- **Key Responsibilities:**
  - Accept schedule requests with target datetime
  - Convert local time to UTC
  - Enqueue Celery tasks for delayed execution
  - Return scheduling status to caller

📄 [Learn more](caller_scheduler/README.md)

---

#### **caller_address_book**
> **Contact & On-Call Management**

HTTP service for managing contacts and on-call rotations used by call and recall flows.

- **Port:** `8087`
- **Key Responsibilities:**
  - CRUD operations for contacts
  - Fetch active on-call contact
  - Import/export contacts in CSV format
  - Initialize and migrate database schema (Piccolo ORM)

📄 [Learn more](caller_address_book/README.md)

---

### Communication Services

#### **caller_sms**
> **SMS & RFC 3428 SIP `MESSAGE` Gateway (USB GSM, Twilio & Asterisk SIP)**

HTTP service for sending and tracking SMS / SIP text notifications. Supports **Twilio**, an on-premise **USB GSM/LTE modem** backend powered by **`sms_rust_backend` (`rust_engine`)** using always-UCS-2 (`70` UTF-16 code units/segment), and **Asterisk PJSIP RFC 3428 SIP `MESSAGE`** (`sip_message`).

- **Port:** `8085`
- **Backends:**
  - **On-Premise (`on_premise`)**: USB GSM/LTE modems (SimTech SIM7600E-H, D-Link DWM-222 verified via persistent `/dev/serial/by-id/...` — see [`docs/hardware-and-field-kit-bom.md`](../docs/hardware-and-field-kit-bom.md))
  - **Twilio (`twilio`)**: Cloud-based SMS via API
  - **Asterisk SIP `MESSAGE` (`sip_message`)**: Zero-cost LAN/SIP softphone text delivery via Asterisk ARI (plus optional failover `sip_message_fallback`)
- **Key Responsibilities:**
  - Expose `/send_sms`, `/get_sms`, and `/sms/inbound` APIs
  - Resolve `phone=oncall` with dual-channel `sms_phone_number` / `phone_number`
  - Handle async dispatch, retries, and PostgreSQL audit persistence

📄 [Learn more](caller_sms/README.md)

---

### Integration & UI

#### **caller_prometheus_webhook**
> **Alertmanager Integration**

Prometheus Alertmanager-compatible webhook that turns alerts into phone calls and SMS notifications.

- **Port:** `8084`
- **Notification Workflows:**
  - Call-only
  - SMS-only
  - SMS-before-call
  - Call-and-SMS (parallel)
- **Key Responsibilities:**
  - Accept Alertmanager payloads
  - Dispatch notifications via `asterisk_caller` and `caller_sms`
  - Use asyncio queues to throttle requests

📄 [Learn more](caller_prometheus_webhook/README.md)

---

#### **py_phone_caller_ui**
> **Web Dashboard**

Flask web UI for managing calls, schedules, users, WebSocket events, and the address book.

- **Port:** `5000`
- **Features:**
  - Login-protected pages
  - Call history and status views
  - Schedule management
  - User and contact management
  - WebSocket event logs
- **Structure:**
  - `app.py`: Flask app and blueprint wiring
  - `templates/` and `static/`: HTML, CSS, JavaScript
  - Feature blueprints: `calls`, `schedule_call`, `users`, `ws_events`, `address_book`

📄 [Learn more](py_phone_caller_ui/README.md)

---

#### **celery_worker**
> **Background Task Processor**

Celery worker that processes scheduled calls and priority tasks from the Redis/Valkey queue (`telephony.p0`, `telephony.p2`, `telephony.dlq`, and `celery`).

- **Key Responsibilities:**
  - Process scheduled call tasks with `call_flow` / `lang` propagation
  - Execute background jobs and persist failures to `dead_letter_queue`
  - Integrate with `caller_register`, `asterisk_caller`, and `caller_scheduler`

📄 [Learn more](celery_worker/README.md)

---

### Decentralized Mesh & Off-Grid Ingress

#### **openalert (`openalertd`)**
> **Rust Mesh Router, `/sos` Captive Portal & Nostr Bridge (`NIP-ALERT`)**

Pure-Rust, zero-external-dependency daemon that bridges off-grid **LoRa 868/915 MHz RF**, **BitChat BLE Mesh** (`Noise_XX`), **`/sos` Wi-Fi Captive Portals** (offline SVG CAPTCHA + NIP-57 Lightning Zaps), GSM AT SMS, and **Nostr (`Kind 30000` & 0xChat NIP-17 E2EE C2)** directly into `caller_prometheus_webhook` or remote peer links.

- **Port:** `8090` (REST/Dashboard/`/sos`), optional Embedded Micro-Relay `:8088` (move to `:8089` or disable if co-located with Asterisk ARI)
- **Storage:** Embedded SQLite spool & SMS journal

📄 [Learn more](openalert/README.md) · 📖 [OpenAlert Manual](../docs/openalert/README.md)

---

### Shared Library

#### **py-phone-caller-utils**
> **Common Utilities & Extensions**

Shared Python library providing configuration, database access, telemetry, TTS helpers, and SMS integrations used across all services.

- **Modules:**
  - `config`: Dynaconf-based settings loader
  - `py_phone_caller_db`: Piccolo ORM models and query helpers
  - `py_phone_caller_voices`: TTS engine wrappers
  - `sms`: SMS integrations + **Rust modem engine**
  - `tasks`: Celery task helpers
  - `telemetry`: OpenTelemetry setup and instrumentation

📄 [Learn more](py-phone-caller-utils/README.md)

---

## 🔧 Configuration

All services use a unified configuration system powered by **Dynaconf**. Local development can still read configuration files from `config/`:

- **`settings.toml`**: Main configuration file
- **`.secrets.toml`**: Sensitive credentials (not committed to Git)

### Environment Variables
For local development, services can use these environment variables to locate configuration:

```bash
export CALLER_CONFIG_DIR=src/config
# OR
export CALLER_CONFIG=/path/to/settings.toml
```

For container deployments, prefer generated Dynaconf env files instead of copying configuration into images:

```bash
uv run python assets/scripts/config/toml_to_dynaconf_env.py \
  --input src/config/settings.toml \
  --output deploy/compose/env/py-phone-caller.env

uv run python assets/scripts/config/toml_to_dynaconf_env.py \
  --ignore-missing \
  --input src/config/.secrets.toml \
  --output deploy/compose/env/py-phone-caller.secrets.env
```

The generated files contain `DYNACONF_SECTION__KEY` variables and are consumed by Docker Compose through `env_file`.

---

## 🚀 Running Services

> **Centralized Deployment Guides**: See **[`deploy/docs/README.md`](../deploy/docs/README.md)** for step-by-step installation guides across Ansible, Docker Compose, Kubernetes/Helm, DEB/RPM, and PyPI/systemd.

### Option 1: Docker Compose (Recommended)
See **[`deploy/docs/03-docker-compose-deployment.md`](../deploy/docs/03-docker-compose-deployment.md)** (and [`deploy/compose/README.md`](../deploy/compose/README.md)) for Docker deployment.

### Option 2: Local Development
Each service can be run locally with:

```bash
export CALLER_CONFIG=src/config/settings.toml
uv run python -m <service_name>.<service_name>
```

**Example:**
```bash
uv run python -m asterisk_caller.asterisk_caller
```

### Option 3: Ansible Deployment
See **[`deploy/docs/02-ansible-deployment.md`](../deploy/docs/02-ansible-deployment.md)** (and [`deploy/ansible/README.md`](../deploy/ansible/README.md)) for production deployment.

---

## 🏗️ Building Docker Images

Build all images at once:

```bash
CONTAINER_ENGINE=docker IMAGE_REGISTRY=localhost IMAGE_TAG=1.2.1 ./src/build_all_images.sh
```

Or build individual services:

```bash
podman build -t localhost/asterisk_caller:1.2.1 -f src/asterisk_caller/Dockerfile .
```

---

## 📊 Service Ports Reference

| Service | Port | Protocol | Description |
| --- | --- | --- | --- |
| `asterisk_caller` | 8081 | HTTP | Place calls |
| `generate_audio` | 8082 | HTTP | TTS audio generation |
| `caller_register` | 8083 | HTTP | Call registry |
| `caller_prometheus_webhook` | 8084 | HTTP | Prometheus webhooks |
| `caller_sms` | 8085 | HTTP | SMS gateway |
| `caller_scheduler` | 8086 | HTTP | Schedule calls |
| `caller_address_book` | 8087 | HTTP | Contact management |
| `py_phone_caller_ui` | 5000 | HTTP | Web UI |
| `openalertd` | 8090 | HTTP | OpenAlert REST API & Dashboard |

---

## 🗄️ Infrastructure Dependencies

### Required External Services
- **Asterisk PBX**: v18/20/22+ with ARI enabled
- **PostgreSQL**: 16/17+ (Database)
- **Redis / Valkey**: 7/8+ (Message queue & Celery backend)

### Optional Services
- **Prometheus + Alertmanager**: For alert-triggered calls
- **OpenTelemetry Collector**: For distributed tracing
- **Caddy**: Reverse proxy with automatic HTTPS

---

## 🛠️ Development Setup

### Prerequisites
- **Python**: 3.14.x, managed by `uv`
- **uv**: For workspace dependency management and lockfile-based installs
- **Rust**: 1.85+ (for `sms_rust_backend` SMS modem engine and `openalertd`)
- **Maturin**: For building the `sms_rust_backend` PyO3 extension (`task verify:build:sms-rust`)

### Install Dependencies

```bash
# From the repository root, install all workspace packages and dev tools
uv sync --all-packages --group dev

# Production-only install without test/lint tooling
uv sync --all-packages --no-dev
```

### Build Rust Extensions

```bash
cd src/py-phone-caller-utils
PYO3_USE_ABI3_FORWARD_COMPATIBILITY=1 uv run maturin develop --manifest-path py_phone_caller_utils/sms/rust_engine/Cargo.toml
```

---

## 📦 Deployment

### Production Deployment (Ansible)
Use the modular native Ansible installer for bare-metal / VM production deployments:

```bash
cd deploy/ansible
export ANSIBLE_CONFIG="$PWD/ansible.cfg"
ansible-playbook -i /path/to/hosts.yml site.yml
```

See **[`deploy/docs/02-ansible-deployment.md`](../deploy/docs/02-ansible-deployment.md)** for detailed step-by-step instructions.

### Docker Compose Deployment
For containerized deployments:

```bash
cd deploy/compose
docker compose up -d
```

See **[`deploy/docs/03-docker-compose-deployment.md`](../deploy/docs/03-docker-compose-deployment.md)** for configuration options.

---

## 🔐 Security Notes

- **Credentials**: Never commit `.secrets.toml` to Git
- **Vault**: Use Ansible Vault for production secrets
- **Firewall**: Only expose the reverse proxy / Edge Gateway (`:80` / `:443`, or `:5000` behind authentication on a trusted LAN); keep internal microservice ports (`8081`–`8087` and `8090`) bound strictly to loopback or isolated private networks
- **HTTPS**: Use Caddy or APISIX/Apache for SSL termination in production
- **User Permissions**: Services run as unprivileged `py-phone-caller` (and `openalert`) user

---

## 📚 Additional Resources

- **Main Project README**: [`../README.md`](../README.md)
- **Master Documentation Library**: [`../docs/README.md`](../docs/README.md)
- **Architecture & Call Flows**: [`../docs/architecture-and-call-flows.md`](../docs/architecture-and-call-flows.md)
- **Services & Endpoints Reference**: [`../docs/services-and-endpoints.md`](../docs/services-and-endpoints.md)
- **Day-2 SRE Runbook & Watchdog**: [`../docs/sre-day2-operations-and-watchdog.md`](../docs/sre-day2-operations-and-watchdog.md)
- **Deployment Documentation Hub**: [`../deploy/docs/README.md`](../deploy/docs/README.md)
- **Ansible Deployment Guide**: [`../deploy/docs/02-ansible-deployment.md`](../deploy/docs/02-ansible-deployment.md)
- **Docker Compose Guide**: [`../deploy/docs/03-docker-compose-deployment.md`](../deploy/docs/03-docker-compose-deployment.md)
- **Kubernetes & Helm Guide**: [`../deploy/docs/04-kubernetes-and-helm-deployment.md`](../deploy/docs/04-kubernetes-and-helm-deployment.md)
- **Native DEB & RPM Guide**: [`../deploy/docs/05-linux-deb-rpm-deployment.md`](../deploy/docs/05-linux-deb-rpm-deployment.md)

---

## 🧪 Testing

### Health Checks
Each service exposes a `/health` endpoint:

```bash
curl http://localhost:8083/health  # caller_register
curl http://localhost:8082/health  # generate_audio
curl http://localhost:8085/health  # caller_sms
# ... etc
```

### End-to-End Test

```bash
# Test emergency call flow
curl -X POST http://localhost:8081/place_call \
  -H "Content-Type: application/json" \
  -d '{
    "phone": "+1234567890",
    "message": "Test emergency alert"
  }'

# Check service health
curl http://localhost:8083/health | jq
```

---

## 🤝 Contributing

Contributions are welcome! Each service is independently maintained and can be improved separately.

1. Make changes to individual services
2. Run tests locally
3. Build Docker images to verify
4. Submit pull requests with detailed descriptions

---

**Maintained by:** py-phone-caller team
**License:** Check main project repository
**Python Version:** 3.14.x
**Architecture:** Cloud-Native Microservices
