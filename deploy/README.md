# Deployment

The site runs on an Oracle Cloud VM (Ubuntu 22.04): Nginx on port 80 serves the React app, static and media files and passes `/api/` and `/admin/` to Gunicorn (`chipgear.service`, 127.0.0.1:8000).

GitHub Actions deploys it through `.github/workflows/deploy.yml`. The workflow is triggered manually (Actions → Deploy → Run workflow). It does not deploy automatically on pushes to `main`.

What a deploy does:

1. Runs the CI checks (backend tests and the frontend build).
2. Builds the frontend and uploads it with `rsync` over SSH.
3. Uploads the Django code and the product photos.
4. On the server: create a SQLite backup with the SQLite backup API, install production dependencies in `.venv312`, validate Django and migrations, run `migrate --noinput`, run `collectstatic`, then restart the service.
5. Checks the API, admin login and React home page before reporting success.

The server database `db.sqlite3` is never copied from GitHub and is never replaced by this workflow. Before migrations, the workflow creates a timestamped `db.backup-pre-deploy-<date>.sqlite3` beside the database using SQLite's online backup API. Keep these backups and verify one before any manual database maintenance.

## One-time server setup

Run on the server (`APP_DIR` is `/home/ubuntu/apps/ChipGear`).

**1. Folders for Nginx**

```bash
sudo mkdir -p /var/www/chipgear/{frontend,static,media}
sudo chown -R ubuntu:ubuntu /var/www/chipgear
```

**2. Folders in `.env`** (next to `manage.py`). Add these two lines, keep the others:

```env
DJANGO_STATIC_ROOT=/var/www/chipgear/static
DJANGO_MEDIA_ROOT=/var/www/chipgear/media
```

**3. Nginx.** Copy `deploy/nginx.conf` to `/etc/nginx/sites-available/chipgear` (replace the old site config), then:

```bash
sudo ln -sf /etc/nginx/sites-available/chipgear /etc/nginx/sites-enabled/chipgear
sudo nginx -t && sudo systemctl reload nginx
```

**4. Restart without a password.** The `ubuntu` user on Oracle images usually already has passwordless `sudo`. If not, run `sudo visudo -f /etc/sudoers.d/chipgear` and add:

```
ubuntu ALL=(root) NOPASSWD: /usr/bin/systemctl restart chipgear, /usr/bin/systemctl start chipgear, /usr/bin/systemctl is-active chipgear
```

**5. Virtual environment.** The workflow uses `/home/ubuntu/apps/ChipGear/.venv312/bin/python`, backed by `/opt/python/3.12/bin/python3.12`. The `chipgear.service` unit must use `/home/ubuntu/apps/ChipGear/.venv312/bin/gunicorn`.

**6. Deploy key.** On your computer:

```bash
ssh-keygen -t ed25519 -f chipgear_deploy -N "" -C github-actions
ssh-keyscan -t ed25519 <server-ip>      # output = DEPLOY_KNOWN_HOSTS
```

Add the content of `chipgear_deploy.pub` as a new line to `~/.ssh/authorized_keys` on the server. Do not commit the key files; delete them from your computer after the next step.

## GitHub secrets

Repository → Settings → Secrets and variables → Actions → New repository secret:

| Secret | Value |
| --- | --- |
| `DEPLOY_HOST` | server IP address |
| `DEPLOY_USER` | `ubuntu` |
| `DEPLOY_SSH_KEY` | the whole content of the private file `chipgear_deploy` |
| `DEPLOY_KNOWN_HOSTS` | the output of `ssh-keyscan` from above |

Port 22 must be open in the Oracle security list for GitHub's runners (it usually is open to `0.0.0.0/0`).

## First deploy

1. Run the workflow manually from the `main` branch (Actions → Deploy → Run workflow).
2. Confirm the pre-restart checks, backup path and migration plan in the Actions log.
3. Open the site and check the home page, a product, login and the admin panel (`/admin/`).
4. Future deployments must also be started manually; pushes to `main` do not trigger deployment. Each deployment keeps the server database and user uploads.

## Rollback

- Code: rerun the workflow for the previous commit or tag. This is a new deployment of older code; it is not an atomic rollback and does not automatically restore the previous virtualenv, dependencies, static files or database state.
- Database: do not restore automatically. In a separate maintenance procedure, stop the service, validate a selected `db.backup-*.sqlite3`, restore it with an approved SQLite procedure, then start the service.
- The first (server-rendered) version of the site is kept in the branch `legacy-django`.

### Manual SQLite recovery after a failed migration

If a migration fails or the database must be restored, perform this procedure manually during a maintenance window:

1. Stop the application service before touching the database. Never copy a backup over the active SQLite file while Gunicorn is running.
2. Save the current `db.sqlite3` as a separate diagnostic copy before restoring anything.
3. Check the selected `db.backup-pre-deploy-*.sqlite3` with `PRAGMA integrity_check` and confirm that it is the intended backup.
4. Restore the validated backup in place of `db.sqlite3` using an approved SQLite-safe procedure.
5. Run `PRAGMA integrity_check` again on the restored database.
6. Use a code version known to be compatible with the restored schema. Do not assume that the previous code is automatically compatible with the current database schema.
7. Check the migration state with `manage.py showmigrations` before starting the service; do not apply or reverse migrations as part of an emergency restore without a separate approved plan.
8. Start the compatible application version and perform the documented read-only health checks.

Keep the diagnostic copy and the original backup until the incident is understood and the recovery is confirmed.
