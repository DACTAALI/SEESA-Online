#!/bin/bash
set -Eeuo pipefail

: "${PORT:=10000}"
: "${VNC_PASSWORD:?Set VNC_PASSWORD in Render environment variables (maximum 8 characters).}"
if [ "${#VNC_PASSWORD}" -gt 8 ]; then
  echo "ERROR: VNC_PASSWORD must be 8 characters or fewer." >&2
  exit 1
fi

mkdir -p /var/data/online_reports
# Copy the bundled database only on first deployment. Never overwrite live data.
if [ ! -f /var/data/seesa_reports.db ]; then
  cp /app/seesa_reports.db /var/data/seesa_reports.db
fi
cp /app/app.py /var/data/app.py

export HOME=/var/data
export DISPLAY=:99
export SEESA_ONLINE_REPORTS_DIR=/var/data/online_reports

# Protect the report download directory with the same deployment secret as VNC.
htpasswd -bc /etc/nginx/seesa-downloads.htpasswd seesa "$VNC_PASSWORD" >/dev/null
chmod 640 /etc/nginx/seesa-downloads.htpasswd

rm -f /tmp/.X99-lock
rm -rf /tmp/.X11-unix/X99
Xvfb :99 -screen 0 1600x1000x24 -nolisten tcp -ac -noreset >/var/data/xvfb.log 2>&1 &
XVFB_PID=$!
DISPLAY_READY=0
for i in $(seq 1 30); do
  if ! kill -0 "$XVFB_PID" 2>/dev/null; then
    echo "ERROR: Xvfb exited. Output:" >&2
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
  echo "ERROR: Xvfb display :99 did not become ready." >&2
  cat /var/data/xvfb.log >&2 || true
  exit 1
fi

fluxbox >/var/data/fluxbox.log 2>&1 &
x11vnc -display :99 -forever -shared -rfbport 5900 -passwd "$VNC_PASSWORD" -noxdamage >/var/data/x11vnc.log 2>&1 &
VNC_PID=$!
sleep 2
kill -0 "$VNC_PID" 2>/dev/null || { echo "ERROR: VNC server failed."; cat /var/data/x11vnc.log >&2 || true; exit 1; }

cd /var/data
python3 /var/data/app.py >/var/data/seesa-app.log 2>&1 &
APP_PID=$!
sleep 4
kill -0 "$APP_PID" 2>/dev/null || { echo "ERROR: SEESA desktop app stopped."; cat /var/data/seesa-app.log >&2; exit 1; }

# noVNC/websockify serves the original desktop to Chrome. Nginx exposes it
# externally and provides password-protected online report downloads.
websockify --web=/usr/share/novnc 6080 127.0.0.1:5900 >/var/data/websockify.log 2>&1 &
WEBSOCKIFY_PID=$!
sleep 2
kill -0 "$WEBSOCKIFY_PID" 2>/dev/null || { echo "ERROR: websockify failed."; cat /var/data/websockify.log >&2 || true; exit 1; }

cat >/etc/nginx/sites-available/default <<NGINX
server {
    listen ${PORT};
    server_name _;
    client_max_body_size 30m;

    location = /healthz {
        access_log off;
        default_type text/plain;
        return 200 "ok";
    }

    location = /downloads {
        return 301 /downloads/;
    }

    location /downloads/ {
        auth_basic "SEESA report downloads";
        auth_basic_user_file /etc/nginx/seesa-downloads.htpasswd;
        alias /var/data/online_reports/;
        autoindex on;
        autoindex_exact_size off;
        autoindex_localtime on;
        add_header Cache-Control "no-store";
    }

    location /websockify {
        proxy_pass http://127.0.0.1:6080;
        proxy_http_version 1.1;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host \$host;
        proxy_read_timeout 86400;
    }

    # noVNC's static directory has no index.html on this image.
    # Send the service root directly to the remote desktop page.
    location = / {
        return 302 "/vnc.html?autoconnect=1&resize=remote&path=websockify";
    }

    location / {
        proxy_pass http://127.0.0.1:6080;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_read_timeout 86400;
    }
}
NGINX

nginx -t
nginx -g 'daemon off;' &
NGINX_PID=$!

cleanup() {
  kill "$APP_PID" "$VNC_PID" "$XVFB_PID" "$WEBSOCKIFY_PID" "$NGINX_PID" 2>/dev/null || true
}
trap cleanup EXIT TERM INT
wait "$NGINX_PID"
