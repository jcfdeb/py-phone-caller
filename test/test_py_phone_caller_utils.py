import asyncio
import pytest
from unittest.mock import patch, MagicMock, AsyncMock

from py_phone_caller_utils.checksums import (
    gen_call_chk_sum,
    gen_msg_chk_sum,
    gen_unique_chk_sum,
)
from py_phone_caller_utils.login.user import User
from py_phone_caller_utils.event_bus import (
    TELEPHONY_STREAM_CHANNEL,
    publish_event,
    subscribe_events,
)
from py_phone_caller_utils.redis_lock import call_mutex, get_redis_client
from py_phone_caller_utils.env_validator import (
    validate_environment_consistency,
    run_startup_health_banner,
)
from py_phone_caller_utils.models import (
    AlertSeverity,
    CallAlertRequest,
    CallDispatchSpec,
    ChannelState,
    ContactCreatePayload,
    ContactModel,
    ContactUpdatePayload,
    DtmfAckPayload,
    PrometheusAlertItem,
    PrometheusWebhookPayload,
    SmsCarrier,
    SmsPayload,
    SmsRecordModel,
    SmsStatus,
)


@pytest.mark.asyncio
async def test_checksums_generation():
    call_chk = await gen_call_chk_sum("0039123456789", "Server alert")
    assert isinstance(call_chk, str)
    assert len(call_chk) == 8  # 4 bytes hex = 8 chars

    msg_chk = await gen_msg_chk_sum("Server alert")
    assert isinstance(msg_chk, str)
    assert len(msg_chk) == 8

    unique_chk = await gen_unique_chk_sum("0039123456789", "Server alert", "2026-10-06 10:00:00")
    assert isinstance(unique_chk, str)
    assert len(unique_chk) == 8

    # Determinism
    call_chk_2 = await gen_call_chk_sum("0039123456789", "Server alert")
    assert call_chk == call_chk_2


def test_user_session_model():
    with patch("py_phone_caller_utils.login.user.select_user_id", return_value="user-uuid-1234"):
        u = User("admin")
        assert u.username == "admin"
        assert u.is_authenticated is True
        assert u.is_active is True
        assert u.is_anonymous is False
        assert u.get_id() == "user-uuid-1234"


@pytest.mark.asyncio
async def test_event_bus_publish_fail_safe():
    with patch("py_phone_caller_utils.event_bus.get_redis_client") as mock_get_client:
        mock_r = MagicMock()
        mock_r.publish = AsyncMock(side_effect=Exception("Redis down"))
        mock_get_client.return_value = mock_r

        # Should not raise exception
        await publish_event("test_event", {"message": "hello"})
        mock_r.publish.assert_awaited_once()


@pytest.mark.asyncio
async def test_event_bus_publish_success():
    with patch("py_phone_caller_utils.event_bus.get_redis_client") as mock_get_client:
        mock_r = MagicMock()
        mock_r.publish = AsyncMock(return_value=1)
        mock_get_client.return_value = mock_r

        await publish_event("telephony_update", {"call_id": 42})
        mock_r.publish.assert_awaited_once()
        args, _ = mock_r.publish.call_args
        assert args[0] == TELEPHONY_STREAM_CHANNEL
        assert "telephony_update" in args[1]


@pytest.mark.asyncio
async def test_redis_call_mutex_fail_open():
    with patch("py_phone_caller_utils.redis_lock.get_redis_client") as mock_get_client:
        mock_r = MagicMock()
        mock_lock = MagicMock()
        mock_lock.acquire = AsyncMock(side_effect=ConnectionError("Unreachable"))
        mock_r.lock.return_value = mock_lock
        mock_get_client.return_value = mock_r

        # Lock fails gracefully in fail-open mode without blocking
        async with call_mutex("call-1234") as acquired:
            assert acquired is False


