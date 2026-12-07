# One image for the API and the worker; render.yaml chooses the command.
# shortcut: uv is installed unpinned; the dependencies themselves are pinned by uv.lock (--frozen).
# Upgrade: pin the uv version or copy it from a digest-pinned image before any production use.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_PROJECT_ENVIRONMENT=/opt/venv
RUN pip install --no-cache-dir uv && useradd --system --no-create-home nexoro

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
COPY app ./app
COPY certs ./certs

ENV PATH="/opt/venv/bin:$PATH"
USER nexoro
# The API. The worker overrides this with: python -m app.worker
CMD ["sh", "-c", "exec uvicorn app.production_app:create_production_app --factory --host 0.0.0.0 --port ${PORT:-8000}"]
