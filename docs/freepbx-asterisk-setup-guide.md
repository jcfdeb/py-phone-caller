# 📞 FreePBX & Asterisk PBX Configuration Guide

This guide details the configuration of **Asterisk PBX (18 / 20 / 21 / 22)** and **FreePBX** for seamless integration with **py-phone-caller**.

> [!TIP]
> **Looking for Complete Native `/etc/asterisk/*.conf` Examples (No FreePBX GUI)?**  
> See **[Asterisk PBX Configuration & Examples (Native Linux)](asterisk-pbx-configuration-guide.md)** for complete, copy-pasteable configurations (`http.conf`, `ari_py_phone_caller.conf`, `pjsip_py_phone_caller.conf` with SIP trunks & local softphone extension `1000`, dual-mode `extensions_py_phone_caller.conf` supporting `basic` [`4` = ACK] and `advanced` [`4` = ACK, `5` = Repeat, `6` = Live Escalation] callbacks, `modules.conf`, SELinux rules, and matching `settings.toml` / `.secrets.toml`).
>
> **Automated Native Asterisk 22 Provisioning (Ansible):**  
> If you are deploying Asterisk directly on Linux (Debian 13 via AllStarLink, Ubuntu 26.04 LTS official packages, or Rocky Linux 10 / AlmaLinux 10 via Tucny `22.9.0-1.el10`), use the automated [`asterisk_py_phone_caller`](../deploy/ansible/docs/asterisk-provider.md) Ansible role documented in [`deploy/docs/02-ansible-deployment.md`](../deploy/docs/02-ansible-deployment.md).
>
> **Ready-to-Use Local SIP Extension `1000` (Optional):** Set `asterisk_sip_exten_1000_enabled: true` in your Ansible inventory to automatically provision a ready-to-register local PJSIP extension (`1000`) with a cryptographically random password logged during execution (and preserved idempotently across reruns). It uses `max_contacts=1` and `qualify_frequency=0` for reliable mobile/VPN/air-gapped softphone registration (e.g., Linphone) and supports both ARI voice calls and RFC 3428 SIP `MESSAGE` text alerts from `caller_sms`.

---

## 📑 Table of Contents

