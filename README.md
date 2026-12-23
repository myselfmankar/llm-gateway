# LLM Gateway

One OpenAI-compatible API in front of several LLM providers. It is a learning project, built in steps. So far it has streaming pass-through, token counting and basic metrics.

## Run it

```sh
docker compose up -d
curl -N localhost:8080/v1/chat/completions -H 'content-type: application/json' \
  -d '{"model": "mock-chat", "stream": true, "messages": [{"role": "user", "content": "hi"}]}'
```

Metrics are at `localhost:8080/metrics`. Models and providers are set in `config/providers.yaml`; restart the gateway after editing it.

## What happens when something fails

| Failure | What the client gets | Metric outcome |
|---|---|---|
| Invalid request body | 400 `invalid_request` | none |
| Unknown model | 404 `model_not_found` | none |
| Provider returns an error status | The same status and body | `upstream_error` |
| Provider unreachable, or drops before the first event | 502 `upstream_unavailable` | `upstream_error` |
| Provider silent for longer than its timeout, before the first event | 504 `upstream_timeout` | `upstream_error` |
| Provider drops or times out mid-stream | An `upstream_interrupted` SSE error event, then the stream closes without `[DONE]` | `interrupted` |
| Client disconnects | Nothing; the upstream request is cancelled | `client_disconnected` |
| Provider omits usage | A normal response; tokens are estimated with a tokenizer | `completed` |
