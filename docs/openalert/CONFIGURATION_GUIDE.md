# OpenAlert Configuration Guide: Multi-Layered Architecture

Development of OpenAlert is supported by a grant from the **Human Rights Foundation (HRF) Bitcoin Development Fund**.

OpenAlert (`openalertd`) features an enterprise-grade, cloud-native configuration engine implemented in Rust using the [`config`](https://docs.rs/config/latest/config/) crate and [`serde`](https://serde.rs/). 

Designed for strict parity with `py-phone-caller`'s Python [Dynaconf](https://www.dynaconf.com/) ecosystem, OpenAlert supports seamless configuration through on-disk **TOML files**, **turnkey deployment profiles**, **12-Factor App environment variables**, and **dynamic web-based hot-reloading**.

---

## 1. Layered Precedence Hierarchy

When `openalertd` launches, it resolves configuration by layering multiple tiers in order of increasing precedence. Values defined in higher layers cleanly override those in lower layers:

```
┌─────────────────────────────────────────────────────────┐
│  Tier 4: Live Web UI & REST API Hot-Reloads (Runtime)   │  (Highest Priority)
├─────────────────────────────────────────────────────────┤
│  Tier 3: Environment Variables (OPENALERT_<SEC>__<KEY>) │  (12-Factor App Overrides)
├─────────────────────────────────────────────────────────┤
│  Tier 2: On-Disk TOML File (or Turnkey Profile)         │  (Static File Configuration)
├─────────────────────────────────────────────────────────┤
│  Tier 1: Built-in Compiled Defaults                     │  (Lowest / Fallback Base)
└─────────────────────────────────────────────────────────┘
```

1. **Compiled Defaults:** Sensible production defaults are built into every subsystem struct (e.g., node name `openalertd-hub`, REST port `8090`, `/sos` portal enabled, TTLs, retries).
2. **TOML Configuration File:** If a file is supplied (default `config/openalertd.toml` or via CLI argument), values in this file overwrite compiled defaults.
3. **Environment Variables:** Any environment variable prefixed with `OPENALERT_` (or alias `OPENALERTD_`) using double underscore `__` for nested sections overrides the corresponding setting from the TOML file.
4. **Runtime In-Process API:** Operators can validate and hot-reload parameters through the authenticated Web UI Mission Control or the REST API (`/api/v1/config`).

---

## 2. Configuration Method 1: TOML Files

The standard deployment method utilizes a TOML file. By default, `openalertd` looks for `config/openalertd.toml` in the working directory:

```bash
# Launch with default config/openalertd.toml
openalertd run

# Launch with an explicit custom TOML file
openalertd run /etc/openalertd/production.toml
```

### Turnkey Deployment Profiles
Pre-tuned profiles are available in `config/profiles/` for specific field deployment topologies:

| Profile | Target Hardware / Topology | Key Characteristics |
| :--- | :--- | :--- |
| [`edge-sensor.toml`](../../src/openalert/config/profiles/edge-sensor.toml) | Solar/Battery Edge Nodes | Minimal footprint, RF LoRa + BLE + `/sos` portal, REST on `127.0.0.1:8091`. |
| [`mesh-repeater.toml`](../../src/openalert/config/profiles/mesh-repeater.toml) | Hilltop Towers / Relay Pods | Bridges RF LoRa clusters to LAN Ethernet / VPN backhaul routers. |
| [`central-gateway.toml`](../../src/openalert/config/profiles/central-gateway.toml) | NOC / Datacenter Servers | Web UI Mission Control, Asterisk telephony egress, Nostr quorum, WireGuard VPN. |

```bash
# Launch using a specific turnkey profile
openalertd config/profiles/central-gateway.toml
```

---

## 3. Configuration Method 2: Dynaconf-Style Environment Variables

For cloud, container, and automated CI/CD deployments, any configuration setting can be overridden using environment variables without modifying files on disk.

### Double Underscore (`__`) Section Mapping
Following the Dynaconf standard used in `py-phone-caller`:
* Prefix: `OPENALERT_` (or `OPENALERTD_`)
* Section delimiter: `__` (double underscore)
* Key name: uppercase field name
* Data types: numbers, booleans (`true`/`false`), strings, and JSON arrays are automatically parsed.

```
TOML Section & Field              Environment Variable Override
─────────────────────             ──────────────────────────────
[daemon] log_level = "info"   ──> OPENALERT_DAEMON__LOG_LEVEL=debug
[rest] listen_port = 8090     ──> OPENALERT_REST__LISTEN_PORT=9099
[rest] enable_cors = true     ──> OPENALERT_REST__ENABLE_CORS=false
[sos] enabled = true          ──> OPENALERT_SOS__ENABLED=true
[sos] path = "/sos"           ──> OPENALERT_SOS__PATH="/emergency"
[sos] captcha_enabled = true  ──> OPENALERT_SOS__CAPTCHA_ENABLED=true
[storage] path = "..."        ──> OPENALERT_STORAGE__PATH="/mnt/data/alerts.db"
[nostr] kind = 30000          ──> OPENALERT_NOSTR__KIND=30001
[bitchat] enabled = false     ──> OPENALERT_BITCHAT__ENABLED=true
[peering] enabled = false     ──> OPENALERT_PEERING__ENABLED=true
```

### Pure Container Execution (Zero Disk Files)
In ephemeral container environments, `openalertd` can operate **without any TOML file mounted**. When no file is present at `config/openalertd.toml`, the daemon cleanly initializes from compiled defaults and injects environment variables:

```bash
export OPENALERT_DAEMON__NAME="cloud-gateway-us-east-1"
export OPENALERT_REST__LISTEN_PORT="8080"
export OPENALERT_STORAGE__PATH=":memory:"
export OPENALERT_ROUTING__DEFAULT_DESTINATIONS='["nostr"]'

openalertd run
```

---

## 4. Container & Orchestration Examples

### Docker CLI
```bash
docker run -d \
  --name openalertd \
  -p 8080:8080 \
  -p 8088:8088 \
  -e OPENALERT_DAEMON__NAME="docker-hub" \
  -e OPENALERT_REST__LISTEN_PORT=8080 \
  -e OPENALERT_DAEMON__LOG_LEVEL=info \
  -e OPENALERT_STORAGE__PATH="/data/openalert.db" \
  -v openalert-data:/data \
  localhost/openalertd:1.2.0
```

### Docker Compose (`docker-compose.yml` & `docker-compose.hardware.yml`)
The repository root provides a ready-to-run `docker-compose.yml` stack along with an optional `docker-compose.hardware.yml` overlay for physical USB GSM, LoRa, and BlueZ BLE passthrough:

```bash
# 1. Software stack (NOC UI :8090, /sos Portal, Nostr Quorum, Embedded Relay :8088, NIP-57 Zaps & py-phone-caller):
docker compose up -d

# 2. With physical hardware passthrough (/dev/ttyUSB2, /dev/ttyACM0, /var/run/dbus, NET_ADMIN/NET_RAW):
docker compose -f docker-compose.yml -f docker-compose.hardware.yml up -d
```

```yaml
services:
  openalertd:
    image: localhost/openalertd:1.2.0
    restart: unless-stopped
    ports:
      - "8090:8090"
      - "8088:8088"
    environment:
      - OPENALERT_DAEMON__NAME=prod-gateway-01
      - OPENALERT_DAEMON__LOG_LEVEL=info
      - OPENALERT_REST__LISTEN_HOST=0.0.0.0
      - OPENALERT_REST__LISTEN_PORT=8090
      - OPENALERT_REST__ENABLE_CORS=true
      - OPENALERT_STORAGE__PATH=/var/lib/openalert/openalert.db
      - OPENALERT_STORAGE__RETENTION_SECONDS=900
      - OPENALERT_DASHBOARD__AUTH__ENABLED=true
      - OPENALERT_DASHBOARD__AUTH__USERNAME=admin
      - OPENALERT_DASHBOARD__AUTH__PASSWORD_HASH=9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08
    volumes:
      - openalert_storage:/var/lib/openalert

volumes:
  openalert_storage:
```

### Kubernetes Pod Manifest (ConfigMap + Secret)
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: openalertd
  namespace: monitoring
spec:
  replicas: 1
  template:
    metadata:
      labels:
        app: openalertd
    spec:
      containers:
        - name: openalertd
          image: localhost/openalertd:1.2.0
          ports:
            - containerPort: 8090
              name: rest-api
            - containerPort: 8088
              name: nostr-relay
          env:
            # Overrides from ConfigMap
            - name: OPENALERT_DAEMON__NAME
              value: "k8s-cluster-router"
            - name: OPENALERT_REST__LISTEN_PORT
              value: "8090"
            - name: OPENALERT_DAEMON__LOG_LEVEL
              value: "info"
            # Overrides from Kubernetes Secret
            - name: OPENALERT_NOSTR__PRIVATE_KEY
              valueFrom:
                secretKeyRef:
                  name: openalert-secrets
                  key: nostr-nsec
            - name: OPENALERT_REST__AUTH__PASSWORD_HASH
              valueFrom:
                secretKeyRef:
                  name: openalert-secrets
                  key: rest-ingress-hash
```

---

## 5. Configuration Method 3: Inbound & Outbound Credential Security

OpenAlert guarantees **Zero Plaintext Secrets in TOML files**:

### Inbound REST, Webhook HMAC/Anti-Replay & TLS Security (`[rest.auth]` & `[rest.tls]`)
Incoming alerts and operator management APIs use **three independent constant-time (`subtle::ConstantTimeEq`) authentication domains** (`[dashboard.auth]`, `[rest.auth]`, `[sos.auth]`) so public/SOS access never leaks admin privileges, while `GET /health` always stays unauthenticated for container liveness probes. Plaintext passwords are never stored on disk (`openalertd hash-password`):

```toml
[rest.auth]
type = "basic"   # or "bearer" (token_hash)
username = "operator"
password_hash = "sha256:9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"

# Optional raw-body HMAC-SHA256 verification & anti-replay guard for inbound webhooks:
# Header: X-OpenAlert-Signature: sha256=<hex> (or X-Hub-Signature-256)
# Replay header: X-OpenAlert-Timestamp: <unix_epoch_seconds> (checked against webhook_max_skew_seconds)
[rest]
webhook_secret = "shared-hmac-secret"
webhook_max_skew_seconds = 60

# Optional native TLS & mutual TLS (mTLS) client certificate verification:
[rest.tls]
enabled = false
cert_path = "/etc/openalertd/tls/server.crt"
key_path = "/etc/openalertd/tls/server.key"
client_ca_path = "/etc/openalertd/tls/ca.crt"
require_client_cert = false
```
Or via environment:
```bash
export OPENALERT_REST__AUTH__TYPE="basic"
export OPENALERT_REST__AUTH__USERNAME="operator"
export OPENALERT_REST__AUTH__PASSWORD_HASH="sha256:9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
```

### Emergency SOS Portal, Offline CAPTCHA & PIN-Gated Nostr Info (`[sos]` & `[sos.auth]`)
Field nodes can expose a simplified Emergency SOS Web Portal (default `/sos`) while keeping the administrative NOC UI isolated behind localhost or `nginx` Port 80 allowlisting (`packaging/wifi-ap/`):

```toml
[sos]
enabled = true
path = "/sos"
title = "OpenAlert Emergency SOS"
default_severity = "critical"
captcha_enabled = true     # 10 min HMAC-SHA256 token TTL, 1024-nonce replay cache
cooldown_seconds = 10
gps_enabled = true
nostr_dm_enabled = true
nostr_pin = ""             # Optional plaintext or "sha256:<hex>" gating /api/v1/sos/nostr-info
zap_enabled = true

[sos.auth]
enabled = false
username = "sos"
password_hash = ""

[nostr.profile]
enabled = true
display_name = "🚨 OpenAlert Emergency Bot"
lud16 = "openalert@getalby.com"

[nostr.zaps]
enabled = true
trusted_provider_pubkeys = []   # Optional LNURL provider BIP-340 pubkey allowlist
min_sats_warning = 21
min_sats_critical = 1000
min_sats_emergency = 10000
mirror_to_embedded_relay = true
notify_oxchat_subscribers = true
```

### Outbound Webhook Egress (`[py_phone_caller.webhooks.auth]`)
Outbound HTTP POST requests dispatched to `py-phone-caller` support dynamic `${ENV_VAR}` secret expansion (point `url` at your `caller_prometheus_webhook` endpoint—typically `http://127.0.0.1:8084/sms_before_call`, `/call_only`, `/call_and_sms`, or `/sms_only`):

```toml
[[py_phone_caller.webhooks]]
url = "http://127.0.0.1:8084/sms_before_call"
priority = 0

[py_phone_caller.webhooks.auth]
type = "basic"
username = "admin"
password = "${CALLER_WEBHOOK_PASSWORD}"
```

### Heterogeneous Peering, LoRa RF Duty-Cycle & 3-Tier Off-Grid Time Sync (`[peering]` & `[peering.time_sync]`)
For off-grid LoRa (`868`/`915 MHz`), LAN, and WireGuard links, `openalertd` frames `postcard` + `XChaCha20-Poly1305` datagrams over **RFC 1055 SLIP** (`END = 0xC0`), enforces a rolling 1-hour **ETSI EN 300 220 1.0%** airtime regulator (`36,000 ms` budget, post-TX silence `99 × T_air`, with life-safety `Critical`/`Emergency` priority bypass), and computes composite distance-vector path cost (`Cost = BaseWeight + min(RTT_ms / 10, 500) + (LossRate × 500) + P_rf`, where `P_rf` penalizes SNR degradation quadratically down to `-12.5 dB`).

Because battery/solar SBCs lack battery-backed RTCs, **`[peering.time_sync]`** provides 3-tier authenticated clock synchronization over LoRa:
1. **Tier 1 (Zero extra TX):** Opportunistic drift estimation (`T_gateway + AirTime/2 - T_local`) piggybacked on packets from an authoritative `time_source = true` gateway.
2. **Tier 2 (Heartbeats & Beacons):** Cold-boot + periodic `TimeSyncReq`/`TimeSyncResp` (`heartbeat_interval_minutes = 10`) and gateway `TimeBeacon` broadcasts (`beacon_interval_minutes = 15`), plus a `1.5–2.5 s` half-duplex turnaround window before `RouteAdv` replies.
3. **Tier 3 (Monotonic Offset & Optional Kernel Step):** Lock-free `AtomicI64` user-space offset + SQLite monotonic floor, with optional `clock_settime` when `step_system_clock = true`.

```toml
[peering]
enabled = true
shared_key = "<32-byte-hex-key>"
clock_skew_tolerance_secs = 300

[peering.time_sync]
enabled = true
time_source = false
heartbeat_interval_minutes = 10
beacon_interval_minutes = 15
step_system_clock = false
```

### Cellular USB GSM SMS Subsystem (`[sms]`)
`openalertd` drives AT serial modems using **always-UCS-2** (`AT+CSCS="UCS2"`, `AT+CSMP=17,167,0,8`) with surrogate-safe **70 UTF-16 code-unit** multipart chunking (`(1/n) ` headers) and non-blocking `try_lock()` SIM slot polling (`AT+CMGL="ALL"` followed by `AT+CMGD=<idx>` cleanup):

```toml
[sms]
enabled = true
port = "auto"   # /dev/ttySMS -> /dev/simcom-at -> /dev/serial/by-id/*if02* -> /dev/ttyUSB2
baud_rate = 115200
poll_interval_secs = 5
ttl_minutes = 1440
recipients = ["+15550100100"]
authorized_senders = ["+15550100100"]
```

At runtime, `openalertd` dynamically resolves `${CALLER_WEBHOOK_PASSWORD}` from the process environment, formats the HTTP `Authorization: Basic ...` header, and POSTs the alert safely.

---

## 6. Configuration Method 4: Dynamic Web UI Mission Control

For bare-metal and VM installations, operators can inspect and modify configuration through the embedded Web Dashboard at `http://<node-ip>:8090/`:

1. **Visual Editing:** Navigate to **Configuration** in the sidebar.
2. **Syntax Validation:** The editor performs automated TOML syntax and schema validation before any write takes place.
3. **Automatic Backups:** Every save generates a timestamped `.bak` copy (e.g. `openalertd.toml.20260926-212000.bak`) preventing accidental misconfigurations.
4. **Zero-Downtime Hot-Reload:** Configuration changes take effect immediately without requiring service restarts.

---

## 7. Configuration Reference Table

| TOML Parameter | Environment Variable Override | Type | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `daemon.name` | `OPENALERT_DAEMON__NAME` | String | `"openalertd-hub"` | Node identity identifier |
| `daemon.log_level` | `OPENALERT_DAEMON__LOG_LEVEL` | String | `"info"` | Tracing level (`trace`, `debug`, `info`, `warn`, `error`) |
| `daemon.logging` | `OPENALERT_DAEMON__LOGGING` | String | `"default"` | Format (`default` with timestamps or `systemd` journald mode) |
| `rest.listen_host` | `OPENALERT_REST__LISTEN_HOST` | String | `"0.0.0.0"` | Network interface to bind HTTP listeners |
| `rest.listen_port` | `OPENALERT_REST__LISTEN_PORT` | u16 | `8090` | Ingress HTTP port |
| `rest.enable_cors` | `OPENALERT_REST__ENABLE_CORS` | Bool | `true` | Cross-Origin Resource Sharing |
| `rest.webhook_secret` | `OPENALERT_REST__WEBHOOK_SECRET` | String | `None` | HMAC-SHA256 inbound signature secret |
| `rest.webhook_max_skew_seconds` | `OPENALERT_REST__WEBHOOK_MAX_SKEW_SECONDS` | u64 | `60` | Replay rejection window for `X-OpenAlert-Timestamp` |
| `sos.enabled` | `OPENALERT_SOS__ENABLED` | Bool | `true` | Simplified Emergency SOS web portal |
| `sos.path` | `OPENALERT_SOS__PATH` | String | `"/sos"` | Configurable URL path for the SOS portal |
| `sos.title` | `OPENALERT_SOS__TITLE` | String | `"OpenAlert Emergency SOS"` | Custom header title on SOS interface |
| `sos.default_severity` | `OPENALERT_SOS__DEFAULT_SEVERITY` | String | `"critical"` | Default severity for SOS alerts |
| `sos.captcha_enabled` | `OPENALERT_SOS__CAPTCHA_ENABLED` | Bool | `true` | Offline 4-digit SVG visual CAPTCHA |
| `sos.cooldown_seconds` | `OPENALERT_SOS__COOLDOWN_SECONDS` | u64 | `10` | Minimum cooldown between SOS submissions |
| `sos.gps_enabled` | `OPENALERT_SOS__GPS_ENABLED` | Bool | `true` | One-tap browser GPS coordinates button on `/sos` |
| `sos.nostr_pin` | `OPENALERT_SOS__NOSTR_PIN` | String | `""` | Optional PIN (or `sha256:`) guarding `/api/v1/sos/nostr-info` |
| `sos.zap_enabled` | `OPENALERT_SOS__ZAP_ENABLED` | Bool | `false` | NIP-57 Lightning Zap invoice & QR generator on `/sos` |
| `sos.auth.enabled` | `OPENALERT_SOS__AUTH__ENABLED` | Bool | `false` | Optional HTTP Basic Auth for `/sos` |
| `storage.path` | `OPENALERT_STORAGE__PATH` | String | `"data/openalert.db"` | Path to SQLite database (`:memory:` for ephemeral RAM) |
| `storage.retention_seconds` | `OPENALERT_STORAGE__RETENTION_SECONDS` | u64 | `900` | Sliding window alert retention in seconds |
| `routing.default_destinations` | `OPENALERT_ROUTING__DEFAULT_DESTINATIONS` | Array | `["nostr"]` | Default destinations (`nostr`, `webhook` [alias `py_phone_caller`], `bitchat`, `peering`, `sms`) |
| `routing.dedup_cache_size` | `OPENALERT_ROUTING__DEDUP_CACHE_SIZE` | usize | `1000` | Max alert signatures in LRU cache |
| `routing.dedup_ttl_seconds` | `OPENALERT_ROUTING__DEDUP_TTL_SECONDS` | u64 | `3600` | De-duplication time window |
| `nostr.kind` | `OPENALERT_NOSTR__KIND` | u64 | `30000` | Default event kind |
| `nostr.alert_ttl_seconds` | `OPENALERT_NOSTR__ALERT_TTL_SECONDS` | u64 | `3600` | NIP-40 alert expiration window |
| `nostr.profile.lud16` | `OPENALERT_NOSTR__PROFILE__LUD16` | String | `None` | Lightning Address (`user@domain`) for NIP-57 Zaps |
| `nostr.zaps.enabled` | `OPENALERT_NOSTR__ZAPS__ENABLED` | Bool | `false` | 6-stage `Kind 9735` NIP-57 Zap Receipt verifier |
| `nostr.zaps.min_sats_warning` | `OPENALERT_NOSTR__ZAPS__MIN_SATS_WARNING` | u64 | `21` | Minimum satoshis for `Warning` Zap alert (anti-spam) |
| `nostr.zaps.min_sats_critical` | `OPENALERT_NOSTR__ZAPS__MIN_SATS_CRITICAL` | u64 | `1000` | Minimum satoshis for `Critical` Zap alert |
| `nostr.zaps.min_sats_emergency` | `OPENALERT_NOSTR__ZAPS__MIN_SATS_EMERGENCY` | u64 | `10000` | Minimum satoshis for `Emergency` Zap alert |
| `nostr.zaps.mirror_to_embedded_relay` | `OPENALERT_NOSTR__ZAPS__MIRROR_TO_EMBEDDED_RELAY` | Bool | `true` | Mirror verified `Kind 9735` receipts to `:8088` relay |
| `nostr.zaps.notify_oxchat_subscribers` | `OPENALERT_NOSTR__ZAPS__NOTIFY_OXCHAT_SUBSCRIBERS` | Bool | `true` | Dispatch NIP-17 Gift Wrap DMs on verified Zaps |
| `nostr.relay_server.enabled` | `OPENALERT_NOSTR__RELAY_SERVER__ENABLED` | Bool | `false` | Embedded micro-relay server |
| `nostr.relay_server.bind_address`| `OPENALERT_NOSTR__RELAY_SERVER__BIND_ADDRESS` | String | `"0.0.0.0:8088"` | Embedded relay bind socket |
| `bitchat.enabled` | `OPENALERT_BITCHAT__ENABLED` | Bool | `false` | BitChat BLE mesh engine |
| `peering.enabled` | `OPENALERT_PEERING__ENABLED` | Bool | `false` | Heterogeneous peering engine |
| `sms.enabled` | `OPENALERT_SMS__ENABLED` | Bool | `false` | Cellular SMS gateway subsystem |
| `dashboard.auth.enabled` | `OPENALERT_DASHBOARD__AUTH__ENABLED` | Bool | `false` | Web Dashboard authentication |

---

## 8. CLI Configuration Validation

Before restarting or applying configurations to production clusters, validate syntax and directories:

```bash
# Validate TOML file syntax and profile settings
openalertd check-config config/openalertd.toml

# Generate secure password hash for auth configurations
openalertd hash-password "MyMasterPassword"
```

---

## See Also

- **[OpenAlert Architecture Overview](README.md)** · **[NIP-ALERT Specification](NIP-ALERT.md)**
- **[Hardware Compatibility & Field-Kit BOM (`udev` rules)](../hardware-and-field-kit-bom.md)** · **[Day-2 SRE Runbook & Watchdog](../sre-day2-operations-and-watchdog.md)**
- **[Interactive OpenAPI 3.0 Explorer (`24` `openalertd` ops)](../api-explorer.md)**
- **Deployment Pillars:** **[02. Native Ansible](../../deploy/docs/02-ansible-deployment.md)** · **[03. Docker Compose](../../deploy/docs/03-docker-compose-deployment.md)** · **[04. Kubernetes & Helm](../../deploy/docs/04-kubernetes-and-helm-deployment.md)** · **[05. Linux `.deb`/`.rpm`](../../deploy/docs/05-linux-deb-rpm-deployment.md)** · **[09. ARM64 & Air-Gapped Appliance](../../deploy/docs/09-arm64-appliance-and-airgapped-deployment.md)**
