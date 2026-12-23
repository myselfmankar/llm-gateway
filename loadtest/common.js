import http from 'k6/http';

export const GATEWAY = 'http://gateway:8080';
export const MOCK = 'http://mock:9000';
export const BACKUP = 'http://mock-backup:9000';
export const HEALTHY = { first_token_delay_ms: 200, token_delay_ms: 20, completion_tokens: 20 };

const json = { 'Content-Type': 'application/json' };

export function setBehaviour(provider, behaviour) {
  const response = http.put(`${provider}/behaviour`, JSON.stringify(behaviour), { headers: json });
  if (response.status !== 200) throw new Error(`Could not set up ${provider}`);
}

export function streamChat(baseUrl, model) {
  const body = {
    model,
    stream: true,
    max_tokens: 50,
    messages: [{ role: 'user', content: 'Write one line about gateways.' }],
  };
  const headers = { ...json, Authorization: `Bearer ${__ENV.GATEWAY_LOADTEST_KEY}` };
  return http.post(`${baseUrl}/v1/chat/completions`, JSON.stringify(body), { headers });
}

export function isComplete(response) {
  return response.status === 200 && response.body.endsWith('data: [DONE]\n\n');
}

export function save(name, lines) {
  const text = lines.join('\n') + '\n';
  return { stdout: `\n${text}`, [`/loadtest/results/${name}.txt`]: text };
}
