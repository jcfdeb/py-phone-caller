import hashlib
import hmac
import importlib
import pytest
from unittest.mock import patch, MagicMock, AsyncMock
from py_phone_caller_ui.app import app
from py_phone_caller_ui.schemas import (
    LocaleMeta,
    TextDirection,
    ServiceEndpointSummary,
    AdminBootstrapResult,
)
from py_phone_caller_ui.services import (
    LocaleService,
    AdminBootstrapService,
    UserAuthenticationService,
)

db_user = importlib.import_module(
    "py_phone_caller_utils.py_phone_caller_db.db_user"
)


def _patch_db_user_attr(monkeypatch, attr_name, value):
    monkeypatch.setattr(db_user, attr_name, value)


def _legacy_sha512_hash(password, salt="legacy-salt"):
    hashval = hmac.new(salt.encode(), password.encode(), hashlib.sha512).hexdigest()
    return f"sha512${salt}${hashval}"


@pytest.mark.asyncio
async def test_missing_admin_is_not_recreated_when_users_exist(
    monkeypatch,
):
    mock_insert_user = AsyncMock()
    mock_generate_password = MagicMock()
    mock_select_user = AsyncMock()
    mock_is_users_table_empty = AsyncMock()
    _patch_db_user_attr(monkeypatch, "insert_user", mock_insert_user)
    _patch_db_user_attr(
        monkeypatch, "generate_complex_password", mock_generate_password
    )
    _patch_db_user_attr(monkeypatch, "select_user", mock_select_user)
    _patch_db_user_attr(
        monkeypatch, "is_users_table_empty_async", mock_is_users_table_empty
    )
    mock_select_user.return_value = None
    mock_is_users_table_empty.return_value = False

    password = await db_user.ensure_admin_user_exists("admin@test.com")

    assert password is None
    mock_generate_password.assert_not_called()
    mock_insert_user.assert_not_awaited()


@pytest.mark.asyncio
async def test_initial_admin_is_created_when_users_table_is_empty(
    monkeypatch,
):
    mock_insert_user = AsyncMock()
    mock_generate_password = MagicMock()
    mock_select_user = AsyncMock()
    mock_is_users_table_empty = AsyncMock()
    _patch_db_user_attr(monkeypatch, "insert_user", mock_insert_user)
    _patch_db_user_attr(
        monkeypatch, "generate_complex_password", mock_generate_password
    )
    _patch_db_user_attr(monkeypatch, "select_user", mock_select_user)
    _patch_db_user_attr(
        monkeypatch, "is_users_table_empty_async", mock_is_users_table_empty
    )
    monkeypatch.setenv("UI_USER_RESET_PASSWORD", "true")
    mock_select_user.return_value = None
    mock_is_users_table_empty.return_value = True
    mock_generate_password.return_value = "generated-password"

    password = await db_user.ensure_admin_user_exists("admin@test.com")

    assert password == "generated-password"
    mock_insert_user.assert_awaited_once_with(
        "Admin", "admin@test.com", "generated-password"
    )


@pytest.mark.asyncio
async def test_initial_admin_is_not_created_without_password_setup_flag(
    monkeypatch,
):
    mock_insert_user = AsyncMock()
    mock_generate_password = MagicMock()
    mock_select_user = AsyncMock()
    mock_is_users_table_empty = AsyncMock()
    _patch_db_user_attr(monkeypatch, "insert_user", mock_insert_user)
    _patch_db_user_attr(
        monkeypatch, "generate_complex_password", mock_generate_password
    )
    _patch_db_user_attr(monkeypatch, "select_user", mock_select_user)
    _patch_db_user_attr(
        monkeypatch, "is_users_table_empty_async", mock_is_users_table_empty
    )
    monkeypatch.delenv("UI_USER_RESET_PASSWORD", raising=False)
    mock_select_user.return_value = None
    mock_is_users_table_empty.return_value = True

    password = await db_user.ensure_admin_user_exists("admin@test.com")

    assert password is None
    mock_generate_password.assert_not_called()
    mock_insert_user.assert_not_awaited()


@pytest.mark.asyncio
async def test_admin_password_reset_is_skipped_when_admin_is_missing(
    monkeypatch,
):
    mock_update_password = AsyncMock()
    mock_generate_password = MagicMock()
    mock_select_user = AsyncMock()
    _patch_db_user_attr(monkeypatch, "update_password", mock_update_password)
    _patch_db_user_attr(
        monkeypatch, "generate_complex_password", mock_generate_password
    )
    _patch_db_user_attr(monkeypatch, "select_user", mock_select_user)
    monkeypatch.setenv("UI_USER_RESET_PASSWORD", "true")
    mock_select_user.return_value = None

    password = await db_user.reset_admin_password_if_needed("admin@test.com")

    assert password is None
    mock_generate_password.assert_not_called()
    mock_update_password.assert_not_awaited()


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as client:
        yield client


def test_login_page_loads(client):
    response = client.get("/login")
    assert response.status_code == 200
    assert b"py-phone-caller" in response.data
    assert b"Sign In" in response.data


