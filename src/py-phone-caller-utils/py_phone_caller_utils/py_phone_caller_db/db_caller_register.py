import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from py_phone_caller_utils.config import settings
from py_phone_caller_utils.redis_lock import call_mutex
from py_phone_caller_utils.py_phone_caller_db.py_phone_caller_piccolo_app.tables import (
    Calls,
)

logging.basicConfig(
    format=settings.logs.log_formatter, level=settings.logs.log_level, force=True
)

RUNTIME_LOOP_IN_ERROR = "got Future attached to a different loop"
RUNTIME_LOOP_ERROR_MESSAGE = "This may indicate that database operations are being performed in different event loops."


class MsgChkSumResult(tuple):
    """
    Two-tuple (message, msg_chk_sum) preserving backward-compatible unpacking,
    with an optional lang attribute.
    """
    lang: str = ""

    def __new__(cls, msg, chk, lang=""):
        instance = super().__new__(cls, (msg, chk))
        instance.lang = lang or ""
        return instance


async def insert_into_db(
    phone,
    message,
    asterisk_chan,
    msg_chk_sum,
    call_chk_sum,
    unique_chk_sum,
    first_dial,
    seconds_to_forget,
    times_to_dial,
    oncall=False,
    backup_callee=False,
    lang="",
    call_flow="basic",
    dialplan_lang="",
):
    """
    Inserts a new call record into the database with the provided call details.

    This asynchronous function inserts a new call record and logs the operation.

    Args:
        phone (str): The recipient's phone number.
        message (str): The message content for the call.
        asterisk_chan (str): The identifier of the Asterisk channel.
        msg_chk_sum (str): The checksum of the message.
        call_chk_sum (str): The checksum of the call.
        unique_chk_sum (str): The unique checksum for this call attempt.
        first_dial (datetime): The timestamp of the first dial attempt.
        seconds_to_forget (int): The time window for forgetting the call.
        times_to_dial (int): The maximum number of dial attempts.
        oncall (bool): Whether this is an oncall call.
        backup_callee (bool): Whether this is a backup call.
        lang (str): Language code for voice audio synthesis.
        call_flow (str): Dialplan flow mode ('basic' or 'advanced').
        dialplan_lang (str): Explicit dialplan prompt language override (empty = auto).

    Returns:
        None
    """

    try:
        chan_val = str(asterisk_chan).strip() if asterisk_chan is not None else ""
        initial_channels = [chan_val] if chan_val else []
        await Calls.insert(
            Calls(
                phone=phone,
                message=message,
                asterisk_chan=asterisk_chan,
                asterisk_channels=initial_channels,
                msg_chk_sum=msg_chk_sum,
                call_chk_sum=call_chk_sum,
                unique_chk_sum=unique_chk_sum,
                first_dial=first_dial,
                seconds_to_forget=seconds_to_forget,
                times_to_dial=times_to_dial,
                dialed_times=1,
                last_dial=datetime.min,
                heard_at=datetime.min,
                acknowledge_at=datetime.min,
                oncall=oncall,
                backup_callee=backup_callee,
                lang=lang or "",
                dialplan_lang=dialplan_lang or "",
                call_flow=call_flow or "basic",
            )
        )
        logging.info(
            f"New cycle for the number '{phone}' with the message '{message}' starting at '{first_dial}' (lang='{lang}', dialplan_lang='{dialplan_lang or ''}', flow='{call_flow or 'basic'}')."
        )
    except RuntimeError as e:
        if "RUNTIME_LOOP_IN_ERROR" in str(e):
            logging.error(f"Event loop error in insert_into_db: {e}")
            logging.error("RUNTIME_LOOP_ERROR_MESSAGE")
        raise
    except Exception as e:
        logging.error(f"Error in insert_into_db: {e}")
        raise


