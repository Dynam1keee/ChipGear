"""Run the ChipGear snapshot import with a hidden password prompt and guarded preflight."""

from __future__ import annotations

import getpass
import hashlib
import os
import secrets
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any


ROOT = Path(r"D:\TEST_FOLDER\ChipGear-new")
SNAPSHOT = Path(r"D:\CHIPGEAR_SNAPSHOT\production.sqlite3")
IMPORTER = ROOT / "tools" / "import_sqlite_to_oracle.py"
EXPECTED_SHA256 = "8515d62540429bacc0103685b54287bdc86995f807522f32fc3b8fc2b17931b8"
EXPECTED_USER = "CHIPGEAR_TEST"
EXPECTED_SERVICE = "chipgear_low"
EXPECTED_TABLES = 30
EXPECTED_SEQUENCES = 17
EXPECTED_MIGRATIONS = 33
EXPECTED_CONTENT_TYPES = 26
EXPECTED_PERMISSIONS = 104
EXPECTED_ORACLE_OBJECTS = {
    "INDEX": 74,
    "SEQUENCE": 17,
    "TABLE": 30,
    "LOB": 4,
}
METADATA_TABLES = {
    "DJANGO_MIGRATIONS",
    "DJANGO_CONTENT_TYPE",
    "AUTH_PERMISSION",
}
ENVIRONMENT_KEYS = (
    "DB_ENGINE",
    "ORACLE_USER",
    "ORACLE_DSN",
    "ORACLE_PASSWORD",
    "ORACLE_CONFIG_DIR",
    "ORACLE_WALLET_LOCATION",
    "ORACLE_WALLET_PASSWORD",
    "DJANGO_SETTINGS_MODULE",
)


def verify_snapshot() -> sqlite3.Connection:
    if not SNAPSHOT.is_file():
        raise RuntimeError(f"Snapshot not found: {SNAPSHOT}")

    digest = hashlib.sha256()
    with SNAPSHOT.open("rb") as snapshot_file:
        for chunk in iter(lambda: snapshot_file.read(1024 * 1024), b""):
            digest.update(chunk)
    actual_sha256 = digest.hexdigest()
    print(f"Snapshot SHA256: {actual_sha256}")
    if actual_sha256 != EXPECTED_SHA256:
        raise RuntimeError("Snapshot SHA256 mismatch; stopping before Oracle access.")

    source = sqlite3.connect(
        SNAPSHOT.resolve().as_uri() + "?mode=ro",
        uri=True,
        timeout=30,
    )
    source.execute("PRAGMA query_only = ON")
    integrity = source.execute("PRAGMA integrity_check").fetchall()
    print(f"Snapshot PRAGMA integrity_check: {integrity!r}")
    if integrity != [("ok",)]:
        source.close()
        raise RuntimeError("Snapshot integrity_check failed; stopping.")
    source.close()
    return sqlite3.connect(
        SNAPSHOT.resolve().as_uri() + "?mode=ro",
        uri=True,
        timeout=30,
    )


def set_environment(
    database_password: str,
    wallet_password: str,
) -> dict[str, str | None]:
    original = {key: os.environ.get(key) for key in ENVIRONMENT_KEYS}
    os.environ.update(
        {
            "DB_ENGINE": "oracle",
            "ORACLE_USER": EXPECTED_USER,
            "ORACLE_DSN": EXPECTED_SERVICE,
            "ORACLE_PASSWORD": database_password,
            "ORACLE_CONFIG_DIR": r"D:\CHIPGEAR_WALLET",
            "ORACLE_WALLET_LOCATION": r"D:\CHIPGEAR_WALLET",
            "ORACLE_WALLET_PASSWORD": wallet_password,
            "DJANGO_SETTINGS_MODULE": "site_app.settings",
        }
    )
    return original


def restore_environment(original: dict[str, str | None]) -> None:
    for key, value in original.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def run_command(*args: str) -> None:
    command = [sys.executable, str(ROOT / "manage.py"), *args]
    print(f"\nRunning: python manage.py {' '.join(args)}")
    result = subprocess.run(command, cwd=ROOT, check=False)
    if result.returncode:
        raise RuntimeError(
            f"manage.py {' '.join(args)} failed with exit code {result.returncode}"
        )


def run_importer(*args: str) -> None:
    command = [sys.executable, str(IMPORTER), *args]
    print(f"\nRunning importer CLI: {' '.join(command[1:])}")
    result = subprocess.run(command, cwd=ROOT, check=False)
    if result.returncode:
        raise RuntimeError(
            f"Importer CLI failed with exit code {result.returncode}; "
            "no automatic retry will be attempted."
        )