@patch("py_phone_caller_ui.login.select_user", new_callable=AsyncMock)
def test_login_failure_user_not_found(mock_select_user, client):
    mock_select_user.return_value = None
    response = client.post(
        "/login",
        data={"email": "wrong@test.com", "password": "password"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert b"Invalid username or password" in response.data
    assert b"alert-danger" in response.data


@patch("py_phone_caller_ui.login.select_user", new_callable=AsyncMock)
def test_login_failure_wrong_password(mock_select_user, client):
    mock_select_user.return_value = {
        "email": "admin@test.com",
        "password": "hashed_password",
        "is_active": True,
    }
    with patch("py_phone_caller_ui.login.check_user_password") as mock_check:
        mock_check.return_value = False
        response = client.post(
            "/login",
            data={"email": "admin@test.com", "password": "wrong"},
            follow_redirects=True,
        )
        assert response.status_code == 200
        assert b"Invalid username or password" in response.data


@patch("py_phone_caller_ui.login.update_password", new_callable=AsyncMock)
@patch("py_phone_caller_ui.login.select_user", new_callable=AsyncMock)
def test_login_with_legacy_sha512_hash_upgrades_password(
    mock_select_user, mock_update_password, client
):
    password = "correct-password"
    mock_select_user.return_value = {
        "email": "admin@test.com",
        "password": _legacy_sha512_hash(password),
        "is_active": True,
    }
    update_query = MagicMock()
    update_query.where = AsyncMock()
    users_stub = MagicMock()
    users_stub.update.return_value = update_query

    with (
        patch("py_phone_caller_ui.login.login_user") as mock_login_user,
        patch("py_phone_caller_ui.login.Users", users_stub),
    ):
        response = client.post(
            "/login",
            data={"email": "admin@test.com", "password": password},
        )

    assert response.status_code == 302
    mock_update_password.assert_awaited_once_with("admin@test.com", password)
    mock_login_user.assert_called_once()


@patch("py_phone_caller_ui.login.select_user", new_callable=AsyncMock)
def test_login_failure_disabled_account(mock_select_user, client):
    mock_select_user.return_value = {
        "email": "admin@test.com",
        "password": "hashed_password",
        "is_active": False,
    }
    response = client.post(
        "/login",
        data={"email": "admin@test.com", "password": "password"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert b"Account is disabled" in response.data


@patch("py_phone_caller_ui.address_book._select_contacts", new_callable=AsyncMock)
def test_address_book_page_loads(mock_select, client):
    mock_select.return_value = []
    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with patch("flask_login.utils._get_user") as mock_user:
        mock_user.return_value = MagicMock(is_authenticated=True)
        response = client.get("/address_book")
        assert response.status_code == 200
        assert b"Address Book" in response.data


def test_sms_page_unauthenticated_redirects(client):
    response = client.get("/sms")
    assert response.status_code == 200
    assert b"unauthorized" in response.data.lower() or b"sign in" in response.data.lower()


@patch("py_phone_caller_ui.sms.select_sms", new_callable=AsyncMock)
def test_sms_page_loads_for_authenticated_user(mock_select_sms, client):
    mock_select_sms.return_value = [
        {
            "id": "11111111-1111-1111-1111-111111111111",
            "phone": "+390123456789",
            "message": "Test SMS message content",
            "carrier": "on_premise",
            "status": "sent",
            "created_at": None,
            "error": "",
        }
    ]
    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with patch("flask_login.utils._get_user") as mock_user:
        mock_user.return_value = MagicMock(is_authenticated=True)
        response = client.get("/sms")
        assert response.status_code == 200
        assert b"Managed SMS" in response.data
        assert b"+390123456789" in response.data
        assert b"Test SMS message content" in response.data
        assert b"on_premise" in response.data
        assert b"Sent" in response.data
        assert b'data-bs-target="#smsDetailModal"' in response.data
        assert b'openSmsDetails' in response.data
        assert b'id="smsDetailModal"' in response.data
        assert b'showToast' in response.data


@patch("py_phone_caller_ui.sms.select_sms", new_callable=AsyncMock)
def test_sms_page_search_filtering(mock_select_sms, client):
    mock_select_sms.return_value = [
        {
            "id": "11111111-1111-1111-1111-111111111111",
            "phone": "+390123456789",
            "message": "Alert critical server down",
            "carrier": "on_premise",
            "status": "sent",
            "created_at": None,
            "error": "",
        },
        {
            "id": "22222222-2222-2222-2222-222222222222",
            "phone": "+393331234567",
            "message": "Daily routine reminder",
            "carrier": "twilio",
            "status": "queued",
            "created_at": None,
            "error": "",
        },
    ]
    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with patch("flask_login.utils._get_user") as mock_user:
        mock_user.return_value = MagicMock(is_authenticated=True)
        response = client.get("/sms?search=critical")
        assert response.status_code == 200
        assert b"Alert critical server down" in response.data
        assert b"Daily routine reminder" not in response.data


@patch("py_phone_caller_ui.sms.select_sms", new_callable=AsyncMock)
def test_sms_export_csv(mock_select_sms, client):
    import datetime
    mock_select_sms.return_value = [
        {
            "id": "11111111-1111-1111-1111-111111111111",
            "phone": "+390123456789",
            "message": "Exportable message",
            "carrier": "on_premise",
            "status": "sent",
            "created_at": datetime.datetime(2026, 8, 15, 12, 0, 0),
            "error": "",
        }
    ]
    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with patch("flask_login.utils._get_user") as mock_user:
        mock_user.return_value = MagicMock(is_authenticated=True)
        # Missing parameter
        res_missing = client.get("/sms/export_csv")
        assert res_missing.status_code == 400

        # Invalid month
        res_invalid = client.get("/sms/export_csv?export_month=invalid")
        assert res_invalid.status_code == 400

        # Valid month
        res_valid = client.get("/sms/export_csv?export_month=2026-08")
        assert res_valid.status_code == 200
        assert res_valid.headers["Content-Disposition"] == "attachment;filename=sms_2026-08.csv"
        assert b"ID,Phone,Message,Carrier,Status,Created At,Error" in res_valid.data
        assert b"Exportable message" in res_valid.data


# =========================================================================
# Phase 4 Tests: i18n Locales, Cookie Negotiation, & NOC Telemetry Dashboard
# =========================================================================

def test_set_locale_endpoint_and_cookie(client):
    for lang in ["it", "es", "de", "fr", "ru", "zh", "hi", "he", "ar", "en", "pt_PT", "pt_BR"]:
        response = client.get(f"/set_locale/{lang}")
        assert response.status_code == 302
        cookie_header = response.headers.get("Set-Cookie", "")
        assert f"locale={lang}" in cookie_header

    # Regional aliases and bare Portuguese default ('pt' -> 'pt_PT')
    for alias, expected in [
        ("pt", "pt_PT"),
        ("por", "pt_PT"),
        ("pt-PT", "pt_PT"),
        ("pt_pt", "pt_PT"),
        ("pt-BR", "pt_BR"),
        ("pt_br", "pt_BR"),
    ]:
        response = client.get(f"/set_locale/{alias}")
        assert response.status_code == 302
        cookie_header = response.headers.get("Set-Cookie", "")
        assert f"locale={expected}" in cookie_header


@patch("py_phone_caller_ui.home.get_noc_dashboard_metrics", new_callable=AsyncMock)
def test_home_page_renders_noc_dashboard_with_translations(mock_metrics, client):
    import datetime
    from datetime import timezone
    mock_metrics.return_value = {
        "total_calls": 42,
        "ack_count": 35,
        "ack_rate": 83.3,
        "heard_count": 4,
        "escalated_count": 3,
        "in_flight_count": 0,
        "total_sms": 12,
        "sms_delivered": 11,
        "sms_failed": 1,
        "sms_rate": 91.7,
        "is_gsm": True,
        "timestamp": datetime.datetime.now(timezone.utc).isoformat(),
    }

    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True
        sess["locale"] = "it"

    with patch("flask_login.utils._get_user") as mock_user:
        mock_user.return_value = MagicMock(is_authenticated=True)
        response = client.get("/")
        assert response.status_code == 200
        content = response.data.decode("utf-8")
        assert "Chiamate gestite" in content
        assert "42" in content
        assert "83.3%" in content


@patch("py_phone_caller_ui.home.get_noc_dashboard_metrics", new_callable=AsyncMock)
def test_hebrew_arabic_french_rendering_and_rtl(mock_metrics, client):
    import datetime
    from datetime import timezone
    mock_metrics.return_value = {
        "total_calls": 10,
        "ack_count": 8,
        "ack_rate": 80.0,
        "heard_count": 1,
        "escalated_count": 1,
        "in_flight_count": 0,
        "total_sms": 5,
        "sms_delivered": 5,
        "sms_failed": 0,
        "sms_rate": 100.0,
        "is_gsm": True,
        "timestamp": datetime.datetime.now(timezone.utc).isoformat(),
    }

    test_cases = [
        ("he", "rtl", "שיחות מנוהלות"),
        ("ar", "rtl", "المكالمات المدارة"),
        ("fr", "ltr", "Appels gérés"),
    ]

    for lang, expected_dir, expected_text in test_cases:
        with client.session_transaction() as sess:
            sess["_user_id"] = "1"
            sess["_fresh"] = True
            sess["locale"] = lang

        with patch("flask_login.utils._get_user") as mock_user:
            mock_user.return_value = MagicMock(is_authenticated=True)
            response = client.get("/")
            assert response.status_code == 200
            html = response.data.decode("utf-8")
            assert f'dir="{expected_dir}"' in html, f'Expected dir="{expected_dir}" for {lang}'
            assert expected_text in html, f'Expected "{expected_text}" in html for {lang}'


@patch("py_phone_caller_ui.home.get_noc_dashboard_metrics", new_callable=AsyncMock)
def test_api_dashboard_metrics_json(mock_metrics, client):
    import datetime
    from datetime import timezone
    mock_metrics.return_value = {
        "total_calls": 10,
        "ack_count": 8,
        "ack_rate": 80.0,
        "heard_count": 1,
        "escalated_count": 1,
        "in_flight_count": 0,
        "total_sms": 5,
        "sms_delivered": 5,
        "sms_failed": 0,
        "sms_rate": 100.0,
        "is_gsm": True,
        "timestamp": datetime.datetime.now(timezone.utc).isoformat(),
    }

    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with patch("flask_login.utils._get_user") as mock_user:
        mock_user.return_value = MagicMock(is_authenticated=True)
        response = client.get("/api/dashboard_metrics")
        assert response.status_code == 200
        data = response.get_json()
        assert data["total_calls"] == 10
        assert data["ack_rate"] == 80.0
        assert data["ack_count"] == 8
        assert data["sms_delivered"] == 5
        assert data["is_gsm"] is True


@pytest.mark.asyncio
async def test_get_noc_dashboard_metrics_calculation():
    import datetime
    from datetime import timezone
    from py_phone_caller_ui.home.telemetry import get_noc_dashboard_metrics

    fake_calls = [
        {
            "id": "1",
            "acknowledge_at": datetime.datetime(2026, 10, 2, 10, 0, 0, tzinfo=timezone.utc),
            "heard_at": datetime.datetime(2026, 10, 2, 9, 59, 0, tzinfo=timezone.utc),
            "cycle_done": True,
            "backup_callee": False,
        },
        {
            "id": "2",
            "acknowledge_at": datetime.datetime.min,
            "heard_at": datetime.datetime(2026, 10, 2, 10, 1, 0, tzinfo=timezone.utc),
            "cycle_done": True,
            "backup_callee": False,
        },
        {
            "id": "3",
            "acknowledge_at": datetime.datetime.min,
            "heard_at": datetime.datetime.min,
            "cycle_done": True,
            "backup_callee": True,
        },
        {
            "id": "4",
            "acknowledge_at": datetime.datetime.min,
            "heard_at": datetime.datetime.min,
            "cycle_done": False,
            "backup_callee": False,
        },
    ]

    fake_sms = [
        {"id": "s1", "status": "sent"},
        {"id": "s2", "status": "delivered"},
        {"id": "s3", "status": "failed"},
    ]

    with patch("py_phone_caller_ui.home.telemetry.get_redis_client") as mock_redis, \
         patch("py_phone_caller_ui.home.telemetry.select_calls", new_callable=AsyncMock) as mock_sel_calls, \
         patch("py_phone_caller_ui.home.telemetry.select_sms", new_callable=AsyncMock) as mock_sel_sms:

        mock_r = MagicMock()
        mock_r.get = AsyncMock(return_value=None)
        mock_r.setex = AsyncMock()
        mock_redis.return_value = mock_r

        mock_sel_calls.return_value = fake_calls
        mock_sel_sms.return_value = fake_sms

        metrics = await get_noc_dashboard_metrics()

        assert metrics["total_calls"] == 4
        assert metrics["ack_count"] == 1
        assert metrics["heard_count"] == 1
        assert metrics["escalated_count"] == 1
        assert metrics["in_flight_count"] == 1
        assert metrics["ack_rate"] == 25.0
        assert metrics["total_sms"] == 3
        assert metrics["sms_delivered"] == 2
        assert metrics["sms_failed"] == 1
        assert metrics["sms_rate"] == 66.7


# =========================================================================
# Phase 5 Tests: Domain Models, Wallboard, SSE, Dark Mode, & Diagnostics
# =========================================================================

def test_shared_domain_models():
    from py_phone_caller_utils.models import (
        AlertSeverity, PrometheusAlertItem, PrometheusWebhookPayload,
        CallAlertRequest, ChannelState, CallEvent, DtmfAckPayload,
        CallDispatchSpec, SmsStatus, SmsPayload, SmsRecordModel,
        ContactModel, ContactCreatePayload, ContactUpdatePayload
    )
    # 1. Alert models
    item = PrometheusAlertItem(labels={"alertname": "HostHighCpu", "severity": "critical"})
    assert item.severity == AlertSeverity.CRITICAL
    assert item.alert_name == "HostHighCpu"

    webhook = PrometheusWebhookPayload(alerts=[item])
    assert len(webhook.alerts) == 1

    # 2. Call dispatch request validation
    call_req = CallAlertRequest(text="Alert test message", phone="+390123456789", speed=1.2)
    assert call_req.speed == 1.2
    assert call_req.phone == "+390123456789"

    # 3. SMS validation
    sms_p = SmsPayload(phone="+39 012-345-6789", message="Test SMS")
    assert sms_p.phone == "+390123456789"

    # 4. Contact validation
    contact = ContactCreatePayload(name="OnCall Lead", phone="+39 (012) 345 6789", group="devops")
    assert contact.phone == "+390123456789"


@patch("py_phone_caller_ui.home.get_noc_dashboard_metrics", new_callable=AsyncMock)
def test_wallboard_view(mock_metrics, client):
    import datetime
    from datetime import timezone
    mock_metrics.return_value = {
        "total_calls": 50,
        "ack_count": 45,
        "ack_rate": 90.0,
        "heard_count": 2,
        "escalated_count": 3,
        "in_flight_count": 0,
        "total_sms": 20,
        "sms_delivered": 19,
        "sms_failed": 1,
        "sms_rate": 95.0,
        "is_gsm": True,
        "timestamp": datetime.datetime.now(timezone.utc).isoformat(),
    }
    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with patch("flask_login.utils._get_user") as mock_user:
        mock_user.return_value = MagicMock(is_authenticated=True)
        response = client.get("/wallboard")
        assert response.status_code == 200
        assert b"NOC Operations Center" in response.data
        assert b"90.0%" in response.data
        assert b'data-bs-theme="dark"' in response.data


def test_quick_diagnostics_validation(client):
    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with patch("flask_login.utils._get_user") as mock_user:
        mock_user.return_value = MagicMock(is_authenticated=True)

        # Missing phone in SMS
        res_sms = client.post("/api/diagnostics/test_sms", json={"phone": ""})
        assert res_sms.status_code == 400

        # Missing phone in Call
        res_call = client.post("/api/diagnostics/test_call", json={"phone": ""})
        assert res_call.status_code == 400


@patch("aiohttp.ClientSession.post")
def test_quick_diagnostics_dispatch_success(mock_post, client):
    # Mock successful response
    mock_resp = AsyncMock()
    mock_resp.status = 200
    mock_resp.json = AsyncMock(return_value={"status": 200})
    mock_context = AsyncMock()
    mock_context.__aenter__.return_value = mock_resp
    mock_context.__aexit__.return_value = None
    mock_post.return_value = mock_context

    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with patch("flask_login.utils._get_user") as mock_user:
        mock_user.return_value = MagicMock(is_authenticated=True)

        res_sms = client.post("/api/diagnostics/test_sms", json={"phone": "+390123456789", "message": "Test"})
        assert res_sms.status_code == 200
        assert res_sms.get_json()["success"] is True
        assert res_sms.get_json()["service"] == "caller_sms"

        res_call = client.post("/api/diagnostics/test_call", json={"phone": "+390123456789", "message": "Test"})
        assert res_call.status_code == 200
        assert res_call.get_json()["success"] is True
        assert res_call.get_json()["service"] == "asterisk_caller"


@patch("py_phone_caller_ui.home.get_noc_dashboard_metrics", new_callable=AsyncMock)
def test_dark_mode_and_modal_present_in_base(mock_metrics, client):
    mock_metrics.return_value = {
        "total_calls": 1,
        "ack_count": 1,
        "ack_rate": 100.0,
        "heard_count": 0,
        "escalated_count": 0,
        "in_flight_count": 0,
        "total_sms": 1,
        "sms_delivered": 1,
        "sms_failed": 0,
        "sms_rate": 100.0,
        "is_gsm": True,
        "timestamp": "2026-10-02T12:00:00Z",
    }
    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with patch("flask_login.utils._get_user") as mock_user:
        mock_user.return_value = MagicMock(is_authenticated=True)
        response = client.get("/")
        assert response.status_code == 200
        assert b"data-bs-theme" in response.data
        assert b"themeToggleBtn" in response.data
        assert b"quickDiagnosticsModal" in response.data
        assert b"toggleDarkMode" in response.data
        assert b"wallboard" in response.data


@pytest.mark.parametrize("language, name, flag", [
    ("it", "Italian", "🇮🇹"),
    ("ru", "Russian", "🇷🇺"),
])
@patch("aiohttp.ClientSession.get")
def test_api_languages_proxy_endpoint(mock_get, client, language, name, flag):
    mock_resp = AsyncMock()
    mock_resp.status = 200
    mock_resp.json = AsyncMock(return_value={
        "status": "success",
        "active_engine": "silero_tts",
        "default_language": "en",
        "languages": [
            {"code": "en", "name": "English", "is_default": True, "flag": "🇬🇧"},
            {"code": language, "name": name, "is_default": False, "flag": flag},
        ]
    })
    mock_context = AsyncMock()
    mock_context.__aenter__.return_value = mock_resp
    mock_context.__aexit__.return_value = None
    mock_get.return_value = mock_context

    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with patch("flask_login.utils._get_user") as mock_user:
        mock_user.return_value = MagicMock(is_authenticated=True)
        res = client.get("/api/languages")
        assert res.status_code == 200
        data = res.get_json()
        assert data["status"] == "success"
        assert len(data["languages"]) == 2
        assert data["languages"][1] == {
            "code": language, "name": name, "is_default": False, "flag": flag
        }


@patch("aiohttp.ClientSession.post")
def test_test_call_dispatch_with_language(mock_post, client):
    mock_resp = AsyncMock()
    mock_resp.status = 200
    mock_resp.json = AsyncMock(return_value={"status": 200})
    mock_context = AsyncMock()
    mock_context.__aenter__.return_value = mock_resp
    mock_context.__aexit__.return_value = None
    mock_post.return_value = mock_context

    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with patch("flask_login.utils._get_user") as mock_user:
        mock_user.return_value = MagicMock(is_authenticated=True)
        res = client.post("/api/diagnostics/test_call", json={
            "phone": "+390123456789",
            "message": "Ciao mondo",
            "language": "it"
        })
        assert res.status_code == 200
        assert res.get_json()["success"] is True
        call_kwargs = mock_post.call_args.kwargs
        assert call_kwargs.get("json", {}).get("lang") == "it"
        assert call_kwargs.get("json", {}).get("language") == "it"


@patch("py_phone_caller_ui.schedule_call.enqueue_the_call")
def test_schedule_picker_with_language(mock_enqueue, client):
    mock_enqueue.return_value = {"status": "enqueued"}
    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with patch("flask_login.utils._get_user") as mock_user:
        mock_user.return_value = MagicMock(is_authenticated=True)
        res = client.get("/schedule_picker", query_string={
            "phone": "+390123456789",
            "message": "Scheduled alert",
            "scheduled_date": "2026-10-05",
            "scheduled_time": "14:30",
            "lang": "it"
        })
        assert res.status_code == 200
        assert res.status_code == 200
        mock_enqueue.assert_called_once()
        args, kwargs = mock_enqueue.call_args
        assert args[0] == "+390123456789"
        assert args[1] == "Scheduled alert"
        assert kwargs.get("lang") == "it"


@patch("py_phone_caller_ui.calls.requests.get")
def test_proxy_acknowledge_success(mock_get, client):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"status": 200, "message": "Acknowledged"}
    mock_get.return_value = mock_resp

    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with patch("flask_login.utils._get_user") as mock_user:
        mock_user.return_value = MagicMock(is_authenticated=True)
        res = client.get("/calls/proxy_acknowledge?asterisk_chan=PJSIP/101-0001%26injected%3D1")
        assert res.status_code == 200
        assert res.get_json()["status"] == 200
        assert res.get_json()["message"] == "Acknowledged"
        _, kwargs = mock_get.call_args
        assert kwargs["params"] == {"asterisk_chan": "PJSIP/101-0001&injected=1"}


def test_proxy_acknowledge_missing_param(client):
    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with patch("flask_login.utils._get_user") as mock_user:
        mock_user.return_value = MagicMock(is_authenticated=True)
        res = client.get("/calls/proxy_acknowledge")
        assert res.status_code == 400
        assert "Missing asterisk_chan" in res.get_json()["message"]


@patch("py_phone_caller_ui.address_book.requests.put")
def test_api_modify_contact_validates_and_encodes_contact_id(mock_put, client):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b'{"updated": true}'
    mock_resp.json.return_value = {"updated": True}
    mock_put.return_value = mock_resp

    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with patch("flask_login.utils._get_user") as mock_user:
        mock_user.return_value = MagicMock(is_authenticated=True)
        bad_res = client.post("/address_book/api/modify/..%5Cadmin", json={"name": "Alice"})
        assert bad_res.status_code == 400
        mock_put.assert_not_called()

        ok_res = client.post("/address_book/api/modify/contact-42", json={"name": "Alice"})
        assert ok_res.status_code == 200
        called_url = mock_put.call_args[0][0]
        assert called_url.endswith("/contact-42")


@patch("py_phone_caller_ui.calls.requests.get")
def test_api_bulk_acknowledge(mock_get, client):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"status": 200}
    mock_get.return_value = mock_resp

    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with patch("flask_login.utils._get_user") as mock_user:
        mock_user.return_value = MagicMock(is_authenticated=True)
        res = client.post("/calls/api/bulk_acknowledge", json={
            "channels": ["PJSIP/101-0001", "PJSIP/102-0002"]
        })
        assert res.status_code == 200
        data = res.get_json()
        assert data["total"] == 2
        assert data["acknowledged"] == 2


def test_locale_service_resolution_and_negotiation():
    svc = LocaleService()
    assert svc.resolve_locale("it-IT") == "it"
    assert svc.resolve_locale("es_ES") == "es"
    assert svc.resolve_locale("zh-CN") == "zh"
    assert svc.resolve_locale("pt_PT") == "pt_PT"
    assert svc.resolve_locale("pt-PT") == "pt_PT"
    assert svc.resolve_locale("pt_pt") == "pt_PT"
    assert svc.resolve_locale("pt") == "pt_PT"
    assert svc.resolve_locale("por") == "pt_PT"
    assert svc.resolve_locale("pt-AO") == "pt_PT"
    assert svc.resolve_locale("pt-MZ") == "pt_PT"
    assert svc.resolve_locale("pt_BR") == "pt_BR"
    assert svc.resolve_locale("pt-BR") == "pt_BR"
    assert svc.resolve_locale("pt_br") == "pt_BR"
    assert svc.resolve_locale("pt-Latn-BR") == "pt_BR"
    assert svc.resolve_locale("pt-Latn-PT") == "pt_PT"
    assert svc.resolve_locale("pt-Latn-BR-u-ca-gregory") == "pt_BR"
    assert svc.resolve_locale("pt-x-br") == "pt_PT"
    assert svc.resolve_locale("br") is None
    assert svc.resolve_locale("unknown-lang") is None

    # Priority 1: session
    assert svc.negotiate_locale(session_locale="fr", cookie_locale="de") == "fr"
    assert svc.negotiate_locale(session_locale="pt-BR", cookie_locale="pt_PT") == "pt_BR"
    # Priority 2: cookie
    assert svc.negotiate_locale(session_locale=None, cookie_locale="de") == "de"
    assert svc.negotiate_locale(session_locale=None, cookie_locale="pt") == "pt_PT"
    # Priority 3: header matcher
    assert svc.negotiate_locale(session_locale=None, cookie_locale=None, header_matcher=lambda candidates: "ru") == "ru"
    assert svc.negotiate_locale(session_locale=None, cookie_locale=None, header_matcher=lambda candidates: "pt_BR") == "pt_BR"
    # Fallback: default 'en'
    assert svc.negotiate_locale(session_locale=None, cookie_locale=None, header_matcher=lambda candidates: None) == "en"

    # Priority 3 (real Werkzeug Accept-Language parsing): script tags, q-values, exclusions & precedence
    from werkzeug.datastructures import LanguageAccept
    from werkzeug.http import parse_accept_header

    cases = [
        ("pt-Latn-BR", "pt_BR"),
        ("pt-Latn-BR,pt;q=0.9", "pt_BR"),
        ("pt-Latn-BR,en;q=0.8", "pt_BR"),
        ("pt-Latn-BR;q=0.8,en;q=0.9", "en"),
        ("pt-Latn-BR;q=0.5,pt-PT;q=0.9", "pt_PT"),
        ("pt-Latn-BR;q=0.9,pt-PT;q=0.5", "pt_BR"),
        ("nl-NL,pt-Latn-BR;q=0.7,en;q=0.5", "pt_BR"),
        ("pt-Latn-BR;q=0,pt-PT;q=0.5", "pt_PT"),
        ("pt-Latn-BR;q=0", "en"),
        ("pt-Latn-PT,pt-BR;q=0.9", "pt_PT"),
        ("pt-AO,en;q=0.5", "pt_PT"),
        ("de-AT,pt-BR;q=0.1", "de"),
        ("en-US,pt-BR;q=0.5", "en"),
        ("pt-BR;q=0.5,pt-PT;q=0.9", "pt_PT"),
        ("pt-BR,pt;q=0.9", "pt_BR"),
        ("pt,en;q=0.8", "pt_PT"),
        ("zh-Hans-CN,en;q=0.8", "zh"),
        ("fr-CA;q=0.7,es-MX;q=0.9", "es"),
        ("en-GB;q=0,en-US;q=0.9", "en"),
    ]
    for hdr, expected in cases:
        la = parse_accept_header(hdr, LanguageAccept)
        assert svc.negotiate_locale(None, None, accept_languages=la) == expected, f"accept_languages failed for {hdr!r}"
        assert svc.negotiate_locale(None, None, header_matcher=la.best_match) == expected, f"best_match failed for {hdr!r}"

    # Wildcard respects q=0 exclusions
    la_excl_en = parse_accept_header("en;q=0,*;q=0.5", LanguageAccept)
    assert svc.negotiate_locale(None, None, accept_languages=la_excl_en) != "en"

    # Session & cookie still take precedence over Accept-Language: pt-Latn-BR
    la_br = parse_accept_header("pt-Latn-BR", LanguageAccept)
    assert svc.negotiate_locale(session_locale="fr", cookie_locale="pt_PT", accept_languages=la_br) == "fr"
    assert svc.negotiate_locale(session_locale=None, cookie_locale="pt_PT", accept_languages=la_br) == "pt_PT"


def test_schemas_dataclasses():
    meta = LocaleMeta(code="it", name="Italiano", flag="🇮🇹", direction=TextDirection.LTR)
    assert meta.to_dict() == {"name": "Italiano", "flag": "🇮🇹", "dir": "ltr"}

    boot = AdminBootstrapResult(admin_user="admin", already_initialized=True)
    assert boot.already_initialized is True
    assert boot.created is False


def test_user_authentication_service():
    mock_loader = MagicMock(return_value={"id": "1", "email": "test@example.com"})
    auth_svc = UserAuthenticationService(loader_fn=mock_loader)
    user = auth_svc.load_user("1")
    assert user is not None
    assert user.username == "test@example.com"

    mock_loader.return_value = None
    assert auth_svc.load_user("non-existent") is None


@pytest.mark.asyncio
async def test_get_cluster_health_structure():
    from py_phone_caller_ui.home.health import get_cluster_health
    health = await get_cluster_health()
    assert "gateway" in health
    assert "iam" in health
    assert "database" in health
    assert "redis" in health
    assert "asterisk" in health
    assert "sms" in health
    assert health["overall"] in ("healthy", "warning", "degraded")
    assert "badge" in health["gateway"]
    assert "badge" in health["iam"]


def test_api_cluster_health_endpoint(client):
    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with patch("flask_login.utils._get_user") as mock_user:
        mock_user.return_value = MagicMock(is_authenticated=True)
        res = client.get("/api/cluster_health")
        assert res.status_code == 200
        data = res.get_json()
        assert "gateway" in data
        assert "overall" in data
        assert "badge" in data["database"]


def test_unified_openapi_developer_portal(client):
    res = client.get("/api/docs")
    assert res.status_code == 200
    html = res.data.decode("utf-8")
    assert "py-phone-caller Unified API Portal" in html
    assert "SwaggerUIBundle" in html
    assert "/api/v1/alerts/docs/swagger.json" in html
    assert "/api/v1/telephony/docs/swagger.json" in html
    assert "(:8081)" not in html
    assert "(:8084)" not in html


def test_unified_openapi_developer_portal_offline_mode(client, monkeypatch):
    monkeypatch.setenv("PPC_OFFLINE", "1")
    res = client.get("/api/docs")
    assert res.status_code == 200
    html = res.data.decode("utf-8")
    assert "cdn.jsdelivr.net" not in html
    assert "(:5000)" not in html
    assert "(:8081)" not in html
    for expected_href in (
        "/docs/swagger.json",
        "/api/v1/alerts/docs/swagger.json",
        "/api/v1/telephony/docs/swagger.json",
        "/api/v1/sms/docs/swagger.json",
        "/api/v1/contacts/docs/swagger.json",
        "/api/v1/schedules/docs/swagger.json",
        "/api/v1/audio/docs/swagger.json",
        "/api/v1/registry/docs/swagger.json",
    ):
        assert f'href="{expected_href}"' in html


@pytest.mark.parametrize(
    "slug,expected_port",
    [
        ("alerts", 8084),
        ("telephony", 8081),
        ("sms", 8085),
        ("contacts", 8087),
        ("schedules", 8086),
        ("audio", 8082),
        ("registry", 8083),
    ],
)
def test_api_v1_service_swagger_json_proxy_success(client, slug, expected_port):
    captured_urls = []

    mock_resp = MagicMock()
    mock_resp.status = 200
    mock_resp.json = AsyncMock(
        return_value={
            "openapi": "3.0.3",
            "info": {"title": f"{slug}-service", "version": "1.0.0"},
            "paths": {"/health": {"get": {"summary": "Health check"}}},
        }
    )

    mock_get_ctx = MagicMock()
    mock_get_ctx.__aenter__ = AsyncMock(return_value=mock_resp)
    mock_get_ctx.__aexit__ = AsyncMock(return_value=None)

    def _fake_get(url, *args, **kwargs):
        captured_urls.append(url)
        return mock_get_ctx

    mock_session = MagicMock()
    mock_session.get = MagicMock(side_effect=_fake_get)
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=None)

    with patch("py_phone_caller_ui.home.aiohttp.ClientSession", return_value=mock_session):
        res = client.get(f"/api/v1/{slug}/docs/swagger.json")

    assert res.status_code == 200
    data = res.get_json()
    assert data["openapi"] == "3.0.3"
    assert data["info"]["title"] == f"{slug}-service"
    assert len(captured_urls) == 1
    assert captured_urls[0].endswith(f":{expected_port}/docs/swagger.json")


def test_api_v1_service_swagger_json_unknown_slug_returns_404(client):
    res = client.get("/api/v1/not_a_service/docs/swagger.json")
    assert res.status_code == 404
    data = res.get_json()
    assert "Unknown API documentation service" in data["error"]


def test_api_v1_service_swagger_json_upstream_error_returns_502(client):
    mock_resp = MagicMock()
    mock_resp.status = 500

    mock_get_ctx = MagicMock()
    mock_get_ctx.__aenter__ = AsyncMock(return_value=mock_resp)
    mock_get_ctx.__aexit__ = AsyncMock(return_value=None)

    mock_session = MagicMock()
    mock_session.get = MagicMock(return_value=mock_get_ctx)
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=None)

    with patch("py_phone_caller_ui.home.aiohttp.ClientSession", return_value=mock_session):
        res = client.get("/api/v1/alerts/docs/swagger.json")

    assert res.status_code == 502
    assert "HTTP 500" in res.get_json()["error"]


