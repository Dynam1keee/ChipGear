# ChipGear SQLite to Oracle ATP Migration (`CHIPGEAR_TEST` Contour)

> [!IMPORTANT]
> **Current Status:** Production (`/home/ubuntu/apps/ChipGear`) **still uses SQLite (`db.sqlite3`)**.
> All steps and scripts documented below target **only the isolated test schema `CHIPGEAR_TEST`** on Oracle Autonomous AI Database (ATP), service `chipgear_low`, and do not modify production or `CHIPGEAR_APP`.

---

## 1. Prerequisites & Configuration

- **Python / Django**: Python `3.12` (`.venv312-django61`), Django `6.1.4`, `oracledb==26.2.0` (Thin mode).
- **Oracle Wallet**: local mTLS Wallet directory (`D:\CHIPGEAR_WALLET` by default).
- **Environment Variables** (`site_app/settings.py` defaults to SQLite; Oracle is enabled only explicitly):
  - `DB_ENGINE=oracle`
  - `ORACLE_USER=CHIPGEAR_TEST`
  - `ORACLE_DSN=chipgear_low`
  - `ORACLE_CONFIG_DIR=D:\CHIPGEAR_WALLET`
  - `ORACLE_WALLET_LOCATION=D:\CHIPGEAR_WALLET`
  - `ORACLE_PASSWORD` and `ORACLE_WALLET_PASSWORD` (entered interactively or stored locally via Windows DPAPI; **never committed to Git**).

---

## 2. Tooling Overview (`tools/`)

| Script | Purpose | Target Schema |
| :--- | :--- | :--- |
| `tools/chipgear_test_oracle_migrate.py` | Creates an empty Oracle schema via `manage.py migrate` | `CHIPGEAR_TEST` |
| `tools/import_sqlite_to_oracle.py` | Migrates data from a SQLite snapshot into Oracle ATP (30 tables, sequence sync) | `CHIPGEAR_TEST` |
| `tools/chipgear_test_import_runner.py` | Safe runner for the importer targeting `CHIPGEAR_TEST` with schema verification | `CHIPGEAR_TEST` |
| `tools/chipgear_oracle_readonly_integration.py` | Read-only ORM and GET API verification inside `SET TRANSACTION READ ONLY` | `CHIPGEAR_TEST` |
| `tools/chipgear_oracle_write_integration.py` | Full write integration test (CRUD, API, FK, rollback, `select_for_update()` concurrency) | `CHIPGEAR_TEST` |

### Target Schema Protection
All scripts enforce `EXPECTED_USER = "CHIPGEAR_TEST"` and `EXPECTED_SERVICE = "chipgear_low"`. Before executing any operations, each script queries `USER`, `CURRENT_SCHEMA`, and `SERVICE_NAME` from `DUAL` and aborts immediately on mismatch.

---

## 3. Reproducing the Migration in `CHIPGEAR_TEST`

### Stage 1. Create Empty Oracle Schema
```powershell
.\.venv312-django61\Scripts\python.exe tools\chipgear_test_oracle_migrate.py
```
Applies all 33 Django migrations, creating 30 tables and 17 sequences in the empty `CHIPGEAR_TEST` schema.

### Stage 2. Import SQLite Snapshot
Ensure you have a valid SQLite backup before importing (for example, created via `sqlite3.connect(...).backup(...)` and verified with `PRAGMA integrity_check`).
```powershell
.\.venv312-django61\Scripts\python.exe tools\chipgear_test_import_runner.py
```
Imports data across all 30 tables (including `ContentType`, `Permission`, catalog items, and orders) and aligns Oracle identity sequences.

### Stage 3. Read-Only Integration Test
```powershell
.\.venv312-django61\Scripts\python.exe tools\chipgear_oracle_readonly_integration.py
```
Requires an interactive PowerShell terminal for hidden password input. Verifies 20 ORM models and 16 read-only `GET` endpoints inside `SET TRANSACTION READ ONLY`, ensuring all 30 tables remain unchanged.

### Stage 4. Write Integration Test
1. One-time setup of Windows DPAPI-encrypted credentials:
   ```powershell
   .\.venv312-django61\Scripts\python.exe tools\chipgear_oracle_write_integration.py --setup-credentials
   ```
2. Run the test suite:
   ```powershell
   .\.venv312-django61\Scripts\python.exe tools\chipgear_oracle_write_integration.py
   ```
The script acquires a global Oracle row lock on the stable row `Category(slug='processors', name='Processors', model_name='CPU')`, captures the baseline (30 tables + all-row fingerprints), runs ORM/API tests with explicit rollback, FK commit probes, and a two-session `select_for_update()` concurrency test.
*(Note: Oracle identity sequence values may advance during write integration because Oracle sequences are non-transactional; this is expected).*

### Stage 5. Production Deployment / Cutover
Migrating production (`CHIPGEAR_APP`) to Oracle ATP is a **separate future stage** that has not been executed yet. It will require a dedicated maintenance window, a final production SQLite backup, server-side Oracle Wallet and environment configuration, and updates to `.github/workflows/deploy.yml`.

---

## 4. Backup & Recovery
- **SQLite**: production code and database backups are stored outside the application directory (`/home/ubuntu/backups/chipgear/`).
- **Oracle `CHIPGEAR_TEST`**: if a clean re-import or recovery after an identity synchronization failure is needed, drop/clear the `CHIPGEAR_TEST` schema objects and re-run Stages 1–4.