1. [Architectural Role of Asterisk & FreePBX](#1-architectural-role-of-asterisk--freepbx)
2. [Prerequisites & Network Ports](#2-prerequisites--network-ports)
3. [Configuring Outbound SIP / PJSIP Trunks (Visual)](#3-configuring-outbound-sip--pjsip-trunks-visual)
4. [Creating SIP / PJSIP Extensions for Testing](#4-creating-sip--pjsip-extensions-for-testing)
5. [Creating the Custom Extension & Stasis Dialplan](#5-creating-the-custom-extension--stasis-dialplan)
6. [Configuring Asterisk REST Interface (ARI) & WebSockets](#6-configuring-asterisk-rest-interface-ari--websockets)
7. [RTP, Codecs & NAT Network Settings](#7-rtp-codecs--nat-network-settings)
8. [Testing & Connectivity Verification](#8-testing--connectivity-verification)

---

## 1. Architectural Role of Asterisk & FreePBX

**py-phone-caller** uses the **Asterisk REST Interface (ARI)** to dynamically originate outbound phone calls, control audio playback, deliver optional RFC 3428 SIP `MESSAGE` notifications (`caller_sms` `sip_message` carrier), and capture real-time dual-tone multi-frequency (DTMF) keypad responses from on-call personnel.

```text
+-----------------------+                         +---------------------------+
|    asterisk_caller    |---(1. HTTP ARI POST)--->| Asterisk PBX / FreePBX    |
| (Outbound Controller) |                         | (ARI Port 8088 / SIP 5060)|
+-----------------------+                         +---------------------------+
                                                                |
+-----------------------+                         (2. Places Outbound Call)
|  asterisk_ws_monitor  |<--(3. WS Stasis Events)-+             |
| (Audio/Playback Loop) |                                       v
+-----------------------+                         +---------------------------+
                                                  | PSTN / SIP Trunk / Mobile |
                                                  +---------------------------+
```

---

## 2. Prerequisites & Network Ports

Ensure the following network communication is allowed between the **py-phone-caller** host/containers and the **Asterisk PBX**:

| Port / Protocol | Direction | Purpose | Default Value |
| :--- | :--- | :--- | :--- |
| **8088 / TCP** | App ➔ PBX | Asterisk HTTP ARI & WebSocket Events (`/ari/events`) | `8088` (or `8089` for TLS) |
| **5060 / UDP, TCP** | PBX ➔ Gateway | SIP Trunk Signaling (PJSIP or chan_sip) | `5060` |
| **10000–20000 / UDP**| Bidirectional | RTP Audio Media Streams | `10000:20000` |

---

## 3. Configuring Outbound SIP / PJSIP Trunks (Visual)

To route emergency calls out to landlines or mobile phones, configure a SIP or PJSIP trunk in the FreePBX GUI:

### Step 3.1: Navigate to Trunks
1. In the FreePBX top navigation menu, click **Connectivity**.
2. Select **Trunks**.

![Trunk Step 1](freepbx-setup/image/trunk/trunk-01.png)

### Step 3.2: Add a New Trunk
1. Click the **+ Add Trunk** button.
2. Select **+ Add SIP (chan_pjsip) Trunk** (or chan_sip for legacy gateways).

![Trunk Step 2](freepbx-setup/image/trunk/trunk-02.png)

### Step 3.3: Configure General Trunk Settings
1. Set the **Trunk Name** (e.g. `sip-provider`).
2. Set the **Outbound CallerID** to your organization's valid emergency caller ID.

![Trunk Step 3](freepbx-setup/image/trunk/trunk-03.png)

### Step 3.4: Configure SIP Credentials & Server Details
1. Switch to the **pjsip Settings** (or **sip Settings**) tab.
2. Enter your VoIP provider's **SIP Server / Outbound Proxy**, **Username**, and **Secret / Password**.
3. Set **Context** to `from-trunk` and **Authentication** to `Outbound`.

![Trunk Step 4](freepbx-setup/image/trunk/trunk-04.png)
![Trunk Step 5](freepbx-setup/image/trunk/trunk-05.png)

### Step 3.5: Apply Config
Click **Submit** and then click the red **Apply Config** button at the top right of the FreePBX header.

![Trunk Step 6](freepbx-setup/image/trunk/trunk-06.png)

---

## 4. Creating SIP / PJSIP Extensions for Testing

For lab environments and softphone verification (e.g. Linphone, Zoiper, MicroSIP):

### Step 4.1: Navigate to Extensions
Click **Applications** ➔ **Extensions** ➔ **+ Add Extension** ➔ **+ Add New PJSIP Extension**.

![Extension Step 1](freepbx-setup/image/sip_extension/00_sip_extension.png)

### Step 4.2: Configure Extension Credentials
1. Set **User Extension** (e.g. `2001`).
2. Set **Display Name** (e.g. `On-Call Test Phone`).
3. Set **Secret** (PJSIP password).

![Extension Step 2](freepbx-setup/image/sip_extension/01_sip_extension.png)
![Extension Step 3](freepbx-setup/image/sip_extension/02_sip_extension.png)
![Extension Step 4](freepbx-setup/image/sip_extension/03_sip_extension.png)

Click **Submit** and **Apply Config**.

---

## 5. Creating the Custom Extension & Stasis Dialplan

Asterisk needs a dialplan context that routes answered calls into the **Stasis** application managed by `asterisk_ws_monitor`.

### Step 5.1: Install Multi-Language Audio Prompts & Configure `extensions_custom.conf`
Log into your Asterisk/FreePBX server via SSH and copy all **6 custom 8 kHz mono 16-bit PCM `.wav` prompts** (`greeting-message.wav`, `press-4-for-acknowledgement.wav`, `acknowledgement-extended.wav`, `no-other-oncall-contact.wav`, `escalating-to-next-contact.wav`, `goodbye-message.wav`) for each language you want to support (`en`, `es`, `it`, `fr`, `de`, `ru`, `zh`, `hi`, `he`, `ar`, `pt_PT`, `pt_BR` — **72 `.wav` files** across all 12 languages) from `deploy/ansible/roles/asterisk_py_phone_caller/files/sounds/<lang>/` (or `assets/generic-audio-for-dialplan/<lang>/`) into `/var/lib/asterisk/sounds/<lang>/`:

```bash
# Install all 12 bundled languages (or replace the list with only the languages you need).
# Keep /var/lib/asterisk/sounds root ownership intact; own each <lang> subdirectory as asterisk:asterisk.
for lang in en es it fr de ru zh hi he ar pt_PT pt_BR; do
  sudo install -d -o asterisk -g asterisk -m 0755 "/var/lib/asterisk/sounds/${lang}"
  sudo install -o asterisk -g asterisk -m 0644 \
    deploy/ansible/roles/asterisk_py_phone_caller/files/sounds/${lang}/*.wav \
    "/var/lib/asterisk/sounds/${lang}/"
done
```

> [!NOTE]
> **Asterisk Native Fallback, Utility Tone (`beep`) & Immediate DTMF Barge-In**  
> Once the dialplan sets `CHANNEL(language)=${DIALPLAN_LANG}`, Asterisk's `fileexists_core()` resolves every prompt in order: **`<lang>` → dialect base → root (no language) → `en` (`DEFAULT_LANGUAGE`)**. All 6 localized prompts play from `/var/lib/asterisk/sounds/<lang>/`, while the non-speech utility tone (`beep`) automatically falls back to FreePBX's English core sounds without any temporary `Set(CHANNEL(language)=en)` switch or symlinks — even for languages without FreePBX core sound packs (`de`, `zh`, `hi`, `he`, `ar`, `pt_PT`, `pt_BR`). Using `Read(get,<prompt>&beep,1,,,5)` enables immediate DTMF barge-in during localized menu prompts and `beep` (while keeping `greeting-message` and Stasis alert audio uninterruptible) and logs `NoOp` diagnostics (`${get}`, `${READSTATUS}`, `${RES}`, `${ESC_RES}`). See [`assets/generic-audio-for-dialplan/README.md`](../assets/generic-audio-for-dialplan/README.md) to regenerate or verify prompts with `generate_dialplan_prompts.py`.

Then edit `/etc/asterisk/extensions_custom.conf` (replacing `<PY_PHONE_CALLER_HOST>` with the IP or hostname of your `py-phone-caller` `caller_register` service, and adjusting `:en` if you want a different default dialplan language):

```ini
[py-phone-caller-custom]
exten => s,1,NoOp(Starting py-phone-caller Stasis Application)
 same => n,Answer()
 same => n,Set(DIALPLAN_LANG=${IF($["${PPC_DIALPLAN_LANG}"!=""]?${PPC_DIALPLAN_LANG}:en)})
 same => n,Set(CHANNEL(language)=${DIALPLAN_LANG})
 same => n,Set(FLOW_MODE=${IF($["${PPC_CALL_FLOW}"!=""]?${PPC_CALL_FLOW}:basic)})
 same => n,Set(MAX_REPEATS=${IF($["${PPC_MAX_REPEATS}"!=""]?${PPC_MAX_REPEATS}:3)})
 same => n,Set(REPEAT_COUNT=0)
 same => n,Set(INVALID_COUNT=0)
 same => n,Playback(greeting-message)
 same => n(play_alert),Stasis(py-phone-caller)
 same => n,Set(RES=${CURL(http://<PY_PHONE_CALLER_HOST>:8083/heard?asterisk_chan=${CHANNEL(uniqueid)})})
 same => n,GotoIf($["${FLOW_MODE}" = "advanced"]?adv_menu)
 same => n(basic_menu),Read(get,press-4-for-acknowledgement&beep,1,,,5)
 same => n,NoOp(Py-Phone-Caller Basic DTMF=${get} READSTATUS=${READSTATUS})
 same => n,GotoIf($["${get}" = "4"]?ack_ok:no_ack)
 same => n(adv_menu),Read(get,acknowledgement-extended&beep,1,,,5)
 same => n,NoOp(Py-Phone-Caller Advanced DTMF=${get} READSTATUS=${READSTATUS})
 same => n,GotoIf($["${get}" = "4"]?ack_ok)
 same => n,GotoIf($["${get}" = "5"]?repeat_req)
 same => n,GotoIf($["${get}" = "6"]?escalate_req)
 same => n,Set(INVALID_COUNT=$[${INVALID_COUNT} + 1])
 same => n,GotoIf($[ ${INVALID_COUNT} <= 1 ]?adv_menu:no_ack)
 same => n(repeat_req),Set(REPEAT_COUNT=$[${REPEAT_COUNT} + 1])
 same => n,GotoIf($[ ${REPEAT_COUNT} <= ${MAX_REPEATS} ]?play_alert:basic_menu)
 same => n(escalate_req),Set(ESC_RES=${CURL(http://<PY_PHONE_CALLER_HOST>:8083/escalate?asterisk_chan=${CHANNEL(uniqueid)}&format=text)})
 same => n,NoOp(Py-Phone-Caller ESCALATE_RES=${ESC_RES})
 same => n,GotoIf($["${ESC_RES}" = "ESCALATED"]?escalated_ok)
 same => n,Playback(no-other-oncall-contact)
 same => n,Goto(basic_menu)
 same => n(escalated_ok),Playback(escalating-to-next-contact)
 same => n,Goto(no_ack)
 same => n(ack_ok),Set(RES=${CURL(http://<PY_PHONE_CALLER_HOST>:8083/ack?asterisk_chan=${CHANNEL(uniqueid)})})
 same => n,NoOp(Py-Phone-Caller ACK_RES=${RES})
 same => n(no_ack),Playback(goodbye-message)
 same => n,Hangup()
```

Reload Asterisk dialplan:
```bash
asterisk -rx "dialplan reload"
```

### Step 5.2: Register Custom Extension in FreePBX (Optional GUI Binding)
1. Go to **Applications** ➔ **Custom Extensions**.
2. Click **+ Add Custom Extension**.
3. Set **Custom Extension** to `999` and **Target** to `py-phone-caller-custom,s,1`.

![Custom Extension 1](freepbx-setup/image/custom_extension/ediit_custom_exten-01.png)
![Custom Extension 2](freepbx-setup/image/custom_extension/ediit_custom_exten-02.png)
![Custom Extension 3](freepbx-setup/image/custom_extension/ediit_custom_exten-03.png)

---

## 6. Configuring Asterisk REST Interface (ARI) & WebSockets

Enable the HTTP server and create dedicated credentials for **py-phone-caller**:

### Step 6.1: Configure `/etc/asterisk/http.conf`
Ensure Asterisk's built-in HTTP server is active:

```ini
[general]
enabled=yes
bindaddr=0.0.0.0
bindport=8088
prefix=
```

### Step 6.2: Configure `/etc/asterisk/ari.conf`
Configure the ARI user matching your `settings.toml` or environment variables:

```ini
[general]
enabled = yes
pretty = yes
allowed_origins = *

[py-phone-caller]
type = user
read_only = no
password = <PASSWORD>
password_format = plain
```

### Step 6.3: GUI Alternative via FreePBX Asterisk REST Interface Users
1. Go to **Admin** ➔ **Asterisk REST Interface Users**.
2. Add user `py-phone-caller`, set **Read Only** to `No`, and configure your password.

![ARI User Step 1](freepbx-setup/image/rest_interface_user/rest_interface_user-01.png)
![ARI User Step 2](freepbx-setup/image/rest_interface_user/rest_interface_user-02.png)
![ARI User Step 3](freepbx-setup/image/rest_interface_user/rest_interface_user-03.png)
![ARI User Step 4](freepbx-setup/image/rest_interface_user/rest_interface_user-04.png)

Reload Asterisk ARI modules:
```bash
asterisk -rx "module reload res_http_server.so"
asterisk -rx "module reload res_ari.so"
```

---

## 7. RTP, Codecs & NAT Network Settings

For clean audio playback without one-way audio issues:

1. **Audio Codec**: Ensure **`alaw`** and **`ulaw`** (G.711) are enabled in your SIP trunk and extensions. `generate_audio` generates 8000 Hz 16-bit PCM WAV audio matching G.711 native sampling.
2. **NAT Settings (`/etc/asterisk/pjsip.conf` or SIP Settings GUI)**:
   - If Asterisk is behind NAT, configure `external_media_address` and `external_signaling_address`.
   - Set `local_net=192.168.0.0/16` (or your local subnet CIDR).

---

## 8. Testing & Connectivity Verification

From the **py-phone-caller** host, verify ARI connectivity with `curl`:

```bash
# 1. Test HTTP ARI API
curl -v -u py-phone-caller:<PASSWORD> \
  http://<asterisk-ip>:8088/ari/asterisk/info

# Expected output: HTTP 200 OK with Asterisk version information JSON
```

```bash
# 2. Test Stasis WebSocket Connection
uv run python -c "
import asyncio, websockets
async def test():
    uri = 'ws://py-phone-caller:<PASSWORD>@<asterisk-ip>:8088/ari/events?app=py-phone-caller'
    async with websockets.connect(uri) as ws:
        print('Connected successfully to Asterisk Stasis WebSocket!')
asyncio.run(test())
"
```

Once verified, configure `asterisk_host`, `asterisk_user`, `asterisk_pass`, and `[asterisk_call].dialplan_language` (default `"en"`; supports `en`, `es`, `it`, `fr`, `de`, `ru`, `zh`, `hi`, `he`, `ar`, `pt_PT`, `pt_BR`, matching your `extensions_custom.conf` default; env var `DYNACONF_ASTERISK_CALL__DIALPLAN_LANGUAGE`) in `src/config/settings.toml` or your deployment `.env` file!

---

## See Also

- **[Asterisk PBX Configuration & Examples (Native Linux)](asterisk-pbx-configuration-guide.md)**
- **[5-Minute Local Quickstart (Zero VoIP Trunk Needed)](quickstart-5-minutes.md)**
- **[Architecture & Call Flows](architecture-and-call-flows.md)** · **[Services & Endpoints Reference](services-and-endpoints.md)**
- **[Deployment Architecture & Prerequisites (`01`)](../deploy/docs/01-architecture-and-prerequisites.md)** · **[12-Gate End-to-End Validation (`10`)](../deploy/docs/10-end-to-end-installation-validation.md)**