def test_api_v1_service_swagger_json_upstream_unreachable_returns_502(client):
    mock_session = MagicMock()
    mock_session.get = MagicMock(side_effect=OSError("Connection refused"))
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=None)

    with patch("py_phone_caller_ui.home.aiohttp.ClientSession", return_value=mock_session):
        res = client.get("/api/v1/audio/docs/swagger.json")

    assert res.status_code == 502
    assert "unreachable" in res.get_json()["error"]


def test_comprehensive_openapi_swagger_json(client):
    """
    Validates that /docs/swagger.json returns a valid OpenAPI 3.0.3 specification
    documenting all Web UI endpoints, request bodies, schemas, and security schemes.
    """
    res = client.get("/docs/swagger.json")
    assert res.status_code == 200
    spec = res.get_json()
    assert spec["openapi"] == "3.0.3"
    assert "py-phone-caller Web UI & Operations Center" in spec["info"]["title"]
    assert "paths" in spec
    paths = spec["paths"]

    assert "/" in paths
    assert "/wallboard" in paths
    assert "/api/dashboard_metrics" in paths
    assert "/api/cluster_health" in paths
    assert "/api/telemetry_stream" in paths
    assert "/api/global_search" in paths
    assert "/api/quick_oncall_status" in paths
    assert "/api/quick_oncall_toggle" in paths
    assert "/api/diagnostics/test_call" in paths
    assert "/api/diagnostics/test_sms" in paths
    assert "/api/audio_proxy/{filename}" in paths
    assert "/api/languages" in paths
    assert "/calls" in paths
    assert "/calls/export_csv" in paths
    assert "/calls/audit_report" in paths
    assert "/calls/proxy_acknowledge" in paths
    assert "/calls/api/bulk_acknowledge" in paths
    assert "/schedule_call" in paths
    assert "/schedule_call/export_csv" in paths
    assert "/schedule_picker" in paths
    assert "/address_book" in paths
    assert "/address_book/api/add" in paths
    assert "/address_book/api/modify/{contact_id}" in paths
    assert "/address_book/api/delete" in paths
    assert "/address_book/api/check_phone" in paths
    assert "/address_book/export_csv" in paths
    assert "/address_book/import_csv" in paths
    assert "/address_book/calendar" in paths
    assert "/address_book/calendar/export_csv" in paths
    assert "/address_book/calendar/import_csv" in paths
    assert "/sms" in paths
    assert "/sms/export_csv" in paths
    assert "/ws_events" in paths
    assert "/ws_events/export_csv" in paths
    assert "/users" in paths
    assert "/users/add" in paths
    assert "/users/change_password" in paths
    assert "/users/toggle_active" in paths
    assert "/users/delete" in paths
    assert "/login" in paths
    assert "/logout" in paths
    assert "/oauth2/login" in paths
    assert "/oauth2/callback" in paths
    assert "/health" in paths
    assert "/metrics" in paths
    assert "/set_locale/{lang_code}" in paths

    test_call_post = paths["/api/diagnostics/test_call"]["post"]
    assert "requestBody" in test_call_post
    assert "description" in test_call_post
    assert "responses" in test_call_post

    add_contact_post = paths["/address_book/api/add"]["post"]
    assert "requestBody" in add_contact_post
    assert "responses" in add_contact_post

    bulk_ack_post = paths["/calls/api/bulk_acknowledge"]["post"]
    assert "requestBody" in bulk_ack_post

    assert "components" in spec
    assert "securitySchemes" in spec["components"]
    assert "cookieAuth" in spec["components"]["securitySchemes"]
    assert "bearerAuth" in spec["components"]["securitySchemes"]
    assert "schemas" in spec["components"]


