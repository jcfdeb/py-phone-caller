"""
Prometheus Webhook service orchestrator and entry point.

Exposes endpoints compatible with Prometheus Alertmanager to trigger phone calls
and SMS notifications. Provides backward-compatible facades delegating to
modular schemas, clients, services, and routes.
"""

from __future__ import annotations
import asyncio
import hashlib
import logging
import os
import sys
import time
from typing import Any, Sequence

current_dir = os.path.dirname(os.path.abspath(__file__))
src_dir = os.path.dirname(current_dir)

if current_dir in sys.path:
    sys.path.remove(current_dir)

if src_dir not in sys.path:
    sys.path.append(src_dir)

from aiohttp import web
from py_phone_caller_utils.config import settings
from py_phone_caller_utils.dialplan_languages import parse_explicit_dialplan_language
from py_phone_caller_utils.telemetry import init_telemetry, instrument_aiohttp_app

from caller_prometheus_webhook.constants import (
    ASTERISK_CALL_APP_ROUTE_PLACE_CALL,
    ASTERISK_CALL_URL,
    CALLER_SMS_APP_ROUTE,
    CALLER_SMS_URL,
    CLIENT_TIMEOUT_TOTAL,
    LOG_FORMATTER,
    LOG_LEVEL,
    PROMETHEUS_WEBHOOK_APP_ROUTE_CALL_AND_SMS,
    PROMETHEUS_WEBHOOK_APP_ROUTE_CALL_ONLY,
    PROMETHEUS_WEBHOOK_APP_ROUTE_SMS_BEFORE_CALL,
    PROMETHEUS_WEBHOOK_APP_ROUTE_SMS_ONLY,
    PROMETHEUS_WEBHOOK_PORT,
    PROMETHEUS_WEBHOOK_RECEIVERS,
    SMS_BEFORE_CALL_WAIT_SECONDS,
)
from caller_prometheus_webhook.clients import AsteriskCallClient, CallerSmsClient
from caller_prometheus_webhook.exceptions import (
    DeduplicationError,
    InvalidAlertPayloadError,
    NotificationDispatchError,
    PrometheusWebhookError,
)
from caller_prometheus_webhook.routes import (
    call_and_sms,
    call_only,
    response_for_alert_manager,
    setup_routes,
    sms_before_call,
    sms_only,
)
from caller_prometheus_webhook.schemas import (
    DispatchItem,
    NotificationMode,
    PrometheusAlert,
    WebhookPayload,
)
from caller_prometheus_webhook.services import (
    AlertNotificationService,
    DeduplicationService,
)

logging.basicConfig(format=LOG_FORMATTER, level=LOG_LEVEL, force=True)
init_telemetry("caller_prometheus_webhook")

_dedup_service = DeduplicationService()
_LOCAL_DEDUP_CACHE = _dedup_service._local_cache


def _get_active_service() -> AlertNotificationService:
    """Builds an AlertNotificationService using dynamic module-level parameters."""
    call_client = AsteriskCallClient(
        base_url=globals().get("ASTERISK_CALL_URL", ASTERISK_CALL_URL),
        route=globals().get(
            "ASTERISK_CALL_APP_ROUTE_PLACE_CALL", ASTERISK_CALL_APP_ROUTE_PLACE_CALL
        ),
        timeout_total=float(globals().get("CLIENT_TIMEOUT_TOTAL", CLIENT_TIMEOUT_TOTAL)),
    )
    sms_client = CallerSmsClient(
        base_url=globals().get("CALLER_SMS_URL", CALLER_SMS_URL),
        route=globals().get("CALLER_SMS_APP_ROUTE", CALLER_SMS_APP_ROUTE),
        timeout_total=float(globals().get("CLIENT_TIMEOUT_TOTAL", CLIENT_TIMEOUT_TOTAL)),
    )
    return AlertNotificationService(
        call_client=call_client,
        sms_client=sms_client,
        dedup_service=_dedup_service,
        sms_wait_seconds=float(
            globals().get("SMS_BEFORE_CALL_WAIT_SECONDS", SMS_BEFORE_CALL_WAIT_SECONDS)
        ),
    )


async def is_duplicate_alert(message: str, ttl_seconds: int = 180) -> bool:
    """Checks whether an alert message has been seen recently."""
    return await _dedup_service.is_duplicate(message, ttl_seconds=ttl_seconds)


async def producer(payload: Any, queue: asyncio.Queue) -> None:
    """Adds a payload to the provided asyncio queue."""
    await queue.put(payload)


async def do_call_only(
    our_receiver: str,
    our_message: str,
    call_flow: str | None = None,
    lang: str | None = None,
    dialplan_lang: str | None = None,
) -> None:
    """Initiates a phone call to the specified receiver."""
    svc = _get_active_service()
    await svc.do_call_only(
        our_receiver,
        our_message,
        call_flow=call_flow,
        lang=lang,
        dialplan_lang=dialplan_lang,
    )


