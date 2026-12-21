import pytest
from unittest.mock import patch, AsyncMock
from base64 import b64encode
from aiohttp import web, ClientSession
from aiohttp_basicauth_middleware import basic_auth_middleware

from src.asterisk_caller import asterisk_caller
from src.asterisk_caller.constants import (
    ASTERISK_USER,
    ASTERISK_PASS,
    ASTERISK_ARI_CHANNELS,
)

from src.asterisk_caller.asterisk_caller import gen_headers
from src.asterisk_caller.asterisk_caller import send_ari_continue
from src.asterisk_caller.asterisk_caller import OnCallPhoneUnavailable
from src.asterisk_caller.asterisk_caller import _resolve_oncall_phone
from src.asterisk_caller.asterisk_caller import _format_phone
from src.asterisk_caller.asterisk_caller import get_asterisk_query_string

ASTERISK_CHAN = "1646889318"


@pytest.mark.asyncio
async def test_gen_headers():
    actual = await gen_headers("abc")
    expected = {"Authorization": "Basic YWJj"}
    assert actual == expected


@pytest.mark.asyncio
async def handler_send_ari_continue(request):
    return web.Response(body=b"body text", status=204)


async def test_send_ari_continue(aiohttp_server):
    # Server Part with HTTP Basic Authentication
    app = web.Application()
    app.router.add_route(
        "POST",
        f"/{ASTERISK_ARI_CHANNELS}/{ASTERISK_CHAN}/continue",
        handler_send_ari_continue,
    )
    app.middlewares.append(
        basic_auth_middleware(
            ("/",),
            {ASTERISK_USER: ASTERISK_PASS},
        )
    )
    server = await aiohttp_server(app)

    # Client Part
    url = f"http://127.0.0.1:{server.port}/{ASTERISK_ARI_CHANNELS}/{ASTERISK_CHAN}/continue"
    session = ClientSession()
    auth_string = f"{ASTERISK_USER}:{ASTERISK_PASS}"
    headers = {
        "Authorization": f"Basic {str(b64encode(bytearray(auth_string, 'utf8')), 'utf-8')}"
    }

    response = await send_ari_continue(headers, ASTERISK_ARI_CHANNELS, url)
    await session.close()
    assert response == 204


async def handler_empty_oncall_address_book(request):
    return web.json_response({"error": "No on-call contact found"}, status=404)


async def handler_empty_oncall_address_book_text(request):
    return web.Response(text="No on-call contact found", status=404)


async def test_resolve_oncall_phone_empty_address_book(aiohttp_server, monkeypatch):
    app = web.Application()
    app.router.add_route("GET", "/on_call_contact", handler_empty_oncall_address_book)
    server = await aiohttp_server(app)

    monkeypatch.setattr(
        "src.asterisk_caller.asterisk_caller.CALLER_ADDRESS_BOOK_URL",
        f"http://127.0.0.1:{server.port}",
    )
    monkeypatch.setattr(
        "src.asterisk_caller.asterisk_caller.CALLER_ADDRESS_BOOK_ROUTE_ON_CALL_CONTACT",
        "on_call_contact",
    )

    with pytest.raises(OnCallPhoneUnavailable) as exc_info:
        await _resolve_oncall_phone("oncall")

    assert "No on-call contact is available" in str(exc_info.value)


async def test_resolve_oncall_phone_empty_address_book_non_json(
    aiohttp_server, monkeypatch
):
    app = web.Application()
    app.router.add_route(
        "GET", "/on_call_contact", handler_empty_oncall_address_book_text
    )
    server = await aiohttp_server(app)

    monkeypatch.setattr(
        "src.asterisk_caller.asterisk_caller.CALLER_ADDRESS_BOOK_URL",
        f"http://127.0.0.1:{server.port}",
    )
    monkeypatch.setattr(
        "src.asterisk_caller.asterisk_caller.CALLER_ADDRESS_BOOK_ROUTE_ON_CALL_CONTACT",
        "on_call_contact",
    )

    with pytest.raises(OnCallPhoneUnavailable) as exc_info:
        await _resolve_oncall_phone("oncall")

    assert "No on-call contact found" in str(exc_info.value)


def test_manage_call_queue_logs_empty_oncall_as_warning(monkeypatch, caplog):
    class FakeQueue:
        def __init__(self):
            self.items = [
                {"phone": "oncall", "message": "test alert"},
                None,
            ]

        def get(self):
            return self.items.pop(0)

    async def fake_asterisk_call_start(phone, message):
        raise OnCallPhoneUnavailable("No on-call contact is available in the address book.")

    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.CALL_QUEUE", FakeQueue())
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.WAIT_FOR_CALL_CYCLE", 0)
    monkeypatch.setattr(
        "src.asterisk_caller.asterisk_caller.asterisk_call_start",
        fake_asterisk_call_start,
    )

    with caplog.at_level("WARNING"):
        asterisk_caller.manage_call_queue()

    assert "Call queue item skipped because the on-call phone is unavailable" in caplog.text
    assert "Unable to process call queue payload" not in caplog.text


