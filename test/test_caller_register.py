"""
Unit and integration tests for caller_register.

Tests cover:
- Parameter extraction and validation (JSON and query string)
- Database schema repair, migration reconciliation, and table verification
- Call attempt state machine (new cycle vs ongoing cycle within retry period)
- Acknowledgment and heard status endpoints
- Voice message retrieval and checksum calculation
- Timezone parsing and conversion for scheduled calls
- Service readiness and catalog endpoints
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from aiohttp import web, streams
from aiohttp.test_utils import make_mocked_request

from src.caller_register import caller_register
from src.caller_register.constants import (
    CALL_REGISTER_APP_ROUTE_ACKNOWLEDGE,
    CALL_REGISTER_APP_ROUTE_ESCALATE,
    CALL_REGISTER_APP_ROUTE_HEARD,
    CALL_REGISTER_APP_ROUTE_REGISTER_CALL,
    CALL_REGISTER_APP_ROUTE_VOICE_MESSAGE,
    CALL_REGISTER_SCHEDULED_CALL_APP_ROUTE,
)


def _make_payload_request(method: str, path: str, payload_bytes: bytes, content_type: str = "application/json"):
    loop = MagicMock()
    reader = streams.StreamReader(protocol=MagicMock(), limit=1024, loop=loop)
    reader.feed_data(payload_bytes)
    reader.feed_eof()
    return make_mocked_request(method, path, payload=reader, headers={"Content-Type": content_type})


# ---------------------------------------------------------------------------
# Unit tests: Parameter Parsing & Validation
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_get_request_parameters_valid_json():
    req = _make_payload_request(
        "POST",
        "/register_call",
        b'{"phone": "12345", "message": "Fire Alarm", "asterisk_chan": "PJSIP/chan-1", "oncall": true, "backup_callee": false}',
    )
    phone, msg, chan, oncall, backup = await caller_register.get_request_parameters(req)
    assert phone == "12345"
    assert msg == "Fire Alarm"
    assert chan == "PJSIP/chan-1"
    assert oncall is True
    assert backup is False


@pytest.mark.asyncio
async def test_get_request_parameters_valid_query():
    req = make_mocked_request(
        "POST",
        "/register_call?phone=54321&message=TestMsg&asterisk_chan=PJSIP/chan-2&oncall=false&backup_callee=true",
    )
    phone, msg, chan, oncall, backup = await caller_register.get_request_parameters(req)
    assert phone == "54321"
    assert msg == "TestMsg"
    assert chan == "PJSIP/chan-2"
    assert oncall is False
    assert backup is True


@pytest.mark.asyncio
async def test_get_request_parameters_missing_raises_bad_request():
    req = make_mocked_request("POST", "/register_call?phone=12345")
    with pytest.raises(web.HTTPBadRequest):
        await caller_register.get_request_parameters(req)


# ---------------------------------------------------------------------------
# Unit tests: Business Logic / Logging Helpers
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_present_or_not_logger():
    # Should not raise exception
    await caller_register.present_or_not_logger("12345", timedelta(seconds=30), "Alert")
    await caller_register.present_or_not_logger("12345", None, "Alert")


@pytest.mark.asyncio
async def test_defining_first_dial_time():
    with patch("src.caller_register.caller_register.get_first_dial_age", new_callable=AsyncMock) as mock_age:
        mock_age.return_value = timedelta(seconds=45)
        age = await caller_register.defining_first_dial_time("chk123", 1, "12345", "Test")
        assert age == timedelta(seconds=45)

    with patch("src.caller_register.caller_register.get_first_dial_age", new_callable=AsyncMock) as mock_age:
        mock_age.side_effect = RuntimeError("DB connection dropped")
        age = await caller_register.defining_first_dial_time("chk123", 1, "12345", "Test")
        assert age is None


# ---------------------------------------------------------------------------
# Integration tests: HTTP Endpoints with aiohttp_client
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_endpoint_register_call_new_attempt(aiohttp_client):
    app = await caller_register.init_app()
    client = await aiohttp_client(app)

    with patch("src.caller_register.caller_register.check_call_yet_present", new_callable=AsyncMock) as mock_check, \
         patch("src.caller_register.caller_register.insert_into_db", new_callable=AsyncMock) as mock_insert:
        mock_check.return_value = None

        resp = await client.post(
            f"/{CALL_REGISTER_APP_ROUTE_REGISTER_CALL}",
            json={"phone": "0039123456", "message": "Server down", "asterisk_chan": "PJSIP/trunk-01"},
        )
        assert resp.status == 200
        data = await resp.json()
        assert data == {"status": 200}
        mock_insert.assert_called_once()


@pytest.mark.asyncio
async def test_endpoint_register_call_existing_attempt(aiohttp_client):
    app = await caller_register.init_app()
    client = await aiohttp_client(app)

    with patch("src.caller_register.caller_register.check_call_yet_present", new_callable=AsyncMock) as mock_check, \
         patch("src.caller_register.caller_register.get_current_call_id", new_callable=AsyncMock) as mock_id, \
         patch("src.caller_register.caller_register.get_first_dial_age", new_callable=AsyncMock) as mock_age, \
         patch("src.caller_register.caller_register.get_dialed_times", new_callable=AsyncMock) as mock_dialed, \
         patch("src.caller_register.caller_register.update_the_call_db_record", new_callable=AsyncMock) as mock_update:
        mock_check.return_value = 1
        mock_id.return_value = 42
        mock_age.return_value = timedelta(seconds=10)
        mock_dialed.return_value = 1

        resp = await client.post(
            f"/{CALL_REGISTER_APP_ROUTE_REGISTER_CALL}",
            json={"phone": "0039123456", "message": "Server down", "asterisk_chan": "PJSIP/trunk-01"},
        )
        assert resp.status == 200
        data = await resp.json()
        assert data == {"status": 200}
        mock_update.assert_called_once()


@pytest.mark.asyncio
async def test_endpoint_acknowledge_success(aiohttp_client):
    app = await caller_register.init_app()
    client = await aiohttp_client(app)

    with patch("src.caller_register.caller_register.update_acknowledgement", new_callable=AsyncMock) as mock_ack:
        mock_ack.return_value = True
        resp = await client.get(f"/{CALL_REGISTER_APP_ROUTE_ACKNOWLEDGE}?asterisk_chan=PJSIP/trunk-01")
        assert resp.status == 200
        assert await resp.json() == {"status": 200}


@pytest.mark.asyncio
async def test_endpoint_acknowledge_expired(aiohttp_client):
    app = await caller_register.init_app()
    client = await aiohttp_client(app)

    with patch("src.caller_register.caller_register.update_acknowledgement", new_callable=AsyncMock) as mock_ack:
        mock_ack.return_value = False
        resp = await client.get(f"/{CALL_REGISTER_APP_ROUTE_ACKNOWLEDGE}?asterisk_chan=PJSIP/trunk-01")
        assert resp.status == 400
        data = await resp.json()
        assert "outside the firing period" in data["message"]


@pytest.mark.asyncio
async def test_endpoint_heard_success(aiohttp_client):
    app = await caller_register.init_app()
    client = await aiohttp_client(app)

    with patch("src.caller_register.caller_register.update_heard_at", new_callable=AsyncMock) as mock_heard:
        resp = await client.get(f"/{CALL_REGISTER_APP_ROUTE_HEARD}?asterisk_chan=PJSIP/trunk-01")
        assert resp.status == 200
        assert await resp.json() == {"status": 200}
        mock_heard.assert_called_once_with("PJSIP/trunk-01")


@pytest.mark.asyncio
async def test_endpoint_voice_message_success(aiohttp_client):
    app = await caller_register.init_app()
    client = await aiohttp_client(app)

    with patch("src.caller_register.caller_register.get_msg_chk_sum", new_callable=AsyncMock) as mock_msg:
        mock_msg.return_value = ("Database replication lagging", "a1b2c3d4e5")
        resp = await client.post(
            f"/{CALL_REGISTER_APP_ROUTE_VOICE_MESSAGE}",
            json={"asterisk_chan": "PJSIP/trunk-01"},
        )
        assert resp.status == 200
        data = await resp.json()
        assert data["message"] == "Database replication lagging"
        assert data["msg_chk_sum"] == "a1b2c3d4e5"


@pytest.mark.asyncio
async def test_endpoint_scheduled_call_success(aiohttp_client):
    app = await caller_register.init_app()
    client = await aiohttp_client(app)

    with patch("src.caller_register.caller_register.insert_scheduled_call", new_callable=AsyncMock) as mock_sched:
        resp = await client.post(
            f"/{CALL_REGISTER_SCHEDULED_CALL_APP_ROUTE}",
            json={
                "phone": "0039123456",
                "message": "Maintenance reminder",
                "scheduled_at": "2026-10-10 14:00:00",
            },
        )
        assert resp.status == 200
        assert await resp.json() == {"status": 200}
        mock_sched.assert_called_once()


@pytest.mark.asyncio
async def test_endpoint_root_catalog(aiohttp_client):
    app = await caller_register.init_app()
    client = await aiohttp_client(app)

    resp = await client.get("/")
    assert resp.status == 200
    data = await resp.json()
    assert data["service"] == "caller_register"
    assert "endpoints" in data


@pytest.mark.asyncio
async def test_endpoint_ready_probe(aiohttp_client):
    app = await caller_register.init_app()
    client = await aiohttp_client(app)

    with patch("src.caller_register.caller_register.check_database_pool", new_callable=AsyncMock) as mock_pool:
        mock_pool.return_value = (True, {"status": "ok"})
        resp = await client.get("/ready")
        assert resp.status == 200
        data = await resp.json()
        assert data["ready"] is True


@pytest.mark.asyncio
async def test_endpoint_escalate_dispatches_next_oncall_contact(aiohttp_client, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    caller_app = web.Application()
    dispatched_calls: list[dict[str, object]] = []

    async def place_call_handler(request):
        dispatched_calls.append(await request.json())
        return web.json_response({"status": 200})

    caller_app.router.add_route("POST", "/place_call", place_call_handler)
    mock_caller_srv = await aiohttp_client(caller_app)

    ab_app = web.Application()

    async def contacts_on_call_handler(request):
        return web.json_response(
            {
                "contacts": [
                    {"phone_number": "1000", "name": "Alice", "surname": "Primary"},
                    {"phone_number": "1001", "name": "Bob", "surname": "Secondary"},
                ],
                "count": 2,
            }
        )

    ab_app.router.add_route("GET", "/contacts_on_call", contacts_on_call_handler)
    mock_ab_srv = await aiohttp_client(ab_app)

    monkeypatch.setattr(
        caller_register,
        "ASTERISK_CALL_URL",
        str(mock_caller_srv.make_url("")).rstrip("/"),
        raising=False,
    )
    monkeypatch.setattr(
        caller_register,
        "CALLER_ADDRESS_BOOK_URL",
        str(mock_ab_srv.make_url("")).rstrip("/"),
        raising=False,
    )

    reg_app = await caller_register.init_app()
    mock_mark = AsyncMock(return_value=True)
    reg_app["service"].db = SimpleNamespace(
        get_call_context_by_channel=AsyncMock(
            return_value={
                "phone": "1000",
                "message": "Database primary down",
                "msg_chk_sum": "chk-db-down",
                "seconds_to_forget": 300,
                "lang": "en",
                "call_flow": "advanced",
                "cycle_done": False,
            }
        ),
        get_active_incident_phones=AsyncMock(return_value=["1000"]),
        mark_call_escalated=mock_mark,
    )
    reg_client = await aiohttp_client(reg_app)

    resp = await reg_client.get(
        f"/{CALL_REGISTER_APP_ROUTE_ESCALATE}?asterisk_chan=chan-1000&format=text"
    )
    assert resp.status == 200
    assert await resp.text() == "ESCALATED"
    mock_mark.assert_awaited_once_with("chan-1000", "1001")

    # Let background escalation dispatch coroutine finish
    await asyncio.sleep(0.05)
    assert len(dispatched_calls) == 1
    assert dispatched_calls[0]["phone"] == "1001"
    assert dispatched_calls[0]["oncall"] is True
    assert dispatched_calls[0]["backup_callee"] is False
    assert dispatched_calls[0]["call_flow"] == "advanced"


@pytest.mark.asyncio
async def test_endpoint_escalate_chained_anti_ping_pong_json(aiohttp_client, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    caller_app = web.Application()
    dispatched_calls: list[dict[str, object]] = []

    async def place_call_handler(request):
        dispatched_calls.append(await request.json())
        return web.json_response({"status": 200})

    caller_app.router.add_route("POST", "/place_call", place_call_handler)
    mock_caller_srv = await aiohttp_client(caller_app)

    ab_app = web.Application()

    async def contacts_on_call_handler(request):
        return web.json_response(
            {
                "contacts": [
                    {"phone_number": "1000", "name": "Alice"},
                    {"phone_number": "1001", "name": "Bob"},
                    {"phone_number": "+393341234567", "name": "Carol"},
                ],
                "count": 3,
            }
        )

    ab_app.router.add_route("GET", "/contacts_on_call", contacts_on_call_handler)
    mock_ab_srv = await aiohttp_client(ab_app)

    monkeypatch.setattr(
        caller_register,
        "ASTERISK_CALL_URL",
        str(mock_caller_srv.make_url("")).rstrip("/"),
        raising=False,
    )
    monkeypatch.setattr(
        caller_register,
        "CALLER_ADDRESS_BOOK_URL",
        str(mock_ab_srv.make_url("")).rstrip("/"),
        raising=False,
    )

    reg_app = await caller_register.init_app()
    mock_mark = AsyncMock(return_value=True)
    # Responder #2 ("1001") presses 6; #1 ("1000") and #2 ("1001") were already tried
    reg_app["service"].db = SimpleNamespace(
        get_call_context_by_channel=AsyncMock(
            return_value={
                "phone": "1001",
                "message": "Database primary down",
                "msg_chk_sum": "chk-db-down",
                "seconds_to_forget": 300,
                "call_flow": "advanced",
                "cycle_done": False,
            }
        ),
        get_active_incident_phones=AsyncMock(return_value=["1000", "1001"]),
        mark_call_escalated=mock_mark,
    )
    reg_client = await aiohttp_client(reg_app)

    resp = await reg_client.get(
        f"/{CALL_REGISTER_APP_ROUTE_ESCALATE}?asterisk_chan=chan-1001"
    )
    assert resp.status == 200
    body = await resp.json()
    assert body["escalated"] is True
    assert body["next_phone"] == "+393341234567"
    mock_mark.assert_awaited_once_with("chan-1001", "+393341234567")

    await asyncio.sleep(0.05)
    assert len(dispatched_calls) == 1
    assert dispatched_calls[0]["phone"] == "+393341234567"


@pytest.mark.asyncio
async def test_endpoint_escalate_no_backup_leaves_call_unclosed_for_ack(aiohttp_client, monkeypatch):
    from types import SimpleNamespace

    ab_app = web.Application()

    async def contacts_on_call_handler(request):
        return web.json_response(
            {"contacts": [{"phone_number": "1000", "name": "Alice"}], "count": 1}
        )

    ab_app.router.add_route("GET", "/contacts_on_call", contacts_on_call_handler)
    mock_ab_srv = await aiohttp_client(ab_app)

    monkeypatch.setattr(
        caller_register,
        "CALLER_ADDRESS_BOOK_URL",
        str(mock_ab_srv.make_url("")).rstrip("/"),
        raising=False,
    )

    reg_app = await caller_register.init_app()
    mock_mark = AsyncMock(return_value=True)
    reg_app["service"].db = SimpleNamespace(
        get_call_context_by_channel=AsyncMock(
            return_value={
                "phone": "1000",
                "message": "Database primary down",
                "msg_chk_sum": "chk-db-down",
                "seconds_to_forget": 300,
                "call_flow": "advanced",
                "cycle_done": False,
            }
        ),
        get_active_incident_phones=AsyncMock(return_value=["1000"]),
        mark_call_escalated=mock_mark,
    )
    reg_client = await aiohttp_client(reg_app)

    resp = await reg_client.get(
        f"/{CALL_REGISTER_APP_ROUTE_ESCALATE}?asterisk_chan=chan-1000&format=text"
    )
    assert resp.status == 200
    assert await resp.text() == "NO_BACKUP"
    mock_mark.assert_not_awaited()


@pytest.mark.asyncio
async def test_endpoint_escalate_same_phone_two_contacts_advances_then_stops(aiohttp_client, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    caller_app = web.Application()
    dispatched_calls: list[dict[str, object]] = []

    async def place_call_handler(request):
        dispatched_calls.append(await request.json())
        return web.json_response({"status": 200})

    caller_app.router.add_route("POST", "/place_call", place_call_handler)
    mock_caller_srv = await aiohttp_client(caller_app)

    ab_app = web.Application()

    async def contacts_on_call_handler(request):
        return web.json_response(
            {
                "contacts": [
                    {"phone_number": "+390123456789", "name": "Alice", "surname": "Primary"},
                    {"phone_number": "+390123456789", "name": "Alice", "surname": "Backup"},
                ],
                "count": 2,
            }
        )

    ab_app.router.add_route("GET", "/contacts_on_call", contacts_on_call_handler)
    mock_ab_srv = await aiohttp_client(ab_app)

    monkeypatch.setattr(
        caller_register,
        "ASTERISK_CALL_URL",
        str(mock_caller_srv.make_url("")).rstrip("/"),
        raising=False,
    )
    monkeypatch.setattr(
        caller_register,
        "CALLER_ADDRESS_BOOK_URL",
        str(mock_ab_srv.make_url("")).rstrip("/"),
        raising=False,
    )

    reg_app = await caller_register.init_app()
    mock_mark = AsyncMock(return_value=True)
    mock_state = AsyncMock(side_effect=[
        ({"390123456789"}, {}),
        ({"390123456789"}, {"390123456789": 1}),
    ])
    reg_app["service"].db = SimpleNamespace(
        get_call_context_by_channel=AsyncMock(
            side_effect=[
                {
                    "phone": "00390123456789",
                    "message": "Same-number escalation test",
                    "msg_chk_sum": "chk-same-phone",
                    "seconds_to_forget": 300,
                    "lang": "en",
                    "call_flow": "advanced",
                    "cycle_done": False,
                },
                {
                    "phone": "00390123456789",
                    "message": "Same-number escalation test",
                    "msg_chk_sum": "chk-same-phone",
                    "seconds_to_forget": 300,
                    "lang": "en",
                    "call_flow": "advanced",
                    "cycle_done": False,
                },
            ]
        ),
        get_active_incident_escalation_state=mock_state,
        mark_call_escalated=mock_mark,
    )
    reg_client = await aiohttp_client(reg_app)

    # Call #1: escalates from Alice Primary to Alice Backup (shares number)
    resp1 = await reg_client.get(
        f"/{CALL_REGISTER_APP_ROUTE_ESCALATE}?asterisk_chan=chan-1&format=text"
    )
    assert resp1.status == 200
    assert await resp1.text() == "ESCALATED"
    mock_mark.assert_awaited_once_with("chan-1", "+390123456789")
    await asyncio.sleep(0.05)
    assert len(dispatched_calls) == 1
    assert dispatched_calls[0]["phone"] == "+390123456789"

    # Call #2: no 3rd contact exists -> NO_BACKUP without closing Call #2
    mock_mark.reset_mock()
    resp2 = await reg_client.get(
        f"/{CALL_REGISTER_APP_ROUTE_ESCALATE}?asterisk_chan=chan-2&format=text"
    )
    assert resp2.status == 200
    assert await resp2.text() == "NO_BACKUP"
    mock_mark.assert_not_awaited()


@pytest.mark.asyncio
async def test_register_call_and_scheduled_call_dialplan_lang_validation_and_persistence(
    aiohttp_client,
):
    from types import SimpleNamespace

    reg_app = await caller_register.init_app()
    mock_insert = AsyncMock()
    mock_sched_insert = AsyncMock()
    reg_app["service"].db = SimpleNamespace(
        check_call_yet_present=AsyncMock(return_value=None),
        insert_into_db=mock_insert,
        insert_scheduled_call=mock_sched_insert,
    )
    reg_client = await aiohttp_client(reg_app)

    # Valid dialplan_lang alias on /register_call is normalized and persisted
    resp = await reg_client.post(
        "/register_call",
        json={
            "phone": "1001",
            "message": "Alert",
            "asterisk_chan": "chan-dl-1",
            "lang": "spa",
            "dialplan_lang": "FR_fr",
            "call_flow": "advanced",
        },
    )
    assert resp.status == 200
    mock_insert.assert_awaited_once()
    assert mock_insert.call_args.kwargs["dialplan_lang"] == "fr"
    assert mock_insert.call_args.kwargs["lang"] == "spa"

    # Invalid dialplan_lang on /register_call -> HTTP 400
    bad_reg = await reg_client.post(
        "/register_call",
        json={
            "phone": "1001",
            "message": "Alert",
            "asterisk_chan": "chan-dl-2",
            "dialplan_lang": "klingon",
        },
    )
    assert bad_reg.status == 400

    # Valid dialplan_lang alias on /scheduled_call is normalized and persisted
    resp_sched = await reg_client.post(
        "/scheduled_call",
        json={
            "phone": "1001",
            "message": "Future alert",
            "scheduled_at": "2026-12-01 09:00:00",
            "lang": "ita",
            "dialplan_lang": "de_DE",
            "call_flow": "advanced",
        },
    )
    assert resp_sched.status == 200
    mock_sched_insert.assert_awaited_once()
    assert mock_sched_insert.call_args.kwargs["dialplan_lang"] == "de"

    # Invalid dialplan_lang on /scheduled_call -> HTTP 400
    bad_sched = await reg_client.post(
        "/scheduled_call",
        json={
            "phone": "1001",
            "message": "Future alert",
            "scheduled_at": "2026-12-01 09:00:00",
            "dialplan_lang": "bogus",
        },
    )
    assert bad_sched.status == 400


@pytest.mark.asyncio
async def test_endpoint_escalate_forwards_explicit_dialplan_lang_only_when_set(
    aiohttp_client, monkeypatch
):
    import asyncio
    from types import SimpleNamespace

    caller_app = web.Application()
    dispatched_calls: list[dict[str, object]] = []

    async def place_call_handler(request):
        dispatched_calls.append(await request.json())
        return web.json_response({"status": 200})

    caller_app.router.add_route("POST", "/place_call", place_call_handler)
    mock_caller_srv = await aiohttp_client(caller_app)

    ab_app = web.Application()

    async def contacts_on_call_handler(request):
        return web.json_response(
            {
                "contacts": [
                    {"phone_number": "1000", "name": "Alice"},
                    {"phone_number": "1001", "name": "Bob"},
                ],
                "count": 2,
            }
        )

    ab_app.router.add_route("GET", "/contacts_on_call", contacts_on_call_handler)
    mock_ab_srv = await aiohttp_client(ab_app)

    monkeypatch.setattr(
        caller_register,
        "ASTERISK_CALL_URL",
        str(mock_caller_srv.make_url("")).rstrip("/"),
        raising=False,
    )
    monkeypatch.setattr(
        caller_register,
        "CALLER_ADDRESS_BOOK_URL",
        str(mock_ab_srv.make_url("")).rstrip("/"),
        raising=False,
    )

    reg_app = await caller_register.init_app()
    reg_app["service"].db = SimpleNamespace(
        get_call_context_by_channel=AsyncMock(
            side_effect=[
                {
                    "phone": "1000",
                    "message": "Alert with override",
                    "msg_chk_sum": "chk-1",
                    "seconds_to_forget": 300,
                    "lang": "spa",
                    "dialplan_lang": "fr",
                    "call_flow": "advanced",
                    "cycle_done": False,
                },
                {
                    "phone": "1000",
                    "message": "Alert without override",
                    "msg_chk_sum": "chk-2",
                    "seconds_to_forget": 300,
                    "lang": "spa",
                    "dialplan_lang": "",
                    "call_flow": "advanced",
                    "cycle_done": False,
                },
            ]
        ),
        get_active_incident_phones=AsyncMock(return_value=["1000"]),
        mark_call_escalated=AsyncMock(return_value=True),
    )
    reg_client = await aiohttp_client(reg_app)

    resp1 = await reg_client.get(
        f"/{CALL_REGISTER_APP_ROUTE_ESCALATE}?asterisk_chan=chan-override&format=text"
    )
    assert resp1.status == 200
    assert await resp1.text() == "ESCALATED"

    resp2 = await reg_client.get(
        f"/{CALL_REGISTER_APP_ROUTE_ESCALATE}?asterisk_chan=chan-auto&format=text"
    )
    assert resp2.status == 200
    assert await resp2.text() == "ESCALATED"

    await asyncio.sleep(0.05)
    assert len(dispatched_calls) == 2
    assert dispatched_calls[0]["lang"] == "spa"
    assert dispatched_calls[0]["dialplan_lang"] == "fr"
    assert dispatched_calls[1]["lang"] == "spa"
    assert "dialplan_lang" not in dispatched_calls[1]


@pytest.mark.asyncio
async def test_scheduled_call_route_does_not_retry_or_mask_internal_type_error():
    from types import SimpleNamespace
    from aiohttp.test_utils import make_mocked_request
    from src.caller_register.routes import scheduled_call

    call_log: list[dict[str, object]] = []

    async def failing_parse_and_schedule(**kwargs):
        call_log.append(kwargs)
        raise TypeError("internal scheduling bug")

    fake_service = SimpleNamespace(parse_and_schedule_call=failing_parse_and_schedule)

    req = make_mocked_request(
        "POST",
        "/scheduled_call?phone=1001&message=Internal+TypeError+schedule&scheduled_at=2026-12-01+09:00:00&lang=ita&dialplan_lang=de_DE&call_flow=advanced",
    )

    with pytest.raises(TypeError, match="internal scheduling bug"):
        await scheduled_call(req, service=fake_service)  # type: ignore[arg-type]

    assert len(call_log) == 1
    assert call_log[0]["dialplan_lang"] == "de"
    assert call_log[0]["call_flow"] == "advanced"
    assert call_log[0]["lang"] == "ita"


@pytest.mark.asyncio
async def test_repair_existing_schema_adds_and_backfills_asterisk_channels_idempotently():
    from caller_register.migrations import repair_existing_schema

    executed_ddl: list[str] = []

    async def capture_ddl(sql: str):
        executed_ddl.append(sql)

    with patch(
        "caller_register.migrations.DB.run_ddl",
        new_callable=AsyncMock,
        side_effect=capture_ddl,
    ):
        assert await repair_existing_schema() is True
        assert await repair_existing_schema() is True

    calls_alters = [s for s in executed_ddl if "ALTER TABLE calls" in s]
    backfills = [s for s in executed_ddl if "UPDATE calls" in s and "asterisk_channels" in s]
    gin_indexes = [
        s for s in executed_ddl if "idx_calls_asterisk_channels" in s and "USING GIN" in s
    ]

    assert len(calls_alters) == 2
    assert len(backfills) == 2
    assert len(gin_indexes) == 2

    for ddl in calls_alters:
        assert "ADD COLUMN IF NOT EXISTS asterisk_channels jsonb DEFAULT '[]'::jsonb NOT NULL" in ddl
    for sql in backfills:
        assert "SET asterisk_channels = jsonb_build_array(asterisk_chan)" in sql
        assert "asterisk_chan IS NOT NULL" in sql
        assert "asterisk_chan <> ''" in sql
        assert "asterisk_channels = '[]'::jsonb" in sql
    for idx_sql in gin_indexes:
        assert "CREATE INDEX IF NOT EXISTS idx_calls_asterisk_channels ON calls USING GIN (asterisk_channels);" in idx_sql


@pytest.mark.asyncio
async def test_multi_leg_endpoints_resolve_earlier_channel_across_ack_heard_msg_and_escalate(
    aiohttp_client, monkeypatch
):
    import asyncio
    import uuid
    from contextlib import asynccontextmanager
    from py_phone_caller_utils.py_phone_caller_db import db_caller_register
    from py_phone_caller_utils.py_phone_caller_db.py_phone_caller_piccolo_app.tables import (
        Calls,
    )

    # In-memory store simulating PostgreSQL Calls table + JSONB containment/append semantics
    store: dict[str, dict[str, object]] = {}
    acquired_locks: list[str] = []

    @asynccontextmanager
    async def spy_mutex(resource_id, **_kwargs):
        acquired_locks.append(str(resource_id))
        yield True

    def _eval_clause(row: dict[str, object], clause) -> bool:
        if hasattr(clause, "first") and hasattr(clause, "second"):
            return _eval_clause(row, clause.first) and _eval_clause(row, clause.second)
        col_name = clause.column._meta.db_column_name
        val = clause.value
        op = clause.operator.__name__
        row_val = row.get(col_name)
        if op == "Equal":
            return row_val == val
        if op == "GreaterEqual":
            return row_val is not None and row_val >= val
        return False

    async def fake_insert(*rows):
        for r in rows:
            row_id = str(getattr(r, "id", None) or uuid.uuid4())
            store[row_id] = {
                "id": row_id,
                "phone": r.phone,
                "message": r.message,
                "asterisk_chan": r.asterisk_chan,
                "asterisk_channels": list(r.asterisk_channels or []),
                "msg_chk_sum": r.msg_chk_sum,
                "call_chk_sum": r.call_chk_sum,
                "unique_chk_sum": r.unique_chk_sum,
                "times_to_dial": r.times_to_dial,
                "dialed_times": r.dialed_times,
                "seconds_to_forget": r.seconds_to_forget,
                "first_dial": r.first_dial,
                "last_dial": r.last_dial,
                "heard_at": r.heard_at,
                "acknowledge_at": r.acknowledge_at,
                "cycle_done": False,
                "oncall": r.oncall,
                "backup_callee": r.backup_callee,
                "lang": r.lang,
                "dialplan_lang": r.dialplan_lang,
                "call_flow": r.call_flow,
                "escalated": False,
                "escalated_to": "",
            }
        return []

    def fake_select(*_cols):
        chain = MagicMock()

        def _where(clause):
            matched = [dict(row) for row in store.values() if _eval_clause(row, clause)]

            class _AwaitableSelect:
                def order_by(self, col, ascending=True):
                    key = col._meta.db_column_name
                    matched.sort(key=lambda r: r.get(key) or datetime.min, reverse=not ascending)
                    return self

                def __await__(self):
                    async def _res():
                        return matched

                    return _res().__await__()

            return _AwaitableSelect()

        chain.where = _where
        return chain

    def fake_update(values: dict):
        chain = MagicMock()

        async def _where(clause):
            for row in store.values():
                if _eval_clause(row, clause):
                    for col, val in values.items():
                        row[col._meta.db_column_name] = val
            return []

        chain.where = _where
        return chain

    def fake_raw(sql: str, *args):
        async def _exec():
            if sql.startswith("SELECT id FROM calls WHERE") and "call_chk_sum =" in sql:
                call_chk = args[1]
                matches = [
                    r
                    for r in store.values()
                    if r["call_chk_sum"] == call_chk and not r["cycle_done"]
                ]
                matches.sort(key=lambda r: r["first_dial"], reverse=True)
                return [{"id": matches[0]["id"]}] if matches else []

            if sql.startswith("SELECT dialed_times FROM calls WHERE"):
                call_chk = args[1]
                matches = [
                    r
                    for r in store.values()
                    if r["call_chk_sum"] == call_chk and not r["cycle_done"]
                ]
                matches.sort(key=lambda r: r["first_dial"], reverse=True)
                return [{"dialed_times": matches[0]["dialed_times"]}] if matches else []

            if sql.startswith("SELECT AGE("):
                for r in store.values():
                    if f"call_chk_sum='{r['call_chk_sum']}'" in sql and f"id='{r['id']}'" in sql:
                        return [{"age": datetime.now(UTC).replace(tzinfo=None) - r["first_dial"]}]
                return []

            if sql.startswith("UPDATE calls SET last_dial ="):
                (
                    now_utc,
                    new_dialed_times,
                    chan_raw,
                    chan_val,
                    _c2,
                    _c3,
                    _c4,
                    lang_val,
                    dialplan_lang_val,
                    call_flow_val,
                    call_chk_sum,
                    current_call_id,
                ) = args
                row = store.get(str(current_call_id))
                if row and row["call_chk_sum"] == call_chk_sum:
                    chans = list(row["asterisk_channels"])
                    old_chan = str(row["asterisk_chan"] or "")
                    if old_chan and old_chan not in chans:
                        chans.append(old_chan)
                    if chan_val and chan_val not in chans:
                        chans.append(chan_val)
                    row["last_dial"] = now_utc
                    row["dialed_times"] = new_dialed_times
                    row["asterisk_chan"] = chan_raw
                    row["asterisk_channels"] = chans
                    if lang_val:
                        row["lang"] = lang_val
                    if dialplan_lang_val:
                        row["dialplan_lang"] = dialplan_lang_val
                    if call_flow_val:
                        row["call_flow"] = call_flow_val
                return []

            if "WHERE asterisk_channels @> jsonb_build_array({}::text)" in sql:
                target_chan = args[0]
                matches = [
                    dict(r)
                    for r in store.values()
                    if target_chan in (r.get("asterisk_channels") or [])
                ]
                matches.sort(key=lambda r: r["first_dial"], reverse=True)
                return matches[:1]

            raise AssertionError(f"Unexpected Calls.raw SQL in test: {sql}")

        return _exec()

    # Fake downstream services for /escalate
    caller_app = web.Application()
    dispatched_calls: list[dict[str, object]] = []

    async def place_call_handler(request):
        dispatched_calls.append(await request.json())
        return web.json_response({"status": 200})

    caller_app.router.add_route("POST", "/place_call", place_call_handler)
    mock_caller_srv = await aiohttp_client(caller_app)

    ab_app = web.Application()

    async def contacts_on_call_handler(_request):
        return web.json_response(
            {
                "contacts": [
                    {"phone_number": "1000", "name": "Alice"},
                    {"phone_number": "1001", "name": "Bob"},
                ],
                "count": 2,
            }
        )

    ab_app.router.add_route("GET", "/contacts_on_call", contacts_on_call_handler)
    mock_ab_srv = await aiohttp_client(ab_app)

    monkeypatch.setattr(
        caller_register,
        "ASTERISK_CALL_URL",
        str(mock_caller_srv.make_url("")).rstrip("/"),
        raising=False,
    )
    monkeypatch.setattr(
        caller_register,
        "CALLER_ADDRESS_BOOK_URL",
        str(mock_ab_srv.make_url("")).rstrip("/"),
        raising=False,
    )

    from src.caller_register.services import CallRegistrationService

    reg_app = await caller_register.init_app()
    reg_app["service"] = CallRegistrationService()
    reg_client = await aiohttp_client(reg_app)

    with (
        patch.object(db_caller_register, "call_mutex", side_effect=spy_mutex),
        patch.object(Calls, "insert", side_effect=fake_insert),
        patch.object(Calls, "select", side_effect=fake_select),
        patch.object(Calls, "update", side_effect=fake_update),
        patch.object(Calls, "raw", side_effect=fake_raw),
    ):
        # 1. Leg 1 originated
        r1 = await reg_client.post(
            f"/{CALL_REGISTER_APP_ROUTE_REGISTER_CALL}",
            json={
                "phone": "1000",
                "message": "CPU high on openalert",
                "asterisk_chan": "1797778310.0",
                "lang": "it",
                "call_flow": "advanced",
            },
        )
        assert r1.status == 200
        assert len(store) == 1
        call_id_1 = next(iter(store.keys()))
        assert store[call_id_1]["asterisk_chan"] == "1797778310.0"
        assert store[call_id_1]["asterisk_channels"] == ["1797778310.0"]

        # 2. Retry leg 2 overwrites asterisk_chan while preserving leg 1 in asterisk_channels
        r2 = await reg_client.post(
            f"/{CALL_REGISTER_APP_ROUTE_REGISTER_CALL}",
            json={
                "phone": "1000",
                "message": "CPU high on openalert",
                "asterisk_chan": "1797778340.1",
                "lang": "it",
                "call_flow": "advanced",
            },
        )
        assert r2.status == 200
        assert len(store) == 1
        assert store[call_id_1]["asterisk_chan"] == "1797778340.1"
        assert store[call_id_1]["asterisk_channels"] == ["1797778310.0", "1797778340.1"]

        # 3. Duplicate leg 2 registration does not duplicate channel history
        r2_dup = await reg_client.post(
            f"/{CALL_REGISTER_APP_ROUTE_REGISTER_CALL}",
            json={
                "phone": "1000",
                "message": "CPU high on openalert",
                "asterisk_chan": "1797778340.1",
                "lang": "it",
                "call_flow": "advanced",
            },
        )
        assert r2_dup.status == 200
        assert store[call_id_1]["asterisk_channels"] == ["1797778310.0", "1797778340.1"]

        # 4. POST /msg on earlier leg 1 still resolves message + checksum + lang
        msg_resp = await reg_client.post(
            f"/{CALL_REGISTER_APP_ROUTE_VOICE_MESSAGE}",
            json={"asterisk_chan": "1797778310.0"},
        )
        assert msg_resp.status == 200
        msg_data = await msg_resp.json()
        assert msg_data["message"] == "CPU high on openalert"
        assert msg_data["msg_chk_sum"] == store[call_id_1]["msg_chk_sum"]
        assert msg_data["lang"] == "it"

        # 5. GET /heard on earlier leg 1 updates heard_at on canonical row
        heard_resp = await reg_client.get(
            f"/{CALL_REGISTER_APP_ROUTE_HEARD}?asterisk_chan=1797778310.0"
        )
        assert heard_resp.status == 200
        assert store[call_id_1]["heard_at"] > datetime.min

        # 6. GET /ack on earlier leg 1 succeeds (HTTP 200, not 400) and closes cycle
        ack_resp = await reg_client.get(
            f"/{CALL_REGISTER_APP_ROUTE_ACKNOWLEDGE}?asterisk_chan=1797778310.0"
        )
        assert ack_resp.status == 200
        assert store[call_id_1]["cycle_done"] is True
        assert store[call_id_1]["acknowledge_at"] > datetime.min
        assert all(lock_id == call_id_1 for lock_id in acquired_locks)

        # 7. Separate multi-leg cycle: GET /escalate on earlier leg resolves & marks canonical row escalated
        e1 = await reg_client.post(
            f"/{CALL_REGISTER_APP_ROUTE_REGISTER_CALL}",
            json={
                "phone": "1000",
                "message": "Disk latency critical",
                "asterisk_chan": "1797779000.0",
                "oncall": True,
                "call_flow": "advanced",
            },
        )
        assert e1.status == 200
        e2 = await reg_client.post(
            f"/{CALL_REGISTER_APP_ROUTE_REGISTER_CALL}",
            json={
                "phone": "1000",
                "message": "Disk latency critical",
                "asterisk_chan": "1797779030.1",
                "oncall": True,
                "call_flow": "advanced",
            },
        )
        assert e2.status == 200
        call_id_2 = next(cid for cid in store if cid != call_id_1)
        assert store[call_id_2]["asterisk_channels"] == ["1797779000.0", "1797779030.1"]

        esc_resp = await reg_client.get(
            f"/{CALL_REGISTER_APP_ROUTE_ESCALATE}?asterisk_chan=1797779000.0&format=text"
        )
        assert esc_resp.status == 200
        assert await esc_resp.text() == "ESCALATED"
        assert store[call_id_2]["cycle_done"] is True
        assert store[call_id_2]["escalated"] is True
        assert store[call_id_2]["escalated_to"] == "1001"

        await asyncio.sleep(0.05)
        assert len(dispatched_calls) == 1
        assert dispatched_calls[0]["phone"] == "1001"


