# HexQuest game service. Build from the backend folder:
#   docker build -t hexquest-server .
# The same image runs every role:
#   single-process server (default CMD):
#     docker run -d --name hexquest -p 8765:8765 -v hexquest-data:/data hexquest-server
#   distributed deployment (gateway, matchmaker, game workers, Redis, PostgreSQL):
#     docker compose up -d --build --scale worker=3        (see docker-compose.yml)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HEXQUEST_DB=/data/hexquest.db \
    HEXQUEST_AGENT_DELAY=1.2 \
    HEXQUEST_HEALTH_PORT=8765

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY hexquest ./hexquest
COPY models ./models

RUN useradd --create-home --uid 10001 hexquest && mkdir -p /data && chown hexquest /data
USER hexquest
VOLUME ["/data"]
EXPOSE 8765 9101

# HEXQUEST_HEALTH_PORT is the role's HTTP port (8765 server / gateway, 9101 worker).
HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import json,os,sys,urllib.request; r=json.load(urllib.request.urlopen('http://127.0.0.1:'+os.environ['HEXQUEST_HEALTH_PORT']+'/health', timeout=4)); sys.exit(0 if r['ok'] else 1)"

CMD ["python", "-m", "uvicorn", "hexquest.server.app:app", "--host", "0.0.0.0", "--port", "8765"]
