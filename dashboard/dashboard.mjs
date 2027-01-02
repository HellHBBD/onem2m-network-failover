import {
  EVENT_LIMIT, LATENCY_LIMIT, LOSS_LIMIT, POLL_MS, TELEMETRY_LIMIT, pathObservation, readDashboard,
} from './api.mjs';

const PATHS = ['A', 'B'];
const DASH = '—';
const SNAPSHOT_MAX_AGE = 5000;
const CONTROL = {
  IDLE: ['neutral', 'No control action in progress.'],
  BLOCKED: ['warning', 'The active path is abnormal and the other path is not usable.'],
  PENDING: ['info', 'Awaiting command confirmation.'],
  UNKNOWN: ['warning', 'The Controller cannot confirm the command outcome.'],
  SUCCESS: ['good', 'The Controller confirmed the latest switch.'],
  FAILED: ['bad', 'The Controller confirmed execution failure.'],
};
const HEALTH = {
  healthy: ['good', 'Healthy'], degraded: ['warning', 'Degraded'], down: ['bad', 'Down'],
  stale: ['warning', 'Stale'], missing: ['neutral', 'Missing'], invalid: ['warning', 'Invalid'],
  unavailable: ['neutral', 'Unavailable'],
};
const PROBLEMS = {
  'not-ready': ['Not ready', 'The Controller is initializing or recovering.'],
  dependency: ['Dependency unavailable', 'The Controller reports a required dependency is unavailable.'],
  service: ['Service unavailable', 'The Dashboard API returned HTTP 503.'],
  request: ['Request failed', 'The Dashboard API returned an unexpected HTTP status.'],
  'run-changed': ['Run changing', 'Responses did not agree on the current run. Waiting for a consistent read.'],
  invalid: ['Invalid response', 'The Dashboard API did not return usable data.'],
  network: ['Disconnected', 'Could not reach the Dashboard API.'],
  timeout: ['Timed out', 'The Dashboard API did not respond in time.'],
  expired: ['Refresh overdue', 'Waiting for a recent Dashboard API response.'],
  paused: ['Paused', 'Refresh is paused and current data is hidden.'],
  connecting: ['Connecting', 'Waiting for the Dashboard API.'],
};

export function chartSeries(rows, path, metric) {
  const segments = [];
  let segment = [];
  for (const row of rows) {
    const value = row[path][metric];
    if (segment.length && (!Number.isFinite(value) || row.sequence !== segment.at(-1).sequence + 1)) {
      segments.push(segment);
      segment = [];
    }
    if (Number.isFinite(value)) segment.push({ sequence: row.sequence, value });
  }
  if (segment.length) segments.push(segment);
  return segments;
}

export function isMock(doc) {
  return doc.querySelector('meta[name="dashboard-mode"]')?.getAttribute('content') === 'mock';
}

