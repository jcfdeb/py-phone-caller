"""
Home blueprint for the Py Phone Caller UI.

Provides the landing page with NOC Telemetry dashboard, wallboard mode,
real-time Server-Sent Events (SSE) telemetry stream, and diagnostic test dispatches.
"""

import asyncio
import json
import logging
import re
from typing import Any, Dict

import aiohttp
from flask import Blueprint, Response, jsonify, redirect, render_template, request, session, url_for
from flask_login import login_required, logout_user

from py_phone_caller_utils.config import settings
from py_phone_caller_utils.checksums import gen_msg_chk_sum
from py_phone_caller_utils.dialplan_languages import parse_explicit_dialplan_language
from py_phone_caller_utils.event_bus import subscribe_events
from .health import get_cluster_health
from .telemetry import get_noc_dashboard_metrics
from py_phone_caller_utils.web.swagger import generate_unified_swagger_portal_html

logger = logging.getLogger(__name__)

home_blueprint = Blueprint(
    "home_blueprint",
    __name__,
    template_folder="templates/home",
)


@home_blueprint.route("/logout")
@login_required
def logout():
    auth_provider = session.get("auth_provider")
    id_token = session.get("id_token")
    logout_user()
    session.clear()

    if auth_provider == "oauth2":
        from py_phone_caller_utils.auth.oidc import get_oidc_client
        oidc = get_oidc_client()
        if oidc.is_configured:
            return redirect(oidc.get_logout_url(id_token=id_token))

    return redirect(url_for("login_blueprint.login"))


@home_blueprint.route("/api/dashboard_metrics")
@login_required
async def api_dashboard_metrics():
    """
    Returns real-time telemetry metrics in JSON format for the NOC Dashboard auto-refresh.
    """
    metrics = await get_noc_dashboard_metrics()
    return jsonify(metrics)


_OPENAPI_SERVICE_SPECS: Dict[str, tuple[str, str, str, str, int]] = {
    "alerts": ("caller_prometheus_webhook", "prometheus_webhook_http_scheme", "prometheus_webhook_host", "prometheus_webhook_port", 8084),
    "telephony": ("asterisk_call", "asterisk_call_http_scheme", "asterisk_call_host", "asterisk_call_port", 8081),
    "sms": ("caller_sms", "caller_sms_http_scheme", "caller_sms_host", "caller_sms_port", 8085),
    "contacts": ("caller_address_book", "caller_address_book_http_scheme", "caller_address_book_host", "caller_address_book_port", 8087),
    "schedules": ("scheduled_calls", "scheduled_calls_http_scheme", "scheduled_calls_host", "scheduled_calls_port", 8086),
    "audio": ("generate_audio", "generate_audio_http_scheme", "generate_audio_host", "generate_audio_port", 8082),
    "registry": ("call_register", "call_register_http_scheme", "call_register_host", "call_register_port", 8083),
}


def _resolve_internal_service_base_url(service_slug: str) -> str | None:
    """Resolves the internal loopback/cluster base URL for an allowlisted microservice."""
    spec = _OPENAPI_SERVICE_SPECS.get(service_slug)
    if spec is None:
        return None
    section_name, scheme_key, host_key, port_key, default_port = spec
    section = settings.get(section_name, {})
    scheme = str(section.get(scheme_key) or "http").strip().lower()
    if scheme not in ("http", "https"):
        scheme = "http"
    host = str(section.get(host_key) or "127.0.0.1").strip()
    if host in ("", "0.0.0.0", "::"):
        host = "127.0.0.1"
    raw_port = section.get(port_key)
    try:
        port = int(raw_port) if raw_port is not None and str(raw_port).strip() else default_port
    except (TypeError, ValueError):
        port = default_port
    return f"{scheme}://{host}:{port}"


from contextlib import asynccontextmanager
from urllib.parse import urlparse, urlunparse


def _loopback_fallback_url(url: str) -> str | None:
    """Returns a 127.0.0.1 equivalent URL if url points to a non-loopback host, else None."""
    parsed = urlparse(url)
    if parsed.hostname and parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        netloc = f"127.0.0.1:{parsed.port}" if parsed.port else "127.0.0.1"
        return urlunparse(parsed._replace(netloc=netloc))
    return None


