FROM python:3.12-slim AS construcao

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN python -m venv /opt/venv
COPY requirements.txt /tmp/requirements.txt
RUN /opt/venv/bin/pip install -r /tmp/requirements.txt


FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH \
    RESERVAS_DATABASE_URL=sqlite:////data/reservas.db

RUN groupadd --gid 1001 elvoo \
    && useradd --uid 1001 --gid 1001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin elvoo \
    && mkdir -p /data /var/lib/elvoo \
    && chown elvoo:elvoo /data /var/lib/elvoo \
    && chmod 700 /data /var/lib/elvoo

WORKDIR /app
COPY --from=construcao /opt/venv /opt/venv
COPY app ./app

USER 1001:1001

EXPOSE 8000

CMD ["python", "-m", "uvicorn", "app.main:criar_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-server-header"]
