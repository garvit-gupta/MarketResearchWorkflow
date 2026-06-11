# SurfCoders for Agentic AI — Cloud Run image.
# Contains both Python (FastAPI agent server) and Node.js (Phoenix MCP server).
# The PhoenixInspectorAgent shells out to `npx @arizeai/phoenix-mcp`, which is
# pre-installed globally so cold-start latency stays under a few seconds.

FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    UV_LINK_MODE=copy \
    PORT=8080

# System deps + Node.js 20 (required for @arizeai/phoenix-mcp).
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates gnupg \
 && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
 && apt-get install -y --no-install-recommends nodejs \
 && apt-get clean \
 && rm -rf /var/lib/apt/lists/*

# Pre-install the Phoenix MCP server so the inspector doesn't pay the
# `npx -y` install cost on every cold start.
RUN npm install -g @arizeai/phoenix-mcp@latest \
 && npm cache clean --force

# Install uv for fast, deterministic Python dependency resolution.
RUN pip install --no-cache-dir uv

WORKDIR /app

# Cache dependency install separately from app source.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev

COPY app ./app
COPY datasets ./datasets
COPY product_inputs.json ./

EXPOSE 8080
# Shell form so Cloud Run's injected $PORT is respected (falls back to 8080).
CMD ["sh", "-c", "uv run --no-dev uvicorn app.server:app --host 0.0.0.0 --port ${PORT:-8080}"]