async def update_the_call_db_record(
    call_chk_sum,
    current_call_id,
    current_dialed_times,
    asterisk_chan,
    phone,
    message,
    lang=None,
    call_flow=None,
    dialplan_lang=None,
):
    """
    Updates an existing call record in the database with new dial information.

    This asynchronous function updates the last dial time, increments the dialed times (if not exceeding times_to_dial),
    and sets the current Asterisk channel for the specified call.

    Args:
        call_chk_sum (str): The checksum of the call.
        current_call_id (str): The unique identifier of the current call record.
        current_dialed_times (int): The current number of times the call has been dialed.
        asterisk_chan (str): The identifier of the Asterisk channel.
        phone (str): The recipient's phone number.
        message (str): The message associated with the call.
        lang (str, optional): Target language override if provided.
        call_flow (str, optional): Target dialplan flow override if provided.

    Returns:
        None
    """

    try:
        async with call_mutex(str(current_call_id)):
            call_details = await Calls.select(Calls.times_to_dial).where(
                (Calls.call_chk_sum == call_chk_sum) & (Calls.id == current_call_id)
            )

            if not call_details:
                logging.warning(
                    f"No call found with call_chk_sum: {call_chk_sum} and id: {current_call_id}"
                )
                return

            times_to_dial = call_details[0].get("times_to_dial")

            new_dialed_times = current_dialed_times + 1
            if new_dialed_times > times_to_dial:
                logging.info(
                    f"Not incrementing dialed_times for call {current_call_id} as it would exceed times_to_dial ({times_to_dial})"
                )
                new_dialed_times = times_to_dial

            now_utc = datetime.now(UTC).replace(tzinfo=None)
            chan_raw = "" if asterisk_chan is None else str(asterisk_chan)
            chan_val = chan_raw.strip()
            lang_val = str(lang) if lang else ""
            dialplan_lang_val = str(dialplan_lang) if dialplan_lang else ""
            call_flow_val = str(call_flow) if call_flow else ""

            await Calls.raw(
                "UPDATE calls "
                "SET last_dial = {}, "
                "dialed_times = {}, "
                "asterisk_chan = {}, "
                "asterisk_channels = ("
                "COALESCE(asterisk_channels, '[]'::jsonb)"
                " || CASE"
                " WHEN asterisk_chan IS NOT NULL AND asterisk_chan <> ''"
                " AND NOT (COALESCE(asterisk_channels, '[]'::jsonb) @> jsonb_build_array(asterisk_chan::text))"
                " THEN jsonb_build_array(asterisk_chan::text)"
                " ELSE '[]'::jsonb"
                " END"
                " || CASE"
                " WHEN {}::text = ''"
                " OR COALESCE(asterisk_channels, '[]'::jsonb) @> jsonb_build_array({}::text)"
                " OR COALESCE(asterisk_chan, '') = {}::text"
                " THEN '[]'::jsonb"
                " ELSE jsonb_build_array({}::text)"
                " END"
                "), "
                "lang = COALESCE(NULLIF({}::text, ''), lang), "
                "dialplan_lang = COALESCE(NULLIF({}::text, ''), dialplan_lang), "
                "call_flow = COALESCE(NULLIF({}::text, ''), call_flow) "
                "WHERE call_chk_sum = {} AND id = {};",
                now_utc,
                new_dialed_times,
                chan_raw,
                chan_val,
                chan_val,
                chan_val,
                chan_val,
                lang_val,
                dialplan_lang_val,
                call_flow_val,
                call_chk_sum,
                current_call_id,
            )
            logging.info(
                f"Updating the call status for the number '{phone}' with the message '{message}'. UUID: '{current_call_id}'"
            )
    except RuntimeError as e:
        if "RUNTIME_LOOP_IN_ERROR" in str(e):
            logging.error(f"Event loop error in update_the_call_db_record: {e}")
            logging.error("RUNTIME_LOOP_ERROR_MESSAGE")
        raise
    except Exception as e:
        logging.error(f"Error in update_the_call_db_record: {e}")
        raise


async def get_first_dial_age(call_chk_sum, current_call_id):
    """
    Retrieves the time elapsed since the first dial attempt for a given call.

    This asynchronous function queries the database for the age of the first dial based on the call checksum and ID.

    Args:
        call_chk_sum (str): The checksum of the call.
        current_call_id (str): The unique identifier of the current call record.

    Returns:
        timedelta or None: The time elapsed since the first dial, or None if not found.
    """

    try:
        first_dial_age = await Calls.raw(
            "SELECT AGE((SELECT timezone('utc', now())),first_dial) FROM"
            + f" calls WHERE call_chk_sum='{call_chk_sum}' AND id='{current_call_id}'"
        )

        try:
            return first_dial_age[0].get("age")
        except IndexError:
            return None
    except RuntimeError as e:
        if "RUNTIME_LOOP_IN_ERROR" in str(e):
            logging.error(f"Event loop error in get_first_dial_age: {e}")
            logging.error("RUNTIME_LOOP_ERROR_MESSAGE")
        raise
    except Exception as e:
        logging.error(f"Error in get_first_dial_age: {e}")
        return None