async def send_the_sms(the_number: str, the_message: str) -> None:
    """Sends an SMS message to the specified number."""
    svc = _get_active_service()
    await svc.do_sms_only(the_number, the_message)


async def schedule_sms_before_call(
    our_receiver: str,
    our_message: str,
    call_flow: str | None = None,
    lang: str | None = None,
    dialplan_lang: str | None = None,
) -> None:
    """Sends an SMS, waits for a delay, then initiates a call."""
    svc = _get_active_service()
    await svc._schedule_sms_before_call(
        our_receiver,
        our_message,
        call_flow=call_flow,
        lang=lang,
        dialplan_lang=dialplan_lang,
    )


async def do_sms_before_call(
    our_receiver: str,
    our_message: str,
    call_flow: str | None = None,
    lang: str | None = None,
    dialplan_lang: str | None = None,
) -> None:
    """Schedules an SMS followed by phone call as a background task."""
    svc = _get_active_service()
    await svc.do_sms_before_call(
        our_receiver,
        our_message,
        call_flow=call_flow,
        lang=lang,
        dialplan_lang=dialplan_lang,
    )


async def do_call_and_sms(
    our_receiver: str,
    our_message: str,
    call_flow: str | None = None,
    lang: str | None = None,
    dialplan_lang: str | None = None,
) -> None:
    """Dispatches simultaneous SMS and call to the receiver."""
    svc = _get_active_service()
    await svc.do_call_and_sms(
        our_receiver,
        our_message,
        call_flow=call_flow,
        lang=lang,
        dialplan_lang=dialplan_lang,
    )


take_this_action = {
    "call_only": do_call_only,
    "sms_only": send_the_sms,
    "sms_before_call": do_sms_before_call,
    "call_and_sms": do_call_and_sms,
}


async def notification_actions(
    our_receiver: str,
    our_message: str,
    caller_func: str,
    call_flow: str | None = None,
    lang: str | None = None,
    dialplan_lang: str | None = None,
) -> None:
    """Executes the notification action specified by caller_func key."""
    action_fn = globals().get("take_this_action", take_this_action).get(
        caller_func, do_call_only
    )
    action_kwargs: dict[str, Any] = {}
    if caller_func != NotificationMode.SMS_ONLY.value:
        if call_flow:
            action_kwargs["call_flow"] = call_flow
        if lang:
            action_kwargs["lang"] = lang
        if dialplan_lang:
            action_kwargs["dialplan_lang"] = dialplan_lang
    if action_kwargs:
        await action_fn(our_receiver, our_message, **action_kwargs)
    else:
        await action_fn(our_receiver, our_message)


async def consumer(
    queue: asyncio.Queue,
    caller_func: str,
    call_flow: str | None = None,
    lang: str | None = None,
    dialplan_lang: str | None = None,
) -> None:
    """Consumes items from queue and processes notification actions."""
    while True:
        our_message, our_receiver = await queue.get()
        await asyncio.sleep(0.4)
        logging.info(
            f"Call/Message '{our_message}' for '{our_receiver}' through the endpoint '{caller_func}'"
        )
        actions_fn = globals().get("notification_actions", notification_actions)
        action_kwargs: dict[str, Any] = {}
        if call_flow:
            action_kwargs["call_flow"] = call_flow
        if lang:
            action_kwargs["lang"] = lang
        if dialplan_lang:
            action_kwargs["dialplan_lang"] = dialplan_lang
        if action_kwargs:
            await actions_fn(our_receiver, our_message, caller_func, **action_kwargs)
        else:
            await actions_fn(our_receiver, our_message, caller_func)
        queue.task_done()


async def do_the_call(
    the_number: str,
    the_message: str,
    call_flow: str | None = None,
    lang: str | None = None,
    dialplan_lang: str | None = None,
) -> None:
    """Legacy alias initiating a call to the specified number."""
    start_call_fn = globals().get("start_the_asterisk_call", start_the_asterisk_call)
    call_kwargs: dict[str, Any] = {}
    if call_flow:
        call_kwargs["call_flow"] = call_flow
    if lang:
        call_kwargs["lang"] = lang
    if dialplan_lang:
        call_kwargs["dialplan_lang"] = dialplan_lang
    if call_kwargs:
        await start_call_fn(the_number, the_message, **call_kwargs)
    else:
        await start_call_fn(the_number, the_message)


async def start_the_asterisk_call(
    phone: str,
    message: str,
    call_flow: str | None = None,
    lang: str | None = None,
    dialplan_lang: str | None = None,
) -> None:
    """Directly triggers outbound Asterisk call via AsteriskCallClient."""
    client = AsteriskCallClient(
        base_url=globals().get("ASTERISK_CALL_URL", ASTERISK_CALL_URL),
        route=globals().get(
            "ASTERISK_CALL_APP_ROUTE_PLACE_CALL", ASTERISK_CALL_APP_ROUTE_PLACE_CALL
        ),
        timeout_total=float(globals().get("CLIENT_TIMEOUT_TOTAL", CLIENT_TIMEOUT_TOTAL)),
    )
    call_kwargs: dict[str, Any] = {}
    if call_flow:
        call_kwargs["call_flow"] = call_flow
    if lang:
        call_kwargs["lang"] = lang
    if dialplan_lang:
        call_kwargs["dialplan_lang"] = dialplan_lang
    if call_kwargs:
        await client.place_call(phone, message, **call_kwargs)
    else:
        await client.place_call(phone, message)


