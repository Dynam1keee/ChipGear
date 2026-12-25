"""Import an explicit, read-only SQLite snapshot into the configured Oracle schema.

Run from the repository root with:
    python tools/import_sqlite_to_oracle.py --source-snapshot PATH \
        --confirm-target-schema CHIPGEAR_APP --confirm-target-service chipgear_low

The target application must be stopped while importing, and for the entire time
--sync-identities-only is used for recovery afterwards.

--sync-identities-only is RECOVERY-ONLY: use it only to finish identity
synchronization after a previous run reported "Data transaction committed, but
identity synchronization failed", using the exact same --source-snapshot and
target. It is not a general re-sync or maintenance command. It refuses to run
unless every already-imported row still matches the snapshot exactly, which is
only guaranteed while the application has stayed stopped and nothing else has
written to the imported tables since that commit; if anything else wrote to
them in the meantime, this mode will fail safely rather than silently
realign identities to a changed table.
"""

from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
IMPORT_APP_LABELS = frozenset({"admin", "auth", "builder", "carts", "goods", "orders", "users"})
EXCLUDED_MODEL_LABELS = frozenset(
    {
        "auth.permission",
        "contenttypes.contenttype",
        "sessions.session",
    }
)
EXCLUDED_TABLES = frozenset(
    {
        "auth_permission",
        "django_content_type",
        "django_migrations",
        "django_session",
    }
)
SQLITE_TARGET_VENDOR = "sqlite"


class ImporterError(Exception):
    """A validation or safe-operation failure in the importer."""


class TargetNotEmptyError(ImporterError):
    """Raised when a normal import would write into populated target tables."""


@dataclass(frozen=True)
class TableSnapshot:
    model: Any
    fields: tuple[Any, ...]
    rows: tuple[tuple[Any, ...], ...]
    primary_keys: frozenset[Any]
    max_primary_key: int | None
    sqlite_sequence: int | None


@dataclass(frozen=True)
class ExternalIdMaps:
    content_type_ids: dict[int, int]
    permission_ids: dict[int, int]


@dataclass(frozen=True)
class IdentityMetadata:
    generation_type: str
    sequence_name: str
    increment_by: int
    min_value: int
    max_value: int
    cycle_flag: str
    order_flag: str
    cache_size: int
    last_number: int
    scale_flag: str
    extend_flag: str
    sharded_flag: str
    session_flag: str
    keep_value: str


