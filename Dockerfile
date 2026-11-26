# Production image for the staging / pilot deployment. No secrets are baked in.
FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:0.7.18 /uv /usr/local/bin/uv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH="/app/.venv/bin:$PATH"
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .
# Collect static files. These values exist only for this build step; real settings come from the host's secret store.
RUN DEBUG=false SECRET_KEY=build-step-only-not-a-real-key-000000000000000000000000000000000000 ALLOWED_HOSTS=build.invalid \
    CACHE_BACKEND=database NOTIFICATION_PROVIDER=email EMAIL_HOST=build.invalid TRUSTED_PROXY_COUNT=0 python manage.py collectstatic --noinput
RUN useradd --system --home /app pilot && mkdir -p /data && chown -R pilot /data /app/staticfiles \
    && install -m 755 deploy/pilot-manage /usr/local/bin/pilot-manage
EXPOSE 8080
# Starts as root only to take ownership of the data disk, then drops to the "pilot" user (see deploy/entrypoint.sh).
ENTRYPOINT ["/app/deploy/entrypoint.sh"]
CMD ["gunicorn", "config.wsgi", "--bind", "0.0.0.0:8080", "--workers", "2", "--timeout", "30", "--access-logfile", "-", "--forwarded-allow-ips", "*"]
