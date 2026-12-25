"""Safely migrate a fresh CHIPGEAR_TEST schema using an interactive password prompt."""

from __future__ import annotations

import getpass
import os
import subprocess
import sys
from pathlib import Path
from typing import Any


REPO_ROOT = Path(r"D:\TEST_FOLDER\ChipGear-new")
MANAGE_PY = REPO_ROOT / "manage.py"
EXPECTED_USER = "CHIPGEAR_TEST"
EXPECTED_SERVICE = "chipgear_low"
WALLET_PATH = Path(r"D:\CHIPGEAR_WALLET")
EXPECTED_MIGRATION_ROWS = 33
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


def _set_temporary_environment(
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
            "ORACLE_CONFIG_DIR": str(WALLET_PATH),
            "ORACLE_WALLET_LOCATION": str(WALLET_PATH),
            "ORACLE_WALLET_PASSWORD": wallet_password,
            "DJANGO_SETTINGS_MODULE": "site_app.settings",
        }
    )
    return original


def _restore_environment(original: dict[str, str | None]) -> None:
    for key, value in original.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def _run_management_command(*args: str) -> None:
    command = [sys.executable, str(MANAGE_PY), *args]
    print(f"\nRunning: python manage.py {' '.join(args)}")
    completed = subprocess.run(command, cwd=REPO_ROOT, check=False)
    if completed.returncode:
        raise RuntimeError(
            f"manage.py {' '.join(args)} failed with exit code "
            f"{completed.returncode}"
        )


def _schema_is_empty(connection: Any) -> bool:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT object_name, object_type "
            "FROM user_objects ORDER BY object_type, object_name"
        )
        objects = cursor.fetchall()
        cursor.execute(
            "SELECT object_name, original_name, type "
            "FROM user_recyclebin ORDER BY object_name"
        )
        recycle_bin = cursor.fetchall()
        cursor.execute("SELECT COUNT(*) FROM user_tables")
        table_count = int(cursor.fetchone()[0])
        cursor.execute("SELECT COUNT(*) FROM user_sequences")
        sequence_count = int(cursor.fetchone()[0])

    if objects or recycle_bin or table_count or sequence_count:
        print("Schema is not empty; stopping without deleting anything.")
        for object_name, object_type in objects:
            print(f"  USER_OBJECTS: {object_type} {object_name}")
        for object_name, original_name, object_type in recycle_bin:
            print(
                f"  USER_RECYCLEBIN: {object_type} "
                f"{object_name} (original={original_name})"
            )
        print(f"  Tables: {table_count}; sequences: {sequence_count}")
        return False

    print("Pre-migration schema check: no objects, tables, sequences, or recycle-bin entries.")
    return True


def _verify_connection(connection: Any) -> None:
    if connection.vendor != "oracle":
        raise RuntimeError("Django did not select the Oracle database backend.")

    connection.ensure_connection()
    with connection.cursor() as cursor:
        cursor.execute("SELECT USER FROM DUAL")
        actual_user = str(cursor.fetchone()[0]).upper()
        if actual_user != EXPECTED_USER:
            raise RuntimeError(
                f"Connected as {actual_user}, expected {EXPECTED_USER}; stopping."
            )

        cursor.execute("SELECT 1 FROM DUAL")
        if int(cursor.fetchone()[0]) != 1:
            raise RuntimeError("SELECT 1 FROM DUAL returned an unexpected value.")

        cursor.execute(
            "SELECT SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA'), "
            "SYS_CONTEXT('USERENV', 'SERVICE_NAME') FROM DUAL"
        )
        current_schema, service_name = cursor.fetchone()

    if str(current_schema).upper() != EXPECTED_USER:
        raise RuntimeError(
            f"Current schema is {current_schema}, expected {EXPECTED_USER}; stopping."
        )
    if EXPECTED_SERVICE.lower() not in str(service_name).lower():
        raise RuntimeError(
            f"Connected service does not match {EXPECTED_SERVICE}; stopping."
        )

    print(f"Connection verified: USER={actual_user}, schema={current_schema}.")
    print("SELECT 1 FROM DUAL: passed.")
    print(f"Service verified: {service_name}.")


