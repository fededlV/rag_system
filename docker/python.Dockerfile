# syntax=docker/dockerfile:1.7
FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b AS builder
WORKDIR /build
COPY pyproject.toml ./
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir --upgrade pip

FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b AS runtime
LABEL org.opencontainers.image.title="python-service" \
      org.opencontainers.image.description="Hardened non-root Python runtime" \
      org.opencontainers.image.source="https://example.invalid/repo" \
      org.opencontainers.image.licenses="MIT"
RUN groupadd --gid 10001 app && useradd --uid 10001 --gid 10001 --shell /usr/sbin/nologin app
WORKDIR /app
COPY --from=builder --chown=10001:10001 /opt/venv /opt/venv
COPY --chown=10001:10001 src ./src
ENV PATH="/opt/venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"]
EXPOSE 8000
ENTRYPOINT ["python3", "-m", "src.main"]