async def get_current_call_id(seconds_to_forget, call_chk_sum):
    """
    Retrieves the current call record ID for a call within the active retry period.

    This asynchronous function queries the database for the call ID based on the call checksum and the allowed time window.

    Args:
        seconds_to_forget (int): The time window in seconds for considering a call as active.
        call_chk_sum (str): The checksum of the call.

    Returns:
        str or None: The unique identifier of the current call record, or None if not found.
    """

    try:
        current_call_id = await Calls.raw(
            "SELECT id FROM calls WHERE ((AGE((SELECT timezone('utc', now())), first_dial))"
            " < (SELECT {}::double precision * '1 seconds'::interval)) AND call_chk_sum = {}"
            " AND cycle_done = false ORDER BY first_dial DESC LIMIT 1;",
            int(seconds_to_forget),
            str(call_chk_sum),
        )
        try:
            return current_call_id[0].get("id")
        except IndexError:
            return None
    except RuntimeError as e:
        if "RUNTIME_LOOP_IN_ERROR" in str(e):
            logging.error(f"Event loop error in get_current_call_id: {e}")
            logging.error("RUNTIME_LOOP_ERROR_MESSAGE")
        raise
    except Exception as e:
        logging.error(f"Error in get_current_call_id: {e}")
        return None


async def get_dialed_times(seconds_to_forget, call_chk_sum):
    """
    Retrieves the number of times a call has been dialed within the active retry period.

    This asynchronous function queries the database for the dialed_times value based on the call checksum and the allowed time window.

    Args:
        seconds_to_forget (int): The time window in seconds for considering a call as active.
        call_chk_sum (str): The checksum of the call.

    Returns:
        int or None: The number of times the call has been dialed, or None if not found.
    """

    try:
        dialed_times = await Calls.raw(
            "SELECT dialed_times FROM calls WHERE ((AGE((SELECT timezone('utc', now())), first_dial))"
            " < (SELECT {}::double precision * '1 seconds'::interval)) AND call_chk_sum = {}"
            " AND cycle_done = false ORDER BY first_dial DESC LIMIT 1;",
            int(seconds_to_forget),
            str(call_chk_sum),
        )
        try:
            return dialed_times[0].get("dialed_times")
        except IndexError:
            return None
    except RuntimeError as e:
        if "RUNTIME_LOOP_IN_ERROR" in str(e):
            logging.error(f"Event loop error in get_dialed_times: {e}")
            logging.error("RUNTIME_LOOP_ERROR_MESSAGE")
        raise
    except Exception as e:
        logging.error(f"Error in get_dialed_times: {e}")
        return None


async def check_call_yet_present(call_chk_sum, phone, message):
    """
    Checks if a call with the given checksum already exists in the database.

    This asynchronous function queries the Calls table for an existing call with the specified checksum and logs the result.

    Args:
        call_chk_sum (str): The checksum of the call.
        phone (str): The recipient's phone number.
        message (str): The message content for the call.

    Returns:
        str or None: The call checksum if present, or None if no matching call is found.
    """

    try:
        call_yet_present = await Calls.select(Calls.call_chk_sum).where(
            Calls.call_chk_sum == call_chk_sum
        )
        logging.info(
            f"Call received for the number '{phone}' with the message '{message}'."
        )
        return call_yet_present[0].get("call_chk_sum", None)
    except IndexError:
        logging.info(
            f"No previous call in the DB, for the number '{phone}' with the message '{message}'."
        )
        return None
    except RuntimeError as e:
        if "RUNTIME_LOOP_IN_ERROR" in str(e):
            logging.error(f"Event loop error in check_call_yet_present: {e}")
            logging.error("RUNTIME_LOOP_ERROR_MESSAGE")
        raise
    except Exception as e:
        logging.error(f"Error in check_call_yet_present: {e}")
        return None


