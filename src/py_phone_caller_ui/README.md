# Py Phone Caller UI

Flask web UI (`:5000`) for managing voice calls, SMS/SIP `MESSAGE` records, scheduled dispatches, on-call contacts & calendars, users, ARI WebSocket events, live TTS preview, and unified OpenAPI documentation.

## Responsibilities
- Provide login-protected pages (local Argon2id/Piccolo auth or **Keycloak OIDC SSO**) with 3-tier RBAC (`admin`, `operator`, `viewer`).
- Support `Flask-Babel` internationalization across **12 compiled languages** (`en`, `es`, `it`, `fr`, `de`, `ru`, `zh`, `hi`, `pt_PT` Portugal, `pt_BR` Brazil, plus RTL `ar` and `he`; bare `/set_locale/pt` resolves to `pt_PT`).
- Dispatch immediate or scheduled calls with dual-mode **Call Flow Mode** (`Basic` vs `Advanced`: `4` ACK / `5` repeat / `6` live escalation) and **Dialplan Language** (12 localized PBX prompt languages) selectors, plus live **TTS Audio Preview**.
- Display **Managed Calls** with `Advanced` and `Escalated` status pills (`< year 2000` Piccolo sentinel timestamps rendered cleanly as `-`), bulk acknowledgment, CSV export, and **Incident Audit Report** generation.
- Provide non-blocking shared-phone detection (`Shared` badge & live warning via `GET /address_book/api/check_phone`) on the **Address Book** and interactive **On-Call Calendar**.
- Serve `/health`, `/ready`, `/api/cluster_health`, and the unified **`/api/docs`** OpenAPI 3.0 portal.

## Structure
- `app.py`: Flask app, Babel locale selector, OIDC wiring, and blueprint registration.
- `templates/` and `static/`: HTML, CSS, JavaScript, and compiled `translations/` `.mo` catalogs.
- Feature blueprints: `home`, `calls`, `sms`, `schedule_call`, `users`, `ws_events`, `address_book`.

## Configuration
- Uses `py_phone_caller_utils.config` to load `settings.toml`.
- Admin account email uses `[py_phone_caller_ui] ui_admin_user`; explicit one-shot bootstrap uses `UI_USER_RESET_PASSWORD=true` (never silently creates a weak default password).
- Point it with `CALLER_CONFIG_DIR=src/config` or `CALLER_CONFIG=/path/to/settings.toml`.

## Run locally
```bash
export CALLER_CONFIG_DIR=src/config
uv run python -m py_phone_caller_ui.app
# or via entrypoint: ppc-ui
```

## Docker
Build from the **repository root** (`.` context is required for workspace lockfiles):
```bash
docker build -t py-phone-caller-ui -f src/py_phone_caller_ui/Dockerfile .
```

## Cross-References
- [Web UI Operator Tour](../../docs/web-ui-tour/README.md)
- [Enterprise Gateway & Keycloak SSO Guide](../../docs/ENTERPRISE_GATEWAY_AND_IAM_GUIDE.md)
- [Services & Endpoints Reference](../../docs/services-and-endpoints.md)