@pytest.mark.asyncio
async def test_initiate_asterisk_call(aiohttp_client):
    app = web.Application()

    registered_params = {}

    async def mock_ari(request):
        return web.json_response({"id": "chan-test-123"}, status=200)

    async def mock_register_call(request):
        registered_params.update(request.rel_url.query)
        return web.json_response({"status": 200})

    app.router.add_route("POST", "/ari/channels", mock_ari)
    app.router.add_route("POST", "/register_call", mock_register_call)
    client = await aiohttp_client(app)

    base_url = str(client.make_url("")).rstrip("/")

    with patch(
        "src.asterisk_caller.asterisk_caller.CALL_REGISTER_URL",
        base_url,
    ), patch(
        "src.asterisk_caller.asterisk_caller.CALL_REGISTER_APP_ROUTE_REGISTER_CALL",
        "register_call",
    ):
        from src.asterisk_caller.asterisk_caller import initiate_asterisk_call
        resp = await initiate_asterisk_call(
            asterisk_call_init=f"{base_url}/ari/channels",
            phone="00390123456789",
            resolved_phone="00390123456789",
            message="Test message",
            headers={"Authorization": "Basic xxx"},
            backup_callee="false",
        )
        assert resp.status == 200
        assert registered_params.get("phone") == "00390123456789"
        assert registered_params.get("message") == "Test message"
        assert registered_params.get("asterisk_chan") == "chan-test-123"


@pytest.mark.asyncio
async def test_asterisk_recaller_recall_post_integration(aiohttp_client):
    app = web.Application()
    received_params = {}

    async def mock_place_call(request):
        received_params.update(request.rel_url.query)
        return web.json_response({"status": 200})

    app.router.add_route("POST", "/place_call", mock_place_call)
    client = await aiohttp_client(app)

    with patch(
        "src.asterisk_recaller.asterisk_recaller.ASTERISK_CALL_URL",
        str(client.make_url("")).rstrip("/"),
    ), patch(
        "src.asterisk_recaller.asterisk_recaller.ASTERISK_CALL_APP_ROUTE_PLACE_CALL",
        "place_call",
    ):
        from src.asterisk_recaller.asterisk_recaller import recall_post
        await recall_post(
            phone="00390123456789",
            message="Recall alert",
            backup_callee="false",
        )
        assert received_params.get("phone") == "00390123456789"
        assert received_params.get("message") == "Recall alert"
        assert received_params.get("backup_callee") == "false"


@pytest.mark.asyncio
async def test_asterisk_caller_circuit_breaker_tripping(aiohttp_client, monkeypatch):
    """
    Test that ari_circuit_breaker in asterisk_caller trips to OPEN after 3 consecutive failures
    and returns HTTP 503 fast.
    """
    from src.asterisk_caller.asterisk_caller import init_app, ari_circuit_breaker
    from aiobreaker.state import CircuitBreakerState

    ari_circuit_breaker.close()

    # Create dummy server that simulates 500 error from Asterisk ARI
    app = web.Application()
    async def ari_failure_handler(request):
        return web.Response(status=500, text="Internal Server Error")

    app.router.add_route("POST", "/ari/channels", ari_failure_handler)
    mock_ari_server = await aiohttp_client(app)

    monkeypatch.setattr(
        "src.asterisk_caller.asterisk_caller.ASTERISK_URL",
        str(mock_ari_server.make_url("")).rstrip("/"),
    )
    monkeypatch.setattr(
        "src.asterisk_caller.asterisk_caller.ASTERISK_ARI_CHANNELS",
        "ari/channels",
    )

    caller_app = await init_app()
    caller_client = await aiohttp_client(caller_app)

    # Trigger failures to trip the circuit breaker (fail_max = 3)
    for _ in range(3):
        resp = await caller_client.post(
            "/place_call",
            json={"phone": "00390123456789", "message": "Test Failure"},
        )
        assert resp.status in (500, 503)

    assert ari_circuit_breaker.current_state == CircuitBreakerState.OPEN

    # 4th call should fail immediately with 503 from open circuit breaker
    resp4 = await caller_client.post(
        "/place_call",
        json={"phone": "00390123456789", "message": "Test Circuit Open"},
    )
    assert resp4.status == 503
    data = await resp4.json()
    assert "circuit breaker open" in data.get("error", "").lower()

    # Reset breaker to closed for subsequent tests
    ari_circuit_breaker.close()


@pytest.mark.asyncio
async def test_asterisk_caller_ready_probe_with_trunk(aiohttp_client, monkeypatch):
    """
    Test that /ready evaluates Asterisk ARI reachability and PJSIP trunk verification.
    """
    from src.asterisk_caller.asterisk_caller import init_app, ari_circuit_breaker

    ari_circuit_breaker.close()

    app = web.Application()
    async def ari_info_handler(request):
        return web.json_response({"system": {"version": "18.10"}}, status=200)

    async def ari_trunk_handler(request):
        return web.json_response({"technology": "PJSIP", "resource": "py-phone-caller", "state": "online"}, status=200)

    app.router.add_route("GET", "/ari/asterisk/info", ari_info_handler)
    app.router.add_route("GET", "/ari/endpoints/PJSIP/py-phone-caller", ari_trunk_handler)
    mock_ari_server = await aiohttp_client(app)

    monkeypatch.setattr(
        "src.asterisk_caller.asterisk_caller.ASTERISK_URL",
        str(mock_ari_server.make_url("")).rstrip("/"),
    )
    monkeypatch.setattr(
        "src.asterisk_caller.asterisk_caller.ASTERISK_CHAN_TYPE",
        "PJSIP/py-phone-caller",
    )

    caller_app = await init_app()
    caller_client = await aiohttp_client(caller_app)

    resp = await caller_client.get("/ready")
    assert resp.status == 200
    data = await resp.json()
    assert data["ready"] is True
    assert "asterisk_ari" in data["checks"]
    assert "pjsip_trunk" in data["checks"]
    assert data["checks"]["pjsip_trunk"]["ready"] is True


