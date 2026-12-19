import pytest
from unittest.mock import patch, AsyncMock
from src.caller_address_book.caller_address_book import (
    init_app,
    ContactCSVRow,
    _get_active_service,
)
from src.caller_address_book.constants import (
    CALLER_ADDRESS_BOOK_ROUTE_ON_CALL_CONTACT,
    CALLER_ADDRESS_BOOK_ROUTE_ON_CALL_CONTACTS,
    CALLER_ADDRESS_BOOK_ROUTE_CHECK_PHONE,
    CALLER_ADDRESS_BOOK_ROUTE_ADD_CONTACT,
    CALLER_ADDRESS_BOOK_ROUTE_MODIFY_CONTACT,
    CALLER_ADDRESS_BOOK_ROUTE_DELETE_CONTACT,
)


@pytest.fixture
async def cli(aiohttp_client):
    with patch("src.caller_address_book.caller_address_book._ensure_db_pool"):
        app = await init_app()
        return await aiohttp_client(app)


@pytest.mark.asyncio
async def test_get_on_call_contact_not_found(cli):
    with patch(
        "src.caller_address_book.caller_address_book.get_on_call_contact"
    ) as mock_get:
        mock_get.return_value = None
        resp = await cli.get(f"/{CALLER_ADDRESS_BOOK_ROUTE_ON_CALL_CONTACT}")
        assert resp.status == 404
        data = await resp.json()
        assert data["error"] == "No on-call contact found"


@pytest.mark.asyncio
async def test_get_on_call_contact_success(cli):
    with patch(
        "src.caller_address_book.caller_address_book.get_on_call_contact"
    ) as mock_get:
        mock_get.return_value = {"phone_number": "+39012345678"}
        resp = await cli.get(f"/{CALLER_ADDRESS_BOOK_ROUTE_ON_CALL_CONTACT}")
        assert resp.status == 200
        data = await resp.json()
        assert data["phone_number"] == "+39012345678"


@pytest.mark.asyncio
async def test_add_contact_invalid_json(cli):
    resp = await cli.post(f"/{CALLER_ADDRESS_BOOK_ROUTE_ADD_CONTACT}", data="not json")
    assert resp.status == 400
    assert await resp.text() == "Invalid JSON body"


@pytest.mark.asyncio
async def test_add_contact_success(cli):
    with patch(
        "src.caller_address_book.caller_address_book.add_contact",
        new_callable=AsyncMock,
        return_value="uuid-12345",
    ) as mock_add:
        resp = await cli.post(
            f"/{CALLER_ADDRESS_BOOK_ROUTE_ADD_CONTACT}",
            json={"name": "Alice", "phone_number": "+39334111222"},
        )
        assert resp.status == 201
        data = await resp.json()
        assert data["id"] == "uuid-12345"


@pytest.mark.asyncio
async def test_modify_contact_success(cli):
    with patch(
        "src.caller_address_book.caller_address_book.modify_contact",
        new_callable=AsyncMock,
        return_value=1,
    ) as mock_mod:
        resp = await cli.put(
            f"/{CALLER_ADDRESS_BOOK_ROUTE_MODIFY_CONTACT}/uuid-12345",
            json={"name": "Alice Updated"},
        )
        assert resp.status == 200
        data = await resp.json()
        assert data["updated"] == 1


@pytest.mark.asyncio
async def test_delete_contact_success(cli):
    with patch(
        "src.caller_address_book.caller_address_book.delete_contacts",
        new_callable=AsyncMock,
        return_value=2,
    ) as mock_del:
        resp = await cli.delete(
            f"/{CALLER_ADDRESS_BOOK_ROUTE_DELETE_CONTACT}",
            json={"ids": ["id-1", "id-2"]},
        )
        assert resp.status == 200
        data = await resp.json()
        assert data["deleted"] == 2


