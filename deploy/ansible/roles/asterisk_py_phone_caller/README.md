# Shared PBX role

This is the single Asterisk implementation for the shared stack and the
[`legacy PBX wrapper`](../../asterisk_py-phone-caller/README.md). The role has no
dependencies on the Python application, OpenAlert, their configuration files,
or other roles. All four templates render from PBX variables alone.

## Entry points and platforms

See **[`deploy/docs/02-ansible-deployment.md`](../../../docs/02-ansible-deployment.md)** for the full playbook walkthrough and **[Asterisk PBX Configuration & Examples](../../../../docs/asterisk-pbx-configuration-guide.md)** for native configuration anatomy.

Use the shared `deploy/ansible/site.yml` with explicit `stack_deploy_asterisk: true`,
`stack_deploy_py_phone_caller: false`, and `stack_deploy_openalert: false` for a PBX-only
deployment. The shared site's standard platform contract includes Debian 13,
Ubuntu 26.04 (`x86_64` and `aarch64`), Rocky Linux 10, and AlmaLinux 10 AMD64; runtime qualification is tracked in [`deploy/ansible/docs/support-matrix.md`](../../docs/support-matrix.md). The legacy
wrapper opts into `stack_legacy_platform: true` and retains the RedHat package
path. Platform policy belongs to the shared preflight; opt-in providers also
enforce their own narrower distribution/version/architecture contracts.

The optional [AllStarLink provider](../../docs/asterisk-provider.md) supplies pinned
Asterisk packages for Debian 13, with AMD64 installation/API/rerun evidence
and ARM64 architecture support. Set `asterisk_package_provider: allstarlink`
explicitly; there is no automatic provider fallback or replacement.

The explicit `tucny` provider requires online Rocky Linux 10 or AlmaLinux 10 AMD64 even when used
directly. It uses reviewed exact-version Asterisk 22 RPMs, enabled narrow DNF
repositories, a vendored fingerprint-pinned key, packaged WAV sounds, and the
non-radio module allowlist. It never enters the legacy COPR/compiler-dependency
or sound-archive path. See the [provider guide](../../docs/asterisk-provider.md)
for the same-host TOFU identity caveat, unsigned metadata, upgrade procedure and
offline/online validation status. Use the strict shared platform entry point;
do not bypass its checks with a distribution override.

The default `distro` route uses `apt`; RedHat-family systems retain `dnf`, EPEL,
CRB/PowerTools, and the existing Enterprise Linux 10+ COPR selection. This role
does not compile Asterisk or clone build inputs. Repository package versions are
not frozen here; deployments needing exact package reproducibility must use
appropriately pinned repositories. Collection versions are pinned in
`deploy/ansible/requirements.yml`; this role uses `community.general` and
`ansible.builtin` only.

Ubuntu 26.04 LTS uses its own `resolute/universe` distro packages or an external
PBX, never the Debian AllStarLink repository. The Debian-family distro route
requires existing APT candidates for every dependency before any role mutation;
prepare repositories/indexes externally if the read-only check fails. Observed
Ubuntu package metadata and runtime limits are recorded in the provider guide.

## Public variables

Existing names are retained for inventory compatibility.