async def _find_call_by_channel(asterisk_chan: str) -> dict[str, Any] | None:
    """Resolve a call record by its latest or any historical Asterisk channel ID.

    Fast-path checks exact match on ``Calls.asterisk_chan``; if no match is found,
    falls back to parameterized JSONB containment on ``Calls.asterisk_channels``
    ordered by ``first_dial DESC LIMIT 1``.
    """
    chan_val = str(asterisk_chan or "").strip()
    if not chan_val:
        return None

    rows = await Calls.select(
        Calls.id,
        Calls.phone,
        Calls.message,
        Calls.msg_chk_sum,
        Calls.lang,
        Calls.dialplan_lang,
        Calls.call_flow,
        Calls.seconds_to_forget,
        Calls.first_dial,
        Calls.cycle_done,
        Calls.asterisk_chan,
        Calls.asterisk_channels,
    ).where(Calls.asterisk_chan == chan_val)
    if rows:
        best = (
            max(rows, key=lambda r: r.get("first_dial") or datetime.min)
            if len(rows) > 1
            else rows[0]
        )
        return dict(best) if not isinstance(best, dict) else best

    fallback_rows = await Calls.raw(
        "SELECT id, phone, message, msg_chk_sum, lang, dialplan_lang, call_flow, "
        "seconds_to_forget, first_dial, cycle_done, asterisk_chan, asterisk_channels "
        "FROM calls "
        "WHERE asterisk_channels @> jsonb_build_array({}::text) "
        "ORDER BY first_dial DESC LIMIT 1;",
        chan_val,
    )
    if fallback_rows:
        rec = fallback_rows[0]
        return dict(rec) if not isinstance(rec, dict) else rec
    return None


async def update_acknowledgement(asterisk_chan):
    try:
        call = await _find_call_by_channel(asterisk_chan)
    except RuntimeError as e:
        if "RUNTIME_LOOP_IN_ERROR" in str(e) or RUNTIME_LOOP_IN_ERROR in str(e):
            logging.error(f"Event loop error in update_acknowledgement: {e}")
            logging.error("RUNTIME_LOOP_ERROR_MESSAGE")
        raise
    except Exception as e:
        logging.error(f"Error in update_acknowledgement: {e}")
        raise

    if not call:
        logging.warning(f"No call found with asterisk_chan: {asterisk_chan}")
        return False

    call_id = call.get("id")
    lock_key = str(call_id) if call_id is not None else str(asterisk_chan)
    async with call_mutex(lock_key):
        return await _update_acknowledgement_impl(asterisk_chan, call=call)


async def _update_acknowledgement_impl(asterisk_chan, call=None):
    """
    Updates the acknowledgement timestamp and marks the call cycle as done for the specified Asterisk channel,
    but only if the call is within the firing period.

    This asynchronous function sets the acknowledge_at field to the current time and updates the cycle_done flag
    in the database, but only if the call is within the firing period (first_dial + seconds_to_forget > current time).

    Additionally, when a call is acknowledged (including backup calls), this function also marks any related
    oncall records with the same msg_chk_sum as cycle_done=True, to prevent further backup calls.

    Args:
        asterisk_chan (str): The identifier of the Asterisk channel (latest or any earlier retry leg).
        call (dict, optional): Pre-resolved call record from ``_find_call_by_channel``.

    Returns:
        bool: True if the call was acknowledged within the firing period, False otherwise.
    """

    try:
        if call is None:
            call = await _find_call_by_channel(asterisk_chan)

        if not call:
            logging.warning(f"No call found with asterisk_chan: {asterisk_chan}")
            return False

        call_id = call.get("id")
        first_dial = call.get("first_dial")
        seconds_to_forget = call.get("seconds_to_forget")
        msg_chk_sum = call.get("msg_chk_sum")
        current_time = datetime.now(UTC).replace(tzinfo=None)
        where_clause = (
            (Calls.id == call_id)
            if call_id is not None
            else (Calls.asterisk_chan == asterisk_chan)
        )

        if first_dial and seconds_to_forget:
            firing_end_time = first_dial + timedelta(seconds=seconds_to_forget)

            if current_time <= firing_end_time:
                await Calls.update(
                    {
                        Calls.acknowledge_at: current_time,
                        Calls.cycle_done: True,
                    }
                ).where(where_clause)
                logging.info(
                    f"Call {call_id} (asterisk_chan {asterisk_chan}) acknowledged within firing period."
                )

                # Also mark any related oncall records as done to stop backup calls
                if msg_chk_sum:
                    await _mark_related_oncall_records_done(msg_chk_sum, current_time)

                return True
            else:
                logging.info(
                    f"Call {call_id} (asterisk_chan {asterisk_chan}) not acknowledged as it's outside the firing period."
                )
                await Calls.update(
                    {
                        Calls.acknowledge_at: current_time,
                    }
                ).where(where_clause)
                return False
        else:
            logging.warning(
                f"Call {call_id} (asterisk_chan {asterisk_chan}) has missing first_dial or seconds_to_forget."
            )
            return False
    except RuntimeError as e:
        if "RUNTIME_LOOP_IN_ERROR" in str(e) or RUNTIME_LOOP_IN_ERROR in str(e):
            logging.error(f"Event loop error in update_acknowledgement: {e}")
            logging.error("RUNTIME_LOOP_ERROR_MESSAGE")
        raise
    except Exception as e:
        logging.error(f"Error in update_acknowledgement: {e}")
        raise


