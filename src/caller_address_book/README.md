# Caller Address Book

HTTP service (`:8087`) for managing contacts, on-call rotations, dual-channel voice/SMS numbers, and duplicate-phone detection used by call, escalation, and SMS flows.

## Responsibilities
- Add, modify, and delete contacts (`phone_number` for voice, optional `sms_phone_number` for SMS/SIP `MESSAGE`).
- Fetch active on-call contacts (`on_call_contact`, `contacts_on_call`) ordered by priority and schedule window.
- Perform O(log N) indexed shared-phone lookup (`contact_check_phone` via `idx_address_book_phone_number`) and return non-blocking `duplicate_phone_warning` hints on `contact_add` / `contact_modify`.
- Import and export contacts in CSV format.
- Initialize and migrate the database schema (Piccolo ORM).

## HTTP API
Routes are configured in `settings.toml` under `[caller_address_book]`:
- `POST /<caller_address_book_route_add_contact>` (`contact_add`)
- `PUT /<caller_address_book_route_modify_contact>/{id}` (`contact_modify/{id}`)
- `DELETE /<caller_address_book_route_delete_contact>` (`contact_delete`)
- `GET /<caller_address_book_route_on_call_contact>` (`on_call_contact`)
- `GET /<caller_address_book_route_on_call_contacts>` (`contacts_on_call`)
- `GET /<caller_address_book_route_check_phone>` (`contact_check_phone?phone=...&exclude_id=...`)
- `GET /contacts_export_csv`, `POST /contacts_import_csv`
- `GET /health`, `GET /metrics`, `GET /docs/swagger.json`

## Configuration
- Uses `py_phone_caller_utils.config` to load `settings.toml`.
- Point it with `CALLER_CONFIG_DIR=src/config` or `CALLER_CONFIG=/path/to/settings.toml`.

## Run locally
```bash
export CALLER_CONFIG_DIR=src/config
uv run python -m caller_address_book.caller_address_book
# or via entrypoint: ppc-caller-address-book
```

## Docker
Build from the **repository root** (`.` context is required for workspace lockfiles):
```bash
docker build -t caller-address-book -f src/caller_address_book/Dockerfile .
```

## Cross-References
- [Services & Endpoints Reference](../../docs/services-and-endpoints.md)
- [Architecture & Call Flows Guide](../../docs/architecture-and-call-flows.md)