| Variable | Role default / purpose |
| --- | --- |
| `asterisk_package_provider` | `distro`; opt-in `allstarlink` for Debian 13 or `tucny` for online Rocky Linux 10 / AlmaLinux 10 AMD64 |
| `asterisk_allstarlink_version` | `2:22.10.1+asl3-3.10.8-1.deb13`; exact three-package pin |
| `asterisk_tucny_version` | `22.9.0-1.el10`; exact core, PJSIP, CURL and selected/previously managed IAX2 RPM version-release |
| `asterisk_tucny_sounds_version` | `1.6.1-1.el10`; exact English core metadata and WAV RPM version-release |
| `asterisk_sip_trunk_enabled` | `true` for compatibility; set `false` to prevent trunk registration during isolated tests |
| `asterisk_http_enabled` | `"yes"` |
| `asterisk_http_bindaddr`, `asterisk_http_bindport` | `0.0.0.0`, `8088` |
| `ari_app_name`, `ari_username` | `py-phone-caller` |
| `ari_password` | `CHANGE_ME`; supply a Vault-protected value |
| `sip_provider_host`, `sip_provider_port` | `sip.messagenet.it`, `5061` |
| `sip_username`, `sip_password`, `sip_contact_user` | `CHANGE_ME`; override for the selected trunk |
| `asterisk_sip_bindaddr` | `0.0.0.0:5060` |
| `callback_service_url` | `http://127.0.0.1:8083`; used by dialplan callbacks, not probed at deployment |
| `asterisk_context`, `asterisk_extension` | `py-phone-caller`, `3216` |
| `asterisk_call_flow_mode` | `"basic"`; default dual-mode dialplan mode (`"basic"` = DTMF `4` ACK, `"advanced"` = `4` ACK / `5` repeat / `6` live escalation via `/escalate`) |
| `asterisk_call_flow_max_repeats` | `3`; max DTMF `5` alert replays allowed in `adv_menu` |
| `asterisk_dialplan_language` | `"en"`; default dialplan language used when channel variable `PPC_DIALPLAN_LANG` is empty (auto-wired from `py_phone_caller_config.asterisk_call.dialplan_language` in `deploy/ansible/tasks/combined_pbx.yml`). Preflight enforces exact canonical casing (`pt_PT`, `pt_BR`), whereas application APIs also accept aliases (`pt`, `por`, `pt-BR`, `p`) |
| `asterisk_dialplan_languages` | All **12** supported canonical codes (`en`, `es`, `it`, `fr`, `de`, `ru`, `zh`, `hi`, `he`, `ar`, `pt_PT`, `pt_BR`); creates `{{ asterisk_sounds_base_dir }}/<lang>/` and deploys all 6 `.wav` prompts per language (**72 `.wav` files** total). Preflight requires exact canonical casing (`pt_PT`, `pt_BR`) |
| `asterisk_install_core_sound_languages` | `true`; enables best-effort, non-fatal installation of available non-English OS core sound packs (`es`, `fr`, `it`, `ru`) strictly on online `distro` hosts (skipped for `airgapped`, `allstarlink`, and `tucny`) |
| `asterisk_sounds_base_dir` | `/usr/share/asterisk/sounds`; base Asterisk sounds root under which `<lang>/` directories are created |
| `local_sip`, `local_iax` | Both `false` in the role; legacy wrapper enables both |
| `local_sip_exten`, `local_iax_exten` | Both `2500` in the role; legacy wrapper uses IAX `2600` |
| `local_sip_pass`, `local_iax_pass` | `change_me`; supply Vault-protected values when enabled |
| `asterisk_sip_exten_1000_enabled` | `false`; set `true` to provision ready-to-use local SIP extension `1000` with an auto-generated random password logged during execution |
| `asterisk_sip_exten_1000` | `"1000"`; numeric extension identifier (must not collide with `asterisk_extension`, `local_sip_exten`, or `local_iax_exten`) |
| `asterisk_sip_exten_1000_password_length` | `24` (valid range `16`–`128`); alphanumeric random password persisted in `pjsip_py_phone_caller.conf` for `changed=0` idempotency |
| `asterisk_sip_exten_1000_log_password` | `true`; prints username/password and transport details in Ansible output (set `false` to suppress) |
| `asterisk_sip_exten_1000_rotate_password` | `false`; set `true` to force-generate a new random password |
| `asterisk_sip_exten_1000_qualify_frequency` | `0`; disables SIP `OPTIONS` qualification pings that can mark mobile/VPN softphones `Unavail` |
| `asterisk_iax_bindaddr`, `asterisk_iax_bindport` | `127.0.0.1`, `4569`; canonical loopback/RFC1918 IPv4 only, UDP port 1–65535 |
| `custom_audio_files` | `greeting-message.wav`, `press-4-for-acknowledgement.wav`, `acknowledgement-extended.wav`, `no-other-oncall-contact.wav`, `escalating-to-next-contact.wav`, `goodbye-message.wav` |
| `asterisk_core_sounds_version` | `1.6.1`, RedHat missing-sounds fallback only |
| `asterisk_core_sounds_sha256` | Empty by default; required trusted SHA-256 for that fallback |

OS-specific paths, package lists, account and service names remain in `vars/`.
The ARI application name feeds `Stasis()` and the SIP sections. The configured
`asterisk_context` feeds the dialplan and both optional local endpoint types.
`callback_service_url` is independent of Python settings and must identify the
actual callback service. Local SIP and IAX extension numbers must not collide
when both are enabled.

