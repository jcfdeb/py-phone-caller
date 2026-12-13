from piccolo.apps.migrations.auto.migration_manager import MigrationManager

from py_phone_caller_utils.py_phone_caller_db.piccolo_conf import DB


ID = "2026-12-13T14:00:00:000000"
VERSION = "1.28.0"
DESCRIPTION = "Add call_flow, escalated, and escalated_to columns to calls and call_flow to scheduled_calls"


async def add_call_flow_and_escalation_columns():
    await DB.run_ddl(
        """
        ALTER TABLE calls
            ADD COLUMN IF NOT EXISTS call_flow VARCHAR(16) NOT NULL DEFAULT 'basic',
            ADD COLUMN IF NOT EXISTS escalated BOOLEAN NOT NULL DEFAULT FALSE,
            ADD COLUMN IF NOT EXISTS escalated_to VARCHAR(64) NOT NULL DEFAULT '';
        """
    )
    await DB.run_ddl(
        """
        ALTER TABLE scheduled_calls
            ADD COLUMN IF NOT EXISTS call_flow VARCHAR(16) NOT NULL DEFAULT 'basic';
        """
    )
    await DB.run_ddl(
        "CREATE INDEX IF NOT EXISTS idx_address_book_phone_number ON address_book (phone_number);"
    )


async def forwards():
    manager = MigrationManager(
        migration_id=ID,
        app_name="py_phone_caller_piccolo_app",
        description=DESCRIPTION,
    )

    manager.raw.append(add_call_flow_and_escalation_columns)

    return manager
