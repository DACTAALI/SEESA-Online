#!/bin/sh
set -eu
exec gunicorn --workers 2 --threads 4 --timeout 120 --bind "0.0.0.0:${PORT:-10000}" app:app