def test_diagnostics_test_call_handles_plain_text_500(client):
    """Diagnostic test_call must gracefully decode non-JSON upstream error bodies."""
    import aiohttp

    mock_resp = MagicMock()
    mock_resp.status = 500
    mock_resp.content_type = "text/plain"
    mock_resp.json = AsyncMock(
        side_effect=aiohttp.ContentTypeError(
            request_info=MagicMock(),
            history=(),
            message="Attempt to decode JSON with unexpected mimetype: text/plain; charset=utf-8",
        )
    )
    mock_resp.text = AsyncMock(return_value="500 Internal Server Error")

    mock_post_ctx = MagicMock()
    mock_post_ctx.__aenter__ = AsyncMock(return_value=mock_resp)
    mock_post_ctx.__aexit__ = AsyncMock(return_value=None)

    mock_session = MagicMock()
    mock_session.post = MagicMock(return_value=mock_post_ctx)
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=None)

    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with (
        patch("flask_login.utils._get_user", return_value=MagicMock(is_authenticated=True)),
        patch("py_phone_caller_ui.home.aiohttp.ClientSession", return_value=mock_session),
    ):
        response = client.post(
            "/api/diagnostics/test_call",
            json={"phone": "1000", "message": "Diag test"},
        )

    assert response.status_code == 500
    payload = response.get_json()
    assert payload["success"] is False
    assert "500 Internal Server Error" in payload["error"]
    assert "unexpected mimetype" not in payload["error"]


