export const TELEMETRY_LIMIT = 60;
export const EVENT_LIMIT = 100;
export const POLL_MS = 1000;
export const FRESHNESS_MS = 3000;
export const LATENCY_LIMIT = 100;
export const LOSS_LIMIT = 10;

const PATHS = ['A', 'B'];
const CONTROL = ['IDLE', 'PENDING', 'SUCCESS', 'FAILED', 'UNKNOWN', 'BLOCKED'];
const EVENT_TYPES = ['SYSTEM', 'MONITOR', 'ALARM', 'COMMAND', 'ACK', 'STATE', 'SECURITY'];
const SERVICE_PROBLEMS = ['not-ready', 'dependency', 'service'];
const MAX_RESPONSE_BYTES = 2_000_000;
const id = value => typeof value === 'string' && value.length > 0 && [...value].length <= 128;
const sequence = value => Number.isSafeInteger(value) && value > 0;

// Date.parse alone normalizes impossible dates and truncates sub-millisecond precision.
export function utcMillis(value) {
  if (typeof value !== 'string') return NaN;
  const parts = /^(\d{4}-\d{2}-\d{2})[Tt](\d{2}:\d{2}:\d{2})(\.\d+)?Z$/.exec(value);
  if (!parts || parts[0] !== value) return NaN;
  const whole = `${parts[1]}T${parts[2]}`;
  const base = Date.parse(`${whole}Z`);
  if (!Number.isFinite(base) || new Date(base).toISOString().slice(0, 19) !== whole) return NaN;
  return base + Number(parts[3] ?? 0) * 1000;
}

export function pathObservation(sample, runId, path, now, receivedAt = now) {
  if (sample == null) return { kind: 'missing' };
  const measured = sample.paths?.[path];
  const producedAt = utcMillis(sample.timestamp);
  if (sample.run_id !== runId || !id(sample.event_id) || !sequence(sample.sequence) ||
      !PATHS.includes(sample.active_path) || !Number.isFinite(producedAt) || producedAt > Math.min(now, receivedAt)) {
    return { kind: 'invalid' };
  }
  if (measured == null) return { kind: 'missing' };
  const { latency_ms: latency, packet_loss_pct: loss, status, measured_at: measuredAt } = measured;
  const time = utcMillis(measuredAt);
  if (!Number.isFinite(latency) || latency < 0 || !Number.isFinite(loss) || loss < 0 || loss > 100 ||
      !['UP', 'DOWN'].includes(status) || !Number.isFinite(time) || time > producedAt) {
    return { kind: 'invalid' };
  }
  const age = now - time;
  if (age > FRESHNESS_MS) return { kind: 'stale', age, measuredAt };
  const kind = status === 'DOWN' ? 'down' : latency >= LATENCY_LIMIT || loss >= LOSS_LIMIT ? 'degraded' : 'healthy';
  return { kind, latency, loss, status, age, measuredAt };
}

function validStatus(status, now) {
  if (!id(status?.run_id) || !CONTROL.includes(status.control_status)) return false;
  const updated = utcMillis(status.updated_at);
  if (!Number.isFinite(updated) || updated > now || !Object.hasOwn(status, 'latest_telemetry')) return false;
  const { active_path: path, state_timestamp: time, last_command_id: last, pending_command_id: pending } = status;
  if (path === null ? time !== null : !PATHS.includes(path) || !(utcMillis(time) <= now)) return false;
  // A run starts on A without a command; every later State names the last applied command.
  if (last === null ? path === 'B' : path === null || !id(last)) return false;
  if (['PENDING', 'UNKNOWN'].includes(status.control_status) ? !id(pending) : pending !== null) return false;
  return status.control_status !== 'SUCCESS' || last !== null;
}

function counts(items, key) {
  const tally = new Map();
  for (const item of items) tally.set(item?.[key], (tally.get(item?.[key]) ?? 0) + 1);
  return tally;
}

function telemetryRows(items, runId, now) {
  const ids = counts(items, 'event_id');
  const sequences = counts(items, 'sequence');
  return items.filter(item => item?.run_id === runId && id(item.event_id) && sequence(item.sequence) &&
    ids.get(item.event_id) === 1 && sequences.get(item.sequence) === 1 && PATHS.includes(item.active_path) &&
    utcMillis(item.timestamp) <= now)
    .sort((a, b) => a.sequence - b.sequence)
    .map(item => ({
      sequence: item.sequence,
      timestamp: item.timestamp,
      // Age at generation, not at viewing time: old valid samples remain history.
      A: pathObservation(item, runId, 'A', utcMillis(item.timestamp)),
      B: pathObservation(item, runId, 'B', utcMillis(item.timestamp)),
    }));
}

