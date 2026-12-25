"""Read-only ORM and GET API smoke checks against CHIPGEAR_TEST."""

from __future__ import annotations

import getpass
import hashlib
import os
import sqlite3
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote, urlencode
from typing import Any


ROOT = Path(r"D:\TEST_FOLDER\ChipGear-new")
SNAPSHOT = Path(r"D:\CHIPGEAR_SNAPSHOT\production.sqlite3")
EXPECTED_SHA256 = "8515d62540429bacc0103685b54287bdc86995f807522f32fc3b8fc2b17931b8"
EXPECTED_USER = "CHIPGEAR_TEST"
EXPECTED_SERVICE = "chipgear_low"
WALLET_PATH = r"D:\CHIPGEAR_WALLET"

EXPECTED_TABLE_COUNTS = {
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


def verify_snapshot() -> None:
    if not SNAPSHOT.is_file():
        raise RuntimeError(f"Snapshot not found: {SNAPSHOT}")

    digest = hashlib.sha256()
    with SNAPSHOT.open("rb") as snapshot_file:
        for chunk in iter(lambda: snapshot_file.read(1024 * 1024), b""):
            digest.update(chunk)
    actual_hash = digest.hexdigest()
    print(f"Snapshot SHA256: {actual_hash}")
    if actual_hash != EXPECTED_SHA256:
        raise RuntimeError("Snapshot SHA256 mismatch.")

    source = sqlite3.connect(
        SNAPSHOT.resolve().as_uri() + "?mode=ro",
        uri=True,
        timeout=30,
    )
    try:
        source.execute("PRAGMA query_only = ON")
        result = source.execute("PRAGMA integrity_check").fetchall()
    finally:
        source.close()
    print(f"Snapshot integrity_check: {result!r}")
    if result != [("ok",)]:
        raise RuntimeError("Snapshot integrity_check failed.")


def set_environment(database_password: str, wallet_password: str) -> dict[str, str | None]:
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


def oracle_table_counts(connection: Any) -> dict[str, int]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT table_name FROM user_tables ORDER BY table_name")
        table_names = [str(row[0]).upper() for row in cursor.fetchall()]
        counts = {}
        for table_name in table_names:
            cursor.execute(f'SELECT COUNT(*) FROM "{table_name}"')
            counts[table_name] = int(cursor.fetchone()[0])
    return counts


def report_count_diff(
    before: dict[str, int],
    after: dict[str, int],
    errors: list[str],
) -> None:
    if before == after:
        print(f"Oracle row counts unchanged across {len(before)} tables.")
        return

    changed = {
        table: (before.get(table), after.get(table))
        for table in sorted(set(before) | set(after))
        if before.get(table) != after.get(table)
    }
    errors.append(f"Oracle row counts changed during read-only tests: {changed}")
    print(f"ERROR: row-count differences: {changed}")


def _record_error(label: str, exc: Exception, errors: list[str]) -> None:
    message = str(exc).replace("\n", " ")[:240]
    detail = f"{label}: {type(exc).__name__}: {message}"
    errors.append(detail)
    print(f"ERROR: {detail}")


def run_orm_checks(connection: Any, errors: list[str]) -> None:
    from django.apps import apps
    from django.core.exceptions import ObjectDoesNotExist
    from django.db import models
    from django.db.models import Avg, Count, Max, Sum

    from builder.models import Build
    from carts.models import Cart
    from goods.models import (
        CPU,
        RAM,
        Case,
        Category,
        CoolingSystem,
        GraphicsCard,
        HardDrive,
        Keyboard,
        Motherboard,
        Monitor,
        Mouse,
        PowerSupply,
        Product,
        RecentlyViewed,
        SoundCard,
    )
    from orders.models import Order, OrderItem
    from users.models import User

    product_types = (
        Case,
        PowerSupply,
        Motherboard,
        CPU,
        GraphicsCard,
        RAM,
        SoundCard,
        HardDrive,
        Keyboard,
        Mouse,
        CoolingSystem,
        Monitor,
    )
    model_expectations = (
        (User, 3),
        (Category, 12),
        (Product, 128),
        (Case, 10),
        (PowerSupply, 10),
        (Motherboard, 14),
        (CPU, 10),
        (GraphicsCard, 10),
        (RAM, 14),
        (SoundCard, 10),
        (HardDrive, 10),
        (Keyboard, 10),
        (Mouse, 10),
        (CoolingSystem, 10),
        (Monitor, 10),
        (Cart, 3),
        (Build, 3),
        (Order, 4),
        (OrderItem, 25),
        (RecentlyViewed, 9),
    )

    print("\nORM model reads:")
    for model, expected_count in model_expectations:
        label = model.__name__
        try:
            queryset = model.objects.all()
            count = queryset.count()
            list(
                queryset.filter(pk__gt=0)
                .exclude(pk__lte=0)
                .order_by("pk")
                .values("pk")[:3]
            )
            list(queryset.order_by("-pk").values_list("pk", flat=True)[:3])
            distinct_count = (
                queryset.order_by().values_list("pk", flat=True).distinct().count()
            )
            if count != expected_count or distinct_count != count:
                raise AssertionError(
                    f"count={count}, distinct PK count={distinct_count}, "
                    f"expected={expected_count}"
                )
            print(
                f"  {label}: count={count}; filter/exclude/order_by/values/"
                "values_list/distinct OK"
            )
        except Exception as exc:
            _record_error(f"ORM basic queries for {label}", exc, errors)

    relation_checks = (
        (
            "Product.select_related(category)",
            lambda: list(
                Product.objects.select_related("category").order_by("pk")[:5]
            ),
        ),
        (
            "Cart.select_related(product/category/user)",
            lambda: list(
                Cart.objects.select_related("product__category", "user")
                .order_by("pk")[:5]
            ),
        ),
        (
            "Build.select_related(user/slots)",
            lambda: list(
                Build.objects.select_related(
                    "user",
                    "cpu",
                    "motherboard",
                    "ram",
                    "gpu",
                    "storage",
                    "psu",
                    "case",
                    "cooling",
                ).order_by("pk")[:5]
            ),
        ),
        (
            "Order.select_related/prefetch_related",
            lambda: list(
                Order.objects.select_related("user")
                .prefetch_related("orderitem_set")
                .order_by("pk")[:5]
            ),
        ),
        (
            "OrderItem.select_related(order/product)",
            lambda: list(
                OrderItem.objects.select_related("order", "product")
                .order_by("pk")[:5]
            ),
        ),
        (
            "RecentlyViewed.select_related(user/product)",
            lambda: list(
                RecentlyViewed.objects.select_related("user", "product")
                .order_by("pk")[:5]
            ),
        ),
    )
    for label, check in relation_checks:
        try:
            check()
            print(f"  {label}: OK")
        except Exception as exc:
            _record_error(label, exc, errors)

    try:
        child_accessors = [
            relation.get_accessor_name()
            for relation in Product._meta.related_objects
            if relation.one_to_one and relation.related_model in product_types
        ]
        products = list(
            Product.objects.prefetch_related(*child_accessors).order_by("pk")[:8]
        )
        for product in products:
            for accessor in child_accessors:
                try:
                    getattr(product, accessor)
                except ObjectDoesNotExist:
                    pass
        print(
            "  Product.prefetch_related(product subtype relations): "
            f"{len(child_accessors)} child relations OK"
        )
    except Exception as exc:
        _record_error("Product child subtype prefetch", exc, errors)

    try:
        aggregates = Product.objects.aggregate(
            total=Sum("price"),
            average=Avg("price"),
            highest=Max("price"),
        )
        for value in aggregates.values():
            if value is not None and not isinstance(value, Decimal):
                raise AssertionError(
                    f"Expected Decimal aggregate, got {type(value).__name__}"
                )
        print("  Product Decimal aggregate(Sum/Avg/Max): OK")
    except Exception as exc:
        _record_error("Product Decimal aggregates", exc, errors)

    try:
        annotated = list(
            Category.objects.annotate(product_count=Count("product"))
            .order_by("pk")
            .values_list("pk", "product_count")[:5]
        )
        print(f"  Category annotate(Count(product)): {len(annotated)} rows OK")
    except Exception as exc:
        _record_error("Category annotation", exc, errors)

    try:
        manufacturers = list(
            Product.objects.order_by()
            .values_list("manufacturer", flat=True)
            .distinct()
        )
        print(f"  Product distinct manufacturers: {len(manufacturers)} values OK")
    except Exception as exc:
        _record_error("Product distinct manufacturer query", exc, errors)

    decimal_fields = []
    datetime_fields = []
    for model, _ in model_expectations:
        for field in model._meta.concrete_fields:
            if isinstance(field, models.DecimalField):
                decimal_fields.append((model, field.name))
            if isinstance(field, models.DateTimeField):
                datetime_fields.append((model, field.name))

    for model, field_name in decimal_fields:
        label = f"{model.__name__}.{field_name}"
        try:
            value = (
                model.objects.filter(**{f"{field_name}__isnull": False})
                .values_list(field_name, flat=True)
                .first()
            )
            if value is not None and not isinstance(value, Decimal):
                raise AssertionError(
                    f"Expected Decimal, got {type(value).__name__}"
                )
            print(f"  DecimalField {label}: {type(value).__name__ if value is not None else 'NULL'}")
        except Exception as exc:
            _record_error(f"DecimalField {label}", exc, errors)

    for model, field_name in datetime_fields:
        label = f"{model.__name__}.{field_name}"
        try:
            value = (
                model.objects.filter(**{f"{field_name}__isnull": False})
                .values_list(field_name, flat=True)
                .first()
            )
            if value is not None and not isinstance(value, datetime):
                raise AssertionError(
                    f"Expected datetime, got {type(value).__name__}"
                )
            print(f"  DateTimeField {label}: {type(value).__name__ if value is not None else 'NULL'}")
        except Exception as exc:
            _record_error(f"DateTimeField {label}", exc, errors)

    try:
        text_value = (
            Order.objects.order_by("pk")
            .values_list("delivery_address", flat=True)
            .first()
        )
        if text_value is not None and not isinstance(text_value, str):
            raise AssertionError(
                f"Expected str or None for TextField, got {type(text_value).__name__}"
            )
        print(
            "  Order.delivery_address TextField: "
            f"{type(text_value).__name__ if text_value is not None else 'NULL'}"
        )
    except Exception as exc:
        _record_error("Oracle TextField read", exc, errors)

    nullable_checks = (
        ("User.phone_number", lambda: User.objects.filter(phone_number__isnull=True).count()),
        ("User.image", lambda: User.objects.filter(image__isnull=True).count()),
        ("Order.user", lambda: Order.objects.filter(user__isnull=True).count()),
        (
            "Order.delivery_address",
            lambda: Order.objects.filter(delivery_address__isnull=True).count(),
        ),
        ("Cart.user", lambda: Cart.objects.filter(user__isnull=True).count()),
        ("Cart.session_key", lambda: Cart.objects.filter(session_key__isnull=True).count()),
        ("OrderItem.product", lambda: OrderItem.objects.filter(product__isnull=True).count()),
        ("Build.cpu", lambda: Build.objects.filter(cpu__isnull=True).count()),
    )
    for label, check in nullable_checks:
        try:
            print(f"  Nullable {label}: NULL rows={check()}")
        except Exception as exc:
            _record_error(f"Nullable query {label}", exc, errors)


def _request_json(
    client: Any,
    path: str,
    expected_type: type,
    errors: list[str],
    validator: Any = None,
) -> Any:
    try:
        response = client.get(
            path,
            HTTP_HOST="localhost",
            HTTP_ACCEPT="application/json",
        )
        if response.status_code != 200:
            detail = f"GET {path}: HTTP {response.status_code}"
            errors.append(detail)
            print(f"ERROR: {detail}")
            return None
        payload = response.json()
        if not isinstance(payload, expected_type):
            raise AssertionError(
                f"Expected {expected_type.__name__}, got {type(payload).__name__}"
            )
        if validator is not None:
            validator(payload)
        summary = (
            f"{len(payload)} items"
            if isinstance(payload, list)
            else f"keys={sorted(payload.keys())}"
        )
        print(f"  GET {path}: HTTP 200; {summary}")
        return payload
    except Exception as exc:
        _record_error(f"GET {path}", exc, errors)
        return None


def run_api_checks(errors: list[str]) -> None:
    from django.apps import apps
    from django.test import Client

    from goods.models import Category, Product

    client = Client(enforce_csrf_checks=True, raise_request_exception=False)
    print("\nRead-only API GET endpoints:")

    csrf_data = _request_json(client, "/api/auth/csrf/", dict, errors)
    if csrf_data is not None and "csrftoken" not in client.cookies:
        detail = "GET /api/auth/csrf/: csrftoken cookie was not set."
        errors.append(detail)
        print(f"ERROR: {detail}")
    elif csrf_data is not None:
        print("  CSRF cookie is held by the in-memory test client only.")

    me_data = _request_json(client, "/api/auth/me/", dict, errors)
    if me_data is not None and me_data.get("user") is not None:
        detail = "Anonymous GET /api/auth/me/ unexpectedly returned a user."
        errors.append(detail)
        print(f"ERROR: {detail}")

    categories = _request_json(client, "/api/categories/", list, errors)
    if categories is not None:
        if len(categories) != 12 or (
            categories
            and not {"id", "name", "slug"}.issubset(categories[0])
        ):
            errors.append(
                f"GET /api/categories/: unexpected category payload/count ({len(categories)})."
            )
            print("ERROR: GET /api/categories/ payload/count mismatch.")

    product_page = _request_json(client, "/api/products/", dict, errors)
    if product_page is not None and (
        product_page.get("count") != 128
        or not isinstance(product_page.get("results"), list)
        or not product_page.get("results")
    ):
        errors.append("GET /api/products/: unexpected pagination/count payload.")
        print("ERROR: GET /api/products/ pagination/count mismatch.")

    filters_data = _request_json(client, "/api/filters/", dict, errors)
    if filters_data is not None and not {
        "price_range",
        "manufacturers",
        "specs",
    }.issubset(filters_data):
        errors.append("GET /api/filters/: expected filter facet keys are missing.")
        print("ERROR: GET /api/filters/ facet keys missing.")
    _request_json(client, "/api/top-sales/", list, errors)
    recent_data = _request_json(client, "/api/recently-viewed/", list, errors)
    if recent_data is not None and recent_data:
        errors.append(
            "Anonymous GET /api/recently-viewed/ unexpectedly returned session data."
        )
        print("ERROR: recently-viewed endpoint returned unexpected guest data.")

    product = Product.objects.order_by("pk").first()
    stocked_product = Product.objects.filter(quantity__gt=0).order_by("pk").first()
    category = Category.objects.order_by("pk").first()

    if product is not None:
        encoded_slug = quote(product.slug, safe="")
        detail_data = _request_json(
            client,
            f"/api/products/{encoded_slug}/",
            dict,
            errors,
        )
        if detail_data is not None and (
            detail_data.get("id") != product.pk
            or not isinstance(detail_data.get("specs"), dict)
        ):
            errors.append("Product detail response does not match the selected product.")
            print("ERROR: product detail payload mismatch.")
        _request_json(
            client,
            f"/api/products/{encoded_slug}/related/",
            list,
            errors,
        )

        search_text = product.name[:3] if product.name else "cpu"
        search_path = "/api/products/?" + urlencode({"q": search_text})
        search_data = _request_json(client, search_path, dict, errors)
        if search_data is not None and (
            not isinstance(search_data.get("results"), list)
            or search_data.get("count", 0) < 1
        ):
            errors.append("Product search returned no matching product.")
            print("ERROR: product search did not return the selected product.")

        price_params = {
            "min_price": "0",
            "max_price": "100000",
            "manufacturer": product.manufacturer,
            "ordering": "price",
        }
        price_filter_path = "/api/products/?" + urlencode(price_params)
        price_filter_data = _request_json(
            client,
            price_filter_path,
            dict,
            errors,
        )
        if price_filter_data is not None and (
            not isinstance(price_filter_data.get("results"), list)
            or price_filter_data.get("count", 0) < 1
        ):
            errors.append("Price/manufacturer filter returned no matching products.")
            print("ERROR: price/manufacturer filter returned no products.")

    if category is not None:
        category_path = "/api/products/?" + urlencode({"category": category.slug})
        category_data = _request_json(client, category_path, dict, errors)
        if category_data is not None and (
            not isinstance(category_data.get("results"), list)
            or category_data.get("count", 0) < 1
        ):
            errors.append("Category filter returned no products.")
            print("ERROR: category filter returned no products.")
        facet_path = "/api/filters/?" + urlencode({"category": category.slug})
        facet_data = _request_json(client, facet_path, dict, errors)
        if facet_data is not None and not {
            "price_range",
            "manufacturers",
            "specs",
        }.issubset(facet_data):
            errors.append("Category-specific filter facets are incomplete.")

        try:
            category_model = apps.get_model("goods", category.model_name)
            product_fields = {field.name for field in Product._meta.concrete_fields}
            spec_field = next(
                (
                    field
                    for field in category_model._meta.concrete_fields
                    if field.name not in product_fields
                    and not field.name.endswith("_ptr")
                    and not field.is_relation
                ),
                None,
            )
            specimen = category_model.objects.order_by("pk").first()
            if spec_field is not None and specimen is not None:
                value = getattr(specimen, spec_field.name)
                if value is not None:
                    if isinstance(value, bool):
                        encoded_value = str(value).lower()
                    else:
                        encoded_value = str(value)
                    params = {
                        "category": category.slug,
                        spec_field.name: encoded_value,
                    }
                    spec_path = "/api/products/?" + urlencode(params)
                    spec_data = _request_json(client, spec_path, dict, errors)
                    if spec_data is not None and (
                        not isinstance(spec_data.get("results"), list)
                        or spec_data.get("count", 0) < 1
                    ):
                        errors.append("Category specification filter returned no products.")
                        print("ERROR: specification filter returned no products.")
                    spec_facet = _request_json(
                        client,
                        "/api/filters/?" + urlencode(params),
                        dict,
                        errors,
                    )
                    if spec_facet is not None and not {
                        "price_range",
                        "manufacturers",
                        "specs",
                    }.issubset(spec_facet):
                        errors.append("Specification filter facets are incomplete.")
                else:
                    print(
                        f"  SKIP category specification filter: "
                        f"{category_model.__name__}.{spec_field.name} is NULL."
                    )
            else:
                print("  SKIP category specification filter: no concrete spec field.")
        except Exception as exc:
            _record_error("Build category-specific filter request", exc, errors)

    if stocked_product is not None and stocked_product.name:
        suggestion_path = "/api/search-suggestions/?" + urlencode(
            {"q": stocked_product.name[:3]}
        )
        suggestions = _request_json(client, suggestion_path, list, errors)
        if suggestions is not None and not suggestions:
            errors.append("Search suggestions returned no in-stock name match.")
            print("ERROR: search suggestions returned no matching product.")
    else:
        print("  SKIP search suggestions: no in-stock named product.")

    print("Skipped endpoints (read-only constraint):")
    print("  GET /api/cart/ can create a guest session.")
    print("  GET /api/builder/ and /api/builder/<slot>/options/ call get_or_create(Build).")
    print("  GET /api/orders/ requires authentication; no login/session mutation attempted.")
    print("  /api/products/<slug>/view/ is POST and writes RecentlyViewed/session state.")
    print("  All other POST/PUT/PATCH/DELETE endpoints were not called.")


def main() -> int:
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        print(
            "Run this script in an interactive PowerShell terminal so password input is hidden.",
            file=sys.stderr,
        )
        return 2
    verify_snapshot()

    database_password = getpass.getpass("Password for CHIPGEAR_TEST: ")
    if not database_password:
        print("A database password is required.", file=sys.stderr)
        return 2
    wallet_password = getpass.getpass(
        "Wallet password (leave blank for auto-login wallet): "
    )
    original_environment = set_environment(database_password, wallet_password)
    errors: list[str] = []
    connection_handler = None

    try:
        sys.path.insert(0, str(ROOT))
        import django

        django.setup()
        from django.db import connections, transaction

        connection_handler = connections
        connection = connections["default"]
        connection.ensure_connection()

        with transaction.atomic(using=connection.alias):
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
                cursor.execute(
                    "SELECT USER, SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA'), "
                    "SYS_CONTEXT('USERENV', 'SERVICE_NAME') FROM DUAL"
                )
                user, current_schema, service = cursor.fetchone()
            if (
                str(user).upper() != EXPECTED_USER
                or str(current_schema).upper() != EXPECTED_USER
                or EXPECTED_SERVICE.lower() not in str(service).lower()
            ):
                raise RuntimeError(
                    f"Unexpected target {user}/{current_schema} on {service}; "
                    "expected CHIPGEAR_TEST/chipgear_low."
                )
            print(
                f"Read-only Oracle transaction confirmed: "
                f"{user}/{current_schema} on {service}"
            )

            before_counts = oracle_table_counts(connection)
            if before_counts != EXPECTED_TABLE_COUNTS:
                raise RuntimeError(
                    f"Oracle row counts differ from the imported baseline: "
                    f"{before_counts!r}"
                )
            print(
                f"Baseline row counts confirmed in {len(before_counts)} Oracle tables."
            )

            run_orm_checks(connection, errors)
            run_api_checks(errors)

            after_counts = oracle_table_counts(connection)
            report_count_diff(before_counts, after_counts, errors)

        if errors:
            print(f"\nRead-only integration checks finished with {len(errors)} issue(s).")
            return 1
        print("\nAll read-only ORM/API integration checks passed.")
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
            if connection_handler is not None:
                connection_handler.close_all()
        finally:
            restore_environment(original_environment)
            database_password = ""
            wallet_password = ""


if __name__ == "__main__":
    raise SystemExit(main())