@pytest.mark.asyncio
async def test_redis_call_mutex_success():
    with patch("py_phone_caller_utils.redis_lock.get_redis_client") as mock_get_client:
        mock_r = MagicMock()
        mock_lock = MagicMock()
        mock_lock.acquire = AsyncMock(return_value=True)
        mock_lock.release = AsyncMock(return_value=None)
        mock_r.lock.return_value = mock_lock
        mock_get_client.return_value = mock_r

        async with call_mutex("call-5678") as acquired:
            assert acquired is True
        mock_lock.release.assert_awaited_once()


def test_env_validator_consistency():
    diag = validate_environment_consistency()
    assert isinstance(diag, dict)
    assert "status" in diag
    assert "config_summary" in diag
    run_startup_health_banner("test_service")


def test_models_domain_validations():
    # Alert model
    alert_item = PrometheusAlertItem(
        status="firing",
        labels={"severity": "critical", "alertname": "HighDiskUsage"},
        annotations={"summary": "Disk 95% full"},
    )
    assert alert_item.severity == AlertSeverity.CRITICAL
    assert alert_item.alert_name == "HighDiskUsage"
    assert alert_item.summary == "Disk 95% full"

    # Contact model phone normalization
    contact = ContactModel(
        name="Sysadmin Oncall",
        phone="+39 (012) 345-6789",
        group="devops",
    )
    assert contact.phone == "+390123456789"

    with pytest.raises(ValueError):
        ContactModel(name="Bad Phone", phone="invalid-num")

    # SMS Payload validation
    sms_payload = SmsPayload(phone="0039 334 1122334", message="Critical Alert")
    assert sms_payload.phone == "00393341122334"

    # Telephony dispatch spec
    spec = CallDispatchSpec(
        endpoint="PJSIP/trunk/0039123",
        phone="0039123",
        audio_file="/tmp/test.wav",
    )
    assert spec.timeout_seconds == 60
    assert spec.context == "from-internal"


@pytest.mark.asyncio
async def test_db_caller_register_parameterizes_sql_and_handles_results():
    from piccolo.query.methods.raw import Raw
    from py_phone_caller_utils.py_phone_caller_db.db_caller_register import (
        Calls,
        get_current_call_id,
        get_dialed_times,
    )

    sqli_payload = "deadbeef' OR '1'='1"
    captured_queries = []

    original_raw = Calls.raw

    def spy_raw(sql, *args):
        raw_obj = original_raw(sql, *args)
        captured_queries.append(raw_obj.querystring.compile_string())
        return raw_obj

    with (
        patch.object(Calls, "raw", side_effect=spy_raw),
        patch.object(Raw, "run", new_callable=AsyncMock) as mock_run,
    ):
        mock_run.return_value = [{"id": "call-uuid-999"}]
        call_id = await get_current_call_id("60", sqli_payload)
        assert call_id == "call-uuid-999"

        compiled_sql, bound_args = captured_queries[-1]
        assert sqli_payload not in compiled_sql
        assert "$1" in compiled_sql and "$2" in compiled_sql
        assert bound_args == [60, sqli_payload]

        # Empty result returns None
        mock_run.return_value = []
        assert await get_current_call_id(60, "abcd1234") is None

        # Dialed times happy path + parameterization check
        mock_run.return_value = [{"dialed_times": 3}]
        dialed = await get_dialed_times(120, sqli_payload)
        assert dialed == 3
        compiled_sql_2, bound_args_2 = captured_queries[-1]
        assert sqli_payload not in compiled_sql_2
        assert "$1" in compiled_sql_2 and "$2" in compiled_sql_2
        assert bound_args_2 == [120, sqli_payload]

        # Empty result returns None
        mock_run.return_value = []
        assert await get_dialed_times(120, "abcd1234") is None

        # Event loop RuntimeError propagates
        mock_run.side_effect = RuntimeError("RUNTIME_LOOP_IN_ERROR: closed")
        with pytest.raises(RuntimeError):
            await get_current_call_id(60, "abcd1234")
        with pytest.raises(RuntimeError):
            await get_dialed_times(60, "abcd1234")

        # Generic DB exception fails closed to None
        mock_run.side_effect = ValueError("transient db error")
        assert await get_current_call_id(60, "abcd1234") is None
        assert await get_dialed_times(60, "abcd1234") is None


