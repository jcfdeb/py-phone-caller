"""
Core business logic and service orchestration for asterisk_caller.

Provides the AsteriskCallerService and background queue manager, eliminating
cyclomatic complexity with early exits, phone normalization, and typed payloads.
"""

import asyncio
import logging
import os
import re
import sys
import time
from typing import Any
from urllib.parse import quote
from aiohttp import ClientResponse, ClientSession, ClientTimeout, client_exceptions, web
from aiobreaker import CircuitBreaker, CircuitBreakerError

from py_phone_caller_utils.checksums import gen_msg_chk_sum
from py_phone_caller_utils.dialplan_languages import (
    DEFAULT_DIALPLAN_LANGUAGE,
    normalize_dialplan_language,
    parse_explicit_dialplan_language,
    resolve_dialplan_language,
)

from asterisk_caller.ari_client import (
    AriClient,
    build_asterisk_query_string,
    send_ari_continue,
)
from asterisk_caller.constants import (
    ASTERISK_ARI_CHANNELS,
    ASTERISK_ARI_PLAY,
    ASTERISK_CALLER_ID,
    ASTERISK_CHAN_TYPE,
    ASTERISK_CONTEXT,
    ASTERISK_EXTENSION,
    ASTERISK_URL,
    CALL_QUEUE,
    CALL_REGISTER_APP_ROUTE_REGISTER_CALL,
    CALL_REGISTER_URL,
    CALLER_ADDRESS_BOOK_ROUTE_ON_CALL_CONTACT,
    CALLER_ADDRESS_BOOK_URL,
    CALL_FLOW_MAX_REPEATS,
    CALL_FLOW_MODE,
    CLIENT_TIMEOUT_TOTAL,
    DIALPLAN_LANGUAGE,
    GENERATE_AUDIO_APP_ROUTE,
    GENERATE_AUDIO_URL,
    SERVING_AUDIO_FOLDER,
    WAIT_FOR_CALL_CYCLE,
)
from asterisk_caller.exceptions import (
    AriConnectionError,
    AriEndpointUnavailableError,
    CircuitBreakerOpenError,
    OnCallPhoneUnavailable,
)
from asterisk_caller.schemas import (
    PlaceCallPayload,
    PlayAudioPayload,
    QueueCallPayload,
)


_SAFE_AUDIO_TOKEN_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_UNSAFE_CHANNEL_CHARS_RE = re.compile(r"[\s?#&\\\x00-\x1f\x7f]")


def _validate_play_parameters(
    asterisk_chan: str,
    msg_chk_sum: str,
    lang: str | None,
) -> tuple[str, str, str | None]:
    """Validates and sanitizes ARI playback inputs against path traversal and query injection."""
    clean_chan = str(asterisk_chan or "").strip()
    if (
        not clean_chan
        or ".." in clean_chan
        or _UNSAFE_CHANNEL_CHARS_RE.search(clean_chan)
    ):
        raise ValueError("Invalid 'asterisk_chan' identifier.")

    clean_sum = str(msg_chk_sum or "").strip()
    if (
        not clean_sum
        or ".." in clean_sum
        or not _SAFE_AUDIO_TOKEN_RE.fullmatch(clean_sum)
    ):
        raise ValueError("Invalid 'msg_chk_sum' identifier.")

    clean_lang: str | None = None
    if lang is not None and str(lang).strip() != "":
        candidate_lang = str(lang).strip()
        if ".." in candidate_lang or not _SAFE_AUDIO_TOKEN_RE.fullmatch(candidate_lang):
            raise ValueError("Invalid 'lang' identifier.")
        clean_lang = candidate_lang

    return clean_chan, clean_sum, clean_lang


