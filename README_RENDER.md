# SEESA browser application — Render deployment

This replaces the old Tkinter/noVNC desktop deployment with a Flask web application. The original desktop program is retained as `desktop_app.py`; its UNEB grading lookup tables are loaded by the browser app so the existing grading reference data remains available.

## Files to put in the GitHub repository

Replace/add these files in the same folder as the existing `seesa_reports.db`:

- `app.py` — browser application and login page
- `desktop_app.py` — preserved original Tkinter source used for the UNEB grading lookup tables
- `Dockerfile`
- `requirements.txt`
- `render.yaml` (optional Render Blueprint)
- `start.sh` (optional direct startup command)

**Keep the existing `seesa_reports.db` file in the repository.** The original Dockerfile already expected this file. On a new Render disk the app copies it into `/var/data`; on later deployments it does not overwrite the live database.

## Render configuration

1. Commit and push the files above to the GitHub repository connected to Render.
2. In Render, use a **Docker** web service (the included Dockerfile).
3. Attach a persistent disk mounted at `/var/data` (the `render.yaml` Blueprint requests a 1 GB disk).
4. Add these environment variables:
   - `ADMIN_USERNAME` = the username you want to use (for example `admin`)
   - `ADMIN_PASSWORD` = a strong password you choose (required; do not commit it to GitHub)
   - `SECRET_KEY` = a long random secret (Render can generate this)
   - `SEESA_DATA_DIR` = `/var/data`
5. Deploy. Open the Render service URL; `/` redirects to the SEESA login page. Sign in with the configured username and password.

The app listens on Render's `PORT`, exposes `/healthz`, and stores the SQLite database and generated report files on the persistent disk.

## Important migration note

If your current Render service already has a persistent disk containing `/var/data/seesa_reports.db`, keep and reattach that same disk. Do not delete or recreate it during this conversion. The new app uses that same database path. Make a database backup before changing the service.

## Validation

`python -m py_compile app.py` succeeds. The execution environment used to prepare these files did not have network access to install Flask, so an end-to-end local Flask test was not possible here. Render installs Flask and the other dependencies from `requirements.txt` during the Docker build.