function start(doc) {
  const byId = id => doc.getElementById(id);
  const text = (node, value) => {
    if (node.textContent !== value) node.textContent = value;
  };
  const put = (id, value) => text(byId(id), value);
  const badge = (node, tone, label) => {
    node.dataset.tone = tone;
    text(node, label);
  };
  const node = (tag, value, className) => {
    const el = doc.createElement(tag);
    if (value !== undefined) text(el, value);
    if (className) el.className = className;
    return el;
  };
  const svgElement = (tag, attributes) => {
    const el = doc.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [name, value] of Object.entries(attributes)) el.setAttribute(name, value);
    return el;
  };
  const utc = timestamp => timestamp?.replace(/[Tt]/, ' ').replace(/Z$/, '') ?? DASH;
  const number = new Intl.NumberFormat('en', { maximumSignificantDigits: 6 });
  function metricText(value, unit) {
    if (!Number.isFinite(value)) return DASH;
    const formatted = value && (value >= 1e7 || value < 0.0001) ? value.toExponential(3) : number.format(value);
    // Don't round a value just below a threshold up to that threshold in the UI.
    const threshold = unit === '%' ? LOSS_LIMIT : LATENCY_LIMIT;
    return `${value < threshold && Number(formatted) === threshold ? `<${threshold}` : formatted}${unit}`;
  }

  const lanes = Object.fromEntries(PATHS.map(path => {
    const el = byId('path-template').content.firstElementChild.cloneNode(true);
    const field = name => el.querySelector(`[data-field="${name}"]`);
    text(field('name'), `Path ${path}`);
    byId('paths').append(el);
    return [path, { el, field }];
  }));
  byId('mock').hidden = !isMock(doc);

  function renderOverview(status, now, receivedAt) {
    const active = status?.active_path;
    const control = status?.control_status;
    put('run-id', status?.run_id ?? DASH);
    put('active-path', active ? `Path ${active}` : status ? 'Not observed' : DASH);
    put('last-command', status?.last_command_id ?? DASH);
    put('pending-command', status?.pending_command_id ?? DASH);
    put('state-time', utc(status?.state_timestamp));
    put('updated-at', utc(status?.updated_at));
    badge(byId('control-status'), CONTROL[control]?.[0] ?? 'neutral', control ?? 'Unavailable');
    put('control-note', control === 'SUCCESS' ? `The Controller confirmed the switch to Path ${active}.` : CONTROL[control]?.[1] ?? 'No current Controller snapshot.');
    for (const path of PATHS) {
      const { el, field } = lanes[path];
      el.dataset.active = String(path === active);
      text(field('route'), path === active ? 'Active route' : active ? 'Not active' : 'Route unknown');
      const view = status ? pathObservation(status.latest_telemetry, status.run_id, path, now, receivedAt) : { kind: 'unavailable' };
      badge(field('health'), ...HEALTH[view.kind]);
      text(field('link'), view.status ?? DASH);
      text(field('latency'), metricText(view.latency, ' ms'));
      text(field('loss'), metricText(view.loss, '%'));
      text(field('measurement'), view.measuredAt ? `Measured (UTC): ${utc(view.measuredAt)}` : 'No usable measurement time.');
    }
  }

  function renderChart(id, rows, metric, unit, threshold) {
    const series = PATHS.map(path => chartSeries(rows, path, metric));
    const values = series.flat(2).map(point => point.value);
    const target = byId(`${id}-chart`);
    if (!values.length) {
      target.replaceChildren(node('p', 'No usable points', 'chart-empty muted'));
      return;
    }
    const max = Math.max(threshold * 1.25, ...values);
    const first = rows[0].sequence;
    const last = rows.at(-1).sequence;
    const x = seq => first === last ? 234 : 56 + (seq - first) / (last - first) * 356;
    const y = value => 146 - value / max * 130;
    const svg = svgElement('svg', { viewBox: '0 0 428 158', role: 'img', 'aria-labelledby': `${id}-caption`,
      'aria-describedby': `${id}-description` });
    const description = svgElement('desc', { id: `${id}-description` });
    text(description, `Path A and Path B, sequences ${first} to ${last}. Threshold ${threshold}${unit}. Values are also available in the telemetry table.`);
    svg.append(description);
    for (const tick of [0, threshold / 2, threshold, max]) {
      const dy = y(tick);
      const marker = tick === threshold;
      svg.append(svgElement('line', { x1: 56, x2: 412, y1: dy, y2: dy, class: marker ? 'limit-line' : 'grid-line' }));
      const skipLabel = tick === threshold / 2 && y(0) - dy < 17 || marker && dy - y(max) < 17;
      if (!skipLabel) {
        const label = svgElement('text', { x: 49, y: dy + 4, 'text-anchor': 'end', class: 'tick' });
        text(label, tick >= 1000 ? tick.toExponential(1) : number.format(tick));
        svg.append(label);
      }
    }
    // Solid/dashed series and different marker shapes distinguish paths without color.
    for (const [i, segments] of series.entries()) {
      for (const segment of segments) {
        const coordinates = segment.map(point => [x(point.sequence), y(point.value)]);
        const className = i === 0 ? 'trace a' : 'trace b';
        if (coordinates.length > 1) {
          svg.append(svgElement('polyline', { points: coordinates.map(point => point.join(',')).join(' '), class: className }));
        }
        for (const [cx, cy] of coordinates) {
          const shape = i === 0 ? svgElement('circle', { cx, cy, r: 3, class: className }) :
            svgElement('rect', { x: cx - 3, y: cy - 3, width: 6, height: 6, class: className });
          svg.append(shape);
        }
      }
    }
    const axis = node('div', undefined, 'axis mono');
    axis.append(node('span', `#${first}`));
    if (last !== first) axis.append(node('span', `#${last}`));
    target.replaceChildren(svg, axis);
  }

  function rowsInto(id, values) {
    const fragment = doc.createDocumentFragment();
    for (const row of values) {
      const tr = node('tr');
      for (const value of row) {
        const td = node('td');
        td.append(value);
        tr.append(td);
      }
      fragment.append(tr);
    }
    byId(id).replaceChildren(fragment);
  }

  function telemetry(view) {
    const rows = view.items ?? [];
    put('telemetry-note', view.problem ? `History unavailable · ${PROBLEMS[view.problem][0]}.` : rows.length ?
      `${rows.length} samples · up to ${TELEMETRY_LIMIT} retained observations in this view${view.omitted ? ` · ${view.omitted} unusable rows omitted` : ''}.` :
      view.omitted ? 'No usable telemetry rows for this run.' : 'No telemetry recorded for this run yet.');
    renderChart('latency', rows, 'latency', ' ms', LATENCY_LIMIT);
    renderChart('loss', rows, 'loss', '%', LOSS_LIMIT);
    byId('telemetry-data').hidden = rows.length === 0;
    const value = (observation, key, unit) => Number.isFinite(observation[key]) ?
      metricText(observation[key], unit) : HEALTH[observation.kind][1];
    rowsInto('telemetry-rows', rows.slice().reverse().map(row => [String(row.sequence), utc(row.timestamp),
      value(row.A, 'latency', ' ms'), value(row.B, 'latency', ' ms'), value(row.A, 'loss', '%'), value(row.B, 'loss', '%')]));
  }

  function events(view) {
    const rows = view.items ?? [];
    put('events-note', view.problem ? `History unavailable · ${PROBLEMS[view.problem][0]}.` : rows.length ?
      `${rows.length} events · newest first · up to ${EVENT_LIMIT} in this view${view.omitted ? ` · ${view.omitted} unusable rows omitted` : ''}.` :
      view.omitted ? 'No usable event rows for this run.' : 'No Controller events recorded for this run yet.');
    byId('events-table').hidden = rows.length === 0;
    rowsInto('event-rows', rows.map(event => {
      const message = node('div', event.message, 'event-message');
      message.append(node('div', event.event_id, 'muted mono event-id'));
      const kind = node('strong', event.type, 'badge');
      kind.dataset.tone = event.type === 'ALARM' ? 'bad' : ['COMMAND', 'ACK'].includes(event.type) ? 'info' : 'neutral';
      return [node('span', utc(event.timestamp), 'mono'), kind, message, node('span', event.command_id ?? DASH, 'mono')];
    }));
  }

  let result = { problem: 'connecting' };
  let paused = false;
  let generation = 0;
  let inFlight;
  let pollTimer;
  let acceptedAt;
  let lastRun;
  const historyKeys = new Map();
  function renderHistory(name, runId, view, render) {
    const key = JSON.stringify([runId, view]);
    if (historyKeys.get(name) === key) return;
    historyKeys.set(name, key);
    render(view);
  }

  function render() {
    const now = Date.now();
    const elapsed = performance.now() - acceptedAt;
    if (result.status && (now < result.checkedAt || now - result.startedAt > SNAPSHOT_MAX_AGE ||
        elapsed > SNAPSHOT_MAX_AGE)) result = { problem: 'expired' };
    const { status, problem, checkedAt } = result;
    const partial = status && (result.telemetry.problem || result.events.problem);
    const [label, note] = status ? partial ? ['Partial data', 'Current snapshot available; some history is unavailable.'] :
      ['API available', 'Showing the current run; link freshness is evaluated separately.'] : PROBLEMS[problem];
    badge(byId('feed-state'), status && !partial ? 'good' : ['connecting', 'paused'].includes(problem) ? 'neutral' : 'warning', label);
    put('feed-note', note);
    // A backwards wall-clock adjustment must not make a measurement fresh again.
    renderOverview(status, status ? Math.max(now, checkedAt + elapsed) : now, checkedAt);
    if (status && status.run_id !== lastRun) {
      byId('telemetry-data').open = false;
      lastRun = status.run_id;
    }
    renderHistory('telemetry', status?.run_id, status ? result.telemetry : { problem }, telemetry);
    renderHistory('events', status?.run_id, status ? result.events : { problem }, events);
  }

  async function poll() {
    if (paused || inFlight) return;
    if (pollTimer !== undefined) clearTimeout(pollTimer);
    inFlight = new AbortController();
    const thisGeneration = generation;
    const started = performance.now();
    try {
      const next = await readDashboard({ signal: inFlight.signal });
      if (thisGeneration !== generation) return;
      result = next;
      acceptedAt = performance.now();
      if (next.status && !next.telemetry.problem && !next.events.problem) {
        put('last-refresh', `Last successful refresh: ${new Date(next.checkedAt).toISOString().slice(11, 19)} UTC`);
      }
      render();
    } finally {
      inFlight = undefined;
      if (!paused) pollTimer = setTimeout(poll, thisGeneration !== generation ? 0 : Math.max(0, POLL_MS - (performance.now() - started)));
    }
  }

  const refresh = byId('refresh');
  refresh.disabled = false;
  refresh.addEventListener('click', () => {
    paused = !paused;
    generation += 1;
    clearTimeout(pollTimer);
    if (paused) inFlight?.abort();
    text(refresh, paused ? 'Resume refresh' : 'Pause refresh');
    result = { problem: paused ? 'paused' : 'connecting' };
    render();
    if (!paused) void poll();
  });
  doc.addEventListener('visibilitychange', render);
  setInterval(render, 250);
  render();
  void poll();
}

if (typeof document !== 'undefined') start(document);
