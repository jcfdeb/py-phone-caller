# Multi-Language Asterisk Dialplan Voice Prompts

This directory contains pre-generated, Asterisk-native voice prompts for the **`[py-phone-caller]`** dialplan across all **12 supported languages** (matching the `py_phone_caller_ui` locale set):

| Code | Language | Native Name | OS Asterisk Core Pack (`distro` only) |
| :--- | :--- | :--- | :--- |
| `en` | English | English | Included (`asterisk-core-sounds-en` / Tucny `asterisk-sounds-core-en-wav`) |
| `es` | Spanish | Español | Best-effort optional (`asterisk-core-sounds-es` / `asterisk-sounds-core-es-wav`) |
| `it` | Italian | Italiano | Best-effort optional (`asterisk-core-sounds-it` / `asterisk-sounds-core-it-wav`) |
| `fr` | French | Français | Best-effort optional (`asterisk-core-sounds-fr` / `asterisk-sounds-core-fr-wav`) |
| `de` | German | Deutsch | None — uses bundled custom prompts + native English fallback for tones |
| `ru` | Russian | Русский | Best-effort optional (`asterisk-core-sounds-ru` / `asterisk-sounds-core-ru-wav`) |
| `zh` | Chinese | 中文 | None — uses bundled custom prompts + native English fallback for tones |
| `hi` | Hindi | हिन्दी | None — uses bundled custom prompts + native English fallback for tones |
| `he` | Hebrew | עברית | None — uses bundled custom prompts + native English fallback for tones |
| `ar` | Arabic | العربية | None — uses bundled custom prompts + native English fallback for tones |
| `pt_PT` | Portuguese (Portugal) | Português (Portugal) | None — uses bundled custom prompts + native English fallback for tones |
| `pt_BR` | Portuguese (Brazil) | Português (Brasil) | None — uses bundled custom prompts + native English fallback for tones |

All **72 `.wav` prompts** (6 prompts × 12 languages, paired with **72 `.mp3` preview/archival files**) are committed in this repository and synchronized to `deploy/ansible/roles/asterisk_py_phone_caller/files/sounds/<lang>/`, enabling **100% offline / air-gapped** multi-language Asterisk deployments with zero runtime TTS calls or internet downloads.

> [!NOTE]
> **Portuguese Normalization & Regional Codes (`pt_PT` vs `pt_BR`)**  
> The canonical Asterisk/POSIX directory names are case-sensitive **`pt_PT`** (Portugal) and **`pt_BR`** (Brazil). In application APIs and `generate_dialplan_prompts.py`, bare/unspecified `pt` and `por` (plus Lusophone fallback tags such as `pt-AO`/`pt-MZ`) normalize to **`pt_PT`**, while explicit Brazilian tags (`pt_BR`, `pt-BR`, `pt-Latn-BR`) and Kokoro's Brazilian code `p` normalize to **`pt_BR`**. In Ansible `asterisk_py_phone_caller` preflight validation, exact canonical casing (`pt_PT`, `pt_BR`) is required.

---

## Prompt Catalog (6 Prompts × 12 Languages)

| Prompt Key | Played When | Notes |
| :--- | :--- | :--- |
| `greeting-message` | Call answered, before entering `Stasis(py-phone-caller)` | Introduces the automated alert call |
| `press-4-for-acknowledgement` | `basic` mode (and `advanced` fallback after max repeats or `NO_BACKUP`) | Instructs responder to press `4` to acknowledge |
| `acknowledgement-extended` | `advanced` mode DTMF menu | Instructs responder: `4` = acknowledge, `5` = repeat, `6` = escalate |
| `no-other-oncall-contact` | `advanced` mode DTMF `6` returns `NO_BACKUP` | Informs responder no other untried active on-call contact is available |
| `escalating-to-next-contact` | `advanced` mode DTMF `6` returns `ESCALATED` | Confirms escalation to the next on-call contact before hanging up |
| `goodbye-message` | Hangup after ACK, timeout/no-ACK, or escalation | Replaces Asterisk's English-only `vm-goodbye` so all 12 languages end cleanly |

