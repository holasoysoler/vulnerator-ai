# Configuration (`.env`)

All keys and credentials live in a `.env` file at the repo root. It is **not** versioned (it is in
`.gitignore`) and is the only place where you put secrets. The template `.env.example` documents
every variable.

The easiest way to produce a working `.env` is the installer — it asks for your OpenRouter key and
auto-generates the two secret tokens:

```sh
./install.sh
```

To do it by hand, copy the template and fill in the values:

```sh
cp .env.example .env
```

## Required variables

| Variable | Required | Where to put it / how to get it |
| --- | --- | --- |
| `OPENROUTER_API_KEY` | **Yes** | Your OpenRouter API key (the provider of the LLM that reasons the OODA). Create it at <https://openrouter.ai/keys> and paste it into the `.env`. (The entrypoint also accepts an existing omp credential store at `/root/.omp/agent/agent.db` inside the `omp-data` volume, but a fresh stack needs the key.) |
| `OMP_API_SERVER_KEY` | **Yes** | Bearer for the omp-agent API server on `:8642` (min. 8 chars). Generate one with `openssl rand -hex 32` and paste it into the `.env`. It is also the Bearer to pilot the agent over HTTP. |
| `VULNERATOR_MCP_INBOUND_TOKEN` | **Yes** | Inbound Bearer for the `vulnerator-mcp` front door, which is **up by default** in streamable-HTTP mode. Generate a different one with `openssl rand -hex 32` and paste it into the `.env`. The default stack is **fail-closed** on this: `docker compose up` aborts without it. It is a **separate** secret from `OMP_API_SERVER_KEY` and gates a different edge. (The local **stdio** mode for Claude Code / Kiro does not need it.) |

> The installer (`./install.sh`) fills `OPENROUTER_API_KEY` from your input and auto-generates both
> `OMP_API_SERVER_KEY` and `VULNERATOR_MCP_INBOUND_TOKEN` as separate 32-byte hex secrets.

## Optional — AWS (cloud collection)

Only needed if you are going to use the cloud collection tools (Prowler / ScoutSuite /
Cloudsplaining). If you are not auditing AWS, leave these empty. Use **read-only** credentials for
the account you are AUTHORIZED to audit.

| Variable | Required | Where to put it / how to get it |
| --- | --- | --- |
| `AWS_ACCESS_KEY_ID` | No | **Read-only** credential for the account you are AUTHORIZED to audit. |
| `AWS_SECRET_ACCESS_KEY` | No | Secret for that same credential. |
| `AWS_SESSION_TOKEN` | No | Only for temporary credentials (STS). |
| `AWS_REGION` | No | Default region (e.g. `us-east-1`). |

## Optional — model, ports, scoping

| Variable | Required | Where to put it / how to get it |
| --- | --- | --- |
| `OMP_MODEL` / `OMP_MODEL_SLOW` / `OMP_MODEL_SMALL` / `OMP_MODEL_FALLBACK` | No | Cloud model selectors (`provider/model`). Empty = DeepSeek/GLM defaults on OpenRouter. A direct Chinese provider also works when omp is already authenticated to it (e.g. `deepseek/deepseek-v4-flash` after `omp auth`); non-Chinese direct providers are disabled by the generated profile. |
| `OMP_LOCAL_BASE_URL` + `OMP_LOCAL_MODEL` | No | Set **both** to run entirely on a local OpenAI-compatible LLM (llama.cpp, vLLM, LM Studio, Ollama). Cloud fallback is disabled in this mode. |
| `OMP_LOCAL_PROVIDER` | No | Provider id used in the generated selector (default `llamacpp`). |
| `OMP_API_HOST_PORT` | No | HOST port where the agent's `:8642` API is published. Empty = `8642`. The container's internal port stays 8642. |
| `VULNERATOR_MCP_HOST_PORT` | No | HOST port to publish the `vulnerator-mcp` streamable-HTTP server. By default it publishes **no** host port (internal docker network only). Set this **and** uncomment the service's `ports:` block in `docker-compose.yml` to publish on a controlled machine. |
| `KALI_MCP_HOST_PORT` | No | HOST port where `kali-mcp` is published for host-side inspection. Empty = `8900`. |
| `KALI_ARTIFACTS_TOKEN` | No | Shared token for the Kali artifacts data channel. |
| `PROWLER_STATUS` / `PROWLER_REGIONS` / `PROWLER_SERVICES` / `PROWLER_TIMEOUT` | No | Scope the Prowler cloud scan. Empty = compose defaults. |

The rest of the `.env.example` variables come with sane defaults; leave them empty unless you need
to change them.

## Model selection

omp reads `OPENROUTER_API_KEY` directly as its provider credential in cloud mode. The image
entrypoint runs `docker/omp-agent/profile.py`, which writes `config.yml`/`models.yml`/`mcp.json`:

- **Cloud (default):** every role is pinned to an explicit Chinese selector
  (`modelRoles.default`, `slow`, `plan`, `task`, `advisor`, `smol`, `tiny`, `memory`, `commit`,
  `vision`, `judge`), `disabledProviders` removes the non-Chinese direct providers, and
  `retry.fallbackChains` is an explicit Chinese-only chain (empty for `judge`/`search`).
- **Local (`OMP_LOCAL_BASE_URL` + `OMP_LOCAL_MODEL`):** every role uses one `models.yml` provider
  entry (OpenAI-compatible, model discovery), and every fallback chain is empty — an unreachable
  server can never spend on a cloud model.

Change the models in `.env` and recreate `omp-agent`; the profile is generated at container start.
See [`llm-fallback.md`](llm-fallback.md).

## Caido and the console

The `caido` service needs no configuration by default (headless guest login on the internal
network). Relevant optional variables are documented in [`caido.md`](caido.md) (`CAIDO_IMAGE`,
`CAIDO_PAT`, `CAIDO_PROXY_CAPTURE`, …) and in [`web-gui.md`](web-gui.md) (`VULNERATOR_WEB_*`).
