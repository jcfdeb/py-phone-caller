"""
HTTP client for communicating with the Asterisk Caller service.

Handles outbound HTTP requests to the Asterisk Caller endpoint to trigger
primary and backup recall sequences.
"""

from __future__ import annotations
import asyncio
import logging
from typing import Final

from aiohttp import ClientSession, ClientTimeout, client_exceptions

from asterisk_recaller.exceptions import RecallerConnectionError

DEFAULT_TIMEOUT_SECONDS: Final[float] = 30.0


class AsteriskCallClient:
    """
    Client for triggering outbound call retries via Asterisk Caller REST API.

    Attributes:
        base_url: Base HTTP endpoint for the Asterisk caller service.
        place_call_route: App route for placing calls.
        timeout_total: Maximum allowed timeout in seconds for client requests.
    """

    def __init__(
        self,
        base_url: str,
        place_call_route: str = "place_call",
        timeout_total: float = DEFAULT_TIMEOUT_SECONDS,
        active_channels_route: str = "active_channels",
    ) -> None:
        """
        Initializes the AsteriskCallClient.

        Args:
            base_url: Base URL of the Asterisk caller service.
            place_call_route: Relative route endpoint for initiating a call.
            timeout_total: Request timeout in seconds.
            active_channels_route: Relative route endpoint for inspecting live Asterisk ARI channels.
        """
        self.base_url = base_url
        self.place_call_route = place_call_route
        self.timeout_total = timeout_total
        self.active_channels_route = active_channels_route

    @property
    def target_url(self) -> str:
        """Constructs the fully qualified call placement URL."""
        return f"{self.base_url.rstrip('/')}/{self.place_call_route.lstrip('/')}"

    @property
    def active_channels_url(self) -> str:
        """Constructs the fully qualified active-channels inspection URL."""
        return f"{self.base_url.rstrip('/')}/{self.active_channels_route.lstrip('/')}"

    async def place_call(
        self,
        phone: str,
        message: str,
        backup_callee: str = "false",
        lang: str | None = None,
        call_flow: str | None = None,
        dialplan_lang: str | None = None,
    ) -> bool:
        """
        Dispatches a POST request to place an outbound recall.

        Args:
            phone: Target telephone number.
            message: Voice prompt message content.
            backup_callee: Flag indicating whether this is a backup escalation ("true"|"false").
            lang: Optional TTS language override.
            call_flow: Optional dialplan flow mode override ('basic'|'advanced').
            dialplan_lang: Optional explicit Asterisk dialplan prompt language override.

        Returns:
            True if the call request was successfully accepted, False otherwise.

        Raises:
            RecallerConnectionError: If network connectivity or server communication fails
                when non-suppressed.
        """
        timeout = ClientTimeout(total=self.timeout_total)
        url = self.target_url
        params = {
            "phone": phone,
            "message": message,
            "backup_callee": backup_callee,
        }
        if lang:
            params["lang"] = lang
        if dialplan_lang:
            params["dialplan_lang"] = dialplan_lang
        if call_flow:
            params["call_flow"] = call_flow

        try:
            async with ClientSession(timeout=timeout) as session:
                async with session.post(url=url, params=params, data=None) as response:
                    _ = await response.text()
                    return response.status < 400
        except client_exceptions.ClientConnectorError as err:
            logging.exception(
                f"Unable to connect to the Asterisk Call service: '{err}'"
            )
            return False
        except (client_exceptions.ClientError, asyncio.TimeoutError) as err:
            logging.error(f"Error communicating with Asterisk Caller at {url}: {err}")
            return False

    async def get_active_channels(self) -> set[str] | None:
        """Fetches the live set of active Asterisk ARI channel IDs via asterisk_caller.

        Returns:
            set[str]: Active channel IDs (may be empty if ARI confirmed 0 active channels).
            None: If asterisk_caller or Asterisk ARI is unavailable/errored (distinct from empty).
        """
        timeout = ClientTimeout(total=self.timeout_total)
        url = self.active_channels_url
        try:
            async with ClientSession(timeout=timeout) as session:
                async with session.get(url=url) as response:
                    if response.status != 200:
                        detail = (await response.text()).strip()
                        logging.warning(
                            f"Active channels query to {url} returned HTTP {response.status}: {detail[:200]}"
                        )
                        return None
                    try:
                        data = await response.json()
                    except (client_exceptions.ContentTypeError, ValueError) as err:
                        logging.warning(
                            f"Active channels query to {url} returned invalid JSON: {err}"
                        )
                        return None
                    if not isinstance(data, dict) or not isinstance(
                        data.get("channel_ids"), list
                    ):
                        logging.warning(
                            f"Active channels query to {url} returned unexpected payload structure."
                        )
                        return None
                    return {
                        str(ch).strip()
                        for ch in data["channel_ids"]
                        if ch is not None and str(ch).strip()
                    }
        except client_exceptions.ClientConnectorError as err:
            logging.warning(
                f"Unable to connect to Asterisk Caller active_channels at {url}: '{err}'"
            )
            return None
        except (client_exceptions.ClientError, asyncio.TimeoutError) as err:
            logging.warning(
                f"Error querying active channels from Asterisk Caller at {url}: {err}"
            )
            return None

    async def is_channel_active(self, channel_id: str) -> bool | None:
        """Probes asterisk_caller for exact live presence of a single Asterisk channel ID.

        Returns:
            True: Asterisk ARI confirmed the channel is currently active.
            False: Asterisk ARI confirmed the channel does not exist (404 -> active=false).
            None: asterisk_caller or Asterisk ARI is unavailable/errored (never confused with inactive).
        """
        clean_id = str(channel_id or "").strip()
        if not clean_id:
            return False

        timeout = ClientTimeout(total=self.timeout_total)
        url = self.active_channels_url
        try:
            async with ClientSession(timeout=timeout) as session:
                async with session.get(
                    url=url, params={"channel_id": clean_id}
                ) as response:
                    if response.status != 200:
                        detail = (await response.text()).strip()
                        logging.warning(
                            f"Targeted active channel probe for '{clean_id}' at {url} "
                            f"returned HTTP {response.status}: {detail[:200]}"
                        )
                        return None
                    try:
                        data = await response.json()
                    except (client_exceptions.ContentTypeError, ValueError) as err:
                        logging.warning(
                            f"Targeted active channel probe for '{clean_id}' at {url} "
                            f"returned invalid JSON: {err}"
                        )
                        return None
                    if not isinstance(data, dict) or not isinstance(
                        data.get("active"), bool
                    ):
                        logging.warning(
                            f"Targeted active channel probe for '{clean_id}' at {url} "
                            f"returned unexpected payload structure."
                        )
                        return None
                    return data["active"]
        except client_exceptions.ClientConnectorError as err:
            logging.warning(
                f"Unable to connect to Asterisk Caller active_channels for '{clean_id}' at {url}: '{err}'"
            )
            return None
        except (client_exceptions.ClientError, asyncio.TimeoutError) as err:
            logging.warning(
                f"Error probing active channel '{clean_id}' at {url}: {err}"
            )
            return None
