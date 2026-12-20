"""
Unit and integration tests for asterisk_recaller.

Tests cover:
- recall_post HTTP client requests and error handling
- run_single_recall_cycle primary recall processing and delay pacing
- run_single_recall_cycle backup call handling with round-robin on-call contacts
- run_single_recall_cycle backup call handling when no on-call contacts exist
- Signal handling and loop resilience
- Schemas and domain dataclasses
- Modular AsteriskCallClient behavior under timeouts and errors
- RecallerService dependency injection and cycle execution
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from aiohttp import web, client_exceptions

from src.asterisk_recaller import (
    AsteriskCallClient,
    AsteriskRecallerError,
    BackupCallItem,
    NoOnCallContactsError,
    OnCallContact,
    RecallCycleResult,
    RecallItem,
    RecallerConnectionError,
    RecallerService,
    asterisk_recaller,
)
from src.asterisk_recaller.asterisk_recaller import (
    recall_post,
    run_single_recall_cycle,
    receive_signal,
)


@pytest.mark.asyncio
async def test_recall_post_success(aiohttp_client):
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
        await recall_post(
            phone="0039123456789",
            message="Alert message",
            backup_callee="false",
        )

        assert received_params.get("phone") == "0039123456789"
        assert received_params.get("message") == "Alert message"
        assert received_params.get("backup_callee") == "false"


@pytest.mark.asyncio
async def test_recall_post_connector_error(caplog):
    # Connect to invalid port, should log exception and NOT raise
    with patch(
        "src.asterisk_recaller.asterisk_recaller.ASTERISK_CALL_URL",
        "http://127.0.0.1:59999",
    ):
        await recall_post("0039123456789", "Test alert")
        assert "Unable to connect to the Asterisk Call service" in caplog.text


@pytest.mark.asyncio
async def test_run_single_recall_cycle_empty():
    with patch(
        "src.asterisk_recaller.asterisk_recaller.select_to_recall",
        new_callable=AsyncMock,
        return_value=[],
    ), patch(
        "src.asterisk_recaller.asterisk_recaller.select_backup_calls",
        new_callable=AsyncMock,
        return_value=[],
    ):
        actions = await run_single_recall_cycle()
        assert actions == 0


@pytest.mark.asyncio
async def test_run_single_recall_cycle_primary_recalls():
    items = [\
        {"phone": "0039111", "message": "Alert 1", "seconds_to_forget": 60},
        {"phone": "0039222", "message": "Alert 2", "seconds_to_forget": 60},
    ]

    with patch(
        "src.asterisk_recaller.asterisk_recaller.select_to_recall",
        new_callable=AsyncMock,
        return_value=items,
    ), patch(
        "src.asterisk_recaller.asterisk_recaller.select_backup_calls",
        new_callable=AsyncMock,
        return_value=[],
    ), patch(
        "src.asterisk_recaller.asterisk_recaller.recall_post",
        new_callable=AsyncMock,
    ) as mock_recall, patch(
        "asyncio.sleep",
        new_callable=AsyncMock,
    ):
        actions = await run_single_recall_cycle()
        assert actions == 2
        assert mock_recall.call_count == 2
        mock_recall.assert_any_call("0039111", "Alert 1")
        mock_recall.assert_any_call("0039222", "Alert 2")


@pytest.mark.asyncio
async def test_run_single_recall_cycle_backup_calls():
    backup_items = [
        {
            "id": "call-1",
            "phone": "0039999",
            "message": "Unack alert",
            "call_backup_callee_number_calls": 0,
        },
        {
            "id": "call-2",
            "phone": "0039888",
            "message": "Unack alert 2",
            "call_backup_callee_number_calls": 1,
        },
    ]
    contacts = [
        {"phone_number": "0039-oncall-0"},
        {"phone_number": "0039-oncall-1"},
    ]

    with patch(
        "src.asterisk_recaller.asterisk_recaller.select_to_recall",
        new_callable=AsyncMock,
        return_value=[],
    ), patch(
        "src.asterisk_recaller.asterisk_recaller.select_backup_calls",
        new_callable=AsyncMock,
        return_value=backup_items,
    ), patch(
        "src.asterisk_recaller.asterisk_recaller.get_on_call_contacts",
        new_callable=AsyncMock,
        return_value=contacts,
    ), patch(
        "src.asterisk_recaller.asterisk_recaller.recall_post",
        new_callable=AsyncMock,
    ) as mock_recall, patch(
        "src.asterisk_recaller.asterisk_recaller.increment_backup_call_count",
        new_callable=AsyncMock,
    ) as mock_incr, patch(
        "asyncio.sleep",
        new_callable=AsyncMock,
    ):
        actions = await run_single_recall_cycle()
        assert actions == 2
        assert mock_recall.call_count == 2
        # (0 + 1) % 2 = 1 -> contact 1
        mock_recall.assert_any_call("0039-oncall-1", "Unack alert", backup_callee="true")
        # (1 + 1) % 2 = 0 -> contact 0
        mock_recall.assert_any_call("0039-oncall-0", "Unack alert 2", backup_callee="true")

        assert mock_incr.call_count == 2
        mock_incr.assert_any_call("call-1")
        mock_incr.assert_any_call("call-2")


@pytest.mark.asyncio
async def test_run_single_recall_cycle_backup_calls_no_contacts(caplog):
    backup_items = [
        {
            "id": "call-1",
            "phone": "0039999",
            "message": "Unack alert",
            "call_backup_callee_number_calls": 0,
        }
    ]

    with patch(
        "src.asterisk_recaller.asterisk_recaller.select_to_recall",
        new_callable=AsyncMock,
        return_value=[],
    ), patch(
        "src.asterisk_recaller.asterisk_recaller.select_backup_calls",
        new_callable=AsyncMock,
        return_value=backup_items,
    ), patch(
        "src.asterisk_recaller.asterisk_recaller.get_on_call_contacts",
        new_callable=AsyncMock,
        return_value=[],
    ):
        actions = await run_single_recall_cycle()
        assert actions == 0
        assert "No on-call contacts found for backup calls" in caplog.text


def test_receive_signal():
    with pytest.raises(SystemExit) as exc:
        receive_signal(2, None)
    assert exc.value.code == 0

    with pytest.raises(SystemExit) as exc:
        receive_signal(15, None)
    assert exc.value.code == 0


def test_schemas_dataclasses():
    item = RecallItem.from_dict({
        "phone": "+12345",
        "message": "Hello",
        "seconds_to_forget": 120,
    })
    assert item.phone == "+12345"
    assert item.message == "Hello"
    assert item.seconds_to_forget == 120

    backup = BackupCallItem.from_dict({
        "id": "abc-123",
        "phone": "+98765",
        "message": "Escalation",
        "call_backup_callee_number_calls": 2,
    })
    assert backup.call_id == "abc-123"
    assert backup.backup_count == 2

    contact = OnCallContact.from_dict({"phone_number": "+112233"})
    assert contact.phone_number == "+112233"

    result = RecallCycleResult(primary_actions=3, backup_actions=2)
    assert result.total_actions == 5


@pytest.mark.asyncio
async def test_client_place_call_error_handling(caplog):
    client = AsteriskCallClient(base_url="http://invalid.domain.local.9999", timeout_total=0.5)
    success = await client.place_call("+12345", "Test")
    assert success is False
    assert "Unable to connect to the Asterisk Call service" in caplog.text


@pytest.mark.asyncio
async def test_recaller_service_custom_injection():
    mock_dial = AsyncMock()
    mock_select_recall = AsyncMock(return_value=[{"phone": "123", "message": "msg", "seconds_to_forget": 10}])
    mock_select_backup = AsyncMock(return_value=[{"id": 1, "phone": "456", "message": "msg2", "call_backup_callee_number_calls": 0}])
    mock_contacts = AsyncMock(return_value=[{"phone_number": "789"}])
    mock_incr = AsyncMock()

    service = RecallerService(
        call_client_fn=mock_dial,
        select_to_recall_fn=mock_select_recall,
        select_backup_calls_fn=mock_select_backup,
        get_on_call_contacts_fn=mock_contacts,
        increment_backup_call_count_fn=mock_incr,
        sleep_and_retry=0.0,
    )

    with patch("asyncio.sleep", new_callable=AsyncMock):
        actions = await service.run_single_cycle()
        assert actions == 2
        assert mock_dial.call_count == 2
        assert mock_incr.call_count == 1


@pytest.mark.asyncio
async def test_recall_post_forwards_dialplan_lang(aiohttp_client):
    app = web.Application()
    received: list[dict[str, str]] = []

    async def mock_place_call(request):
        received.append(dict(request.rel_url.query))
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
        await recall_post(
            phone="0039123456789",
            message="Retry alert",
            lang="spa",
            dialplan_lang="fr",
            call_flow="advanced",
        )
        await recall_post(
            phone="0039123456789",
            message="Auto retry alert",
            lang="spa",
        )

    assert received[0]["lang"] == "spa"
    assert received[0]["dialplan_lang"] == "fr"
    assert received[0]["call_flow"] == "advanced"
    assert received[1]["lang"] == "spa"
    assert "dialplan_lang" not in received[1]


@pytest.mark.asyncio
async def test_recaller_preserves_dialplan_lang_on_primary_and_backup_calls():
    mock_dial = AsyncMock()
    mock_select_recall = AsyncMock(
        return_value=[
            {
                "phone": "1001",
                "message": "Primary explicit",
                "seconds_to_forget": 60,
                "lang": "spa",
                "dialplan_lang": "fr",
                "call_flow": "advanced",
            },
            {
                "phone": "1002",
                "message": "Primary auto",
                "seconds_to_forget": 60,
                "lang": "spa",
                "dialplan_lang": "",
                "call_flow": "basic",
            },
        ]
    )
    mock_select_backup = AsyncMock(
        return_value=[
            {
                "id": "call-b1",
                "phone": "1001",
                "message": "Backup explicit",
                "call_backup_callee_number_calls": 0,
                "lang": "ita",
                "dialplan_lang": "de",
                "call_flow": "advanced",
            },
            {
                "id": "call-b2",
                "phone": "1002",
                "message": "Backup auto",
                "call_backup_callee_number_calls": 0,
                "lang": "ita",
                "dialplan_lang": "",
                "call_flow": "basic",
            },
        ]
    )
    mock_contacts = AsyncMock(return_value=[{"phone_number": "2001"}])
    mock_incr = AsyncMock()

    service = RecallerService(
        call_client_fn=mock_dial,
        select_to_recall_fn=mock_select_recall,
        select_backup_calls_fn=mock_select_backup,
        get_on_call_contacts_fn=mock_contacts,
        increment_backup_call_count_fn=mock_incr,
        sleep_and_retry=0.0,
    )

    with patch("asyncio.sleep", new_callable=AsyncMock):
        actions = await service.run_single_cycle()

    assert actions == 4
    mock_dial.assert_any_call(
        "1001", "Primary explicit", lang="spa", dialplan_lang="fr", call_flow="advanced"
    )
    mock_dial.assert_any_call("1002", "Primary auto", lang="spa")
    mock_dial.assert_any_call(
        "2001",
        "Backup explicit",
        backup_callee="true",
        lang="ita",
        dialplan_lang="de",
        call_flow="advanced",
    )
    mock_dial.assert_any_call(
        "2001", "Backup auto", backup_callee="true", lang="ita"
    )


def test_parse_asterisk_channels_and_tracked_channels_order():
    from src.asterisk_recaller import parse_asterisk_channels

    # Piccolo JSONB select/raw returns JSON strings; trailing zeros in channel IDs must be preserved
    assert parse_asterisk_channels('["1797778310.0", "1797778310.10"]') == (
        "1797778310.0",
        "1797778310.10",
    )
    assert parse_asterisk_channels("[]") == ()
    assert parse_asterisk_channels(None) == ()
    assert parse_asterisk_channels("") == ()
    assert parse_asterisk_channels("null") == ()
    assert parse_asterisk_channels('["unterminated') == ()
    assert parse_asterisk_channels("{}") == ()
    assert parse_asterisk_channels('"1797778310.20"') == ("1797778310.20",)
    assert parse_asterisk_channels("1797778310.20") == ("1797778310.20",)
    assert parse_asterisk_channels(b'["1797778310.30"]') == ("1797778310.30",)
    assert parse_asterisk_channels(["1797778310.0", None, "", "1797778310.0", "1797778310.1"]) == (
        "1797778310.0",
        "1797778310.1",
    )

    recall_item = RecallItem.from_dict(
        {
            "id": "call-uuid-1",
            "phone": "1001",
            "message": "Alert",
            "seconds_to_forget": 300,
            "asterisk_chan": "1797778310.2",
            "asterisk_channels": '["1797778310.0", "1797778310.1", "1797778310.2"]',
        }
    )
    assert recall_item.call_id == "call-uuid-1"
    assert recall_item.asterisk_chan == "1797778310.2"
    assert recall_item.asterisk_channels == ("1797778310.0", "1797778310.1", "1797778310.2")
    assert recall_item.tracked_channels == ("1797778310.2", "1797778310.1", "1797778310.0")

    backup_item = BackupCallItem.from_dict(
        {
            "id": "call-uuid-2",
            "phone": "1002",
            "message": "Backup alert",
            "call_backup_callee_number_calls": 1,
            "asterisk_chan": "1797778310.5",
            "asterisk_channels": '["1797778310.4", "1797778310.5"]',
        }
    )
    assert backup_item.tracked_channels == ("1797778310.5", "1797778310.4")


@pytest.mark.asyncio
async def test_client_active_channels_distinguishes_outage_from_inactive(
    aiohttp_client, caplog
):
    mode = {"behavior": "active"}

    app = web.Application()

    async def mock_active_channels(request):
        chan_id = request.query.get("channel_id")
        if mode["behavior"] == "503":
            return web.json_response({"status": 503, "error": "ARI down"}, status=503)
        if mode["behavior"] == "malformed":
            return web.json_response({"status": 200}, status=200)
        if mode["behavior"] == "empty":
            if chan_id:
                return web.json_response(
                    {"status": 200, "active": False, "channel_id": chan_id, "channel_ids": [], "channel": None}
                )
            return web.json_response(
                {"status": 200, "active": False, "channel_ids": [], "channels": []}
            )
        if chan_id:
            is_live = chan_id == "1797778310.0"
            return web.json_response(
                {
                    "status": 200,
                    "active": is_live,
                    "channel_id": chan_id,
                    "channel_ids": [chan_id] if is_live else [],
                    "channel": {"id": chan_id, "state": "Up"} if is_live else None,
                }
            )
        return web.json_response(
            {
                "status": 200,
                "active": True,
                "channel_ids": ["1797778310.0", "1797778310.10"],
                "channels": [],
            }
        )

    app.router.add_route("GET", "/active_channels", mock_active_channels)
    srv = await aiohttp_client(app)
    client = AsteriskCallClient(base_url=str(srv.make_url("")).rstrip("/"), timeout_total=2.0)

    # Active bulk & single lookups
    assert await client.get_active_channels() == {"1797778310.0", "1797778310.10"}
    assert await client.is_channel_active("1797778310.0") is True
    assert await client.is_channel_active("1797778310.99") is False

    # Confirmed empty state returns empty set / False (NOT None)
    mode["behavior"] = "empty"
    assert await client.get_active_channels() == set()
    assert await client.is_channel_active("1797778310.0") is False

    # HTTP 503 outage returns None (NEVER empty set or False!)
    mode["behavior"] = "503"
    with caplog.at_level("WARNING"):
        assert await client.get_active_channels() is None
        assert await client.is_channel_active("1797778310.0") is None
    assert "HTTP 503" in caplog.text

    # Malformed 200 payload missing required fields returns None (NEVER False!)
    mode["behavior"] = "malformed"
    assert await client.get_active_channels() is None
    assert await client.is_channel_active("1797778310.0") is None

    # Connection error returns None (NEVER empty set or False!)
    offline_client = AsteriskCallClient(base_url="http://127.0.0.1:59997", timeout_total=1.0)
    assert await offline_client.get_active_channels() is None
    assert await offline_client.is_channel_active("1797778310.0") is None


@pytest.mark.asyncio
async def test_recaller_skips_active_primary_and_backup_calls_via_bulk_and_targeted_probes():
    mock_dial = AsyncMock()
    mock_incr = AsyncMock()

    primary_rows = [
        {
            "id": "p-bulk-active",
            "phone": "1001",
            "message": "Alert 1",
            "seconds_to_forget": 300,
            "asterisk_chan": "chan-1b",
            # Earlier leg chan-1a is still active in bulk snapshot!
            "asterisk_channels": '["chan-1a", "chan-1b"]',
        },
        {
            "id": "p-targeted-active",
            "phone": "1002",
            "message": "Alert 2",
            "seconds_to_forget": 300,
            "asterisk_chan": "chan-2a",
            "asterisk_channels": '["chan-2a"]',
        },
        {
            "id": "p-inactive",
            "phone": "1003",
            "message": "Alert 3",
            "seconds_to_forget": 300,
            "asterisk_chan": "chan-3a",
            "asterisk_channels": '["chan-3a"]',
        },
    ]

    backup_rows = [
        {
            "id": "b-bulk-active",
            "phone": "1001",
            "message": "Backup 1",
            "call_backup_callee_number_calls": 0,
            "asterisk_chan": "bchan-1b",
            "asterisk_channels": '["bchan-1a", "bchan-1b"]',
        },
        {
            "id": "b-targeted-active",
            "phone": "1002",
            "message": "Backup 2",
            "call_backup_callee_number_calls": 0,
            "asterisk_chan": "bchan-2a",
            "asterisk_channels": '["bchan-2a"]',
        },
        {
            "id": "b-inactive",
            "phone": "1003",
            "message": "Backup 3",
            "call_backup_callee_number_calls": 0,
            "asterisk_chan": "bchan-3a",
            "asterisk_channels": '["bchan-3a"]',
        },
    ]

    mock_bulk = AsyncMock(return_value={"chan-1a", "bchan-1a"})
    targeted_probes: list[str] = []

    async def fake_targeted(channel_id: str) -> bool:
        targeted_probes.append(channel_id)
        return channel_id in {"chan-2a", "bchan-2a"}

    service = RecallerService(
        call_client_fn=mock_dial,
        select_to_recall_fn=AsyncMock(return_value=primary_rows),
        select_backup_calls_fn=AsyncMock(return_value=backup_rows),
        get_on_call_contacts_fn=AsyncMock(return_value=[{"phone_number": "2001"}]),
        increment_backup_call_count_fn=mock_incr,
        get_active_channels_fn=mock_bulk,
        is_channel_active_fn=fake_targeted,
        sleep_and_retry=0.0,
    )

    with patch("asyncio.sleep", new_callable=AsyncMock):
        actions = await service.run_single_cycle()

    assert actions == 2
    assert mock_dial.call_count == 2
    mock_dial.assert_any_call("1003", "Alert 3")
    mock_dial.assert_any_call("2001", "Backup 3", backup_callee="true")
    # Only the inactive backup call increments backup counter
    mock_incr.assert_awaited_once_with("b-inactive")
    # Bulk-matched channels skipped without targeted probe; non-bulk channels probed right before dial
    assert targeted_probes == ["chan-2a", "chan-3a", "bchan-2a", "bchan-3a"]


@pytest.mark.asyncio
async def test_recaller_e2e_with_real_asterisk_caller_skips_while_active_then_dials_after_hangup(
    aiohttp_client, monkeypatch
):
    from src.asterisk_caller.asterisk_caller import ari_circuit_breaker, init_app

    ari_circuit_breaker.close()
    ari_channels_live: dict[str, dict] = {
        "1797778310.10": {
            "id": "1797778310.10",
            "state": "Up",
            "name": "PJSIP/py-phone-caller-00000001",
            "dialplan": {"context": "py-phone-caller", "exten": "3216", "priority": 14},
        }
    }

    mock_ari_app = web.Application()

    async def ari_list(request):
        return web.json_response(list(ari_channels_live.values()), status=200)

    async def ari_single(request):
        cid = request.match_info["chan_id"]
        if cid in ari_channels_live:
            return web.json_response(ari_channels_live[cid], status=200)
        return web.json_response({"message": "Channel not found"}, status=404)

    mock_ari_app.router.add_route("GET", "/ari/channels", ari_list)
    mock_ari_app.router.add_route("GET", "/ari/channels/{chan_id:.+}", ari_single)
    mock_ari_srv = await aiohttp_client(mock_ari_app)

    monkeypatch.setattr(
        "src.asterisk_caller.asterisk_caller.ASTERISK_URL",
        str(mock_ari_srv.make_url("")).rstrip("/"),
    )
    monkeypatch.setattr(
        "src.asterisk_caller.asterisk_caller.ASTERISK_ARI_CHANNELS",
        "ari/channels",
    )

    caller_app = await init_app()
    caller_srv = await aiohttp_client(caller_app)
    caller_base_url = str(caller_srv.make_url("")).rstrip("/")

    primary_rows = [
        {
            "id": "call-e2e-1",
            "phone": "0039111222",
            "message": "Database lag",
            "seconds_to_forget": 300,
            "asterisk_chan": "1797778310.10",
            "asterisk_channels": '["1797778310.10"]',
        }
    ]
    mock_recall_post = AsyncMock()

    try:
        with (
            patch("src.asterisk_recaller.asterisk_recaller.ASTERISK_CALL_URL", caller_base_url),
            patch(
                "src.asterisk_recaller.asterisk_recaller.select_to_recall",
                new_callable=AsyncMock,
                return_value=primary_rows,
            ),
            patch(
                "src.asterisk_recaller.asterisk_recaller.select_backup_calls",
                new_callable=AsyncMock,
                return_value=[],
            ),
            patch(
                "src.asterisk_recaller.asterisk_recaller.recall_post",
                mock_recall_post,
            ),
            patch("asyncio.sleep", new_callable=AsyncMock),
        ):
            # Cycle 1: channel is still Up in Asterisk ARI -> skip retry
            actions_active = await run_single_recall_cycle()
            assert actions_active == 0
            mock_recall_post.assert_not_awaited()

            # Channel hangs up in Asterisk ARI -> ARI now returns [] and 404
            ari_channels_live.clear()

            # Cycle 2: channel gone from ARI -> retry dispatches normally
            actions_after_hangup = await run_single_recall_cycle()
            assert actions_after_hangup == 1
            mock_recall_post.assert_awaited_once_with("0039111222", "Database lag")
    finally:
        ari_circuit_breaker.close()


@pytest.mark.asyncio
async def test_recaller_fails_open_with_warning_on_asterisk_caller_503_and_exceptions(
    aiohttp_client, caplog
):
    app = web.Application()

    async def always_503(request):
        return web.json_response({"status": 503, "error": "Asterisk ARI unreachable"}, status=503)

    app.router.add_route("GET", "/active_channels", always_503)
    srv = await aiohttp_client(app)
    caller_base_url = str(srv.make_url("")).rstrip("/")

    primary_rows = [
        {
            "id": "call-outage-1",
            "phone": "0039111",
            "message": "Alert during ARI outage",
            "seconds_to_forget": 300,
            "asterisk_chan": "1797778310.50",
            "asterisk_channels": '["1797778310.50"]',
        }
    ]
    backup_rows = [
        {
            "id": "call-outage-2",
            "phone": "0039222",
            "message": "Backup during ARI outage",
            "call_backup_callee_number_calls": 0,
            "asterisk_chan": "1797778310.51",
            "asterisk_channels": '["1797778310.51"]',
        }
    ]
    mock_recall_post = AsyncMock()
    mock_incr = AsyncMock()

    with (
        caplog.at_level("WARNING"),
        patch("src.asterisk_recaller.asterisk_recaller.ASTERISK_CALL_URL", caller_base_url),
        patch(
            "src.asterisk_recaller.asterisk_recaller.select_to_recall",
            new_callable=AsyncMock,
            return_value=primary_rows,
        ),
        patch(
            "src.asterisk_recaller.asterisk_recaller.select_backup_calls",
            new_callable=AsyncMock,
            return_value=backup_rows,
        ),
        patch(
            "src.asterisk_recaller.asterisk_recaller.get_on_call_contacts",
            new_callable=AsyncMock,
            return_value=[{"phone_number": "0039-oncall"}],
        ),
        patch("src.asterisk_recaller.asterisk_recaller.recall_post", mock_recall_post),
        patch("src.asterisk_recaller.asterisk_recaller.increment_backup_call_count", mock_incr),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        actions = await run_single_recall_cycle()

    assert actions == 2
    assert mock_recall_post.await_count == 2
    mock_incr.assert_awaited_once_with("call-outage-2")
    assert "HTTP 503" in caplog.text
    assert "failing open" in caplog.text

    # Also verify fail-open when injected hooks raise unexpected exceptions
    caplog.clear()
    mock_dial_exc = AsyncMock()
    service = RecallerService(
        call_client_fn=mock_dial_exc,
        select_to_recall_fn=AsyncMock(return_value=primary_rows),
        select_backup_calls_fn=AsyncMock(return_value=[]),
        get_on_call_contacts_fn=AsyncMock(return_value=[]),
        increment_backup_call_count_fn=AsyncMock(),
        get_active_channels_fn=AsyncMock(side_effect=RuntimeError("boom bulk")),
        is_channel_active_fn=AsyncMock(side_effect=RuntimeError("boom probe")),
        sleep_and_retry=0.0,
    )
    with caplog.at_level("WARNING"), patch("asyncio.sleep", new_callable=AsyncMock):
        exc_actions = await service.run_single_cycle()

    assert exc_actions == 1
    mock_dial_exc.assert_awaited_once_with("0039111", "Alert during ARI outage")
    assert "boom bulk" in caplog.text
    assert "boom probe" in caplog.text


@pytest.mark.asyncio
async def test_recaller_targeted_fallback_on_bulk_unavailable_multileg_and_no_hook_compat():
    # 1. Bulk snapshot returns None (transient blip), targeted probe checks latest then earlier leg and catches active earlier leg
    mock_dial = AsyncMock()
    probed: list[str] = []

    async def probe_earlier_leg_active(channel_id: str) -> bool:
        probed.append(channel_id)
        return channel_id == "1797778310.0"

    multileg_rows = [
        {
            "id": "call-multileg-1",
            "phone": "1001",
            "message": "Multi-leg alert",
            "seconds_to_forget": 300,
            "asterisk_chan": "1797778310.1",
            "asterisk_channels": '["1797778310.0", "1797778310.1"]',
        }
    ]
    service_fallback = RecallerService(
        call_client_fn=mock_dial,
        select_to_recall_fn=AsyncMock(return_value=multileg_rows),
        select_backup_calls_fn=AsyncMock(return_value=[]),
        get_on_call_contacts_fn=AsyncMock(return_value=[]),
        increment_backup_call_count_fn=AsyncMock(),
        get_active_channels_fn=AsyncMock(return_value=None),
        is_channel_active_fn=probe_earlier_leg_active,
        sleep_and_retry=0.0,
    )
    with patch("asyncio.sleep", new_callable=AsyncMock):
        actions = await service_fallback.run_single_cycle()

    assert actions == 0
    mock_dial.assert_not_awaited()
    # Latest channel probed first, then earlier leg
    assert probed == ["1797778310.1", "1797778310.0"]

    # 2. Existing RecallerService callers without active-channel hooks work seamlessly even with channel fields present
    mock_dial_no_hooks = AsyncMock()
    service_no_hooks = RecallerService(
        call_client_fn=mock_dial_no_hooks,
        select_to_recall_fn=AsyncMock(return_value=multileg_rows),
        select_backup_calls_fn=AsyncMock(return_value=[]),
        get_on_call_contacts_fn=AsyncMock(return_value=[]),
        increment_backup_call_count_fn=AsyncMock(),
        sleep_and_retry=0.0,
    )
    with patch("asyncio.sleep", new_callable=AsyncMock):
        actions_no_hooks = await service_no_hooks.run_single_cycle()

    assert actions_no_hooks == 1
    mock_dial_no_hooks.assert_awaited_once_with("1001", "Multi-leg alert")