def _post_migration_report(connection: Any) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT table_name FROM user_tables ORDER BY table_name")
        tables = [str(row[0]).upper() for row in cursor.fetchall()]
        cursor.execute("SELECT COUNT(*) FROM user_sequences")
        sequence_count = int(cursor.fetchone()[0])
        cursor.execute("SELECT object_type, COUNT(*) FROM user_objects GROUP BY object_type")
        object_counts = {str(kind): int(count) for kind, count in cursor.fetchall()}

        metadata_counts = {}
        for table in sorted(METADATA_TABLES):
            if table not in tables:
                raise RuntimeError(f"Expected metadata table {table} is missing.")
            cursor.execute(f'SELECT COUNT(*) FROM "{table}"')
            metadata_counts[table] = int(cursor.fetchone()[0])

        business_counts = {}
        for table in tables:
            if table in METADATA_TABLES:
                continue
            cursor.execute(f'SELECT COUNT(*) FROM "{table}"')
            count = int(cursor.fetchone()[0])
            if count:
                business_counts[table] = count

    print("\nPost-migration schema report:")
    print(f"  Tables: {len(tables)}")
    print(f"  Sequences: {sequence_count}")
    print(f"  Oracle object counts: {object_counts}")
    print(f"  django_migrations rows: {metadata_counts['DJANGO_MIGRATIONS']}")
    print(f"  django_content_type rows: {metadata_counts['DJANGO_CONTENT_TYPE']}")
    print(f"  auth_permission rows: {metadata_counts['AUTH_PERMISSION']}")

    if metadata_counts["DJANGO_MIGRATIONS"] != EXPECTED_MIGRATION_ROWS:
        raise RuntimeError(
            f"Expected {EXPECTED_MIGRATION_ROWS} migration rows, found "
            f"{metadata_counts['DJANGO_MIGRATIONS']}."
        )
    if business_counts:
        details = ", ".join(
            f"{table}={count}" for table, count in sorted(business_counts.items())
        )
        raise RuntimeError(f"Business tables are not empty: {details}")

    print("Business and non-metadata tables: empty.")
    print("No production snapshot or importer was used.")


def main() -> int:
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        print(
            "Run this script from an interactive terminal so getpass can hide input.",
            file=sys.stderr,
        )
        return 2
    if not MANAGE_PY.is_file():
        print(f"Project manage.py not found: {MANAGE_PY}", file=sys.stderr)
        return 2
    virtualenv = (REPO_ROOT / ".venv312-django61").resolve()
    if not virtualenv.is_dir():
        print("Expected project virtual environment was not found.", file=sys.stderr)
        return 2
    if virtualenv not in Path(sys.executable).resolve().parents:
        print(
            "Run this script with the project's .venv312-django61 Python interpreter.",
            file=sys.stderr,
        )
        return 2

    database_password = getpass.getpass("Password for CHIPGEAR_TEST: ")
    if not database_password:
        print("A database password is required; stopping.", file=sys.stderr)
        return 2
    wallet_password = getpass.getpass(
        "Wallet password (leave blank for auto-login wallet): "
    )

    original_environment = _set_temporary_environment(
        database_password, wallet_password
    )
    connections = None
    try:
        sys.path.insert(0, str(REPO_ROOT))
        import django

        django.setup()
        from django.db import connections as django_connections

        connections = django_connections
        connection = connections["default"]
        _verify_connection(connection)
        if not _schema_is_empty(connection):
            return 3

        _run_management_command("migrate", "--noinput")
        _run_management_command("migrate", "--check")
        _run_management_command("check", "--database", "default")

        connection.close()
        connection.ensure_connection()
        _post_migration_report(connection)
        print("\nAll migration checks passed.")
        return 0
    except Exception as exc:
        message = str(exc)
        for secret in (database_password, wallet_password):
            if secret:
                message = message.replace(secret, "<redacted>")
        print(f"\nStopped: {type(exc).__name__}: {message}", file=sys.stderr)
        return 1
    finally:
        try:
            if connections is not None:
                connections.close_all()
        finally:
            _restore_environment(original_environment)
            database_password = ""
            wallet_password = ""


if __name__ == "__main__":
    raise SystemExit(main())