def verify_target_preflight(connection: Any) -> None:
    if connection.vendor != "oracle":
        raise RuntimeError("Django did not select the Oracle backend.")
    connection.ensure_connection()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT USER, SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA'), "
            "SYS_CONTEXT('USERENV', 'SERVICE_NAME') FROM DUAL"
        )
        user, current_schema, service = cursor.fetchone()
        if str(user).upper() != EXPECTED_USER or str(current_schema).upper() != EXPECTED_USER:
            raise RuntimeError(
                f"Connected user/schema is {user}/{current_schema}; expected "
                f"{EXPECTED_USER}/{EXPECTED_USER}."
            )
        if EXPECTED_SERVICE.lower() not in str(service).lower():
            raise RuntimeError(f"Unexpected Oracle service: {service}")
        print(f"Oracle target verified: {user}/{current_schema} on {service}")

        cursor.execute("SELECT table_name FROM user_tables ORDER BY table_name")
        tables = [str(row[0]).upper() for row in cursor.fetchall()]
        cursor.execute("SELECT COUNT(*) FROM user_sequences")
        sequence_count = int(cursor.fetchone()[0])
        cursor.execute("SELECT COUNT(*) FROM django_migrations")
        migration_count = int(cursor.fetchone()[0])
        cursor.execute("SELECT COUNT(*) FROM django_content_type")
        content_type_count = int(cursor.fetchone()[0])
        cursor.execute("SELECT COUNT(*) FROM auth_permission")
        permission_count = int(cursor.fetchone()[0])
        cursor.execute(
            "SELECT object_type, COUNT(*) FROM user_objects GROUP BY object_type"
        )
        object_counts = {
            str(object_type): int(count)
            for object_type, count in cursor.fetchall()
        }

        observed = (
            len(tables),
            sequence_count,
            migration_count,
            content_type_count,
            permission_count,
        )
        expected = (
            EXPECTED_TABLES,
            EXPECTED_SEQUENCES,
            EXPECTED_MIGRATIONS,
            EXPECTED_CONTENT_TYPES,
            EXPECTED_PERMISSIONS,
        )
        print(
            "Preflight counts: "
            f"tables={observed[0]}, sequences={observed[1]}, "
            f"migrations={observed[2]}, content_types={observed[3]}, "
            f"permissions={observed[4]}"
        )
        if observed != expected:
            raise RuntimeError(
                f"Target schema counts differ from the expected migrated schema: "
                f"observed={observed}, expected={expected}."
            )
        if object_counts != EXPECTED_ORACLE_OBJECTS:
            raise RuntimeError(
                f"Oracle object counts differ from the migrated baseline: "
                f"observed={object_counts}, expected={EXPECTED_ORACLE_OBJECTS}."
            )
        print(f"Oracle object counts: {object_counts}")

        business_counts = {}
        for table in tables:
            if table in METADATA_TABLES:
                continue
            cursor.execute(f'SELECT COUNT(*) FROM "{table}"')
            count = int(cursor.fetchone()[0])
            if count:
                business_counts[table] = count
        if business_counts:
            details = ", ".join(
                f"{table}={count}" for table, count in sorted(business_counts.items())
            )
            raise RuntimeError(
                f"Business tables are not empty; stopping before import: {details}"
            )

        cursor.execute("SELECT COUNT(*) FROM user_tab_identity_cols")
        identity_count = int(cursor.fetchone()[0])
        print(f"Identity columns available in Oracle metadata: {identity_count}")

    print("Preflight passed: all non-metadata target tables are empty.")


def verify_admin_log(connection: Any, source: sqlite3.Connection) -> None:
    source_rows = source.execute(
        "SELECT l.id, l.content_type_id, ct.app_label, ct.model "
        "FROM django_admin_log AS l "
        "JOIN django_content_type AS ct ON ct.id = l.content_type_id "
        "ORDER BY l.id"
    ).fetchall()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT l.id, l.content_type_id, ct.app_label, ct.model "
            "FROM django_admin_log l "
            "LEFT JOIN django_content_type ct ON ct.id = l.content_type_id "
            "ORDER BY l.id"
        )
        target_rows = cursor.fetchall()

    if len(source_rows) != 3 or len(target_rows) != len(source_rows):
        raise RuntimeError(
            f"Expected 3 admin log rows; source={len(source_rows)}, "
            f"target={len(target_rows)}."
        )
    if any(str(row[2]).lower() != "users" or str(row[3]).lower() != "user" for row in target_rows):
        raise RuntimeError("An imported admin log does not reference users.user.")
    if [int(row[0]) for row in source_rows] != [int(row[0]) for row in target_rows]:
        raise RuntimeError("Admin log primary keys differ from the snapshot.")

    print("Admin log ContentType remapping:")
    for source_row, target_row in zip(source_rows, target_rows):
        print(
            f"  log_id={source_row[0]} source_content_type_id={source_row[1]} "
            f"target_content_type_id={target_row[1]} "
            f"natural_key={target_row[2]}.{target_row[3]}"
        )