---

## Directory Layout & Audio Format Specification

```text
assets/generic-audio-for-dialplan/
├── README.md
├── <legacy top-level English *.wav / *.mp3>     # Backward-compatible legacy 5 English files
└── {en,es,it,fr,de,ru,zh,hi,he,ar,pt_PT,pt_BR}/
    ├── greeting-message.{wav,mp3}
    ├── press-4-for-acknowledgement.{wav,mp3}
    ├── acknowledgement-extended.{wav,mp3}
    ├── no-other-oncall-contact.{wav,mp3}
    ├── escalating-to-next-contact.{wav,mp3}
    └── goodbye-message.{wav,mp3}

deploy/ansible/roles/asterisk_py_phone_caller/files/sounds/
└── {en,es,it,fr,de,ru,zh,hi,he,ar,pt_PT,pt_BR}/
    └── *.wav                                    # 72 Asterisk-ready WAVs synced for Ansible
```

- **WAV format (required by Asterisk)**: `8000 Hz`, mono (`1` channel), `16-bit` signed linear PCM (`pcm_s16le`), non-silent.
- **MP3 format**: Matching preview/archival `.mp3` pairs stored under `assets/generic-audio-for-dialplan/<lang>/`.
- **English recording preservation**: The 5 original top-level English recordings (`greeting-message`, `press-4-for-acknowledgement`, `acknowledgement-extended`, `no-other-oncall-contact`, `escalating-to-next-contact`) are preserved byte-for-byte in `en/` unless `--overwrite-existing-en` is explicitly passed to the generator script.

---

## Asterisk Native Sound Lookup & OS Package Fallback

At call start, the dialplan executes `Set(CHANNEL(language)=${DIALPLAN_LANG})` once using the `PPC_DIALPLAN_LANG` channel variable (defaulting to `asterisk_dialplan_language`, `"en"`).

Asterisk's `fileexists_core()` (`main/file.c`) natively searches for every `Playback(...)` and `Read(...)` prompt in the following strict order:

1. `<sounds_base>/<lang>/<file>` *(e.g. `/usr/share/asterisk/sounds/de/greeting-message.wav` or `/usr/share/asterisk/sounds/pt_PT/greeting-message.wav`)*
2. `<sounds_base>/<dialect_base>/<file>` *(if `<lang>` contains a regional/dialect subtag such as `pt_PT` → `pt` or `es_MX` → `es`)*
3. `<sounds_base>/<file>` *(sounds root with no language prefix)*
4. `<sounds_base>/en/<file>` *(Asterisk `DEFAULT_LANGUAGE` fallback)*

Because of this native lookup chain:
- All **6 custom voice prompts** resolve immediately at step **1** (`<sounds_base>/<lang>/`), even for languages without an OS Asterisk core sound pack (`de`, `zh`, `hi`, `he`, `ar`, `pt_PT`, `pt_BR`).
- Non-speech Asterisk utility sounds (`beep`, `silence/1`) automatically fall back through steps **3–4** to English with **no temporary `Set(CHANNEL(language)=en)` switch** and **no symlinks** inside `/usr/share/asterisk/sounds/`.
- In Ansible (`asterisk_py_phone_caller`), optional OS core sound language packs (`es`, `fr`, `it`, `ru`) are installed on a best-effort, non-fatal basis **only** for `asterisk_package_provider == 'distro'` when online (`py_phone_caller_connectivity != 'airgapped'`), leaving AllStarLink and Tucny pinned package sets untouched.

---

## Generating & Verifying Prompts (`generate_dialplan_prompts.py`)

Use [`assets/scripts/audio/generate_dialplan_prompts.py`](../scripts/audio/generate_dialplan_prompts.py) to inspect translations, regenerate any subset of prompts, sync `.wav` assets into the Ansible role, and validate WAV headers (`8000 Hz`, mono, `16-bit` PCM, non-silent) and MP3 files.

