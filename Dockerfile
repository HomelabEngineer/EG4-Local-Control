# EG4 Local Control — local replacement for EG4 Monitor (FlexBOSS / GridBOSS / XP / PV series)
# Python 3.13 is required: the stdlib TLS-PSK support used for encrypted EG4 dongles landed in 3.13.
FROM python:3.13-slim

ARG VERSION=1.4.0
LABEL org.opencontainers.image.title="EG4 Local Control" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.source="https://github.com/HomelabEngineer/eg4-local-control"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    TZ=America/New_York

WORKDIR /opt/eg4local
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

RUN mkdir -p /data
# Runs as root so it can write any bind-mounted /data (Unraid appdata etc.) and open
# /dev/ttyUSB* for RS485 adapters. Add `user: "99:100"` in compose if you prefer.

VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s --start-period=30s \
  CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8080/api/auth', timeout=4)" || exit 1

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers"]
