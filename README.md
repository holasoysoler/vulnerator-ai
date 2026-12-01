<p align="center">
  <img src="media/vulnerator-ai-wallpaper-desktop.jpeg" alt="VULNERATOR AI — cyberpunk key art: a hacker astronaut floating in orbit around a 'DATA HAVEN' station amid drifting servers and circuit boards, with the death-metal 'Vulnerator AI' logo and the taglines 'Unholy Pentest', 'offerings to the Kali' and 'summoned from the depths of the OODA abyss · mmxxvi'." width="880">
</p>

<p align="center">
  <a href="https://github.com/irraz/vulnerator-ai/releases/latest">
    <img src="https://img.shields.io/github/v/release/irraz/vulnerator-ai?style=for-the-badge&label=version&color=b03a3a&labelColor=0a0a0a" alt="Latest release">
  </a>
  &nbsp;
  <a href="https://irraz.github.io/vulnerator-ai/">
    <img src="https://img.shields.io/badge/website-irraz.github.io%2Fvulnerator--ai-b03a3a?style=for-the-badge&labelColor=0a0a0a" alt="Website">
  </a>
  &nbsp;
  <a href="https://deepwiki.com/irraz/vulnerator-ai">
    <img src="https://deepwiki.com/badge.svg" alt="Ask DeepWiki">
  </a>
  &nbsp;
  <a href="https://discord.gg/AqDmcXp3c">
    <img src="https://img.shields.io/badge/discord-join-b03a3a?style=for-the-badge&logo=discord&logoColor=white&labelColor=0a0a0a" alt="Discord">
  </a>
</p>

<p align="center">
  <a href="https://github.com/irraz/vulnerator-ai/actions/workflows/security.yml">
    <img src="https://github.com/irraz/vulnerator-ai/workflows/Security%20Pipeline/badge.svg" alt="Security Pipeline">
  </a>
  &nbsp;
  <a href="https://github.com/irraz/vulnerator-ai/actions/workflows/pr-checks.yml">
    <img src="https://github.com/irraz/vulnerator-ai/workflows/PR%20Quality%20Checks/badge.svg" alt="PR Checks">
  </a>
  &nbsp;
  <a href="https://github.com/irraz/vulnerator-ai/security/code-scanning">
    <img src="https://img.shields.io/badge/CodeQL-enabled-success?style=flat-square&logo=github" alt="CodeQL">
  </a>
  &nbsp;
  <a href=".github/SECURITY-PIPELINE.md">
    <img src="https://img.shields.io/badge/security-pipeline-blue?style=flat-square&logo=security" alt="Security">
  </a>
</p>

<p align="center">
  <sub><b>Built with</b></sub>
</p>

<p align="center">
  <a href="https://www.docker.com/">
    <img src="https://img.shields.io/badge/Docker-containers-2496ED?style=for-the-badge&logo=docker&logoColor=white" alt="Docker containers">
  </a>
  &nbsp;
  <a href="docs/design.md">
    <img src="https://img.shields.io/badge/omp-19.4.0-7A5CFF?style=for-the-badge" alt="omp 19.4.0">
  </a>
  &nbsp;
  <a href="https://www.kali.org/">
    <img src="https://img.shields.io/badge/Kali%20Linux-pentest%20runtime-557C94?style=for-the-badge&logo=kalilinux&logoColor=white" alt="Kali Linux">
  </a>
</p>

<p align="center">
  <sub>
    Containerized with <a href="https://www.docker.com/">Docker</a> &middot;
    driven by <a href="docs/design.md">omp</a> &middot;
    tooling on <a href="https://www.kali.org/">Kali Linux</a>
  </sub>
</p>

---

<p align="center">
  <a href="https://youtu.be/XpCRds5raVs">
    <img src="https://img.youtube.com/vi/XpCRds5raVs/maxresdefault.jpg" alt="Vulnerator-AI Demo Video" width="720">
  </a>
</p>

<p align="center">
  <sub>▶️ <a href="https://youtu.be/XpCRds5raVs"><b>Watch the demo</b></a> — OODA loop pentest in action</sub>
</p>

---

OODA pentest driven by **omp** talking **directly** to a **Kali** container via MCP.

## What it is

`vulnerator-ai` runs an OODA (Observe-Orient-Decide-Act) pentest loop where
the driving brain is **omp 19.4.0** (`omp-agent`, image `vulnerator-ai-omp:dev`) and the
tools run on a Kali governed by an MCP server. omp decides what
to run and launches it **directly** against the target through the Kali MCP.