Enabled local endpoints require numeric identifiers and 16–128 character
config-safe passwords (letters, digits, or `_~!@$%^&*()+,.:/?=-`); placeholders,
newlines and configuration delimiters are rejected before mutations. The legacy
wrapper's enabled endpoints therefore need real Vault-protected passwords.
IAX requires call tokens and disables peer qualification. Its module is explicitly
selected, and runtime verification only inspects its loaded peer, module and UDP
listener; it never registers a device or dispatches a call.

When `asterisk_sip_exten_1000_enabled: true` is selected, the role generates a
cryptographically random alphanumeric password (24 characters by default),
persists it in `pjsip_py_phone_caller.conf` so unchanged reruns remain `changed=0`
(use `asterisk_sip_exten_1000_rotate_password: true` to rotate it), verifies that
Asterisk loaded the PJSIP endpoint in `asterisk_context` without sending calls,
and prints the ready-to-use SIP username, password, and UDP transport details in
the Ansible execution log (unless `asterisk_sip_exten_1000_log_password: false`).

## Sound download & multi-language deployment contract

Before packages, users, directories, or configuration are changed, legacy RedHat `distro`
preflight checks for `{{ asterisk_sounds_dir }}/beep.wav`. If it is absent, supply
a fixed numeric release version and a **trusted 64-hex-character SHA-256**.
No digest is fabricated, no mutable `current` URL is used, and download or
extraction failures are fatal.

The URL is
`https://downloads.asterisk.org/pub/telephony/sounds/releases/asterisk-core-sounds-en-wav-VERSION.tar.gz`.
`get_url` verifies the supplied SHA-256 in the root-owned
`/var/cache/asterisk-core-sounds` directory before extraction into the actual
sound directory. The service account cannot replace files in this download
cache. Existing core sounds are not automatically replaced; Debian uses its
packaged core sounds.

Tucny instead installs both signed `asterisk-sounds-core-en` and
`asterisk-sounds-core-en-wav` RPMs and verifies `/usr/share/asterisk/sounds/beep.wav`.
It uses `/usr/share/asterisk/sounds` for compatibility root prompts, with no tarball fallback.

### Multi-language dialplan lookup, ownership & optional OS core sound packs

- **Single `CHANNEL(language)` lookup & DTMF barge-in**: `templates/extensions.conf.j2` resolves `DIALPLAN_LANG` from `${PPC_DIALPLAN_LANG}` (defaulting to `asterisk_dialplan_language`, `"en"`), calls `Set(CHANNEL(language)=${DIALPLAN_LANG})` once at call start, keeps `Playback(greeting-message)` and `Stasis(...)` alert playback uninterruptible, and uses `Read(get,press-4-for-acknowledgement&beep,1,,,5)` (`basic_menu`) and `Read(get,acknowledgement-extended&beep,1,,,5)` (`adv_menu`) so responders can press DTMF `4` (or `5`/`6` in `advanced` mode) immediately during localized prompts, during `beep`, or within the 5-second timeout while logging `NoOp` diagnostics (`${get}`, `${READSTATUS}`, `${RES}`, `${ESC_RES}`). It plays localized `goodbye-message` instead of English-only `vm-goodbye`. Asterisk's native `fileexists_core()` (`main/file.c`) searches **`<lang>` → dialect base → root (no language) → `en` (`DEFAULT_LANGUAGE`)**, so the non-speech utility tone (`beep`) falls back automatically to English with **no temporary `CHANNEL(language)=en` switches** and **no symlinks** in `/usr/share/asterisk/sounds/`.
- **Guaranteed custom prompts & root ownership safety**: For every language in `asterisk_dialplan_languages` (all **12 codes** by default, **72 bundled `.wav` files**), `tasks/configure.yml` creates `{{ asterisk_sounds_base_dir }}/<lang>/` owned by `asterisk:asterisk` (`0755`) and deploys all 6 bundled `.wav` files (`0644`) from `files/sounds/<lang>/` (retaining warning-and-skip behavior if any file is absent). On Debian and RedHat `distro` (`asterisk_sounds_base_dir != asterisk_sounds_dir`), `/usr/share/asterisk/sounds` is only ensured as `state: directory` without mutating its package-managed `root:root` ownership, and default-language root fallback `.wav` files are deployed with `0644` preserving root ownership; on Tucny (`asterisk_sounds_dir == /usr/share/asterisk/sounds`), Tucny `asterisk:asterisk` ownership compatibility is preserved.
- **Provider constraints & best-effort OS packs**: Optional non-English OS Asterisk core sound language packs (`es`, `fr`, `it`, `ru` in `vars/Debian.yml` and `vars/RedHat.yml`) run **only** when `asterisk_package_provider == 'distro'`, `asterisk_install_core_sound_languages: true`, and `py_phone_caller_connectivity != 'airgapped'`. Local package metadata is probed with zero network I/O (`apt-cache policy` on Debian; `dnf -C repoquery` on RedHat), and available candidates install with `update_cache: false` and `timeout: 60` inside a non-fatal `block`/`rescue`. Pinned `allstarlink` and `tucny` package transactions are never touched. Languages without OS packs (`de`, `zh`, `hi`, `he`, `ar`, `pt_PT`, `pt_BR`) still receive all 6 custom `.wav` prompts and rely on Asterisk's native English fallback for core utility tones (`beep`).
- **Audio regeneration & verification**: See [`assets/generic-audio-for-dialplan/README.md`](../../../../assets/generic-audio-for-dialplan/README.md) and [`assets/scripts/audio/generate_dialplan_prompts.py`](../../../../assets/scripts/audio/generate_dialplan_prompts.py).

