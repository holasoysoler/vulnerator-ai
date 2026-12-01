# Kanban integration — historical note

**Status:** ❌ Not available in the omp stack

## Summary

Earlier revisions of vulnerator-ai integrated a **Kanban board** toolset from the agent runtime the
project used before the migration to omp. That runtime, its profile files and its Kanban toolset
(`kanban_create`, `kanban_work`, `kanban_complete`, `kanban_list`, …) are no longer part of the
stack, and omp does not expose a Kanban toolset. There are no `/kanban` commands, no Kanban
database and no board dashboard to open.

The previous documentation of that integration was removed rather than rewritten, because the
capability it described no longer exists.

## What to use instead

Engagement tracking in the omp stack has three layers:

| Layer | Role |
|---|---|
| `todo` tool | The agent's short-term plan for the current engagement (OODA steps in flight). |
| Findings store | Durable evidence: `record_finding` / `read_findings` over the Kali artifacts plane (`/artifacts`). |
| Console | `vulnerator-web` shows the live loop, a tool-call waterfall and a replayable PoC for every accepted finding. |

The OODA discipline is unchanged: Observe → Orient → Decide → Act, one serialized action at a time,
with the mandatory `OODA — <PHASE> (step N)` status line so the console can follow the loop.

## Long engagements

For long engagements, prefer chaining runs in the same omp session (`session_id` on
`POST /v1/runs`) so the agent keeps its conversation state, and record each confirmed finding in the
findings store so the evidence does not depend on the conversation. See
[`http-api.md`](http-api.md) and [`design.md`](design.md).

There is no crash-recovery board and no multi-profile dispatcher: those were part of the removed
runtime and are not emulated here.
