"""
Core business logic and lifecycle orchestration for call registration.

Provides the CallRegistrationService, eliminating nested branching with early
guard clauses, typed payload models, dependency injection, and structured
state transitions.
"""

from datetime import UTC, datetime, timedelta
import asyncio
import logging
import sys
from typing import Any
from aiohttp import ClientSession, ClientTimeout
import pytz
from dateutil import parser

from py_phone_caller_utils.checksums import (
    gen_call_chk_sum,
    gen_msg_chk_sum,
    gen_unique_chk_sum,
)
from py_phone_caller_utils.py_phone_caller_db import db_address_book as default_db_address_book
from py_phone_caller_utils.py_phone_caller_db import db_caller_register as default_db_register
from py_phone_caller_utils.py_phone_caller_db import db_scheduled_calls as default_db_scheduled
from caller_register.constants import (
    ASTERISK_CALL_APP_ROUTE_PLACE_CALL,
    ASTERISK_CALL_URL,
    CALLER_ADDRESS_BOOK_ROUTE_ON_CALL_CONTACTS,
    CALLER_ADDRESS_BOOK_URL,
    LOCAL_TIMEZONE,
    SECONDS_TO_FORGET,
    TIMES_TO_DIAL,
)
from caller_register.exceptions import (
    InvalidScheduledDateError,
)
from caller_register.schemas import (
    CallChecksums,
    CallRegistrationPayload,
    EscalationResult,
    ScheduledCallPayload,
    VoiceMessagePayload,
)


class DatabaseAdapter:
    """Dynamic database adapter supporting dependency injection and runtime patching."""

    def __getattr__(self, name: str) -> Any:
        # Check if caller_register has this attribute (for backward compatibility with mock patches)
        legacy_mod = sys.modules.get("src.caller_register.caller_register") or sys.modules.get("caller_register.caller_register")
        if legacy_mod and hasattr(legacy_mod, name):
            return getattr(legacy_mod, name)
        if hasattr(default_db_register, name):
            return getattr(default_db_register, name)
        if hasattr(default_db_scheduled, name):
            return getattr(default_db_scheduled, name)
        if hasattr(default_db_address_book, name):
            return getattr(default_db_address_book, name)
        raise AttributeError(f"DatabaseAdapter has no attribute '{name}'")


