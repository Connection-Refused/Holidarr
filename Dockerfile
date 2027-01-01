FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CONFIG_PATH=/config/config.yml

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/

RUN groupadd --system appgroup \
    && useradd --system --gid appgroup --no-create-home --shell /usr/sbin/nologin appuser \
    && mkdir -p /config /config/logs \
    && chown -R appuser:appgroup /config

VOLUME ["/config"]

EXPOSE 9789

USER appuser

ENTRYPOINT ["python", "-m", "app.main"]