# ---------------------------------------------------------------------------
# Extra behavioral lock-in tests
# ---------------------------------------------------------------------------

def test_format_phone():
    assert _format_phone("+39123456789") == "0039123456789"
    assert _format_phone("0039123456789") == "0039123456789"
    assert _format_phone("12345") == "12345"


@pytest.mark.asyncio
async def test_get_asterisk_query_string():
    qs1 = await get_asterisk_query_string("PJSIP/provider-trunk", "+39123456")
    assert "endpoint=PJSIP/0039123456@provider-trunk" in qs1

    qs2 = await get_asterisk_query_string("SIP/{phone}@custom-trunk", "+39987654")
    assert "endpoint=SIP/0039987654@custom-trunk" in qs2

    qs3 = await get_asterisk_query_string("Local", "100")
    assert "endpoint=Local/100" in qs3


@pytest.mark.asyncio
async def test_endpoint_call_to_queue(aiohttp_client):
    from src.asterisk_caller.asterisk_caller import init_app
    app = await init_app()
    client = await aiohttp_client(app)

    resp = await client.post("/call_to_queue", json={"phone": "0039123456", "message": "Queue alert"})
    assert resp.status == 200
    assert await resp.json() == {"status": 200}

    # Should have queued item in asterisk_caller.CALL_QUEUE
    item = asterisk_caller.CALL_QUEUE.get(timeout=2.0)
    assert item["phone"] == "0039123456"
    assert item["message"] == "Queue alert"


@pytest.mark.asyncio
async def test_endpoint_place_call_missing_params(aiohttp_client):
    from src.asterisk_caller.asterisk_caller import init_app
    app = await init_app()
    client = await aiohttp_client(app)

    resp = await client.post("/place_call", json={"phone": "12345"})
    assert resp.status == 400


@pytest.mark.asyncio
async def test_endpoint_asterisk_play_success(aiohttp_client):
    from src.asterisk_caller.asterisk_caller import init_app
    app = await init_app()
    client = await aiohttp_client(app)

    with patch("src.asterisk_caller.asterisk_caller.ClientSession") as mock_session_cls, \
         patch("src.asterisk_caller.asterisk_caller.send_ari_continue", new_callable=AsyncMock) as mock_cont:
        mock_resp = AsyncMock()
        mock_resp.status = 201
        mock_session = AsyncMock()
        mock_session.post.return_value = mock_resp
        mock_session.__aenter__.return_value = mock_session
        mock_session_cls.return_value = mock_session

        resp = await client.post(
            "/play",
            json={"asterisk_chan": "PJSIP/chan-01", "msg_chk_sum": "hash123", "lang": "it"},
        )
        assert resp.status == 200
        assert await resp.json() == {"status": 201}
        mock_cont.assert_called_once()


@pytest.mark.asyncio
async def test_endpoint_place_call_ari_500_returns_json(aiohttp_client, monkeypatch):
    """Genuine ARI 5xx errors must return application/json with detail, not raw text/plain 500."""
    from src.asterisk_caller.asterisk_caller import init_app, ari_circuit_breaker

    ari_circuit_breaker.close()

    ari_app = web.Application()

    async def ari_internal_error(request):
        return web.json_response({"message": "Internal PBX failure"}, status=500)

    ari_app.router.add_route("POST", "/ari/channels", ari_internal_error)
    mock_ari_server = await aiohttp_client(ari_app)

    monkeypatch.setattr(
        "src.asterisk_caller.asterisk_caller.ASTERISK_URL",
        str(mock_ari_server.make_url("")).rstrip("/"),
    )
    monkeypatch.setattr(
        "src.asterisk_caller.asterisk_caller.ASTERISK_ARI_CHANNELS",
        "ari/channels",
    )

    caller_app = await init_app()
    caller_client = await aiohttp_client(caller_app)

    resp = await caller_client.post(
        "/place_call",
        json={"phone": "1000", "message": "Diagnostic test"},
    )
    assert resp.status == 500
    assert resp.content_type == "application/json"
    data = await resp.json()
    assert data["status"] == 500
    assert "Internal PBX failure" in data["error"]

    ari_circuit_breaker.close()


@pytest.mark.asyncio
async def test_allocation_failed_does_not_trip_circuit_breaker(aiohttp_client, monkeypatch):
    """Per-endpoint ARI 'Allocation failed' responses must not open the global PBX circuit breaker."""
    from aiobreaker.state import CircuitBreakerState
    from src.asterisk_caller.asterisk_caller import init_app, ari_circuit_breaker

    ari_circuit_breaker.close()

    ari_app = web.Application()

    async def ari_alloc_failed(request):
        return web.json_response({"message": "Allocation failed"}, status=500)

    ari_app.router.add_route("POST", "/ari/channels", ari_alloc_failed)
    mock_ari_server = await aiohttp_client(ari_app)

    monkeypatch.setattr(
        "src.asterisk_caller.asterisk_caller.ASTERISK_URL",
        str(mock_ari_server.make_url("")).rstrip("/"),
    )
    monkeypatch.setattr(
        "src.asterisk_caller.asterisk_caller.ASTERISK_ARI_CHANNELS",
        "ari/channels",
    )

    caller_app = await init_app()
    caller_client = await aiohttp_client(caller_app)

    # Exceed fail_max (3) with 5 consecutive allocation failures — breaker must remain CLOSED
    for _ in range(5):
        resp = await caller_client.post(
            "/place_call",
            json={"phone": "999999", "message": "Unregistered endpoint"},
        )
        assert resp.status == 502
        assert resp.content_type == "application/json"
        data = await resp.json()
        assert data["status"] == 502
        assert "Allocation failed" in data["error"]

    assert ari_circuit_breaker.current_state == CircuitBreakerState.CLOSED
    assert ari_circuit_breaker.fail_counter == 0