async def _mark_related_oncall_records_done(msg_chk_sum, current_time):
    """
    Marks all related oncall records with the same msg_chk_sum as cycle_done.

    This is called when any call (primary or backup) is acknowledged, to ensure
    that the backup call logic stops trying to initiate new calls for this message.

    Args:
        msg_chk_sum (str): The message checksum to match related calls.
        current_time (datetime): The current timestamp.

    Returns:
        None
    """
    try:
        result = await Calls.update(
            {
                Calls.cycle_done: True,
            }
        ).where(
            (Calls.msg_chk_sum == msg_chk_sum)
            & (Calls.oncall == True)
            & (Calls.cycle_done == False)
        )
        logging.info(
            f"Marked related oncall records as done for msg_chk_sum: {msg_chk_sum}"
        )
    except Exception as e:
        logging.error(f"Error marking related oncall records as done: {e}")


async def update_heard_at(asterisk_chan):
    try:
        call = await _find_call_by_channel(asterisk_chan)
    except RuntimeError as e:
        if "RUNTIME_LOOP_IN_ERROR" in str(e) or RUNTIME_LOOP_IN_ERROR in str(e):
            logging.error(f"Event loop error in update_heard_at: {e}")
            logging.error("RUNTIME_LOOP_ERROR_MESSAGE")
        raise
    except Exception as e:
        logging.error(f"Error in update_heard_at: {e}")
        raise

    if not call:
        logging.warning(f"No call found with asterisk_chan: {asterisk_chan}")
        return

    call_id = call.get("id")
    lock_key = str(call_id) if call_id is not None else str(asterisk_chan)
    async with call_mutex(lock_key):
        return await _update_heard_at_impl(asterisk_chan, call_id=call_id)


async def _update_heard_at_impl(asterisk_chan, call_id=None):
    """
    Updates the 'heard_at' timestamp for the specified Asterisk channel in the database.

    This asynchronous function sets the heard_at field to the current time for the matching call record.

    Args:
        asterisk_chan (str): The identifier of the Asterisk channel (latest or any earlier retry leg).
        call_id (Any, optional): Canonical ``Calls.id`` primary key if already resolved.

    Returns:
        None
    """

    try:
        where_clause = (
            (Calls.id == call_id)
            if call_id is not None
            else (Calls.asterisk_chan == asterisk_chan)
        )
        await Calls.update(
            {Calls.heard_at: datetime.now(UTC).replace(tzinfo=None)}
        ).where(where_clause)
    except RuntimeError as e:
        if "RUNTIME_LOOP_IN_ERROR" in str(e) or RUNTIME_LOOP_IN_ERROR in str(e):
            logging.error(f"Event loop error in update_heard_at: {e}")
            logging.error("RUNTIME_LOOP_ERROR_MESSAGE")
        raise
    except Exception as e:
        logging.error(f"Error in update_heard_at: {e}")
        raise


async def get_msg_chk_sum(asterisk_chan):
    """
    Retrieves the message and its checksum for the specified Asterisk channel from the database.

    This asynchronous function queries the Calls table for the message, msg_chk_sum, and lang fields for the given channel
    (matching either the latest channel or any earlier leg recorded in ``asterisk_channels``).

    Args:
        asterisk_chan (str): The identifier of the Asterisk channel.

    Returns:
        tuple: A MsgChkSumResult containing (message, checksum) with .lang property, or (None, None) if not found.
    """

    try:
        rec = await _find_call_by_channel(asterisk_chan)
        if not rec:
            return None, None
        return MsgChkSumResult(
            rec.get("message", None),
            rec.get("msg_chk_sum", None),
            rec.get("lang", "") or "",
        )
    except IndexError:
        return None, None
    except RuntimeError as e:
        if "RUNTIME_LOOP_IN_ERROR" in str(e) or RUNTIME_LOOP_IN_ERROR in str(e):
            logging.error(f"Event loop error in get_msg_chk_sum: {e}")
            logging.error("RUNTIME_LOOP_ERROR_MESSAGE")
        raise
    except Exception as e:
        logging.error(f"Error in get_msg_chk_sum: {e}")
        return None, None


