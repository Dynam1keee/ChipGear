"""Isolated CRUD/API/concurrency checks for the CHIPGEAR_TEST Oracle schema."""

from __future__ import annotations

import copy
import base64
import ctypes
from ctypes import wintypes
import getpass
import hashlib
import json
import os
import secrets
import sys
import argparse
import threading
import time
import uuid
from datetime import date, datetime, time as datetime_time
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable


ROOT = Path(r"D:\TEST_FOLDER\ChipGear-new")
EXPECTED_USER = "CHIPGEAR_TEST"
EXPECTED_SERVICE = "chipgear_low"
WALLET_PATH = r"D:\CHIPGEAR_WALLET"
LOCK_WAIT_SECONDS = 10
CONCURRENCY_WAIT_SECONDS = 1.5
CONNECTION_JOIN_TIMEOUT_SECONDS = 20
CREDENTIAL_DIRECTORY_NAME = "ChipGear"
CREDENTIAL_FILE_NAME = "oracle_atp_test_credentials.json"

EXPECTED_COUNTS = {
    "AUTH_GROUP": 0,
    "AUTH_GROUP_PERMISSIONS": 0,
    "AUTH_PERMISSION": 104,
    "BUILD": 3,
    "CART": 3,
    "CASE": 10,
    "CATEGORY": 12,
    "COOLING_SYSTEM": 10,
    "CPU": 10,
    "DJANGO_ADMIN_LOG": 3,
    "DJANGO_CONTENT_TYPE": 26,
    "DJANGO_MIGRATIONS": 33,
    "DJANGO_SESSION": 0,
    "GOODS_RECENTLYVIEWED": 9,
    "GOODS_SEARCHHISTORY": 0,
    "GRAPHICS_CARD": 10,
    "HARD_DRIVE": 10,
    "KEYBOARD": 10,
    "MONITOR": 10,
    "MOTHERBOARD": 14,
    "MOUSE": 10,
    "ORDER": 4,
    "ORDER_ITEM": 25,
    "POWER_SUPPLY": 10,
    "PRODUCT": 128,
    "RAM": 14,
    "SOUND_CARD": 10,
    "USER": 3,
    "USER_GROUPS": 0,
    "USER_USER_PERMISSIONS": 0,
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
    "PYTHONDONTWRITEBYTECODE",
)


class SavepointRollback(Exception):
    pass


class ConcurrencyStateUnknown(RuntimeError):
    pass


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _dpapi_transform(value: bytes, protect: bool) -> bytes:
    if os.name != "nt":
        raise RuntimeError("DPAPI credential storage is supported only on Windows.")
    if not value:
        raise ValueError("DPAPI input cannot be empty.")

    input_buffer = (ctypes.c_ubyte * len(value)).from_buffer_copy(value)
    input_blob = _DataBlob(
        len(value),
        ctypes.cast(input_buffer, ctypes.POINTER(ctypes.c_ubyte)),
    )
    output_blob = _DataBlob()
    crypt32 = ctypes.WinDLL("crypt32.dll", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    if protect:
        function = crypt32.CryptProtectData
        function.argtypes = [
            ctypes.POINTER(_DataBlob),
            wintypes.LPCWSTR,
            ctypes.POINTER(_DataBlob),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_DataBlob),
        ]
        function.restype = wintypes.BOOL
        success = function(
            ctypes.byref(input_blob),
            None,
            None,
            None,
            None,
            0x1,
            ctypes.byref(output_blob),
        )
    else:
        function = crypt32.CryptUnprotectData
        function.argtypes = [
            ctypes.POINTER(_DataBlob),
            ctypes.c_void_p,
            ctypes.POINTER(_DataBlob),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_DataBlob),
        ]
        function.restype = wintypes.BOOL
        success = function(
            ctypes.byref(input_blob),
            None,
            None,
            None,
            None,
            0x1,
            ctypes.byref(output_blob),
        )

    if not success:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        kernel32.LocalFree(output_blob.pbData)


def _protect_password(password: str) -> str:
    protected = _dpapi_transform(password.encode("utf-8"), protect=True)
    return base64.b64encode(protected).decode("ascii")


def _unprotect_password(protected_password: str) -> str:
    encrypted = base64.b64decode(protected_password, validate=True)
    return _dpapi_transform(encrypted, protect=False).decode("utf-8")


def _credential_file_path() -> Path:
    local_appdata = os.environ.get("LOCALAPPDATA")
    if not local_appdata:
        raise RuntimeError("LOCALAPPDATA is not available for this Windows account.")
    return Path(local_appdata) / CREDENTIAL_DIRECTORY_NAME / CREDENTIAL_FILE_NAME


def setup_dpapi_credentials() -> int:
    try:
        credential_file = _credential_file_path()
        credential_file.parent.mkdir(parents=True, exist_ok=True)
        if credential_file.exists():
            answer = input("Encrypted credential file exists. Replace it? [y/N] ")
            if answer.strip().lower() not in {"y", "yes"}:
                print("Existing credential file was left unchanged.")
                return 0

        database_password = getpass.getpass("Password for CHIPGEAR_TEST: ")
        if not database_password:
            raise RuntimeError("The Oracle database password cannot be empty.")
        wallet_password = getpass.getpass(
            "Wallet password (leave blank for auto-login wallet): "
        )
        record = {
            "format_version": 1,
            "oracle_user": EXPECTED_USER,
            "oracle_dsn": EXPECTED_SERVICE,
            "database_password_dpapi": _protect_password(database_password),
            "wallet_password_dpapi": (
                _protect_password(wallet_password) if wallet_password else ""
            ),
        }
        temporary_file = credential_file.with_suffix(".tmp")
        temporary_file.write_text(
            json.dumps(record, indent=2),
            encoding="utf-8",
        )
        os.replace(temporary_file, credential_file)
        print(f"DPAPI-encrypted credentials saved to: {credential_file}")
        print("Only the current Windows user on this machine can decrypt the file.")
        return 0
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Credential setup failed: {exc}", file=sys.stderr)
        return 2
    finally:
        if "database_password" in locals():
            database_password = ""
        if "wallet_password" in locals():
            wallet_password = ""


def load_dpapi_credentials() -> tuple[str, str]:
    credential_file = _credential_file_path()
    if not credential_file.is_file():
        python_executable = ROOT / ".venv312-django61" / "Scripts" / "python.exe"
        raise RuntimeError(
            f"Encrypted credential file not found at {credential_file}. "
            f'Run once: "{python_executable}" "{Path(__file__)}" --setup-credentials'
        )
    try:
        record = json.loads(credential_file.read_text(encoding="utf-8-sig"))
        if (
            record.get("format_version") != 1
            or record.get("oracle_user") != EXPECTED_USER
            or record.get("oracle_dsn") != EXPECTED_SERVICE
        ):
            raise RuntimeError("Encrypted credential file has an unexpected target or format.")
        database_password = _unprotect_password(record["database_password_dpapi"])
        wallet_password = _unprotect_password(record["wallet_password_dpapi"]) if record.get(
            "wallet_password_dpapi"
        ) else ""
    except (OSError, KeyError, TypeError, ValueError, ctypes.ArgumentError) as exc:
        raise RuntimeError(
            "Could not decrypt the credential file. Use --setup-credentials under "
            "the Windows account that created it."
        ) from exc
    if not database_password:
        raise RuntimeError("The decrypted Oracle database password is empty.")
    return database_password, wallet_password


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
            "ORACLE_CONFIG_DIR": WALLET_PATH,
            "ORACLE_WALLET_LOCATION": WALLET_PATH,
            "ORACLE_WALLET_PASSWORD": wallet_password,
            "DJANGO_SETTINGS_MODULE": "site_app.settings",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    return original


def restore_environment(original: dict[str, str | None]) -> None:
    for key, value in original.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def _normalise_database_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, Decimal):
        return {"decimal": format(value, "f")}
    if isinstance(value, (datetime, date, datetime_time)):
        return {"datetime": value.isoformat()}
    if isinstance(value, memoryview):
        value = value.tobytes()
    if isinstance(value, bytes):
        return {
            "bytes_length": len(value),
            "bytes_sha256": hashlib.sha256(value).hexdigest(),
        }
    if callable(getattr(value, "read", None)):
        return _normalise_database_value(value.read())
    return {"type": type(value).__name__, "value": str(value)}