def test_normalize_call_flow():
    from src.asterisk_caller.services import normalize_call_flow

    assert normalize_call_flow(None, "basic") == "basic"
    assert normalize_call_flow("", "advanced") == "advanced"
    assert normalize_call_flow("ADVANCED", "basic") == "advanced"
    assert normalize_call_flow("Basic", "advanced") == "basic"
    with pytest.raises(ValueError, match="Unsupported call_flow"):
        normalize_call_flow("invalid", "basic")


@pytest.mark.asyncio
async def test_place_call_advanced_flow_injects_ari_variables_and_registers_call(
    aiohttp_client, monkeypatch
):
    from src.asterisk_caller.asterisk_caller import ari_circuit_breaker, init_app

    ari_circuit_breaker.close()
    captured_ari: list[dict[str, object]] = []
    captured_reg: list[dict[str, str]] = []

    mock_app = web.Application()

    async def ari_channels(request):
        raw_body = await request.read()
        captured_ari.append(
            {
                "query": dict(request.query),
                "json": await request.json() if raw_body else None,
            }
        )
        return web.json_response({"id": "chan-adv-01"}, status=200)

    async def register_call(request):
        captured_reg.append(dict(request.query))
        return web.json_response({"status": 200}, status=200)

    mock_app.router.add_route("POST", "/ari/channels", ari_channels)
    mock_app.router.add_route("POST", "/register_call", register_call)
    mock_srv = await aiohttp_client(mock_app)
    base_url = str(mock_srv.make_url("")).rstrip("/")

    monkeypatch.setenv("PPC_PREWARM_AUDIO", "0")
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.ASTERISK_URL", base_url)
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.ASTERISK_ARI_CHANNELS", "ari/channels")
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.CALL_REGISTER_URL", base_url)
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.CALL_REGISTER_APP_ROUTE_REGISTER_CALL", "register_call")

    caller_app = await init_app()
    caller_client = await aiohttp_client(caller_app)

    resp = await caller_client.post(
        "/place_call",
        json={
            "phone": "1001",
            "message": "Advanced test alert",
            "call_flow": "advanced",
            "oncall": True,
        },
    )
    assert resp.status == 200
    assert len(captured_ari) == 1
    assert captured_ari[0]["json"] == {
        "variables": {"PPC_CALL_FLOW": "advanced", "PPC_MAX_REPEATS": "3"}
    }
    assert len(captured_reg) == 1
    assert captured_reg[0]["call_flow"] == "advanced"
    assert captured_reg[0]["oncall"] == "true"


@pytest.mark.asyncio
async def test_place_call_default_basic_flow_leaves_ari_body_empty(
    aiohttp_client, monkeypatch
):
    from src.asterisk_caller.asterisk_caller import ari_circuit_breaker, init_app

    ari_circuit_breaker.close()
    captured_ari: list[bytes] = []

    mock_app = web.Application()

    async def ari_channels(request):
        captured_ari.append(await request.read())
        return web.json_response({"id": "chan-basic-01"}, status=200)

    async def register_call(request):
        return web.json_response({"status": 200}, status=200)

    mock_app.router.add_route("POST", "/ari/channels", ari_channels)
    mock_app.router.add_route("POST", "/register_call", register_call)
    mock_srv = await aiohttp_client(mock_app)
    base_url = str(mock_srv.make_url("")).rstrip("/")

    monkeypatch.setenv("PPC_PREWARM_AUDIO", "0")
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.ASTERISK_URL", base_url)
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.ASTERISK_ARI_CHANNELS", "ari/channels")
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.CALL_REGISTER_URL", base_url)
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.CALL_REGISTER_APP_ROUTE_REGISTER_CALL", "register_call")
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.CALL_FLOW_MODE", "basic")

    caller_app = await init_app()
    caller_client = await aiohttp_client(caller_app)

    resp = await caller_client.post(
        "/place_call",
        json={"phone": "1000", "message": "Basic test alert"},
    )
    assert resp.status == 200
    assert captured_ari == [b""]


@pytest.mark.asyncio
async def test_place_call_invalid_call_flow_returns_400(aiohttp_client):
    from src.asterisk_caller.asterisk_caller import init_app

    caller_app = await init_app()
    caller_client = await aiohttp_client(caller_app)

    resp = await caller_client.post(
        "/place_call",
        json={"phone": "1000", "message": "Invalid flow", "call_flow": "bogus"},
    )
    assert resp.status == 400


