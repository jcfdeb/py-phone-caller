"""
Asterisk ARI (Asterisk REST Interface) HTTP client adapter.

Encapsulates low-level communication with the Asterisk PBX REST endpoints,
authentication header formatting, query string generation, and circuit breaker
fail-fast protection.
"""

import asyncio
from base64 import b64encode
import logging
from typing import Any
from urllib.parse import quote
from aiohttp import ClientResponse, ClientSession, ClientTimeout, client_exceptions, web
from aiobreaker import CircuitBreaker, CircuitBreakerError

from asterisk_caller.constants import ASTERISK_ARI_CHANNELS, CLIENT_TIMEOUT_TOTAL
from asterisk_caller.exceptions import (
    AriConnectionError,
    AriEndpointUnavailableError,
    CircuitBreakerOpenError,
)


def gen_headers_sync(auth_string: str) -> dict[str, str]:
    """Generates HTTP Basic Authorization headers synchronously."""
    encoded = str(b64encode(bytearray(auth_string, "utf8")), "utf-8")
    return {"Authorization": f"Basic {encoded}"}


async def gen_headers(auth_string: str) -> dict[str, str]:
    """Generates HTTP Basic Authorization headers for the Asterisk ARI API.

    Args:
        auth_string: Credentials in 'username:password' format.

    Returns:
        dict[str, str]: Authorization header dictionary.
    """
    return gen_headers_sync(auth_string)


def build_asterisk_query_string(
    chan_type: str,
    phone: str,
    extension: str,
    context: str,
    caller_id: str,
) -> str:
    """Constructs the query string for initiating a call via the Asterisk ARI API.

    Args:
        chan_type: Configured channel type (e.g. 'PJSIP/trunk' or template with '{phone}').
        phone: Destination phone number (already normalized with leading '00').
        extension: Destination PBX extension.
        context: PBX dialplan context.
        caller_id: Caller ID string.

    Returns:
        str: Encoded URL query string for the ARI channels endpoint.
    """
    if "{phone}" in chan_type:
        endpoint = chan_type.replace("{phone}", phone)
    elif chan_type.startswith("PJSIP") and "/" in chan_type:
        tech, trunk = chan_type.split("/", 1)
        endpoint = f"{tech}/{phone}@{trunk}"
    else:
        endpoint = f"{chan_type}/{phone}"

    enc_endpoint = quote(str(endpoint), safe="/@-._~")
    enc_extension = quote(str(extension), safe="-._~")
    enc_context = quote(str(context), safe="-._~")
    enc_caller_id = quote(str(caller_id), safe="-._~")
    return (
        f"endpoint={enc_endpoint}"
        f"&extension={enc_extension}"
        f"&context={enc_context}"
        f"&callerId={enc_caller_id}"
    )


async def raw_post_ari_call(
    asterisk_call_init: str,
    headers: dict[str, str],
    timeout_total: float = CLIENT_TIMEOUT_TOTAL,
    variables: dict[str, str] | None = None,
) -> ClientResponse:
    """Executes raw HTTP POST to initiate an ARI channel.

    Args:
        asterisk_call_init: Full ARI channel endpoint URL with query parameters.
        headers: Authorization headers.
        timeout_total: HTTP timeout in seconds.
        variables: Optional Asterisk channel variables injected on creation.

    Returns:
        ClientResponse: The HTTP response.

    Raises:
        ClientResponseError: If server responds with 5xx status code.
    """
    async with ClientSession(timeout=ClientTimeout(total=timeout_total)) as session:
        if variables:
            resp = await session.post(
                url=asterisk_call_init,
                json={"variables": variables},
                headers=headers,
            )
        else:
            resp = await session.post(url=asterisk_call_init, data=None, headers=headers)
        if resp.status >= 500:
            detail = ""
            try:
                raw_text = (await resp.text()).strip()
                if raw_text:
                    import json as _json
                    try:
                        parsed = _json.loads(raw_text)
                        if isinstance(parsed, dict):
                            detail = str(parsed.get("message") or parsed.get("error") or raw_text).strip()
                        else:
                            detail = raw_text
                    except (ValueError, TypeError):
                        detail = raw_text
            except Exception:
                detail = ""
            detail_lower = detail.lower()
            if resp.status == 500 and (
                "allocation failed" in detail_lower
                or "endpoint not found" in detail_lower
            ):
                raise AriEndpointUnavailableError(
                    f"Target endpoint unavailable: Asterisk ARI 500 ({detail})",
                    status=502,
                )
            msg = f"Asterisk ARI server error: {resp.status}"
            if detail:
                msg = f"{msg} ({detail})"
            raise client_exceptions.ClientResponseError(
                request_info=resp.request_info,
                history=resp.history,
                status=resp.status,
                message=msg,
            )
        return resp