@pytest.mark.asyncio
async def test_db_asterisk_recaller_select_backup_calls_parameterized():
    from piccolo.query.methods.raw import Raw
    from py_phone_caller_utils.py_phone_caller_db.db_asterisk_recaller import (
        Calls,
        select_backup_calls,
    )

    captured_queries = []
    original_raw = Calls.raw

    def spy_raw(sql, *args):
        raw_obj = original_raw(sql, *args)
        captured_queries.append(raw_obj.querystring.compile_string())
        return raw_obj

    sample_rows = [
        {
            "id": "uuid-1",
            "phone": "+393341234567",
            "message": "Node down",
            "call_backup_callee_number_calls": 1,
            "seconds_to_forget": 300,
            "asterisk_chan": "1797778310.1",
            "asterisk_channels": '["1797778310.0", "1797778310.1"]',
        }
    ]
    with (
        patch.object(Calls, "raw", side_effect=spy_raw),
        patch.object(Raw, "run", new_callable=AsyncMock, return_value=sample_rows),
    ):
        rows = await select_backup_calls("3")
        assert rows == sample_rows
        compiled_sql, bound_args = captured_queries[-1]
        assert "$1" in compiled_sql
        assert "asterisk_chan" in compiled_sql
        assert "asterisk_channels" in compiled_sql
        assert bound_args == [3]


@pytest.mark.asyncio
async def test_db_asterisk_recaller_select_to_recall_latest_attempt_timing_and_channels():
    from datetime import UTC, datetime, timedelta
    from piccolo.query.methods.raw import Raw
    from py_phone_caller_utils.py_phone_caller_db.db_asterisk_recaller import (
        Calls,
        select_to_recall,
    )

    captured_queries = []
    original_raw = Calls.raw

    def spy_raw(sql, *args):
        raw_obj = original_raw(sql, *args)
        captured_queries.append(raw_obj.querystring.compile_string())
        return raw_obj

    now = datetime.now(UTC).replace(tzinfo=None)
    lesser = now - timedelta(seconds=300)
    greater = now - timedelta(seconds=60)
    sample_rows = [
        {
            "id": "uuid-recall-1",
            "phone": "+393341234567",
            "message": "High CPU",
            "seconds_to_forget": 300,
            "lang": "es",
            "dialplan_lang": "es",
            "call_flow": "advanced",
            "asterisk_chan": "1797778310.1",
            "asterisk_channels": '["1797778310.0", "1797778310.1"]',
        }
    ]

    with (
        patch.object(Calls, "raw", side_effect=spy_raw),
        patch.object(Raw, "run", new_callable=AsyncMock, return_value=sample_rows),
    ):
        rows = await select_to_recall("3", lesser, greater)
        assert rows == sample_rows
        compiled_sql, bound_args = captured_queries[-1]
        assert "SELECT id, phone, message, seconds_to_forget, lang, dialplan_lang, call_flow" in compiled_sql
        assert "asterisk_chan, asterisk_channels" in compiled_sql
        assert "dialed_times < $1" in compiled_sql
        assert "first_dial >= $2" in compiled_sql
        assert "GREATEST(first_dial, COALESCE(last_dial, first_dial)) <= $3" in compiled_sql
        assert "cycle_done = FALSE" in compiled_sql
        assert bound_args == [3, lesser, greater]


