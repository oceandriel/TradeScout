FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TRADESCOUT_HOST=0.0.0.0 \
    TRADESCOUT_PORT=8080 \
    TRADESCOUT_DATA_DIR=/data

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY run.py ./
COPY tradescout ./tradescout

RUN useradd --system --uid 1000 --create-home --shell /bin/bash tradescout \
    && mkdir -p /data \
    && chown -R tradescout:tradescout /app /data

EXPOSE 8080

VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=3)" || exit 1

ENTRYPOINT ["python", "-m", "tradescout.entrypoint"]