It is a deliberately minimal design: **no core, no REST API, no UI, no gates** — the agent talks
straight to its MCP servers. The stack adds the Caido web-security toolkit, the MCP front door, an
observer console and two live-screen containers (a visible browser and a Caido director), with the
agent driving end to end. To bring everything up from scratch, follow
**[`docs/RUNBOOK.md`](docs/RUNBOOK.md)**.

## Architecture

![Vulnerator AI system architecture: an MCP client (Claude Code / Kiro / BugTraceAI) drives a pentest THROUGH the vulnerator-mcp front door (MCP, :8700 internal), which forwards to omp-agent's :8642 runs API over HTTP Bearer; an external assistant can also trigger/observe the agent directly over :8642. omp-agent is the OODA brain, reasoning with DeepSeek V4.1 Flash on OpenRouter (Chinese models only) and driving the kali-mcp (:8900) and playwright-mcp (:8931) servers over MCP; kali runs the pentest tools against the authorized target and also drives the Caido web-security toolkit (caido:8080, internal network only) for proxy, Replay, HTTPQL history, Automate fuzzing and interception. ATT&CK is the Orient language of the loop.](docs/architecture.svg)

- **kali** — deterministic runtime for pentest and collection tools (nmap, whatweb, nuclei, ffuf,
  sqlmap, Prowler, ...) over a `kali-mcp` server (`:8900`).
- **omp-agent** — **omp 19.4.0** as the OODA loop driver and client of both MCPs. The image runs
  `omp acp` and a bridge that republishes the run lifecycle on `:8642` (`/health`,
  `POST /v1/runs`, `GET /v1/runs/{id}`, SSE `/events`, `/steer`, `/stop`, plus the console's
  `/api/sessions` feed). Built locally; the binary is staged by `build-local-images.sh`.
- **playwright-mcp** — real browser (headless Chromium) over MCP (`:8931`), the web surface used by
  the `web-pentest` skill.
- **caido** — the [Caido](https://caido.io) web-security toolkit (proxy + Replay + HTTPQL history +
  Automate fuzzing + interception), reached by `kali-mcp` over its GraphQL API on the internal
  network (`http://caido:8080`, **not** published to the host). It powers the `caido_*` tools and
  optional proxy capture of `kali_run` traffic; fully zero-touch (headless guest login, persistent
  volume, pinned image). See **[`docs/caido.md`](docs/caido.md)**.
- **vulnerator-mcp** — thin MCP **front door** over the `:8642` runs API so MCP clients
  (Claude Code / Kiro, BugTraceAI, ...) can trigger/observe/steer/stop a run. **Up by default**;
  it exposes **only** the runs lifecycle, never raw `kali_run` or a chat endpoint.
- **vulnerator-web** — Vulnerator's own **web GUI** at **http://localhost:9100** (opt-in `web`
  profile): live OODA terminal, Copilot (running tools, browser actions, Caido traffic),
  Langfuse-style traces of every tool call, and PoCs with the OODA path that led to them and a
  recorded terminal replay (`.cast` / `.md`). Observer only.
  Terminal client: `python3 docker/web/vulnerator_watch.py`. See **[`docs/web-gui.md`](docs/web-gui.md)**.
- **browser-view** — a *visible* Chromium (Xvfb + x11vnc + noVNC) that `playwright-mcp` drives over
  CDP, so the agent's browsing is shown live in the console's **Screens** tab (`:6080`).
- **caido-director** — a visible Chromium on the pre-authenticated Caido UI, driven by a controller
  that re-enacts the agent's `caido_*` actions (opens the Replay session, types the HTTPQL filter,
  opens the packet…), shown live in **Screens** (`:6090`).

There is no separate agent dashboard or webapp: the old `:9119` and `:9120` URLs belonged to the
removed runtime and no longer exist. The console is the only UI, and it only observes. See
**[`docs/design.md`](docs/design.md)** for the full architecture and the curated Kali toolset.

## Quick Start

The installer is the fast path: the **only** thing you provide is your OpenRouter API key. It
checks prerequisites (`docker`, `docker compose` v2, `openssl`), auto-generates the two secret
tokens, writes the `.env` from the template, and brings the core stack up.

```sh
./install.sh
```