def _normalize_ari_channel(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalizes a raw Asterisk ARI channel payload to the public summary contract."""
    dialplan = raw.get("dialplan")
    return {
        "id": str(raw.get("id") or ""),
        "state": str(raw.get("state") or ""),
        "name": str(raw.get("name") or ""),
        "dialplan": dialplan if isinstance(dialplan, dict) else {},
    }


def format_phone(phone: str) -> str:
    """Formats phone number to meet Asterisk PBX standards by replacing '+' with '00'.

    Args:
        phone: Raw phone number string.

    Returns:
        str: Normalized phone number starting with '00' or unchanged digits.
    """
    if isinstance(phone, str) and phone.startswith("+"):
        return "00" + phone[1:]
    return phone


def normalize_call_flow(flow: str | None, default_flow: str | None = "basic") -> str:
    """Validate and normalize the dialplan call flow mode ('basic' or 'advanced')."""
    candidate = flow if (flow is not None and str(flow).strip() != "") else default_flow
    normalized = str(candidate or "basic").strip().lower()
    if normalized not in ("basic", "advanced"):
        raise ValueError(f"Unsupported call_flow '{flow}'; expected 'basic' or 'advanced'.")
    return normalized


async def resolve_oncall_phone(
    phone: str,
    address_book_url: str | None = None,
    route: str | None = None,
    timeout_total: float = CLIENT_TIMEOUT_TOTAL,
) -> str:
    """Resolves 'oncall' phone alias to the active on-call staff number if needed.

    Args:
        phone: Phone number or 'oncall' alias.
        address_book_url: Base URL of the caller_address_book service.
        route: API endpoint route for on-call contact query.
        timeout_total: HTTP request timeout in seconds.

    Returns:
        str: Resolved and normalized phone number.

    Raises:
        OnCallPhoneUnavailable: If no contact is available or phone is missing.
        RuntimeError: If the address book service responds with invalid data.
    """
    if not (isinstance(phone, str) and phone.lower() == "oncall"):
        return format_phone(phone)

    mod = sys.modules.get("src.asterisk_caller.asterisk_caller") or sys.modules.get("asterisk_caller.asterisk_caller")
    base_url = (
        address_book_url
        or (getattr(mod, "CALLER_ADDRESS_BOOK_URL", None) if mod else None)
        or CALLER_ADDRESS_BOOK_URL
    )
    ep_route = (
        route
        or (getattr(mod, "CALLER_ADDRESS_BOOK_ROUTE_ON_CALL_CONTACT", None) if mod else None)
        or CALLER_ADDRESS_BOOK_ROUTE_ON_CALL_CONTACT
    )

    url = f"{base_url}/{ep_route}"

    session_cls = getattr(mod, "ClientSession", ClientSession) if mod else ClientSession

    try:
        async with session_cls(timeout=ClientTimeout(total=timeout_total)) as session:
            async with session.get(url) as resp:
                text = await resp.text()
                data = None
                try:
                    data = await resp.json()
                except Exception:
                    data = None
    except client_exceptions.ClientConnectorError as err:
        raise OnCallPhoneUnavailable(f"Cannot connect to caller_address_book at {url}: {err}") from err

    if resp.status == 404:
        if data and isinstance(data, dict):
            raise OnCallPhoneUnavailable("No on-call contact is available in the address book.")
        raise OnCallPhoneUnavailable(f"No on-call contact found: {text[:200]}")

    if data is None:
        raise RuntimeError(
            f"Address book returned non-JSON body (status {resp.status}): {text[:200]}"
        )

    if resp.status != 200 or not isinstance(data, dict):
        raise RuntimeError(f"Address book returned status {resp.status}")

    resolved = data.get("phone_number")
    if not resolved:
        raise OnCallPhoneUnavailable(
            "The address book returned an on-call contact without a phone number. "
            "Update the contact before using phone='oncall'."
        )

    return format_phone(resolved)


class AsteriskCallerService:
    """High-level service orchestrating outbound dialing, call registration, and playback."""

    def __init__(
        self,
        ari_client: AriClient,
        asterisk_url: str = ASTERISK_URL,
        chan_type: str = ASTERISK_CHAN_TYPE,
        extension: str = ASTERISK_EXTENSION,
        context: str = ASTERISK_CONTEXT,
        caller_id: str = ASTERISK_CALLER_ID,
        call_register_url: str = CALL_REGISTER_URL,
        call_register_route: str = CALL_REGISTER_APP_ROUTE_REGISTER_CALL,
        audio_service_url: str = GENERATE_AUDIO_URL,
        audio_folder: str = SERVING_AUDIO_FOLDER,
        timeout_total: float = CLIENT_TIMEOUT_TOTAL,
        call_flow_mode: str = CALL_FLOW_MODE,
        max_repeats: int = CALL_FLOW_MAX_REPEATS,
        dialplan_language: str = DIALPLAN_LANGUAGE,
    ) -> None:
        self.ari_client = ari_client
        self.asterisk_url = asterisk_url
        self.chan_type = chan_type
        self.extension = extension
        self.context = context
        self.caller_id = caller_id
        self.call_register_url = call_register_url
        self.call_register_route = call_register_route
        self.audio_service_url = audio_service_url
        self.audio_folder = audio_folder
        self.audio_app_route = GENERATE_AUDIO_APP_ROUTE
        self.timeout_total = timeout_total
        self.call_flow_mode = call_flow_mode
        self.max_repeats = max(1, int(max_repeats))
        self.dialplan_language = (
            normalize_dialplan_language(dialplan_language, strict=False)
            or DEFAULT_DIALPLAN_LANGUAGE
        )
        self._background_tasks: set[asyncio.Task[Any]] = set()

    @property
    def current_dialplan_language(self) -> str:
        mod = sys.modules.get("src.asterisk_caller.asterisk_caller") or sys.modules.get("asterisk_caller.asterisk_caller")
        raw = getattr(mod, "DIALPLAN_LANGUAGE", self.dialplan_language) if mod else self.dialplan_language
        return normalize_dialplan_language(raw, strict=False) or DEFAULT_DIALPLAN_LANGUAGE

    @property
    def current_call_flow_mode(self) -> str:
        mod = sys.modules.get("src.asterisk_caller.asterisk_caller") or sys.modules.get("asterisk_caller.asterisk_caller")
        raw = getattr(mod, "CALL_FLOW_MODE", self.call_flow_mode) if mod else self.call_flow_mode
        return str(raw or "basic").strip().lower()

    @property
    def current_asterisk_url(self) -> str:
        mod = sys.modules.get("src.asterisk_caller.asterisk_caller") or sys.modules.get("asterisk_caller.asterisk_caller")
        return getattr(mod, "ASTERISK_URL", self.asterisk_url) if mod else self.asterisk_url

    @property
    def current_ari_channels_path(self) -> str:
        mod = sys.modules.get("src.asterisk_caller.asterisk_caller") or sys.modules.get("asterisk_caller.asterisk_caller")
        return getattr(mod, "ASTERISK_ARI_CHANNELS", ASTERISK_ARI_CHANNELS) if mod else ASTERISK_ARI_CHANNELS

    @property
    def current_chan_type(self) -> str:
        mod = sys.modules.get("src.asterisk_caller.asterisk_caller") or sys.modules.get("asterisk_caller.asterisk_caller")
        return getattr(mod, "ASTERISK_CHAN_TYPE", self.chan_type) if mod else self.chan_type

    @property
    def current_call_register_url(self) -> str:
        mod = sys.modules.get("src.asterisk_caller.asterisk_caller") or sys.modules.get("asterisk_caller.asterisk_caller")
        return getattr(mod, "CALL_REGISTER_URL", self.call_register_url) if mod else self.call_register_url

    @property
    def current_call_register_route(self) -> str:
        mod = sys.modules.get("src.asterisk_caller.asterisk_caller") or sys.modules.get("asterisk_caller.asterisk_caller")
        return getattr(mod, "CALL_REGISTER_APP_ROUTE_REGISTER_CALL", self.call_register_route) if mod else self.call_register_route

    @property
    def current_audio_service_url(self) -> str:
        mod = sys.modules.get("src.asterisk_caller.asterisk_caller") or sys.modules.get("asterisk_caller.asterisk_caller")
        return getattr(mod, "GENERATE_AUDIO_URL", self.audio_service_url) if mod else self.audio_service_url

    async def _prewarm_audio(self, message: str, lang: str | None = None) -> None:
        """Fire-and-forget request to synthesize alert audio while the call is ringing."""
        if not message or os.environ.get("PPC_PREWARM_AUDIO", "1").strip().lower() in ("0", "false", "no"):
            return
        try:
            msg_chk_sum = await gen_msg_chk_sum(message)
            params: dict[str, str] = {"message": message, "msg_chk_sum": msg_chk_sum}
            if lang:
                params["lang"] = lang
            url = f"{self.current_audio_service_url}/{self.audio_app_route}"
            async with ClientSession(
                timeout=ClientTimeout(connect=2.0, total=max(60.0, float(self.timeout_total)))
            ) as session:
                async with session.post(url=url, params=params) as resp:
                    logging.info(
                        f"Audio pre-warm completed for msg_chk_sum={msg_chk_sum} "
                        f"(lang={lang or 'default'}, status={resp.status})"
                    )
        except asyncio.CancelledError:
            raise
        except Exception as err:
            logging.debug(f"Non-fatal audio pre-warm skipped/failed: {err}")

    def _schedule_audio_prewarm(self, message: str, lang: str | None = None) -> None:
        """Schedules audio pre-warming on the active event loop without blocking call origination."""
        if not message or os.environ.get("PPC_PREWARM_AUDIO", "1").strip().lower() in ("0", "false", "no"):
            return
        try:
            task = asyncio.create_task(self._prewarm_audio(message, lang=lang))
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)
        except RuntimeError:
            pass

    async def initiate_asterisk_call(
        self,
        asterisk_call_init: str,
        phone: str,
        resolved_phone: str,
        message: str,
        headers: dict[str, str],
        backup_callee: str = "false",
        lang: str | None = None,
        call_flow: str | None = None,
        oncall_override: bool | None = None,
        dialplan_lang: str | None = None,
    ) -> ClientResponse:
        """Originates an ARI call and immediately records it with the call_register service.

        Args:
            asterisk_call_init: Full ARI channels URL with query parameters.
            phone: Original requested phone or alias.
            resolved_phone: Resolved real phone number.
            message: Alert message text.
            headers: Authorization headers.
            backup_callee: Backup callee flag.
            lang: Optional target voice language code.
            call_flow: Optional dialplan flow override ('basic' or 'advanced').
            oncall_override: Explicit boolean override marking a resolved direct target as an on-call shift call.
            dialplan_lang: Optional explicit Asterisk dialplan prompt language override.

        Returns:
            ClientResponse: Response from Asterisk ARI.

        Raises:
            web.HTTPServiceUnavailable: If circuit breaker is open.
            web.HTTPBadRequest: If PBX or call register connection fails.
        """
        is_oncall = phone.lower() == "oncall" or bool(oncall_override)
        oncall = "true" if is_oncall else "false"
        effective_flow = normalize_call_flow(call_flow, self.current_call_flow_mode)

        explicit_dialplan_lang = parse_explicit_dialplan_language(dialplan_lang)

        configured_dialplan_lang = self.current_dialplan_language
        effective_dialplan_lang = resolve_dialplan_language(
            dialplan_lang=explicit_dialplan_lang,
            tts_lang=lang,
            default_lang=configured_dialplan_lang,
        )

        ari_vars: dict[str, str] = {}
        if effective_flow == "advanced":
            ari_vars["PPC_CALL_FLOW"] = "advanced"
            ari_vars["PPC_MAX_REPEATS"] = str(self.max_repeats)
        elif self.current_call_flow_mode != "basic":
            ari_vars["PPC_CALL_FLOW"] = "basic"

        # Omit PPC_DIALPLAN_LANG when effective/configured language is the default 'en'
        # with no explicit override so legacy basic+en calls keep an empty ARI body.
        # Keep [asterisk_call].dialplan_language aligned with Asterisk's
        # asterisk_dialplan_language role default (documented in Step 4/5).
        if (
            effective_dialplan_lang != DEFAULT_DIALPLAN_LANGUAGE
            or configured_dialplan_lang != DEFAULT_DIALPLAN_LANGUAGE
            or explicit_dialplan_lang is not None
        ):
            ari_vars["PPC_DIALPLAN_LANG"] = effective_dialplan_lang

        ari_variables: dict[str, str] | None = ari_vars or None

        try:
            call_resp = await self.ari_client.originate_channel(
                asterisk_call_init, headers, variables=ari_variables
            )
        except CircuitBreakerOpenError as err:
            raise web.HTTPServiceUnavailable(
                reason="Asterisk ARI Circuit Breaker OPEN (PBX outage)",
                text='{"status\": 503, "error\": "Asterisk PBX circuit breaker open"}',
            ) from err
        except AriConnectionError as err:
            raise web.HTTPBadRequest(reason=str(err)) from err

        if call_resp.status != 200:
            logging.error(
                f"Asterisk server '{self.current_asterisk_url}' response: {call_resp.status}. Unable to initialize call."
            )
            return call_resp

        try:
            response_data = await call_resp.json()
            asterisk_chan = response_data["id"]

            # Dynamic import of ClientSession so unittest.mock.patch("src.asterisk_caller.asterisk_caller.ClientSession") works
            mod = sys.modules.get("src.asterisk_caller.asterisk_caller") or sys.modules.get("asterisk_caller.asterisk_caller")
            session_cls = getattr(mod, "ClientSession", ClientSession) if mod else ClientSession

            reg_params = {
                "phone": resolved_phone,
                "message": message,
                "asterisk_chan": asterisk_chan,
                "oncall": oncall,
                "backup_callee": backup_callee,
            }
            if lang:
                reg_params["lang"] = lang
                reg_params["language"] = lang
            if explicit_dialplan_lang is not None:
                reg_params["dialplan_lang"] = explicit_dialplan_lang
            if call_flow is not None or effective_flow == "advanced":
                reg_params["call_flow"] = effective_flow

            async with session_cls(
                timeout=ClientTimeout(total=self.timeout_total)
            ) as reg_session:
                await reg_session.post(
                    url=f"{self.current_call_register_url}/{self.current_call_register_route}",
                    params=reg_params,
                    data=None,
                    headers=headers,
                )
            self._schedule_audio_prewarm(message, lang=lang)
            return call_resp

        except client_exceptions.ClientConnectorError as err:
            logging.exception(
                f"Unable to connect to 'call_register' service: '{err}'"
            )
            raise web.HTTPBadRequest(reason=str(err)) from err

    async def start_call(self, payload: PlaceCallPayload) -> ClientResponse:
        """Resolves recipient, builds ARI query, and executes call placement.

        Args:
            payload: Validated call request details.

        Returns:
            ClientResponse: The HTTP response from Asterisk.
        """
        resolved_phone = await resolve_oncall_phone(payload.phone)
        query_string = build_asterisk_query_string(
            self.current_chan_type,
            resolved_phone,
            self.extension,
            self.context,
            self.caller_id,
        )
        call_init_url = f"{self.current_asterisk_url}/{ASTERISK_ARI_CHANNELS}?{query_string}"
        headers = self.ari_client.get_auth_headers()

        return await self.initiate_asterisk_call(
            call_init_url,
            payload.phone,
            resolved_phone,
            payload.message,
            headers,
            payload.backup_callee,
            lang=payload.lang,
            call_flow=payload.call_flow,
            oncall_override=payload.oncall_override,
            dialplan_lang=payload.dialplan_lang,
        )

    def enqueue_call(self, payload: QueueCallPayload, queue: Any = None) -> None:
        """Puts a call item onto the multiprocessing queue for worker execution.

        Args:
            payload: Queue item with phone, message, and optional lang/dialplan_lang/call_flow.
            queue: The worker queue.
        """
        mod = sys.modules.get("src.asterisk_caller.asterisk_caller") or sys.modules.get("asterisk_caller.asterisk_caller")
        target_queue = queue or (getattr(mod, "CALL_QUEUE", None) if mod else None) or CALL_QUEUE
        data = {"phone": payload.phone, "message": payload.message}
        if payload.lang:
            data["lang"] = payload.lang
        if payload.dialplan_lang:
            data["dialplan_lang"] = payload.dialplan_lang
        if payload.call_flow:
            data["call_flow"] = payload.call_flow
        target_queue.put_nowait(data)

    async def play_audio_to_channel(self, payload: PlayAudioPayload) -> int:
        """Plays an audio file to an active Asterisk channel and executes ARI continue.

        Args:
            payload: Audio playback parameters (channel, checksum, language).

        Returns:
            int: HTTP status code from the Asterisk play request.

        Raises:
            ValueError: If channel, checksum, or language contains unsafe URL/path tokens.
            web.HTTPBadRequest: If Asterisk is unreachable.
        """
        clean_chan, clean_sum, clean_lang = _validate_play_parameters(
            payload.asterisk_chan,
            payload.msg_chk_sum,
            payload.lang,
        )
        encoded_chan = quote(clean_chan, safe="")
        audio_file = (
            f"{clean_sum}_{clean_lang}.wav"
            if clean_lang
            else f"{clean_sum}.wav"
        )
        encoded_audio_file = quote(audio_file, safe="")
        audio_url = f"{self.audio_service_url}/{self.audio_folder}"
        play_url = (
            f"{self.current_asterisk_url}/{ASTERISK_ARI_CHANNELS}/{encoded_chan}/"
            f"{ASTERISK_ARI_PLAY}:{audio_url}/{encoded_audio_file}"
        )
        headers = self.ari_client.get_auth_headers()

        mod = sys.modules.get("src.asterisk_caller.asterisk_caller") or sys.modules.get("asterisk_caller.asterisk_caller")
        session_cls = getattr(mod, "ClientSession", ClientSession) if mod else ClientSession

        try:
            async with session_cls(
                timeout=ClientTimeout(total=self.timeout_total)
            ) as session:
                play_resp = await session.post(url=play_url, data=None, headers=headers)
                if play_resp.status == 201:
                    logging.info(
                        f"Asterisk server response: 201. Playing audio '{audio_file}' to channel '{clean_chan}'"
                    )
                else:
                    logging.error(
                        f"Asterisk server response: {play_resp.status}. Unable to play audio '{audio_file}'"
                    )
        except client_exceptions.ClientConnectorError as err:
            logging.exception(f"Unable to connect to Asterisk system: '{err}'")
            raise web.HTTPBadRequest(reason=str(err)) from err

        continue_url = f"{self.current_asterisk_url}/{ASTERISK_ARI_CHANNELS}/{encoded_chan}/continue"
        send_continue_fn = getattr(mod, "send_ari_continue", send_ari_continue) if mod else send_ari_continue
        await send_continue_fn(headers, clean_chan, continue_url)
        return play_resp.status

    async def get_active_channels(
        self, channel_id: str | None = None
    ) -> dict[str, Any]:
        """Inspects active Asterisk ARI channels (bulk list or exact single-channel probe).

        Args:
            channel_id: Optional Asterisk channel ID for targeted GET /ari/channels/{id} lookup.

        Returns:
            dict[str, Any]: Structured JSON payload containing active status, channel_ids,
                and normalized channel summaries.
        """
        channels_url = (
            f"{self.current_asterisk_url.rstrip('/')}/"
            f"{self.current_ari_channels_path.lstrip('/')}"
        )
        headers = self.ari_client.get_auth_headers()
        clean_id = str(channel_id).strip() if channel_id is not None else ""

        if clean_id:
            raw_channel = await self.ari_client.get_channel(
                clean_id,
                channels_url=channels_url,
                headers=headers,
            )
            if raw_channel is None:
                return {
                    "status": 200,
                    "active": False,
                    "channel_id": clean_id,
                    "channel_ids": [],
                    "channel": None,
                }
            normalized = _normalize_ari_channel(raw_channel)
            resolved_id = normalized["id"] or clean_id
            normalized["id"] = resolved_id
            return {
                "status": 200,
                "active": True,
                "channel_id": resolved_id,
                "channel_ids": [resolved_id],
                "channel": normalized,
            }

        raw_channels = await self.ari_client.list_active_channels(
            channels_url=channels_url,
            headers=headers,
        )
        channels = [
            _normalize_ari_channel(ch)
            for ch in raw_channels
            if isinstance(ch, dict) and str(ch.get("id") or "").strip()
        ]
        channel_ids = [ch["id"] for ch in channels]
        return {
            "status": 200,
            "active": bool(channel_ids),
            "channel_ids": channel_ids,
            "channels": channels,
        }


def manage_call_queue(
    queue: Any = None,
    call_start_fn: Any | None = None,
    wait_cycle: float = WAIT_FOR_CALL_CYCLE,
) -> None:
    """Continuously processes items from the call queue in a dedicated thread.

    Args:
        queue: The queue instance to read from.
        call_start_fn: Async callable taking (phone, message). If None, resolves from asterisk_caller.
        wait_cycle: Sleep interval between queue processing cycles in seconds.
    """
    mod = sys.modules.get("src.asterisk_caller.asterisk_caller") or sys.modules.get("asterisk_caller.asterisk_caller")
    target_queue = queue or (getattr(mod, "CALL_QUEUE", None) if mod else None) or CALL_QUEUE

    while True:
        try:
            call_payload = target_queue.get()
        except Exception as err:
            logging.exception(f"Call queue worker failed reading queue: '{err}'")
            break

        if call_payload is None:
            logging.info("Call queue worker received shutdown sentinel. Exiting.")
            break

        phone = call_payload.get("phone")
        message = call_payload.get("message")
        lang = call_payload.get("lang")
        dialplan_lang = call_payload.get("dialplan_lang")
        call_flow = call_payload.get("call_flow")

        async def _call() -> None:
            kwargs: dict[str, Any] = {}
            if lang:
                kwargs["lang"] = lang
            if dialplan_lang:
                kwargs["dialplan_lang"] = dialplan_lang
            if call_flow:
                kwargs["call_flow"] = call_flow
            if call_start_fn is not None:
                try:
                    await call_start_fn(phone, message, **kwargs)
                except TypeError:
                    await call_start_fn(phone, message)
            else:
                caller_mod = sys.modules.get("src.asterisk_caller.asterisk_caller") or sys.modules.get("asterisk_caller.asterisk_caller")
                if caller_mod and hasattr(caller_mod, "asterisk_call_start"):
                    try:
                        await caller_mod.asterisk_call_start(phone, message, **kwargs)
                    except TypeError:
                        await caller_mod.asterisk_call_start(phone, message)

        try:
            asyncio.run(_call())
        except OnCallPhoneUnavailable as err:
            logging.warning(
                f"Call queue item skipped because the on-call phone is unavailable: "
                f"phone='{phone}', message='{message}', reason='{err}'"
            )
        except AriEndpointUnavailableError as err:
            logging.warning(
                f"Call queue item skipped because the target Asterisk endpoint is unavailable: "
                f"phone='{phone}', reason='{err}'"
            )
        except CircuitBreakerError as err:
            logging.warning(f"Call queue item skipped because Asterisk ARI circuit breaker is open: {err}")
        except Exception as err:
            logging.exception(
                f"Unable to process call queue payload: phone='{phone}', message='{message}', error='{err}'"
            )

        time.sleep(wait_cycle)