function eventRows(items, runId, now) {
  const ids = counts(items, 'event_id');
  // The API already orders timestamp and Unicode event ID ascending.
  return items.filter(item => item?.run_id === runId && id(item.event_id) && ids.get(item.event_id) === 1 &&
    utcMillis(item.timestamp) <= now && EVENT_TYPES.includes(item.type) &&
    typeof item.message === 'string' && item.message.length > 0 &&
    (item.command_id === null || id(item.command_id))).reverse();
}

async function decodeResponse(response) {
  if (!response.body) throw new Error('Missing response body');
  const reader = response.body.getReader();
  const decoder = new TextDecoder('utf-8', { fatal: true });
  let bytes = 0;
  let text = '';
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      bytes += value.byteLength;
      if (bytes > MAX_RESPONSE_BYTES) throw new Error('Response exceeds byte limit');
      text += decoder.decode(value, { stream: true });
    }
    return JSON.parse(text + decoder.decode());
  } catch (error) {
    void reader.cancel().catch(() => {});
    throw error;
  } finally {
    reader.releaseLock();
  }
}

async function readJSON(fetcher, url, signal) {
  try {
    const response = await fetcher(url, {
      method: 'GET', mode: 'same-origin', credentials: 'omit', cache: 'no-store', redirect: 'error',
      headers: { Accept: 'application/json' }, signal,
    });
    if (response.status === 503) {
      const error = await decodeResponse(response).catch(() => null);
      switch (error?.error?.code) {
        case 'NOT_READY': return { problem: 'not-ready' };
        case 'DEPENDENCY_UNAVAILABLE': return { problem: 'dependency' };
        default: return { problem: 'service' };
      }
    }
    if (response.status !== 200) return { problem: 'request' };
    try {
      return { data: await decodeResponse(response) };
    } catch {
      return { problem: 'invalid' };
    }
  } catch {
    return { problem: signal.aborted ? 'timeout' : 'network' };
  }
}

function history(result, runId, limit, normalize, now) {
  if (result.problem) return { problem: result.problem };
  const { data } = result;
  if (data?.run_id !== runId || !Array.isArray(data.items) || data.items.length > limit) {
    return { problem: 'invalid' };
  }
  const items = normalize(data.items, runId, now);
  return { items, omitted: data.items.length - items.length };
}

export async function readDashboard({ fetcher = globalThis.fetch, now = Date.now, timeout = 2500, signal } = {}) {
  const startedAt = now();
  const controller = new AbortController();
  if (signal?.aborted) return { problem: 'paused' };
  let stop;
  const stopped = new Promise(resolve => { stop = resolve; });
  const cancel = () => stop({ problem: 'paused' });
  signal?.addEventListener('abort', cancel, { once: true });
  let timer;
  // Race the complete read (including body decoding) against a bounded deadline.
  const read = (url, required = false) => Promise.race([readJSON(fetcher, url, controller.signal), deadline]).then(result => {
    if (SERVICE_PROBLEMS.includes(result.problem) || (required && result.problem)) stop(result);
    return result;
  });
  const deadline = new Promise(resolve => {
    timer = setTimeout(() => {
      resolve({ problem: 'timeout' });
      controller.abort();
    }, timeout);
  });
  try {
    const batch = await Promise.race([stopped, Promise.all([
      read('/api/status', true), read(`/api/telemetry?limit=${TELEMETRY_LIMIT}`), read(`/api/events?limit=${EVENT_LIMIT}`),
    ])]);
    if (!Array.isArray(batch)) return batch;
    const [status, telemetry, events] = batch;
    const checkedAt = now();
    if (!validStatus(status.data, checkedAt) || checkedAt < startedAt) return { problem: 'invalid' };
    const runId = status.data.run_id;
    if ([telemetry, events].some(result => id(result.data?.run_id) && result.data.run_id !== runId)) {
      return { problem: 'run-changed' };
    }
    return {
      status: status.data, startedAt, checkedAt,
      telemetry: history(telemetry, runId, TELEMETRY_LIMIT, telemetryRows, checkedAt),
      events: history(events, runId, EVENT_LIMIT, eventRows, checkedAt),
    };
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', cancel);
    controller.abort();
  }
}
