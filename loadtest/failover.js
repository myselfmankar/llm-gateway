// Breaks the main provider under load, repairs it, and checks that no client request fails.
import { sleep } from 'k6';
import exec from 'k6/execution';
import { Counter, Rate, Trend } from 'k6/metrics';
import { BACKUP, GATEWAY, HEALTHY, MOCK, isComplete, save, setBehaviour, streamChat } from './common.js';

const RATE = Number(__ENV.RATE || 20);
const BREAK_AT = 8;
const REPAIR_AT = 20;
const SECONDS = 50;
const PHASES = ['healthy', 'broken', 'repaired'];

const ok = new Rate('ok');
const latency = {};
const served = {};
for (const phase of PHASES) {
  latency[phase] = new Trend(`${phase}_ms`);
  served[phase] = { main: new Counter(`${phase}_main`), backup: new Counter(`${phase}_backup`) };
}
const firstBackAfter = new Trend('main_back_after_s');

export const options = {
  scenarios: {
    traffic: {
      executor: 'constant-arrival-rate',
      exec: 'traffic',
      rate: RATE,
      duration: `${SECONDS}s`,
      preAllocatedVUs: RATE * 4,
    },
    outage: { executor: 'per-vu-iterations', exec: 'outage', vus: 1, iterations: 1 },
  },
  thresholds: { ok: ['rate==1'], repaired_main: ['count>0'], broken_backup: ['count>0'] },
  summaryTrendStats: ['med', 'p(95)', 'max', 'min'],
};

export function setup() {
  setBehaviour(MOCK, HEALTHY);
  setBehaviour(BACKUP, HEALTHY);
}

export function outage() {
  sleep(BREAK_AT);
  setBehaviour(MOCK, { error_status: 503 });
  sleep(REPAIR_AT - BREAK_AT);
  setBehaviour(MOCK, HEALTHY);
}

export function traffic() {
  const started = exec.scenario.iterationInTest / RATE;
  const phase = started < BREAK_AT ? 'healthy' : started < REPAIR_AT ? 'broken' : 'repaired';
  const response = streamChat(GATEWAY, 'mock-chat');
  const provider = response.body.includes('mock-backup-model') ? 'backup' : 'main';
  ok.add(isComplete(response));
  latency[phase].add(response.timings.duration);
  served[phase][provider].add(1);
  if (phase === 'repaired' && provider === 'main') firstBackAfter.add(started - BREAK_AT);
}

export function handleSummary({ metrics }) {
  const count = (name) => (metrics[name] ? metrics[name].values.count : 0);
  const rows = PHASES.map((phase) => {
    const { med, 'p(95)': p95, max } = metrics[`${phase}_ms`].values;
    const cells = [count(`${phase}_main`), count(`${phase}_backup`), med, p95, max];
    return phase.padEnd(12) + cells.map((c) => c.toFixed(0).padStart(10)).join('');
  });
  return save('failover', [
    `Main provider returns 503 from ${BREAK_AT} s to ${REPAIR_AT} s, at ${RATE} requests/s for ${SECONDS} s`,
    '',
    'phase'.padEnd(12) + ['main', 'backup', 'median ms', 'p95 ms', 'max ms'].map((h) => h.padStart(10)).join(''),
    ...rows,
    '',
    `Complete responses: ${(metrics.ok.values.rate * 100).toFixed(2)}%`,
    `Main provider back in use ${metrics.main_back_after_s ? metrics.main_back_after_s.values.min.toFixed(1) : '?'} s after it broke (the breaker waits 30 s)`,
  ]);
}
