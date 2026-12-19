"""
HTTP request handlers and routing for caller_prometheus_webhook.

Defines REST webhook endpoints compatible with Prometheus Alertmanager:
call-only, SMS-only, SMS-before-call, and call-and-SMS.
"""

from __future__ import annotations
import sys
from typing import Any
import logging
from aiohttp import web
from py_phone_caller_utils.auth import get_oidc_client

from py_phone_caller_utils.config import settings
from py_phone_caller_utils.dialplan_languages import parse_explicit_dialplan_language
from py_phone_caller_utils.web import create_service_catalog, setup_swagger_routes

from caller_prometheus_webhook.constants import (
    PROMETHEUS_WEBHOOK_APP_ROUTE_CALL_AND_SMS,
    PROMETHEUS_WEBHOOK_APP_ROUTE_CALL_ONLY,
    PROMETHEUS_WEBHOOK_APP_ROUTE_SMS_BEFORE_CALL,
    PROMETHEUS_WEBHOOK_APP_ROUTE_SMS_ONLY,
    PROMETHEUS_WEBHOOK_RECEIVERS,
)
from caller_prometheus_webhook.schemas import NotificationMode
from caller_prometheus_webhook.services import AlertNotificationService


def _resolve_service(request: web.Request) -> AlertNotificationService:
    """Resolves AlertNotificationService instance from app state or module factory."""
    factory = request.app.get("alert_service_factory")
    if factory:
        return factory()
    mod = sys.modules.get("src.caller_prometheus_webhook.caller_prometheus_webhook") or sys.modules.get(
        "caller_prometheus_webhook.caller_prometheus_webhook"
    )
    if mod and hasattr(mod, "_get_active_service"):\
        return mod._get_active_service()
    return request.app.get("alert_service")


async def response_for_alert_manager() -> web.Response:
    """Returns standardized JSON response for Alertmanager webhooks."""
    return web.json_response({"status": "200"})


async def handle_webhook_request(request: web.Request, action_mode: str) -> web.Response:
    """
    Common handler for processing Prometheus Alertmanager webhooks.

    Validates optional Machine-to-Machine (M2M) Bearer tokens when auth is required,
    delegates incoming payloads to the notification service (or legacy patched handler),
    and enforces deduplication windows.

    Args:
        request: Incoming aiohttp Request.
        action_mode: Mode string (call_only, sms_only, sms_before_call, call_and_sms).

    Returns:
        JSON response with HTTP 200.
    """
    require_auth = bool(
        settings.get("caller_prometheus_webhook", {}).get("require_auth", False)
        or getattr(getattr(settings, "auth", None), "m2m_required", False)
    )
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header.split(" ", 1)[1].strip()
        oidc = get_oidc_client()
        claims = oidc.verify_token(token, required_role="alert-operator" if require_auth else None)
        if claims:
            client_id = claims.get("azp") or claims.get("client_id") or claims.get("sub", "m2m-client")
            logging.info(f"Accepted alert webhook from authenticated M2M client '{client_id}'")
        elif require_auth:
            return web.json_response(
                {"error": "Unauthorized", "message": "Invalid or expired Bearer token"},
                status=401,
            )
    elif require_auth:
        return web.json_response(
            {"error": "Unauthorized", "message": "Missing Authorization: Bearer token header"},
            status=401,
        )

    try:
        query_dialplan_lang = parse_explicit_dialplan_language(
            request.query.get("dialplan_lang")
        )
    except ValueError as err:
        raise web.HTTPBadRequest(reason=str(err)) from err

    mod = sys.modules.get("src.caller_prometheus_webhook.caller_prometheus_webhook") or sys.modules.get(
        "caller_prometheus_webhook.caller_prometheus_webhook"
    )
    try:
        if mod and hasattr(mod, "data_from_alert_manager"):
            await mod.data_from_alert_manager(request, action_mode)
        else:
            payload = await request.json()
            svc = _resolve_service(request)
            receivers = getattr(mod, "PROMETHEUS_WEBHOOK_RECEIVERS", PROMETHEUS_WEBHOOK_RECEIVERS)
            dedup_window = int(settings.get("DEDUPLICATION_WINDOW_SECONDS", 180))
            query_call_flow = request.query.get("call_flow")
            query_lang = request.query.get("lang") or request.query.get("language")
            await svc.handle_alert_payload(
                payload_data=payload,
                action_mode=action_mode,
                receivers=receivers,
                dedup_window=dedup_window,
                call_flow=str(query_call_flow).strip().lower() if query_call_flow else None,
                lang=str(query_lang).strip() if query_lang else None,
                dialplan_lang=query_dialplan_lang,
            )
    except ValueError as err:
        raise web.HTTPBadRequest(reason=str(err)) from err

    return await response_for_alert_manager()


async def call_only(request: web.Request) -> web.Response:
    """Handles POST requests to dispatch phone calls for firing alerts."""
    return await handle_webhook_request(request, NotificationMode.CALL_ONLY.value)


async def sms_only(request: web.Request) -> web.Response:
    """Handles POST requests to dispatch SMS text for firing alerts."""
    return await handle_webhook_request(request, NotificationMode.SMS_ONLY.value)


async def sms_before_call(request: web.Request) -> web.Response:
    """Handles POST requests to dispatch SMS followed by call after delay."""
    return await handle_webhook_request(request, NotificationMode.SMS_BEFORE_CALL.value)


