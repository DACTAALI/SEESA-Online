# SEESA Desktop — browser-hosted online deployment

This deployment keeps the original SEESA Tkinter desktop application and displays it in Chrome through noVNC. The application screens and existing menus/functions are not rebuilt or redesigned. `app.py` is only adjusted to use a persistent hosted database and to publish generated class-report PDFs for authenticated browser downloads.

## Deploy on Render

1. Extract this ZIP.
2. Create a **private** GitHub repository and upload the contents of `SEESA_Desktop_Online_Exact` to the repository root (not the ZIP itself).
3. In Render, select **New + → Blueprint**, connect the repository, and apply `render.yaml`.
4. Set `VNC_PASSWORD` in the Render environment. Use a strong password of **8 characters or fewer** (the VNC protocol used here has this limit).
5. Keep the Starter plan and the persistent disk mounted at `/var/data`. Do not remove the disk when redeploying.
6. Wait for Render to report **Live**, then open the service's HTTPS URL in Chrome. The page automatically opens the hosted SEESA desktop.
7. When prompted by noVNC, enter the `VNC_PASSWORD`. This is the remote-desktop password; it does not replace or modify any application login screen.

## Online database

- The live database is `/var/data/seesa_reports.db` on Render's persistent disk.
- The bundled database is copied to that location only on the first start. Later starts do not overwrite the live database.
- SQLite uses WAL journaling, foreign-key enforcement, and a 30-second busy timeout.
- Keep the GitHub repository private because the bundled database may contain learner information.
- Back up the database regularly using the application's existing backup function and retain a separate secure copy.

## Download generated reports in Chrome

1. In SEESA, open the existing Report Cards area and use the existing class PDF generation function.
2. Choose a destination folder in the hosted desktop dialog as before. The application also copies each generated PDF into the persistent online reports folder.
3. In another Chrome tab, open `https://YOUR-SERVICE.onrender.com/downloads/`.
4. Sign in with username `seesa` and the `VNC_PASSWORD` configured in Render. Select a PDF to download it to the device running Chrome.

The `/downloads/` directory is protected by HTTP Basic Authentication. Only reports generated after this deployment are copied to the online download folder; existing files in the selected desktop folder are not automatically uploaded.

## Important limitations

- Browser dialogs belong to the hosted desktop, not the local phone/computer. Use `/downloads/` to retrieve generated class PDFs onto your device.
- The application remains a single hosted desktop session with its existing SQLite database. It is not a multi-user web rewrite.
- Do not remove the persistent disk or change its mount path. Doing so risks losing the live database and online reports.
- For troubleshooting, inspect Render logs and `/var/data/xvfb.log`, `/var/data/x11vnc.log`, `/var/data/websockify.log`, and `/var/data/seesa-app.log`.