def test_calls_table_defines_asterisk_channels_jsonb_column():
    from piccolo.columns import JSONB
    from py_phone_caller_utils.py_phone_caller_db.py_phone_caller_piccolo_app.tables import (
        Calls,
    )

    assert hasattr(Calls, "asterisk_channels")
    col = Calls.asterisk_channels
    assert isinstance(col, JSONB)
    assert col._meta.db_column_name == "asterisk_channels"
    assert col.default == "[]"


@pytest.mark.asyncio
async def test_db_caller_register_insert_initializes_asterisk_channels():
    from datetime import UTC, datetime
    from py_phone_caller_utils.py_phone_caller_db.db_caller_register import (
        Calls,
        insert_into_db,
    )

    inserted_rows = []

    async def fake_insert(*rows):
        inserted_rows.extend(rows)
        return []

    now = datetime.now(UTC).replace(tzinfo=None)
    with patch.object(Calls, "insert", side_effect=fake_insert):
        await insert_into_db(
            phone="+393341234567",
            message="Disk full",
            asterisk_chan="1797778310.0",
            msg_chk_sum="mchk1",
            call_chk_sum="cchk1",
            unique_chk_sum="uchk1",
            first_dial=now,
            seconds_to_forget=300,
            times_to_dial=3,
        )
        await insert_into_db(
            phone="+393341234567",
            message="Empty chan test",
            asterisk_chan="   ",
            msg_chk_sum="mchk2",
            call_chk_sum="cchk2",
            unique_chk_sum="uchk2",
            first_dial=now,
            seconds_to_forget=300,
            times_to_dial=3,
        )

    assert len(inserted_rows) == 2
    assert inserted_rows[0].asterisk_chan == "1797778310.0"
    assert inserted_rows[0].asterisk_channels == ["1797778310.0"]
    assert inserted_rows[1].asterisk_channels == []


@pytest.mark.asyncio
async def test_db_caller_register_update_atomically_appends_channel_and_locks_on_call_id():
    from contextlib import asynccontextmanager
    from piccolo.query.methods.raw import Raw
    from py_phone_caller_utils.py_phone_caller_db import db_caller_register
    from py_phone_caller_utils.py_phone_caller_db.db_caller_register import (
        Calls,
        update_the_call_db_record,
    )

    captured_queries = []
    acquired_locks = []
    original_raw = Calls.raw

    def spy_raw(sql, *args):
        raw_obj = original_raw(sql, *args)
        captured_queries.append(raw_obj.querystring.compile_string())
        return raw_obj

    @asynccontextmanager
    async def spy_mutex(resource_id, **_kwargs):
        acquired_locks.append(resource_id)
        yield True

    sqli_chan = "1797778310.1' OR '1'='1"
    select_chain = MagicMock()
    select_chain.where = AsyncMock(return_value=[{"times_to_dial": 3}])

    with (
        patch.object(db_caller_register, "call_mutex", side_effect=spy_mutex),
        patch.object(Calls, "select", return_value=select_chain),
        patch.object(Calls, "raw", side_effect=spy_raw),
        patch.object(Raw, "run", new_callable=AsyncMock, return_value=[]),
    ):
        await update_the_call_db_record(
            call_chk_sum="cchk-1",
            current_call_id="call-uuid-42",
            current_dialed_times=1,
            asterisk_chan=sqli_chan,
            phone="+393341234567",
            message="Node down",
            lang="es",
            call_flow="advanced",
            dialplan_lang="es",
        )

    assert acquired_locks == ["call-uuid-42"]
    assert len(captured_queries) == 1
    compiled_sql, bound_args = captured_queries[0]
    assert sqli_chan not in compiled_sql
    assert "UPDATE calls" in compiled_sql
    assert "asterisk_channels" in compiled_sql
    assert "jsonb_build_array(" in compiled_sql
    assert "@>" in compiled_sql
    assert bound_args[1] == 2
    assert bound_args[2] == sqli_chan
    assert bound_args[3] == sqli_chan
    assert bound_args[7] == "es"
    assert bound_args[8] == "es"
    assert bound_args[9] == "advanced"
    assert bound_args[10] == "cchk-1"
    assert bound_args[11] == "call-uuid-42"