def verify_identity_high_water(
    connection: Any,
    source: sqlite3.Connection,
) -> int:
    from django.db.models import AutoField, BigAutoField, SmallAutoField

    from tools.import_sqlite_to_oracle import select_import_models

    identity_models = [
        model
        for model in select_import_models()
        if isinstance(model._meta.pk, (AutoField, BigAutoField, SmallAutoField))
    ]
    source_tables = {
        str(row[0]).lower(): str(row[0])
        for row in source.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    try:
        sqlite_sequences = {
            str(name).lower(): int(value)
            for name, value in source.execute(
                "SELECT name, seq FROM sqlite_sequence"
            ).fetchall()
        }
    except sqlite3.OperationalError:
        sqlite_sequences = {}

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT i.table_name, i.column_name, i.sequence_name, s.last_number "
            "FROM user_tab_identity_cols i "
            "LEFT JOIN user_sequences s ON s.sequence_name = i.sequence_name"
        )
        identity_rows = {
            (str(table).upper(), str(column).upper()): (
                str(sequence),
                int(last_number) if last_number is not None else None,
            )
            for table, column, sequence, last_number in cursor.fetchall()
        }

    checked = 0
    next_values = []
    for model in identity_models:
        table_name = model._meta.db_table
        column_name = model._meta.pk.column
        key = (table_name.upper(), column_name.upper())
        if key not in identity_rows:
            raise RuntimeError(
                f"Identity metadata missing after synchronization for "
                f"{table_name}.{column_name}."
            )
        sequence_name, oracle_last_number = identity_rows[key]
        if oracle_last_number is None:
            raise RuntimeError(f"Identity sequence metadata missing for {sequence_name}.")

        source_table = source_tables.get(table_name.lower())
        if source_table is None:
            raise RuntimeError(f"Snapshot table {table_name} is missing.")
        quoted_table = '"' + source_table.replace('"', '""') + '"'
        source_columns = source.execute(
            f"PRAGMA table_info({quoted_table})"
        ).fetchall()
        source_pk_name = next(
            (
                str(column[1])
                for column in source_columns
                if str(column[1]).lower() == column_name.lower()
            ),
            None,
        )
        if source_pk_name is None:
            raise RuntimeError(
                f"Snapshot PK column {column_name} is missing from {source_table}."
            )
        quoted_column = '"' + source_pk_name.replace('"', '""') + '"'
        source_max_value = source.execute(
            f"SELECT MAX({quoted_column}) FROM {quoted_table}"
        ).fetchone()[0]
        source_max = int(source_max_value) if source_max_value is not None else 0
        sqlite_high_water = sqlite_sequences.get(table_name.lower(), 0)
        minimum_high_water = max(source_max, sqlite_high_water)
        if oracle_last_number <= minimum_high_water:
            raise RuntimeError(
                f"Oracle identity {table_name}.{column_name} is not above source "
                f"high-water {minimum_high_water}: LAST_NUMBER={oracle_last_number}."
            )
        next_values.append(minimum_high_water + 1)
        checked += 1
        print(
            f"  {table_name}.{column_name}: source_high_water={minimum_high_water}, "
            f"Oracle_SEQUENCE_LAST_NUMBER={oracle_last_number}"
        )

    if not next_values:
        raise RuntimeError("No imported identity columns were available to verify.")
    next_value = max(next_values)
    print(f"Identity high-water verified for {checked} imported identity columns.")
    return next_value


def verify_identity_generation(connection: Any, start_value: int) -> None:
    table_name = "CG_IDPROBE_" + secrets.token_hex(4).upper()
    quoted_table = f'"{table_name}"'
    print(f"Identity generation probe table: {table_name}")

    with connection.cursor() as cursor:
        cursor.execute(
            f"CREATE TABLE {quoted_table} "
            "(id NUMBER GENERATED BY DEFAULT ON NULL AS IDENTITY "
            f"(START WITH {start_value} INCREMENT BY 1))"
        )
        cursor.execute(f"INSERT INTO {quoted_table} (id) VALUES (NULL)")
        cursor.execute(f"SELECT id FROM {quoted_table}")
        row = cursor.fetchone()
        if row is None:
            raise RuntimeError(
                f"Identity probe {table_name} inserted no row; left for inspection."
            )
        generated_id = int(row[0])
        if generated_id < start_value:
            raise RuntimeError(
                f"Identity probe {table_name} generated {generated_id}, "
                f"below expected start {start_value}; left for inspection."
            )
        cursor.execute(f"DROP TABLE {quoted_table} PURGE")
        cursor.execute(
            "SELECT COUNT(*) FROM user_tables WHERE table_name = %s",
            [table_name],
        )
        still_exists = int(cursor.fetchone()[0])

    if still_exists:
        raise RuntimeError(
            f"Identity probe {table_name} still exists after cleanup."
        )
    print(
        f"Identity generation probe passed: generated_id={generated_id}, "
        f"start_value={start_value}; temporary table removed."
    )