@pytest.mark.asyncio
async def test_export_csv_endpoint(cli):
    fake_rows = [
        {
            "id": "1",
            "name": "Alice",
            "surname": "Smith",
            "address": "",
            "zip_code": "",
            "city": "",
            "state": "",
            "country": "",
            "phone_number": "+39333",
            "enabled": True,
            "created_time": "2026-10-06",
            "annotations": "",
            "on_call_availability": [],
        }
    ]
    with patch(
        "src.caller_address_book.caller_address_book.AddressBook.select",
        new_callable=AsyncMock,
        return_value=fake_rows,
    ):
        resp = await cli.get("/contacts_export_csv")
        assert resp.status == 200
        assert "text/csv" in resp.headers["Content-Type"]
        body = await resp.text()
        assert "Alice" in body
        assert "+39333" in body


def test_contact_csv_row_pydantic_validation():
    # Valid row
    valid = ContactCSVRow(
        name="Alice Admin",
        phone_number="+390123456789",
        enabled=True,
    )
    assert valid.name == "Alice Admin"
    assert valid.phone_number == "+390123456789"
    assert valid.enabled is True

    # Empty name should fail
    with pytest.raises(Exception) as exc_info:
        ContactCSVRow(name="   ", phone_number="+390123456789")
    assert "name" in str(exc_info.value)

    # Invalid phone format should fail
    with pytest.raises(Exception) as exc_info:
        ContactCSVRow(name="Bob", phone_number="abc-not-a-number")
    assert "phone number" in str(exc_info.value).lower()


@pytest.mark.asyncio
async def test_post_contacts_import_csv_pydantic_validation(cli):
    csv_content = """name,surname,phone_number,enabled
Valid Contact,Test,+14155552671,true
,No Name,+14155552672,true
Bad Phone,Tester,invalid_phone,true
"""
    with patch("src.caller_address_book.caller_address_book.AddressBook.select") as mock_sel, \
         patch("src.caller_address_book.caller_address_book.add_contact", new_callable=AsyncMock) as mock_add:
        mock_sel.return_value = AsyncMock(return_value=[])()
        mock_add.return_value = "new-uuid"

        resp = await cli.post("/contacts_import_csv", data=csv_content, headers={"Content-Type": "text/csv"})
        assert resp.status == 200
        data = await resp.json()
        assert data["status"] == 200
        assert data["processed_rows"] == 3
        assert data["created"] == 1
        assert data["errors_count"] == 2
        # Verify errors contain human-readable schema validation errors with row numbers
        error_rows = [e["row"] for e in data["errors"]]
        assert 3 in error_rows  # Row 3 (index 3: empty name)
        assert 4 in error_rows  # Row 4 (index 4: invalid phone)


@pytest.mark.asyncio
async def test_get_on_call_contact_with_sms_phone_number(cli):
    with patch(
        "src.caller_address_book.caller_address_book.get_on_call_contact"
    ) as mock_get:
        mock_get.return_value = {
            "phone_number": "1000",
            "sms_phone_number": "+39334111222",
        }
        resp = await cli.get(f"/{CALLER_ADDRESS_BOOK_ROUTE_ON_CALL_CONTACT}")
        assert resp.status == 200
        data = await resp.json()
        assert data == {
            "phone_number": "1000",
            "sms_phone_number": "+39334111222",
        }


def test_contact_csv_row_accepts_sip_extension_and_optional_sms_phone():
    row = ContactCSVRow(
        name="OnCall Operator",
        phone_number="1000",
        sms_phone_number="+39334111222",
        enabled=True,
    )
    assert row.phone_number == "1000"
    assert row.sms_phone_number == "+39334111222"

    sip_only = ContactCSVRow(name="SIP Operator", phone_number="1001")
    assert sip_only.phone_number == "1001"
    assert sip_only.sms_phone_number == ""

    with pytest.raises(Exception) as exc_info:
        ContactCSVRow(name="Bad SMS", phone_number="1000", sms_phone_number="not-a-phone")
    assert "sms phone number" in str(exc_info.value).lower()


