# Asterisk PBX Configuration & Examples (Native Linux)

This guide shares the complete, production-tested **Asterisk PBX (18 / 20 / 21 / 22)** configuration used by **py-phone-caller** so Open Source operators can deploy, customize, or integrate their own standalone Asterisk server on any Linux distribution.

All secret values in the examples below use the placeholder `<PASSWORD>` (and `<SIP_USERNAME>` / `<SIP_CONTACT_USER>` for trunk accounts). Replace them with strong, unique credentials stored in `.secrets.toml`, Kubernetes `Secret` manifests, or Ansible Vault.

> [!TIP]
> **Using FreePBX GUI or Automated Ansible Instead?**
> - For visual GUI screenshots on **FreePBX**, see the companion [FreePBX & Asterisk GUI Setup Guide](freepbx-asterisk-setup-guide.md).
> - For fully automated, idempotent Asterisk 22 provisioning on **Debian 13**, **Ubuntu 26.04 LTS**, **Rocky Linux 10**, and **AlmaLinux 10**, see [02. Native Ansible Deployment](../deploy/docs/02-ansible-deployment.md) and the [Asterisk Package Providers Reference](../deploy/ansible/docs/asterisk-provider.md).

---

## Table of Contents

1. [How py-phone-caller Interacts with Asterisk](#1-how-py-phone-caller-interacts-with-asterisk)
2. [Validated Asterisk Releases & Linux Package Providers](#2-validated-asterisk-releases--linux-package-providers)
3. [Non-Destructive Partial `#include` File Layout](#3-non-destructive-partial-include-file-layout)
4. [Complete `/etc/asterisk/` Configuration Examples](#4-complete-etcasterisk-configuration-examples)
    - [4.1 Built-in HTTP & WebSocket Server (`http.conf`)](#41-built-in-http--websocket-server-httpconf)
    - [4.2 Asterisk REST Interface (`ari.conf` & `ari_py_phone_caller.conf`)](#42-asterisk-rest-interface-ariconf--ari_py_phone_callerconf)
    - [4.3 PJSIP Transport, VoIP Trunk & Local Extensions (`pjsip_py_phone_caller.conf`)](#43-pjsip-transport-voip-trunk--local-extensions-pjsip_py_phone_callerconf)
    - [4.4 Dual-Mode Stasis, TTS Playback & DTMF Dialplan (`extensions_py_phone_caller.conf`)](#44-dual-mode-stasis-tts-playback--dtmf-dialplan-extensions_py_phone_callerconf)
    - [4.5 Optional Private IAX2 Extension (`iax.conf` & `iax_py_phone_caller.conf`)](#45-optional-private-iax2-extension-iaxconf--iax_py_phone_callerconf)
    - [4.6 Required Modules & Hardened Allowlist (`modules.conf`)](#46-required-modules--hardened-allowlist-modulesconf)
5. [Audio Prompts, Codec Format & SELinux Policies](#5-audio-prompts-codec-format--selinux-policies)
6. [Matching `py-phone-caller` Configuration (`settings.toml` & `.secrets.toml`)](#6-matching-py-phone-caller-configuration-settingstoml--secretstoml)
7. [CLI Verification, Softphone Testing & Troubleshooting](#7-cli-verification-softphone-testing--troubleshooting)

---

## 1. How `py-phone-caller` Interacts with Asterisk

Understanding the exact runtime handshake between the Python microservices and Asterisk makes troubleshooting effortless:

```mermaid
sequenceDiagram
    participant Caller as "asterisk_caller (:8081)"
    participant WS as "asterisk_ws_monitor"
    participant TTS as "generate_audio (:8082)"
    participant Reg as "caller_register (:8083)"
    participant PBX as "Asterisk PBX (:8088 ARI / :5060 SIP)"
    participant Phone as "On-Call Phone / Softphone"

    Caller->>PBX: 1. POST /ari/channels (endpoint, context=py-phone-caller, exten=3216, vars: PPC_DIALPLAN_LANG / PPC_CALL_FLOW)
    Caller->>Reg: 2. POST /register_call (asterisk_chan, phone, message, lang, dialplan_lang)
    PBX->>Phone: 3. SIP INVITE (rings callee)
    Phone-->>PBX: 4. 200 OK (callee answers)
    Note over PBX: Dialplan sets CHANNEL(language)=DIALPLAN_LANG,<br/>plays greeting-message, enters Stasis(py-phone-caller)
    PBX-->>WS: 5. WebSocket StasisStart event (state="Up")
    WS->>Reg: 6. GET /msg?asterisk_chan=<id>
    WS->>TTS: 7. POST /make_audio (8000 Hz WAV synthesis)
    WS->>Caller: 8. POST /play (asterisk_chan, msg_chk_sum)
    Caller->>PBX: 9. POST /ari/channels/<id>/play?media=sound:http://<app-host>:8082/audio/<hash>.wav
    PBX->>TTS: 10. HTTP GET /audio/<hash>.wav (via res_curl)
    PBX->>Phone: 12. Streams synthesized alert WAV audio
    Caller->>PBX: 13. POST /ari/channels/<id>/continue (hand back to dialplan after playback)
    PBX->>Reg: 14. Dialplan CURL GET /heard?asterisk_chan=<id>
    PBX->>Phone: 15. Read(get,press-4-for-acknowledgement&beep,1,,,5) or Read(get,acknowledgement-extended&beep,1,,,5)
    Phone->>PBX: 16. Callee presses DTMF "4" (ACK), "5" (Repeat), or "6" (Escalate) — barge-in accepted immediately during prompt, beep, or 5s wait
    PBX->>Reg: 17. Dialplan CURL GET /ack (matches any leg in calls.asterisk_channels) or /escalate (fresh cycle on next responder)
    PBX->>Phone: 18. Plays localized goodbye-message and hangs up
```

In addition to voice calls, **`asterisk_caller` (`:8081`)** exposes **`GET /active_channels`** (and **`GET /active_channels?channel_id=<id>`**) proxying Asterisk ARI `GET /ari/channels[/{id}]` so `asterisk_recaller` skips retries while an earlier call leg is still live, and **`caller_sms` (`:8085`)** can dispatch instant **RFC 3428 SIP `MESSAGE`** text alerts to local PJSIP extensions (such as `1000` or `2500`) via `PUT /ari/endpoints/PJSIP/<exten>/sendMessage`.

---

## 2. Validated Asterisk Releases & Linux Package Providers

`py-phone-caller` works with standard **Asterisk 18, 20, 21, and 22** installations. Across our automated compliance matrix, the following native Linux package providers are continuously validated:

| Platform | Provider Route | Validated Package Version | Notes |
| :--- | :--- | :--- | :--- |
| **Ubuntu 26.04 LTS** (`x86_64` / `arm64`) | Official `ubuntu/universe` APT (`distro`) | `1:22.5.2~dfsg+~cs6.15.60671435-1` | Enable `universe` repository; includes `asterisk` and `asterisk-core-sounds-en-wav`. |
| **Debian 13 (`trixie`)** (`x86_64` / `arm64`) | Signed AllStarLink APT (`allstarlink`) | `2:22.10.1+asl3-3.10.8-1.deb13` | Debian 13 lacks an official `asterisk` package in `main`; install `asl3-asterisk` with radio/`app_rpt` modules disabled via `autoload=no`. |
| **Rocky Linux 10 & AlmaLinux 10** (`x86_64`) | Signed Tucny EL10 RPM (`tucny`) | **`22.9.0-1.el10`** (`sounds` `1.6.1-1.el10`) | Runs with **SELinux Enforcing**. Pin `22.9.0-1.el10` (avoid upstream `22.10.1`–`22.12.0` EL10 builds due to an upstream `stasis_app_claim_channel` symbol mismatch in `res_ari_events.so`). |
| **External Asterisk / FreePBX** | Existing PBX (`stack_deploy_asterisk: false`) | Asterisk `18+` / `20 LTS` / `22 LTS` | Connect over LAN/VPN via HTTP/HTTPS ARI (`:8088` / `:8089`). |

---

## 3. Non-Destructive Partial `#include` File Layout

Instead of overwriting distribution-supplied files in `/etc/asterisk/`, we isolate all `py-phone-caller` settings in dedicated `0640` (`asterisk:asterisk`) partial files and append `#include` directives to the base files:

```text
/etc/asterisk/
├── http.conf                         # Built-in HTTP/WebSocket listener (:8088)
├── ari.conf                          # Base ARI settings + #include ari_py_phone_caller.conf
├── ari_py_phone_caller.conf          # Dedicated [py-phone-caller] ARI user (0640)
├── pjsip.conf                        # Base PJSIP config + #include pjsip_py_phone_caller.conf
├── pjsip_py_phone_caller.conf        # UDP transport, SIP trunk & local extensions (0640)
├── extensions.conf                   # Base dialplan + #include extensions_py_phone_caller.conf
├── extensions_py_phone_caller.conf   # [py-phone-caller] Dual-mode Stasis & DTMF (4/5/6) dialplan (0640)
├── iax.conf                          # Base IAX2 config + #include iax_py_phone_caller.conf (optional)
├── iax_py_phone_caller.conf          # Optional private IAX2 extension (0640)
└── modules.conf                      # Disables legacy chan_sip.so; loads PJSIP, Stasis, ARI & CURL
```

Ensure strict ownership and permissions so SIP and ARI credentials are never world-readable:

```bash
sudo chown root:asterisk /etc/asterisk/*_py_phone_caller.conf /etc/asterisk/ari.conf /etc/asterisk/http.conf
sudo chmod 0640 /etc/asterisk/*_py_phone_caller.conf /etc/asterisk/ari.conf /etc/asterisk/http.conf
```

---

## 4. Complete `/etc/asterisk/` Configuration Examples

### 4.1 Built-in HTTP & WebSocket Server (`http.conf`)

Asterisk's built-in HTTP server powers both the REST API (`/ari/channels`, `/ari/endpoints/...`) and the Stasis WebSocket stream (`/ari/events`).

Edit `/etc/asterisk/http.conf`:

```ini
[general]
enabled = yes
; Use 127.0.0.1 when Asterisk and py-phone-caller run on the same host.
; Use your private LAN/management IP (or 0.0.0.0 behind a host firewall) when
; py-phone-caller runs in Docker, Kubernetes, or on a separate application VM.
bindaddr = 127.0.0.1
bindport = 8088
prefix =

; Optional native TLS listener (sets asterisk_http_scheme = "https", port 8089):
; tlsenable = yes
; tlsbindaddr = 0.0.0.0:8089
; tlscertfile = /etc/asterisk/keys/asterisk.pem
; tlsprivatekey = /etc/asterisk/keys/asterisk.key
```

---

### 4.2 Asterisk REST Interface (`ari.conf` & `ari_py_phone_caller.conf`)

Ensure `/etc/asterisk/ari.conf` enables ARI globally and includes the partial file:

```ini
[general]
enabled = yes
pretty = yes
allowed_origins = *

#include ari_py_phone_caller.conf
```

Create `/etc/asterisk/ari_py_phone_caller.conf`:

```ini
[py-phone-caller]
type = user
read_only = no
password = <PASSWORD>
password_format = plain
```

> [!NOTE]
> If you prefer storing a cryptographically hashed password in `ari_py_phone_caller.conf`, run `asterisk -rx "ari mkpasswd <PASSWORD>"` on the PBX, set `password_format = crypt`, and paste the generated `$6$...` hash into `password =`. Keep the raw `<PASSWORD>` in `py-phone-caller`'s `.secrets.toml` (`asterisk_pass = "<PASSWORD>"`).

---

### 4.3 PJSIP Transport, VoIP Trunk & Local Extensions (`pjsip_py_phone_caller.conf`)

Append `#include pjsip_py_phone_caller.conf` to `/etc/asterisk/pjsip.conf` (making sure no duplicate UDP `0.0.0.0:5060` transport is already active in `pjsip.conf`):

```bash
grep -q '^#include pjsip_py_phone_caller.conf' /etc/asterisk/pjsip.conf \
  || echo '#include pjsip_py_phone_caller.conf' | sudo tee -a /etc/asterisk/pjsip.conf
```

Create `/etc/asterisk/pjsip_py_phone_caller.conf`. The example below includes:

1. **UDP SIP Transport (`[transport-udp]`)** (with commented NAT options if Asterisk sits behind a router/cloud VPC).
2. **Outbound VoIP SIP Trunk (`[py-phone-caller]`)** — modeled directly on our production configuration (compatible with providers such as Messagenet `sip.messagenet.it:5061`, VoIP.ms, OVH, Twilio Elastic SIP, or corporate SBCs). Omit this block if you only dial local LAN/VPN softphones.
3. **Local Softphone Extension `1000`** — tuned for mobile/desktop softphones (Linphone, MicroSIP, Zoiper) over LAN, WireGuard VPN, or off-grid Wi-Fi (`max_contacts=1`, `remove_existing=yes`, `qualify_frequency=0` so mobile sleep states do not mark the endpoint `Unavailable`).

```ini
; =====================================================================
; 1. SIP UDP Transport
; =====================================================================
[transport-udp]
type = transport
protocol = udp
bind = 0.0.0.0:5060
; --- Uncomment if Asterisk is behind NAT (Cloud VM / Home / Lab Router) ---
; local_net = 192.168.0.0/16
; local_net = 10.0.0.0/8
; external_media_address = 203.0.113.10
; external_signaling_address = 203.0.113.10

; =====================================================================
; 2. Outbound VoIP / PSTN SIP Trunk (e.g. Messagenet, VoIP.ms, Corporate SBC)
;    Matches settings.toml: asterisk_chan_type = "PJSIP/py-phone-caller"
; =====================================================================
[py-phone-caller]
type = registration
transport = transport-udp
outbound_auth = py-phone-caller_auth
server_uri = sip:sip.provider.example:5061
client_uri = sip:<SIP_USERNAME>@sip.provider.example:5061
contact_user = <SIP_CONTACT_USER>
retry_interval = 60
max_retries = 10
forbidden_retry_interval = 600
expiration = 3600
line = yes
endpoint = py-phone-caller

[py-phone-caller]
type = endpoint
transport = transport-udp
disallow = all
allow = ulaw,alaw
aors = py-phone-caller
outbound_auth = py-phone-caller_auth
from_domain = sip.provider.example
from_user = <SIP_USERNAME>
t38_udptl = no
t38_udptl_ec = none
fax_detect = no
trust_id_inbound = no
t38_udptl_nat = no
direct_media = no
rewrite_contact = yes
rtp_symmetric = yes
message_context = incoming
dtmf_mode = auto

[py-phone-caller_auth]
type = auth
auth_type = userpass
username = <SIP_USERNAME>
password = <PASSWORD>
realm = sip.provider.example

[py-phone-caller]
type = aor
qualify_frequency = 60
contact = sip:<SIP_USERNAME>@sip.provider.example:5061

[py-phone-caller]
type = identify
endpoint = py-phone-caller
match = sip.provider.example

; =====================================================================
; 3. Local PJSIP Softphone Extension 1000 (Mobile / VPN / Air-Gapped Ready)
;    Supports both ARI voice alerts and RFC 3428 SIP MESSAGE text alerts
; =====================================================================
[1000]
type = endpoint
context = py-phone-caller
disallow = all
allow = ulaw,alaw,gsm,g722
auth = 1000
aors = 1000
transport = transport-udp
rewrite_contact = yes
rtp_symmetric = yes
force_rport = yes
direct_media = no
dtmf_mode = auto

[1000]
type = auth
auth_type = userpass
username = 1000
password = <PASSWORD>

[1000]
type = aor
max_contacts = 1
remove_existing = yes
qualify_frequency = 0
```

---

### 4.4 Dual-Mode Stasis, TTS Playback & DTMF Dialplan (`extensions_py_phone_caller.conf`)

Append `#include extensions_py_phone_caller.conf` to `/etc/asterisk/extensions.conf`:

```bash
grep -q '^#include extensions_py_phone_caller.conf' /etc/asterisk/extensions.conf \
  || echo '#include extensions_py_phone_caller.conf' | sudo tee -a /etc/asterisk/extensions.conf
```

Create `/etc/asterisk/extensions_py_phone_caller.conf` (supports **12 dialplan voice prompt languages** via `PPC_DIALPLAN_LANG` + `Set(CHANNEL(language)=${DIALPLAN_LANG})` and both **`basic`** — DTMF `4` ACK — and **`advanced`** — DTMF `4` ACK, `5` Repeat up to `PPC_MAX_REPEATS`, `6` Live Escalation with fallback to `basic_menu` when no backup contact is available):

```ini
[py-phone-caller]
; ---------------------------------------------------------------------
; Primary Alerting Extension (3216) — Dual-Mode Basic & Advanced Flow, Multi-Language
; Invoked automatically by asterisk_caller once the callee answers.
; Replace 127.0.0.1:8083 with the py-phone-caller host IP if Asterisk
; runs on a separate machine or outside Docker/Kubernetes.
; ---------------------------------------------------------------------
exten => 3216,1,NoOp(Py-Phone-Caller Alert Start)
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
 ; --- Basic Flow (4 = Acknowledge) ---
 same => n(basic_menu),Read(get,press-4-for-acknowledgement&beep,1,,,5)
 same => n,NoOp(Py-Phone-Caller Basic DTMF=${get} READSTATUS=${READSTATUS})
 same => n,Set(gotdigit=${ISNULL(${get})})
 same => n,GotoIf(${gotdigit}=1?no_ack)
 same => n,GotoIf($[ "${get}" = "4" ]?ack_ok:no_ack)
 ; --- Advanced Flow (4 = ACK, 5 = Repeat, 6 = Escalate) ---
 same => n(adv_menu),Read(get,acknowledgement-extended&beep,1,,,5)
 same => n,NoOp(Py-Phone-Caller Advanced DTMF=${get} READSTATUS=${READSTATUS})
 same => n,Set(gotdigit=${ISNULL(${get})})
 same => n,GotoIf(${gotdigit}=1?no_ack)
 same => n,GotoIf($[ "${get}" = "4" ]?ack_ok)
 same => n,GotoIf($[ "${get}" = "5" ]?repeat_req)
 same => n,GotoIf($[ "${get}" = "6" ]?escalate_req)
 same => n,Set(INVALID_COUNT=$[${INVALID_COUNT} + 1])
 same => n,GotoIf($[ ${INVALID_COUNT} <= 1 ]?adv_menu:no_ack)
 ; --- 5: Repeat Alert Message (Capped at MAX_REPEATS) ---
 same => n(repeat_req),Set(REPEAT_COUNT=$[${REPEAT_COUNT} + 1])
 same => n,GotoIf($[ ${REPEAT_COUNT} <= ${MAX_REPEATS} ]?play_alert:basic_menu)
 ; --- 6: Escalate to Next Active On-Call Contact ---
 same => n(escalate_req),Set(ESC_RES=${CURL(http://127.0.0.1:8083/escalate?asterisk_chan=${CHANNEL(uniqueid)}&format=text)})
 same => n,NoOp(Py-Phone-Caller ESCALATE_RES=${ESC_RES})
 same => n,GotoIf($["${ESC_RES}" = "ESCALATED"]?escalated_ok)
 same => n,Playback(no-other-oncall-contact)
 same => n,Goto(basic_menu)
 same => n(escalated_ok),Playback(escalating-to-next-contact)
 same => n,Playback(goodbye-message)
 same => n,Wait(1)
 same => n,Hangup()
 ; --- No ACK / Timeout ---
 same => n(no_ack),Set(NOTIFYACK=2)
 same => n,Playback(goodbye-message)
 same => n,Wait(1)
 same => n,Hangup()
 ; --- Success (ACK via DTMF 4) ---
 same => n(ack_ok),Set(RES=${CURL(http://127.0.0.1:8083/ack?asterisk_chan=${CHANNEL(uniqueid)})})
 same => n,NoOp(Py-Phone-Caller ACK_RES=${RES})
 same => n,Playback(goodbye-message)
 same => n,Wait(1)
 same => n,Hangup()

; ---------------------------------------------------------------------
; Local Extension Dialing (Optional: for softphone-to-softphone or Local/ channels)
; ---------------------------------------------------------------------
exten => 1000,1,NoOp(Calling Local SIP Extension 1000)
 same => n,Dial(PJSIP/1000,30)
 same => n,Hangup()

exten => _XXXX,1,NoOp(Generic 4-Digit Local Extension Dialing for ${EXTEN})
 same => n,ExecIf($[ "${DEVICE_STATE(PJSIP/${EXTEN})}" != "INVALID" ]?Dial(PJSIP/${EXTEN},30))
 same => n,Hangup()
```

> [!IMPORTANT]
> **DTMF Barge-In (`Read`), `NoOp` Diagnostics & Multi-Leg Callback Resolution**  
> - `Playback(greeting-message)` and `Stasis(py-phone-caller)` remain uninterruptible so responders always hear the full alert message first. Once `asterisk_caller` invokes `POST /ari/channels/<id>/continue`, `basic_menu` and `adv_menu` execute native `Read(get,<prompt>&beep,1,,,5)`, accepting DTMF `4` (and `5`/`6` in `advanced` mode) immediately during the localized menu prompt, during `beep`, or within the 5-second post-beep window.
> - Concise `NoOp` lines log `${get}`, `${READSTATUS}`, `${RES}`, and `${ESC_RES}` to the Asterisk CLI/journal for instant DTMF and HTTP callback diagnosis.
> - If `http://127.0.0.1:8083` (`caller_register`) is unreachable from the Asterisk host, DTMF `4` / `6` presses will **not** update PostgreSQL or escalate to the next on-call responder. When Asterisk runs on a separate host from `py-phone-caller`, replace `127.0.0.1:8083` with the reachable IP/hostname of `caller_register`. `caller_register` persists every originated leg ID in `calls.asterisk_channels` (JSONB), so `/heard`, `/ack`, `/msg`, and `/escalate` resolve any channel belonging to the call cycle even if retries occurred.

---

### 4.5 Optional Private IAX2 Extension (`iax.conf` & `iax_py_phone_caller.conf`)

For private/loopback or LAN IAX2 softphones (for example extension `2600` on UDP `4569`), configure `[general]` in `/etc/asterisk/iax.conf`:

```ini
[general]
bindaddr = 127.0.0.1
bindport = 4569

#include iax_py_phone_caller.conf
```

And create `/etc/asterisk/iax_py_phone_caller.conf`:

```ini
[2600]
type = friend
host = dynamic
secret = <PASSWORD>
context = py-phone-caller
requirecalltoken = yes
qualify = no
disallow = all
allow = ulaw,alaw,gsm
```

---

### 4.6 Required Modules & Hardened Allowlist (`modules.conf`)

Whether you use `autoload = yes` (standard Ubuntu/Debian distro default) or a hardened `autoload = no` profile (used on AllStarLink Debian 13 and Tucny Rocky/AlmaLinux 10), verify two critical rules in `/etc/asterisk/modules.conf`:

1. **Disable deprecated `chan_sip.so`** (`noload => chan_sip.so`) so it never competes with `chan_pjsip.so` for UDP port `5060`.
2. **Ensure CURL, WAV, WebSocket, Stasis, ARI, and PJSIP modules are loaded**:
    - `func_curl.so` & `res_curl.so` — required both for `${CURL(...)}` (`heard`/`ack`/`escalate` callbacks) **and** for Asterisk ARI to stream `sound:http://<generate_audio>:8082/audio/<hash>.wav`!
    - `format_wav.so`, `format_pcm.so`, `codec_ulaw.so`, `codec_alaw.so` — required for 8000 Hz 16-bit PCM WAV playback over G.711 channels.
    - `res_http_websocket.so`, `res_websocket_client.so`, `app_stasis.so`, `res_stasis*.so`, `res_ari*.so` — required for ARI control and `asterisk_ws_monitor`.
    - `chan_pjsip.so`, `res_pjsip*.so`, and `res_pjsip_messaging.so` — required for SIP calls and RFC 3428 SIP `MESSAGE` text delivery.

<details>
<summary><strong>Click to expand our full hardened <code>/etc/asterisk/modules.conf</code> (<code>autoload=no</code>) example</strong></summary>

```ini
; Hardened non-radio PBX module allowlist (Asterisk 22)
[modules]
autoload = no

; Uncomment these 5 lines on Rocky Linux 10 / AlmaLinux 10 (Tucny RPMs):
; load = res_speech.so
; load = res_geolocation.so
; load = res_agi.so
; load = res_statsd.so
; load = res_crypto.so

load = pbx_config.so
load = app_dial.so
load = app_playback.so
load = app_read.so
load = app_stack.so
load = app_exec.so
load = app_verbose.so
load = func_curl.so
load = res_curl.so
load = func_logic.so
load = func_channel.so
load = func_strings.so
load = func_db.so
load = func_devstate.so
load = codec_ulaw.so
load = codec_alaw.so
load = codec_gsm.so
load = codec_g722.so
load = format_pcm.so
load = format_wav.so
load = format_gsm.so
load = res_rtp_asterisk.so
load = res_timing_timerfd.so
load = bridge_simple.so
load = bridge_softmix.so
load = bridge_native_rtp.so
load = bridge_holding.so
load = res_sorcery_config.so
load = res_sorcery_memory.so
load = res_sorcery_astdb.so
load = res_sorcery_memory_cache.so
load = res_pjproject.so
load = res_pjsip.so
load = res_pjsip_acl.so
load = res_pjsip_authenticator_digest.so
load = res_pjsip_outbound_authenticator_digest.so
load = res_pjsip_endpoint_identifier_ip.so
load = res_pjsip_endpoint_identifier_user.so
load = res_pjsip_endpoint_identifier_anonymous.so
load = res_pjsip_registrar.so
load = res_pjsip_session.so
load = res_pjsip_sdp_rtp.so
load = res_pjsip_pubsub.so
load = res_pjsip_messaging.so
load = res_pjsip_dialog_info_body_generator.so
load = res_pjsip_pidf_body_generator.so
load = res_pjsip_xpidf_body_generator.so
load = res_pjsip_notify.so
load = res_pjsip_refer.so
load = res_pjsip_header_funcs.so
load = res_pjsip_dtmf_info.so
load = res_pjsip_rfc3326.so
load = res_pjsip_outbound_registration.so
require = chan_pjsip.so
load = res_http_websocket.so
load = res_websocket_client.so
load = res_stasis.so
load = res_stasis_answer.so
load = res_stasis_device_state.so
load = res_stasis_playback.so
load = res_stasis_recording.so
load = res_stasis_snoop.so
require = app_stasis.so
load = res_ari_model.so
load = res_ari.so
load = res_ari_applications.so
require = res_ari_asterisk.so
load = res_ari_bridges.so
load = res_ari_channels.so
load = res_ari_device_states.so
load = res_ari_endpoints.so
load = res_ari_events.so
load = res_ari_playbacks.so
load = res_ari_recordings.so
load = res_ari_sounds.so
noload => chan_sip.so
```

</details>

---

## 5. Audio Prompts, Codec Format & SELinux Policies

### Custom Multi-Language Voice Prompts (6 Prompts × 12 Languages)

The `[py-phone-caller]` dialplan plays **six static voice prompts** bundled across all **12 supported languages** (`en`, `es`, `it`, `fr`, `de`, `ru`, `zh`, `hi`, `he`, `ar`, `pt_PT`, `pt_BR` — **72 `.wav` files** total) under [`deploy/ansible/roles/asterisk_py_phone_caller/files/sounds/<lang>/`](../deploy/ansible/roles/asterisk_py_phone_caller/files/sounds/) (and mirrored with `.mp3` pairs in [`assets/generic-audio-for-dialplan/`](../assets/generic-audio-for-dialplan/README.md)), plus the standard Asterisk non-speech utility tone (`beep`) chained inside `Read(get,<prompt>&beep,1,,,5)`:

- **`greeting-message.wav`**: Initial call greeting before Stasis alert playback.
- **`press-4-for-acknowledgement.wav`**: Prompt played in `basic` mode (or fallback after max repeats / no backup).
- **`acknowledgement-extended.wav`**: Prompt played in `advanced` mode (`4` to acknowledge, `5` to repeat, `6` to escalate).
- **`no-other-oncall-contact.wav`**: Notice played when DTMF `6` finds no other untried active on-call responder before falling back to `basic_menu`.
- **`escalating-to-next-contact.wav`**: Confirmation played before hanging up when DTMF `6` escalates the incident.
- **`goodbye-message.wav`**: Localized hangup prompt replacing Asterisk's English-only `vm-goodbye` on ACK, timeout/no-ACK, and escalation hangup.

#### Asterisk Native Sound Lookup, Ownership & OS Package Fallback

- **Sounds base directory**:
  - **Debian / Ubuntu / Rocky / AlmaLinux**: `/usr/share/asterisk/sounds/<lang>/` (with English core sounds under `/usr/share/asterisk/sounds/en/` on Debian/Ubuntu/EL `distro`, or `/usr/share/asterisk/sounds/` on Tucny RPMs).
  - **FreePBX**: `/var/lib/asterisk/sounds/<lang>/`.
- **Native Asterisk lookup order (`fileexists_core()` in `main/file.c`)**: Once `Set(CHANNEL(language)=${DIALPLAN_LANG})` runs at call start, Asterisk searches every `Playback(...)` and `Read(...)` file in order:
  1. `<sounds_base>/<lang>/<file>`
  2. `<sounds_base>/<dialect_base>/<file>` *(language code stripped of dialect subtag, if any)*
  3. `<sounds_base>/<file>` *(root, no language subdirectory)*
  4. `<sounds_base>/en/<file>` *(`DEFAULT_LANGUAGE` fallback)*

  Because Asterisk natively falls back through root to `en`, the non-speech utility tone (`beep`) resolves to English automatically with **no temporary `Set(CHANNEL(language)=en)` switch** and **no symlinks** inside `/usr/share/asterisk/sounds/`.
- **Directory ownership & package constraints**:
  - Keep package-managed `/usr/share/asterisk/sounds` owned by `root:root` on Debian/Ubuntu/EL `distro`; create each `<sounds_base>/<lang>/` directory owned by `asterisk:asterisk` (`0755`) with `.wav` files at `0644`. (On Tucny RPMs where `asterisk_sounds_dir == /usr/share/asterisk/sounds`, root fallback prompts retain `asterisk:asterisk` compatibility.)
  - Optional OS Asterisk core sound language packs (`es`, `fr`, `it`, `ru`) are best-effort and only attempted by Ansible for online `asterisk_package_provider: distro` hosts (`allstarlink` and `tucny` pinned package sets remain untouched). Languages without OS core packs (`de`, `zh`, `hi`, `he`, `ar`, `pt_PT`, `pt_BR`) still receive all 6 custom `.wav` prompts under `<sounds_base>/<lang>/` and fall back cleanly to English for `beep`.

Copy all 6 localized prompts per language into your Asterisk sounds directory:

```bash
# Native Linux Asterisk (Debian / Ubuntu / Rocky / AlmaLinux):
for lang in en es it fr de ru zh hi he ar pt_PT pt_BR; do
  sudo install -d -o asterisk -g asterisk -m 0755 "/usr/share/asterisk/sounds/${lang}"
  sudo install -o asterisk -g asterisk -m 0644 \
    deploy/ansible/roles/asterisk_py_phone_caller/files/sounds/${lang}/*.wav \
    "/usr/share/asterisk/sounds/${lang}/"
done
```

To regenerate or verify any subset of localized prompts (`.wav` + `.mp3`), use [`assets/scripts/audio/generate_dialplan_prompts.py`](../assets/scripts/audio/generate_dialplan_prompts.py) (see [`assets/generic-audio-for-dialplan/README.md`](../assets/generic-audio-for-dialplan/README.md) for full CLI usage), or convert custom recordings manually to **8000 Hz, mono, 16-bit signed PCM WAV**:

```bash
ffmpeg -i my-custom-greeting.mp3 -ar 8000 -ac 1 -c:a pcm_s16le greeting-message.wav
python3 assets/scripts/audio/generate_dialplan_prompts.py --verify
```

### SELinux Enforcing (`Rocky Linux 10` / `AlmaLinux 10` / `RHEL`)

On Enterprise Linux systems with **SELinux Enforcing**, Asterisk (`asterisk_t`) is confined from initiating outbound HTTP connections to non-standard TCP ports unless those ports carry the `http_port_t` SELinux label. Permit TCP ports **`8082`** (`generate_audio`) and **`8083`** (`caller_register`):

```bash
sudo semanage port -a -t http_port_t -p tcp 8082 || sudo semanage port -m -t http_port_t -p tcp 8082
sudo semanage port -a -t http_port_t -p tcp 8083 || sudo semanage port -m -t http_port_t -p tcp 8083
```

---

## 6. Matching `py-phone-caller` Configuration (`settings.toml` & `.secrets.toml`)

Configure `py-phone-caller` so its ARI credentials, dialplan target (`py-phone-caller` / `3216`), and channel dialing pattern match your `/etc/asterisk/` configuration.

### `settings.toml` (Non-Secret Settings)

```toml
[commons]
asterisk_user = "py-phone-caller"
asterisk_host = "127.0.0.1"       # Or your PBX IP (e.g. "192.168.1.50")
asterisk_web_port = "8088"
asterisk_http_scheme = "http"     # Set "https" if using tlsbindaddr 8089

[asterisk_call]
asterisk_ari_channels = "ari/channels"
asterisk_ari_play = "play?media=sound"
asterisk_context = "py-phone-caller"
asterisk_extension = "3216"
asterisk_caller_id = "Py-Phone-Caller"
call_flow_mode = "basic"           # "basic" (4=ACK) or "advanced" (4=ACK, 5=Repeat, 6=Escalate)
call_flow_max_repeats = 3          # Max DTMF 5 alert repeats before falling back to basic ACK menu
dialplan_language = "en"           # Default dialplan prompt language: en|es|it|fr|de|ru|zh|hi|he|ar|pt_PT|pt_BR (env: DYNACONF_ASTERISK_CALL__DIALPLAN_LANGUAGE)

# Choose the channel dialing mode matching your PBX setup:
#   Mode A — External SIP Trunk ([py-phone-caller] in pjsip_py_phone_caller.conf):
asterisk_chan_type = "PJSIP/py-phone-caller"
#   Mode B — Direct Local PJSIP Softphone Extensions (e.g. phone = "1000"):
# asterisk_chan_type = "PJSIP/{phone}"
#   Mode C — Route via Dialplan [py-phone-caller] (supports mixed PJSIP + IAX2 _XXXX):
# asterisk_chan_type = "Local/{phone}@py-phone-caller"

[asterisk_ws_monitor]
asterisk_stasis_app = "py-phone-caller"

[generate_audio]
# IMPORTANT: If Asterisk runs on a DIFFERENT host or outside Docker/K8s, set
# generate_audio_host to an IP/hostname reachable BY the Asterisk server!
generate_audio_http_scheme = "http"
generate_audio_host = "127.0.0.1"
generate_audio_port = 8082
tts_engine = "kokoro_tts"

[call_register]
call_register_http_scheme = "http"
call_register_host = "127.0.0.1"
call_register_port = "8083"
```

### `.secrets.toml` (Credentials — Mode `0600`, Never Committed)

> [!TIP]
> **Keep `[asterisk_call].dialplan_language` Aligned with Asterisk's Dialplan Default**  
> For backward compatibility, default `basic` + `en` calls with no per-call override omit the ARI `variables` JSON body (`PPC_DIALPLAN_LANG` is injected whenever the effective language is non-English, `[asterisk_call].dialplan_language` is non-English, or an explicit per-call `dialplan_lang` override is supplied). Keep `[asterisk_call].dialplan_language` aligned with the default in `extensions_py_phone_caller.conf` (`asterisk_dialplan_language` in Ansible — wired automatically by `combined_pbx.yml`). Note that Ansible's `asterisk_py_phone_caller` preflight requires exact canonical casing (`pt_PT`, `pt_BR`), whereas `py-phone-caller` application APIs and `settings.toml` also accept aliases (`pt` / `por` / `pt-PT` → `pt_PT`; `pt-BR` / `p` → `pt_BR`). For Docker Compose / systemd env deployments, regenerate `DYNACONF_ASTERISK_CALL__DIALPLAN_LANGUAGE` directly from TOML with `python3 assets/scripts/config/toml_to_dynaconf_env.py --input src/config/settings.toml`.

```toml
[commons]
asterisk_pass = "<PASSWORD>"

[database]
db_password = "<PASSWORD>"

[py_phone_caller_ui]
secret_key = "<PASSWORD>"
ui_admin_password = "<PASSWORD>"
```

---

## 7. CLI Verification, Softphone Testing & Troubleshooting

After saving your files, restart or reload Asterisk and verify each subsystem step by step:

```bash
# 1. Restart Asterisk cleanly so http.conf, modules.conf, and PJSIP transports bind
sudo systemctl restart asterisk

# 2. Check HTTP server & ARI status
sudo asterisk -rx "http show status"
sudo asterisk -rx "ari show status"
sudo asterisk -rx "ari show users"

# 3. Check PJSIP transports, trunk registration, and local extension 1000
sudo asterisk -rx "pjsip show transports"
sudo asterisk -rx "pjsip show registrations"
sudo asterisk -rx "pjsip show endpoints"

# 4. Verify dialplan context [py-phone-caller]
sudo asterisk -rx "dialplan show py-phone-caller"

# 5. Once asterisk_ws_monitor is running, confirm the Stasis app is registered!
sudo asterisk -rx "ari show apps"
# Expected: py-phone-caller shows as registered
```

### Test ARI & Place a Verification Call / SIP `MESSAGE`

```bash
# 1. Verify authenticated HTTP ARI response (returns HTTP 200 JSON)
curl -fsS -u 'py-phone-caller:<PASSWORD>' \
  http://127.0.0.1:8088/ari/asterisk/info | jq .system.version

# 1b. Inspect live active Asterisk ARI channels via asterisk_caller proxy (returns HTTP 200 JSON)
curl -fsS http://127.0.0.1:8081/active_channels | jq .

# 2. Register Linphone (or MicroSIP) to sip:1000@<pbx-ip>:5060 with <PASSWORD>,
#    then trigger an end-to-end voice alert (press "4" when prompted!):
curl -X POST "http://127.0.0.1:8081/call_to_queue" \
  -H "Content-Type: application/json" \
  -d '{"phone": "1000", "message": "Hello from the Open Source community test alert.", "lang": "en", "dialplan_lang": "en"}'

# 2b. Optional: override dialplan prompts explicitly (e.g., Spanish dialplan prompts while keeping English TTS):
curl -X POST "http://127.0.0.1:8081/call_to_queue" \
  -H "Content-Type: application/json" \
  -d '{"phone": "1000", "message": "Database primary unreachable.", "lang": "en", "dialplan_lang": "es"}'

# 3. Send an RFC 3428 SIP MESSAGE text alert to extension 1000 via caller_sms:
curl -X POST "http://127.0.0.1:8085/send_sms" \
  -H "Content-Type: application/json" \
  -d '{"phone": "1000", "message": "Test SIP MESSAGE alert via Asterisk PJSIP."}'
```

### Common Troubleshooting Reference

| Symptom | Root Cause | Resolution |
| :--- | :--- | :--- |
| **`HTTP 401 Unauthorized` on ARI** | Mismatch between `ari_py_phone_caller.conf` `password` and `.secrets.toml` `asterisk_pass`. | Verify `[py-phone-caller]` user via `asterisk -rx "ari show user py-phone-caller"` and confirm `.secrets.toml` matches `<PASSWORD>`. |
| **`500 Endpoint not found` or `Allocation failed`** | `asterisk_chan_type` does not match the endpoint name, or `chan_pjsip.so` failed to bind `:5060`. | For local extension `1000`, use `asterisk_chan_type = "PJSIP/{phone}"` (or `"Local/{phone}@py-phone-caller"`). For an external trunk `[py-phone-caller]`, use `"PJSIP/py-phone-caller"`. Ensure `noload => chan_sip.so` is set. |
| **Phone rings and answers, but no TTS voice plays** | Asterisk cannot reach `generate_audio` (`:8082`), or `res_curl.so` / `format_wav.so` is missing. | Check `asterisk -rx "module show like curl"`. If Asterisk is on another host or outside Docker/K8s, set `generate_audio_host` to the host's LAN IP (not `127.0.0.1`) and allow TCP `8082` (+ SELinux `http_port_t` on EL10). |
| **Pressing DTMF `4` (or `6` to escalate) does not update call state** | Asterisk dialplan `${CURL(.../ack)}` / `${CURL(.../escalate)}` cannot reach `caller_register` (`:8083`), older non-barge-in `Playback(...)` dialplan ignored mid-prompt digits, or `dtmf_mode` mismatch. | Confirm `asterisk -rx "dialplan show py-phone-caller"` renders `Read(get,...&beep,1,,,5)`, inspect `NoOp(Py-Phone-Caller ... DTMF=... READSTATUS=...)` and `ACK_RES=` / `ESCALATE_RES=` in `asterisk -rvvv`, verify `127.0.0.1:8083` reachability and `dtmf_mode = auto`, and allow TCP `8083` in firewall/SELinux. |
| **SIP `MESSAGE` to `1000` returns `404` / `500`** | `res_pjsip_messaging.so` is not loaded, or softphone is unregistered. | Load `res_pjsip_messaging.so` in `modules.conf` and verify `pjsip show aor 1000` shows an active `Contact:`. |
| **Localized dialplan prompts fall back to English or fail to play** | Missing `<sounds_base>/<lang>/*.wav` files, wrong permissions, or non-8 kHz WAV encoding. | Verify all 6 `.wav` files exist under `/usr/share/asterisk/sounds/<lang>/` (or `/var/lib/asterisk/sounds/<lang>/` on FreePBX) with `0644` readable by `asterisk`, confirm `CHANNEL(language)` is set in `extensions_py_phone_caller.conf`, and run `python3 assets/scripts/audio/generate_dialplan_prompts.py --verify`. |

---

## See Also

- **[5-Minute Local Quickstart (Linphone + Local Extension `1000`)](quickstart-5-minutes.md)**
- **[Architecture & Call Flows (`basic` vs `advanced` DTMF & Live Escalation)](architecture-and-call-flows.md)**
- **[FreePBX & Asterisk GUI Setup Guide](freepbx-asterisk-setup-guide.md)**
- **[Hardware & Field-Kit BOM (Rugged SIP Handsets & Softphones)](hardware-and-field-kit-bom.md)**
- **[Deployment Architecture & Prerequisites (`01`)](../deploy/docs/01-architecture-and-prerequisites.md)** · **[12-Gate Validation (`10`, Gate 5)](../deploy/docs/10-end-to-end-installation-validation.md)**
