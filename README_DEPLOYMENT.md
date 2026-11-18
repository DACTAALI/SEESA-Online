# SEESA Desktop — browser-hosted online version

This package runs the **unchanged original Tkinter desktop program** on a hosted virtual desktop. It does not convert or redesign the desktop screens. The browser displays that hosted desktop through noVNC.

## Deploy to Render

1. Extract this ZIP on your computer.
2. Create a **private** GitHub repository.
3. Upload the contents of the `SEESA_Desktop_Online_Exact` folder to the repository root. Upload `Dockerfile`, `render.yaml`, `start.sh`, `index.html`, `app.py`, and `seesa_reports.db`; do not upload only the ZIP file.
4. In Render choose **New + → Blueprint**, connect the repository, and apply the blueprint. Alternatively create a Docker Web Service from the repository and use the included Dockerfile.
5. Set the environment variable `VNC_PASSWORD` to a password of 8 characters maximum. This is the remote desktop connection password, not the application's own login.
6. Keep the Starter plan and persistent disk mounted at `/var/data`. Do not remove the disk when redeploying.
7. Wait until Render reports **Live**, then open the service's `https://...onrender.com` address. The root page automatically opens the browser desktop. Enter the VNC password when prompted.

## Important

- Do not double-click `app.py` on your own computer. That launches the desktop application locally in Python; it does not deploy it online.
- Do not upload the ZIP as a single file to GitHub. Extract it and upload the files inside the folder.
- `app.py` is the original desktop source and must not be edited for this deployment.
- The school database is stored on Render's persistent disk at `/var/data/seesa_reports.db`.
- Keep the repository private because the included database contains learner information.
- If Render fails, open the service's **Logs** and look for `/var/data/seesa-app.log`, `/var/data/xvfb.log`, or `/var/data/x11vnc.log`.
- Browser-hosted desktop file dialogs operate on the hosted computer, not directly on the phone/computer you are using to connect.