@pytest.mark.asyncio
async def test_db_caller_register_find_call_by_channel_fast_path_and_parameterized_jsonb_fallback():
    from piccolo.query.methods.raw import Raw
    from py_phone_caller_utils.py_phone_caller_db.db_caller_register import (
        Calls,
        _find_call_by_channel,
    )

    assert await _find_call_by_channel("") is None
    assert await _find_call_by_channel("   ") is None

    # Fast path hit on Calls.asterisk_chan avoids Calls.raw fallback
    select_chain = MagicMock()
    select_chain.where = AsyncMock(
        return_value=[{"id": "uuid-fast", "asterisk_chan": "chan-latest"}]
    )
    with (
        patch.object(Calls, "select", return_value=select_chain),
        patch.object(Calls, "raw") as mock_raw,
    ):
        found = await _find_call_by_channel("chan-latest")
        assert found is not None
        assert found["id"] == "uuid-fast"
        mock_raw.assert_not_called()

    # Fallback hit via parameterized JSONB containment on earlier leg
    captured_queries = []
    original_raw = Calls.raw

    def spy_raw(sql, *args):
        raw_obj = original_raw(sql, *args)
        captured_queries.append(raw_obj.querystring.compile_string())
        return raw_obj

    sqli_chan = "1797778310.0' OR '1'='1"
    empty_select = MagicMock()
    empty_select.where = AsyncMock(return_value=[])
    fallback_row = {
        "id": "uuid-multi",
        "asterisk_chan": "1797778310.1",
        "asterisk_channels": [sqli_chan, "1797778310.1"],
    }

    with (
        patch.object(Calls, "select", return_value=empty_select),
        patch.object(Calls, "raw", side_effect=spy_raw),
        patch.object(Raw, "run", new_callable=AsyncMock, return_value=[fallback_row]),
    ):
        found = await _find_call_by_channel(sqli_chan)
        assert found == fallback_row
        compiled_sql, bound_args = captured_queries[-1]
        assert sqli_chan not in compiled_sql
        assert "asterisk_channels @> jsonb_build_array($1::text)" in compiled_sql
        assert "ORDER BY first_dial DESC LIMIT 1" in compiled_sql
        assert bound_args == [sqli_chan]