@asynccontextmanager
async def _aiohttp_get_with_loopback_fallback(session_http: aiohttp.ClientSession, url: str):
    """Performs an internal GET context manager, retrying once against 127.0.0.1 if the host fails."""
    try:
        ctx = session_http.get(url)
        resp = await ctx.__aenter__()
    except (aiohttp.ClientError, OSError):
        fallback_url = _loopback_fallback_url(url)
        if not fallback_url:
            raise
        ctx = session_http.get(fallback_url)
        resp = await ctx.__aenter__()
    try:
        yield resp
    except BaseException as exc:
        if not await ctx.__aexit__(type(exc), exc, exc.__traceback__):
            raise
    else:
        await ctx.__aexit__(None, None, None)


async def _post_make_audio_with_fallback(
    session_http: aiohttp.ClientSession, audio_host: str, audio_port: int | str, gen_params: dict
) -> None:
    """Pre-generates audio via generate_audio, retrying once against 127.0.0.1 if the host fails."""
    url = f"http://{audio_host}:{audio_port}/make_audio"
    try:
        await session_http.post(url, params=gen_params)
    except (aiohttp.ClientError, OSError):
        fallback_url = _loopback_fallback_url(url)
        if not fallback_url:
            raise
        await session_http.post(fallback_url, params=gen_params)


@home_blueprint.route("/api/docs")
@home_blueprint.route("/api/docs/")
def api_docs_portal():
    """
    Unified OpenAPI 3.0 Developer Portal aggregating all microservices.
    Allows interactive 'Try it out' and Keycloak Bearer token authentication.
    """
    html = generate_unified_swagger_portal_html()
    return Response(html, mimetype="text/html")


@home_blueprint.route("/api/v1/<service_slug>/docs/swagger.json")
async def api_v1_service_swagger_json(service_slug: str):
    """
    Read-only BFF proxy for microservice OpenAPI 3.0 JSON specifications.

    Enables all links in /api/docs to work over the single public HTTPS origin
    in standalone and air-gapped deployments (without Apache APISIX) while keeping
    internal microservice ports (8081-8087) bound strictly to loopback/private LAN.
    """
    base_url = _resolve_internal_service_base_url(service_slug)
    if base_url is None:
        return jsonify({"error": f"Unknown API documentation service '{service_slug}'"}), 404

    target_url = f"{base_url}/docs/swagger.json"
    try:
        timeout = aiohttp.ClientTimeout(total=3.0)
        async with aiohttp.ClientSession(timeout=timeout) as session_http:
            async with _aiohttp_get_with_loopback_fallback(session_http, target_url) as resp:
                if resp.status == 200:
                    payload = await resp.json(content_type=None)
                    return jsonify(payload), 200
                return jsonify(
                    {
                        "error": f"Upstream service '{service_slug}' returned HTTP {resp.status}",
                        "service": service_slug,
                    }
                ), 502
    except Exception as exc:
        logger.warning("OpenAPI spec proxy failed for %s (%s): %s", service_slug, target_url, exc)
        return jsonify(
            {
                "error": f"Upstream service '{service_slug}' OpenAPI specification is unreachable",
                "service": service_slug,
            }
        ), 502


@home_blueprint.route("/api/cluster_health")
@login_required
async def api_cluster_health():
    """
    Returns real-time gateway and microservice cluster health HUD data in JSON format.
    """
    health = await get_cluster_health()
    return jsonify(health)