@pytest.mark.asyncio
async def test_get_on_call_contacts_sorted_and_serialized(cli):
    from datetime import datetime, timezone

    with patch(
        "src.caller_address_book.caller_address_book.get_on_call_contacts",
        new_callable=AsyncMock,
    ) as mock_get_list:
        mock_get_list.return_value = [
            {
                "id": "c1",
                "name": "Alice",
                "phone_number": "1000",
                "created_time": datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc),
            },
            {
                "id": "c2",
                "name": "Bob",
                "phone_number": "1001",
                "created_time": datetime(2026, 12, 13, 12, 5, tzinfo=timezone.utc),
            },
        ]
        resp = await cli.get(f"/{CALLER_ADDRESS_BOOK_ROUTE_ON_CALL_CONTACTS}")
        assert resp.status == 200
        data = await resp.json()
        assert data["count"] == 2
        assert [c["phone_number"] for c in data["contacts"]] == ["1000", "1001"]
        assert isinstance(data["contacts"][0]["created_time"], str)


@pytest.mark.asyncio
async def test_get_on_call_contacts_empty(cli):
    with patch(
        "src.caller_address_book.caller_address_book.get_on_call_contacts",
        new_callable=AsyncMock,
    ) as mock_get_list:
        mock_get_list.return_value = []
        resp = await cli.get(f"/{CALLER_ADDRESS_BOOK_ROUTE_ON_CALL_CONTACTS}")
        assert resp.status == 200
        assert await resp.json() == {"contacts": [], "count": 0}


def test_phone_lookup_variants():
    from py_phone_caller_utils.py_phone_caller_db.db_address_book import (
        phone_lookup_variants,
    )

    variants = phone_lookup_variants("+39 334-111-222")
    assert "+39334111222" in variants
    assert "0039334111222" in variants
    assert "39334111222" in variants
    assert phone_lookup_variants("1000") == ["1000"]
    assert phone_lookup_variants("12") == []


@pytest.mark.asyncio
async def test_check_phone_and_add_contact_duplicate_warning(cli):
    with patch(
        "src.caller_address_book.caller_address_book.find_contacts_by_phone",
        new_callable=AsyncMock,
    ) as mock_find:
        mock_find.return_value = [
            {"id": "uuid-existing", "name": "Alice Primary", "phone_number": "+39334111222"}
        ]
        resp = await cli.get(
            f"/{CALLER_ADDRESS_BOOK_ROUTE_CHECK_PHONE}?phone=%2B39334111222"
        )
        assert resp.status == 200
        data = await resp.json()
        assert data["duplicate"] is True
        assert data["count"] == 1
        assert data["matches"][0]["name"] == "Alice Primary"

        with patch(
            "src.caller_address_book.caller_address_book.add_contact",
            new_callable=AsyncMock,
            return_value="uuid-new-2",
        ):
            add_resp = await cli.post(
                f"/{CALLER_ADDRESS_BOOK_ROUTE_ADD_CONTACT}",
                json={"name": "Alice Backup", "phone_number": "+39334111222"},
            )
            assert add_resp.status == 201
            add_data = await add_resp.json()
            assert add_data["id"] == "uuid-new-2"
            assert add_data["duplicate_phone_warning"]["matches"][0]["id"] == "uuid-existing"

        mock_find.return_value = []
        with patch(
            "src.caller_address_book.caller_address_book.add_contact",
            new_callable=AsyncMock,
            return_value="uuid-unique",
        ):
            unique_resp = await cli.post(
                f"/{CALLER_ADDRESS_BOOK_ROUTE_ADD_CONTACT}",
                json={"name": "Bob", "phone_number": "+39334999888"},
            )
            assert unique_resp.status == 201
            unique_data = await unique_resp.json()
            assert unique_data == {"id": "uuid-unique"}