class CallRegistrationService:
    """Orchestrates outbound call attempt tracking, acknowledgments, and schedules."""

    def __init__(
        self,
        seconds_to_forget: int = SECONDS_TO_FORGET,
        times_to_dial: int = TIMES_TO_DIAL,
        local_timezone: str = LOCAL_TIMEZONE,
        db: Any | None = None,
    ) -> None:
        self.seconds_to_forget = seconds_to_forget
        self.times_to_dial = times_to_dial
        self.local_timezone = local_timezone
        self.db = db or DatabaseAdapter()
        self._background_tasks: set[asyncio.Task[Any]] = set()

    async def compute_checksums(self, phone: str, message: str) -> CallChecksums:
        """Computes call, message, and unique hash checksums with UTC timestamp.

        Args:
            phone: Destination phone number.
            message: Alert message text.

        Returns:
            CallChecksums: Container holding all computed hashes and start timestamp.
        """
        call_chk_sum = await gen_call_chk_sum(phone, message)
        msg_chk_sum = await gen_msg_chk_sum(message)
        first_dial = datetime.now(UTC).replace(tzinfo=None)
        unique_chk_sum = await gen_unique_chk_sum(phone, message, first_dial)
        return CallChecksums(
            call_chk_sum=call_chk_sum,
            msg_chk_sum=msg_chk_sum,
            unique_chk_sum=unique_chk_sum,
            first_dial=first_dial,
        )

    def log_call_status(
        self, phone: str, first_dial_time: timedelta | None, message: str
    ) -> None:
        """Logs whether a call attempt is within the active retry window.

        Args:
            phone: Destination phone number.
            first_dial_time: Elapsed time since the first dial attempt, or None.
            message: Alert message text.
        """
        if not first_dial_time:
            logging.info(
                f"A previous call for '{phone}' with message '{message}' is outside "
                f"retry period ({self.seconds_to_forget}s). Starting a new cycle."
            )
            return

        logging.info(
            f"A call for '{phone}' was started '{first_dial_time}' ago with message '{message}' "
            f"and is inside retry period ({self.seconds_to_forget}s). Managing active call."
        )

    async def create_new_call_attempt(
        self, payload: CallRegistrationPayload, checksums: CallChecksums
    ) -> None:
        """Inserts a brand-new call attempt record into the database.

        Args:
            payload: Input registration details.
            checksums: Cryptographic hashes and timestamp.
        """
        logging.info(f"No active call cycles for '{payload.phone}' with message '{payload.message}'.")
        try:
            insert_kwargs: dict[str, Any] = {
                "oncall": payload.oncall,
                "backup_callee": payload.backup_callee,
                "lang": payload.lang or "",
            }
            if payload.call_flow:
                insert_kwargs["call_flow"] = payload.call_flow
            if payload.dialplan_lang:
                insert_kwargs["dialplan_lang"] = payload.dialplan_lang
            try:
                await self.db.insert_into_db(
                    payload.phone,
                    payload.message,
                    payload.asterisk_chan,
                    checksums.msg_chk_sum,
                    checksums.call_chk_sum,
                    checksums.unique_chk_sum,
                    checksums.first_dial,
                    self.seconds_to_forget,
                    self.times_to_dial,
                    **insert_kwargs,
                )
            except TypeError:
                insert_kwargs.pop("dialplan_lang", None)
                insert_kwargs.pop("call_flow", None)
                await self.db.insert_into_db(
                    payload.phone,
                    payload.message,
                    payload.asterisk_chan,
                    checksums.msg_chk_sum,
                    checksums.call_chk_sum,
                    checksums.unique_chk_sum,
                    checksums.first_dial,
                    self.seconds_to_forget,
                    self.times_to_dial,
                    **insert_kwargs,
                )
        except Exception as err:
            logging.exception(
                f"Error creating initial DB record for phone={payload.phone} message={payload.message}: {err}"
            )

    async def get_first_dial_age_safe(
        self, call_chk_sum: str, current_call_id: int, phone: str, message: str
    ) -> timedelta | None:
        """Retrieves and logs the age of the first dial attempt safely.

        Args:
            call_chk_sum: Checksum of the call.
            current_call_id: Database identifier of the active record.
            phone: Destination phone number.
            message: Alert message text.

        Returns:
            timedelta | None: Elapsed time since first dial, or None on error.
        """
        try:
            first_dial_time = await self.db.get_first_dial_age(call_chk_sum, current_call_id)
            self.log_call_status(phone, first_dial_time, message)
            return first_dial_time
        except Exception as err:
            logging.exception(
                f"Error fetching first dial age for call_id={current_call_id}: {err}"
            )
            return None

    async def update_or_recycle_call(
        self,
        first_dial_time: timedelta | None,
        current_call_id: int,
        payload: CallRegistrationPayload,
        checksums: CallChecksums,
    ) -> None:
        """Updates an active call record or initializes a recycled call cycle.

        Args:
            first_dial_time: Elapsed time since the first dial attempt.
            current_call_id: Primary key ID of the existing call attempt.
            payload: Validated registration payload.
            checksums: Cryptographic hashes and timestamp.
        """
        in_retry_window = (
            first_dial_time is not None
            and first_dial_time < timedelta(seconds=self.seconds_to_forget)
        )

        if in_retry_window:
            try:
                current_dialed_times = await self.db.get_dialed_times(
                    self.seconds_to_forget, checksums.call_chk_sum
                )
                update_kwargs: dict[str, Any] = {"lang": payload.lang}
                if payload.call_flow:
                    update_kwargs["call_flow"] = payload.call_flow
                if payload.dialplan_lang:
                    update_kwargs["dialplan_lang"] = payload.dialplan_lang
                try:
                    await self.db.update_the_call_db_record(
                        checksums.call_chk_sum,
                        current_call_id,
                        current_dialed_times,
                        payload.asterisk_chan,
                        payload.phone,
                        payload.message,
                        **update_kwargs,
                    )
                except TypeError:
                    update_kwargs.pop("dialplan_lang", None)
                    update_kwargs.pop("call_flow", None)
                    await self.db.update_the_call_db_record(
                        checksums.call_chk_sum,
                        current_call_id,
                        current_dialed_times,
                        payload.asterisk_chan,
                        payload.phone,
                        payload.message,
                        **update_kwargs,
                    )
                return
            except Exception as err:
                logging.info(
                    f"Update failed, fallback creating new record for phone={payload.phone}: {err}"
                )

        fallback_kwargs: dict[str, Any] = {"lang": payload.lang or ""}
        if payload.call_flow:
            fallback_kwargs["call_flow"] = payload.call_flow
        if payload.dialplan_lang:
            fallback_kwargs["dialplan_lang"] = payload.dialplan_lang
        try:
            await self.db.insert_into_db(
                payload.phone,
                payload.message,
                payload.asterisk_chan,
                checksums.msg_chk_sum,
                checksums.call_chk_sum,
                checksums.unique_chk_sum,
                checksums.first_dial,
                self.seconds_to_forget,
                self.times_to_dial,
                **fallback_kwargs,
            )
        except TypeError:
            fallback_kwargs.pop("dialplan_lang", None)
            fallback_kwargs.pop("call_flow", None)
            await self.db.insert_into_db(
                payload.phone,
                payload.message,
                payload.asterisk_chan,
                checksums.msg_chk_sum,
                checksums.call_chk_sum,
                checksums.unique_chk_sum,
                checksums.first_dial,
                self.seconds_to_forget,
                self.times_to_dial,
                **fallback_kwargs,
            )

    async def process_call_registration(self, payload: CallRegistrationPayload) -> None:
        """Processes an incoming call registration request through the state machine.

        Args:
            payload: Validated registration payload.
        """
        checksums = await self.compute_checksums(payload.phone, payload.message)
        call_yet_present = await self.db.check_call_yet_present(
            checksums.call_chk_sum, payload.phone, payload.message
        )

        # Early return guard clause: completely new call attempt
        if call_yet_present is None:
            await self.create_new_call_attempt(payload, checksums)
            return

        current_call_id = await self.db.get_current_call_id(
            self.seconds_to_forget, checksums.call_chk_sum
        )

        # Early return guard clause: no active uncompleted cycle found within retention window
        if current_call_id is None:
            await self.create_new_call_attempt(payload, checksums)
            logging.info(
                f"No uncompleted cycle for '{payload.phone}' in last {self.seconds_to_forget}s. Started new cycle."
            )
            return

        first_dial_time = await self.get_first_dial_age_safe(
            checksums.call_chk_sum, current_call_id, payload.phone, payload.message
        )
        await self.update_or_recycle_call(
            first_dial_time, current_call_id, payload, checksums
        )

    async def acknowledge_channel(self, asterisk_chan: str) -> bool:
        """Marks a channel as acknowledged by the callee.

        Args:
            asterisk_chan: Asterisk channel identifier.

        Returns:
            bool: True if acknowledged successfully, False if expired or not found.
        """
        return bool(await self.db.update_acknowledgement(asterisk_chan))

    async def mark_channel_heard(self, asterisk_chan: str) -> None:
        """Updates the heard timestamp for the specified channel.

        Args:
            asterisk_chan: Asterisk channel identifier.
        """
        await self.db.update_heard_at(asterisk_chan)

    async def get_voice_message_payload(self, asterisk_chan: str) -> VoiceMessagePayload:
        """Retrieves the voice message text, checksum, and target language for an active channel.

        Args:
            asterisk_chan: Asterisk channel identifier.

        Returns:
            VoiceMessagePayload: Message text, hash checksum, and language (empty if not found).
        """
        try:
            res = await self.db.get_msg_chk_sum(asterisk_chan)
            if not res or res[0] is None:
                return VoiceMessagePayload(message="", msg_chk_sum="", lang=None)
            msg = res[0]
            chk = res[1]
            lang = getattr(res, "lang", None)
            if not lang and len(res) > 2:
                lang = res[2]
            return VoiceMessagePayload(
                message=str(msg or ""),
                msg_chk_sum=str(chk or ""),
                lang=str(lang).strip() if lang else None,
            )
        except Exception:
            logging.info("No data retrieved from DB for message or checksum")
            return VoiceMessagePayload(message="", msg_chk_sum="", lang=None)

    async def parse_and_schedule_call(
        self,
        phone: str,
        message: str,
        scheduled_at_str: str,
        lang: str | None = None,
        call_flow: str | None = None,
        dialplan_lang: str | None = None,
    ) -> ScheduledCallPayload:
        """Parses scheduled time, converts to UTC, and stores scheduled call record.

        Args:
            phone: Destination phone number.
            message: Message text.
            scheduled_at_str: Date/time string in local timezone format.
            lang: Optional target voice language code.
            call_flow: Optional dialplan flow mode ('basic' or 'advanced').
            dialplan_lang: Optional explicit Asterisk dialplan prompt language override.

        Returns:
            ScheduledCallPayload: Recorded schedule details.

        Raises:
            InvalidScheduledDateError: If the date cannot be parsed or localized.
        """
        try:
            scheduled_at = parser.parse(scheduled_at_str)
            tz = pytz.timezone(self.local_timezone)
            localized_time = (
                tz.localize(scheduled_at, is_dst=None)
                if scheduled_at.tzinfo is None
                else scheduled_at
            )
            scheduled_at_utc = localized_time.astimezone(pytz.utc).replace(tzinfo=None)
        except Exception as err:
            raise InvalidScheduledDateError(
                f"Unable to parse or convert date '{scheduled_at_str}': {err}"
            ) from err

        call_chk_sum = await gen_call_chk_sum(phone, message)
        inserted_at = datetime.now(UTC).replace(tzinfo=None)

        sched_kwargs: dict[str, Any] = {"lang": lang or ""}
        if call_flow:
            sched_kwargs["call_flow"] = call_flow
        if dialplan_lang:
            sched_kwargs["dialplan_lang"] = dialplan_lang
        try:
            await self.db.insert_scheduled_call(
                phone, message, call_chk_sum, inserted_at, scheduled_at_utc, **sched_kwargs
            )
        except TypeError:
            try:
                sched_kwargs.pop("dialplan_lang", None)
                sched_kwargs.pop("call_flow", None)
                await self.db.insert_scheduled_call(
                    phone, message, call_chk_sum, inserted_at, scheduled_at_utc, **sched_kwargs
                )
            except TypeError:
                await self.db.insert_scheduled_call(
                    phone, message, call_chk_sum, inserted_at, scheduled_at_utc
                )

        return ScheduledCallPayload(
            phone=phone,
            message=message,
            call_chk_sum=call_chk_sum,
            inserted_at=inserted_at,
            scheduled_at_utc=scheduled_at_utc,
            lang=lang,
            dialplan_lang=dialplan_lang,
            call_flow=call_flow,
        )

    async def _fetch_on_call_contacts(self) -> list[dict[str, Any]]:
        """Fetches active on-call contacts via caller_address_book HTTP API, with DB fallback."""
        legacy_mod = sys.modules.get("src.caller_register.caller_register") or sys.modules.get("caller_register.caller_register")
        base_url = (getattr(legacy_mod, "CALLER_ADDRESS_BOOK_URL", None) if legacy_mod else None) or CALLER_ADDRESS_BOOK_URL
        route = (
            (getattr(legacy_mod, "CALLER_ADDRESS_BOOK_ROUTE_ON_CALL_CONTACTS", None) if legacy_mod else None)
            or CALLER_ADDRESS_BOOK_ROUTE_ON_CALL_CONTACTS
        )
        url = f"{str(base_url).rstrip('/')}/{str(route).lstrip('/')}"

        try:
            async with ClientSession(timeout=ClientTimeout(total=5.0)) as session:
                async with session.get(url) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        contacts = data.get("contacts") if isinstance(data, dict) else None
                        if isinstance(contacts, list):
                            return contacts
        except Exception as err:
            logging.debug(f"Address book HTTP lookup failed ({url}): {err}; falling back to DB")

        try:
            rows = await self.db.get_on_call_contacts()
            return list(rows or [])
        except Exception as err:
            logging.error(f"Failed fetching on-call contacts from DB fallback: {err}")
            return []

    async def _dispatch_escalated_call(
        self,
        next_phone: str,
        message: str,
        lang: str | None,
        call_flow: str | None,
        dialplan_lang: str | None = None,
    ) -> None:
        """Calls asterisk_caller POST /place_call to start a fresh retry cycle for the next on-call contact."""
        legacy_mod = sys.modules.get("src.caller_register.caller_register") or sys.modules.get("caller_register.caller_register")
        base_url = (getattr(legacy_mod, "ASTERISK_CALL_URL", None) if legacy_mod else None) or ASTERISK_CALL_URL
        route = (
            (getattr(legacy_mod, "ASTERISK_CALL_APP_ROUTE_PLACE_CALL", None) if legacy_mod else None)
            or ASTERISK_CALL_APP_ROUTE_PLACE_CALL
        )
        url = f"{str(base_url).rstrip('/')}/{str(route).lstrip('/')}"
        payload: dict[str, Any] = {
            "phone": next_phone,
            "message": message,
            "oncall": True,
            "backup_callee": False,
            "call_flow": call_flow or "advanced",
        }
        if lang:
            payload["lang"] = lang
        if dialplan_lang:
            payload["dialplan_lang"] = dialplan_lang

        try:
            async with ClientSession(timeout=ClientTimeout(total=15.0)) as session:
                async with session.post(url, json=payload) as resp:
                    if resp.status >= 400:
                        body = await resp.text()
                        logging.error(
                            f"Escalation dispatch to '{next_phone}' failed with HTTP {resp.status}: {body[:200]}"
                        )
                    else:
                        logging.info(f"Escalated call dispatched to '{next_phone}' (HTTP {resp.status})")
        except Exception as err:
            logging.error(f"Failed dispatching escalated call to '{next_phone}': {err}")

    def _schedule_escalated_call(
        self,
        next_phone: str,
        message: str,
        lang: str | None,
        call_flow: str | None,
        dialplan_lang: str | None = None,
    ) -> None:
        """Schedules the next responder's call asynchronously so /escalate returns immediately to Asterisk."""
        try:
            task = asyncio.create_task(
                self._dispatch_escalated_call(
                    next_phone, message, lang, call_flow, dialplan_lang=dialplan_lang
                )
            )
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)
        except RuntimeError:
            pass

    async def escalate_channel(self, asterisk_chan: str) -> EscalationResult:
        """Handles DTMF '6' live escalation to the next untried active on-call responder."""
        ctx = await self.db.get_call_context_by_channel(asterisk_chan)
        if not ctx or ctx.get("cycle_done"):
            return EscalationResult(escalated=False, reason="call_not_active")

        msg_chk_sum = str(ctx.get("msg_chk_sum") or "")
        seconds_to_forget = int(ctx.get("seconds_to_forget") or self.seconds_to_forget or 180)
        window_seconds = max(seconds_to_forget * 4, 3600)

        contacts = await self._fetch_on_call_contacts()
        if not contacts:
            return EscalationResult(escalated=False, reason="no_other_oncall_contact")

        if hasattr(self.db, "get_active_incident_escalation_state"):
            tried_raw, escalations_by_phone = await self.db.get_active_incident_escalation_state(
                msg_chk_sum, window_seconds
            )
            tried_phones = set(tried_raw)
        else:
            tried_phones = set(await self.db.get_active_incident_phones(msg_chk_sum, window_seconds))
            escalations_by_phone = {}

        tried_phones = {
            norm
            for p in tried_phones
            if (norm := default_db_register.normalize_phone_digits(p))
        }
        current_norm = default_db_register.normalize_phone_digits(ctx.get("phone"))
        if current_norm:
            tried_phones.add(current_norm)

        selected_contact: dict[str, Any] | None = None
        for contact in contacts:
            candidate_phone = str(contact.get("phone_number") or "").strip()
            candidate_norm = default_db_register.normalize_phone_digits(candidate_phone)
            if candidate_phone and candidate_norm and candidate_norm not in tried_phones:
                selected_contact = contact
                break

        # Support multiple active on-call roster entries sharing the same phone number (e.g. stage testing).
        if selected_contact is None and current_norm:
            same_phone_contacts = [
                c
                for c in contacts
                if default_db_register.normalize_phone_digits(c.get("phone_number")) == current_norm
            ]
            used_escalations = int(escalations_by_phone.get(current_norm, 0))
            if used_escalations + 1 < len(same_phone_contacts):
                selected_contact = same_phone_contacts[used_escalations + 1]

        if not selected_contact:
            logging.info(
                f"No remaining untried on-call contacts for channel '{asterisk_chan}' (msg_chk_sum={msg_chk_sum})."
            )
            return EscalationResult(escalated=False, reason="no_other_oncall_contact")

        next_phone = str(selected_contact.get("phone_number") or "").strip()
        next_name = (
            f"{selected_contact.get('name', '')} {selected_contact.get('surname', '')}".strip()
            or next_phone
        )

        marked = await self.db.mark_call_escalated(asterisk_chan, next_phone)
        if not marked:
            return EscalationResult(escalated=False, reason="call_not_active")

        self._schedule_escalated_call(
            next_phone=next_phone,
            message=str(ctx.get("message") or ""),
            lang=str(ctx.get("lang") or "").strip() or None,
            call_flow=str(ctx.get("call_flow") or "advanced").strip() or "advanced",
            dialplan_lang=str(ctx.get("dialplan_lang") or "").strip() or None,
        )
        return EscalationResult(
            escalated=True,
            next_phone=next_phone,
            next_contact_name=next_name,
            reason="escalated",
        )
