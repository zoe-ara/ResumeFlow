FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    chromium xvfb x11vnc fluxbox novnc websockify supervisor fonts-dejavu fonts-noto-core fonts-noto-extra fonts-noto-color-emoji \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/resume-inbox
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY config ./config
COPY migrations ./migrations
COPY docker ./docker
RUN chmod +x /opt/resume-inbox/docker/entrypoint.sh && mkdir -p /data/resumes /data/browser-profile /run/resume-inbox

EXPOSE 6080
ENTRYPOINT ["/opt/resume-inbox/docker/entrypoint.sh"]
