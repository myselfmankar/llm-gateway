# LLM Gateway

One OpenAI-compatible API in front of several LLM providers. It is a learning project, built in steps. So far it has streaming pass-through, token counting, retry, fallback, a circuit breaker and basic metrics.

## Run it

```sh
docker compose up -d
curl -N localhost:8080/v1/chat/completions -H 'content-type: application/json' \
  -d '{"model": "mock-chat", "stream": true, "messages": [{"role": "user", "content": "hi"}]}'
```

Metrics are at `localhost:8080/metrics`. Models and providers are set in `config/providers.yaml`; restart the gateway after editing it.

## What happens when something fails

Each model lists its providers in order. The gateway retries a failed provider once after a short random wait, then moves to the next one. This only happens before the first event reaches the client. After 5 failures in a row a provider is paused for 30 seconds, then one test request decides whether it comes back. These numbers are set under `reliability` in `config/providers.yaml`.

The provider rows below show what the client sees when no other provider could take over.

| Failure | What the client gets | Metric outcome |
|---|---|---|
| Invalid request body | 400 `invalid_request` | none |
| Unknown model | 404 `model_not_found` | none |
| Provider returns 429 or 5xx | Retry, then fallback; otherwise the last error's status and body | `upstream_error` |
| Provider returns another 4xx | The same status and body, with no retry or fallback | `upstream_error` |
| Provider unreachable, or drops before the first event | Retry, then fallback; otherwise 502 `upstream_unavailable` | `upstream_error` |
| Provider silent for longer than its timeout, before the first event | Fallback without a retry; otherwise 504 `upstream_timeout` | `upstream_error` |
| Every provider is paused by its breaker | 503 `no_provider_available` | `no_provider` |
| Provider drops or times out mid-stream | An `upstream_interrupted` SSE error event, then the stream closes without `[DONE]` | `interrupted` |
| Client disconnects | Nothing; the upstream request is cancelled | `client_disconnected` |
| Provider omits usage | A normal response; tokens are estimated with a tokenizer | `completed` |
