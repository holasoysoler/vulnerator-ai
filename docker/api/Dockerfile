# vulnerator-api — deterministic advisory findings API (no LLM, no target contact).
# Build context is the repo root so the purple-team corpus can be baked in:
#   docker build -f docker/api/Dockerfile -t vulnerator-ai-api:dev .
# syntax=docker/dockerfile:1

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY docker/api/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY docker/api/app /app/app
# Advisory corpus: the repo's own purple-team markdown, read-only at runtime.
COPY purple-team/ /corpus/purple-team/
ENV CORPUS_DIR=/corpus/purple-team

EXPOSE 8642
CMD ["python", "-m", "app.main"]