async def _setup_mock_ari_and_register(aiohttp_client, monkeypatch):
    from src.asterisk_caller.asterisk_caller import ari_circuit_breaker

    ari_circuit_breaker.close()
    captured_ari: list[dict[str, object]] = []
    captured_reg: list[dict[str, str]] = []

    mock_app = web.Application()

    async def ari_channels(request):
        raw_body = await request.read()
        captured_ari.append(
            {
                "raw": raw_body,
                "json": await request.json() if raw_body else None,
            }
        )
        return web.json_response({"id": "chan-dl-01"}, status=200)

    async def register_call(request):
        captured_reg.append(dict(request.query))
        return web.json_response({"status": 200}, status=200)

    mock_app.router.add_route("POST", "/ari/channels", ari_channels)
    mock_app.router.add_route("POST", "/register_call", register_call)
    mock_srv = await aiohttp_client(mock_app)
    base_url = str(mock_srv.make_url("")).rstrip("/")

    monkeypatch.setenv("PPC_PREWARM_AUDIO", "0")
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.ASTERISK_URL", base_url)
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.ASTERISK_ARI_CHANNELS", "ari/channels")
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.CALL_REGISTER_URL", base_url)
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.CALL_REGISTER_APP_ROUTE_REGISTER_CALL", "register_call")
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.CALL_FLOW_MODE", "basic")
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.DIALPLAN_LANGUAGE", "en")

    return captured_ari, captured_reg


@pytest.mark.asyncio
async def test_place_call_dialplan_lang_precedence_and_explicit_override(
    aiohttp_client, monkeypatch
):
    from src.asterisk_caller.asterisk_caller import init_app

    captured_ari, captured_reg = await _setup_mock_ari_and_register(aiohttp_client, monkeypatch)
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.DIALPLAN_LANGUAGE", "it")

    caller_app = await init_app()
    caller_client = await aiohttp_client(caller_app)

    # Explicit dialplan_lang (alias 'fra') overrides both TTS lang='spa' and global default 'it'
    resp = await caller_client.post(
        "/place_call",
        json={
            "phone": "1001",
            "message": "Alert in French menu",
            "lang": "spa",
            "dialplan_lang": "fra",
        },
    )
    assert resp.status == 200
    assert captured_ari[-1]["json"] == {"variables": {"PPC_DIALPLAN_LANG": "fr"}}
    assert captured_reg[-1]["lang"] == "spa"
    assert captured_reg[-1]["dialplan_lang"] == "fr"


@pytest.mark.asyncio
async def test_place_call_tts_lang_auto_maps_without_persisting_explicit_dialplan_override(
    aiohttp_client, monkeypatch
):
    from src.asterisk_caller.asterisk_caller import init_app

    captured_ari, captured_reg = await _setup_mock_ari_and_register(aiohttp_client, monkeypatch)
    caller_app = await init_app()
    caller_client = await aiohttp_client(caller_app)

    # TTS lang='spa' auto-maps to 'es' in ARI, but explicit dialplan_lang is NOT persisted
    resp = await caller_client.post(
        "/place_call",
        json={"phone": "1001", "message": "Alerta en español", "lang": "spa"},
    )
    assert resp.status == 200
    assert captured_ari[-1]["json"] == {"variables": {"PPC_DIALPLAN_LANG": "es"}}
    assert captured_reg[-1]["lang"] == "spa"
    assert "dialplan_lang" not in captured_reg[-1]


@pytest.mark.asyncio
async def test_place_call_unsupported_tts_lang_falls_back_to_global_default(
    aiohttp_client, monkeypatch
):
    from src.asterisk_caller.asterisk_caller import init_app

    captured_ari, captured_reg = await _setup_mock_ari_and_register(aiohttp_client, monkeypatch)
    caller_app = await init_app()
    caller_client = await aiohttp_client(caller_app)

    # Unsupported TTS lang='nl' with global default 'en' -> falls back to 'en' with empty ARI body
    resp = await caller_client.post(
        "/place_call",
        json={"phone": "1001", "message": "Dutch alert", "lang": "nl"},
    )
    assert resp.status == 200
    assert captured_ari[-1]["raw"] == b""
    assert "dialplan_lang" not in captured_reg[-1]

    # Unsupported TTS lang='nl' with global default 'de' -> falls back to global 'de'
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.DIALPLAN_LANGUAGE", "de")
    resp2 = await caller_client.post(
        "/place_call",
        json={"phone": "1001", "message": "Dutch alert", "lang": "nl"},
    )
    assert resp2.status == 200
    assert captured_ari[-1]["json"] == {"variables": {"PPC_DIALPLAN_LANG": "de"}}
    assert "dialplan_lang" not in captured_reg[-1]


@pytest.mark.asyncio
async def test_place_call_explicit_en_overrides_non_english_global_default(
    aiohttp_client, monkeypatch
):
    from src.asterisk_caller.asterisk_caller import init_app

    captured_ari, captured_reg = await _setup_mock_ari_and_register(aiohttp_client, monkeypatch)
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.DIALPLAN_LANGUAGE", "es")

    caller_app = await init_app()
    caller_client = await aiohttp_client(caller_app)

    resp = await caller_client.post(
        "/place_call",
        json={"phone": "1001", "message": "English prompt override", "dialplan_lang": "en"},
    )
    assert resp.status == 200
    assert captured_ari[-1]["json"] == {"variables": {"PPC_DIALPLAN_LANG": "en"}}
    assert captured_reg[-1]["dialplan_lang"] == "en"