> **macOS / Apple Silicon (and any Docker without buildx/containerd).** `install.sh` runs
> `docker compose up -d --build`, which tries a **multi-arch** build (the compose declares
> `platforms: [linux/arm64, linux/amd64]` for publishing). A default Docker Desktop build fails
> with *"Multi-platform build is not supported for the docker driver"*. Build the images for your
> own architecture first, then bring the stack up without rebuilding:
>
> ```sh
> ./install.sh --no-up                        # writes .env only
> ./build-local-images.sh                     # stages omp + builds the 6 images for your local arch
> docker compose up -d --no-build             # add --profile web for the console
> ```
>
> The script needs `omp` on the host PATH (it stages the binary into the image). Alternatively,
> enable the **containerd image store** in Docker Desktop (Settings → General), which supports
> multi-arch builds. See [`docs/RUNBOOK.md`](docs/RUNBOOK.md) §4.

Then open the interactive agent or the console:

```sh
docker compose exec -it omp-agent omp                 # interactive TUI
docker compose --profile web up -d                    # console at http://localhost:9100
```

Useful installer flags: `--with-juice-shop` (also start the OWASP Juice Shop practice lab), `--no-up`
(just write the `.env`), `--force` (overwrite an existing `.env`).

### Let an AI assistant set it up for you

Don't want to read any of this? Paste the block below to an LLM coding assistant (Claude Code,
Kiro, Cursor, …) that has shell access in this repo. It tells the assistant everything it needs to
install the stack and wire up the MCP server — you provide only your OpenRouter key when asked.

```text
You are setting up the "vulnerator-ai" repo for me. Do the following, in order:

1. From the repo root, run the installer:  ./install.sh
   It is interactive and will ask for ONE value, OPENROUTER_API_KEY — ask me for it
   and pass it through (or run it non-interactively as
   `OPENROUTER_API_KEY=<the key> ./install.sh`). The installer auto-generates the two
   secret tokens (OMP_API_SERVER_KEY, VULNERATOR_MCP_INBOUND_TOKEN), writes the .env,
   and brings the core stack up (no Juice Shop lab, no web console). Do NOT invent or ask
   me for the two tokens — the installer makes them.

2. For the web console and live screens, bring up the `web` profile:
       docker compose --profile web up -d
   Wait until the stack is healthy, then verify with:  docker compose ps

3. Register the local MCP server (stdio mode — zero network surface, no inbound token).
   First build the image once:
       docker build -f docker/mcp/Dockerfile -t vulnerator-ai-mcp:dev .
   Then add this entry to my assistant's MCP config (mcpServers), filling OMP_API_SERVER_KEY
   with the value the installer wrote into the repo's .env (read it from there, do not print it):
       {
         "mcpServers": {
           "vulnerator-mcp": {
             "command": "docker",
             "args": [
               "run", "-i", "--rm",
               "--add-host", "host.docker.internal:host-gateway",
               "-e", "OMP_API_SERVER_KEY",
               "-e", "OMP_API_BASE_URL=http://host.docker.internal:8642",
               "vulnerator-ai-mcp:dev"
             ],
             "env": { "OMP_API_SERVER_KEY": "<value from .env>" }
           }
         }
       }

4. Confirm the MCP tools are available (health(), start_pentest, get_run_status,
   stream_run_events, steer_run, stop_run). Then tell me it's ready and remind me this engine
   has NO scope-guard/consent/audit by default: it must be used only against authorized targets.
```

<details>
<summary>Manual setup (without the installer)</summary>

```sh
cp .env.example .env
# edit .env: set OPENROUTER_API_KEY, and generate the two tokens with `openssl rand -hex 32`:
#   OMP_API_SERVER_KEY, VULNERATOR_MCP_INBOUND_TOKEN
docker compose up -d --build                  # core stack
docker compose --profile web up -d           # + console and live screens
```

Every variable is documented in **[`docs/configuration.md`](docs/configuration.md)**.
</details>

## Documentation

The README is intentionally short. The detail lives under [`docs/`](docs/):