@patch("py_phone_caller_ui.address_book.requests.get")
def test_api_check_duplicate_phone(mock_get, client):
    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with patch("flask_login.utils._get_user", return_value=MagicMock(is_authenticated=True)):
        # Short inputs (< 3 digits) skip upstream HTTP call cleanly
        short_res = client.get("/address_book/api/check_phone?phone=12")
        assert short_res.status_code == 200
        assert short_res.get_json() == {"duplicate": False, "count": 0, "matches": []}
        mock_get.assert_not_called()

        mock_resp = MagicMock()
        mock_resp.ok = True
        mock_resp.content = b'{"duplicate": true, "count": 1}'
        mock_resp.json.return_value = {
            "duplicate": True,
            "count": 1,
            "matches": [{"id": "c1", "name": "Alice Primary", "phone_number": "1000"}],
        }
        mock_get.return_value = mock_resp

        dup_res = client.get("/address_book/api/check_phone?phone=1000&exclude_id=c2")
        assert dup_res.status_code == 200
        assert dup_res.get_json()["duplicate"] is True
        assert dup_res.get_json()["matches"][0]["name"] == "Alice Primary"
        assert mock_get.call_args.kwargs["params"] == {"phone": "1000", "exclude_id": "c2"}


def test_calls_and_audit_report_filter_sentinel_timestamps_and_show_escalated_status(client):
    import datetime as dt
    from py_phone_caller_ui.calls import localize_datetime

    assert localize_datetime(dt.datetime.min) is None
    assert localize_datetime(dt.datetime(1, 1, 1, 0, 0, 0)) is None

    sample_rows = [
        {
            "id": "379082eb",
            "phone": "00390123456789",
            "message": "The main web server is down, please check",
            "asterisk_chan": "1797170925.0",
            "msg_chk_sum": "4cdda6ad",
            "call_chk_sum": "c1",
            "unique_chk_sum": "u1",
            "times_to_dial": 3,
            "dialed_times": 1,
            "seconds_to_forget": 180,
            "first_dial": dt.datetime(2026, 12, 13, 14, 8, 45),
            "last_dial": dt.datetime.min,
            "heard_at": dt.datetime(2026, 12, 13, 14, 9, 15),
            "acknowledge_at": dt.datetime.min,
            "cycle_done": True,
            "oncall": True,
            "backup_callee": False,
            "call_flow": "advanced",
            "escalated": True,
            "escalated_to": "00390123456789",
        },
        {
            "id": "9ea36cfa",
            "phone": "00390123456789",
            "message": "The main web server is down, please check",
            "asterisk_chan": "1797170967.1",
            "msg_chk_sum": "4cdda6ad",
            "call_chk_sum": "c2",
            "unique_chk_sum": "u2",
            "times_to_dial": 3,
            "dialed_times": 1,
            "seconds_to_forget": 180,
            "first_dial": dt.datetime(2026, 12, 13, 14, 9, 27),
            "last_dial": dt.datetime.min,
            "heard_at": dt.datetime(2026, 12, 13, 14, 9, 54),
            "acknowledge_at": dt.datetime(2026, 12, 13, 14, 10, 6),
            "cycle_done": True,
            "oncall": True,
            "backup_callee": False,
            "call_flow": "advanced",
            "escalated": False,
            "escalated_to": "",
        },
    ]

    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with (
        patch("flask_login.utils._get_user", return_value=MagicMock(is_authenticated=True)),
        patch("py_phone_caller_ui.calls.select_calls", new=AsyncMock(return_value=sample_rows)),
    ):
        calls_res = client.get("/calls")
        assert calls_res.status_code == 200
        calls_html = calls_res.get_data(as_text=True)
        assert "01/01/0001" not in calls_html
        assert "0001-01-01" not in calls_html
        assert "bi-arrow-up-right-circle" in calls_html

        audit_res = client.get("/calls/audit_report")
        assert audit_res.status_code == 200
        audit_html = audit_res.get_data(as_text=True)
        assert "01/01/0001" not in audit_html
        assert "0001-01-01" not in audit_html
        assert "ESCALATED" in audit_html


