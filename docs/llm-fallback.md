# 🔄 Model selection and fallback

## Overview

The stack has **one model caller: omp**. The `omp-agent` image's entrypoint writes the model roles
from `OPENROUTER_MODEL` (or the built-in default) and omp reads `OPENROUTER_API_KEY` as its
OpenRouter credential. There is no separate LLM proxy in the stack and no local-inference mode.

## Default model

**Primary**: Mistral Large 4 (`mistralai/mistral-large-4-0`)

The same model is assigned to every omp role (`default`, `task`, `smol`, `slow`, `plan`, `judge`,
`memory`) by `docker/omp-agent/entrypoint.sh`. It was chosen on purpose because Claude-class models
refuse the authorized-offensive pentest framing.

## Automatic fallback

The migration from the removed runtime to omp **did not carry a cross-provider automatic
fallback**: the entrypoint configures a single model per role. If the provider returns an error
(rate limit, 5xx, auth failure), the run fails (`status: failed`, with the error in the run object)
rather than silently switching models.

The previous automatic fallback — Mistral Large 4 ↔ GLM-5.3 Flash, per turn — was a capability of
the removed runtime. It is not available here; do not rely on it.

## Manual override

To use GLM-5.3 Flash (or any other OpenRouter model) as the model:

### Before starting the stack

Set in `.env`:

```sh
OPENROUTER_MODEL=z-ai/glm-5.3-flash
```

Then recreate the service so the entrypoint rewrites the model roles:

```sh
docker compose up -d omp-agent
```

### Why a restart is required

The model roles live in the profile the entrypoint writes into the `omp-data` volume at container
start. Changing `OPENROUTER_MODEL` without recreating `omp-agent` leaves the old profile in place.

## Model comparison

Mistral Large 4 and GLM-5.3 Flash have the **same Cyber Index score (50%)** but different
trade-offs:

| Aspect | Mistral Large 4 | GLM-5.3 Flash |
|--------|-----------------|---------------|
| **Cyber Index** | 50% | 50% |
| **Cost** | $1.36/M in, $4.18/M out | $0.07/M in, $0.21/M out (20x cheaper) |
| **CyberGym** | ~74% | 84.5% (top score) |
| **NexBench** (real pentest) | — | 29/100 (autonomous long engagement) |
| **Multimodal** | No | Yes (screenshots, PDFs) |
| **Context** | 1M tokens | 1M tokens |
| **Safeguards** | Robust | Bypassable (advantage in authorized pentests) |
