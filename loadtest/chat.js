// Sends the same load straight to the mock provider and then through the gateway.
import { Rate, Trend } from 'k6/metrics';
import { BACKUP, GATEWAY, HEALTHY, MOCK, isComplete, save, setBehaviour, streamChat } from './common.js';

const RATE = Number(__ENV.RATE || 50);
const SECONDS = 20;

const totals = { direct: new Trend('direct_ms'), gateway: new Trend('gateway_ms') };
const firstByte = new Trend('gateway_first_byte_ms');
const completed = { direct: new Rate('direct_ok'), gateway: new Rate('gateway_ok') };

function scenario(exec, startTime) {
  return {
    executor: 'constant-arrival-rate',
    exec,
    startTime,
    rate: RATE,
    duration: `${SECONDS}s`,
    preAllocatedVUs: RATE * 2,
  };
}

export const options = {
  scenarios: {
    direct: scenario('direct', '0s'),
    gateway: scenario('gateway', `${SECONDS + 3}s`),
  },
  thresholds: { gateway_ok: ['rate==1'], direct_ok: ['rate==1'] },
  summaryTrendStats: ['med', 'p(95)', 'p(99)', 'count'],
};

export function setup() {
  setBehaviour(MOCK, HEALTHY);
  setBehaviour(BACKUP, HEALTHY);
}

function run(target, url, model) {
  const response = streamChat(url, model);
  totals[target].add(response.timings.duration);
  completed[target].add(isComplete(response));
  return response;
}

export function direct() {
  run('direct', MOCK, 'mock-model');
}

export function gateway() {
  firstByte.add(run('gateway', GATEWAY, 'mock-chat').timings.waiting);
}

export function handleSummary(data) {
  const row = (label, values) =>
    `${label.padEnd(34)}${['med', 'p(95)', 'p(99)'].map((s) => values[s].toFixed(1).padStart(10)).join('')}`;
  const { direct_ms, gateway_ms, gateway_first_byte_ms, direct_ok, gateway_ok, dropped_iterations } =
    data.metrics;
  const added = {};
  for (const s of ['med', 'p(95)', 'p(99)']) added[s] = gateway_ms.values[s] - direct_ms.values[s];
  return save(`chat-${RATE}rps`, [
    `Streamed chat, ${RATE} requests/s for ${SECONDS} s per target, one gateway process`,
    `Mock provider: ${HEALTHY.first_token_delay_ms} ms to first token, then ${HEALTHY.completion_tokens} tokens ${HEALTHY.token_delay_ms} ms apart`,
    '',
    `${'milliseconds'.padEnd(34)}${'median'.padStart(10)}${'p95'.padStart(10)}${'p99'.padStart(10)}`,
    row('Whole response, direct', direct_ms.values),
    row('Whole response, through gateway', gateway_ms.values),
    row('Difference (gateway overhead)', added),
    row('First byte, through gateway', gateway_first_byte_ms.values),
    '',
    `Completed: direct ${(direct_ok.values.rate * 100).toFixed(2)}% of ${direct_ms.values.count}, gateway ${(gateway_ok.values.rate * 100).toFixed(2)}% of ${gateway_ms.values.count}`,
    `Requests k6 could not start in time: ${dropped_iterations ? dropped_iterations.values.count : 0}`,
  ]);
}
