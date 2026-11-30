# Layers are ordered so the slow parts (deps, Chromium) are cached and only the
# cheap COPY/install of our own code reruns when the code changes.

FROM python:3.12-slim AS deps
WORKDIR /app
ENV PYTHONPATH=/app
COPY requirements.txt ./
# pip's download cache lives in a BuildKit cache mount, outside the image: a build that
# fails halfway (dropped connection) keeps the wheels it already fetched for the next try.
RUN --mount=type=cache,target=/root/.cache/pip pip install -r requirements.txt

# --- mocks (merchants, bank): no browser needed
FROM deps AS base
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-deps .
COPY mocks ./mocks
COPY fixtures ./fixtures
COPY config ./config

# --- agent: headless Chromium for the browser tools
FROM deps AS agent
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && python -m playwright install --with-deps chromium && chmod -R a+rx /ms-playwright \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-deps .
COPY mocks ./mocks
COPY fixtures ./fixtures
COPY config ./config
# Bounded graceful shutdown: the dashboard's SSE stream never closes on its own, so without
# this uvicorn waits forever on SIGTERM and the app's polling loops keep running (tests/test_shutdown.py).
CMD ["uvicorn", "iris.app:app", "--host", "0.0.0.0", "--port", "8000", "--timeout-graceful-shutdown", "3"]