@pytest.mark.asyncio
async def test_place_call_advanced_flow_combines_with_dialplan_lang(
    aiohttp_client, monkeypatch
):
    from src.asterisk_caller.asterisk_caller import init_app

    captured_ari, captured_reg = await _setup_mock_ari_and_register(aiohttp_client, monkeypatch)
    caller_app = await init_app()
    caller_client = await aiohttp_client(caller_app)

    resp = await caller_client.post(
        "/place_call",
        json={
            "phone": "1001",
            "message": "Advanced Hebrew alert",
            "call_flow": "advanced",
            "dialplan_lang": "he_IL",
        },
    )
    assert resp.status == 200
    assert captured_ari[-1]["json"] == {
        "variables": {
            "PPC_CALL_FLOW": "advanced",
            "PPC_MAX_REPEATS": "3",
            "PPC_DIALPLAN_LANG": "he",
        }
    }
    assert captured_reg[-1]["dialplan_lang"] == "he"
    assert captured_reg[-1]["call_flow"] == "advanced"


@pytest.mark.asyncio
async def test_place_call_and_queue_invalid_dialplan_lang_returns_400(aiohttp_client):
    from src.asterisk_caller.asterisk_caller import init_app

    caller_app = await init_app()
    caller_client = await aiohttp_client(caller_app)

    resp_place = await caller_client.post(
        "/place_call",
        json={"phone": "1000", "message": "Invalid lang", "dialplan_lang": "klingon"},
    )
    assert resp_place.status == 400

    resp_queue = await caller_client.post(
        "/call_to_queue",
        json={"phone": "1000", "message": "Invalid lang", "dialplan_lang": "klingon"},
    )
    assert resp_queue.status == 400


@pytest.mark.asyncio
async def test_call_to_queue_serializes_and_deserializes_dialplan_lang(
    aiohttp_client, monkeypatch
):
    import asyncio
    import queue as stdlib_queue
    from src.asterisk_caller.asterisk_caller import init_app
    from src.asterisk_caller.services import manage_call_queue

    test_q: stdlib_queue.Queue = stdlib_queue.Queue()
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.CALL_QUEUE", test_q)

    caller_app = await init_app()
    caller_client = await aiohttp_client(caller_app)

    resp = await caller_client.post(
        "/call_to_queue",
        json={
            "phone": "1002",
            "message": "Queued localized alert",
            "lang": "arb",
            "dialplan_lang": "heb",
            "call_flow": "advanced",
        },
    )
    assert resp.status == 200

    # Push shutdown sentinel and run manage_call_queue in a worker thread (matching production)
    test_q.put_nowait(None)
    received_calls: list[tuple[str, str, dict[str, object]]] = []

    async def fake_start(phone, message, **kwargs):
        received_calls.append((phone, message, kwargs))

    await asyncio.to_thread(
        manage_call_queue, queue=test_q, call_start_fn=fake_start, wait_cycle=0
    )
    assert len(received_calls) == 1
    assert received_calls[0] == (
        "1002",
        "Queued localized alert",
        {"lang": "arb", "dialplan_lang": "he", "call_flow": "advanced"},
    )


@pytest.mark.asyncio
async def test_place_call_portuguese_dialplan_lang_routing(aiohttp_client, monkeypatch):
    from src.asterisk_caller.asterisk_caller import init_app

    captured_ari, captured_reg = await _setup_mock_ari_and_register(aiohttp_client, monkeypatch)
    caller_app = await init_app()
    caller_client = await aiohttp_client(caller_app)

    # Explicit pt_PT
    resp_pt = await caller_client.post(
        "/place_call",
        json={"phone": "1001", "message": "Alerta em Portugal", "dialplan_lang": "pt_PT"},
    )
    assert resp_pt.status == 200
    assert captured_ari[-1]["json"] == {"variables": {"PPC_DIALPLAN_LANG": "pt_PT"}}
    assert captured_reg[-1]["dialplan_lang"] == "pt_PT"

    # Explicit pt-BR normalized to pt_BR
    resp_br = await caller_client.post(
        "/place_call",
        json={"phone": "1001", "message": "Alerta no Brasil", "dialplan_lang": "pt-BR"},
    )
    assert resp_br.status == 200
    assert captured_ari[-1]["json"] == {"variables": {"PPC_DIALPLAN_LANG": "pt_BR"}}
    assert captured_reg[-1]["dialplan_lang"] == "pt_BR"

    # Bare TTS lang='pt' -> pt_PT without persisting explicit dialplan_lang
    resp_bare_pt = await caller_client.post(
        "/place_call",
        json={"phone": "1001", "message": "Alerta PT", "lang": "pt"},
    )
    assert resp_bare_pt.status == 200
    assert captured_ari[-1]["json"] == {"variables": {"PPC_DIALPLAN_LANG": "pt_PT"}}
    assert "dialplan_lang" not in captured_reg[-1]

    # Kokoro Brazilian TTS lang='p' -> pt_BR without persisting explicit dialplan_lang
    resp_kokoro_p = await caller_client.post(
        "/place_call",
        json={"phone": "1001", "message": "Alerta BR", "lang": "p"},
    )
    assert resp_kokoro_p.status == 200
    assert captured_ari[-1]["json"] == {"variables": {"PPC_DIALPLAN_LANG": "pt_BR"}}
    assert "dialplan_lang" not in captured_reg[-1]

    # MMS Portuguese lang='por' -> pt_PT
    resp_mms_por = await caller_client.post(
        "/place_call",
        json={"phone": "1001", "message": "Alerta MMS", "lang": "por"},
    )
    assert resp_mms_por.status == 200
    assert captured_ari[-1]["json"] == {"variables": {"PPC_DIALPLAN_LANG": "pt_PT"}}

    # Invalid dialplan_lang='br' (Breton) must be rejected with HTTP 400
    resp_bad_br = await caller_client.post(
        "/place_call",
        json={"phone": "1001", "message": "Bad code", "dialplan_lang": "br"},
    )
    assert resp_bad_br.status == 400