## Configuration and operational safety

The role manages `extensions_py_phone_caller.conf`, `pjsip_py_phone_caller.conf`,
`ari_py_phone_caller.conf`, and `iax_py_phone_caller.conf`, then inserts `#include`
lines into the corresponding base files without replacing unrelated content in
the `distro` route. AllStarLink and Tucny fresh installations instead use role-owned base
include roots and a non-radio module allowlist; see its provider guide.
Templates and base configuration edits suppress both logs and diffs, including
pre-existing base-file secrets. Managed configuration uses mode `0640`;
INI edits do not create plaintext backups.

Notifications are change-driven. Partial configurations and ARI settings reload
Asterisk. Package, HTTP listener, and `chan_sip` disablement changes can restart
it; IAX listener/module changes also restart it, while SELinux port updates do not.
Handler errors fail the deployment rather than
being ignored. Check mode no longer forces RedHat repository/package changes;
verified archive extraction is skipped in check mode. Existing live PBX services
and other unmanaged configuration are not backed up or rolled back by this role.

The inherited HTTP bind and credential placeholders remain compatibility
defaults, not secure production recommendations. Set real credentials, restrict
the network, and review transport changes with the PBX operator. In particular,
PJSIP transport changes may require a scheduled restart beyond a normal reload.
Applying the role can cause the configured trunk to register: live validation
requires explicit operator authorization even if no call is placed.

## Offline validation

`deploy/ansible/tests/test_pbx_roles.py` covers PBX-only wrapper selectors, legacy
Vault mappings, pinned requirements, independent template rendering, configured
contexts, protected outputs, non-destructive includes, notification behavior,
download pinning, multi-language dialplan (`PPC_DIALPLAN_LANG`, single
`CHANNEL(language)`, `goodbye-message`), DTMF barge-in `Read(get,...&beep,1,,,5)`
menus with `NoOp` diagnostics (`${get}`, `${READSTATUS}`, `${RES}`, `${ESC_RES}`),
12-language × 6-prompt (**72 `.wav` files**) sound deployment,
canonical `pt_PT`/`pt_BR` preflight validation, root ownership preservation, and `distro`/airgap provider guards for optional OS
core sound packs. Synthetic localhost Ansible checks cover task syntax,
Ubuntu/provider and credential preflight, missing APT candidates, legacy/inventory
variable loading, multi-language sound deployment idempotence, and enabled/disabled
IAX rerun idempotence on temporary files.
Only temporary fixture configuration is edited; no PBX probes, downloads, calls,
messages, package installation, or service changes are performed.

`deploy/ansible/tests/test_tucny_provider.py` adds RPM ownership/version guard,
fingerprint/hash, exact-package and repository policy contracts plus real offline
Ansible preflight and idempotent repository/private-configuration rendering.

`vars_plugins/pbx_legacy_vars.py` is enabled only by the legacy `ansible.cfg` to
preserve playbook-adjacent variable lookup across `import_playbook`. It delegates
Vault and group/host matching to Ansible's built-in `host_group_vars` loader;
the shared configuration must not enable it for new deployments.