@pytest.mark.asyncio
async def test_db_caller_register_multi_leg_operations_lock_on_canonical_call_id():
    from contextlib import asynccontextmanager
    from datetime import UTC, datetime
    from py_phone_caller_utils.py_phone_caller_db import db_caller_register
    from py_phone_caller_utils.py_phone_caller_db.db_caller_register import (
        Calls,
        get_call_context_by_channel,
        get_msg_chk_sum,
        mark_call_escalated,
        update_acknowledgement,
        update_heard_at,
    )

    now = datetime.now(UTC).replace(tzinfo=None)
    call_row = {
        "id": "uuid-canonical-77",
        "phone": "+393341234567",
        "message": "Database primary down",
        "msg_chk_sum": "chk-db-77",
        "lang": "it",
        "dialplan_lang": "it",
        "call_flow": "advanced",
        "seconds_to_forget": 300,
        "first_dial": now,
        "cycle_done": False,
        "asterisk_chan": "chan-leg-2",
        "asterisk_channels": ["chan-leg-1", "chan-leg-2"],
    }

    acquired_locks: list[str] = []
    update_calls: list[tuple[dict, object]] = []

    @asynccontextmanager
    async def spy_mutex(resource_id, **_kwargs):
        acquired_locks.append(resource_id)
        yield True

    def fake_update(values):
        chain = MagicMock()

        async def _where(clause):
            update_calls.append((values, clause))
            return []

        chain.where = _where
        return chain

    with (
        patch.object(db_caller_register, "call_mutex", side_effect=spy_mutex),
        patch.object(
            db_caller_register,
            "_find_call_by_channel",
            new_callable=AsyncMock,
            return_value=call_row,
        ),
        patch.object(
            db_caller_register,
            "_mark_related_oncall_records_done",
            new_callable=AsyncMock,
        ) as mock_mark_oncall,
        patch.object(Calls, "update", side_effect=fake_update),
    ):
        # 1. ACK on earlier leg locks on canonical call_id and updates WHERE Calls.id == call_id
        acked = await update_acknowledgement("chan-leg-1")
        assert acked is True
        mock_mark_oncall.assert_awaited_once()

        # 2. Heard on earlier leg locks on canonical call_id
        await update_heard_at("chan-leg-1")

        # 3. Msg lookup on earlier leg returns MsgChkSumResult with lang
        msg_res = await get_msg_chk_sum("chan-leg-1")
        assert tuple(msg_res) == ("Database primary down", "chk-db-77")
        assert msg_res.lang == "it"

        # 4. Call context lookup on earlier leg returns full context
        ctx = await get_call_context_by_channel("chan-leg-1")
        assert ctx is not None
        assert ctx["id"] == "uuid-canonical-77"

        # 5. Escalate on earlier leg locks on canonical call_id
        escalated = await mark_call_escalated("chan-leg-1", "+393349999999")
        assert escalated is True

    # All three mutating callbacks serialized on canonical call_id, never on raw channel ID
    assert acquired_locks == [
        "uuid-canonical-77",
        "uuid-canonical-77",
        "uuid-canonical-77",
    ]
    assert len(update_calls) == 3
    for _vals, where_clause in update_calls:
        assert where_clause.column._meta.db_column_name == "id"
        assert where_clause.value == "uuid-canonical-77"


@pytest.mark.asyncio
async def test_db_caller_register_missing_channel_and_legacy_mock_without_id():
    from contextlib import asynccontextmanager
    from datetime import UTC, datetime, timedelta
    from py_phone_caller_utils.py_phone_caller_db import db_caller_register
    from py_phone_caller_utils.py_phone_caller_db.db_caller_register import (
        Calls,
        mark_call_escalated,
        update_acknowledgement,
        update_heard_at,
    )

    acquired_locks: list[str] = []
    update_wheres: list[object] = []

    @asynccontextmanager
    async def spy_mutex(resource_id, **_kwargs):
        acquired_locks.append(resource_id)
        yield True

    def fake_update(_values):
        chain = MagicMock()

        async def _where(clause):
            update_wheres.append(clause)
            return []

        chain.where = _where
        return chain

    # Not-found channel returns False / None without acquiring lock
    with (
        patch.object(db_caller_register, "call_mutex", side_effect=spy_mutex),
        patch.object(
            db_caller_register,
            "_find_call_by_channel",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch.object(Calls, "update", side_effect=fake_update),
    ):
        assert await update_acknowledgement("unknown-chan") is False
        assert await update_heard_at("unknown-chan") is None
        assert await mark_call_escalated("unknown-chan", "1001") is False
        assert acquired_locks == []
        assert update_wheres == []

    # Legacy mock returning row without 'id' key falls back cleanly to asterisk_chan
    expired_row = {
        "first_dial": datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=600),
        "seconds_to_forget": 300,
        "msg_chk_sum": "chk-old",
    }
    with (
        patch.object(db_caller_register, "call_mutex", side_effect=spy_mutex),
        patch.object(
            db_caller_register,
            "_find_call_by_channel",
            new_callable=AsyncMock,
            return_value=expired_row,
        ),
        patch.object(Calls, "update", side_effect=fake_update),
    ):
        assert await update_acknowledgement("legacy-chan") is False
        assert acquired_locks == ["legacy-chan"]
        assert len(update_wheres) == 1
        assert update_wheres[0].column._meta.db_column_name == "asterisk_chan"
        assert update_wheres[0].value == "legacy-chan"