| Topic | Doc |
| --- | --- |
| Project website | [irraz.github.io/vulnerator-ai](https://irraz.github.io/vulnerator-ai/) |
| Every `.env` variable, AWS creds, model selection | [`docs/configuration.md`](docs/configuration.md) |
| Driving a pentest (TUI, MCP client, raw HTTP), the Juice Shop lab, clean restarts | [`docs/usage.md`](docs/usage.md) |
| The no-guardrails model, opt-in scope-guard, MCP inbound token | [`docs/security.md`](docs/security.md) |
| Model selection and the removal of the old automatic fallback | [`docs/llm-fallback.md`](docs/llm-fallback.md) |
| Raw HTTP API reference (`:8642`) | [`docs/http-api.md`](docs/http-api.md) |
| Architecture, OODA design, findings-store schema | [`docs/design.md`](docs/design.md) |
| **Verifiable architecture map** (components, 21+6 MCP tools, compose, tests — every claim with `file:line`) | [`ARCHITECTURE_MAP.md`](ARCHITECTURE_MAP.md) |
| Sample redacted deliverable | [`docs/example-report.md`](docs/example-report.md) |
| Index of local security labs (PHP2Shell, Looney Tunables, Pinguinazo SSTI) | [`labs/README.md`](labs/README.md) |

Worktree smoke test (YAML contracts, tools by AST, map annexes and SDK-free imports):

```sh
env -u PYTHONPATH python3 scripts/smoke.py --check
```

The 6 test suites, separately: `env -u PYTHONPATH python3 scripts/smoke.py --tests` (or
`bash scripts/run_tests.sh`; both fail if a suite directory is missing, mirroring the
CI gate's `--strict-suites`).

## Models

omp reasons with **Chinese models only** by default (DeepSeek V4.1 Flash primary, DeepSeek V4
Pro for slow/plan, GLM-5.3 Flash for small/utility roles, GLM-5.3 as the explicit fallback). The
entrypoint generates the profile through `docker/omp-agent/profile.py`: every role is an explicit
selector, non-Chinese direct providers are disabled, and the judge/search fallback chains are
closed. A **local LLM** (llama.cpp, vLLM, LM Studio or Ollama, OpenAI-compatible) can replace the
cloud entirely with `OMP_LOCAL_BASE_URL` + `OMP_LOCAL_MODEL`; cloud fallback is then disabled.
See [`docs/llm-fallback.md`](docs/llm-fallback.md).

## ⚠️ Security & authorized use

> **By default this product has no guardrails: no scope-guard, no consent, no audit, no
> authorization gate.** omp runs directly whatever it decides against the target. This is
> **intentional.** Use it **only against explicitly authorized targets** and in a **controlled
> environment**. All responsibility for the scope and for lawful use rests with the operator.

There are two opt-in controls (a deterministic scope-guard for `kali_run`/`kali_exec`/`caido_request`/`caido_automate`, and the MCP
inbound token). Neither is consent or a firewall. See **[`docs/security.md`](docs/security.md)** for
what each does and does **not** cover.

## Media & brand assets

Official artwork lives in [`media/`](media/) (see [`media/README.md`](media/README.md) for the
full catalog). Death-metal / cyberpunk identity — use it for wallpapers, stickers and shirts.
There's also a theme song ([`media/vulnerator-ai-song.mp3`](media/vulnerator-ai-song.mp3), lyrics
in [`docs/lyrics.md`](docs/lyrics.md)) — a nod to the project's death-metal band aesthetic.

<p align="center">
  <a href="media/vulnerator-ai-logo-transparent.png">
    <img src="media/vulnerator-ai-logo-transparent.png" alt="Transparent logo (stickers / shirts)" height="150">
  </a>
  &nbsp;&nbsp;
  <a href="media/vulnerator-ai-wallpaper-desktop.jpeg">
    <img src="media/vulnerator-ai-wallpaper-desktop.jpeg" alt="Desktop wallpaper" height="150">
  </a>
  &nbsp;&nbsp;
  <a href="media/vulnerator-ai-wallpaper-mobile.jpeg">
    <img src="media/vulnerator-ai-wallpaper-mobile.jpeg" alt="Smartphone wallpaper" height="150">
  </a>
</p>

<p align="center">
  <sub>transparent logo (stickers / shirts) &middot; desktop wallpaper &middot; smartphone wallpaper</sub>
</p>

## 🤝 Sponsors

We are grateful for the support of companies that believe in advancing cybersecurity
knowledge and making security insights accessible to the community.

<p align="center">
  <a href="https://aktios.com/">
    <img src="https://sjimnar.github.io/assets/images/aktios.avif" alt="Aktios" height="80">
  </a>
</p>

**Special thanks to [Aktios](https://aktios.com/):** `vulnerator-ai` was born inside the
Aktios cybersecurity team, and we extend our sincere gratitude for their continued support.
Their commitment to cybersecurity made this project possible.
