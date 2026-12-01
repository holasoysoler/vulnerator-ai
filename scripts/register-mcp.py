#!/usr/bin/env python3
"""Register vulnerator-mcp (stdio) in the assistant's MCP config.

Reads VULNERATOR_API_SERVER_KEY from .env, preserves every other server entry,
backs the config up before replacing it, and never prints a secret.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SERVER_NAME = "vulnerator-mcp"


def read_env_value(path: Path, key: str) -> str:
    if not path.is_file():
        return ""
    for line in path.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.partition("=")
        if sep and name.strip() == key:
            return value.strip().strip('"').strip("'")
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config", default="/home/soler/.omp/agent/mcp.json", help="MCP config to update"
    )
    parser.add_argument(
        "--env", default=str(REPO_ROOT / ".env"), help=".env holding VULNERATOR_API_SERVER_KEY"
    )
    parser.add_argument("--image", default="vulnerator-ai-mcp:dev", help="stdio image to run")
    args = parser.parse_args()

    env_path = Path(args.env)
    api_key = read_env_value(env_path, "VULNERATOR_API_SERVER_KEY")
    if not api_key:
        print(f"error: VULNERATOR_API_SERVER_KEY is missing from {env_path}", file=sys.stderr)
        return 2

    config_path = Path(args.config)
    if config_path.is_file():
        config = json.loads(config_path.read_text(encoding="utf-8"))
    else:
        config = {}
        config_path.parent.mkdir(parents=True, exist_ok=True)
    servers = config.setdefault("mcpServers", {})

    servers[SERVER_NAME] = {
        "type": "stdio",
        "command": "docker",
        "args": [
            "run",
            "-i",
            "--rm",
            "--add-host",
            "host.docker.internal:host-gateway",
            "-e",
            "VULNERATOR_API_SERVER_KEY",
            "-e",
            "VULNERATOR_API_BASE_URL=http://host.docker.internal:8642",
            args.image,
        ],
        "env": {"VULNERATOR_API_SERVER_KEY": api_key},
    }

    if config_path.is_file():
        backup = config_path.with_name(f"{config_path.name}.bak.{int(time.time())}")
        shutil.copy2(config_path, backup)
        os.chmod(backup, 0o600)

    tmp = config_path.with_name(f"{config_path.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, config_path)

    print(f"registered {SERVER_NAME} in {config_path} ({len(servers)} servers)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
