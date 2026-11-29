# HexQuest game service. Build from the backend folder:
#   docker build -t hexquest-server .
#   docker run -d --name hexquest -p 8765:8765 -v hexquest-data:/data hexquest-server
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HEXQUEST_DB=/data/hexquest.db \
    HEXQUEST_AGENT_DELAY=0.35

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY hexquest ./hexquest
COPY models ./models

RUN useradd --create-home --uid 10001 hexquest && mkdir -p /data && chown hexquest /data
USER hexquest
VOLUME ["/data"]
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import json,urllib.request,sys; sys.exit(0 if json.load(urllib.request.urlopen('http://127.0.0.1:8765/health', timeout=4))['ok'] else 1)"

CMD ["python", "-m", "uvicorn", "hexquest.server.app:app", "--host", "0.0.0.0", "--port", "8765"]
