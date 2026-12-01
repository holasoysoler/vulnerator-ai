#!/usr/bin/env bash
# Entrypoint of the omp-agent service: materialize the omp profile, then run the bridge.
#
# Everything here is idempotent: the named volume (/root/.omp) survives restarts, so the
# profile is rewritten on every boot from the container's environment and the image's
# declarative sources (AGENTS.md + skills), while sessions/history stay in the volume.
set -euo pipefail

OMP_HOME="${OMP_HOME:-/root/.omp/agent}"
AGENT_DIR="${OMP_AGENT_DIR:-/opt/agent}"
DEFAULT_MODEL="${OPENROUTER_MODEL:-mistralai/mistral-large-4-0}"

die() { printf 'ERROR: %s\n' "$*" >&2; exit 2; }

# A model credential must exist: either the OpenRouter key from .env (the normal path) or
# credentials already stored in the omp profile volume (`docker compose exec omp-agent omp`
# then `omp auth`, or an imported profile). omp reads the env key first when both exist.
if [ -z "${OPENROUTER_API_KEY:-}" ] && [ ! -s "$OMP_HOME/agent.db" ]; then
  die "no LLM credential: set OPENROUTER_API_KEY in .env (or store omp credentials in the profile volume)."
fi
[ -n "${OMP_API_SERVER_KEY:-}" ] \
  || die "OMP_API_SERVER_KEY is empty: the :8642 API must be authenticated (generate one with openssl rand -hex 32)."
command -v omp >/dev/null 2>&1 || die "omp is not on PATH inside the image"

mkdir -p "$OMP_HOME/sessions" "$AGENT_DIR" "$OMP_HOME/skills"

# --- 1. System prompt: SOUL (identity/role) + engagement rules ------------------
cat "$AGENT_DIR/SOUL.md" "$AGENT_DIR/RULES.md" > "$AGENT_DIR/AGENTS.md"

# Skills ship with the image; expose them both as user-global skills and as a project
# skills dir so every omp discovery path finds them.
if [ -d "$AGENT_DIR/skills" ]; then
  cp -R "$AGENT_DIR/skills/." "$OMP_HOME/skills/" 2>/dev/null || true
  mkdir -p "$AGENT_DIR/.omp/skills"
  cp -R "$AGENT_DIR/skills/." "$AGENT_DIR/.omp/skills/" 2>/dev/null || true
fi

# --- 1b. Plugin skills (SHIELDED) ----------------------------------------------
# Each live plugin's skill/ dir is copied under its own name into the omp skills root.
# A plugin dir ending in .disabled is skipped with the SAME suffix as the Python layer
# (plugin_api.DISABLED_SUFFIX). INVARIANT: nothing here may abort startup — the block is
# gated on the directory and runs inside a `set +e` subshell, mirroring the old compose
# loop that these rules came from (pinned by docker/kali/tests/test_disabled_parity.py).
if [ -d /opt/plugins ]; then
  ( set +e
    for d in /opt/plugins/*/; do
      [ -d "$d" ] || continue
      name="$(basename "$d")"
      case "$name" in *.disabled) continue ;; esac
      [ -d "${d}skill" ] || continue
      mkdir -p "$OMP_HOME/skills/$name" 2>/dev/null || continue
      cp -R "${d}skill/." "$OMP_HOME/skills/$name/" 2>/dev/null || true
    done
  ) || true
fi

# --- 2. Model roles + unattended approvals -------------------------------------
# One model for every role: the OODA driver. Approved because the stack is unattended
# (compose has no human at a prompt); the operator's authorization is the .env target.
MODEL="${DEFAULT_MODEL}"
case "$MODEL" in
  */*/*|openrouter/*) : ;;                      # already provider-qualified
  *) MODEL="openrouter/$MODEL" ;;
esac

cat > "$OMP_HOME/config.yml" <<EOF
modelRoles:
  default: "$MODEL"
  task: "$MODEL"
  smol: "$MODEL"
  slow: "$MODEL"
  plan: "$MODEL"
  judge: "$MODEL"
  memory: "$MODEL"
tools:
  approvalMode: yolo
EOF

# --- 3. MCP servers the brain drives (compose service DNS) ---------------------
python3 - "$OMP_HOME/mcp.json" <<'PY'
import json, os, sys

dest = sys.argv[1]
servers = {
    "kali": {"type": "http", "url": os.environ.get("OMP_MCP_KALI_URL") or "http://kali:8900"},
    "playwright": {
        "type": "http",
        "url": os.environ.get("OMP_MCP_PLAYWRIGHT_URL") or "http://playwright-mcp:8931/mcp",
    },
}
with open(dest, "w", encoding="utf-8") as fh:
    json.dump({"mcpServers": servers}, fh, indent=2)
    fh.write("\n")
PY

# --- 4. The bridge (Hermes-shaped API over omp) --------------------------------
exec python3 /opt/omp-agent/server.py
