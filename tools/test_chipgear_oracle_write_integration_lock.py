import io
import os
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "site_app.settings")
os.environ.setdefault("DJANGO_SECRET_KEY", "test-secret-key-for-unit-tests")

import django

django.setup()

from django.db import DatabaseError
from tools import chipgear_oracle_write_integration as mod


class GlobalLockAndCleanupTests(unittest.TestCase):
    def setUp(self) -> None:
        from django.db import connections
        connections.databases.pop(mod.GLOBAL_LOCK_ALIAS, None)

    def tearDown(self) -> None:
        from django.db import connections
        connections.databases.pop(mod.GLOBAL_LOCK_ALIAS, None)

    def test_acquire_and_release_global_lock_success(self) -> None:
        mock_conn = SimpleNamespace(settings_dict={"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"})
        mock_lock_conn = MagicMock()
        mock_qs = MagicMock()
        mock_qs.select_for_update.return_value.filter.return_value = [SimpleNamespace(pk=1)]

        with patch("django.db.connections", new=MagicMock()) as mock_conns, \
             patch("goods.models.Category.objects") as mock_cat_mgr:
            mock_conns.databases = {}
            mock_conns.__getitem__.return_value = mock_lock_conn
            mock_cat_mgr.using.return_value = mock_qs

            lock_conn = mod.acquire_global_test_lock(mock_conn)
            self.assertIs(lock_conn, mock_lock_conn)
            self.assertIn(mod.GLOBAL_LOCK_ALIAS, mock_conns.databases)

            mod.release_global_test_lock(lock_conn)
            mock_lock_conn.rollback.assert_called_once()
            mock_lock_conn.close.assert_called_once()
            self.assertNotIn(mod.GLOBAL_LOCK_ALIAS, mock_conns.databases)

    def test_alias_removed_when_get_connection_fails(self) -> None:
        mock_conn = SimpleNamespace(settings_dict={"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"})
        with patch("django.db.connections", new=MagicMock()) as mock_conns:
            mock_conns.databases = {}
            mock_conns.__getitem__.side_effect = RuntimeError("connection lookup failed")

            with self.assertRaises(RuntimeError):
                mod.acquire_global_test_lock(mock_conn)
            self.assertNotIn(mod.GLOBAL_LOCK_ALIAS, mock_conns.databases)

    def test_acquire_global_lock_ora_00054_raises_busy_error(self) -> None:
        mock_conn = SimpleNamespace(settings_dict={"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"})
        mock_lock_conn = MagicMock()
        mock_qs = MagicMock()
        mock_qs.select_for_update.return_value.filter.side_effect = DatabaseError("ORA-00054: resource busy")

        with patch("django.db.connections", new=MagicMock()) as mock_conns, \
             patch("goods.models.Category.objects") as mock_cat_mgr:
            mock_conns.databases = {}
            mock_conns.__getitem__.return_value = mock_lock_conn
            mock_cat_mgr.using.return_value = mock_qs

            with self.assertRaises(mod.GlobalTestLockBusyError):
                mod.acquire_global_test_lock(mock_conn)
            mock_lock_conn.rollback.assert_called_once()
            mock_lock_conn.close.assert_called_once()
            self.assertNotIn(mod.GLOBAL_LOCK_ALIAS, mock_conns.databases)

    def test_acquire_global_lock_other_db_error_not_masked(self) -> None:
        mock_conn = SimpleNamespace(settings_dict={"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"})
        mock_lock_conn = MagicMock()
        mock_qs = MagicMock()
        mock_qs.select_for_update.return_value.filter.side_effect = DatabaseError("ORA-01017: invalid credential")

        with patch("django.db.connections", new=MagicMock()) as mock_conns, \
             patch("goods.models.Category.objects") as mock_cat_mgr:
            mock_conns.databases = {}
            mock_conns.__getitem__.return_value = mock_lock_conn
            mock_cat_mgr.using.return_value = mock_qs

            with self.assertRaises(DatabaseError):
                mod.acquire_global_test_lock(mock_conn)
            mock_lock_conn.close.assert_called_once()
            self.assertNotIn(mod.GLOBAL_LOCK_ALIAS, mock_conns.databases)

    def test_acquire_global_lock_missing_or_ambiguous_row(self) -> None:
        mock_conn = SimpleNamespace(settings_dict={"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"})
        mock_lock_conn = MagicMock()
        mock_qs = MagicMock()
        mock_qs.select_for_update.return_value.filter.return_value = []

        with patch("django.db.connections", new=MagicMock()) as mock_conns, \
             patch("goods.models.Category.objects") as mock_cat_mgr:
            mock_conns.databases = {}
            mock_conns.__getitem__.return_value = mock_lock_conn
            mock_cat_mgr.using.return_value = mock_qs

            with self.assertRaises(RuntimeError):
                mod.acquire_global_test_lock(mock_conn)
            mock_lock_conn.close.assert_called_once()

    def test_release_calls_close_even_if_rollback_fails_and_logs_close_error(self) -> None:
        mock_lock_conn = MagicMock()
        mock_lock_conn.rollback.side_effect = RuntimeError("rollback boom")
        mock_lock_conn.close.side_effect = RuntimeError("close boom")

        err_buf = io.StringIO()
        with patch("django.db.connections", new=MagicMock()) as mock_conns, \
             redirect_stderr(err_buf):
            mock_conns.databases = {mod.GLOBAL_LOCK_ALIAS: {}}
            mod.release_global_test_lock(mock_lock_conn)

        mock_lock_conn.rollback.assert_called_once()
        mock_lock_conn.close.assert_called_once()
        self.assertNotIn(mod.GLOBAL_LOCK_ALIAS, mock_conns.databases)
        stderr_out = err_buf.getvalue()
        self.assertIn("rollback failed", stderr_out)
        self.assertIn("close failed", stderr_out)

    def test_cleanup_deletes_only_matching_probe_rows(self) -> None:
        mock_conn = SimpleNamespace(alias="default")
        probe_row = MagicMock(
            pk=99,
            slug="oracle-it-concurrency-abc123",
            name="Oracle IT concurrency abc123",
            model_name="CPU_A",
        )
        mock_cat_qs = MagicMock()
        mock_cat_qs.filter.return_value.values_list.return_value = [99]
        mock_cat_qs.select_for_update.return_value.get.return_value = probe_row

        mock_prod_qs = MagicMock()
        mock_prod_qs.filter.return_value.exists.return_value = False

        with patch("goods.models.Category.objects") as mock_cat_mgr, \
             patch("goods.models.Product.objects") as mock_prod_mgr, \
             patch("django.db.transaction.atomic"):
            mock_cat_mgr.using.return_value = mock_cat_qs
            mock_prod_mgr.using.return_value = mock_prod_qs

            removed = mod.cleanup_stale_concurrency_probe_rows(mock_conn)
            self.assertEqual(removed, 1)
            probe_row.delete.assert_called_once()

    def test_cleanup_refuses_when_unexpected_related_model_exists(self) -> None:
        mock_conn = SimpleNamespace(alias="default")
        fake_rel = SimpleNamespace(related_model=type("FakeOrder", (), {}))
        with patch.object(mod, "cleanup_stale_concurrency_probe_rows", wraps=mod.cleanup_stale_concurrency_probe_rows), \
             patch("goods.models.Category._meta") as mock_meta:
            mock_meta.related_objects = [fake_rel]
            with self.assertRaises(RuntimeError) as ctx:
                mod.cleanup_stale_concurrency_probe_rows(mock_conn)
            self.assertIn("unexpected related models", str(ctx.exception))

    def test_cleanup_refuses_when_related_product_exists(self) -> None:
        mock_conn = SimpleNamespace(alias="default")
        probe_row = MagicMock(
            pk=99,
            slug="oracle-it-concurrency-abc123",
            name="Oracle IT concurrency abc123",
            model_name="CPU_A",
        )
        mock_cat_qs = MagicMock()
        mock_cat_qs.filter.return_value.values_list.return_value = [99]
        mock_cat_qs.select_for_update.return_value.get.return_value = probe_row

        mock_prod_qs = MagicMock()
        mock_prod_qs.filter.return_value.exists.return_value = True

        with patch("goods.models.Category.objects") as mock_cat_mgr, \
             patch("goods.models.Product.objects") as mock_prod_mgr, \
             patch("django.db.transaction.atomic"):
            mock_cat_mgr.using.return_value = mock_cat_qs
            mock_prod_mgr.using.return_value = mock_prod_qs

            with self.assertRaises(RuntimeError) as ctx:
                mod.cleanup_stale_concurrency_probe_rows(mock_conn)
            self.assertIn("related Product rows exist", str(ctx.exception))
            probe_row.delete.assert_not_called()


    def test_concurrency_probe_cleanup_deletes_exact_owned_row(self) -> None:
        mock_conn = SimpleNamespace(alias="default")
        probe_row = SimpleNamespace(
            pk=99,
            name="Oracle IT concurrency abc123",
            slug="oracle-it-concurrency-abc123",
            model_name="CPU_B",
            delete=MagicMock(),
        )
        mock_category_qs = MagicMock()
        mock_category_qs.select_for_update.return_value.get.return_value = probe_row
        mock_category_qs.filter.return_value.exists.return_value = False
        mock_product_qs = MagicMock()
        mock_product_qs.filter.return_value.exists.return_value = False

        with patch("goods.models.Category.objects") as category_manager, \
             patch("goods.models.Product.objects") as product_manager, \
             patch("django.db.transaction.atomic"):
            category_manager.using.return_value = mock_category_qs
            product_manager.using.return_value = mock_product_qs

            mod.cleanup_concurrency_probe_row(
                connection=mock_conn,
                category_pk=99,
                category_name="Oracle IT concurrency abc123",
                category_slug="oracle-it-concurrency-abc123",
                expected_model_names=("CPU_B",),
            )

        probe_row.delete.assert_called_once_with(using="default")

    def test_concurrency_probe_cleanup_refuses_related_product(self) -> None:
        mock_conn = SimpleNamespace(alias="default")
        probe_row = SimpleNamespace(
            pk=99,
            name="Oracle IT concurrency abc123",
            slug="oracle-it-concurrency-abc123",
            model_name="CPU_B",
            delete=MagicMock(),
        )
        mock_category_qs = MagicMock()
        mock_category_qs.select_for_update.return_value.get.return_value = probe_row
        mock_product_qs = MagicMock()
        mock_product_qs.filter.return_value.exists.return_value = True

        with patch("goods.models.Category.objects") as category_manager, \
             patch("goods.models.Product.objects") as product_manager, \
             patch("django.db.transaction.atomic"):
            category_manager.using.return_value = mock_category_qs
            product_manager.using.return_value = mock_product_qs

            with self.assertRaisesRegex(RuntimeError, "related Product rows exist"):
                mod.cleanup_concurrency_probe_row(
                    connection=mock_conn,
                    category_pk=99,
                    category_name="Oracle IT concurrency abc123",
                    category_slug="oracle-it-concurrency-abc123",
                    expected_model_names=("CPU_B",),
                )

        probe_row.delete.assert_not_called()

    def test_concurrency_probe_cleanup_refuses_unexpected_model_name(self) -> None:
        mock_conn = SimpleNamespace(alias="default")
        probe_row = SimpleNamespace(
            pk=99,
            name="Oracle IT concurrency abc123",
            slug="oracle-it-concurrency-abc123",
            model_name="GPU",
            delete=MagicMock(),
        )
        mock_category_qs = MagicMock()
        mock_category_qs.select_for_update.return_value.get.return_value = probe_row

        with patch("goods.models.Category.objects") as category_manager, \
             patch("django.db.transaction.atomic"):
            category_manager.using.return_value = mock_category_qs

            with self.assertRaisesRegex(RuntimeError, "probe attributes changed"):
                mod.cleanup_concurrency_probe_row(
                    connection=mock_conn,
                    category_pk=99,
                    category_name="Oracle IT concurrency abc123",
                    category_slug="oracle-it-concurrency-abc123",
                    expected_model_names=("CPU_B",),
                )

        probe_row.delete.assert_not_called()

    def test_concurrency_probe_cleanup_refuses_changed_markers(self) -> None:
        mock_conn = SimpleNamespace(alias="default")
        probe_row = SimpleNamespace(
            pk=99,
            name="Renamed category",
            slug="oracle-it-concurrency-abc123",
            model_name="CPU_B",
            delete=MagicMock(),
        )
        mock_category_qs = MagicMock()
        mock_category_qs.select_for_update.return_value.get.return_value = probe_row

        with patch("goods.models.Category.objects") as category_manager, \
             patch("django.db.transaction.atomic"):
            category_manager.using.return_value = mock_category_qs

            with self.assertRaisesRegex(RuntimeError, "probe attributes changed"):
                mod.cleanup_concurrency_probe_row(
                    connection=mock_conn,
                    category_pk=99,
                    category_name="Oracle IT concurrency abc123",
                    category_slug="oracle-it-concurrency-abc123",
                    expected_model_names=("CPU_B",),
                )

        probe_row.delete.assert_not_called()

    def test_consecutive_acquire_release_lifecycle(self) -> None:
        mock_conn = SimpleNamespace(settings_dict={"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"})
        mock_lock_conn_1 = MagicMock()
        mock_lock_conn_2 = MagicMock()
        mock_qs = MagicMock()
        mock_qs.select_for_update.return_value.filter.return_value = [SimpleNamespace(pk=1)]

        with patch("django.db.connections", new=MagicMock()) as mock_conns, \
             patch("goods.models.Category.objects") as mock_cat_mgr:
            mock_conns.databases = {}
            mock_conns._connections = SimpleNamespace()
            mock_conns.__getitem__.side_effect = [mock_lock_conn_1, mock_lock_conn_2]
            mock_cat_mgr.using.return_value = mock_qs

            lock_1 = mod.acquire_global_test_lock(mock_conn)
            self.assertIs(lock_1, mock_lock_conn_1)
            mod.release_global_test_lock(lock_1)
            self.assertNotIn(mod.GLOBAL_LOCK_ALIAS, mock_conns.databases)

            lock_2 = mod.acquire_global_test_lock(mock_conn)
            self.assertIs(lock_2, mock_lock_conn_2)
            mod.release_global_test_lock(lock_2)
            self.assertNotIn(mod.GLOBAL_LOCK_ALIAS, mock_conns.databases)

    def test_real_connection_handler_creates_new_wrapper_after_release(self) -> None:
        from django.db.utils import ConnectionHandler

        handler = ConnectionHandler(
            {
                "default": {
                    "ENGINE": "django.db.backends.sqlite3",
                    "NAME": ":memory:",
                },
                mod.GLOBAL_LOCK_ALIAS: {
                    "ENGINE": "django.db.backends.sqlite3",
                    "NAME": ":memory:",
                },
            }
        )
        wrapper_1 = handler[mod.GLOBAL_LOCK_ALIAS]
        self.assertIs(handler[mod.GLOBAL_LOCK_ALIAS], wrapper_1)

        del handler[mod.GLOBAL_LOCK_ALIAS]
        wrapper_2 = handler[mod.GLOBAL_LOCK_ALIAS]
        self.assertIsNot(wrapper_1, wrapper_2)
        wrapper_2.close()

    def test_release_raise_on_error_false_when_both_succeed(self) -> None:
        mock_lock_conn = MagicMock()
        with patch("django.db.connections", new=MagicMock()) as mock_conns:
            mock_conns.databases = {mod.GLOBAL_LOCK_ALIAS: {}}
            mod.release_global_test_lock(mock_lock_conn, raise_on_error=True)
            mock_lock_conn.rollback.assert_called_once()
            mock_lock_conn.close.assert_called_once()
            self.assertNotIn(mod.GLOBAL_LOCK_ALIAS, mock_conns.databases)
            mock_conns.__delitem__.assert_called_once_with(mod.GLOBAL_LOCK_ALIAS)

    def test_release_raise_on_error_when_rollback_fails_and_close_succeeds(self) -> None:
        mock_lock_conn = MagicMock()
        mock_lock_conn.rollback.side_effect = RuntimeError("rollback boom")
        err_buf = io.StringIO()
        with patch("django.db.connections", new=MagicMock()) as mock_conns, \
             redirect_stderr(err_buf):
            mock_conns.databases = {mod.GLOBAL_LOCK_ALIAS: {}}
            with self.assertRaisesRegex(RuntimeError, "rollback failed"):
                mod.release_global_test_lock(mock_lock_conn, raise_on_error=True)
            mock_lock_conn.close.assert_called_once()
            self.assertNotIn(mod.GLOBAL_LOCK_ALIAS, mock_conns.databases)
            mock_conns.__delitem__.assert_called_once_with(mod.GLOBAL_LOCK_ALIAS)

    def test_release_raise_on_error_when_rollback_succeeds_and_close_fails(self) -> None:
        mock_lock_conn = MagicMock()
        mock_lock_conn.close.side_effect = RuntimeError("close boom")
        err_buf = io.StringIO()
        with patch("django.db.connections", new=MagicMock()) as mock_conns, \
             redirect_stderr(err_buf):
            mock_conns.databases = {mod.GLOBAL_LOCK_ALIAS: {}}
            with self.assertRaisesRegex(RuntimeError, "close failed"):
                mod.release_global_test_lock(mock_lock_conn, raise_on_error=True)
            mock_lock_conn.rollback.assert_called_once()
            self.assertNotIn(mod.GLOBAL_LOCK_ALIAS, mock_conns.databases)
            mock_conns.__delitem__.assert_called_once_with(mod.GLOBAL_LOCK_ALIAS)

    def test_release_raise_on_error_when_both_rollback_and_close_fail(self) -> None:
        mock_lock_conn = MagicMock()
        mock_lock_conn.rollback.side_effect = RuntimeError("rollback boom")
        mock_lock_conn.close.side_effect = RuntimeError("close boom")
        err_buf = io.StringIO()
        with patch("django.db.connections", new=MagicMock()) as mock_conns, \
             redirect_stderr(err_buf):
            mock_conns.databases = {mod.GLOBAL_LOCK_ALIAS: {}}
            with self.assertRaises(RuntimeError) as ctx:
                mod.release_global_test_lock(mock_lock_conn, raise_on_error=True)
            self.assertIn("rollback failed", str(ctx.exception))
            self.assertIn("close failed", str(ctx.exception))
            self.assertNotIn(mod.GLOBAL_LOCK_ALIAS, mock_conns.databases)
            mock_conns.__delitem__.assert_called_once_with(mod.GLOBAL_LOCK_ALIAS)

    def test_release_does_not_mask_prior_main_error_when_raise_on_error_false(self) -> None:
        mock_lock_conn = MagicMock()
        mock_lock_conn.rollback.side_effect = RuntimeError("rollback boom")
        mock_lock_conn.close.side_effect = RuntimeError("close boom")
        err_buf = io.StringIO()
        with patch("django.db.connections", new=MagicMock()) as mock_conns, \
             redirect_stderr(err_buf):
            mock_conns.databases = {mod.GLOBAL_LOCK_ALIAS: {}}
            try:
                try:
                    raise ValueError("original main test failure")
                finally:
                    mod.release_global_test_lock(mock_lock_conn, raise_on_error=False)
            except ValueError as exc:
                self.assertEqual(str(exc), "original main test failure")
            self.assertNotIn(mod.GLOBAL_LOCK_ALIAS, mock_conns.databases)
            mock_conns.__delitem__.assert_called_once_with(mod.GLOBAL_LOCK_ALIAS)
        self.assertIn("rollback failed", err_buf.getvalue())
        self.assertIn("close failed", err_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
