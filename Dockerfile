FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py /app/app.py
COPY desktop_app.py /app/desktop_app.py
# Keep the original seed database available for first-time deployments.
COPY seesa_reports.db /app/seesa_reports.db
RUN mkdir -p /var/data
EXPOSE 10000
CMD ["sh","-c","gunicorn --workers 2 --threads 4 --timeout 120 --bind 0.0.0.0:${PORT:-10000} app:app"]