@patch("aiohttp.ClientSession.post")
def test_test_call_dispatch_dialplan_lang_and_400_on_invalid(mock_post, client):
    mock_resp = AsyncMock()
    mock_resp.status = 200
    mock_resp.json = AsyncMock(return_value={"status": 200})
    mock_context = AsyncMock()
    mock_context.__aenter__.return_value = mock_resp
    mock_context.__aexit__.return_value = None
    mock_post.return_value = mock_context

    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with patch("flask_login.utils._get_user", return_value=MagicMock(is_authenticated=True)):
        # Explicit valid dialplan_lang (alias) is normalized and forwarded
        res = client.post(
            "/api/diagnostics/test_call",
            json={
                "phone": "+390123456789",
                "message": "Ciao mondo",
                "language": "ita",
                "dialplan_lang": "fr_FR",
            },
        )
        assert res.status_code == 200
        sent_json = mock_post.call_args.kwargs["json"]
        assert sent_json["lang"] == "ita"
        assert sent_json["dialplan_lang"] == "fr"

        # Empty dialplan_lang (Auto) is omitted so asterisk_caller resolves automatically
        mock_post.reset_mock()
        res_auto = client.post(
            "/api/diagnostics/test_call",
            json={
                "phone": "+390123456789",
                "message": "Ciao mondo",
                "language": "ita",
                "dialplan_lang": "",
            },
        )
        assert res_auto.status_code == 200
        assert "dialplan_lang" not in mock_post.call_args.kwargs["json"]

        # Invalid dialplan_lang -> strict HTTP 400
        mock_post.reset_mock()
        res_bad = client.post(
            "/api/diagnostics/test_call",
            json={
                "phone": "+390123456789",
                "message": "Invalid",
                "dialplan_lang": "klingon",
            },
        )
        assert res_bad.status_code == 400
        assert res_bad.get_json()["success"] is False
        mock_post.assert_not_called()