async def raw_get_ari_channels(
    asterisk_channels_url: str,
    headers: dict[str, str],
    timeout_total: float = CLIENT_TIMEOUT_TOTAL,
) -> list[dict[str, Any]]:
    """Executes raw HTTP GET against Asterisk ARI /ari/channels.

    Args:
        asterisk_channels_url: Full ARI channels collection URL.
        headers: Authorization headers.
        timeout_total: HTTP timeout in seconds.

    Returns:
        list[dict[str, Any]]: List of raw Asterisk ARI channel objects.

    Raises:
        ClientResponseError: If ARI responds with a non-200 HTTP status.
        AriConnectionError: If the ARI payload is not a valid JSON list.
    """
    async with ClientSession(timeout=ClientTimeout(total=timeout_total)) as session:
        async with session.get(url=asterisk_channels_url, headers=headers) as resp:
            if resp.status != 200:
                detail = ""
                try:
                    detail = (await resp.text()).strip()
                except Exception:
                    detail = ""
                msg = f"Asterisk ARI channels error: {resp.status}"
                if detail:
                    msg = f"{msg} ({detail[:200]})"
                raise client_exceptions.ClientResponseError(
                    request_info=resp.request_info,
                    history=resp.history,
                    status=resp.status,
                    message=msg,
                )
            try:
                data = await resp.json()
            except (client_exceptions.ContentTypeError, ValueError) as err:
                raise AriConnectionError(
                    f"Invalid JSON payload from Asterisk ARI channels endpoint: {err}"
                ) from err
            if not isinstance(data, list):
                raise AriConnectionError(
                    f"Unexpected Asterisk ARI channels payload type: {type(data).__name__}"
                )
            return [item for item in data if isinstance(item, dict)]


async def raw_get_ari_channel(
    asterisk_channel_url: str,
    headers: dict[str, str],
    timeout_total: float = CLIENT_TIMEOUT_TOTAL,
) -> dict[str, Any] | None:
    """Executes raw HTTP GET against Asterisk ARI /ari/channels/{channel_id}.

    HTTP 404 is treated as a healthy, non-error response indicating the channel
    is no longer active in Asterisk (returns None without tripping circuit breakers).

    Args:
        asterisk_channel_url: Full ARI single-channel endpoint URL.
        headers: Authorization headers.
        timeout_total: HTTP timeout in seconds.

    Returns:
        dict[str, Any] | None: Raw ARI channel object if active, or None on 404.

    Raises:
        ClientResponseError: If ARI responds with a status other than 200 or 404.
        AriConnectionError: If the ARI payload is not a valid JSON object.
    """
    async with ClientSession(timeout=ClientTimeout(total=timeout_total)) as session:
        async with session.get(url=asterisk_channel_url, headers=headers) as resp:
            if resp.status == 404:
                return None
            if resp.status != 200:
                detail = ""
                try:
                    detail = (await resp.text()).strip()
                except Exception:
                    detail = ""
                msg = f"Asterisk ARI channel lookup error: {resp.status}"
                if detail:
                    msg = f"{msg} ({detail[:200]})"
                raise client_exceptions.ClientResponseError(
                    request_info=resp.request_info,
                    history=resp.history,
                    status=resp.status,
                    message=msg,
                )
            try:
                data = await resp.json()
            except (client_exceptions.ContentTypeError, ValueError) as err:
                raise AriConnectionError(
                    f"Invalid JSON payload from Asterisk ARI channel endpoint: {err}"
                ) from err
            if not isinstance(data, dict):
                raise AriConnectionError(
                    f"Unexpected Asterisk ARI channel payload type: {type(data).__name__}"
                )
            return data


async def send_ari_continue(
    headers: dict[str, str],
    asterisk_chan: str,
    asterisk_continue_addr: str,
    timeout_total: float = CLIENT_TIMEOUT_TOTAL,
) -> int | None:
    """Sends a 'continue' command to Asterisk ARI to restore PBX dialplan control.

    Args:
        headers: HTTP headers with authentication.
        asterisk_chan: Target Asterisk channel ID.
        asterisk_continue_addr: ARI continue URL.
        timeout_total: HTTP timeout in seconds.

    Returns:
        int | None: 204 status code if successful, or None on failure.

    Raises:
        web.HTTPBadRequest: If network connector fails.
    """
    try:
        async with ClientSession(timeout=ClientTimeout(total=timeout_total)) as session:
            resp = await session.post(
                url=asterisk_continue_addr, data=None, headers=headers
            )
            if resp.status == 204:
                logging.info(f"Restoring call control to PBX on channel '{asterisk_chan}'")
                return resp.status

            logging.error(
                f"Unable to restore call control to PBX on channel '{asterisk_chan}' (status {resp.status})"
            )
            return None

    except client_exceptions.ClientConnectorError as err:
        logging.exception(f"Unable to connect to Asterisk system: '{err}'")
        raise web.HTTPBadRequest(reason=str(err)) from err


