# LLM Gateway

One OpenAI-compatible API in front of several LLM providers. It is a learning project, built in steps. So far it has streaming pass-through, token counting, retry, fallback, a circuit breaker, API keys, rate limits, budgets and basic metrics.

## Run it

```sh
docker compose up -d
export GATEWAY_DEMO_KEY=...   # from .env, see below
curl -N localhost:8080/v1/chat/completions -H 'content-type: application/json' \
  -H "authorization: Bearer $GATEWAY_DEMO_KEY" \
  -d '{"model": "mock-chat", "stream": true, "messages": [{"role": "user", "content": "hi"}]}'
```

Metrics are at `localhost:8080/metrics`. Models and providers are set in `config/providers.yaml`; restart the gateway after editing it.

## Teams, rate limits and budgets

Teams are set in `config/teams.yaml`, which stores only a hash of each key. To create a key, run `docker compose exec gateway python -m gateway.auth`, give the key to the team and put the hash in the file.

- **Rate limit:** a token bucket. A team can send `burst` requests at once, and the bucket refills at `requests_per_minute`.
- **Budgets:** any mix of 5-hour, weekly and monthly limits in dollars. A request must fit in all of them. They reset on fixed UTC times.

Before a request runs, the gateway holds its worst-case cost. When it ends, the hold is replaced by the actual cost, so parallel requests cannot overspend together. The limits of this guarantee:

- Input size is estimated before the request, with a 20% margin. Images are not estimated properly.
- If the gateway crashes, holds expire after an hour and the cost of those requests is not recorded.
- Failed attempts are not charged, even if the provider bills for them.

## What happens when something fails

Each model lists its providers in order. The gateway retries a failed provider once after a short random wait, then moves to the next one. This only happens before the first event reaches the client. After 5 failures in a row a provider is paused for 30 seconds, then one test request decides whether it comes back. These numbers are set under `reliability` in `config/providers.yaml`.

The provider rows below show what the client sees when no other provider could take over.

| Failure | What the client gets | Metric outcome |
|---|---|---|
| Missing or unknown API key | 401 `invalid_api_key` | none |
| Rate limit reached | 429 `rate_limit_exceeded` with `Retry-After` | none, counted in `gateway_rejections_total` |
| Request does not fit a budget | 429 `budget_exceeded` with `Retry-After` | none, counted in `gateway_rejections_total` |
| Redis down when a request arrives | 503 `limits_unavailable`; no provider is called | none |
| Redis down when a request ends | A normal response; the hold stays until it expires | as usual, plus `gateway_settle_failures_total` |
| Invalid request body | 400 `invalid_request` | none |
| Unknown model | 404 `model_not_found` | none |
| Provider returns 429 or 5xx | Retry, then fallback; otherwise the last error's status and body | `upstream_error` |
| Provider returns another 4xx | The same status and body, with no retry or fallback | `upstream_error` |
| Provider unreachable, or drops before the first event | Retry, then fallback; otherwise 502 `upstream_unavailable` | `upstream_error` |
| Provider silent for longer than its timeout, before the first event | Fallback without a retry; otherwise 504 `upstream_timeout` | `upstream_error` |
| Every provider is paused by its breaker | 503 `no_provider_available` | `no_provider` |
| Provider drops or times out mid-stream | An `upstream_interrupted` SSE error event, then the stream closes without `[DONE]` | `interrupted` |
| Client disconnects | Nothing; the upstream request is cancelled, and the team pays for the tokens used so far | `client_disconnected` |
| Provider omits usage | A normal response; tokens are estimated with a tokenizer | `completed` |
