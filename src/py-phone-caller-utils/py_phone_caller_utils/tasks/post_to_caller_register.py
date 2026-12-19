"""
Helper to post scheduled calls directly to the Call Register service.
"""

import requests

from py_phone_caller_utils.tasks.constants import (
    CALL_REGISTER_URL,
    CALL_REGISTER_SCHEDULED_CALL_APP_ROUTE,
)


URL = f"{CALL_REGISTER_URL}/{CALL_REGISTER_SCHEDULED_CALL_APP_ROUTE}"


def insert_the_scheduled_call(
    phone, message, scheduled_at, lang=None, call_flow=None, dialplan_lang=None
):
    """
    Sends a scheduled call request to the call register service with the provided details.

    This function posts the phone number, message, scheduled time, and optional voice language
    to the configured URL and returns the HTTP status code.

    Args:
        phone (str): The recipient's phone number.
        message (str): The message to be delivered during the call.
        scheduled_at (str): The scheduled time for the call in string format.
        lang (str, optional): Target language code for TTS voice synthesis.
        call_flow (str, optional): Alerting call flow mode ('basic' or 'advanced').
        dialplan_lang (str, optional): Explicit Asterisk dialplan prompt language override.

    Returns:
        int: The HTTP status code returned by the call register service.
    """
    data = {"phone": phone, "message": message, "scheduled_at": scheduled_at}
    if lang:
        data["lang"] = lang
        data["language"] = lang
    if dialplan_lang:
        data["dialplan_lang"] = str(dialplan_lang).strip().lower()
    if call_flow:
        data["call_flow"] = str(call_flow).strip().lower()
    response = requests.post(URL, params=data, timeout=30)
    return response.status_code