class AriClient:
    """High-level client for Asterisk REST Interface operations."""

    def __init__(
        self,
        base_url: str,
        user: str,
        password: str,
        circuit_breaker: CircuitBreaker,
        timeout_total: float = CLIENT_TIMEOUT_TOTAL,
        channels_path: str = ASTERISK_ARI_CHANNELS,
    ) -> None:
        self.base_url = base_url
        self.user = user
        self.password = password
        self.circuit_breaker = circuit_breaker
        self.timeout_total = timeout_total
        self.channels_path = channels_path

    def get_auth_headers(self) -> dict[str, str]:
        """Returns Basic Auth headers for the configured user credentials."""
        return gen_headers_sync(f"{self.user}:{self.password}")

    async def originate_channel(
        self,
        asterisk_call_init: str,
        headers: dict[str, str],
        variables: dict[str, str] | None = None,
    ) -> ClientResponse:
        """Originates a new Asterisk channel wrapped by the circuit breaker.

        Args:
            asterisk_call_init: Full ARI endpoint URL with query parameters.
            headers: HTTP authorization headers.
            variables: Optional Asterisk channel variables injected on creation.

        Returns:
            ClientResponse: Raw aiohttp client response.

        Raises:
            CircuitBreakerOpenError: If the circuit breaker is open.
            AriConnectionError: If network connection to Asterisk fails.
        """
        try:
            if variables:
                return await self.circuit_breaker.call_async(
                    raw_post_ari_call,
                    asterisk_call_init,
                    headers,
                    variables=variables,
                )
            return await self.circuit_breaker.call_async(
                raw_post_ari_call, asterisk_call_init, headers
            )
        except CircuitBreakerError as err:
            logging.error(f"Asterisk ARI circuit breaker is OPEN: {err}")
            raise CircuitBreakerOpenError("Asterisk ARI Circuit Breaker OPEN (PBX outage)") from err
        except client_exceptions.ClientConnectorError as err:
            logging.exception(f"Connection failure to Asterisk system: {err}")
            raise AriConnectionError(f"Unable to connect to Asterisk system: {err}") from err

    async def list_active_channels(
        self,
        channels_url: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Lists all currently active Asterisk ARI channels wrapped by the circuit breaker.

        Args:
            channels_url: Optional full ARI channels URL override.
            headers: Optional authorization headers override.

        Returns:
            list[dict[str, Any]]: Raw active ARI channel payloads.

        Raises:
            CircuitBreakerOpenError: If the circuit breaker is open.
            AriConnectionError: If Asterisk ARI cannot be reached or returns an error.
        """
        target_url = (
            channels_url
            or f"{self.base_url.rstrip('/')}/{self.channels_path.lstrip('/')}"
        )
        auth_headers = headers if headers is not None else self.get_auth_headers()
        try:
            return await self.circuit_breaker.call_async(
                raw_get_ari_channels,
                target_url,
                auth_headers,
                timeout_total=self.timeout_total,
            )
        except CircuitBreakerError as err:
            logging.error(f"Asterisk ARI circuit breaker is OPEN: {err}")
            raise CircuitBreakerOpenError(
                "Asterisk ARI Circuit Breaker OPEN (PBX outage)"
            ) from err
        except AriConnectionError:
            raise
        except (client_exceptions.ClientError, asyncio.TimeoutError, OSError) as err:
            logging.warning(f"Unable to query active Asterisk ARI channels: {err}")
            raise AriConnectionError(
                f"Unable to connect to Asterisk ARI channels endpoint: {err}"
            ) from err

    async def get_channel(
        self,
        channel_id: str,
        channels_url: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        """Fetches a single Asterisk ARI channel by ID wrapped by the circuit breaker.

        Returns None when Asterisk ARI responds with HTTP 404 (channel not active).

        Args:
            channel_id: Asterisk channel unique ID.
            channels_url: Optional base ARI channels URL override.
            headers: Optional authorization headers override.

        Returns:
            dict[str, Any] | None: Raw ARI channel object if active, or None if not found.

        Raises:
            CircuitBreakerOpenError: If the circuit breaker is open.
            AriConnectionError: If Asterisk ARI cannot be reached or returns an error.
        """
        clean_id = str(channel_id or "").strip()
        if not clean_id:
            return None
        base_channels_url = (
            channels_url
            or f"{self.base_url.rstrip('/')}/{self.channels_path.lstrip('/')}"
        ).rstrip("/")
        target_url = f"{base_channels_url}/{quote(clean_id, safe='')}"
        auth_headers = headers if headers is not None else self.get_auth_headers()
        try:
            return await self.circuit_breaker.call_async(
                raw_get_ari_channel,
                target_url,
                auth_headers,
                timeout_total=self.timeout_total,
            )
        except CircuitBreakerError as err:
            logging.error(f"Asterisk ARI circuit breaker is OPEN: {err}")
            raise CircuitBreakerOpenError(
                "Asterisk ARI Circuit Breaker OPEN (PBX outage)"
            ) from err
        except AriConnectionError:
            raise
        except (client_exceptions.ClientError, asyncio.TimeoutError, OSError) as err:
            logging.warning(
                f"Unable to query Asterisk ARI channel '{clean_id}': {err}"
            )
            raise AriConnectionError(
                f"Unable to connect to Asterisk ARI channel endpoint: {err}"
            ) from err
