"""Materialize the omp profile (config.yml, models.yml, mcp.json) from the environment.

Facts this encodes, verified against omp 19.4.0 (`docs/models.md`, `docs/providers.md`,
`docs/settings.md` in the matching source tree):

- Model selection lives in `config.yml modelRoles`; `OPENROUTER_MODEL` does not exist in omp.
- Fallback is `retry.fallbackChains`; an empty list means "never fall back".
- Model selectors are `provider/<id>` and are resolved exactly when the first segment is a known
  provider, so the OpenRouter form is `openrouter/<vendor>/<model>`.
- Local engines speak OpenAI-compatible APIs; a custom provider needs
  `baseUrl` + `api` + (`auth: none` or an api key) in `models.yml`.

Policy: only Chinese models (cloud) or a local LLM. The cloud config pins every chat role to an
explicit Chinese selector, closes the judge/search fallback chains, disables the non-Chinese
direct providers and keeps `models.noJudge`/`noSpotlight` on. The local config routes every role to
one local provider and empties the fallback chains, so an unavailable local server never spends on
a cloud model.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

# Chinese defaults (OpenRouter). DeepSeek is the primary; GLM covers the cheap/small roles.
DEFAULT_MODEL = "openrouter/deepseek/deepseek-v4.1-flash"
DEFAULT_SLOW = "openrouter/deepseek/deepseek-v4-pro"
DEFAULT_SMALL = "openrouter/z-ai/glm-5.3-flash"
DEFAULT_FALLBACK = "openrouter/z-ai/glm-5.3"

NON_CHINESE_PROVIDERS = (
    "anthropic",
    "openai",
    "openai-codex",
    "google",
    "google-vertex",
    "xai",
    "mistral",
    "groq",
    "cerebras",
    "github-copilot",
)

CHAT_ROLES = (
    "default",
    "slow",
    "plan",
    "task",
    "advisor",
    "smol",
    "tiny",
    "memory",
    "commit",
    "vision",
    "judge",
)


def _env(env: dict[str, str], key: str, default: str) -> str:
    value = (env.get(key) or "").strip()
    return value or default


def selectors(env: dict[str, str]) -> dict[str, str]:
    """Resolve the configured selectors (cloud mode)."""
    return {
        "model": _env(env, "OMP_MODEL", DEFAULT_MODEL),
        "slow": _env(env, "OMP_MODEL_SLOW", DEFAULT_SLOW),
        "small": _env(env, "OMP_MODEL_SMALL", DEFAULT_SMALL),
        "fallback": _env(env, "OMP_MODEL_FALLBACK", DEFAULT_FALLBACK),
    }


def local_endpoint(env: dict[str, str]) -> tuple[str, str]:
    """Return (base_url, model) for local mode; empty base_url means cloud mode."""
    return (
        (env.get("OMP_LOCAL_BASE_URL") or "").strip(),
        (env.get("OMP_LOCAL_MODEL") or "").strip(),
    )


def _yaml_str(value: str) -> str:
    return '"%s"' % value.replace("\\", "\\\\").replace('"', '\\"')


def _roles(role_values: dict[str, str]) -> list[str]:
    lines = ["modelRoles:"]
    for role in CHAT_ROLES:
        if role in role_values:
            lines.append("  %s: %s" % (role, _yaml_str(role_values[role])))
    return lines


def render_cloud_config(env: dict[str, str]) -> str:
    selected = selectors(env)
    roles = {
        "default": selected["model"],
        "slow": selected["slow"],
        "plan": selected["slow"],
        "task": selected["model"],
        "advisor": selected["slow"],
        "smol": selected["small"],
        "tiny": selected["small"],
        "memory": selected["small"],
        "commit": selected["small"],
        "vision": selected["model"],
        "judge": selected["small"],
    }
    enabled = sorted({selected["model"], selected["slow"], selected["small"], selected["fallback"]})

    lines = _roles(roles)
    lines += [
        "",
        "# Fallback is error-driven only; judge/search never leave the allowed models.",
        "retry:",
        "  enabled: true",
        "  modelFallback: true",
        "  fallbackOn: any",
        "  rateLimitWalksChain: true",
        "  fallbackRevertPolicy: cooldown-expiry",
        "  fallbackChains:",
        "    default:",
        "      - %s" % _yaml_str(selected["fallback"]),
        "    slow:",
        "      - %s" % _yaml_str(selected["fallback"]),
        "    plan:",
        "      - %s" % _yaml_str(selected["fallback"]),
        "    judge: []",
        "    web: []",
        "",
        "# Restrict chat selection to the configured Chinese models.",
        "enabledModels:",
        *["  - %s" % _yaml_str(model) for model in enabled],
        "",
        "# Belt and braces: drop the non-Chinese direct providers entirely.",
        "disabledProviders:",
        *["  - %s" % provider for provider in NON_CHINESE_PROVIDERS],
        "",
        "models:",
        "  noJudge: true",
        "  noSpotlight: true",
        "",
        "tools:",
        "  approvalMode: yolo",
        "",
    ]
    return "\n".join(lines)


def render_local_config(env: dict[str, str], provider: str, model: str) -> str:
    selector = "%s/%s" % (provider, model)
    roles = {role: selector for role in CHAT_ROLES}
    lines = _roles(roles)
    lines += [
        "",
        "# Local only: never fall back to a cloud model.",
        "retry:",
        "  enabled: true",
        "  modelFallback: false",
        "  fallbackChains:",
        "    default: []",
        "    slow: []",
        "    plan: []",
        "    judge: []",
        "    web: []",
        "",
        "models:",
        "  noJudge: true",
        "  noSpotlight: true",
        "",
        "providers:",
        "  maxInFlightRequests:",
        "    %s: 1" % provider,
        "  streamIdleTimeoutSeconds: 300",
        "",
        "tools:",
        "  approvalMode: yolo",
        "",
    ]
    return "\n".join(lines)


def render_local_models(provider: str, base_url: str) -> str:
    """An OpenAI-compatible provider with discovery (llama.cpp / vLLM / LM Studio / Ollama)."""
    return "\n".join(
        [
            "providers:",
            "  %s:" % provider,
            "    baseUrl: %s" % _yaml_str(base_url.rstrip("/")),
            "    auth: none",
            "    api: openai-completions",
            "    discovery:",
            "      type: openai-models-list",
            "",
        ]
    )


def render_mcp_json(env: dict[str, str]) -> str:
    servers = {
        "kali": {"type": "http", "url": _env(env, "OMP_MCP_KALI_URL", "http://kali:8900")},
        "playwright": {
            "type": "http",
            "url": _env(env, "OMP_MCP_PLAYWRIGHT_URL", "http://playwright-mcp:8931/mcp"),
        },
    }
    return json.dumps({"mcpServers": servers}, indent=2) + "\n"


def write_profile(home: Path, env: dict[str, str]) -> dict[str, Any]:
    """Write the profile files; returns a summary safe to log (no secrets)."""
    home.mkdir(parents=True, exist_ok=True)
    base_url, model = local_endpoint(env)
    local = bool(base_url and model)
    summary: dict[str, Any] = {"local": local}

    if local:
        provider = (env.get("OMP_LOCAL_PROVIDER") or "llamacpp").strip()
        config = render_local_config(env, provider, model)
        models = render_local_models(provider, base_url)
        summary.update(provider=provider, model="%s/%s" % (provider, model))
    else:
        config = render_cloud_config(env)
        models = None
        summary.update(provider="openrouter", **selectors(env))

    (home / "config.yml").write_text(config, encoding="utf-8")
    os.chmod(home / "config.yml", 0o600)
    if models is None:
        (home / "models.yml").unlink(missing_ok=True)
    else:
        (home / "models.yml").write_text(models, encoding="utf-8")
        os.chmod(home / "models.yml", 0o600)
    (home / "mcp.json").write_text(render_mcp_json(env), encoding="utf-8")
    os.chmod(home / "mcp.json", 0o600)
    return summary


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    home = Path(args[0] if args else os.environ.get("OMP_HOME", "/root/.omp/agent"))
    summary = write_profile(home, dict(os.environ))
    # stdout is for operators/bootstrap logs, never protocol (the bridge owns stdio).
    print("profile: %s" % json.dumps(summary, sort_keys=True))
    if not summary["local"]:
        missing = [
            key
            for key in ("OMP_MODEL", "OMP_MODEL_SLOW", "OMP_MODEL_SMALL", "OMP_MODEL_FALLBACK")
            if (os.environ.get(key) or "").strip() and "openrouter/" not in os.environ[key]
        ]
        for key in missing:
            print("profile: warning: %s is not an openrouter/<vendor>/<model> selector" % key,
                  file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