@patch("py_phone_caller_ui.schedule_call.insert_the_scheduled_call", return_value=200)
@patch("py_phone_caller_ui.schedule_call.enqueue_the_call", return_value=200)
def test_schedule_picker_dialplan_lang_and_400_on_invalid(
    mock_enqueue, mock_insert_sched, client
):
    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with patch("flask_login.utils._get_user", return_value=MagicMock(is_authenticated=True)):
        res = client.get(
            "/schedule_picker",
            query_string={
                "phone": "+390123456789",
                "message": "Scheduled localized alert",
                "scheduled_date": "2026-10-05",
                "scheduled_time": "14:30",
                "lang": "spa",
                "dialplan_lang": "he_IL",
                "call_flow": "advanced",
            },
        )
        assert res.status_code == 200
        assert mock_enqueue.call_args.kwargs["dialplan_lang"] == "he"
        assert mock_insert_sched.call_args.kwargs["dialplan_lang"] == "he"

        # Invalid dialplan_lang -> strict HTTP 400 before calling scheduler/register
        mock_enqueue.reset_mock()
        mock_insert_sched.reset_mock()
        bad_res = client.get(
            "/schedule_picker",
            query_string={
                "phone": "+390123456789",
                "message": "Bad dialplan lang",
                "scheduled_date": "2026-10-05",
                "scheduled_time": "14:30",
                "dialplan_lang": "klingon",
            },
        )
        assert bad_res.status_code == 400
        mock_enqueue.assert_not_called()
        mock_insert_sched.assert_not_called()


def test_ui_forms_render_dialplan_lang_selector_with_auto_default_and_all_12_languages(client):
    from py_phone_caller_utils.dialplan_languages import SUPPORTED_DIALPLAN_LANGUAGES

    assert len(SUPPORTED_DIALPLAN_LANGUAGES) == 12
    assert "pt_PT" in SUPPORTED_DIALPLAN_LANGUAGES
    assert "pt_BR" in SUPPORTED_DIALPLAN_LANGUAGES

    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True

    with (
        patch("flask_login.utils._get_user", return_value=MagicMock(is_authenticated=True)),
        patch("py_phone_caller_ui.schedule_call.select_scheduled_calls", new=AsyncMock(return_value=[])),
        patch("py_phone_caller_ui.schedule_call.AddressBook.select", new=AsyncMock(return_value=[])),
    ):
        res = client.get("/schedule_call")
        assert res.status_code == 200
        html = res.get_data(as_text=True)

        # Both Test Call modal (base.html) and Schedule Call modal (schedule_call.html) selectors present
        assert 'id="diagCallDialplanLang"' in html
        assert 'id="scheduled_dialplan_lang"' in html
        assert 'name="dialplan_lang"' in html
        assert "Auto (match Voice Language or global default)" in html
        for code in SUPPORTED_DIALPLAN_LANGUAGES:
            assert html.count(f'value="{code}"') >= 2, f"Expected {code} in both Test Call and Schedule Call modals"
        assert "🇵🇹 Português (Portugal) (pt_PT)" in html
        assert "🇧🇷 Português (Brasil) (pt_BR)" in html


