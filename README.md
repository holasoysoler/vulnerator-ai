# vulnerator-ai

Advisory-only security knowledge stack: a findings store, an advisory corpus lookup, and
MCP tools that expose both to an assistant.

Nothing in this stack scans, probes or contacts a target. Findings are records the
assistant writes from evidence it already holds; guidance comes from the checked-in
`purple-team/` corpus. There is no LLM proxy: the assistant driving the tools is the only
model caller, and it brings its own provider key.

## What runs

| Service | Port | Role |
| --- | --- | --- |
| `postgres` | internal only | findings store (`findings` table) |
| `vulnerator-api` | `8642` | findings CRUD, advisory lookup, SARIF/Markdown export; bearer-guarded |
| `mcp` | `8770` (streamable HTTP at `/mcp`) | MCP tools over the API |

`docker/mcp` also runs as **stdio** (`docker run -i ...`), which is how a local assistant
registers it — no host port, no network surface of its own.

## Install

```sh
./install.sh            # generates .env (mode 600) and brings the stack up
./install.sh --no-up    # .env only
./install.sh --rotate   # new secrets
```

No prompts: there is no API key to enter. The installer generates
`VULNERATOR_API_SERVER_KEY`, `VULNERATOR_MCP_INBOUND_TOKEN` and `POSTGRES_PASSWORD`, and
waits until all three services report healthy.

Then register the MCP server with the assistant:

```sh
python3 scripts/register-mcp.py   # updates /home/soler/.omp/agent/mcp.json, backs it up
```

The assistant needs a restart (or `/mcp reconnect`) before the new tools appear.

## API

Every `/v1/*` route requires `Authorization: Bearer $VULNERATOR_API_SERVER_KEY`;
`/health` is open.

| Route | Behavior |
| --- | --- |
| `GET /health` | liveness |
| `POST /v1/findings` | record a finding |
| `GET /v1/findings` | list with `severity`, `status`, `technique_id`, `limit`, `offset` |
| `GET/PATCH/DELETE /v1/findings/{id}` | read, partial update, delete |
| `POST /v1/advisory/lookup` | `query` or `technique_id` (exactly one), `limit` |
| `GET /v1/reports/sarif` | SARIF 2.1.0 |
| `GET /v1/reports/markdown` | Markdown grouped by severity |

## MCP tools

`finding_record`, `finding_list`, `finding_get`, `finding_update`, `advisory_lookup`,
`report_export`.

## Configuration

`.env` holds only the four values the installer manages:

```
VULNERATOR_API_SERVER_KEY=...
VULNERATOR_MCP_INBOUND_TOKEN=...
POSTGRES_PASSWORD=...
VULNERATOR_PUBLISH_ADDR=0.0.0.0
```

Overrides: `MCP_PUBLISH_ADDR` (default `127.0.0.1`) and `MCP_HTTP_PORT` (default `8770`).
The API is published on `0.0.0.0` because the stdio MCP container reaches the host through
`host.docker.internal`, which never reaches a `127.0.0.1`-bound listener; bearer auth
guards it.

## Corpus

`purple-team/*.md` is baked into the API image and searched deterministically (substring
scoring, no embeddings, no network). A technique id that is absent from the corpus returns
no results rather than invented guidance.