def verify_post_import_metadata(connection: Any) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM user_tables")
        table_count = int(cursor.fetchone()[0])
        cursor.execute("SELECT COUNT(*) FROM user_sequences")
        sequence_count = int(cursor.fetchone()[0])
        cursor.execute(
            "SELECT object_type, COUNT(*) FROM user_objects GROUP BY object_type"
        )
        object_counts = {
            str(object_type): int(count)
            for object_type, count in cursor.fetchall()
        }
        cursor.execute("SELECT COUNT(*) FROM django_migrations")
        migration_count = int(cursor.fetchone()[0])
        cursor.execute("SELECT COUNT(*) FROM django_content_type")
        content_type_count = int(cursor.fetchone()[0])
        cursor.execute("SELECT COUNT(*) FROM auth_permission")
        permission_count = int(cursor.fetchone()[0])

    observed_objects = (table_count, sequence_count, object_counts)
    expected_objects = (
        EXPECTED_TABLES,
        EXPECTED_SEQUENCES,
        EXPECTED_ORACLE_OBJECTS,
    )
    if observed_objects != expected_objects:
        raise RuntimeError(
            f"Post-import Oracle objects differ from baseline: "
            f"observed={observed_objects}, expected={expected_objects}."
        )
    if (
        migration_count != EXPECTED_MIGRATIONS
        or content_type_count != EXPECTED_CONTENT_TYPES
        or permission_count != EXPECTED_PERMISSIONS
    ):
        raise RuntimeError(
            "Django metadata counts changed unexpectedly after import: "
            f"migrations={migration_count}, content_types={content_type_count}, "
            f"permissions={permission_count}."
        )
    print(
        "Post-import metadata/object baseline unchanged: "
        f"tables={table_count}, sequences={sequence_count}, "
        f"migrations={migration_count}, content_types={content_type_count}, "
        f"permissions={permission_count}."
    )


def main() -> int:
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        print("Run from an interactive terminal; password input must be hidden.", file=sys.stderr)
        return 2
    if not ROOT.is_dir() or not IMPORTER.is_file():
        print(f"Project or importer not found under {ROOT}.", file=sys.stderr)
        return 2

    source = verify_snapshot()
    database_password = getpass.getpass("Password for CHIPGEAR_TEST: ")
    if not database_password:
        source.close()
        print("Database password is required.", file=sys.stderr)
        return 2
    wallet_password = getpass.getpass(
        "Wallet password (leave blank for auto-login wallet): "
    )

    original_environment = set_environment(database_password, wallet_password)
    connections = None
    try:
        sys.path.insert(0, str(ROOT))
        import django

        django.setup()
        from django.db import connections as django_connections

        connections = django_connections
        target = connections["default"]
        verify_target_preflight(target)
        run_command("migrate", "--check")
        run_command("check", "--database", "default")

        run_importer(
            "--source-snapshot",
            str(SNAPSHOT),
            "--confirm-target-schema",
            EXPECTED_USER,
            "--confirm-target-service",
            EXPECTED_SERVICE,
        )
        print("\nImport CLI completed successfully; running the separate identity-only verification.")
        run_importer(
            "--source-snapshot",
            str(SNAPSHOT),
            "--confirm-target-schema",
            EXPECTED_USER,
            "--confirm-target-service",
            EXPECTED_SERVICE,
            "--sync-identities-only",
        )

        target.close()
        target.ensure_connection()
        verify_admin_log(target, source)
        next_value = verify_identity_high_water(target, source)
        verify_identity_generation(target, next_value)
        verify_post_import_metadata(target)
        print("\nPost-import checks passed.")
        return 0
    except Exception as exc:
        message = str(exc)
        for secret in (database_password, wallet_password):
            if secret:
                message = message.replace(secret, "<redacted>")
        print(f"\nSTOPPED: {type(exc).__name__}: {message}", file=sys.stderr)
        return 1
    finally:
        try:
            if connections is not None:
                connections.close_all()
        finally:
            try:
                source.close()
            finally:
                restore_environment(original_environment)
                database_password = ""
                wallet_password = ""


if __name__ == "__main__":
    raise SystemExit(main())