@pytest.mark.asyncio
async def test_active_channels_bulk_lists_live_ari_channels_and_empty_state(
    aiohttp_client, monkeypatch
):
    from src.asterisk_caller.asterisk_caller import ari_circuit_breaker, init_app

    ari_circuit_breaker.close()
    ari_state = {
        "channels": [
            {
                "id": "1797778310.0",
                "state": "Up",
                "name": "PJSIP/py-phone-caller-00000001",
                "dialplan": {"context": "py-phone-caller", "exten": "3216", "priority": 14},
                "caller": {"name": "Hidden", "number": "000"},
            },
            {
                "id": "1797778310.10",
                "state": "Ringing",
                "name": "PJSIP/py-phone-caller-00000002",
                "dialplan": {"context": "py-phone-caller", "exten": "3216", "priority": 1},
            },
        ],
        "auth_headers": [],
    }

    ari_app = web.Application()

    async def list_channels_handler(request):
        ari_state["auth_headers"].append(request.headers.get("Authorization"))
        return web.json_response(ari_state["channels"], status=200)

    ari_app.router.add_route("GET", "/ari/channels", list_channels_handler)
    mock_ari = await aiohttp_client(ari_app)
    base_url = str(mock_ari.make_url("")).rstrip("/")

    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.ASTERISK_URL", base_url)
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.ASTERISK_ARI_CHANNELS", "ari/channels")

    caller_app = await init_app()
    caller_client = await aiohttp_client(caller_app)

    try:
        resp = await caller_client.get("/active_channels")
        assert resp.status == 200
        data = await resp.json()
        assert data["status"] == 200
        assert data["active"] is True
        assert data["channel_ids"] == ["1797778310.0", "1797778310.10"]
        assert data["channels"] == [
            {
                "id": "1797778310.0",
                "state": "Up",
                "name": "PJSIP/py-phone-caller-00000001",
                "dialplan": {"context": "py-phone-caller", "exten": "3216", "priority": 14},
            },
            {
                "id": "1797778310.10",
                "state": "Ringing",
                "name": "PJSIP/py-phone-caller-00000002",
                "dialplan": {"context": "py-phone-caller", "exten": "3216", "priority": 1},
            },
        ]
        assert ari_state["auth_headers"][0].startswith("Basic ")

        # Empty active channels list returns 200 with active=False
        ari_state["channels"] = []
        resp_empty = await caller_client.get("/active_channels")
        assert resp_empty.status == 200
        empty_data = await resp_empty.json()
        assert empty_data == {
            "status": 200,
            "active": False,
            "channel_ids": [],
            "channels": [],
        }
    finally:
        ari_circuit_breaker.close()


@pytest.mark.asyncio
async def test_active_channels_single_channel_lookup_200_and_404_keeps_breaker_closed(
    aiohttp_client, monkeypatch
):
    from aiobreaker.state import CircuitBreakerState
    from src.asterisk_caller.asterisk_caller import ari_circuit_breaker, init_app

    ari_circuit_breaker.close()
    seen_paths: list[str] = []
    live_channels = {
        "1797778310.0": {
            "id": "1797778310.0",
            "state": "Up",
            "name": "PJSIP/py-phone-caller-00000001",
            "dialplan": {"context": "py-phone-caller", "exten": "3216", "priority": 14},
        }
    }

    ari_app = web.Application()

    async def get_channel_handler(request):
        seen_paths.append(request.raw_path)
        chan_id = request.match_info["chan_id"]
        if chan_id in live_channels:
            return web.json_response(live_channels[chan_id], status=200)
        return web.json_response({"message": "Channel not found"}, status=404)

    ari_app.router.add_route("GET", "/ari/channels/{chan_id:.+}", get_channel_handler)
    mock_ari = await aiohttp_client(ari_app)
    base_url = str(mock_ari.make_url("")).rstrip("/")

    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.ASTERISK_URL", base_url)
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.ASTERISK_ARI_CHANNELS", "ari/channels")

    caller_app = await init_app()
    caller_client = await aiohttp_client(caller_app)

    try:
        # Found channel -> 200 active=True
        resp_found = await caller_client.get("/active_channels", params={"channel_id": "1797778310.0"})
        assert resp_found.status == 200
        found_data = await resp_found.json()
        assert found_data == {
            "status": 200,
            "active": True,
            "channel_id": "1797778310.0",
            "channel_ids": ["1797778310.0"],
            "channel": {
                "id": "1797778310.0",
                "state": "Up",
                "name": "PJSIP/py-phone-caller-00000001",
                "dialplan": {"context": "py-phone-caller", "exten": "3216", "priority": 14},
            },
        }

        # Repeated 404 lookups (> fail_max=3) return 200 active=False and NEVER trip circuit breaker
        for idx in range(5):
            missing_id = f"1797778310.9{idx}"
            resp_missing = await caller_client.get("/active_channels", params={"channel_id": missing_id})
            assert resp_missing.status == 200
            missing_data = await resp_missing.json()
            assert missing_data == {
                "status": 200,
                "active": False,
                "channel_id": missing_id,
                "channel_ids": [],
                "channel": None,
            }

        assert ari_circuit_breaker.current_state == CircuitBreakerState.CLOSED
        assert ari_circuit_breaker.fail_counter == 0

        # Special characters in channel_id are percent-encoded before hitting ARI
        resp_encoded = await caller_client.get("/active_channels", params={"channel_id": "chan/with space"})
        assert resp_encoded.status == 200
        assert (await resp_encoded.json())["active"] is False
        assert seen_paths[-1] == "/ari/channels/chan%2Fwith%20space"
    finally:
        ari_circuit_breaker.close()


