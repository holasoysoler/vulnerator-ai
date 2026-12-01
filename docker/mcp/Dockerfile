# vulnerator-mcp — deterministic domain tools proxied to vulnerator-api.
# One image, two transports: no argument => stdio (`docker run -i`), `--http` => streamable HTTP.
# Build context is the repo root:
#   docker build -f docker/mcp/Dockerfile -t vulnerator-ai-mcp:dev .
# syntax=docker/dockerfile:1

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY docker/mcp/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY docker/mcp/vulnerator_mcp /app/vulnerator_mcp

# stdio by default; compose passes --http. stdout carries JSON-RPC only (logs go to stderr).
ENTRYPOINT ["python", "-m", "vulnerator_mcp.server"]
