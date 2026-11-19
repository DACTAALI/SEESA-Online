# SEESA Report Card Manager — Corrected Render Deployment Package

This package is a browser-based Flask application. Other computers, tablets and phones access it through the Render URL; they do not need Python or the source files installed locally.

## Root files required in the GitHub repository

Make sure these files are in the **repository root** (not nested inside another `source code` folder):
- `app.py`
- `desktop_app.py`
- `Dockerfile` (exact filename; not `Dockerfile.txt`)
- `requirements.txt`
- `render.yaml`
- `seesa_reports.db`
- `start.sh` (optional)

## Deploy to Render

1. Back up your current Render database before changing the service.
2. Upload/commit these package files to the GitHub repository connected to your Render service. Place them at the repository root.
3. Render Dashboard → your service → Settings. Confirm **Runtime = Docker** and the Dockerfile path is `./Dockerfile`.
4. Confirm the persistent disk is attached and mounted at `/var/data`. **Keep the existing disk** if it contains the live database. Do not delete it or create a replacement unless you have a verified backup.
5. Environment variables:
   - `SEESA_DATA_DIR` = `/var/data`
   - `ADMIN_USERNAME` = the intended initial admin username
   - `ADMIN_PASSWORD` = set a strong initial password (do not put this in GitHub)
   - `SECRET_KEY` = a stable random secret; use Render's generated value or a long random value
6. Deploy the latest commit. The service health check is `/healthz`.
7. Open the public Render URL on another device. It should show the login page; no local source file is required.

## Persistent database behavior

- The SQLite database is stored at `/var/data/seesa_reports.db` on the Render persistent disk.
- The included seed `seesa_reports.db` is copied into the persistent disk only if the persistent copy does not already exist. Later deploys should not overwrite the live database.
- Reports are stored under the persistent data directory.
- Keep the existing persistent disk when redeploying, and make a backup before major changes.

## Login recovery

If an existing database already has administrator credentials, changing `ADMIN_USERNAME` / `ADMIN_PASSWORD` in Render may not overwrite stored credentials. Use `/reset-credentials` with the configured `SECRET_KEY` (or `RESET_KEY`) as the master recovery key to change the stored username and password.

## Render Blueprint

`render.yaml` defines a Docker web service, health check, persistent disk, generated `SECRET_KEY`, `ADMIN_USERNAME`, and prompts for `ADMIN_PASSWORD`. If you use the Blueprint, review the service and disk settings before applying.