@patch("py_phone_caller_ui.home.get_noc_dashboard_metrics", new_callable=AsyncMock)
def test_portuguese_pt_pt_and_pt_br_rendered_ui_and_accept_language(mock_metrics, client):
    import datetime
    from datetime import timezone

    mock_metrics.return_value = {
        "total_calls": 18,
        "ack_count": 15,
        "ack_rate": 83.3,
        "heard_count": 2,
        "escalated_count": 1,
        "in_flight_count": 0,
        "total_sms": 7,
        "sms_delivered": 7,
        "sms_failed": 0,
        "sms_rate": 100.0,
        "is_gsm": True,
        "timestamp": datetime.datetime.now(timezone.utc).isoformat(),
    }

    with patch("flask_login.utils._get_user", return_value=MagicMock(is_authenticated=True)):
        # 1. Explicit pt_PT session locale -> BCP-47 html lang & Portugal terminology
        with client.session_transaction() as sess:
            sess["_user_id"] = "1"
            sess["_fresh"] = True
            sess["locale"] = "pt_PT"

        res_pt = client.get("/")
        assert res_pt.status_code == 200
        html_pt = res_pt.get_data(as_text=True)
        assert '<html lang="pt-PT" dir="ltr"' in html_pt
        assert "Chamadas Geridas" in html_pt
        assert "Livro de Contactos" in html_pt
        assert "Gestão de Utilizadores" in html_pt
        assert "Terminar Sessão" in html_pt
        assert "Chamadas Gerenciadas" not in html_pt
        assert "Agenda de Contatos" not in html_pt
        assert "🇵🇹" in html_pt and "Português (Portugal)" in html_pt
        assert "🇧🇷" in html_pt and "Português (Brasil)" in html_pt

        # 2. Explicit pt_BR session locale -> BCP-47 html lang & Brazil terminology
        with client.session_transaction() as sess:
            sess["_user_id"] = "1"
            sess["_fresh"] = True
            sess["locale"] = "pt_BR"

        res_br = client.get("/")
        assert res_br.status_code == 200
        html_br = res_br.get_data(as_text=True)
        assert '<html lang="pt-BR" dir="ltr"' in html_br
        assert "Chamadas Gerenciadas" in html_br
        assert "Agenda de Contatos" in html_br
        assert "Gerenciamento de Usuários" in html_br
        assert "Chamadas Geridas" not in html_br
        assert "Livro de Contactos" not in html_br

        # 3. Accept-Language negotiation without session/cookie locale
        with client.session_transaction() as sess:
            sess.pop("locale", None)
            sess["_user_id"] = "1"
            sess["_fresh"] = True

        res_hdr_br = client.get("/", headers={"Accept-Language": "pt-BR,pt;q=0.9"})
        assert res_hdr_br.status_code == 200
        html_hdr_br = res_hdr_br.get_data(as_text=True)
        assert '<html lang="pt-BR" dir="ltr"' in html_hdr_br
        assert "Chamadas Gerenciadas" in html_hdr_br

        res_hdr_pt = client.get("/", headers={"Accept-Language": "pt,en;q=0.8"})
        assert res_hdr_pt.status_code == 200
        html_hdr_pt = res_hdr_pt.get_data(as_text=True)
        assert '<html lang="pt-PT" dir="ltr"' in html_hdr_pt
        assert "Chamadas Geridas" in html_hdr_pt

        # Script-tagged Portuguese (pt-Latn-BR) and mixed q-value headers
        res_hdr_latn_br = client.get("/", headers={"Accept-Language": "pt-Latn-BR"})
        assert res_hdr_latn_br.status_code == 200
        html_hdr_latn_br = res_hdr_latn_br.get_data(as_text=True)
        assert '<html lang="pt-BR" dir="ltr"' in html_hdr_latn_br
        assert "Chamadas Gerenciadas" in html_hdr_latn_br
        assert "Chamadas Geridas" not in html_hdr_latn_br

        res_hdr_latn_br_q = client.get("/", headers={"Accept-Language": "pt-Latn-BR;q=0.9,en;q=0.8"})
        assert res_hdr_latn_br_q.status_code == 200
        assert '<html lang="pt-BR" dir="ltr"' in res_hdr_latn_br_q.get_data(as_text=True)

        res_hdr_pt_beats_latn_br = client.get("/", headers={"Accept-Language": "pt-Latn-BR;q=0.5,pt-PT;q=0.9"})
        assert res_hdr_pt_beats_latn_br.status_code == 200
        html_hdr_pt_beats = res_hdr_pt_beats_latn_br.get_data(as_text=True)
        assert '<html lang="pt-PT" dir="ltr"' in html_hdr_pt_beats
        assert "Chamadas Geridas" in html_hdr_pt_beats

        res_hdr_en_beats_latn_br = client.get("/", headers={"Accept-Language": "pt-Latn-BR;q=0.8,en;q=0.9"})
        assert res_hdr_en_beats_latn_br.status_code == 200
        html_hdr_en_beats = res_hdr_en_beats_latn_br.get_data(as_text=True)
        assert '<html lang="en" dir="ltr"' in html_hdr_en_beats
        assert "Managed Calls" in html_hdr_en_beats

        # Cookie and session preferences still override Accept-Language: pt-Latn-BR
        client.set_cookie("locale", "pt_PT")
        res_cookie_wins = client.get("/", headers={"Accept-Language": "pt-Latn-BR"})
        assert res_cookie_wins.status_code == 200
        assert '<html lang="pt-PT" dir="ltr"' in res_cookie_wins.get_data(as_text=True)

        with client.session_transaction() as sess:
            sess["locale"] = "de"
        res_session_wins = client.get("/", headers={"Accept-Language": "pt-Latn-BR"})
        assert res_session_wins.status_code == 200
        assert '<html lang="de" dir="ltr"' in res_session_wins.get_data(as_text=True)
        client.delete_cookie("locale")
        with client.session_transaction() as sess:
            sess.pop("locale", None)

        # 4. End-to-end /set_locale/pt -> resolves to pt_PT on rendered /address_book,
        #    and /set_locale/pt_BR switches to distinct Brazilian Portuguese terminology
        with patch("py_phone_caller_ui.address_book._select_contacts", new_callable=AsyncMock, return_value=[]):
            client.get("/set_locale/pt")
            ab_pt = client.get("/address_book")
            assert ab_pt.status_code == 200
            ab_pt_html = ab_pt.get_data(as_text=True)
            assert '<html lang="pt-PT" dir="ltr"' in ab_pt_html
            assert "Livro de Contactos" in ab_pt_html
            assert "Guia de Prevenção" in ab_pt_html
            assert "Adicionar Contacto" in ab_pt_html

            client.get("/set_locale/pt_BR")
            ab_br = client.get("/address_book")
            assert ab_br.status_code == 200
            ab_br_html = ab_br.get_data(as_text=True)
            assert '<html lang="pt-BR" dir="ltr"' in ab_br_html
            assert "Agenda de Contatos" in ab_br_html
            assert "Guia de Plantão" in ab_br_html
            assert "Adicionar Contato" in ab_br_html


def test_portuguese_po_and_mo_catalogs_complete_and_valid():
    import re
    from pathlib import Path
    from babel.messages.pofile import read_po
    from babel.support import Translations

    placeholder_re = re.compile(r"%\([a-zA-Z0-9_]+\)[sdif]|%[sdif]|\{[a-zA-Z0-9_.]+\}")
    translations_dir = Path("src/py_phone_caller_ui/translations")
    with (translations_dir / "messages.pot").open("rb") as f:
        pot_cat = read_po(f)
    pot_ids = {m.id for m in pot_cat if m.id}
    assert len(pot_ids) > 0

    catalogs = {}
    for locale in ("pt_PT", "pt_BR"):
        po_path = translations_dir / locale / "LC_MESSAGES" / "messages.po"
        mo_path = translations_dir / locale / "LC_MESSAGES" / "messages.mo"
        assert po_path.is_file(), f"Missing {po_path}"
        assert mo_path.is_file() and mo_path.stat().st_size > 0, f"Missing/empty {mo_path}"

        with po_path.open("rb") as f:
            cat = read_po(f)
        entries = {m.id: m for m in cat if m.id}
        assert set(entries.keys()) == pot_ids
        for msgid, msg in entries.items():
            assert msg.string and msg.string.strip(), f"Empty msgstr in {locale}: {msgid!r}"
            assert not msg.fuzzy, f"Fuzzy entry in {locale}: {msgid!r}"
            assert set(placeholder_re.findall(msgid)) == set(placeholder_re.findall(msg.string)), (
                f"Placeholder mismatch in {locale}: {msgid!r} -> {msg.string!r}"
            )
        catalogs[locale] = {k: v.string for k, v in entries.items()}

        compiled = Translations.load(str(translations_dir), [locale])
        assert compiled.gettext("Managed Calls") == catalogs[locale]["Managed Calls"]
        assert compiled.gettext("Address Book") == catalogs[locale]["Address Book"]

    assert catalogs["pt_PT"]["Managed Calls"] != catalogs["pt_BR"]["Managed Calls"]
    assert catalogs["pt_PT"]["Address Book"] != catalogs["pt_BR"]["Address Book"]
    assert catalogs["pt_PT"]["User Management"] != catalogs["pt_BR"]["User Management"]
    assert catalogs["pt_PT"]["Save Contact"] != catalogs["pt_BR"]["Save Contact"]


def test_openapi_set_locale_documents_pt_pt_and_pt_br(client):
    res = client.get("/docs/swagger.json")
    assert res.status_code == 200
    spec = res.get_json()
    set_locale_desc = spec["paths"]["/set_locale/{lang_code}"]["get"]["description"]
    assert "pt_PT" in set_locale_desc
    assert "pt_BR" in set_locale_desc
    dialplan_enum = spec["components"]["schemas"]["TestCallRequest"]["properties"]["dialplan_lang"]["enum"]
    assert len(dialplan_enum) == 12
    assert "pt_PT" in dialplan_enum and "pt_BR" in dialplan_enum



