from piccolo.apps.migrations.auto.migration_manager import MigrationManager

from py_phone_caller_utils.py_phone_caller_db.piccolo_conf import DB


ID = "2026-12-21T10:30:00:000000"
VERSION = "1.28.0"
DESCRIPTION = "Add dialplan_lang to calls and scheduled_calls and asterisk_channels JSONB with GIN index to calls"


async def add_dialplan_lang_and_asterisk_channels():
    await DB.run_ddl(
        """
        ALTER TABLE calls
            ADD COLUMN IF NOT EXISTS dialplan_lang VARCHAR(16) NOT NULL DEFAULT '',
            ADD COLUMN IF NOT EXISTS asterisk_channels JSONB NOT NULL DEFAULT '[]'::jsonb;
        """
    )
    await DB.run_ddl(
        """
        UPDATE calls
        SET asterisk_channels = jsonb_build_array(asterisk_chan)
        WHERE asterisk_chan IS NOT NULL
          AND asterisk_chan <> ''
          AND asterisk_channels = '[]'::jsonb;
        """
    )
    await DB.run_ddl(
        "CREATE INDEX IF NOT EXISTS idx_calls_asterisk_channels ON calls USING GIN (asterisk_channels);"
    )
    await DB.run_ddl(
        """
        ALTER TABLE scheduled_calls
            ADD COLUMN IF NOT EXISTS dialplan_lang VARCHAR(16) NOT NULL DEFAULT '';
        """
    )


async def forwards():
    manager = MigrationManager(
        migration_id=ID,
        app_name="py_phone_caller_piccolo_app",
        description=DESCRIPTION,
    )

    manager.raw.append(add_dialplan_lang_and_asterisk_channels)

    return manager
