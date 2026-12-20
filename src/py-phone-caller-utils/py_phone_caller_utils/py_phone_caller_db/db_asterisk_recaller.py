from py_phone_caller_utils.py_phone_caller_db.py_phone_caller_piccolo_app.tables import (
    Calls,
)


async def select_to_recall(
    times_to_dial, lesser_seconds_to_forget, greater_sleep_and_retry
):
    """
    Selects call records that are eligible for recall based on dial attempts and timing criteria.

    This asynchronous function queries the Calls table for records that have not reached the maximum dial attempts,
    are within the firing window (first_dial >= lesser_seconds_to_forget), have waited at least sleep_and_retry
    since the most recent dial attempt (GREATEST(first_dial, COALESCE(last_dial, first_dial)) <= greater_sleep_and_retry),
    and have not completed their call cycle.

    Args:
        times_to_dial (int): The maximum number of allowed dial attempts.
        lesser_seconds_to_forget (datetime): The lower bound of the time window for first dial.
        greater_sleep_and_retry (datetime): The upper bound for the most recent dial attempt timestamp.

    Returns:
        list: A list of call records matching the recall criteria, including asterisk_chan and asterisk_channels.
    """

    result = await Calls.raw(
        """
        SELECT id, phone, message, seconds_to_forget, lang, dialplan_lang, call_flow,
               asterisk_chan, asterisk_channels
        FROM calls
        WHERE dialed_times < {}
          AND first_dial >= {}
          AND GREATEST(first_dial, COALESCE(last_dial, first_dial)) <= {}
          AND cycle_done = FALSE
        """,
        int(times_to_dial),
        lesser_seconds_to_forget,
        greater_sleep_and_retry,
    )
    return result


async def select_backup_calls(max_backup_calls):
    """
    Selects call records that are eligible for backup recall.

    A call is eligible for backup when:
    - It has not been acknowledged
    - The main call's retry window (first_dial + seconds_to_forget) has expired
    - The backup call count is below the maximum allowed
    - The call cycle is not marked as done
    - The call was originally an on-call request

    Args:
        max_backup_calls (int): Maximum number of backup calls allowed per record.

    Returns:
        list: A list of call records matching the backup criteria, including asterisk_chan and asterisk_channels.
    """
    # Select calls where the main retry window has expired (first_dial + seconds_to_forget < now)
    result = await Calls.raw(
        """
        SELECT id, phone, message, call_backup_callee_number_calls, seconds_to_forget,
               lang, dialplan_lang, call_flow, asterisk_chan, asterisk_channels
        FROM calls
        WHERE acknowledge_at = '-infinity'
          AND (first_dial + (seconds_to_forget || ' seconds')::interval) < NOW()
          AND call_backup_callee_number_calls < {}
          AND cycle_done = FALSE
          AND oncall = TRUE
        """,
        int(max_backup_calls),
    )
    return result


async def increment_backup_call_count(call_id):
    """
    Increments the call_backup_callee_number_calls for a specific call record.

    Args:
        call_id (uuid): The ID of the call record to update.
    """
    await Calls.update(
        {
            Calls.call_backup_callee_number_calls: Calls.call_backup_callee_number_calls
            + 1
        }
    ).where(Calls.id == call_id)
