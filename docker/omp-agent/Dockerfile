# vulnerator-ai — omp-agent: the OODA brain (omp 19.4.0) behind the Hermes-shaped API.
#
# The image runs two things:
#   1. `omp acp` on stdio (spawned by the bridge) — the agent runtime that drives the kali
#      and playwright MCP servers.
#   2. the bridge (`server.py`) on :8642 — the SAME HTTP contract Hermes exposed, so
#      vulnerator-mcp and vulnerator-web keep working unchanged: runs lifecycle
#      (POST /v1/runs, GET /v1/runs/{id}, /events SSE, /steer, /stop), /health, and the
#      sessions feed (/api/sessions, /api/sessions/{id}/messages) read from omp's own
#      JSONL session history.
#
# The omp binary is 317 MB and is NOT vendored in git: build-local-images.sh stages it at
# docker/omp-agent/bin/omp (gitignored) from `command -v omp` before building.
# syntax=docker/dockerfile:1

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OMP_HOME=/root/.omp/agent \
    PYTHONPATH=/opt/omp-agent

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates \
 && rm -rf /var/lib/apt/lists/*

COPY docker/omp-agent/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# The agent binary, staged by build-local-images.sh.
COPY docker/omp-agent/bin/omp /usr/local/bin/omp
RUN chmod +x /usr/local/bin/omp

# Bridge modules (sessions adapter, ACP client, runs registry, HTTP server).
COPY docker/omp-agent/ /opt/omp-agent/
RUN chmod +x /opt/omp-agent/entrypoint.sh

# The agent's working directory: AGENTS.md is assembled from the upstream declarative
# profile by entrypoint.sh, and the pentest skills are discovered from here.
WORKDIR /opt/agent
COPY agent-ooda/profile/SOUL.md /opt/agent/SOUL.md
COPY agent-ooda/context/AGENTS.md /opt/agent/RULES.md
COPY agent-ooda/skills /opt/agent/skills

EXPOSE 8642
ENTRYPOINT ["/opt/omp-agent/entrypoint.sh"]
