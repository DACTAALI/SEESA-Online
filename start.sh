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

# Start a clean virtual X display and report the real Xvfb error if it fails.
rm -f /tmp/.X99-lock
rm -rf /tmp/.X11-unix/X99
Xvfb :99 -screen 0 1600x1000x24 -nolisten tcp -ac -noreset >/var/data/xvfb.log 2>&1 &
XVFB_PID=$!
DISPLAY_READY=0
for i in $(seq 1 30); do
  if ! kill -0 "$XVFB_PID" 2>/dev/null; then
    echo "ERROR: Xvfb process exited during startup. Xvfb output follows:" >&2
    cat /var/data/xvfb.log >&2 || true
    exit 1
  fi
  if xdpyinfo -display :99 >/dev/null 2>&1; then
    DISPLAY_READY=1
    break
  fi
  sleep 1
done
if [ "$DISPLAY_READY" -ne 1 ]; then
  echo "ERROR: Xvfb is still running but display :99 did not become ready. Xvfb output follows:" >&2
  cat /var/data/xvfb.log >&2 || true
  echo "Display-related processes:" >&2
  ps aux | grep -E '[X]vfb|[X]org' >&2 || true
  exit 1
fi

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
exec websockify --web=/usr/share/novnc "${PORT}" 127.0.0.1:5900