@pytest.mark.asyncio
async def test_active_channels_returns_503_on_ari_error_and_circuit_breaker_open(
    aiohttp_client, monkeypatch
):
    from aiobreaker.state import CircuitBreakerState
    from src.asterisk_caller.asterisk_caller import ari_circuit_breaker, init_app

    ari_circuit_breaker.close()
    ari_hits = {"count": 0}

    ari_app = web.Application()

    async def ari_500_handler(request):
        ari_hits["count"] += 1
        return web.json_response({"message": "Asterisk unavailable"}, status=500)

    ari_app.router.add_route("GET", "/ari/channels", ari_500_handler)
    ari_app.router.add_route("GET", "/ari/channels/{chan_id:.+}", ari_500_handler)
    mock_ari = await aiohttp_client(ari_app)
    base_url = str(mock_ari.make_url("")).rstrip("/")

    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.ASTERISK_URL", base_url)
    monkeypatch.setattr("src.asterisk_caller.asterisk_caller.ASTERISK_ARI_CHANNELS", "ari/channels")

    caller_app = await init_app()
    caller_client = await aiohttp_client(caller_app)

    try:
        # 3 failures trip the circuit breaker (fail_max=3); each returns HTTP 503 JSON
        for _ in range(3):
            resp = await caller_client.get("/active_channels")
            assert resp.status == 503
            assert resp.content_type == "application/json"
            data = await resp.json()
            assert data["status"] == 503

        assert ari_circuit_breaker.current_state == CircuitBreakerState.OPEN
        hits_when_opened = ari_hits["count"]

        # Subsequent bulk and single-channel requests fail fast with 503 without touching ARI
        resp_bulk_open = await caller_client.get("/active_channels")
        assert resp_bulk_open.status == 503
        assert "circuit breaker open" in (await resp_bulk_open.json())["error"].lower()

        resp_single_open = await caller_client.get(
            "/active_channels", params={"channel_id": "1797778310.0"}
        )
        assert resp_single_open.status == 503
        assert "circuit breaker open" in (await resp_single_open.json())["error"].lower()
        assert ari_hits["count"] == hits_when_opened

        # Unreachable ARI host/port also returns HTTP 503 when breaker is closed
        ari_circuit_breaker.close()
        monkeypatch.setattr("src.asterisk_caller.asterisk_caller.ASTERISK_URL", "http://127.0.0.1:59998")
        resp_conn_err = await caller_client.get("/active_channels")
        assert resp_conn_err.status == 503
        assert (await resp_conn_err.json())["status"] == 503
    finally:
        ari_circuit_breaker.close()


@pytest.mark.asyncio
async def test_root_catalog_and_openapi_expose_active_channels(aiohttp_client):
    from src.asterisk_caller.asterisk_caller import init_app

    caller_app = await init_app()
    caller_client = await aiohttp_client(caller_app)

    resp_root = await caller_client.get("/")
    assert resp_root.status == 200
    catalog = await resp_root.json()
    assert "GET /active_channels" in catalog["endpoints"]

    resp_spec = await caller_client.get("/docs/swagger.json")
    assert resp_spec.status == 200
    spec = await resp_spec.json()
    assert "/active_channels" in spec["paths"]
    assert "get" in spec["paths"]["/active_channels"]
    params = spec["paths"]["/active_channels"]["get"]["parameters"]
    assert any(p["name"] == "channel_id" and p["in"] == "query" for p in params)


@pytest.mark.asyncio
async def test_asterisk_play_rejects_path_traversal_and_query_injection(aiohttp_client):
    from src.asterisk_caller.asterisk_caller import init_app

    caller_app = await init_app()
    caller_client = await aiohttp_client(caller_app)

    bad_payloads = [
        {"asterisk_chan": "../asterisk/modules", "msg_chk_sum": "hash123", "lang": "en"},
        {"asterisk_chan": "1797778310.0?hangup=1&x=2", "msg_chk_sum": "hash123", "lang": "en"},
        {"asterisk_chan": "1797778310.0", "msg_chk_sum": "../../etc/passwd", "lang": "en"},
        {"asterisk_chan": "1797778310.0", "msg_chk_sum": "hash123&extra=1", "lang": "en"},
        {"asterisk_chan": "1797778310.0", "msg_chk_sum": "hash123", "lang": "pt_PT/../../x"},
    ]
    for payload in bad_payloads:
        resp = await caller_client.post("/play", json=payload)
        assert resp.status == 400, f"Expected 400 for {payload}"
        body = await resp.json()
        assert body["status"] == 400


@pytest.mark.asyncio
async def test_get_asterisk_query_string_encodes_injected_delimiters():
    qs = await get_asterisk_query_string("PJSIP/provider-trunk", "1000&app=evil#frag")
    assert "1000%26app%3Devil%23frag@provider-trunk" in qs
    assert "&app=evil" not in qs