async def select_calls():
    """
    Retrieves all call records from the Calls table in the database.

    This asynchronous function returns all stored call records.

    Returns:
        list: A list of all call records in the database.
    """

    try:
        return await Calls.select()
    except RuntimeError as e:
        if "RUNTIME_LOOP_IN_ERROR" in str(e):
            logging.error(f"Event loop error in select_calls: {e}")
            logging.error("RUNTIME_LOOP_ERROR_MESSAGE")
        raise
    except Exception as e:
        logging.error(f"Error in select_calls: {e}")
        return []


def normalize_phone_digits(phone: str | None) -> str:
    """Normalize phone numbers so +39... and 0039... compare equal while keeping extensions like 1000 intact."""
    raw = re.sub(r"[\s\-\(\)\.]", "", str(phone or "").strip())
    if raw.startswith("+"):
        return raw[1:]
    if raw.startswith("00") and len(raw) > 4:
        return raw[2:]
    return raw


async def get_call_context_by_channel(asterisk_chan: str):
    """Retrieve full call context for an active or completed Asterisk channel (latest or earlier leg)."""
    try:
        return await _find_call_by_channel(asterisk_chan)
    except Exception as e:
        logging.error(f"Error in get_call_context_by_channel: {e}")
        return None


async def get_active_incident_escalation_state(
    msg_chk_sum: str, window_seconds: int = 3600
) -> tuple[set[str], dict[str, int]]:
    """Return tried normalized phones and escalation counts for the active unclosed incident chain."""
    if not msg_chk_sum:
        return set(), {}
    try:
        cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=max(int(window_seconds), 3600))
        rows = (
            await Calls.select(
                Calls.phone,
                Calls.cycle_done,
                Calls.escalated,
                Calls.first_dial,
            )
            .where((Calls.msg_chk_sum == msg_chk_sum) & (Calls.first_dial >= cutoff))
            .order_by(Calls.first_dial, ascending=True)
        )
        tried_phones: set[str] = set()
        escalations_by_phone: dict[str, int] = {}
        for row in rows:
            if bool(row.get("cycle_done")) and not bool(row.get("escalated")):
                # Earlier incident with this message finished without live escalation; reset chain.
                tried_phones.clear()
                escalations_by_phone.clear()
                continue
            norm = normalize_phone_digits(row.get("phone"))
            if not norm:
                continue
            tried_phones.add(norm)
            if bool(row.get("escalated")):
                escalations_by_phone[norm] = escalations_by_phone.get(norm, 0) + 1
        return tried_phones, escalations_by_phone
    except Exception as e:
        logging.error(f"Error in get_active_incident_escalation_state: {e}")
        return set(), {}


async def get_active_incident_phones(msg_chk_sum: str, window_seconds: int = 3600) -> set[str]:
    """Return normalized phone numbers already called for the given active incident checksum."""
    tried, _ = await get_active_incident_escalation_state(msg_chk_sum, window_seconds)
    return tried


async def mark_call_escalated(asterisk_chan: str, next_phone: str) -> bool:
    """Close the current responder's retry cycle as escalated without marking it acknowledged."""
    try:
        call = await _find_call_by_channel(asterisk_chan)
        if not call:
            logging.warning(f"No call found to escalate with asterisk_chan: {asterisk_chan}")
            return False
        call_id = call.get("id")
        lock_key = str(call_id) if call_id is not None else str(asterisk_chan)
        async with call_mutex(lock_key):
            where_clause = (
                (Calls.id == call_id)
                if call_id is not None
                else (Calls.asterisk_chan == asterisk_chan)
            )
            await Calls.update(
                {
                    Calls.cycle_done: True,
                    Calls.escalated: True,
                    Calls.escalated_to: str(next_phone),
                }
            ).where(where_clause)
            logging.info(
                f"Call {call_id} (asterisk_chan {asterisk_chan}) marked escalated to '{next_phone}' (cycle_done=True)."
            )
            return True
    except Exception as e:
        logging.error(f"Error in mark_call_escalated: {e}")
        raise
