#!/usr/bin/env bash
# =============================================================================
# install.sh — vulnerator-ai: generate secrets, write .env and bring the stack up.
# =============================================================================
# Not one prompt: nothing in the stack calls a model (omp is the only model caller
# and reads its provider key from its own environment), so the installer only needs
# to generate LOCAL secrets:
#   VULNERATOR_API_SERVER_KEY   bearer for vulnerator-api (:8642)
#   VULNERATOR_MCP_INBOUND_TOKEN inbound bearer for the HTTP MCP service (:8770)
#   POSTGRES_PASSWORD           findings store
#   VULNERATOR_PUBLISH_ADDR     where to publish the API (default 0.0.0.0)
#
# Re-running reuses the secrets already in .env; --rotate generates new ones.
# No secret is ever echoed.
#
# Usage:
#   ./install.sh              # write .env and docker compose up -d --build
#   ./install.sh --no-up      # write .env only
#   ./install.sh --rotate     # new secrets (Postgres keeps the old volume password,
#                             # so also remove the volume if you rotate deliberately)
# =============================================================================
set -euo pipefail

cd "$(dirname "$0")"
umask 077

ENV_FILE=".env"
ENV_EXAMPLE=".env.example"
HEALTH_TIMEOUT=300
HEALTH_INTERVAL=5

ROTATE=0
NO_UP=0

usage() {
  cat <<'EOF'
install.sh — vulnerator-ai installer

Usage:
  ./install.sh [options]

Options:
  --rotate    Generate new secrets even when .env already holds values.
  --no-up     Write .env only; do not run docker compose.
  -h, --help  Show this help.

Writes .env (mode 600) with VULNERATOR_API_SERVER_KEY, VULNERATOR_MCP_INBOUND_TOKEN,
POSTGRES_PASSWORD and VULNERATOR_PUBLISH_ADDR, then builds and starts postgres,
vulnerator-api and mcp and waits up to 300s for all three to report healthy.

After a successful run, register the MCP server:
  python3 scripts/register-mcp.py
EOF
}

die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
info() { printf '==> %s\n' "$*"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --rotate) ROTATE=1 ;;
    --no-up) NO_UP=1 ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      usage >&2
      die "unknown option '$1'"
      ;;
  esac
  shift
done

# --- 1. Preflight ------------------------------------------------------------
info "Checking prerequisites"
command -v docker >/dev/null 2>&1 \
  || die "docker is not installed or not on PATH (https://docs.docker.com/get-docker/)"
docker compose version >/dev/null 2>&1 \
  || die "the 'docker compose' v2 plugin is not available (https://docs.docker.com/compose/install/)"
docker info >/dev/null 2>&1 \
  || die "the docker daemon is not reachable (is Docker running?)"
[ -f "$ENV_EXAMPLE" ] \
  || die "$ENV_EXAMPLE is missing; run this script from the repo root"

# --- 2. Secret generation ----------------------------------------------------
gen_secret() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 32
  elif command -v python3 >/dev/null 2>&1; then
    python3 -c 'import secrets; print(secrets.token_hex(32))'
  else
    die "neither openssl nor python3 is available to generate secrets"
  fi
}

# --- 3. Reuse the secrets already in .env ------------------------------------
env_get() {
  [ -f "$ENV_FILE" ] || return 0
  sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1 | tr -d '\r' \
    | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}

API_KEY="$(env_get VULNERATOR_API_SERVER_KEY)"
MCP_TOKEN="$(env_get VULNERATOR_MCP_INBOUND_TOKEN)"
PG_PASSWORD="$(env_get POSTGRES_PASSWORD)"
PUBLISH_ADDR="$(env_get VULNERATOR_PUBLISH_ADDR)"

if [ "$ROTATE" -eq 1 ]; then
  info "Rotating secrets"
  API_KEY=""
  MCP_TOKEN=""
  PG_PASSWORD=""
fi

[ -n "$API_KEY" ] || API_KEY="$(gen_secret)"
[ -n "$MCP_TOKEN" ] || MCP_TOKEN="$(gen_secret)"
[ -n "$PG_PASSWORD" ] || PG_PASSWORD="$(gen_secret)"
[ -n "$PUBLISH_ADDR" ] || PUBLISH_ADDR="0.0.0.0"

# The three secrets must stay distinct (a hand-edited .env can collapse them).
while [ "$MCP_TOKEN" = "$API_KEY" ]; do MCP_TOKEN="$(gen_secret)"; done
while [ "$PG_PASSWORD" = "$API_KEY" ] || [ "$PG_PASSWORD" = "$MCP_TOKEN" ]; do
  PG_PASSWORD="$(gen_secret)"
done

# --- 4. Write .env atomically ------------------------------------------------
tmp=".env.tmp.$$"
trap 'rm -f "$tmp"' EXIT
{
  printf 'VULNERATOR_API_SERVER_KEY=%s\n' "$API_KEY"
  printf 'VULNERATOR_MCP_INBOUND_TOKEN=%s\n' "$MCP_TOKEN"
  printf 'POSTGRES_PASSWORD=%s\n' "$PG_PASSWORD"
  printf 'VULNERATOR_PUBLISH_ADDR=%s\n' "$PUBLISH_ADDR"
} >"$tmp"
chmod 600 "$tmp"
mv -f "$tmp" "$ENV_FILE"
trap - EXIT
info ".env written (mode 600, 4 keys)"

if [ "$NO_UP" -eq 1 ]; then
  info "Skipping docker compose (--no-up)"
  exit 0
fi

# --- 5. Bring the stack up ---------------------------------------------------
info "Building and starting postgres, vulnerator-api and mcp"
docker compose up -d --build

# --- 6. Health gate ----------------------------------------------------------
# `docker compose ps --format` renders an empty Health for containers without a
# healthcheck; such a container counts as healthy while it is running.
wait_healthy() {
  local deadline=$((SECONDS + HEALTH_TIMEOUT))
  local services healthy name health state
  while [ "$SECONDS" -lt "$deadline" ]; do
    services=0
    healthy=0
    while IFS='|' read -r name health state; do
      [ -n "$name" ] || continue
      services=$((services + 1))
      if [ "$health" = "healthy" ] || { [ -z "$health" ] && [ "$state" = "running" ]; }; then
        healthy=$((healthy + 1))
      fi
    done < <(docker compose ps -a --format '{{.Name}}|{{.Health}}|{{.State}}' 2>/dev/null || true)
    if [ "$services" -ge 3 ] && [ "$healthy" -eq "$services" ]; then
      return 0
    fi
    sleep "$HEALTH_INTERVAL"
  done
  return 1
}

if ! wait_healthy; then
  echo >&2
  echo "ERROR: the stack did not become healthy within ${HEALTH_TIMEOUT}s" >&2
  docker compose ps -a >&2 || true
  docker compose logs --tail=50 >&2 || true
  exit 1
fi

# --- 7. Summary --------------------------------------------------------------
echo
docker compose ps
echo
info "healthy. Endpoints:"
printf '    API   http://127.0.0.1:8642/health\n'
printf '    MCP   http://127.0.0.1:8770/healthz\n'
echo
info "Register the MCP server for your assistant: python3 scripts/register-mcp.py"
