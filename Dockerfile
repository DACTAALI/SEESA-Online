FROM debian:bookworm-slim
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 python3-tk python3-reportlab python3-openpyxl python3-xlrd \
    xvfb x11-utils fluxbox x11vnc novnc websockify nginx apache2-utils \
    ca-certificates fonts-liberation \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY app.py /app/app.py
COPY seesa_reports.db /app/seesa_reports.db
COPY start.sh /app/start.sh
RUN chmod +x /app/start.sh
EXPOSE 10000
CMD ["/app/start.sh"]
