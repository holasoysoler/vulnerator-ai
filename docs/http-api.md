# Driving omp over the raw HTTP API (`:8642`)

> This is the **low-level** path. For most assistants (Claude Code, Kiro, Cursor, BugTraceAI) the
> recommended way to pilot an engagement is the MCP front door — see the **"Driving a pentest →
> From an MCP client"** section in the [README](../README.md), or [`usage.md`](usage.md). The MCP
> server is a thin wrapper over exactly the endpoints documented here, so this page is the
> reference for the underlying contract (and for CI scripts / plain `curl`).

`omp-agent` runs omp 19.4.0 as the OODA brain and republishes the run lifecycle over HTTP on
`:8642`. It lets an assistant or script **trigger and observe** a pentest without entering the
interactive TUI (`docker compose exec -it omp-agent omp`).

**Role of the external caller: trigger and observer, not brain.** The one that reasons and runs the
pentest is omp (using the OpenRouter model selected by the profile, `mistralai/mistral-large-4-0`
by default, chosen on purpose because Claude-class models reject the offensive framing of
authorized pentesting). The caller only sends the engagement prompt and reads the events; it must
**not** try to "think" the pentest or reinterpret the Kali tools.

**Authentication:** every `/v1/*` and `/api/*` call carries
`Authorization: Bearer <OMP_API_SERVER_KEY>` (the same key from the `.env`). `/health` is open.

## Two access modes

**Mode A — published port (default).** The compose publishes `:8642` to the host (configurable with
`OMP_API_HOST_PORT`, default `8642`). Call `http://localhost:8642` directly:

```sh
export KEY=$(grep '^OMP_API_SERVER_KEY=' .env | cut -d= -f2)

# alive?
curl -s http://localhost:8642/health          # -> {"status":"ok","platform":"omp","version":"...","time":"..."}
```

**Mode B — without opening a port (`exec`).** If you prefer not to publish `:8642` to the host, remove
the `ports:` block of the `omp-agent` service and talk to the API from inside the container:

```sh
docker compose exec omp-agent \
  python3 -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8642/health').read().decode())"
# If you launched the stack with '-p <project>', pass it here too:
#   docker compose -p pentest-ana exec omp-agent python3 -c "..."
```

All the `curl` calls below are the same in both modes; only the prefix changes.

## Main flow (runs API)

The `runs` pattern is designed precisely for this: launch a long job and subscribe to its progress
instead of handling the streaming by hand.

```sh
# 1) Launch the pentest. The body carries the engagement in natural language in the "input" field.
#    It responds 202 {"run_id":"run_abc123","status":"started","completed":false,...}.
#    With an Idempotency-Key that replays an existing run it responds 200 (same object).
curl -s -i http://localhost:8642/v1/runs \
  -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{
        "input": "Authorized pentest against 10.0.0.0/24 (scope: that /24 only). Enumerate, identify exposed services and test access paths. Report confirmed findings with evidence."
      }'

# 2) Observe progress: SSE stream of lifecycle events (run.started, tool/update events,
#    run.steer, run.completed/run.failed). Ends on run.completed.
curl -N http://localhost:8642/v1/runs/run_abc123/events \
  -H "Authorization: Bearer $KEY"

# 2b) Or query the point-in-time status (status: started | running | completed | cancelled | failed,
#     plus the completed/interrupted booleans).
curl -s http://localhost:8642/v1/runs/run_abc123 \
  -H "Authorization: Bearer $KEY"

# 3) (Optional) Inject guidance mid-run. It is QUEUED and delivered at the next turn boundary;
#    the bridge emits a run.steer event when it is handed to omp. If the run no longer accepts
#    guidance it responds 409 run_not_accepting_steer.
curl -s http://localhost:8642/v1/runs/run_abc123/steer \
  -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"input": "Focus on port 445 first."}'

# 4) (Optional) Interrupt the run (sets interrupted=true).
curl -s http://localhost:8642/v1/runs/run_abc123/stop \
  -H "Authorization: Bearer $KEY"
```

Fields of the `POST /v1/runs` body: `input` (string, required) and, optional, `session_id` and
`instructions` (both strings; no `conversation_history`/`previous_response_id` are stored). For safe
retries send the `Idempotency-Key` header.

## Sessions (what the console reads)

The console does not tail the runs API; it reads omp's own session history:

```sh
# Session metas (newest first), with optional ?limit=50&include_children=true
curl -s http://localhost:8642/api/sessions -H "Authorization: Bearer $KEY"

# Messages of one session (legacy session shape: role/content/tool calls), paged
curl -s "http://localhost:8642/api/sessions/<session-id>/messages?order=oldest&limit=100" \
  -H "Authorization: Bearer $KEY"
```

Both are read-only and Bearer-protected. They are the same endpoints `vulnerator-web` polls (see
[`web-gui.md`](web-gui.md)).

## There is no chat-completions endpoint

The bridge exposes only the run lifecycle and the session feed above. `POST
/v1/chat/completions` is **not** served; clients that speak the OpenAI format must use
`POST /v1/runs` with an `input` string instead.

## Pattern an assistant/script should follow

1. `GET /health` to confirm the stack is alive.
2. `POST /v1/runs` with the engagement in `input` (explicit target and **scope**, in natural
   language). Save the `run_id` from the response.
3. Follow the run to a terminal state: read the SSE from `GET /v1/runs/{run_id}/events`, or poll
   `GET /v1/runs/{run_id}` until `completed` is true.
4. Summarize the result (findings, final status). For the formal deliverable, omp itself
   generates the Markdown report via the `pentest-report` skill and leaves it as an artifact in the
   data channel (`:8901`).

The caller **does not decide** the tools nor reinterpret the Kali output: that is omp's job. Its
role is to trigger, observe and summarize.

## Security note

Publishing `:8642` to the host **lowers the network barrier** the stack had on purpose (the API is
also reachable over the internal docker network). From there on, the endpoint's only protection is
the `OMP_API_SERVER_KEY` Bearer: use it **only on a controlled machine/environment**, and if you
don't need external access use Mode B (`exec`, without opening a port). See the
**Security & scope** section of the [README](../README.md): there is no scope-guard or authorization
gate by default; responsibility for the scope rests entirely with the operator.