def database_state(connection: Any) -> tuple[dict[str, int], dict[str, str]]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT table_name FROM user_tables ORDER BY table_name")
        table_names = [str(row[0]).upper() for row in cursor.fetchall()]

    counts: dict[str, int] = {}
    fingerprints: dict[str, str] = {}
    for table_name in table_names:
        quoted_table = f'"{table_name}"'
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT * FROM {quoted_table}")
            rows = cursor.fetchall()
        canonical_rows = [
            json.dumps(
                [_normalise_database_value(value) for value in row],
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            for row in rows
        ]
        canonical_rows.sort()
        digest = hashlib.sha256()
        for row in canonical_rows:
            digest.update(row.encode("utf-8"))
            digest.update(b"\n")
        counts[table_name] = len(canonical_rows)
        fingerprints[table_name] = digest.hexdigest()
    return counts, fingerprints


def assert_database_state(
    expected: tuple[dict[str, int], dict[str, str]],
    actual: tuple[dict[str, int], dict[str, str]],
    label: str,
) -> None:
    expected_counts, expected_fingerprints = expected
    actual_counts, actual_fingerprints = actual
    if expected_counts != actual_counts:
        differences = {
            table: (expected_counts.get(table), actual_counts.get(table))
            for table in sorted(set(expected_counts) | set(actual_counts))
            if expected_counts.get(table) != actual_counts.get(table)
        }
        raise RuntimeError(f"{label}: Oracle row counts differ: {differences}")
    if expected_fingerprints != actual_fingerprints:
        differences = [
            table
            for table in sorted(set(expected_fingerprints) | set(actual_fingerprints))
            if expected_fingerprints.get(table) != actual_fingerprints.get(table)
        ]
        raise RuntimeError(f"{label}: Oracle table data changed: {differences}")
    print(f"{label}: all {len(expected_counts)} table counts and data fingerprints match.")


def assert_expected_baseline(
    state: tuple[dict[str, int], dict[str, str]],
) -> None:
    counts, _ = state
    if counts != EXPECTED_COUNTS:
        differences = {
            table: (EXPECTED_COUNTS.get(table), counts.get(table))
            for table in sorted(set(EXPECTED_COUNTS) | set(counts))
            if EXPECTED_COUNTS.get(table) != counts.get(table)
        }
        raise RuntimeError(
            f"CHIPGEAR_TEST does not match the known imported baseline: {differences}"
        )
    print("Imported-data baseline confirmed: 30 tables, expected row counts.")


def _csrf_token(client: Any) -> str:
    response = client.get("/api/auth/csrf/", HTTP_HOST="localhost")
    if response.status_code != 200:
        raise AssertionError(f"GET /api/auth/csrf/ returned {response.status_code}.")
    cookie = client.cookies.get("csrftoken")
    if cookie is None:
        raise AssertionError("GET /api/auth/csrf/ did not set a csrftoken cookie.")
    return cookie.value


def _api_request(
    client: Any,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    expected_status: int = 200,
) -> Any:
    headers = {"HTTP_HOST": "localhost"}
    if method in {"POST", "PATCH", "DELETE", "PUT"}:
        headers["HTTP_X_CSRFTOKEN"] = _csrf_token(client)

    body = json.dumps(payload or {})
    if method == "GET":
        response = client.get(path, **headers)
    elif method == "POST":
        response = client.post(
            path,
            data=body,
            content_type="application/json",
            **headers,
        )
    elif method == "PATCH":
        response = client.patch(
            path,
            data=body,
            content_type="application/json",
            **headers,
        )
    elif method == "PUT":
        response = client.put(
            path,
            data=body,
            content_type="application/json",
            **headers,
        )
    elif method == "DELETE":
        response = client.delete(path, **headers)
    else:
        raise ValueError(f"Unsupported test method: {method}")

    if response.status_code != expected_status:
        raise AssertionError(
            f"{method} {path}: expected HTTP {expected_status}, "
            f"got {response.status_code}."
        )
    if expected_status == 204:
        return None
    try:
        return response.json()
    except ValueError as exc:
        raise AssertionError(f"{method} {path} did not return JSON.") from exc


def _assert_integrity_error(
    label: str,
    operation: Callable[[], Any],
) -> None:
    from django.db import IntegrityError, transaction

    try:
        with transaction.atomic():
            operation()
    except IntegrityError:
        print(f"  Constraint check {label}: rejected as expected.")
        return
    raise AssertionError(f"Constraint check {label} did not reject invalid data.")


def _max_pk(model: Any) -> int:
    value = model.objects.order_by("-pk").values_list("pk", flat=True).first()
    return int(value) if value is not None else 0


def _assert_created_after(model: Any, previous_max: int, instance: Any) -> None:
    if int(instance.pk) <= previous_max:
        raise AssertionError(
            f"{model.__name__} generated pk={instance.pk}, not greater than "
            f"the prior max pk={previous_max}."
        )


def run_orm_crud_and_api_tests(tag: str) -> None:
    import time as time_module

    from django.db import transaction

    from builder.models import Build
    from carts.models import Cart
    from goods.models import (
        CPU,
        RAM,
        Category,
        Product,
        RecentlyViewed,
    )
    from orders.models import Order, OrderItem
    from users.models import User

    print("\nORM CRUD setup and checks:")
    user_password = secrets.token_urlsafe(24) + "A7!"
    user_max = _max_pk(User)
    orm_user = User.objects.create_user(
        username=f"cg_orm_{tag}",
        password=user_password,
        email="",
        first_name="",
        last_name="",
        phone_number="",
    )
    _assert_created_after(User, user_max, orm_user)
    orm_user.refresh_from_db()
    if orm_user.email not in ("", None):
        raise AssertionError("Empty User.email did not round-trip as empty/NULL.")
    if orm_user.first_name not in ("", None) or orm_user.last_name not in ("", None):
        raise AssertionError("Empty User names did not round-trip as empty/NULL.")
    if orm_user.phone_number not in ("", None):
        raise AssertionError("Empty nullable phone number did not round-trip.")
    print(
        f"  User create/read: generated id={orm_user.pk}; blank text and nullable "
        "fields round-tripped."
    )
    orm_user.first_name = "ORM"
    orm_user.last_name = "CRUD"
    orm_user.email = f"orm-{tag}@example.test"
    orm_user.phone_number = None
    orm_user.save(update_fields=["first_name", "last_name", "email", "phone_number"])
    orm_user.refresh_from_db()
    user_update_checks = {
        "first_name": orm_user.first_name == "ORM",
        "last_name": orm_user.last_name == "CRUD",
        "email": orm_user.email == f"orm-{tag}@example.test",
        "phone_number value normalized": orm_user.phone_number in ("", None),
        "phone_number SQL NULL": User.objects.filter(
            pk=orm_user.pk,
            phone_number__isnull=True,
        ).exists(),
    }
    print(f"  User update field checks: {user_update_checks}")
    if not all(user_update_checks.values()):
        raise AssertionError(
            "User ORM update did not round-trip; "
            f"observed values: first_name={orm_user.first_name!r}, "
            f"last_name={orm_user.last_name!r}, email={orm_user.email!r}, "
            f"phone_number={orm_user.phone_number!r}."
        )
    print("  User update/delete-ready: OK.")

    category_max = _max_pk(Category)
    cpu_category = Category.objects.create(
        name=f"Oracle IT {tag} CPU",
        slug=f"oracle-it-{tag}-cpu",
        model_name="CPU",
    )
    _assert_created_after(Category, category_max, cpu_category)
    cpu_category.name = f"Oracle IT {tag} CPU updated"
    cpu_category.slug = f"oracle-it-{tag}-cpu-updated"
    cpu_category.save(update_fields=["name", "slug"])
    cpu_category.refresh_from_db()
    if cpu_category.name != f"Oracle IT {tag} CPU updated":
        raise AssertionError("Category update did not round-trip.")

    ram_category_max = _max_pk(Category)
    ram_category = Category.objects.create(
        name=f"Oracle IT {tag} RAM",
        slug=f"oracle-it-{tag}-ram",
        model_name="RAM",
    )
    _assert_created_after(Category, ram_category_max, ram_category)

    product_max = _max_pk(Product)
    cpu = CPU.objects.create(
        name=f"Oracle IT {tag} CPU product",
        slug=f"oracle-it-{tag}-cpu-product",
        manufacturer="Oracle Integration Test",
        description="-",
        price=Decimal("1000.00"),
        discount=10,
        quantity=10,
        category=cpu_category,
        socket="AM5",
        cores=6,
        threads=12,
        base_clock=Decimal("3.50"),
        boost_clock=Decimal("4.40"),
        cache="32 MB",
        lithography="5 nm",
        thermal_design_power=65,
        integrated_graphics=False,
        hyperthreading=True,
    )
    _assert_created_after(Product, product_max, cpu)
    if not isinstance(cpu.price, Decimal) or cpu.sell_price() != Decimal("900.00"):
        raise AssertionError("CPU DecimalField or discount calculation is incorrect.")
    if cpu.category_id != cpu_category.pk:
        raise AssertionError("Product/category foreign key did not round-trip.")
    print(
        f"  Product/CPU create/read: generated id={cpu.pk}; Decimal price/discount "
        "and category relation OK."
    )

    product_max = _max_pk(Product)
    ram = RAM.objects.create(
        name=f"Oracle IT {tag} RAM product",
        slug=f"oracle-it-{tag}-ram-product",
        manufacturer="Oracle Integration Test",
        description="-",
        price=Decimal("200.00"),
        discount=25,
        quantity=10,
        category=ram_category,
        capacity="16 GB",
        type="DDR5",
        speed=6000,
        modules=2,
        voltage=Decimal("1.35"),
        latency="CL30",
        heat_spreader=True,
        ecc=False,
        rgb=False,
        dimensions="test",
    )
    _assert_created_after(Product, product_max, ram)
    if not isinstance(ram.voltage, Decimal) or ram.sell_price() != Decimal("150.00"):
        raise AssertionError("RAM DecimalField or discount calculation is incorrect.")

    cpu.price = Decimal("1010.00")
    cpu.description = "Updated Oracle integration product"
    cpu.save(update_fields=["price", "description"])
    cpu.refresh_from_db()
    if cpu.price != Decimal("1010.00"):
        raise AssertionError("Product DecimalField update did not round-trip.")
    cpu.price = Decimal("1000.00")
    cpu.description = "-"
    cpu.save(update_fields=["price", "description"])

    now = datetime.now().astimezone()
    cart_max = _max_pk(Cart)
    cart = Cart.objects.create(user=orm_user, product=cpu, quantity=1)
    cart_id = cart.pk
    _assert_created_after(Cart, cart_max, cart)
    if cart.created_timestamp is None or not isinstance(cart.created_timestamp, datetime):
        raise AssertionError("Cart auto_now_add timestamp was not generated.")
    cart.quantity = 2
    cart.save(update_fields=["quantity"])
    cart.refresh_from_db()
    if cart.quantity != 2:
        raise AssertionError("Cart quantity update did not round-trip.")
    cart.delete()
    if Cart.objects.filter(pk=cart_id).exists():
        raise AssertionError("Cart delete did not remove the test row.")
    guest_cart = Cart.objects.create(
        user=None,
        session_key=f"oracle-it-{tag}",
        product=cpu,
        quantity=1,
    )
    guest_cart.refresh_from_db()
    if guest_cart.user_id is not None:
        raise AssertionError("Nullable Cart.user did not round-trip as NULL.")
    guest_cart.delete()
    print("  Cart CRUD, generated id, auto timestamp and nullable user: OK.")

    build_max = _max_pk(Build)
    build = Build.objects.create(user=orm_user)
    _assert_created_after(Build, build_max, build)
    if build.updated_at is None or not isinstance(build.updated_at, datetime):
        raise AssertionError("Build auto_now timestamp was not generated.")
    previous_updated = build.updated_at
    build.cpu = cpu
    time_module.sleep(0.03)
    build.save(update_fields=["cpu", "updated_at"])
    build.refresh_from_db()
    if build.cpu_id != cpu.pk or build.updated_at < previous_updated:
        raise AssertionError("Build update or auto_now timestamp did not round-trip.")
    _assert_integrity_error(
        "Build.user OneToOne",
        lambda: Build.objects.create(user=orm_user),
    )
    build_id = build.pk
    build.delete()
    if Build.objects.filter(pk=build_id).exists():
        raise AssertionError("Build delete did not remove the test row.")
    build = Build.objects.create(user=orm_user)
    _assert_created_after(Build, build_max, build)
    print("  Build CRUD, nullable slots, OneToOne uniqueness, auto_now: OK.")

    order_max = _max_pk(Order)
    direct_order = Order.objects.create(
        user=orm_user,
        phone_number="0500000000",
        requires_delivery=False,
        delivery_address="",
        payment_on_get=True,
        status="Oracle integration test",
    )
    _assert_created_after(Order, order_max, direct_order)
    if not isinstance(direct_order.created_timestamp, datetime):
        raise AssertionError("Order auto_now_add timestamp was not generated.")
    direct_order.refresh_from_db()
    if direct_order.delivery_address not in ("", None):
        raise AssertionError("Empty nullable TextField did not round-trip as empty/NULL.")
    direct_order.status = "Updated integration status"
    direct_order.delivery_address = None
    direct_order.save(update_fields=["status", "delivery_address"])
    direct_order.refresh_from_db()
    order_update_checks = {
        "status": direct_order.status == "Updated integration status",
        "delivery_address value normalized": direct_order.delivery_address in ("", None),
        "delivery_address SQL NULL": Order.objects.filter(
            pk=direct_order.pk,
            delivery_address__isnull=True,
        ).exists(),
    }
    print(f"  Order update field checks: {order_update_checks}")
    if not all(order_update_checks.values()):
        raise AssertionError(
            "Order TextField/status update did not round-trip; "
            f"observed status={direct_order.status!r}, "
            f"delivery_address={direct_order.delivery_address!r}."
        )

    item_max = _max_pk(OrderItem)
    direct_item = OrderItem.objects.create(
        order=direct_order,
        product=cpu,
        name=cpu.name,
        price=Decimal("900.00"),
        quantity=2,
    )
    _assert_created_after(OrderItem, item_max, direct_item)
    if not isinstance(direct_item.created_timestamp, datetime):
        raise AssertionError("OrderItem auto_now_add timestamp was not generated.")
    direct_item.price = Decimal("875.50")
    direct_item.quantity = 1
    direct_item.save(update_fields=["price", "quantity"])
    direct_item.refresh_from_db()
    if direct_item.price != Decimal("875.50") or direct_item.quantity != 1:
        raise AssertionError("OrderItem Decimal/quantity update did not round-trip.")
    direct_item_id = direct_item.pk
    direct_item.delete()
    if OrderItem.objects.filter(pk=direct_item_id).exists():
        raise AssertionError("OrderItem delete did not remove the test row.")
    cascading_item = OrderItem.objects.create(
        order=direct_order,
        product=None,
        name="Nullable product test",
        price=Decimal("0.00"),
        quantity=1,
    )
    if cascading_item.product_id is not None:
        raise AssertionError("Nullable OrderItem.product did not round-trip.")
    direct_order_id = direct_order.pk
    cascading_item_id = cascading_item.pk
    direct_order.delete()
    if Order.objects.filter(pk=direct_order_id).exists():
        raise AssertionError("Order delete did not remove the test order.")
    if OrderItem.objects.filter(pk=cascading_item_id).exists():
        raise AssertionError("Order cascade did not remove its test OrderItem.")
    guest_order = Order.objects.create(
        user=None,
        phone_number="0500000001",
        requires_delivery=False,
        delivery_address=None,
    )
    if guest_order.user_id is not None or guest_order.delivery_address is not None:
        raise AssertionError("Nullable Order fields did not round-trip.")
    guest_order.delete()
    print("  Order/OrderItem CRUD, Decimal, TextField, nullable FK and timestamps: OK.")

    viewed_max = _max_pk(RecentlyViewed)
    viewed = RecentlyViewed.objects.create(user=orm_user, product=cpu)
    _assert_created_after(RecentlyViewed, viewed_max, viewed)
    if not isinstance(viewed.viewed_at, datetime):
        raise AssertionError("RecentlyViewed auto_now_add timestamp was not generated.")
    _assert_integrity_error(
        "RecentlyViewed(user, product) uniqueness",
        lambda: RecentlyViewed.objects.create(user=orm_user, product=cpu),
    )
    viewed.product = ram
    viewed.save(update_fields=["product"])
    viewed.refresh_from_db()
    if viewed.product_id != ram.pk:
        raise AssertionError("RecentlyViewed product update did not round-trip.")
    viewed_id = viewed.pk
    viewed.delete()
    if RecentlyViewed.objects.filter(pk=viewed_id).exists():
        raise AssertionError("RecentlyViewed delete did not remove the test row.")
    print("  RecentlyViewed CRUD, uniqueness and timestamp: OK.")

    _assert_integrity_error(
        "User.username UNIQUE",
        lambda: User.objects.create_user(
            username=orm_user.username,
            password=user_password,
        ),
    )
    _assert_integrity_error(
        "Category.name UNIQUE",
        lambda: Category.objects.create(
            name=cpu_category.name,
            slug=f"oracle-it-{tag}-duplicate-name",
            model_name="CPU",
        ),
    )
    _assert_integrity_error(
        "Category.slug UNIQUE",
        lambda: Category.objects.create(
            name=f"Oracle IT {tag} duplicate slug",
            slug=cpu_category.slug,
            model_name="CPU",
        ),
    )
    _assert_integrity_error(
        "Product.name UNIQUE",
        lambda: Product.objects.create(
            name=cpu.name,
            slug=f"oracle-it-{tag}-duplicate-name-product",
            manufacturer="Oracle Integration Test",
            category=cpu_category,
        ),
    )
    _assert_integrity_error(
        "Product.slug UNIQUE",
        lambda: Product.objects.create(
            name=f"Oracle IT {tag} duplicate slug product",
            slug=cpu.slug,
            manufacturer="Oracle Integration Test",
            category=cpu_category,
        ),
    )

    print("  Unique constraints and valid foreign-key relations: OK.")

    test_api_registration(tag)
    test_api_business_operations(tag, orm_user, user_password, cpu, ram, build)

    try:
        with transaction.atomic():
            cpu_id = cpu.pk
            build_id = build.pk
            cpu_category.delete()
            if CPU.objects.filter(pk=cpu_id).exists() or Product.objects.filter(pk=cpu_id).exists():
                raise AssertionError("Category cascade left a CPU/Product row.")
            if Build.objects.filter(pk=build_id, cpu__isnull=False).exists():
                raise AssertionError("Category cascade did not SET NULL on Build.cpu.")
            raise SavepointRollback()
    except SavepointRollback:
        pass
    if not CPU.objects.filter(pk=cpu_id).exists():
        raise AssertionError("Savepoint rollback did not restore the test CPU.")
    print("  Category -> Product/subtype cascade and related SET NULL behavior: OK.")

    try:
        with transaction.atomic():
            user_id = orm_user.pk
            orm_user.delete()
            if User.objects.filter(pk=user_id).exists():
                raise AssertionError("User delete did not remove the test User.")
            if Build.objects.filter(user_id=user_id).exists():
                raise AssertionError("User delete did not cascade to test Build.")
            raise SavepointRollback()
    except SavepointRollback:
        pass
    if not User.objects.filter(pk=user_id).exists():
        raise AssertionError("Savepoint rollback did not restore the test User.")
    print("  Test User cascade behavior (rolled back to savepoint): OK.")

    if now.tzinfo is None:
        raise AssertionError("The test harness clock did not provide timezone data.")
    print("  ORM CRUD/API DML scenarios are ready for outer transaction rollback.")


def _assert_foreign_key_rejected_at_commit(
    alias: str,
    model: Any,
    values: dict[str, Any],
    marker_filter: dict[str, Any],
    label: str,
) -> None:
    from django.db import IntegrityError, transaction

    probe_pk = None
    was_rejected = False
    operation_error = None
    if model.objects.using("default").filter(**marker_filter).exists():
        raise RuntimeError(f"Foreign-key probe marker already exists for {label}.")

    try:
        with transaction.atomic(using=alias):
            probe = model.objects.using(alias).create(**values)
            probe_pk = probe.pk
    except IntegrityError:
        was_rejected = True
    except Exception as exc:
        operation_error = exc

    matches = model.objects.using("default").filter(**marker_filter)
    match_count = matches.count()
    if match_count > 1:
        raise RuntimeError(
            f"Found multiple rows matching the isolated FK probe marker for {label}; "
            "no cleanup was attempted."
        )
    if match_count == 1:
        persisted_pk = matches.values_list("pk", flat=True).get()
        if probe_pk is not None and int(persisted_pk) != int(probe_pk):
            raise RuntimeError(f"FK probe identity mismatch for {label}; no cleanup attempted.")
        matches.delete()
        if model.objects.using("default").filter(pk=persisted_pk).exists():
            raise RuntimeError(f"Could not remove the exact persisted FK probe for {label}.")
        if was_rejected:
            raise RuntimeError(
                f"{label} raised IntegrityError but its probe row persisted; state is uncertain."
            )
        if operation_error is not None:
            raise RuntimeError(
                f"{label} raised {type(operation_error).__name__} after persisting its probe; "
                "the exact test row was removed."
            ) from operation_error
        raise AssertionError(
            f"{label} accepted an invalid reference at commit; "
            "the exact isolated probe row was removed."
        )
    if operation_error is not None:
        raise RuntimeError(
            f"{label} failed for a reason other than a foreign-key IntegrityError: "
            f"{type(operation_error).__name__}: {str(operation_error)[:240]}"
        ) from operation_error
    if not was_rejected:
        raise AssertionError(f"{label} did not reject the invalid reference.")
    print(f"  Foreign key {label}: rejected at transaction commit.")


def run_foreign_key_constraint_tests(connection: Any, tag: str) -> None:
    from django.db import connections
    from carts.models import Cart
    from goods.models import Product
    from orders.models import Order, OrderItem

    alias = f"oracle_fk_b_{tag[:8]}"
    if alias in connections.databases:
        raise RuntimeError(f"Temporary connection alias already exists: {alias}")
    connections.databases[alias] = copy.deepcopy(connection.settings_dict)
    second = None
    try:
        second = connections[alias]
        second.ensure_connection()
        with second.cursor() as cursor:
            cursor.execute(
                "SELECT USER, SYS_CONTEXT('USERENV', 'SERVICE_NAME') FROM DUAL"
            )
            user, service = cursor.fetchone()
        if (
            str(user).upper() != EXPECTED_USER
            or EXPECTED_SERVICE.lower() not in str(service).lower()
        ):
            raise RuntimeError(
                f"FK probe connection reached unexpected target {user}/{service}."
            )

        missing_product_id = _max_pk(Product) + 1_000_000
        cart_marker = f"cgfk-{tag}"
        _assert_foreign_key_rejected_at_commit(
            alias,
            Cart,
            {
                "user": None,
                "product_id": missing_product_id,
                "quantity": 1,
                "session_key": cart_marker,
            },
            {
                "user__isnull": True,
                "product_id": missing_product_id,
                "session_key": cart_marker,
            },
            "Cart.product",
        )

        missing_order_id = _max_pk(Order) + 1_000_000
        item_marker = f"Oracle FK probe {tag}"
        _assert_foreign_key_rejected_at_commit(
            alias,
            OrderItem,
            {
                "order_id": missing_order_id,
                "product": None,
                "name": item_marker,
                "price": Decimal("1.00"),
                "quantity": 1,
            },
            {
                "order_id": missing_order_id,
                "product__isnull": True,
                "name": item_marker,
            },
            "OrderItem.order",
        )
    finally:
        try:
            if second is not None:
                second.close()
        finally:
            connections.databases.pop(alias, None)


def test_api_registration(tag: str) -> None:
    from django.test import Client
    from users.models import User

    client = Client(enforce_csrf_checks=True, raise_request_exception=False)
    username = f"cg_api_{tag}"
    email = f"api-{tag}@example.test"
    password = secrets.token_urlsafe(24) + "B8!"
    previous_max_user_id = _max_pk(User)
    payload = {
        "first_name": "Oracle",
        "last_name": "API",
        "username": username,
        "email": email,
        "password1": password,
        "password2": password,
    }

    response = _api_request(
        client,
        "POST",
        "/api/auth/register/",
        payload,
        expected_status=201,
    )
    if response.get("user", {}).get("username") != username:
        raise AssertionError("API registration response did not identify its test user.")
    user_id = int(response["user"]["id"])
    if user_id <= previous_max_user_id:
        raise AssertionError("API registration did not generate an ID above the prior max.")

    me = _api_request(client, "GET", "/api/auth/me/")
    if me.get("user", {}).get("id") != user_id:
        raise AssertionError("Registered test user was not authenticated in the session.")

    patched = _api_request(
        client,
        "PATCH",
        "/api/auth/me/",
        {
            "first_name": "Updated",
            "last_name": "Oracle",
            "username": username,
            "email": email,
        },
    )
    if patched.get("user", {}).get("first_name") != "Updated":
        raise AssertionError("API profile PATCH did not update the test user.")

    _api_request(client, "POST", "/api/auth/logout/", {}, expected_status=204)
    logged_out = _api_request(client, "GET", "/api/auth/me/")
    if logged_out.get("user") is not None:
        raise AssertionError("API logout did not clear the test session.")
    print("API register/login-session/profile PATCH/logout: OK (test account only).")


def test_api_business_operations(
    tag: str,
    user: Any,
    password: str,
    cpu: Any,
    ram: Any,
    build: Any,
) -> None:
    from django.test import Client

    from builder.models import Build
    from carts.models import Cart
    from goods.models import Product
    from orders.models import Order, OrderItem

    client = Client(enforce_csrf_checks=True, raise_request_exception=False)
    _api_request(client, "GET", "/api/auth/csrf/")
    login_result = _api_request(
        client,
        "POST",
        "/api/auth/login/",
        {"username": user.username, "password": password},
    )
    if int(login_result.get("user", {}).get("id", -1)) != user.pk:
        raise AssertionError("API login did not authenticate the isolated test user.")
    if _api_request(client, "GET", "/api/auth/me/").get("user", {}).get("id") != user.pk:
        raise AssertionError("API me endpoint did not return the isolated test user.")

    before_profile = _api_request(
        client,
        "PATCH",
        "/api/auth/me/",
        {
            "first_name": "API",
            "last_name": "Updated",
            "username": user.username,
            "email": f"api-profile-{tag}@example.test",
        },
    )
    if before_profile.get("user", {}).get("first_name") != "API":
        raise AssertionError("API profile update failed for the test user.")

    orders_before = _api_request(client, "GET", "/api/orders/")
    if orders_before != []:
        raise AssertionError("Isolated test user unexpectedly has existing orders.")

    build_response = _api_request(client, "GET", "/api/builder/")
    if not isinstance(build_response.get("slots"), dict):
        raise AssertionError("Builder GET response is missing slot data.")

    build_response = _api_request(
        client,
        "PUT",
        "/api/builder/cpu/",
        {"product_id": cpu.pk},
    )
    if build_response.get("slots", {}).get("cpu", {}).get("id") != cpu.pk:
        raise AssertionError("Builder PUT did not set the test CPU.")
    if build_response.get("total_price") != "900.00":
        raise AssertionError("Builder total did not apply the CPU discount.")

    options = _api_request(
        client,
        "GET",
        "/api/builder/cpu/options/?only_compatible=true",
    )
    if not isinstance(options, list):
        raise AssertionError("Builder slot options did not return a list.")

    _api_request(client, "POST", "/api/builder/add-to-cart/", {})
    cart_payload = _api_request(client, "GET", "/api/cart/")
    if len(cart_payload.get("items", [])) != 1:
        raise AssertionError("Builder add-to-cart did not add its test part.")

    _api_request(
        client,
        "POST",
        "/api/cart/items/",
        {"product_id": ram.pk},
    )
    ram_cart = Cart.objects.get(user=user, product_id=ram.pk)
    patched_cart = _api_request(
        client,
        "PATCH",
        f"/api/cart/items/{ram_cart.pk}/",
        {"quantity": 2},
    )
    if not any(
        item.get("id") == ram_cart.pk and item.get("quantity") == 2
        for item in patched_cart.get("items", [])
    ):
        raise AssertionError("Cart item PATCH did not set the test quantity.")

    _api_request(
        client,
        "DELETE",
        f"/api/cart/items/{ram_cart.pk}/",
    )
    if Cart.objects.filter(pk=ram_cart.pk).exists():
        raise AssertionError("Cart item DELETE did not remove the test cart row.")

    _api_request(
        client,
        "POST",
        "/api/cart/items/",
        {"product_id": ram.pk},
    )
    ram_cart = Cart.objects.get(user=user, product_id=ram.pk)

    _api_request(
        client,
        "DELETE",
        "/api/builder/cpu/",
    )
    _api_request(client, "PUT", "/api/builder/cpu/", {"product_id": cpu.pk})
    _api_request(client, "DELETE", "/api/builder/", {})
    if Build.objects.get(user=user).cpu_id is not None:
        raise AssertionError("Builder DELETE did not clear its test build.")
    _api_request(client, "PUT", "/api/builder/cpu/", {"product_id": cpu.pk})

    ram_cart.quantity = ram.quantity + 1
    ram_cart.save(update_fields=["quantity"])
    order_id_before_api = _max_pk(Order)
    before_failed_order = (
        Order.objects.count(),
        OrderItem.objects.count(),
        Product.objects.get(pk=cpu.pk).quantity,
        Product.objects.get(pk=ram.pk).quantity,
        Cart.objects.filter(user=user).count(),
    )
    failed_order = _api_request(
        client,
        "POST",
        "/api/orders/",
        {
            "phone_number": "0501234567",
            "requires_delivery": False,
            "delivery_address": "",
            "payment_on_get": False,
        },
        expected_status=400,
    )
    after_failed_order = (
        Order.objects.count(),
        OrderItem.objects.count(),
        Product.objects.get(pk=cpu.pk).quantity,
        Product.objects.get(pk=ram.pk).quantity,
        Cart.objects.filter(user=user).count(),
    )
    if before_failed_order != after_failed_order:
        raise AssertionError(
            "Failed API order left partial order/item/stock/cart changes: "
            f"{before_failed_order!r} != {after_failed_order!r}"
        )
    if not failed_order:
        raise AssertionError("Expected validation details from oversell rejection.")
    print("API order oversell rejected with full rollback: OK.")

    ram_cart.quantity = 1
    ram_cart.save(update_fields=["quantity"])
    successful_order = _api_request(
        client,
        "POST",
        "/api/orders/",
        {
            "phone_number": "0501234567",
            "requires_delivery": False,
            "delivery_address": "",
            "payment_on_get": True,
        },
        expected_status=201,
    )
    if successful_order.get("total_price") != "1050.00":
        raise AssertionError(
            f"Expected order total 1050.00, got {successful_order.get('total_price')!r}."
        )
    if len(successful_order.get("items", [])) != 2:
        raise AssertionError("API order did not create two test OrderItems.")
    if int(successful_order.get("id", 0)) <= order_id_before_api:
        raise AssertionError("API order did not generate an ID above the prior max.")
    if {
        str(item.get("total"))
        for item in successful_order["items"]
    } != {"900.00", "150.00"}:
        raise AssertionError("API order line totals did not reflect Decimal discounts.")
    if Cart.objects.filter(user=user).exists():
        raise AssertionError("Successful API order did not clear the test user's cart.")
    if (
        Product.objects.get(pk=cpu.pk).quantity != 9
        or Product.objects.get(pk=ram.pk).quantity != 9
    ):
        raise AssertionError("Successful API order did not update only test product stock.")
    user_orders = _api_request(client, "GET", "/api/orders/")
    if len(user_orders) != 1:
        raise AssertionError("Authenticated GET /api/orders/ did not return the test order.")
    print("API cart/build/order CRUD and multi-item Decimal total: OK.")

    _api_request(client, "POST", "/api/auth/logout/", {}, expected_status=204)
    print("API login/logout and authenticated endpoint coverage: OK.")


def run_concurrency_test(connection: Any, tag: str) -> None:
    from django.db import connections, transaction
    from goods.models import Category

    alias = f"oracle_it_b_{tag[:8]}"
    if alias in connections.databases:
        raise RuntimeError(f"Temporary connection alias already exists: {alias}")
    connections.databases[alias] = copy.deepcopy(connection.settings_dict)

    category_name = f"Oracle IT concurrency {tag}"
    category_slug = f"oracle-it-concurrency-{tag}"
    category = None
    thread = None
    connection_ready = threading.Event()
    select_started = threading.Event()
    select_returned = threading.Event()
    result: dict[str, Any] = {}

    def worker() -> None:
        second = None
        try:
            second = connections[alias]
            second.ensure_connection()
            with second.cursor() as cursor:
                cursor.execute(
                    "SELECT USER, SYS_CONTEXT('USERENV', 'SID'), "
                    "SYS_CONTEXT('USERENV', 'SERVICE_NAME') FROM DUAL"
                )
                user, sid, service = cursor.fetchone()
                if str(user).upper() != EXPECTED_USER:
                    raise RuntimeError(f"Second session connected as {user}.")
                if EXPECTED_SERVICE.lower() not in str(service).lower():
                    raise RuntimeError(f"Second session connected to unexpected service {service}.")
                result["b_sid"] = str(sid)
            connection_ready.set()

            def wait_for_update(execute_sql, sql, params, many, context):
                if "FOR UPDATE" in sql.upper():
                    result["b_execute_started_at"] = time.monotonic()
                    select_started.set()
                    sql = f"{sql.rstrip()} WAIT {LOCK_WAIT_SECONDS}"
                return execute_sql(sql, params, many, context)

            with second.execute_wrapper(wait_for_update):
                with transaction.atomic(using=alias):
                    row = (
                        Category.objects.using(alias)
                        .select_for_update()
                        .get(pk=category.pk)
                    )
                    result["wait_seconds"] = (
                        time.monotonic() - result["b_execute_started_at"]
                    )
                    result["value_seen_by_b"] = row.model_name
                    select_returned.set()
                    row.model_name = "CPU_B"
                    row.save(using=alias, update_fields=["model_name"])
            result["success"] = True
        except BaseException as exc:
            result["error"] = f"{type(exc).__name__}: {str(exc)[:240]}"
        finally:
            if second is not None:
                try:
                    second.close()
                except Exception as exc:
                    result["close_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"

    test_errors: list[str] = []
    try:
        category = Category.objects.create(
            name=category_name,
            slug=category_slug,
            model_name="CPU",
        )
        print(
            f"Committed isolated concurrency row: category_id={category.pk}, "
            f"marker={category_slug}"
        )
        with transaction.atomic():
            row_a = Category.objects.select_for_update().get(pk=category.pk)
            row_a.model_name = "CPU_A"
            row_a.save(update_fields=["model_name"])
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT SYS_CONTEXT('USERENV', 'SID') FROM DUAL"
                )
                result["a_sid"] = str(cursor.fetchone()[0])

            thread = threading.Thread(
                target=worker,
                name=f"oracle-row-lock-{tag[:8]}",
                daemon=True,
            )
            thread.start()
            if not connection_ready.wait(timeout=15):
                test_errors.append("Second Oracle session did not finish its preflight.")
            else:
                select_deadline = time.monotonic() + 15
                while not select_started.is_set():
                    if result.get("error"):
                        test_errors.append(
                            f"Transaction B failed before SELECT FOR UPDATE: "
                            f"{result['error']}"
                        )
                        break
                    remaining = select_deadline - time.monotonic()
                    if remaining <= 0:
                        test_errors.append(
                            "Transaction B did not start its ORM SELECT FOR UPDATE."
                        )
                        break
                    select_started.wait(min(0.1, remaining))
            if select_started.is_set():
                time.sleep(CONCURRENCY_WAIT_SECONDS)
                if select_returned.is_set():
                    test_errors.append(
                        "Transaction B returned from SELECT FOR UPDATE while A held the row."
                    )

        if thread is not None:
            thread.join(timeout=CONNECTION_JOIN_TIMEOUT_SECONDS)
            if thread.is_alive():
                raise ConcurrencyStateUnknown(
                    f"Concurrency thread is still waiting; do not delete the test row "
                    f"category_id={category.pk}, marker={category_slug}."
                )

        if result.get("error"):
            test_errors.append(f"Transaction B failed: {result['error']}")
        if result.get("close_error"):
            test_errors.append(f"Transaction B close failed: {result['close_error']}")
        if result.get("a_sid") == result.get("b_sid"):
            test_errors.append("The two transactions did not use independent Oracle sessions.")
        waited = float(result.get("wait_seconds", 0))
        if waited < CONCURRENCY_WAIT_SECONDS * 0.75:
            test_errors.append(
                f"Transaction B wait was only {waited:.3f}s; expected it to wait for A."
            )
        if result.get("value_seen_by_b") != "CPU_A":
            test_errors.append(
                "Transaction B did not observe A's committed value after acquiring the lock."
            )
        final_value = Category.objects.get(pk=category.pk).model_name
        if final_value != "CPU_B":
            test_errors.append(f"Unexpected final concurrency value: {final_value!r}.")

        print(
            f"Concurrency sessions: A_SID={result.get('a_sid')}, "
            f"B_SID={result.get('b_sid')}; "
            f"B wait={waited:.3f}s; B saw={result.get('value_seen_by_b')!r}; "
            f"final={final_value!r}."
        )
    finally:
        if thread is not None and thread.is_alive():
            # Keep the alias registered while the worker may still be using it.
            raise ConcurrencyStateUnknown(
                f"Concurrency session did not finish; test row remains at "
                f"category_id={category.pk}, marker={category_slug}."
            )
        try:
            if category is not None:
                expected_model_names = ("CPU_B",) if result.get("success") else ("CPU", "CPU_A")
                cleanup_concurrency_probe_row(
                    connection=connection,
                    category_pk=category.pk,
                    category_name=category_name,
                    category_slug=category_slug,
                    expected_model_names=expected_model_names,
                )
                print(f"Concurrency test row category_id={category.pk} removed and verified.")
        finally:
            # The worker owns and closes its thread-local connection. Do not
            # close that wrapper from this thread; only unregister the alias.
            connections.databases.pop(alias, None)

    if test_errors:
        raise RuntimeError("; ".join(test_errors))


def cleanup_concurrency_probe_row(
    *,
    connection: Any,
    category_pk: int,
    category_name: str,
    category_slug: str,
    expected_model_names: tuple[str, ...],
) -> None:
    """Lock, revalidate, and remove exactly one owned concurrency probe row."""
    from django.db import transaction
    from goods.models import Category, Product

    if not expected_model_names:
        raise ValueError("At least one expected concurrency probe model_name is required.")

    with transaction.atomic(using=connection.alias):
        try:
            row = (
                Category.objects.using(connection.alias)
                .select_for_update(nowait=True)
                .get(pk=category_pk)
            )
        except Category.DoesNotExist as exc:
            raise RuntimeError(
                f"Concurrency test row {category_pk} no longer exists; no deletion attempted."
            ) from exc

        if (
            row.pk != category_pk
            or row.name != category_name
            or row.slug != category_slug
            or row.model_name not in expected_model_names
        ):
            raise RuntimeError(
                f"Refusing to delete Category(pk={category_pk}): probe attributes changed "
                f"(name={row.name!r}, slug={row.slug!r}, model_name={row.model_name!r})."
            )

        if Product.objects.using(connection.alias).filter(category_id=category_pk).exists():
            raise RuntimeError(
                f"Refusing to delete Category(pk={category_pk}): related Product rows exist."
            )

        row.delete(using=connection.alias)
        if Category.objects.using(connection.alias).filter(pk=category_pk).exists():
            raise RuntimeError(
                f"Concurrency test row cleanup failed for category_id={category_pk}."
            )


def run_concurrent_oversell_test(connection: Any, tag: str) -> None:
    """Verify two concurrent POST /api/orders/ requests cannot oversell stock=1."""
    from decimal import Decimal
    from django.contrib.auth import get_user_model
    from django.contrib.sessions.models import Session
    from django.db import connections
    from django.test import Client
    from carts.models import Cart
    from goods.models import Category, Product
    from orders.models import Order, OrderItem

    User = get_user_model()
    category = None
    product = None
    user_a = None
    user_b = None
    barrier = threading.Barrier(2, timeout=15)
    results: dict[str, dict[str, Any]] = {}
    session_keys: list[str] = []

    def place_order(label: str, user: Any) -> None:
        try:
            client = Client()
            client.force_login(user)
            if client.session.session_key:
                session_keys.append(client.session.session_key)
            csrf = _csrf_token(client)
            barrier.wait()
            resp = client.post(
                "/api/orders/",
                data=json.dumps({
                    "phone_number": "0501234567",
                    "requires_delivery": False,
                    "delivery_address": "",
                    "payment_on_get": True,
                }),
                content_type="application/json",
                HTTP_HOST="localhost",
                HTTP_X_CSRFTOKEN=csrf,
            )
            results[label] = {"status": resp.status_code, "body": resp.content.decode("utf-8", errors="replace")[:200]}
        except BaseException as exc:
            results[label] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        finally:
            connections.close_all()

    try:
        user_a = User.objects.create_user(username=f"oracle_it_ov_a_{tag}", password="TestPassword123!")
        user_b = User.objects.create_user(username=f"oracle_it_ov_b_{tag}", password="TestPassword123!")
        category = Category.objects.create(
            name=f"Oracle IT oversell {tag}",
            slug=f"oracle-it-oversell-{tag}",
            model_name="Product",
        )
        product = Product.objects.create(
            name=f"Oracle IT oversell prod {tag}",
            slug=f"oracle-it-oversell-prod-{tag}",
            manufacturer="OracleIT",
            price=Decimal("100.00"),
            quantity=1,
            category=category,
        )
        Cart.objects.create(user=user_a, product=product, quantity=1)
        Cart.objects.create(user=user_b, product=product, quantity=1)

        t_a = threading.Thread(target=place_order, args=("A", user_a), daemon=True)
        t_b = threading.Thread(target=place_order, args=("B", user_b), daemon=True)
        t_a.start()
        t_b.start()
        t_a.join(timeout=CONNECTION_JOIN_TIMEOUT_SECONDS)
        t_b.join(timeout=CONNECTION_JOIN_TIMEOUT_SECONDS)

        if t_a.is_alive() or t_b.is_alive():
            raise RuntimeError("Concurrent oversell worker thread did not finish within timeout.")

        for label in ("A", "B"):
            if "error" in results.get(label, {}):
                raise RuntimeError(f"Concurrent oversell worker {label} failed: {results[label]['error']}")

        statuses = sorted([results["A"]["status"], results["B"]["status"]])
        if statuses != [201, 400]:
            raise RuntimeError(f"Expected [201, 400] for concurrent oversell, got {statuses}: {results}")

        product.refresh_from_db()
        if product.quantity != 0:
            raise RuntimeError(f"Expected product.quantity == 0 after concurrent oversell, got {product.quantity}")

        order_cnt = Order.objects.filter(user_id__in=[user_a.pk, user_b.pk]).count()
        item_cnt = OrderItem.objects.filter(product_id=product.pk).count()
        if order_cnt != 1 or item_cnt != 1:
            raise RuntimeError(f"Expected 1 Order and 1 OrderItem, got order_cnt={order_cnt}, item_cnt={item_cnt}")

        print(f"Concurrent oversell test passed: A={results['A']['status']}, B={results['B']['status']}, final_stock=0.")
    finally:
        if product is not None:
            OrderItem.objects.filter(product_id=product.pk).delete()
        user_ids = [u.pk for u in (user_a, user_b) if u is not None]
        if user_ids:
            Order.objects.filter(user_id__in=user_ids).delete()
            Cart.objects.filter(user_id__in=user_ids).delete()
        if product is not None:
            Product.objects.filter(pk=product.pk).delete()
        if category is not None:
            Category.objects.filter(pk=category.pk).delete()
        if user_ids:
            User.objects.filter(pk__in=user_ids).delete()
        if session_keys:
            Session.objects.filter(session_key__in=session_keys).delete()


def run_concurrent_builder_init_test(connection: Any, tag: str) -> None:
    """Verify two concurrent GET /api/builder/ requests initialize exactly one Build."""
    from django.contrib.auth import get_user_model
    from django.contrib.sessions.models import Session
    from django.db import connections
    from django.test import Client
    from builder.models import Build

    User = get_user_model()
    user = None
    session_keys: list[str] = []
    barrier = threading.Barrier(2, timeout=15)
    results: dict[str, dict[str, Any]] = {}

    def worker(label: str) -> None:
        try:
            client = Client()
            client.force_login(user)
            if client.session.session_key:
                session_keys.append(client.session.session_key)
            barrier.wait()
            resp = client.get("/api/builder/", HTTP_HOST="localhost")
            results[label] = {
                "status": resp.status_code,
                "data": resp.json() if resp.status_code == 200 else None,
            }
        except BaseException as exc:
            results[label] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        finally:
            connections.close_all()

    try:
        user = User.objects.create_user(username=f"oracle_it_bi_{tag}", password="TestPassword123!")
        if Build.objects.filter(user=user).count() != 0:
            raise RuntimeError("Expected 0 Builds before concurrent init test.")

        t_a = threading.Thread(target=worker, args=("A",), daemon=True)
        t_b = threading.Thread(target=worker, args=("B",), daemon=True)
        t_a.start()
        t_b.start()
        t_a.join(timeout=CONNECTION_JOIN_TIMEOUT_SECONDS)
        t_b.join(timeout=CONNECTION_JOIN_TIMEOUT_SECONDS)
        if t_a.is_alive() or t_b.is_alive():
            raise RuntimeError("Concurrent builder init worker thread did not finish within timeout.")

        for label in ("A", "B"):
            if "error" in results.get(label, {}):
                raise RuntimeError(f"Concurrent builder init worker {label} failed: {results[label]['error']}")

        if results["A"]["status"] != 200 or results["B"]["status"] != 200:
            raise RuntimeError(f"Expected both 200 for GET /api/builder/, got {results}")

        build_cnt = Build.objects.filter(user=user).count()
        if build_cnt != 1:
            raise RuntimeError(f"Expected exactly 1 Build after concurrent init, got {build_cnt}")

        print(f"Concurrent builder init test passed: A=200, B=200, builds=0->1.")
    finally:
        if user is not None:
            Build.objects.filter(user=user).delete()
            User.objects.filter(pk=user.pk).delete()
        if session_keys:
            Session.objects.filter(session_key__in=session_keys).delete()


def run_concurrent_builder_update_test(connection: Any, tag: str) -> None:
    """Verify two concurrent PUT /api/builder/<slot>/ requests keep Build consistent."""
    from decimal import Decimal
    from django.contrib.auth import get_user_model
    from django.contrib.sessions.models import Session
    from django.db import connections
    from django.test import Client
    from builder.models import Build
    from goods.models import Category, CPU, Case

    User = get_user_model()
    user = None
    build = None
    cat_cpu = None
    cat_case = None
    cpu_1 = None
    cpu_2 = None
    case_1 = None
    session_keys: list[str] = []

    def run_pair(slot_a: str, prod_a: int, slot_b: str, prod_b: int) -> dict[str, dict[str, Any]]:
        from unittest.mock import patch

        barrier = threading.Barrier(2, timeout=15)
        save_barrier = threading.Barrier(2, timeout=15)
        pair_results: dict[str, dict[str, Any]] = {}
        orig_save = Build.save

        def synced_save(self_build: Any, *args: Any, **kwargs: Any) -> Any:
            save_barrier.wait()
            return orig_save(self_build, *args, **kwargs)

        def worker(label: str, slot: str, product_id: int) -> None:
            try:
                client = Client()
                client.force_login(user)
                if client.session.session_key:
                    session_keys.append(client.session.session_key)
                csrf = _csrf_token(client)
                barrier.wait()
                resp = client.put(
                    f"/api/builder/{slot}/",
                    data=json.dumps({"product_id": product_id}),
                    content_type="application/json",
                    HTTP_HOST="localhost",
                    HTTP_X_CSRFTOKEN=csrf,
                )
                pair_results[label] = {"status": resp.status_code}
            except BaseException as exc:
                pair_results[label] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
            finally:
                connections.close_all()

        with patch.object(Build, "save", autospec=True, side_effect=synced_save):
            t_a = threading.Thread(target=worker, args=("A", slot_a, prod_a), daemon=True)
            t_b = threading.Thread(target=worker, args=("B", slot_b, prod_b), daemon=True)
            t_a.start()
            t_b.start()
            t_a.join(timeout=CONNECTION_JOIN_TIMEOUT_SECONDS)
            t_b.join(timeout=CONNECTION_JOIN_TIMEOUT_SECONDS)
        if t_a.is_alive() or t_b.is_alive():
            raise RuntimeError("Concurrent builder update worker thread did not finish within timeout.")
        for label in ("A", "B"):
            if "error" in pair_results.get(label, {}):
                raise RuntimeError(f"Concurrent builder update worker {label} failed: {pair_results[label]['error']}")
        return pair_results

    try:
        user = User.objects.create_user(username=f"oracle_it_bu_{tag}", password="TestPassword123!")
        build = Build.objects.create(user=user)
        cat_cpu = Category.objects.create(
            name=f"Oracle IT bu cpu {tag}",
            slug=f"oracle-it-bu-cpu-{tag}",
            model_name="CPU",
        )
        cat_case = Category.objects.create(
            name=f"Oracle IT bu case {tag}",
            slug=f"oracle-it-bu-case-{tag}",
            model_name="case",
        )
        cpu_1 = CPU.objects.create(
            name=f"Oracle IT bu cpu1 {tag}",
            slug=f"oracle-it-bu-cpu1-{tag}",
            manufacturer="AMD",
            price=Decimal("300.00"),
            quantity=5,
            category=cat_cpu,
            socket="AM5",
            cores=6,
            threads=12,
            base_clock=Decimal("3.70"),
            boost_clock=Decimal("4.60"),
            cache="32MB",
            lithography="5nm",
            thermal_design_power=65,
            integrated_graphics=True,
            hyperthreading=True,
        )
        cpu_2 = CPU.objects.create(
            name=f"Oracle IT bu cpu2 {tag}",
            slug=f"oracle-it-bu-cpu2-{tag}",
            manufacturer="AMD",
            price=Decimal("400.00"),
            quantity=5,
            category=cat_cpu,
            socket="AM5",
            cores=8,
            threads=16,
            base_clock=Decimal("4.20"),
            boost_clock=Decimal("5.00"),
            cache="32MB",
            lithography="5nm",
            thermal_design_power=105,
            integrated_graphics=True,
            hyperthreading=True,
        )
        case_1 = Case.objects.create(
            name=f"Oracle IT bu case1 {tag}",
            slug=f"oracle-it-bu-case1-{tag}",
            manufacturer="Fractal",
            price=Decimal("120.00"),
            quantity=5,
            category=cat_case,
            form_factor="ATX",
            material="Steel",
            front_panel_ports="USB 3.0",
            drive_bays=2,
            expansion_slots=7,
            cooling_system="3x120mm",
            side_panel_window=True,
            rgb_lighting=False,
            dimensions="400x200x450",
            weight=Decimal("7.50"),
        )

        # Scenario 1: different slots (cpu and case) concurrently — both must be preserved
        res1 = run_pair("cpu", cpu_1.pk, "case", case_1.pk)
        if res1["A"]["status"] != 200 or res1["B"]["status"] != 200:
            raise RuntimeError(f"Expected both 200 for different slots, got {res1}")
        build.refresh_from_db()
        if build.cpu_id != cpu_1.pk or build.case_id != case_1.pk:
            raise RuntimeError(
                f"Lost update detected after S1: expected (cpu={cpu_1.pk}, case={case_1.pk}), "
                f"got (cpu={build.cpu_id}, case={build.case_id})"
            )
        s1_state = (build.cpu_id, build.case_id)

        # Scenario 2: same slot (cpu) with two valid CPUs concurrently
        res2 = run_pair("cpu", cpu_1.pk, "cpu", cpu_2.pk)
        if res2["A"]["status"] != 200 or res2["B"]["status"] != 200:
            raise RuntimeError(f"Expected both 200 for same slot, got {res2}")
        build.refresh_from_db()
        if build.cpu_id not in (cpu_1.pk, cpu_2.pk):
            raise RuntimeError(f"Unexpected cpu_id after S2: {build.cpu_id}")

        print(
            f"Concurrent builder update test passed: S1=(200,200)->{s1_state}, "
            f"S2=(200,200)->cpu={build.cpu_id}."
        )
    finally:
        if build is not None:
            Build.objects.filter(pk=build.pk).delete()
        cpu_ids = [c.pk for c in (cpu_1, cpu_2) if c is not None]
        if cpu_ids:
            CPU.objects.filter(pk__in=cpu_ids).delete()
        if case_1 is not None:
            Case.objects.filter(pk=case_1.pk).delete()
        cat_ids = [c.pk for c in (cat_cpu, cat_case) if c is not None]
        if cat_ids:
            Category.objects.filter(pk__in=cat_ids).delete()
        if user is not None:
            User.objects.filter(pk=user.pk).delete()
        if session_keys:
            Session.objects.filter(session_key__in=session_keys).delete()


def run_concurrent_builder_init_test(connection: Any, tag: str) -> None:
    """Verify two concurrent GET /api/builder/ requests initialize exactly one Build."""
    from django.contrib.auth import get_user_model
    from django.contrib.sessions.models import Session
    from django.db import connections
    from django.test import Client
    from builder.models import Build

    User = get_user_model()
    user = None
    session_keys: list[str] = []
    barrier = threading.Barrier(2, timeout=15)
    results: dict[str, dict[str, Any]] = {}

    def worker(label: str) -> None:
        try:
            client = Client()
            client.force_login(user)
            if client.session.session_key:
                session_keys.append(client.session.session_key)
            barrier.wait()
            resp = client.get("/api/builder/", HTTP_HOST="localhost")
            results[label] = {
                "status": resp.status_code,
                "data": resp.json() if resp.status_code == 200 else None,
            }
        except BaseException as exc:
            results[label] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        finally:
            connections.close_all()

    try:
        user = User.objects.create_user(username=f"oracle_it_bi_{tag}", password="TestPassword123!")
        if Build.objects.filter(user=user).count() != 0:
            raise RuntimeError("Expected 0 Builds before concurrent init test.")

        t_a = threading.Thread(target=worker, args=("A",), daemon=True)
        t_b = threading.Thread(target=worker, args=("B",), daemon=True)
        t_a.start()
        t_b.start()
        t_a.join(timeout=CONNECTION_JOIN_TIMEOUT_SECONDS)
        t_b.join(timeout=CONNECTION_JOIN_TIMEOUT_SECONDS)
        if t_a.is_alive() or t_b.is_alive():
            raise RuntimeError("Concurrent builder init worker thread did not finish within timeout.")

        for label in ("A", "B"):
            if "error" in results.get(label, {}):
                raise RuntimeError(f"Concurrent builder init worker {label} failed: {results[label]['error']}")

        if results["A"]["status"] != 200 or results["B"]["status"] != 200:
            raise RuntimeError(f"Expected both 200 for GET /api/builder/, got {results}")

        build_cnt = Build.objects.filter(user=user).count()
        if build_cnt != 1:
            raise RuntimeError(f"Expected exactly 1 Build after concurrent init, got {build_cnt}")

        print(f"Concurrent builder init test passed: A=200, B=200, builds=0->1.")
    finally:
        if user is not None:
            Build.objects.filter(user=user).delete()
            User.objects.filter(pk=user.pk).delete()
        if session_keys:
            Session.objects.filter(session_key__in=session_keys).delete()


def run_multi_item_oversell_rollback_test(connection: Any, tag: str) -> None:
    """Verify POST /api/orders/ rolls back a multi-item order when one item lacks stock."""
    from decimal import Decimal
    from django.contrib.auth import get_user_model
    from django.contrib.sessions.models import Session
    from django.test import Client
    from carts.models import Cart
    from goods.models import Category, Product
    from orders.models import Order, OrderItem

    User = get_user_model()
    user = None
    category = None
    product_1 = None
    product_2 = None
    session_key = None

    try:
        user = User.objects.create_user(username=f"oracle_it_mo_{tag}", password="TestPassword123!")
        category = Category.objects.create(
            name=f"Oracle IT multi oversell {tag}",
            slug=f"oracle-it-multi-oversell-{tag}",
            model_name="Product",
        )
        product_1 = Product.objects.create(
            name=f"Oracle IT mo prod1 {tag}",
            slug=f"oracle-it-mo-prod1-{tag}",
            manufacturer="OracleIT",
            price=Decimal("100.00"),
            quantity=5,
            category=category,
        )
        product_2 = Product.objects.create(
            name=f"Oracle IT mo prod2 {tag}",
            slug=f"oracle-it-mo-prod2-{tag}",
            manufacturer="OracleIT",
            price=Decimal("200.00"),
            quantity=1,
            category=category,
        )
        Cart.objects.create(user=user, product=product_1, quantity=2)
        Cart.objects.create(user=user, product=product_2, quantity=2)

        client = Client()
        client.force_login(user)
        session_key = client.session.session_key
        csrf = _csrf_token(client)
        resp = client.post(
            "/api/orders/",
            data=json.dumps({
                "phone_number": "0501234567",
                "requires_delivery": False,
                "delivery_address": "",
                "payment_on_get": True,
            }),
            content_type="application/json",
            HTTP_HOST="localhost",
            HTTP_X_CSRFTOKEN=csrf,
        )
        body_text = resp.content.decode("utf-8", errors="replace")
        if resp.status_code != 400 or "Not enough" not in body_text:
            raise RuntimeError(f"Expected 400 with 'Not enough', got {resp.status_code}: {body_text[:200]}")

        order_cnt = Order.objects.filter(user=user).count()
        item_cnt = OrderItem.objects.filter(product_id__in=[product_1.pk, product_2.pk]).count()
        cart_cnt = Cart.objects.filter(user=user).count()
        product_1.refresh_from_db()
        product_2.refresh_from_db()

        if order_cnt != 0 or item_cnt != 0:
            raise RuntimeError(f"Partial order leaked after rollback: order_cnt={order_cnt}, item_cnt={item_cnt}")
        if product_1.quantity != 5 or product_2.quantity != 1:
            raise RuntimeError(f"Stock mutated after rollback: p1={product_1.quantity}, p2={product_2.quantity}")
        if cart_cnt != 2:
            raise RuntimeError(f"Cart mutated after rollback: cart_cnt={cart_cnt}")

        print(
            f"Multi-item oversell rollback test passed: status={resp.status_code}, "
            f"p1_stock=5->5, p2_stock=1->1, cart=2->2, orders=0, items=0."
        )
    finally:
        if user is not None:
            Cart.objects.filter(user=user).delete()
        if product_1 is not None or product_2 is not None:
            pids = [p.pk for p in (product_1, product_2) if p is not None]
            OrderItem.objects.filter(product_id__in=pids).delete()
            Product.objects.filter(pk__in=pids).delete()
        if user is not None:
            Order.objects.filter(user=user).delete()
            User.objects.filter(pk=user.pk).delete()
        if category is not None:
            Category.objects.filter(pk=category.pk).delete()
        if session_key:
            Session.objects.filter(session_key=session_key).delete()


def run_concurrent_cart_update_test(connection: Any, tag: str) -> None:
    """Verify two concurrent PATCH /api/cart/items/<id>/ requests preserve valid quantity and stock bounds."""
    from decimal import Decimal
    from django.contrib.auth import get_user_model
    from django.contrib.sessions.models import Session
    from django.db import connections
    from django.test import Client
    from carts.models import Cart
    from goods.models import Category, Product

    User = get_user_model()
    user = None
    category = None
    product = None
    cart_item = None
    session_keys: list[str] = []

    def run_pair(qty_a: int, qty_b: int) -> dict[str, dict[str, Any]]:
        barrier = threading.Barrier(2, timeout=15)
        pair_results: dict[str, dict[str, Any]] = {}

        def worker(label: str, qty: int) -> None:
            try:
                client = Client()
                client.force_login(user)
                if client.session.session_key:
                    session_keys.append(client.session.session_key)
                csrf = _csrf_token(client)
                barrier.wait()
                resp = client.patch(
                    f"/api/cart/items/{cart_item.pk}/",
                    data=json.dumps({"quantity": qty}),
                    content_type="application/json",
                    HTTP_HOST="localhost",
                    HTTP_X_CSRFTOKEN=csrf,
                )
                pair_results[label] = {"status": resp.status_code}
            except BaseException as exc:
                pair_results[label] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
            finally:
                connections.close_all()

        t_a = threading.Thread(target=worker, args=("A", qty_a), daemon=True)
        t_b = threading.Thread(target=worker, args=("B", qty_b), daemon=True)
        t_a.start()
        t_b.start()
        t_a.join(timeout=CONNECTION_JOIN_TIMEOUT_SECONDS)
        t_b.join(timeout=CONNECTION_JOIN_TIMEOUT_SECONDS)
        if t_a.is_alive() or t_b.is_alive():
            raise RuntimeError("Concurrent cart update worker thread did not finish within timeout.")
        for label in ("A", "B"):
            if "error" in pair_results.get(label, {}):
                raise RuntimeError(f"Concurrent cart update worker {label} failed: {pair_results[label]['error']}")
        return pair_results

    try:
        user = User.objects.create_user(username=f"oracle_it_cu_{tag}", password="TestPassword123!")
        category = Category.objects.create(
            name=f"Oracle IT cart update {tag}",
            slug=f"oracle-it-cart-update-{tag}",
            model_name="Product",
        )
        product = Product.objects.create(
            name=f"Oracle IT cu prod {tag}",
            slug=f"oracle-it-cu-prod-{tag}",
            manufacturer="OracleIT",
            price=Decimal("100.00"),
            quantity=5,
            category=category,
        )
        cart_item = Cart.objects.create(user=user, product=product, quantity=1)

        # Scenario 1: two valid absolute updates (2 and 3)
        res1 = run_pair(2, 3)
        if res1["A"]["status"] != 200 or res1["B"]["status"] != 200:
            raise RuntimeError(f"Expected both 200 for valid cart updates, got {res1}")
        cart_item.refresh_from_db()
        if cart_item.quantity not in (2, 3):
            raise RuntimeError(f"Unexpected cart quantity after valid concurrent updates: {cart_item.quantity}")
        qty_after_s1 = cart_item.quantity

        # Scenario 2: one valid (4) and one over-stock (6 > stock=5)
        res2 = run_pair(4, 6)
        if res2["A"]["status"] != 200 or res2["B"]["status"] != 400:
            raise RuntimeError(f"Expected A=200, B=400 for over-stock concurrent update, got {res2}")
        cart_item.refresh_from_db()
        product.refresh_from_db()
        if cart_item.quantity != 4 or product.quantity != 5:
            raise RuntimeError(
                f"Expected cart_item.quantity=4 and product.quantity=5, "
                f"got cart={cart_item.quantity}, stock={product.quantity}"
            )

        print(
            f"Concurrent cart update test passed: S1=(200,200)->qty={qty_after_s1}, "
            f"S2=(200,400)->qty=4, stock=5->5."
        )
    finally:
        if user is not None:
            Cart.objects.filter(user=user).delete()
        if product is not None:
            Product.objects.filter(pk=product.pk).delete()
        if category is not None:
            Category.objects.filter(pk=category.pk).delete()
        if user is not None:
            User.objects.filter(pk=user.pk).delete()
        if session_keys:
            Session.objects.filter(session_key__in=session_keys).delete()


def run_concurrent_builder_init_test(connection: Any, tag: str) -> None:
    """Verify two concurrent GET /api/builder/ requests initialize exactly one Build."""
    from django.contrib.auth import get_user_model
    from django.contrib.sessions.models import Session
    from django.db import connections
    from django.test import Client
    from builder.models import Build

    User = get_user_model()
    user = None
    session_keys: list[str] = []
    barrier = threading.Barrier(2, timeout=15)
    results: dict[str, dict[str, Any]] = {}

    def worker(label: str) -> None:
        try:
            client = Client()
            client.force_login(user)
            if client.session.session_key:
                session_keys.append(client.session.session_key)
            barrier.wait()
            resp = client.get("/api/builder/", HTTP_HOST="localhost")
            results[label] = {
                "status": resp.status_code,
                "data": resp.json() if resp.status_code == 200 else None,
            }
        except BaseException as exc:
            results[label] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        finally:
            connections.close_all()

    try:
        user = User.objects.create_user(username=f"oracle_it_bi_{tag}", password="TestPassword123!")
        if Build.objects.filter(user=user).count() != 0:
            raise RuntimeError("Expected 0 Builds before concurrent init test.")

        t_a = threading.Thread(target=worker, args=("A",), daemon=True)
        t_b = threading.Thread(target=worker, args=("B",), daemon=True)
        t_a.start()
        t_b.start()
        t_a.join(timeout=CONNECTION_JOIN_TIMEOUT_SECONDS)
        t_b.join(timeout=CONNECTION_JOIN_TIMEOUT_SECONDS)
        if t_a.is_alive() or t_b.is_alive():
            raise RuntimeError("Concurrent builder init worker thread did not finish within timeout.")

        for label in ("A", "B"):
            if "error" in results.get(label, {}):
                raise RuntimeError(f"Concurrent builder init worker {label} failed: {results[label]['error']}")

        if results["A"]["status"] != 200 or results["B"]["status"] != 200:
            raise RuntimeError(f"Expected both 200 for GET /api/builder/, got {results}")

        build_cnt = Build.objects.filter(user=user).count()
        if build_cnt != 1:
            raise RuntimeError(f"Expected exactly 1 Build after concurrent init, got {build_cnt}")

        print(f"Concurrent builder init test passed: A=200, B=200, builds=0->1.")
    finally:
        if user is not None:
            Build.objects.filter(user=user).delete()
            User.objects.filter(pk=user.pk).delete()
        if session_keys:
            Session.objects.filter(session_key__in=session_keys).delete()


def run_concurrent_builder_update_test(connection: Any, tag: str) -> None:
    """Verify two concurrent PUT /api/builder/<slot>/ requests keep Build consistent."""
    from decimal import Decimal
    from django.contrib.auth import get_user_model
    from django.contrib.sessions.models import Session
    from django.db import connections
    from django.test import Client
    from builder.models import Build
    from goods.models import Category, CPU, Case

    User = get_user_model()
    user = None
    build = None
    cat_cpu = None
    cat_case = None
    cpu_1 = None
    cpu_2 = None
    case_1 = None
    session_keys: list[str] = []

    def run_pair(slot_a: str, prod_a: int, slot_b: str, prod_b: int) -> dict[str, dict[str, Any]]:
        from unittest.mock import patch

        barrier = threading.Barrier(2, timeout=15)
        save_barrier = threading.Barrier(2, timeout=15)
        pair_results: dict[str, dict[str, Any]] = {}
        orig_save = Build.save

        def synced_save(self_build: Any, *args: Any, **kwargs: Any) -> Any:
            save_barrier.wait()
            return orig_save(self_build, *args, **kwargs)

        def worker(label: str, slot: str, product_id: int) -> None:
            try:
                client = Client()
                client.force_login(user)
                if client.session.session_key:
                    session_keys.append(client.session.session_key)
                csrf = _csrf_token(client)
                barrier.wait()
                resp = client.put(
                    f"/api/builder/{slot}/",
                    data=json.dumps({"product_id": product_id}),
                    content_type="application/json",
                    HTTP_HOST="localhost",
                    HTTP_X_CSRFTOKEN=csrf,
                )
                pair_results[label] = {"status": resp.status_code}
            except BaseException as exc:
                pair_results[label] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
            finally:
                connections.close_all()

        with patch.object(Build, "save", autospec=True, side_effect=synced_save):
            t_a = threading.Thread(target=worker, args=("A", slot_a, prod_a), daemon=True)
            t_b = threading.Thread(target=worker, args=("B", slot_b, prod_b), daemon=True)
            t_a.start()
            t_b.start()
            t_a.join(timeout=CONNECTION_JOIN_TIMEOUT_SECONDS)
            t_b.join(timeout=CONNECTION_JOIN_TIMEOUT_SECONDS)
        if t_a.is_alive() or t_b.is_alive():
            raise RuntimeError("Concurrent builder update worker thread did not finish within timeout.")
        for label in ("A", "B"):
            if "error" in pair_results.get(label, {}):
                raise RuntimeError(f"Concurrent builder update worker {label} failed: {pair_results[label]['error']}")
        return pair_results

    try:
        user = User.objects.create_user(username=f"oracle_it_bu_{tag}", password="TestPassword123!")
        build = Build.objects.create(user=user)
        cat_cpu = Category.objects.create(
            name=f"Oracle IT bu cpu {tag}",
            slug=f"oracle-it-bu-cpu-{tag}",
            model_name="CPU",
        )
        cat_case = Category.objects.create(
            name=f"Oracle IT bu case {tag}",
            slug=f"oracle-it-bu-case-{tag}",
            model_name="case",
        )
        cpu_1 = CPU.objects.create(
            name=f"Oracle IT bu cpu1 {tag}",
            slug=f"oracle-it-bu-cpu1-{tag}",
            manufacturer="AMD",
            price=Decimal("300.00"),
            quantity=5,
            category=cat_cpu,
            socket="AM5",
            cores=6,
            threads=12,
            base_clock=Decimal("3.70"),
            boost_clock=Decimal("4.60"),
            cache="32MB",
            lithography="5nm",
            thermal_design_power=65,
            integrated_graphics=True,
            hyperthreading=True,
        )
        cpu_2 = CPU.objects.create(
            name=f"Oracle IT bu cpu2 {tag}",
            slug=f"oracle-it-bu-cpu2-{tag}",
            manufacturer="AMD",
            price=Decimal("400.00"),
            quantity=5,
            category=cat_cpu,
            socket="AM5",
            cores=8,
            threads=16,
            base_clock=Decimal("4.20"),
            boost_clock=Decimal("5.00"),
            cache="32MB",
            lithography="5nm",
            thermal_design_power=105,
            integrated_graphics=True,
            hyperthreading=True,
        )
        case_1 = Case.objects.create(
            name=f"Oracle IT bu case1 {tag}",
            slug=f"oracle-it-bu-case1-{tag}",
            manufacturer="Fractal",
            price=Decimal("120.00"),
            quantity=5,
            category=cat_case,
            form_factor="ATX",
            material="Steel",
            front_panel_ports="USB 3.0",
            drive_bays=2,
            expansion_slots=7,
            cooling_system="3x120mm",
            side_panel_window=True,
            rgb_lighting=False,
            dimensions="400x200x450",
            weight=Decimal("7.50"),
        )

        # Scenario 1: different slots (cpu and case) concurrently — both must be preserved
        res1 = run_pair("cpu", cpu_1.pk, "case", case_1.pk)
        if res1["A"]["status"] != 200 or res1["B"]["status"] != 200:
            raise RuntimeError(f"Expected both 200 for different slots, got {res1}")
        build.refresh_from_db()
        if build.cpu_id != cpu_1.pk or build.case_id != case_1.pk:
            raise RuntimeError(
                f"Lost update detected after S1: expected (cpu={cpu_1.pk}, case={case_1.pk}), "
                f"got (cpu={build.cpu_id}, case={build.case_id})"
            )
        s1_state = (build.cpu_id, build.case_id)

        # Scenario 2: same slot (cpu) with two valid CPUs concurrently
        res2 = run_pair("cpu", cpu_1.pk, "cpu", cpu_2.pk)
        if res2["A"]["status"] != 200 or res2["B"]["status"] != 200:
            raise RuntimeError(f"Expected both 200 for same slot, got {res2}")
        build.refresh_from_db()
        if build.cpu_id not in (cpu_1.pk, cpu_2.pk):
            raise RuntimeError(f"Unexpected cpu_id after S2: {build.cpu_id}")

        print(
            f"Concurrent builder update test passed: S1=(200,200)->{s1_state}, "
            f"S2=(200,200)->cpu={build.cpu_id}."
        )
    finally:
        if build is not None:
            Build.objects.filter(pk=build.pk).delete()
        cpu_ids = [c.pk for c in (cpu_1, cpu_2) if c is not None]
        if cpu_ids:
            CPU.objects.filter(pk__in=cpu_ids).delete()
        if case_1 is not None:
            Case.objects.filter(pk=case_1.pk).delete()
        cat_ids = [c.pk for c in (cat_cpu, cat_case) if c is not None]
        if cat_ids:
            Category.objects.filter(pk__in=cat_ids).delete()
        if user is not None:
            User.objects.filter(pk=user.pk).delete()
        if session_keys:
            Session.objects.filter(session_key__in=session_keys).delete()


def run_concurrent_builder_init_test(connection: Any, tag: str) -> None:
    """Verify two concurrent GET /api/builder/ requests initialize exactly one Build."""
    from django.contrib.auth import get_user_model
    from django.contrib.sessions.models import Session
    from django.db import connections
    from django.test import Client
    from builder.models import Build

    User = get_user_model()
    user = None
    session_keys: list[str] = []
    barrier = threading.Barrier(2, timeout=15)
    results: dict[str, dict[str, Any]] = {}

    def worker(label: str) -> None:
        try:
            client = Client()
            client.force_login(user)
            if client.session.session_key:
                session_keys.append(client.session.session_key)
            barrier.wait()
            resp = client.get("/api/builder/", HTTP_HOST="localhost")
            results[label] = {
                "status": resp.status_code,
                "data": resp.json() if resp.status_code == 200 else None,
            }
        except BaseException as exc:
            results[label] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        finally:
            connections.close_all()

    try:
        user = User.objects.create_user(username=f"oracle_it_bi_{tag}", password="TestPassword123!")
        if Build.objects.filter(user=user).count() != 0:
            raise RuntimeError("Expected 0 Builds before concurrent init test.")

        t_a = threading.Thread(target=worker, args=("A",), daemon=True)
        t_b = threading.Thread(target=worker, args=("B",), daemon=True)
        t_a.start()
        t_b.start()
        t_a.join(timeout=CONNECTION_JOIN_TIMEOUT_SECONDS)
        t_b.join(timeout=CONNECTION_JOIN_TIMEOUT_SECONDS)
        if t_a.is_alive() or t_b.is_alive():
            raise RuntimeError("Concurrent builder init worker thread did not finish within timeout.")

        for label in ("A", "B"):
            if "error" in results.get(label, {}):
                raise RuntimeError(f"Concurrent builder init worker {label} failed: {results[label]['error']}")

        if results["A"]["status"] != 200 or results["B"]["status"] != 200:
            raise RuntimeError(f"Expected both 200 for GET /api/builder/, got {results}")

        build_cnt = Build.objects.filter(user=user).count()
        if build_cnt != 1:
            raise RuntimeError(f"Expected exactly 1 Build after concurrent init, got {build_cnt}")

        print(f"Concurrent builder init test passed: A=200, B=200, builds=0->1.")
    finally:
        if user is not None:
            Build.objects.filter(user=user).delete()
            User.objects.filter(pk=user.pk).delete()
        if session_keys:
            Session.objects.filter(session_key__in=session_keys).delete()


GLOBAL_LOCK_ALIAS = "oracle_it_global_lock"
GLOBAL_LOCK_CATEGORY_SLUG = "processors"
GLOBAL_LOCK_CATEGORY_NAME = "Processors"
GLOBAL_LOCK_CATEGORY_MODEL_NAME = "CPU"
CONCURRENCY_PROBE_SLUG_PREFIX = "oracle-it-concurrency-"
CONCURRENCY_PROBE_NAME_PREFIX = "Oracle IT concurrency "
CONCURRENCY_PROBE_MODEL_NAMES = ("CPU", "CPU_A", "CPU_B")


class GlobalTestLockBusyError(RuntimeError):
    """Raised when another write-integration run already holds the global Oracle lock."""


def acquire_global_test_lock(connection: Any) -> Any:
    """Acquire an exclusive Oracle row lock on a stable baseline Category row."""
    from django.db import DatabaseError, connections
    from goods.models import Category

    if GLOBAL_LOCK_ALIAS in connections.databases:
        raise RuntimeError(f"Global lock connection alias already exists: {GLOBAL_LOCK_ALIAS}")
    lock_conn = None
    try:
        connections.databases[GLOBAL_LOCK_ALIAS] = copy.deepcopy(connection.settings_dict)
        lock_conn = connections[GLOBAL_LOCK_ALIAS]
        lock_conn.ensure_connection()
        lock_conn.set_autocommit(False)
        rows = list(
            Category.objects.using(GLOBAL_LOCK_ALIAS)
            .select_for_update(nowait=True)
            .filter(
                slug=GLOBAL_LOCK_CATEGORY_SLUG,
                name=GLOBAL_LOCK_CATEGORY_NAME,
                model_name=GLOBAL_LOCK_CATEGORY_MODEL_NAME,
            )
        )
        if len(rows) != 1:
            raise RuntimeError(
                f"Expected exactly 1 stable lock Category row "
                f"(slug={GLOBAL_LOCK_CATEGORY_SLUG!r}), found {len(rows)}."
            )
        print(f"Acquired global Oracle test lock on Category(pk={rows[0].pk}, slug={GLOBAL_LOCK_CATEGORY_SLUG!r}).")
        return lock_conn
    except DatabaseError as exc:
        release_global_test_lock(lock_conn)
        if "ORA-00054" in str(exc):
            raise GlobalTestLockBusyError(
                "Another write-integration instance already holds the global Oracle lock (ORA-00054)."
            ) from exc
        raise
    except Exception:
        release_global_test_lock(lock_conn)
        raise


def release_global_test_lock(lock_conn: Any, *, raise_on_error: bool = False) -> None:
    """Rollback and close the dedicated global lock connection without masking prior errors."""
    from django.db import connections

    errors: list[str] = []
    try:
        if lock_conn is not None:
            try:
                lock_conn.rollback()
            except Exception as exc:
                msg = f"global Oracle lock rollback failed: {type(exc).__name__}: {exc}"
                errors.append(msg)
                print(f"Warning: {msg}", file=sys.stderr)
            finally:
                try:
                    lock_conn.close()
                except Exception as exc:
                    msg = f"global Oracle lock close failed: {type(exc).__name__}: {exc}"
                    errors.append(msg)
                    print(f"Warning: {msg}", file=sys.stderr)
    finally:
        connections.databases.pop(GLOBAL_LOCK_ALIAS, None)
        try:
            del connections[GLOBAL_LOCK_ALIAS]
        except (KeyError, AttributeError):
            pass

    if raise_on_error and errors:
        raise RuntimeError("; ".join(errors))


def cleanup_stale_concurrency_probe_rows(connection: Any) -> int:
    """Remove leftover concurrency probe Category rows after global lock acquisition."""
    from django.db import transaction
    from goods.models import Category, Product

    unexpected_relations = [
        rel.related_model.__name__
        for rel in Category._meta.related_objects
        if rel.related_model is not Product
    ]
    if unexpected_relations:
        raise RuntimeError(
            f"Refusing to clean up Category rows: unexpected related models {unexpected_relations}."
        )

    candidate_pks = list(
        Category.objects.using(connection.alias)
        .filter(
            slug__startswith=CONCURRENCY_PROBE_SLUG_PREFIX,
            name__startswith=CONCURRENCY_PROBE_NAME_PREFIX,
            model_name__in=CONCURRENCY_PROBE_MODEL_NAMES,
        )
        .values_list("pk", flat=True)
    )
    removed = 0
    for pk in candidate_pks:
        with transaction.atomic(using=connection.alias):
            try:
                row = (
                    Category.objects.using(connection.alias)
                    .select_for_update(nowait=True)
                    .get(pk=pk)
                )
            except Category.DoesNotExist:
                continue
            if not (
                row.slug.startswith(CONCURRENCY_PROBE_SLUG_PREFIX)
                and row.name.startswith(CONCURRENCY_PROBE_NAME_PREFIX)
                and row.model_name in CONCURRENCY_PROBE_MODEL_NAMES
            ):
                raise RuntimeError(
                    f"Refusing to delete Category(pk={row.pk}): attributes do not match concurrency probe marker."
                )
            if Product.objects.using(connection.alias).filter(category_id=row.pk).exists():
                raise RuntimeError(
                    f"Refusing to delete Category(pk={row.pk}): related Product rows exist."
                )
            row.delete()
            removed += 1
    if removed:
        print(f"Cleaned up {removed} stale concurrency probe Category row(s).")
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--setup-credentials",
        action="store_true",
        help="store encrypted Oracle credentials using Windows DPAPI",
    )
    arguments = parser.parse_args()
    if arguments.setup_credentials:
        return setup_dpapi_credentials()

    if not ROOT.is_dir():
        print(f"Project root not found: {ROOT}", file=sys.stderr)
        return 2

    try:
        database_password, wallet_password = load_dpapi_credentials()
    except RuntimeError as exc:
        print(f"Credential setup required: {exc}", file=sys.stderr)
        return 2

    original_environment = set_environment(database_password, wallet_password)
    connection_handler = None
    lock_conn = None
    baseline = None
    result_code = 0
    main_succeeded = False

    try:
        sys.path.insert(0, str(ROOT))
        import django

        django.setup()
        from django.db import connections, transaction

        connection_handler = connections
        connection = connections["default"]
        connection.ensure_connection()
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT USER, SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA'), "
                "SYS_CONTEXT('USERENV', 'SERVICE_NAME') FROM DUAL"
            )
            user, schema, service = cursor.fetchone()
        if (
            str(user).upper() != EXPECTED_USER
            or str(schema).upper() != EXPECTED_USER
            or EXPECTED_SERVICE.lower() not in str(service).lower()
        ):
            raise RuntimeError(
                f"Unexpected target {user}/{schema} on {service}; "
                "expected CHIPGEAR_TEST/chipgear_low."
            )
        print(f"Verified Oracle target: {user}/{schema} on {service}")

        lock_conn = acquire_global_test_lock(connection)
        cleanup_stale_concurrency_probe_rows(connection)

        baseline = database_state(connection)
        assert_expected_baseline(baseline)
        print("Baseline table row counts and all-row fingerprints captured.")

        tag = uuid.uuid4().hex[:12]
        try:
            with transaction.atomic(using=connection.alias):
                run_orm_crud_and_api_tests(tag)
                transaction.set_rollback(True, using=connection.alias)
            print(
                "ORM/API test transaction explicitly rolled back; "
                "test rows and session writes were not committed."
            )
        except Exception as exc:
            result_code = 1
            print(
                f"ORM/API test failed and its transaction was rolled back: "
                f"{type(exc).__name__}: {str(exc)[:300]}",
                file=sys.stderr,
            )

        after_rollback = database_state(connection)
        assert_database_state(
            baseline,
            after_rollback,
            "After ORM/API transaction rollback",
        )
        if result_code:
            print("Stopping before concurrency because an earlier test failed.")
            return result_code

        try:
            run_foreign_key_constraint_tests(connection, tag)
        except Exception as exc:
            result_code = 1
            print(
                f"Foreign-key commit probe failed/stopped: {type(exc).__name__}: "
                f"{str(exc)[:400]}",
                file=sys.stderr,
            )
        after_fk_probes = database_state(connection)
        assert_database_state(
            baseline,
            after_fk_probes,
            "After foreign-key commit probes",
        )
        if result_code:
            print("Stopping before concurrency because an FK check failed.")
            return result_code

        try:
            run_concurrency_test(connection, tag)
        except ConcurrencyStateUnknown as exc:
            result_code = 1
            print(
                f"Concurrency state unknown; no further cleanup or fingerprint check "
                f"was attempted: {str(exc)}",
                file=sys.stderr,
            )
            return result_code
        except Exception as exc:
            result_code = 1
            print(
                f"Concurrency test failed/stopped: {type(exc).__name__}: "
                f"{str(exc)[:400]}",
                file=sys.stderr,
            )

        final_state = database_state(connection)
        assert_database_state(
            baseline,
            final_state,
            "After concurrency cleanup",
        )
        if result_code:
            return result_code

        try:
            run_concurrent_oversell_test(connection, tag)
        except Exception as exc:
            result_code = 1
            print(
                f"Concurrent oversell test failed/stopped: {type(exc).__name__}: {str(exc)[:400]}",
                file=sys.stderr,
            )
        after_oversell = database_state(connection)
        assert_database_state(
            baseline,
            after_oversell,
            "After concurrent oversell test cleanup",
        )
        if result_code:
            return result_code

        try:
            run_multi_item_oversell_rollback_test(connection, tag)
        except Exception as exc:
            result_code = 1
            print(
                f"Multi-item oversell rollback test failed/stopped: {type(exc).__name__}: {str(exc)[:400]}",
                file=sys.stderr,
            )
        after_multi_oversell = database_state(connection)
        assert_database_state(
            baseline,
            after_multi_oversell,
            "After multi-item oversell rollback test cleanup",
        )
        if result_code:
            return result_code

        try:
            run_concurrent_cart_update_test(connection, tag)
        except Exception as exc:
            result_code = 1
            print(
                f"Concurrent cart update test failed/stopped: {type(exc).__name__}: {str(exc)[:400]}",
                file=sys.stderr,
            )
        after_cart_concurrency = database_state(connection)
        assert_database_state(
            baseline,
            after_cart_concurrency,
            "After concurrent cart update test cleanup",
        )
        if result_code:
            return result_code

        try:
            run_concurrent_builder_update_test(connection, tag)
        except Exception as exc:
            result_code = 1
            print(
                f"Concurrent builder update test failed/stopped: {type(exc).__name__}: {str(exc)[:400]}",
                file=sys.stderr,
            )
        after_builder_concurrency = database_state(connection)
        assert_database_state(
            baseline,
            after_builder_concurrency,
            "After concurrent builder update test cleanup",
        )
        if result_code:
            return result_code

        try:
            run_concurrent_builder_init_test(connection, tag)
        except Exception as exc:
            result_code = 1
            print(
                f"Concurrent builder init test failed/stopped: {type(exc).__name__}: {str(exc)[:400]}",
                file=sys.stderr,
            )
        after_builder_init = database_state(connection)
        assert_database_state(
            baseline,
            after_builder_init,
            "After concurrent builder init test cleanup",
        )
        if result_code:
            return result_code

        print(
            "All CRUD/API/concurrency checks passed. "
            "Oracle identity sequence values may have advanced because Oracle "
            "sequences are non-transactional; imported table rows and values are unchanged."
        )
        main_succeeded = True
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
            if lock_conn is not None:
                release_global_test_lock(lock_conn, raise_on_error=main_succeeded)
        finally:
            try:
                if connection_handler is not None:
                    connection_handler.close_all()
            finally:
                restore_environment(original_environment)
                database_password = ""
                wallet_password = ""


if __name__ == "__main__":
    raise SystemExit(main())