async def send_message_to_caller_sms(phone: str, message: str) -> None:
    """Directly triggers SMS message via CallerSmsClient."""
    client = CallerSmsClient(
        base_url=globals().get("CALLER_SMS_URL", CALLER_SMS_URL),
        route=globals().get("CALLER_SMS_APP_ROUTE", CALLER_SMS_APP_ROUTE),
        timeout_total=float(globals().get("CLIENT_TIMEOUT_TOTAL", CLIENT_TIMEOUT_TOTAL)),
    )
    await client.send_sms(phone, message)


async def the_alert_description(request_payload: dict[str, Any]) -> list[str]:
    """Extracts description from first firing alert in payload."""
    payload = WebhookPayload.from_dict(request_payload)
    return payload.firing_descriptions


async def process_the_queue(
    prometheus_message: str,
    receiver_nums: Sequence[str],
    caller_func: str,
    call_flow: str | None = None,
    lang: str | None = None,
    dialplan_lang: str | None = None,
) -> None:
    """Processes a queue of notification tasks across receivers."""
    queue: asyncio.Queue = asyncio.Queue()
    prod_fn = globals().get("producer", producer)
    cons_fn = globals().get("consumer", consumer)

    producers = [
        asyncio.create_task(prod_fn((prometheus_message, single_receiver), queue))
        for single_receiver in receiver_nums
    ]
    cons_kwargs: dict[str, Any] = {}
    if call_flow:
        cons_kwargs["call_flow"] = call_flow
    if lang:
        cons_kwargs["lang"] = lang
    if dialplan_lang:
        cons_kwargs["dialplan_lang"] = dialplan_lang
    consumers = [
        asyncio.create_task(
            cons_fn(queue, caller_func, **cons_kwargs)
            if cons_kwargs
            else cons_fn(queue, caller_func)
        )
    ]
    await asyncio.gather(*producers)
    await queue.join()
    for a_consumer in consumers:
        a_consumer.cancel()


async def data_from_alert_manager(request: web.Request, caller_func: str) -> None:
    """Processes alert data from incoming request and dispatches notifications."""
    payload = await request.json()
    query_dialplan_lang = parse_explicit_dialplan_language(
        request.query.get("dialplan_lang")
    )

    webhook = WebhookPayload.from_dict(payload)
    desc_fn = globals().get("the_alert_description", the_alert_description)
    some_messages = await desc_fn(payload)

    query_call_flow = request.query.get("call_flow")
    query_lang = request.query.get("lang") or request.query.get("language")
    effective_call_flow = (
        str(query_call_flow).strip().lower() if query_call_flow else None
    ) or webhook.call_flow
    effective_lang = (
        str(query_lang).strip() if query_lang else None
    ) or webhook.lang
    effective_dialplan_lang = query_dialplan_lang or webhook.dialplan_lang

    if some_messages:
        dedup_window = int(settings.get("DEDUPLICATION_WINDOW_SECONDS", 180))
        is_dup_fn = globals().get("is_duplicate_alert", is_duplicate_alert)
        queue_fn = globals().get("process_the_queue", process_the_queue)
        receivers = globals().get("PROMETHEUS_WEBHOOK_RECEIVERS", PROMETHEUS_WEBHOOK_RECEIVERS)

        queue_kwargs: dict[str, Any] = {}
        if effective_call_flow:
            queue_kwargs["call_flow"] = effective_call_flow
        if effective_lang:
            queue_kwargs["lang"] = effective_lang
        if effective_dialplan_lang:
            queue_kwargs["dialplan_lang"] = effective_dialplan_lang

        for the_message in some_messages:
            if await is_dup_fn(the_message, ttl_seconds=dedup_window):
                logging.info(
                    f"Deduplicated repeating alert within {dedup_window}s window. Skipping duplicate calls."
                )
                continue
            await queue_fn(the_message, receivers, caller_func, **queue_kwargs)


async def init_app() -> web.Application:
    """Initializes and configures the aiohttp application."""
    app = web.Application()
    instrument_aiohttp_app(app, "caller_prometheus_webhook")
    app["alert_service_factory"] = _get_active_service
    setup_routes(app)
    return app


def main() -> None:
    """Starts the Caller Prometheus Webhook aiohttp server."""
    loop = asyncio.new_event_loop()
    app = loop.run_until_complete(init_app())
    web.run_app(
        app, host=os.environ.get("PPC_HTTP_BIND_HOST"),
        port=int(PROMETHEUS_WEBHOOK_PORT),
    )


if __name__ == "__main__":
    main()