def _quote_sqlite_identifier(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _datetime_value(value: Any, context: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        iso_value = value[:-1] + "+00:00" if value.endswith("Z") else value
        try:
            parsed = datetime.fromisoformat(iso_value)
        except ValueError as exc:
            raise ImporterError(f"Invalid datetime in {context}") from exc
    else:
        raise ImporterError(f"Unsupported datetime value in {context}")

    if parsed.tzinfo is not None and parsed.utcoffset() is not None:
        raise ImporterError(
            f"Timezone-aware datetime in {context}; no timezone conversion policy is configured"
        )
    return parsed


def _date_value(value: Any, context: str) -> date:
    if isinstance(value, datetime):
        raise ImporterError(f"Datetime found in DateField {context}")
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise ImporterError(f"Invalid date in {context}") from exc
    raise ImporterError(f"Unsupported date value in {context}")


def _time_value(value: Any, context: str) -> time:
    if isinstance(value, time):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = time.fromisoformat(value)
        except ValueError as exc:
            raise ImporterError(f"Invalid time in {context}") from exc
    else:
        raise ImporterError(f"Unsupported time value in {context}")
    if parsed.tzinfo is not None and parsed.utcoffset() is not None:
        raise ImporterError(f"Timezone-aware time in {context} is not supported")
    return parsed


def _decimal_value(field: Any, value: Any, context: str, target_vendor: str) -> Any:
    try:
        decimal_value = value if isinstance(value, Decimal) else Decimal(str(value))
        if not decimal_value.is_finite():
            raise InvalidOperation
        quantum = Decimal(1).scaleb(-field.decimal_places)
        normalized = decimal_value.quantize(quantum)
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ImporterError(f"Invalid DecimalField value in {context}") from exc

    if normalized != decimal_value:
        raise ImporterError(
            f"DecimalField value exceeds scale {field.decimal_places} in {context}"
        )
    integer_digits = max(normalized.copy_abs().adjusted() + 1, 0) if normalized else 0
    if integer_digits + field.decimal_places > field.max_digits:
        raise ImporterError(
            f"DecimalField value exceeds precision {field.max_digits} in {context}"
        )

    # SQLite's DB-API does not bind Decimal; Oracle's driver does.
    return str(normalized) if target_vendor == SQLITE_TARGET_VENDOR else normalized


def _is_text_field(field: Any) -> bool:
    from django.db import models
    from django.db.models.fields.files import FileField

    return isinstance(field, (models.CharField, models.TextField, FileField))


def _prepare_value(field: Any, value: Any, context: str, target_vendor: str) -> Any:
    from django.db import models

    if value is None:
        if not field.null and not field.primary_key:
            raise ImporterError(f"NULL in non-null field {context}")
        return None

    if isinstance(field, models.DateTimeField):
        return _datetime_value(value, context)
    if isinstance(field, models.DateField):
        return _date_value(value, context)
    if isinstance(field, models.TimeField):
        return _time_value(value, context)
    if isinstance(field, models.DecimalField):
        return _decimal_value(field, value, context, target_vendor)
    if isinstance(field, models.BooleanField):
        if value not in (0, 1, False, True):
            raise ImporterError(f"Invalid BooleanField value in {context}")
        return int(bool(value))
    if _is_text_field(field):
        if not isinstance(value, str):
            raise ImporterError(f"Non-text value in string field {context}")
        if value == "":
            if target_vendor == "oracle":
                return value
            if field.null:
                return None
            raise ImporterError(
                f"Empty string in non-null field {context}; Oracle stores it as NULL"
            )
        return value
    if isinstance(value, memoryview):
        return value.tobytes()
    return value


def select_import_models() -> list[Any]:
    """Return all project data models and auth/admin relation tables, excluding seeded metadata."""
    from django.apps import apps

    selected = []
    for model in apps.get_models(include_auto_created=True):
        opts = model._meta
        label = opts.label_lower
        if label in EXCLUDED_MODEL_LABELS or opts.db_table.lower() in EXCLUDED_TABLES:
            continue
        if opts.proxy or opts.abstract or not opts.managed or opts.swapped:
            continue

        if opts.auto_created:
            creator = opts.auto_created
            include = (
                isinstance(creator, type)
                and creator._meta.app_label in IMPORT_APP_LABELS
                and creator._meta.swapped is None
            )
        else:
            include = opts.app_label in IMPORT_APP_LABELS

        if include:
            selected.append(model)

    if not selected:
        raise ImporterError("No importable Django models were found")
    return order_models(selected)


def order_models(models_to_import: list[Any]) -> list[Any]:
    """Topologically order imported tables by their concrete foreign-key dependencies."""
    selected = set(models_to_import)
    dependencies: dict[Any, set[Any]] = {model: set() for model in selected}

    for model in selected:
        for field in model._meta.local_concrete_fields:
            if not field.is_relation or field.remote_field is None:
                continue
            related_model = field.remote_field.model
            if related_model in selected and related_model is not model:
                dependencies[model].add(related_model)

    ordered = []
    ready = sorted(
        (model for model, deps in dependencies.items() if not deps),
        key=lambda model: model._meta.label_lower,
    )
    while ready:
        model = ready.pop(0)
        ordered.append(model)
        for candidate in sorted(dependencies, key=lambda item: item._meta.label_lower):
            if model in dependencies[candidate]:
                dependencies[candidate].remove(model)
                if not dependencies[candidate] and candidate not in ordered and candidate not in ready:
                    ready.append(candidate)
        ready.sort(key=lambda item: item._meta.label_lower)

    if len(ordered) != len(selected):
        remaining = sorted(
            model._meta.label_lower
            for model, deps in dependencies.items()
            if deps
        )
        raise ImporterError("Cyclic import dependencies: " + ", ".join(remaining))
    return ordered


def load_snapshot(
    source_path: str | Path,
    models_to_import: list[Any],
    target_vendor: str,
) -> dict[Any, TableSnapshot]:
    """Read all selected rows from a SQLite database opened in read-only mode."""
    path = Path(source_path).expanduser()
    if not path.is_file():
        raise ImporterError(f"SQLite snapshot does not exist: {path}")

    uri = path.resolve().as_uri() + "?mode=ro"
    try:
        source = sqlite3.connect(uri, uri=True, timeout=30)
    except sqlite3.Error as exc:
        raise ImporterError(f"Could not open SQLite snapshot read-only: {exc}") from exc

    snapshots = {}
    try:
        source.row_factory = sqlite3.Row
        source.execute("PRAGMA query_only = ON")
        source_tables = {
            row[0]
            for row in source.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        missing_tables = [
            model._meta.db_table
            for model in models_to_import
            if model._meta.db_table not in source_tables
        ]
        if missing_tables:
            raise ImporterError(
                "Snapshot is missing required tables: " + ", ".join(sorted(missing_tables))
            )

        sqlite_sequences = {}
        if "sqlite_sequence" in source_tables:
            sqlite_sequences = {
                row["name"]: int(row["seq"])
                for row in source.execute("SELECT name, seq FROM sqlite_sequence")
                if row["seq"] is not None
            }

        for model in models_to_import:
            table = model._meta.db_table
            fields = tuple(model._meta.local_concrete_fields)
            if not fields or model._meta.pk not in fields:
                raise ImporterError(f"Unsupported model primary key layout: {model._meta.label}")

            columns = ", ".join(_quote_sqlite_identifier(field.column) for field in fields)
            quoted_table = _quote_sqlite_identifier(table)
            pk_column = _quote_sqlite_identifier(model._meta.pk.column)
            query = f"SELECT {columns} FROM {quoted_table} ORDER BY {pk_column}"
            raw_rows = source.execute(query).fetchall()
            prepared_rows = []
            primary_keys = set()

            for raw_row in raw_rows:
                raw_pk = raw_row[model._meta.pk.column]
                converted = tuple(
                    _prepare_value(
                        field,
                        raw_row[field.column],
                        f"{table}.{field.column} (pk={raw_pk})",
                        target_vendor,
                    )
                    for field in fields
                )
                pk_index = fields.index(model._meta.pk)
                primary_key = converted[pk_index]
                if primary_key is None:
                    raise ImporterError(f"Missing explicit primary key in {table}")
                if primary_key in primary_keys:
                    raise ImporterError(f"Duplicate primary key in snapshot table {table}")
                primary_keys.add(primary_key)
                prepared_rows.append(converted)

            from django.db.models import AutoField, BigAutoField, SmallAutoField

            if isinstance(model._meta.pk, (AutoField, BigAutoField, SmallAutoField)):
                max_pk = max((int(value) for value in primary_keys), default=None)
            else:
                max_pk = None

            snapshots[model] = TableSnapshot(
                model=model,
                fields=fields,
                rows=tuple(prepared_rows),
                primary_keys=frozenset(primary_keys),
                max_primary_key=max_pk,
                sqlite_sequence=sqlite_sequences.get(table),
            )
    except sqlite3.Error as exc:
        raise ImporterError(f"Could not read SQLite snapshot: {exc}") from exc
    finally:
        source.close()

    validate_snapshot_foreign_keys(snapshots)
    return snapshots


def validate_snapshot_foreign_keys(snapshots: dict[Any, TableSnapshot]) -> None:
    included_models = set(snapshots)
    for table_snapshot in snapshots.values():
        for row in table_snapshot.rows:
            for index, field in enumerate(table_snapshot.fields):
                if not field.is_relation or field.remote_field is None:
                    continue
                value = row[index]
                if value is None:
                    continue
                related_model = field.remote_field.model
                if related_model in included_models:
                    if value not in snapshots[related_model].primary_keys:
                        raise ImporterError(
                            f"Broken source FK {table_snapshot.model._meta.db_table}."
                            f"{field.column} -> {related_model._meta.db_table} (pk={value})"
                        )


def _build_natural_key_id_map(
    source_rows: list[tuple[Any, tuple[Any, ...]]],
    target_rows: list[tuple[Any, tuple[Any, ...]]],
    metadata_name: str,
) -> dict[int, int]:
    def index_rows(
        rows: list[tuple[Any, tuple[Any, ...]]],
        side: str,
    ) -> dict[tuple[Any, ...], int]:
        indexed: dict[tuple[Any, ...], int] = {}
        seen_ids = set()
        for raw_id, raw_key in rows:
            row_id = int(raw_id)
            key = tuple(raw_key)
            if key in indexed:
                raise ImporterError(
                    f"Ambiguous {metadata_name} natural key in {side}: {key}"
                )
            if row_id in seen_ids:
                raise ImporterError(
                    f"Duplicate {metadata_name} ID in {side}: {row_id}"
                )
            indexed[key] = row_id
            seen_ids.add(row_id)
        return indexed

    source_by_key = index_rows(source_rows, "source")
    target_by_key = index_rows(target_rows, "target")
    source_keys = set(source_by_key)
    target_keys = set(target_by_key)
    missing_in_target = sorted(source_keys - target_keys, key=repr)
    extra_in_target = sorted(target_keys - source_keys, key=repr)
    if missing_in_target or extra_in_target:
        details = []
        if missing_in_target:
            details.append(f"missing in target: {missing_in_target[:5]}")
        if extra_in_target:
            details.append(f"extra in target: {extra_in_target[:5]}")
        raise ImporterError(
            f"{metadata_name} natural keys differ; " + "; ".join(details)
        )

    id_map = {
        source_by_key[key]: target_by_key[key]
        for key in source_by_key
    }
    if len(set(id_map.values())) != len(id_map):
        raise ImporterError(f"Ambiguous {metadata_name} target ID mapping")
    return id_map


def _read_external_id_maps(target: Any, source: sqlite3.Connection) -> ExternalIdMaps:
    from django.apps import apps

    content_type_model = apps.get_model("contenttypes", "ContentType")
    permission_model = apps.get_model("auth", "Permission")
    content_type_fields = (
        content_type_model._meta.pk,
        content_type_model._meta.get_field("app_label"),
        content_type_model._meta.get_field("model"),
    )
    permission_fields = (
        permission_model._meta.pk,
        permission_model._meta.get_field("content_type"),
        permission_model._meta.get_field("codename"),
    )
    source_quote = _quote_sqlite_identifier
    target_quote = target.ops.quote_name

    def content_type_sql(quote: Any) -> str:
        columns = ", ".join(quote(field.column) for field in content_type_fields)
        return (
            f"SELECT {columns} FROM "
            f"{quote(content_type_model._meta.db_table)}"
        )

    def permission_sql(quote: Any) -> str:
        pk_field, content_type_field, codename_field = permission_fields
        content_type_pk = content_type_model._meta.pk
        return (
            f"SELECT p.{quote(pk_field.column)}, "
            f"c.{quote(content_type_model._meta.get_field('app_label').column)}, "
            f"c.{quote(content_type_model._meta.get_field('model').column)}, "
            f"p.{quote(codename_field.column)} "
            f"FROM {quote(permission_model._meta.db_table)} p "
            f"LEFT JOIN {quote(content_type_model._meta.db_table)} c "
            f"ON c.{quote(content_type_pk.column)} = "
            f"p.{quote(content_type_field.column)}"
        )

    def permission_rows(
        rows: list[Any],
        side: str,
    ) -> list[tuple[Any, tuple[Any, ...]]]:
        result = []
        for row in rows:
            if row[1] is None or row[2] is None:
                raise ImporterError(
                    f"{side} auth_permission row id={row[0]} "
                    "has no matching django_content_type"
                )
            result.append((row[0], (row[1], row[2], row[3])))
        return result

    source_content_types = [
        (row[0], (row[1], row[2]))
        for row in source.execute(content_type_sql(source_quote))
    ]
    source_permissions = permission_rows(
        source.execute(permission_sql(source_quote)).fetchall(), "Source"
    )
    with target.cursor() as cursor:
        cursor.execute(content_type_sql(target_quote))
        target_content_types = [
            (row[0], (row[1], row[2])) for row in cursor.fetchall()
        ]
        cursor.execute(permission_sql(target_quote))
        target_permissions = permission_rows(cursor.fetchall(), "Target")

    return ExternalIdMaps(
        content_type_ids=_build_natural_key_id_map(
            source_content_types, target_content_types, "ContentType"
        ),
        permission_ids=_build_natural_key_id_map(
            source_permissions, target_permissions, "Permission"
        ),
    )


def validate_external_foreign_keys(
    target: Any,
    snapshots: dict[Any, TableSnapshot],
    source_path: str | Path,
) -> ExternalIdMaps:
    included_models = set(snapshots)
    external_references: dict[tuple[Any, str], set[Any]] = {}

    for table_snapshot in snapshots.values():
        for index, field in enumerate(table_snapshot.fields):
            if not field.is_relation or field.remote_field is None:
                continue
            related_model = field.remote_field.model
            if related_model in included_models:
                continue
            values = {
                row[index]
                for row in table_snapshot.rows
                if row[index] is not None
            }
            if values:
                external_references.setdefault(
                    (related_model, field.target_field.column), set()
                ).update(values)

    source_uri = Path(source_path).expanduser().resolve().as_uri() + "?mode=ro"
    try:
        source = sqlite3.connect(source_uri, uri=True, timeout=30)
    except sqlite3.Error as exc:
        raise ImporterError(f"Could not validate source metadata read-only: {exc}") from exc

    try:
        source.execute("PRAGMA query_only = ON")
        id_maps = _read_external_id_maps(target, source)
    except sqlite3.Error as exc:
        raise ImporterError(f"Could not read source metadata: {exc}") from exc
    finally:
        source.close()

    maps_by_label = {
        "contenttypes.contenttype": id_maps.content_type_ids,
        "auth.permission": id_maps.permission_ids,
    }
    for (related_model, target_column), values in external_references.items():
        if target_column != related_model._meta.pk.column:
            raise ImporterError(
                f"Unsupported external FK target column "
                f"{related_model._meta.label}.{target_column}"
            )
        id_map = maps_by_label.get(related_model._meta.label_lower)
        if id_map is None:
            raise ImporterError(
                f"Unsupported external FK target {related_model._meta.label}; "
                "its metadata must be explicitly validated"
            )
        missing = values - id_map.keys()
        if missing:
            raise ImporterError(
                f"Source metadata table {related_model._meta.db_table} "
                f"is missing referenced IDs: "
                f"{', '.join(map(str, sorted(missing, key=str)[:5]))}"
            )
    return id_maps


def remap_external_foreign_keys(
    snapshots: dict[Any, TableSnapshot],
    id_maps: ExternalIdMaps,
) -> dict[Any, TableSnapshot]:
    maps_by_label = {
        "contenttypes.contenttype": id_maps.content_type_ids,
        "auth.permission": id_maps.permission_ids,
    }
    remapped_snapshots = {}
    for model, table_snapshot in snapshots.items():
        remapped_rows = []
        for row in table_snapshot.rows:
            remapped_row = list(row)
            for index, field in enumerate(table_snapshot.fields):
                if not field.is_relation or field.remote_field is None:
                    continue
                related_model = field.remote_field.model
                id_map = maps_by_label.get(related_model._meta.label_lower)
                value = row[index]
                if id_map is None or value is None:
                    continue
                try:
                    remapped_row[index] = id_map[int(value)]
                except (KeyError, TypeError, ValueError) as exc:
                    raise ImporterError(
                        f"No metadata ID mapping for "
                        f"{table_snapshot.model._meta.db_table}.{field.column} "
                        f"(source ID={value})"
                    ) from exc
            remapped_rows.append(tuple(remapped_row))
        remapped_snapshots[model] = replace(
            table_snapshot, rows=tuple(remapped_rows)
        )
    return remapped_snapshots


def validate_target_foreign_keys(
    target: Any,
    snapshots: dict[Any, TableSnapshot],
) -> None:
    if target.vendor != "oracle":
        return

    with target.cursor() as cursor:
        for model in snapshots:
            table_name = _oracle_metadata_identifier(target, model._meta.db_table)
            cursor.execute(
                "SELECT fk.CONSTRAINT_NAME, ref_constraint.TABLE_NAME, "
                "child_column.COLUMN_NAME, ref_column.COLUMN_NAME, child_column.POSITION "
                "FROM USER_CONSTRAINTS fk "
                "LEFT JOIN USER_CONSTRAINTS ref_constraint "
                "ON ref_constraint.CONSTRAINT_NAME = fk.R_CONSTRAINT_NAME "
                "LEFT JOIN USER_CONS_COLUMNS child_column "
                "ON child_column.CONSTRAINT_NAME = fk.CONSTRAINT_NAME "
                "AND child_column.TABLE_NAME = fk.TABLE_NAME "
                "LEFT JOIN USER_CONS_COLUMNS ref_column "
                "ON ref_column.CONSTRAINT_NAME = ref_constraint.CONSTRAINT_NAME "
                "AND ref_column.TABLE_NAME = ref_constraint.TABLE_NAME "
                "AND ref_column.POSITION = child_column.POSITION "
                "WHERE fk.CONSTRAINT_TYPE = 'R' AND fk.TABLE_NAME = %s "
                "ORDER BY fk.CONSTRAINT_NAME, child_column.POSITION",
                [table_name],
            )
            constraint_rows = cursor.fetchall()

            columns_by_constraint: dict[
                tuple[str, str], list[tuple[int, str, str]]
            ] = {}
            for constraint, parent_table, child_column, parent_column, position in constraint_rows:
                constraint_name = str(constraint)
                if not parent_table or not child_column or not parent_column:
                    raise ImporterError(
                        f"Could not inspect foreign key {model._meta.db_table}."
                        f"{constraint_name}"
                    )
                key = (constraint_name, str(parent_table))
                columns_by_constraint.setdefault(key, []).append(
                    (int(position), str(child_column), str(parent_column))
                )

            for (constraint_name, parent_table), columns in columns_by_constraint.items():
                columns.sort()
                non_null_predicate = " AND ".join(
                    f"child.{target.ops.quote_name(child_column)} IS NOT NULL"
                    for _, child_column, _ in columns
                )
                matching_predicate = " AND ".join(
                    f"parent.{target.ops.quote_name(parent_column)} = "
                    f"child.{target.ops.quote_name(child_column)}"
                    for _, child_column, parent_column in columns
                )
                cursor.execute(
                    f"SELECT COUNT(*) FROM {target.ops.quote_name(model._meta.db_table)} child "
                    f"WHERE {non_null_predicate} AND NOT EXISTS ("
                    f"SELECT 1 FROM {target.ops.quote_name(parent_table)} parent "
                    f"WHERE {matching_predicate})"
                )
                violations = int(cursor.fetchone()[0])
                if violations:
                    raise ImporterError(
                        f"Foreign key violation in {model._meta.db_table} "
                        f"constraint {constraint_name}: {violations} row(s) reference "
                        f"missing keys in {parent_table}"
                    )


def _quote_table(target: Any, model: Any) -> str:
    return target.ops.quote_name(model._meta.db_table)


def _quote_column(target: Any, column: str) -> str:
    return target.ops.quote_name(column)


def _oracle_metadata_identifier(target: Any, identifier: str) -> str:
    quoted = target.ops.quote_name(identifier)
    if quoted.startswith('"') and quoted.endswith('"'):
        return quoted[1:-1].replace('""', '"')
    return quoted.upper()


def validate_oracle_empty_string_columns(
    target: Any,
    snapshots: dict[Any, TableSnapshot],
) -> dict[Any, frozenset[str]]:
    if target.vendor != "oracle":
        return {}

    allowed_columns = {}
    for model, snapshot in snapshots.items():
        empty_fields = tuple(
            field
            for index, field in enumerate(snapshot.fields)
            if _is_text_field(field)
            and any(row[index] == "" for row in snapshot.rows)
        )
        if not empty_fields:
            continue

        table_name = _oracle_metadata_identifier(target, model._meta.db_table)
        column_names = tuple(
            _oracle_metadata_identifier(target, field.column)
            for field in empty_fields
        )
        placeholders = ", ".join(["%s"] * len(column_names))
        with target.cursor() as cursor:
            cursor.execute(
                "SELECT COLUMN_NAME, NULLABLE FROM USER_TAB_COLUMNS "
                f"WHERE TABLE_NAME = %s AND COLUMN_NAME IN ({placeholders})",
                [table_name, *column_names],
            )
            nullable_by_column = {
                str(column_name).upper(): str(nullable).upper()
                for column_name, nullable in cursor.fetchall()
            }

        for field, column_name in zip(empty_fields, column_names):
            nullable = nullable_by_column.get(column_name)
            if nullable is None:
                raise ImporterError(
                    f"Oracle column metadata missing for "
                    f"{model._meta.db_table}.{field.column}"
                )
            if nullable != "Y":
                raise ImporterError(
                    f"Cannot import empty string into non-null Oracle column "
                    f"{model._meta.db_table}.{field.column}"
                )
        allowed_columns[model] = frozenset(field.column for field in empty_fields)

    return allowed_columns


def lock_import_tables(target: Any, models_to_import: list[Any]) -> None:
    if target.vendor != "oracle":
        return
    with target.cursor() as cursor:
        for model in models_to_import:
            cursor.execute(f"LOCK TABLE {_quote_table(target, model)} IN EXCLUSIVE MODE NOWAIT")


def ensure_target_empty(target: Any, models_to_import: list[Any]) -> None:
    with target.cursor() as cursor:
        for model in models_to_import:
            cursor.execute(f"SELECT COUNT(*) FROM {_quote_table(target, model)}")
            count = cursor.fetchone()[0]
            if count:
                raise TargetNotEmptyError(
                    f"Target table {model._meta.db_table} is not empty; refusing data import"
                )


def _insert_row(
    target: Any,
    table_snapshot: TableSnapshot,
    row: tuple[Any, ...],
    oracle_empty_string_columns: dict[Any, frozenset[str]] | None = None,
) -> None:
    table_name = _quote_table(target, table_snapshot.model)
    column_names = ", ".join(
        _quote_column(target, field.column) for field in table_snapshot.fields
    )
    placeholders = ", ".join(["%s"] * len(table_snapshot.fields))
    sql = f"INSERT INTO {table_name} ({column_names}) VALUES ({placeholders})"
    values = list(row)
    if target.vendor == "oracle":
        allowed_columns = (oracle_empty_string_columns or {}).get(
            table_snapshot.model, frozenset()
        )
        for index, (field, value) in enumerate(zip(table_snapshot.fields, row)):
            if value == "" and _is_text_field(field):
                if field.column not in allowed_columns:
                    raise ImporterError(
                        f"Oracle nullability was not confirmed for empty string in "
                        f"{table_snapshot.model._meta.db_table}.{field.column}"
                    )
                values[index] = None
    with target.cursor() as cursor:
        cursor.execute(sql, values)


def _comparison_value(
    field: Any,
    value: Any,
    context: str,
    target_vendor: str,
) -> Any:
    read_lob = getattr(value, "read", None)
    if callable(read_lob):
        value = read_lob()
    return _prepare_value(field, value, context, target_vendor)


def _normalize_oracle_empty_string(
    field: Any,
    source_value: Any,
    target_value: Any,
    target_vendor: str,
    target_column_nullable: bool,
) -> Any:
    if (
        target_vendor == "oracle"
        and target_column_nullable
        and _is_text_field(field)
        and source_value == ""
        and target_value is None
    ):
        return ""
    return target_value


def verify_snapshot_matches_target(
    target: Any,
    snapshots: dict[Any, TableSnapshot],
) -> dict[str, int]:
    oracle_empty_string_columns = validate_oracle_empty_string_columns(
        target, snapshots
    )
    counts = {}
    for model, table_snapshot in snapshots.items():
        table_name = _quote_table(target, model)
        columns = ", ".join(
            _quote_column(target, field.column) for field in table_snapshot.fields
        )
        pk_column = _quote_column(target, model._meta.pk.column)
        with target.cursor() as cursor:
            cursor.execute(
                f"SELECT {columns} FROM {table_name} ORDER BY {pk_column}"
            )
            target_rows = cursor.fetchall()
        count = len(target_rows)
        if count != len(table_snapshot.rows):
            raise ImporterError(
                f"Target row count does not match snapshot for {model._meta.db_table}"
            )

        pk_index = table_snapshot.fields.index(model._meta.pk)
        for expected_row, actual_row in zip(table_snapshot.rows, target_rows):
            pk = expected_row[pk_index]
            for index, field in enumerate(table_snapshot.fields):
                context = f"{model._meta.db_table}.{field.column} (pk={pk})"
                expected = _comparison_value(
                    field, expected_row[index], context, target.vendor
                )
                target_value = _normalize_oracle_empty_string(
                    field,
                    expected_row[index],
                    actual_row[index],
                    target.vendor,
                    field.column
                    in oracle_empty_string_columns.get(model, frozenset()),
                )
                actual = _comparison_value(
                    field, target_value, context, target.vendor
                )
                if actual != expected:
                    raise ImporterError(f"Target value differs from snapshot in {context}")
        counts[model._meta.db_table] = count
    return counts


def import_snapshot_data(
    source_path: str | Path,
    target: Any,
    models_to_import: list[Any] | None = None,
) -> tuple[dict[Any, TableSnapshot], dict[str, int]]:
    from django.db import transaction

    if target.vendor == "oracle":
        raise ImporterError(
            "Oracle imports must use the CLI main() workflow so identity synchronization "
            "and recovery cannot be skipped"
        )

    models_to_import = models_to_import or select_import_models()
    snapshots = load_snapshot(source_path, models_to_import, target.vendor)
    external_id_maps = validate_external_foreign_keys(
        target, snapshots, source_path
    )
    snapshots = remap_external_foreign_keys(snapshots, external_id_maps)

    with transaction.atomic(using=target.alias):
        lock_import_tables(target, models_to_import)
        ensure_target_empty(target, models_to_import)
        oracle_empty_string_columns = validate_oracle_empty_string_columns(
            target, snapshots
        )
        if target.vendor == "oracle":
            preflight_identity_synchronization(target, snapshots)
        for model in models_to_import:
            table_snapshot = snapshots[model]
            # Insert rows individually; multi-table Product children must never use bulk_create.
            for row in table_snapshot.rows:
                _insert_row(
                    target,
                    table_snapshot,
                    row,
                    oracle_empty_string_columns,
                )
        validate_target_foreign_keys(target, snapshots)
        counts = verify_snapshot_matches_target(target, snapshots)

    return snapshots, counts


def compute_next_identity_value(
    source_max: int | None,
    sqlite_sequence: int | None,
    target_max: int | None,
    oracle_last_number: int,
    increment_by: int,
) -> int:
    if increment_by <= 0:
        raise ImporterError("Only ascending identity sequences are supported")
    high_water = max(
        value
        for value in (source_max, sqlite_sequence, target_max, oracle_last_number)
        if value is not None
    )
    return high_water + increment_by


def read_identity_metadata(target: Any, model: Any) -> IdentityMetadata:
    table_name = _oracle_metadata_identifier(target, model._meta.db_table)
    column_name = _oracle_metadata_identifier(target, model._meta.pk.column)
    with target.cursor() as cursor:
        cursor.execute(
            "SELECT GENERATION_TYPE, SEQUENCE_NAME "
            "FROM USER_TAB_IDENTITY_COLS "
            "WHERE TABLE_NAME = %s AND COLUMN_NAME = %s",
            [table_name, column_name],
        )
        identity = cursor.fetchone()
        if identity is None:
            raise ImporterError(f"Identity metadata missing for {model._meta.db_table}.{column_name}")

        database_generation_type, sequence_name = identity
        database_generation_type = str(database_generation_type).upper()
        if database_generation_type not in {"BY DEFAULT", "BY DEFAULT ON NULL"}:
            raise ImporterError(
                f"Explicit PK import requires BY DEFAULT identity on {model._meta.db_table}"
            )

        # Oracle's identity view reports BY DEFAULT for both BY DEFAULT and
        # BY DEFAULT ON NULL. Recover the exact clause from Django's Oracle
        # field type, which is also the source used to create the schema.
        field_db_type = model._meta.pk.db_type(target) or ""
        generation_match = re.search(
            r"\bGENERATED\s+(ALWAYS|BY\s+DEFAULT(?:\s+ON\s+NULL)?)\s+AS\s+IDENTITY\b",
            field_db_type,
            flags=re.IGNORECASE,
        )
        if generation_match is None:
            raise ImporterError(
                f"Could not determine Django identity generation mode for "
                f"{model._meta.db_table}.{column_name}"
            )
        generation_type = " ".join(generation_match.group(1).upper().split())
        if generation_type not in {"BY DEFAULT", "BY DEFAULT ON NULL"}:
            raise ImporterError(
                f"Explicit PK import requires BY DEFAULT identity on {model._meta.db_table}"
            )

        cursor.execute(
            "SELECT INCREMENT_BY, MIN_VALUE, MAX_VALUE, CYCLE_FLAG, ORDER_FLAG, "
            "CACHE_SIZE, LAST_NUMBER, SCALE_FLAG, EXTEND_FLAG, SHARDED_FLAG, "
            "SESSION_FLAG, KEEP_VALUE "
            "FROM USER_SEQUENCES WHERE SEQUENCE_NAME = %s",
            [sequence_name],
        )
        sequence = cursor.fetchone()
        if sequence is None:
            raise ImporterError(f"Identity sequence metadata missing for {sequence_name}")

    metadata = IdentityMetadata(
        generation_type=generation_type,
        sequence_name=str(sequence_name),
        increment_by=int(sequence[0]),
        min_value=int(sequence[1]),
        max_value=int(sequence[2]),
        cycle_flag=str(sequence[3]).upper(),
        order_flag=str(sequence[4]).upper(),
        cache_size=int(sequence[5]),
        last_number=int(sequence[6]),
        scale_flag=str(sequence[7]).upper(),
        extend_flag=str(sequence[8]).upper(),
        sharded_flag=str(sequence[9]).upper(),
        session_flag=str(sequence[10]).upper(),
        keep_value=str(sequence[11]).upper(),
    )
    if metadata.generation_type not in {"BY DEFAULT", "BY DEFAULT ON NULL"}:
        raise ImporterError(
            f"Explicit PK import requires BY DEFAULT identity on {model._meta.db_table}"
        )
    if (
        metadata.scale_flag != "N"
        or metadata.extend_flag != "N"
        or metadata.sharded_flag != "N"
        or metadata.session_flag != "N"
        or metadata.keep_value != "N"
    ):
        raise ImporterError(
            f"Non-default advanced identity options need manual handling for "
            f"{model._meta.db_table}.{column_name}"
        )
    return metadata


def build_identity_alter_sql(target: Any, model: Any, metadata: IdentityMetadata, start: int) -> str:
    if start > metadata.max_value or start < metadata.min_value:
        raise ImporterError(
            f"Identity start {start} is outside limits for {model._meta.db_table}"
        )
    generation = (
        "GENERATED BY DEFAULT ON NULL AS IDENTITY"
        if metadata.generation_type == "BY DEFAULT ON NULL"
        else "GENERATED BY DEFAULT AS IDENTITY"
    )
    options = [
        f"START WITH {start}",
        f"INCREMENT BY {metadata.increment_by}",
        f"MINVALUE {metadata.min_value}",
        f"MAXVALUE {metadata.max_value}",
        "CYCLE" if metadata.cycle_flag == "Y" else "NOCYCLE",
        f"CACHE {metadata.cache_size}" if metadata.cache_size else "NOCACHE",
        "ORDER" if metadata.order_flag == "Y" else "NOORDER",
    ]
    return (
        f"ALTER TABLE {_quote_table(target, model)} MODIFY "
        f"({_quote_column(target, model._meta.pk.column)} {generation} "
        f"({' '.join(options)}))"
    )


def preflight_identity_synchronization(
    target: Any,
    snapshots: dict[Any, TableSnapshot],
) -> None:
    from django.db.models import AutoField, BigAutoField, SmallAutoField

    for model, table_snapshot in snapshots.items():
        if not isinstance(model._meta.pk, (AutoField, BigAutoField, SmallAutoField)):
            continue
        metadata = read_identity_metadata(target, model)
        table_name = _quote_table(target, model)
        pk_column = _quote_column(target, model._meta.pk.column)
        with target.cursor() as cursor:
            cursor.execute(f"SELECT MAX({pk_column}) FROM {table_name}")
            target_max_value = cursor.fetchone()[0]
        target_max = int(target_max_value) if target_max_value is not None else None
        start = compute_next_identity_value(
            table_snapshot.max_primary_key,
            table_snapshot.sqlite_sequence,
            target_max,
            metadata.last_number,
            metadata.increment_by,
        )
        build_identity_alter_sql(target, model, metadata, start)


def synchronize_identities(
    target: Any,
    snapshots: dict[Any, TableSnapshot],
) -> dict[str, int]:
    synchronized = {}
    from django.db.models import AutoField, BigAutoField, SmallAutoField

    for model, table_snapshot in snapshots.items():
        if not isinstance(model._meta.pk, (AutoField, BigAutoField, SmallAutoField)):
            continue
        metadata = read_identity_metadata(target, model)
        table_name = _quote_table(target, model)
        pk_column = _quote_column(target, model._meta.pk.column)
        with target.cursor() as cursor:
            cursor.execute(f"SELECT MAX({pk_column}) FROM {table_name}")
            target_max_value = cursor.fetchone()[0]
        target_max = int(target_max_value) if target_max_value is not None else None
        next_value = compute_next_identity_value(
            table_snapshot.max_primary_key,
            table_snapshot.sqlite_sequence,
            target_max,
            metadata.last_number,
            metadata.increment_by,
        )
        sql = build_identity_alter_sql(target, model, metadata, next_value)
        with target.cursor() as cursor:
            cursor.execute(sql)
        synchronized[model._meta.db_table] = next_value
    return synchronized


def _target_identity_schema(
    target: Any, expected_schema: str, expected_service: str
) -> tuple[str, str]:
    if target.vendor != "oracle":
        raise ImporterError("The configured default database must be Oracle")
    target.ensure_connection()
    with target.cursor() as cursor:
        cursor.execute(
            "SELECT USER, SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA'), "
            "SYS_CONTEXT('USERENV', 'SERVICE_NAME') FROM DUAL"
        )
        user, current_schema, service = cursor.fetchone()
    expected = expected_schema.strip().upper()
    if str(user).upper() != expected or str(current_schema).upper() != expected:
        raise ImporterError(
            f"Connected schema is {current_schema} (user {user}), not confirmed schema {expected}"
        )
    expected_service_normalized = expected_service.strip().upper()
    if str(service).upper() != expected_service_normalized:
        raise ImporterError(
            f"Connected Oracle service is {service}, not confirmed service "
            f"{expected_service}; refusing to proceed before any database change"
        )
    return str(current_schema), str(service)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-snapshot", required=True, help="Path to a SQLite snapshot file")
    parser.add_argument(
        "--confirm-target-schema",
        required=True,
        help="Must exactly match the Oracle user and current schema",
    )
    parser.add_argument(
        "--confirm-target-service",
        required=True,
        help=(
            "Must exactly match SYS_CONTEXT('USERENV', 'SERVICE_NAME') of the "
            "target connection (e.g. chipgear_low). Checked by the importer "
            "itself before any database change, independent of any wrapper script."
        ),
    )
    parser.add_argument(
        "--sync-identities-only",
        action="store_true",
        help=(
            "RECOVERY ONLY: finish identity synchronization after a previous run "
            "reported that the data transaction committed but identity "
            "synchronization failed. Does not insert rows. Refuses to run unless "
            "every already-imported row still matches --source-snapshot exactly, "
            "which only holds if the application has stayed stopped and the "
            "target tables have not been written to since that commit."
        ),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "site_app.settings")
    connection_handler = None

    try:
        import django

        django.setup()
        from django.db import connections, transaction

        connection_handler = connections
        target = connections["default"]
        schema, service = _target_identity_schema(
            target, args.confirm_target_schema, args.confirm_target_service
        )
        models_to_import = select_import_models()
        snapshots = load_snapshot(args.source_snapshot, models_to_import, target.vendor)
        external_id_maps = validate_external_foreign_keys(
            target, snapshots, args.source_snapshot
        )
        snapshots = remap_external_foreign_keys(snapshots, external_id_maps)

        if args.sync_identities_only:
            # Recovery precondition: every row already in the target must still
            # match the snapshot exactly. This fails if the application (or
            # anything else) wrote to the imported tables after the earlier
            # commit, so it is not safe to treat this mode as a general re-sync.
            counts = verify_snapshot_matches_target(target, snapshots)
            validate_target_foreign_keys(target, snapshots)
            print(
                "Existing imported rows verified identical to the snapshot; "
                "no row data was inserted. Proceeding with identity recovery only."
            )
        else:
            with transaction.atomic(using=target.alias):
                lock_import_tables(target, models_to_import)
                ensure_target_empty(target, models_to_import)
                oracle_empty_string_columns = validate_oracle_empty_string_columns(
                    target, snapshots
                )
                preflight_identity_synchronization(target, snapshots)
                for model in models_to_import:
                    table_snapshot = snapshots[model]
                    for row in table_snapshot.rows:
                        _insert_row(
                            target,
                            table_snapshot,
                            row,
                            oracle_empty_string_columns,
                        )
                validate_target_foreign_keys(target, snapshots)
                counts = verify_snapshot_matches_target(target, snapshots)
            print("Data transaction committed.")

        try:
            identity_starts = synchronize_identities(target, snapshots)
        except Exception as exc:
            if args.sync_identities_only:
                raise ImporterError(f"Identity recovery failed: {exc}") from exc
            raise ImporterError(
                "Data transaction committed, but identity synchronization failed. "
                "Do not rerun the data import. Retry with --sync-identities-only, "
                "the same --source-snapshot, the same --confirm-target-schema, "
                "and the same --confirm-target-service (the same expected Oracle "
                "service name as before). "
                f"Underlying error: {exc}"
            ) from exc

        print(f"Oracle schema/service confirmed: {schema}/{service}")
        print("Rows by imported table: " + ", ".join(f"{name}={count}" for name, count in sorted(counts.items())))
        print(
            "Identity next values: "
            + ", ".join(f"{name}={value}" for name, value in sorted(identity_starts.items()))
        )
        return 0
    except ImporterError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        if connection_handler is not None:
            connection_handler.close_all()


if __name__ == "__main__":
    raise SystemExit(main())