async def call_and_sms(request: web.Request) -> web.Response:
    """Handles POST requests to dispatch simultaneous phone call and SMS."""
    return await handle_webhook_request(request, NotificationMode.CALL_AND_SMS.value)


def setup_routes(app: web.Application) -> None:
    """
    Configures and mounts all REST routes onto the aiohttp application.

    Args:
        app: The aiohttp Application instance.
    """
    async def root_catalog(request: web.Request) -> web.Response:
        catalog = create_service_catalog(
            service_name="caller_prometheus_webhook",
            description="Prometheus Alertmanager webhook receiver for py-phone-caller",
            version="1.2.0",
            docs_url="/docs",
            openapi_spec="/docs/swagger.json",
            endpoints={
                f"POST /{PROMETHEUS_WEBHOOK_APP_ROUTE_CALL_ONLY}": "Dispatches phone calls for firing Prometheus alerts",
                f"POST /{PROMETHEUS_WEBHOOK_APP_ROUTE_SMS_ONLY}": "Dispatches SMS for firing Prometheus alerts",
                f"POST /{PROMETHEUS_WEBHOOK_APP_ROUTE_SMS_BEFORE_CALL}": "Sends SMS first, then calls after configurable delay",
                f"POST /{PROMETHEUS_WEBHOOK_APP_ROUTE_CALL_AND_SMS}": "Dispatches simultaneous call and SMS",
                "GET /live": "Liveness health check",
                "GET /ready": "Readiness probe",
                "GET /metrics": "Prometheus telemetry metrics",
            },
        )
        return web.json_response(catalog)

    app.router.add_route("GET", "/", root_catalog)
    app.router.add_route(
        "POST", f"/{PROMETHEUS_WEBHOOK_APP_ROUTE_CALL_ONLY}", call_only
    )
    app.router.add_route("POST", f"/{PROMETHEUS_WEBHOOK_APP_ROUTE_SMS_ONLY}", sms_only)
    app.router.add_route(
        "POST",
        f"/{PROMETHEUS_WEBHOOK_APP_ROUTE_SMS_BEFORE_CALL}",
        sms_before_call,
    )
    app.router.add_route(
        "POST",
        f"/{PROMETHEUS_WEBHOOK_APP_ROUTE_CALL_AND_SMS}",
        call_and_sms,
    )

    alertmanager_body = {
        "required": True,
        "content": {
            "application/json": {
                "example": {
                    "version": "4",
                    "status": "firing",
                    "receiver": "py-phone-caller",
                    "groupLabels": {"alertname": "DatabaseNodeDown"},
                    "commonLabels": {"alertname": "DatabaseNodeDown", "severity": "critical", "instance": "db-01:5432"},
                    "commonAnnotations": {
                        "summary": "PostgreSQL primary node db-01 is unreachable",
                        "description": "TCP health check failed on db-01:5432 for more than 2 minutes.",
                    },
                    "alerts": [
                        {
                            "status": "firing",
                            "labels": {"alertname": "DatabaseNodeDown", "severity": "critical", "instance": "db-01:5432"},
                            "annotations": {
                                "summary": "PostgreSQL primary node db-01 is unreachable",
                                "description": "TCP health check failed on db-01:5432 for more than 2 minutes.",
                            },
                            "startsAt": "2026-11-26T12:00:00Z",
                        }
                    ],
                }
            }
        },
    }

    setup_swagger_routes(
        app=app,
        service_name="caller_prometheus_webhook",
        description="Prometheus Alertmanager Webhook Ingestion Service",
        paths={
            f"/{PROMETHEUS_WEBHOOK_APP_ROUTE_CALL_ONLY}": {
                "post": {
                    "summary": "Process alert for phone call dispatch",
                    "description": "Receives standard Prometheus Alertmanager v4 JSON payload and queues voice calls to configured receivers.",
                    "requestBody": alertmanager_body,
                    "responses": {"200": {"description": "Webhook received"}},
                }
            },
            f"/{PROMETHEUS_WEBHOOK_APP_ROUTE_SMS_ONLY}": {
                "post": {
                    "summary": "Process alert for SMS / SIP MESSAGE dispatch",
                    "description": "Receives Prometheus Alertmanager v4 JSON payload and dispatches SMS or SIP MESSAGE notifications.",
                    "requestBody": alertmanager_body,
                    "responses": {"200": {"description": "Webhook received"}},
                }
            },
            f"/{PROMETHEUS_WEBHOOK_APP_ROUTE_SMS_BEFORE_CALL}": {
                "post": {
                    "summary": "Process alert with SMS followed by voice call escalation",
                    "description": "Sends an immediate SMS and escalates to a voice call after sms_before_call_wait_seconds if unacknowledged.",
                    "requestBody": alertmanager_body,
                    "responses": {"200": {"description": "Webhook received"}},
                }
            },
            f"/{PROMETHEUS_WEBHOOK_APP_ROUTE_CALL_AND_SMS}": {
                "post": {
                    "summary": "Process alert with concurrent voice call and SMS",
                    "description": "Simultaneously dispatches both an outbound Asterisk voice call and an SMS / SIP MESSAGE.",
                    "requestBody": alertmanager_body,
                    "responses": {"200": {"description": "Webhook received"}},
                }
            },
        },
    )
