# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Status

All four build steps have code. `DESIGN.md` holds only questions for the owner to answer. Gemini is not configured, and Ollama has not been tested with the gateway yet.

In the step that needs it, add each service to `docker-compose.yml`, and each new package to the `app` stage of the `Dockerfile` and to the `test` service's mounts.

## Project

A small LLM gateway: one OpenAI-compatible API (`/v1/chat/completions`) in front of Ollama and Gemini. It streams responses through, falls back to another provider on failure, enforces per-team rate limits and budgets, and exposes metrics for a Grafana dashboard.

Repo: https://github.com/myselfmankar/llm-gateway (private, `.gitignore` already present). Local folder: `D:\llm_gateway`.

This is a learning and portfolio project for a fresher's resume. It is not a LiteLLM competitor. Keep it small, readable and fully explainable. The owner must be able to explain every line in an interview.

## Stack

Python 3.12, FastAPI, uvicorn, httpx (async), redis-py (asyncio), prometheus-client, pydantic, pytest + pytest-asyncio. Docker Compose runs the gateway, Redis, a mock provider, Prometheus and Grafana. k6 runs in Docker for load tests. Ollama runs on the host; Gemini is used only for a few compatibility checks.

## Commands

- Install: `pip install -e .[dev]`
- Start the stack: `docker compose up -d`. Source is mounted and auto-reloads, so do not rebuild or restart after code changes. After editing `config/*.yaml`, run `docker compose restart gateway`
- Rebuild only when `pyproject.toml` dependencies or the `Dockerfile` change: `docker compose up -d --build`
- Create a team key and its hash: `docker compose exec gateway python -m gateway.auth`. The local demo key is `GATEWAY_DEMO_KEY` in `.env`
- Tests need Redis (`docker compose up -d redis`); they use database 15 and a new team name per test
- Tests in Docker: `docker compose exec test python -m pytest -q -p no:cacheprovider`
- Lint in Docker: `docker compose exec test ruff check --no-cache .`
- Run the mock provider only: `uvicorn mock_provider.main:app --port 9000`
- Run the gateway only: `uvicorn gateway.main:app --reload --port 8080`
- Tests: `pytest -q`
- Single test: `pytest tests/test_breaker.py::test_name -q` (or `pytest -k "breaker" -q`)
- Lint and format: `ruff check . && ruff format .`
- Dashboard: http://localhost:3000, Prometheus: http://localhost:9090
- Load tests need the stack without auto-reload: `docker compose -f docker-compose.yml -f docker-compose.load.yml up -d`. Go back with `docker compose up -d`
- Overhead: `docker compose --profile load run --rm --no-deps k6 run -q chat.js` (add `-e RATE=100` before `k6` to change the load). Failover: the same with `failover.js`. Run one at a time; results go to `loadtest/results/`

Update this section as the real commands appear.

## Layout

- `gateway/`: app code (`main.py`, `config.py`, `auth.py`, `proxy.py`, `providers.py`, `router.py`, `errors.py`, `breaker.py`, `limiter.py`, `budget.py`, `metrics.py`, `tokens.py`)
- `mock_provider/`: fake OpenAI-style provider with configurable latency, token count, usage and failure injection
- `config/`: `teams.yaml` (key hashes, rate limits, budgets), `providers.yaml` (base URLs, prices, model aliases)
- `monitoring/`: Prometheus config, Grafana provisioning and dashboard JSON
- `loadtest/`: k6 scripts
- `tests/`: unit tests and failure-behaviour tests
- `DESIGN.md`: decisions and trade-offs, written by the owner

## Request flow

How the modules fit together for one `/v1/chat/completions` call:

1. `auth.py` maps the virtual key to a team from `teams.yaml`.
2. `limiter.py` takes from the team's token bucket, then `budget.py` reserves an estimated cost. Both run in Redis; either can end the request with a 429.
3. `router.py` resolves the model alias to an ordered list of providers, skips those whose `breaker.py` state is open, and retries or falls back until the first byte is sent.
4. `proxy.py` waits for the first upstream event before answering, so failures until then still get a real status code. It then sends each event to the client and only afterwards passes it to `tokens.py` for counting. The gateway always asks the provider for usage and hides the usage event if the client did not ask for it.
5. When the stream ends, fails or is cancelled, `budget.py` reconciles the reservation against actual usage and `metrics.py` records the result. `RequestRecord.finish` does both and must run exactly once on every exit path, or the reservation leaks until `hold_seconds` passes.

## Rules for the gateway

1. All providers speak the OpenAI chat-completions format. Do not add request translation layers.
2. Never buffer a whole streamed response in memory. Pass chunks through and count tokens on a side path that cannot slow the stream.
3. Fail over only before the first byte is sent to the client. After that, send an SSE error event, close the stream and record a metric.
4. Rate limits and budgets use atomic Redis operations (Lua scripts). Budgets use reserve-then-reconcile so parallel requests cannot overspend.
5. Circuit breaker states are closed, open and half-open. Open for 30 s by default. State is per provider and kept in memory, so each gateway process has its own. A mid-stream drop counts as a failure.
6. When the provider omits usage, fall back to a tokenizer estimate.
7. Return 429 with a clear error code for rate limit and for budget exceeded.
8. Cancel the upstream request when the client disconnects.
9. Document every failure behaviour in the README and cover it with a test.
10. Retry on connection errors, 429 and 5xx, then fall back. A timeout falls back without a retry. Return other 4xx errors straight to the client.
11. Reserve estimated input tokens (plus a safety margin) and `max_tokens`, priced at the most expensive provider in the fallback list. If the client omits `max_tokens`, set and enforce a default cap. A team can have 5-hour, weekly and monthly budgets on fixed UTC boundaries; a request must fit all of them. Money is stored as whole micro-dollars.
12. If Redis is down, reject requests with a 503, to keep the zero-overspend guarantee.

## Scope: do not build

Semantic cache, PII redaction, OpenTelemetry, Postgres, admin UI, OpenAI or Anthropic adapters, extra providers. Ask before adding anything not listed in the plan.

## Code style

- Type hints on all functions. Async I/O throughout.
- Write few comments. Use clear names and small functions. Add a comment only to explain a non-obvious reason, never to restate the code.
- Keep each core file small. Prefer plain code over abstractions or frameworks.
- Config comes from YAML and environment variables. Never hard-code keys.

## Secrets and git

- Keys go in `.env` (loaded locally); keep `.env.example` with placeholders only. Never commit `.env` or real keys.
- The repo already has a `.gitignore`; check that `.env` and local data folders are ignored before the first commit.
- Work directly on `main`, with small commits and clear messages. Do not create feature branches.

## Working with the owner

- Explain each core component briefly after writing it (stream tee, Lua token bucket, breaker, budget reservation), including the trade-offs, so the owner can defend it.
- Write the failure tests first, then the code.
- Ask before changing the design or the build order.
- Report only numbers that were actually measured. Load-test numbers come from the mock provider, so describe them as gateway overhead, not real model speed.

## Build order

1. Mock provider, `/v1/chat/completions`, SSE pass-through, token counting, `/metrics` skeleton
2. Retry with backoff, fallback, circuit breaker
3. Virtual keys, Redis token bucket, budget reserve and reconcile
4. Grafana dashboard, k6 load and failure runs, README, DESIGN.md

## Definition of done

- A streamed request through the gateway matches the upstream output.
- Killing a provider shifts traffic and the breaker recovers.
- N parallel requests on a nearly empty budget cause zero overspend.
- The dashboard shows requests, time to first token, tokens, cost, fallbacks and breaker state.
- `pytest -q` passes and the k6 output is saved in the repo.