@home_blueprint.route("/api/telemetry_stream")
@login_required
def telemetry_stream():
    """
    Server-Sent Events (SSE) stream endpoint.
    Streams live telemetry metrics and telephony state transitions in real time.
    Uses a thread-safe synchronous generator compatible with WSGI servers.
    """
    def event_generator():
        import queue
        import threading
        import time

        try:
            initial_metrics = asyncio.run(get_noc_dashboard_metrics())
            yield f"event: metrics\ndata: {json.dumps(initial_metrics)}\n\n"
        except Exception as exc:
            logger.debug("Failed to fetch initial telemetry metrics: %s", exc)

        q = queue.Queue(maxsize=100)
        stop_event = threading.Event()

        def listener():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

            async def _sub():
                try:
                    async for ev in subscribe_events():
                        if stop_event.is_set():
                            break
                        fresh = await get_noc_dashboard_metrics()
                        q.put((ev, fresh))
                except Exception as sub_err:
                    logger.debug("SSE telemetry subscriber exited: %s", sub_err)

            try:
                loop.run_until_complete(_sub())
            finally:
                loop.close()

        t = threading.Thread(target=listener, daemon=True)
        t.start()

        last_metrics_refresh = time.time()
        try:
            while not stop_event.is_set():
                try:
                    item = q.get(timeout=1.0)
                    ev, fresh = item
                    yield f"event: telephony_event\ndata: {json.dumps(ev)}\n\n"
                    yield f"event: metrics\ndata: {json.dumps(fresh)}\n\n"
                    last_metrics_refresh = time.time()
                except queue.Empty:
                    now = time.time()
                    if now - last_metrics_refresh >= 15.0:
                        last_metrics_refresh = now
                        try:
                            fresh = asyncio.run(get_noc_dashboard_metrics())
                            yield f"event: metrics\ndata: {json.dumps(fresh)}\n\n"
                        except Exception:
                            pass
                    # Heartbeat comment every 1.0s to instantly catch client disconnects (broken pipe)
                    yield ": keep-alive\n\n"
        except (GeneratorExit, StopIteration, BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            stop_event.set()
    return Response(
        event_generator(),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


async def _parse_aiohttp_json(resp: aiohttp.ClientResponse) -> dict:
    """Safely parse an aiohttp response body as JSON, falling back to plain text."""
    try:
        parsed = await resp.json()
        return parsed if isinstance(parsed, dict) else {"message": str(parsed)}
    except (aiohttp.ContentTypeError, ValueError, TypeError):
        raw_text = ""
        try:
            text_val = await resp.text()
            if isinstance(text_val, str):
                raw_text = text_val.strip()
        except Exception:
            raw_text = ""
        return {"error": raw_text or f"HTTP {resp.status} ({resp.content_type})"}


@home_blueprint.route("/api/diagnostics/test_sms", methods=["POST"])
@login_required
async def test_sms_dispatch():
    """
    Triggers an immediate test SMS via caller_sms microservice.
    """
    data = request.get_json(silent=True) or request.form
    phone = (data.get("phone") or "").strip()
    message = (data.get("message") or "py-phone-caller diagnostic test SMS").strip()

    if not phone:
        return jsonify({"success": False, "error": "Phone number is required."}), 400

    sms_port = getattr(settings.caller_sms, "caller_sms_port", 8085)
    sms_route = str(getattr(settings.caller_sms, "caller_sms_app_route", "send_sms")).lstrip("/")
    url = f"http://127.0.0.1:{sms_port}/{sms_route}"

    try:
        async with aiohttp.ClientSession() as session_http:
            async with session_http.post(url, json={"phone": phone, "message": message}, timeout=10.0) as resp:
                resp_json = await _parse_aiohttp_json(resp)
                if resp.status == 200 and resp_json.get("status", 200) == 200:
                    return jsonify({"success": True, "details": resp_json, "service": "caller_sms", "target": phone})
                error_status = resp.status if resp.status != 200 else int(resp_json.get("status", 500))
                return jsonify({
                    "success": False,
                    "error": resp_json.get("error", resp_json.get("message", f"HTTP {error_status} - SMS rejected")),
                    "details": resp_json
                }), error_status
    except Exception as exc:
        logger.exception("Failed to dispatch diagnostic test SMS: %s", exc)
        return jsonify({"success": False, "error": f"caller_sms connection error: {exc}"}), 500


@home_blueprint.route("/api/diagnostics/test_call", methods=["POST"])
@login_required
async def test_call_dispatch():
    """
    Triggers an immediate test phone call via asterisk_caller.
    """
    data = request.get_json(silent=True) or request.form
    phone = (data.get("phone") or "").strip()
    message = (data.get("message") or "This is a diagnostic test call from py-phone-caller.").strip()
    lang = (data.get("language") or data.get("lang") or "").strip()
    try:
        dialplan_lang = parse_explicit_dialplan_language(data.get("dialplan_lang"))
    except ValueError as err:
        return jsonify({"success": False, "error": str(err)}), 400
    call_flow = (data.get("call_flow") or "").strip().lower()

    if not phone:
        return jsonify({"success": False, "error": "Phone number is required."}), 400

    try:
        if message:
            chksum = await gen_msg_chk_sum(message)
            audio_host = str(settings.get("generate_audio.generate_audio_host") or "127.0.0.1").strip()
            if audio_host in ("", "0.0.0.0", "::"):
                audio_host = "127.0.0.1"
            audio_port = settings.get("generate_audio.generate_audio_port") or 8082
            gen_params = {"message": message, "msg_chk_sum": chksum}
            if lang:
                gen_params["lang"] = lang
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session_http:
                await _post_make_audio_with_fallback(session_http, audio_host, audio_port, gen_params)
    except Exception as tts_err:
        logger.warning("Pre-generation of test call audio failed: %s", tts_err)

    call_port = getattr(settings.asterisk_call, "asterisk_call_port", 8081)
    call_route = str(getattr(settings.asterisk_call, "asterisk_call_app_route_place_call", "place_call")).lstrip("/")
    url = f"http://127.0.0.1:{call_port}/{call_route}"

    payload = {
        "phone": phone,
        "message": message,
    }
    if lang:
        payload["lang"] = lang
        payload["language"] = lang
    if dialplan_lang:
        payload["dialplan_lang"] = dialplan_lang
    if call_flow:
        payload["call_flow"] = call_flow

    try:
        async with aiohttp.ClientSession() as session_http:
            async with session_http.post(url, json=payload, timeout=10.0) as resp:
                resp_json = await _parse_aiohttp_json(resp)
                if resp.status == 200 and resp_json.get("status", 200) == 200:
                    return jsonify({"success": True, "details": resp_json, "service": "asterisk_caller", "target": phone})
                error_status = resp.status if resp.status != 200 else int(resp_json.get("status", 500))
                return jsonify({
                    "success": False,
                    "error": resp_json.get("error", resp_json.get("message", f"HTTP {error_status} - Call rejected")),
                    "details": resp_json
                }), error_status
    except Exception as exc:
        logger.exception("Failed to dispatch diagnostic test call: %s", exc)
        return jsonify({"success": False, "error": f"asterisk_caller connection error: {exc}"}), 500


@home_blueprint.route("/wallboard")
@login_required
async def wallboard():
    """
    Renders high-contrast 24/7 NOC Wallboard mode optimized for TV / wall monitors.
    """
    metrics = await get_noc_dashboard_metrics()
    return render_template("wallboard.html", metrics=metrics)


@home_blueprint.route("/")
@login_required
async def home():
    """
    Renders the NOC Dashboard home page for authenticated users,
    providing telemetry KPIs, lifecycle breakdowns, gateway health HUD, and navigation links.

    Returns:
        flask.Response: The rendered HTML home page.
    """
    metrics = await get_noc_dashboard_metrics()
    cluster_health = await get_cluster_health()

    return render_template(
        "home.html",
        metrics=metrics,
        cluster_health=cluster_health,
        home_url=url_for("home_blueprint.home"),
        calls_url=url_for("calls_blueprint.calls"),
        ws_events_url=url_for("ws_events_blueprint.ws_events"),
        schedule_call_url=url_for("schedule_call_blueprint.schedule_call"),
        users_url=url_for("users_blueprint.users"),
        address_book_url=url_for("address_book_blueprint.address_book"),
        logout_url=url_for("home_blueprint.logout"),
    )


@home_blueprint.route("/api/audio_proxy/<filename>")
@login_required
async def api_audio_proxy(filename: str):
    """
    Proxies TTS audio preview requests from the browser to the generate_audio service.
    Avoids CORS issues and ensures LAN services remain protected.
    """
    if not re.match(r"^[a-zA-Z0-9_\-.]+\.wav$", filename):
        return jsonify({"error": "Invalid audio filename"}), 400

    audio_host = str(settings.get("generate_audio.generate_audio_host") or "127.0.0.1").strip()
    if audio_host in ("", "0.0.0.0", "::"):
        audio_host = "127.0.0.1"
    audio_port = settings.get("generate_audio.generate_audio_port") or 8082

    target_url = f"http://{audio_host}:{audio_port}/audio/{filename}"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as session_http:
            async with _aiohttp_get_with_loopback_fallback(session_http, target_url) as resp:
                if resp.status == 200:
                    data = await resp.read()
                    return Response(data, mimetype="audio/wav")
                return jsonify({"error": "Audio file not found or still generating", "status": resp.status}), resp.status
    except Exception as exc:
        logger.warning(f"Audio proxy connection failed for {target_url}: {exc}")
        return jsonify({"error": f"Audio service unreachable: {exc}"}), 502


@home_blueprint.route("/api/languages")
async def api_languages():
    """
    Proxies language discovery requests from the browser to generate_audio (/languages).
    Returns available languages for the active TTS engine with safe fallback.
    """
    audio_host = str(settings.get("generate_audio.generate_audio_host") or "127.0.0.1").strip()
    if audio_host in ("", "0.0.0.0", "::"):
        audio_host = "127.0.0.1"
    audio_port = settings.get("generate_audio.generate_audio_port") or 8082

    target_url = f"http://{audio_host}:{audio_port}/languages"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as session_http:
            async with _aiohttp_get_with_loopback_fallback(session_http, target_url) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return jsonify(data)
                return jsonify({"error": "Failed to fetch languages", "status": resp.status}), resp.status
    except Exception as exc:
        logger.warning(f"Languages proxy connection failed for {target_url}: {exc}")
        default_lang = settings.get("generate_audio.facebook_mms_language_code") or "spa"
        return jsonify({
            "active_engine": settings.get("generate_audio.tts_engine", "facebook_mms"),
            "default_language": default_lang,
            "languages": [
                {"code": default_lang, "name": default_lang.upper(), "is_default": True, "ready": True}
            ],
            "installed_models": {},
        })


@home_blueprint.route("/api/global_search")
@login_required
async def api_global_search():
    """
    Universal search API for Command Palette (Ctrl+K).
    Returns matches across Contacts, Calls, and Navigation targets.
    """
    query = request.args.get("q", "").strip().lower()
    results = []

    nav_links = [
        {"title": "NOC Dashboard", "category": "Navigation", "icon": "bi-speedometer2", "url": url_for("home_blueprint.home")},
        {"title": "24/7 Wallboard", "category": "Navigation", "icon": "bi-display", "url": url_for("home_blueprint.wallboard")},
        {"title": "Managed Calls", "category": "Navigation", "icon": "bi-telephone-inbound", "url": url_for("calls_blueprint.calls")},
        {"title": "Incident Audit Report", "category": "Navigation", "icon": "bi-shield-check", "url": url_for("calls_blueprint.audit_report")},
        {"title": "Schedule Call", "category": "Navigation", "icon": "bi-calendar-plus", "url": url_for("schedule_call_blueprint.schedule_call")},
        {"title": "Address Book & Duty Roster", "category": "Navigation", "icon": "bi-journal-bookmark", "url": url_for("address_book_blueprint.address_book")},
        {"title": "SMS Gateway & Logs", "category": "Navigation", "icon": "bi-chat-dots", "url": url_for("sms_blueprint.sms")},
        {"title": "Asterisk WS Events", "category": "Navigation", "icon": "bi-broadcast-pin", "url": url_for("ws_events_blueprint.ws_events")},
        {"title": "User Management", "category": "Navigation", "icon": "bi-people", "url": url_for("users_blueprint.users")},
        {"title": "OpenAPI Developer Portal", "category": "API", "icon": "bi-code-square", "url": "/api/docs"},
    ]

    for item in nav_links:
        if not query or query in item["title"].lower():
            results.append(item)

    try:
        from py_phone_caller_utils.py_phone_caller_db.py_phone_caller_piccolo_app.tables import AddressBook
        contacts = await AddressBook.select()
        for c in contacts:
            name = f"{c.get('name', '')} {c.get('surname', '')}".strip()
            phone = c.get("phone_number", "") or ""
            city = c.get("city", "") or ""
            searchable = f"{name} {phone} {city}".lower()
            if query and query in searchable:
                results.append({
                    "title": name or phone,
                    "subtitle": f"{phone} ({city})" if city else phone,
                    "category": "Address Book",
                    "icon": "bi-person-badge",
                    "url": f"{url_for('address_book_blueprint.address_book')}?search={phone}",
                })
    except Exception as exc:
        logger.debug(f"Search contacts failed: {exc}")

    try:
        from py_phone_caller_utils.py_phone_caller_db.py_phone_caller_piccolo_app.tables import Calls
        calls = await Calls.select().order_by(Calls.first_dial, ascending=False).limit(20)
        for c in calls:
            phone = c.get("phone", "") or ""
            msg = c.get("message", "") or ""
            chan = c.get("asterisk_chan", "") or ""
            searchable = f"{phone} {msg} {chan}".lower()
            if query and query in searchable:
                results.append({
                    "title": f"Call to {phone}",
                    "subtitle": (msg[:60] + "...") if len(msg) > 60 else msg,
                    "category": "Calls",
                    "icon": "bi-telephone-outbound",
                    "url": f"{url_for('calls_blueprint.calls')}?search={phone}",
                })
    except Exception as exc:
        logger.debug(f"Search calls failed: {exc}")

    return jsonify({"results": results[:15]})


@home_blueprint.route("/api/quick_oncall_status")
@login_required
async def api_quick_oncall_status():
    """
    Returns current active on-call responders and enables rapid toggle.
    """
    from py_phone_caller_utils.py_phone_caller_db.py_phone_caller_piccolo_app.tables import AddressBook
    from datetime import UTC, datetime
    now_utc = datetime.now(UTC)

    active_contacts = []
    all_contacts = []
    try:
        contacts = await AddressBook.select()
        for c in contacts:
            cid = str(c.get("id"))
            name = f"{c.get('name', '')} {c.get('surname', '')}".strip() or "Unnamed"
            phone = c.get("phone_number", "")
            enabled = bool(c.get("enabled", False))
            all_contacts.append({
                "id": cid,
                "name": name,
                "phone": phone,
                "enabled": enabled,
            })
            if enabled:
                active_contacts.append({
                    "id": cid,
                    "name": name,
                    "phone": phone,
                })
    except Exception as exc:
        logger.debug(f"Failed to fetch oncall status: {exc}")

    return jsonify({
        "active_count": len(active_contacts),
        "active_contacts": active_contacts,
        "contacts": all_contacts,
    })


@home_blueprint.route("/api/quick_oncall_toggle", methods=["POST"])
@login_required
async def api_quick_oncall_toggle():
    """
    Toggles a contact's enabled status directly from the header dropdown.
    """
    from py_phone_caller_utils.py_phone_caller_db.py_phone_caller_piccolo_app.tables import AddressBook
    from py_phone_caller_utils.py_phone_caller_db.db_address_book import modify_contact

    data = request.get_json(silent=True) or {}
    contact_id = data.get("contact_id")
    enabled = data.get("enabled")

    if not contact_id or enabled is None:
        return jsonify({"success": False, "error": "Missing contact_id or enabled flag"}), 400

    try:
        await modify_contact(contact_id, {"enabled": bool(enabled)})
        return jsonify({"success": True, "contact_id": contact_id, "enabled": bool(enabled)})
    except Exception as exc:
        logger.exception("Failed to toggle contact enabled: %s", exc)
        return jsonify({"success": False, "error": str(exc)}), 500
