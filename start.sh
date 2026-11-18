#!/bin/bash
set -Eeuo pipefail

: "${PORT:=10000}"
: "${VNC_PASSWORD:?Set VNC_PASSWORD in Render environment variables (maximum 8 characters).}"
if [ "${#VNC_PASSWORD}" -gt 8 ]; then
  echo "ERROR: VNC_PASSWORD must be 8 characters or fewer." >&2
  exit 1
fi

mkdir -p /var/data
# Preserve the exact desktop app.py source while using the persistent disk for its database.
cp /app/app.py /var/data/app.py
if [ ! -f /var/data/seesa_reports.db ]; then
  cp /app/seesa_reports.db /var/data/seesa_reports.db
fi

export HOME=/var/data
export DISPLAY=:99

Xvfb :99 -screen 0 1600x1000x24 -ac +extension GLX +render -noreset >/var/data/xvfb.log 2>&1 &
XVFB_PID=$!
for i in $(seq 1 20); do
  if xdpyinfo -display :99 >/dev/null 2>&1; then break; fi
  sleep 1
done
xdpyinfo -display :99 >/dev/null 2>&1 || { echo "ERROR: Virtual display failed to start."; exit 1; }

fluxbox >/var/data/fluxbox.log 2>&1 &

x11vnc -display :99 -forever -shared -rfbport 5900 -passwd "$VNC_PASSWORD" -noxdamage >/var/data/x11vnc.log 2>&1 &
VNC_PID=$!
sleep 2
kill -0 "$VNC_PID" 2>/dev/null || { echo "ERROR: VNC server failed. See /var/data/x11vnc.log"; exit 1; }

cd /var/data
python3 /var/data/app.py >/var/data/seesa-app.log 2>&1 &
APP_PID=$!
sleep 4
kill -0 "$APP_PID" 2>/dev/null || { echo "ERROR: SEESA desktop app stopped. See /var/data/seesa-app.log"; cat /var/data/seesa-app.log; exit 1; }

cleanup() {
  kill "$APP_PID" "$VNC_PID" "$XVFB_PID" 2>/dev/null || true
}
trap cleanup EXIT TERM INT

# Serve the browser landing page and noVNC, forwarding WebSocket traffic to VNC.
exec websockify --web=/usr/share/novnc --web-port "${PORT}" 0.0.0.0:5901 127.0.0.1:5900
