# Asterisk Recaller

Background worker that retries failed or unacknowledged calls and triggers backup escalation calls to on-call contacts once the primary call window expires.

## Responsibilities
- Query PostgreSQL (`calls`) for retry candidates under a Redis distributed `call_mutex`, anchoring retry spacing to `GREATEST(first_dial, COALESCE(last_dial, first_dial))`.
- Enforce retry windows (`times_to_dial`, `wait_before_recall_seconds`) and preserve `call_flow`, `lang`, and `dialplan_lang` across retries and backup escalations.
- Guard against overlapping call legs by querying `asterisk_caller` (`GET /active_channels` bulk snapshot + targeted `?channel_id=<id>` re-check against all tracked legs in `calls.asterisk_channels`), skipping retries while a leg is still active and failing open if ARI is unreachable.
- Skip calls already closed via live DTMF `6` escalation (`cycle_done=true`, `escalated=true`).
- Trigger retries and backup cycles via `asterisk_caller` (`/place_call`).

## Configuration
- Uses `py_phone_caller_utils.config` to load `settings.toml`.
- Key settings live under `[asterisk_recaller]`, `[asterisk_call]`, `[call_register]`, and `[database]`.
- Point it with `CALLER_CONFIG_DIR=src/config` or `CALLER_CONFIG=/path/to/settings.toml`.

## Run locally
```bash
export CALLER_CONFIG_DIR=src/config
uv run python -m asterisk_recaller.asterisk_recaller
# or via entrypoint: ppc-asterisk-recaller
```

## Docker
Build from the **repository root** (`.` context is required for workspace lockfiles):
```bash
docker build -t asterisk-recaller -f src/asterisk_recaller/Dockerfile .
```

## Cross-References
- [Architecture & Call Flows Guide](../../docs/architecture-and-call-flows.md)
- [Services & Endpoints Reference](../../docs/services-and-endpoints.md)
