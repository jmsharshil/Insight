from django.db import migrations


def fix_legacy_credit_otp_required_column(apps, schema_editor):
    """
    The reverted migration 0002_credit_reports_v3_1 left a NOT NULL column
    `credit_otp_required` (with no DB default) on `schofee_finance_participants`
    in PostgreSQL. Make it nullable with DEFAULT FALSE so inserts succeed
    without losing any legacy data. Safe no-op on fresh databases or SQLite.
    """
    if schema_editor.connection.vendor != "postgresql":
        return

    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT 1
            FROM information_schema.columns
            WHERE table_name = 'schofee_finance_participants'
              AND column_name = 'credit_otp_required';
            """
        )
        if cursor.fetchone():
            cursor.execute(
                """
                ALTER TABLE schofee_finance_participants
                ALTER COLUMN credit_otp_required SET DEFAULT FALSE,
                ALTER COLUMN credit_otp_required DROP NOT NULL;
                """
            )


class Migration(migrations.Migration):

    dependencies = [
        ("schofee_finance", "0003_financeapplication_rejection_notified_at_and_more"),
    ]

    operations = [
        migrations.RunPython(
            fix_legacy_credit_otp_required_column,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
