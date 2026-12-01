# 🔄 Model selection and fallback

## Overview

The stack has **one model caller: omp**. Its profile is generated from the environment by
`docker/omp-agent/profile.py` (unit-tested in `docker/omp-agent/tests/test_profile.py`) and omp
reads `OPENROUTER_API_KEY` as the cloud provider credential. There is no separate LLM proxy.

## Policy: Chinese models only (cloud)

Every cloud role is an **explicit selector** (`openrouter/<vendor>/<model>`); nothing relies on
omp's built-in role table:

| Role(s) | Default |
| --- | --- |
| `default`, `task`, `vision` | `openrouter/deepseek/deepseek-v4.1-flash` |
| `slow`, `plan`, `advisor` | `openrouter/deepseek/deepseek-v4-pro` |
| `smol`, `tiny`, `memory`, `commit`, `judge` | `openrouter/z-ai/glm-5.3-flash` |
| `retry.fallbackChains.default` | `openrouter/z-ai/glm-5.3` |

`disabledProviders` removes the non-Chinese direct providers (`anthropic`, `openai`,
`openai-codex`, `google`, `google-vertex`, `xai`, `mistral`, `groq`, `cerebras`, `github-copilot`),
and the `judge`/`search` fallback chains are empty so an indirectly chosen model cannot escape the
policy. Override the four selectors with `OMP_MODEL`, `OMP_MODEL_SLOW`, `OMP_MODEL_SMALL`,
`OMP_MODEL_FALLBACK`.

The previous guidance about Mistral Large no longer applies: the offensive-framing refusal problem
is a Claude/Anthropic characteristic; the selected Chinese models answer the pentest framing.

## Local mode (no cloud)

Set **both** `OMP_LOCAL_BASE_URL` (an OpenAI-compatible endpoint such as
`http://host.docker.internal:8080/v1`) and `OMP_LOCAL_MODEL` (the id the server advertises). The
generator then writes `models.yml` with one provider entry (`auth: none`,
`api: openai-completions`, model discovery) and assigns every role to it. All fallback chains are
empty, so when the server is down the run fails instead of silently spending on a cloud model.

## Changing the model

1. Edit `.env` (`OMP_MODEL*` or `OMP_LOCAL_*`).
2. Recreate the service so the profile is regenerated: `docker compose up -d --force-recreate omp-agent`.

The profile lives in the `omp-data` volume; nothing else needs to change.