### Common CLI Examples

```bash
# 1. Verify all 72 bundled WAVs + MP3s and confirm byte-for-byte sync with the Ansible role
python3 assets/scripts/audio/generate_dialplan_prompts.py --verify

# 2. Print the localized prompt text catalog (JSON) for selected languages
python3 assets/scripts/audio/generate_dialplan_prompts.py --list-catalog --languages es pt_PT pt_BR

# 3. Preview generation actions without modifying any files
python3 assets/scripts/audio/generate_dialplan_prompts.py --languages pt_PT pt_BR --dry-run

# 4. Regenerate specific prompts/languages, sync WAVs into the Ansible role, and verify output
#    (uses regional accents for pt_PT vs pt_BR: Piper pt_PT/pt_BR, Edge TTS pt-PT-RaquelNeural/pt-BR-FranciscaNeural, or gTTS tld="pt"/"com.br")
python3 assets/scripts/audio/generate_dialplan_prompts.py \
  --languages pt_PT pt_BR \
  --prompts goodbye-message greeting-message \
  --engine auto \
  --generate \
  --sync-ansible \
  --verify

# 5. Force a specific TTS engine and speech speed multiplier
#    Supported engines: auto, piper_tts, kokoro_tts, facebook_mms, silero_tts, google_gtts, edge_tts (edge-tts)
python3 assets/scripts/audio/generate_dialplan_prompts.py \
  --languages de \
  --engine piper_tts \
  --speed 0.95 \
  --sync-ansible

# 6. Re-synthesize all 6 English prompts and verify the outputs (including replacing the 5 legacy recordings)
python3 assets/scripts/audio/generate_dialplan_prompts.py \
  --languages en \
  --overwrite-existing-en \
  --generate \
  --sync-ansible \
  --verify
```

`--verify` without `--generate` is verify-only: it checks the existing assets and does not synthesize prompts. Pass both flags to generate and then verify in the same run.

### Converting Custom Studio / Human Recordings Manually

If you record your own `.mp3` or `.wav` prompts, convert them to Asterisk-native PCM WAV with `ffmpeg`:

```bash
ffmpeg -i my-recording.mp3 -ar 8000 -ac 1 -c:a pcm_s16le greeting-message.wav
```

---

## Manual Deployment to Native Asterisk or FreePBX

If you are not using the automated `asterisk_py_phone_caller` Ansible role, copy the language subdirectories directly into your PBX sounds root without changing ownership of the package-managed base directory:

```bash
# Native Linux Asterisk (Debian / Ubuntu / Rocky / AlmaLinux):
SOUNDS_BASE="/usr/share/asterisk/sounds"
# FreePBX:
# SOUNDS_BASE="/var/lib/asterisk/sounds"

for lang in en es it fr de ru zh hi he ar pt_PT pt_BR; do
  sudo install -d -o asterisk -g asterisk -m 0755 "${SOUNDS_BASE}/${lang}"
  sudo install -o asterisk -g asterisk -m 0644 \
    deploy/ansible/roles/asterisk_py_phone_caller/files/sounds/${lang}/*.wav \
    "${SOUNDS_BASE}/${lang}/"
done
```

For complete dialplan, API, and deployment instructions, see:
- **[Asterisk PBX Configuration & Examples (`docs/asterisk-pbx-configuration-guide.md`)](../../docs/asterisk-pbx-configuration-guide.md)**
- **[FreePBX & Asterisk GUI Setup Guide (`docs/freepbx-asterisk-setup-guide.md`)](../../docs/freepbx-asterisk-setup-guide.md)**
- **[Services & Endpoints Reference (`docs/services-and-endpoints.md`)](../../docs/services-and-endpoints.md)**
- **[`asterisk_py_phone_caller` Ansible Role README](../../deploy/ansible/roles/asterisk_py_phone_caller/README.md)**
