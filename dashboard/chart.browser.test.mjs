import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { promisify } from 'node:util';

// Run with `node --test dashboard/chart.browser.test.mjs` (Chromium required).
test('the SVG cascade keeps both traces unfilled and preserves their markers', async () => {
  const css = await readFile(new URL('./dashboard.css', import.meta.url), 'utf8');
  const html = `<!doctype html><style>${css}</style>
    <svg>
      <polyline class="trace a" points="10,10 30,35 50,10" />
      <polyline class="trace b" points="10,55 30,50 50,55" />
      <circle class="trace a" cx="10" cy="10" r="3" />
      <rect class="trace b" x="7" y="52" width="6" height="6" />
    </svg>
    <pre></pre>
    <script>
      const traces = [...document.querySelectorAll('.trace')].map(element => {
        const { fill, stroke, strokeDasharray } = getComputedStyle(element);
        return { fill, stroke, strokeDasharray };
      });
      document.querySelector('pre').textContent = JSON.stringify(traces);
    </script>`;
  const profile = await mkdtemp(join(tmpdir(), 'dashboard-chromium-'));
  try {
    const { stdout } = await promisify(execFile)(process.env.CHROMIUM || 'chromium', [
      '--headless', '--disable-background-networking', `--user-data-dir=${profile}`, '--dump-dom',
      `data:text/html,${encodeURIComponent(html)}`,
    ], { timeout: 15_000 });
    const [a, b, circle, square] = JSON.parse(stdout.match(/<pre>(.+)<\/pre>/)?.[1]);
    assert.deepEqual([a.fill, b.fill], ['none', 'none']);
    assert.notEqual(a.stroke, 'none');
    assert.notEqual(b.stroke, 'none');
    assert.notEqual(a.stroke, b.stroke);
    assert.equal(a.strokeDasharray, 'none');
    assert.equal(b.strokeDasharray, '5px, 3px');
    assert.deepEqual(circle, { fill: a.stroke, stroke: a.stroke, strokeDasharray: 'none' });
    assert.deepEqual(square, { fill: 'rgb(255, 255, 255)', stroke: b.stroke, strokeDasharray: 'none' });
  } finally {
    await rm(profile, { recursive: true, force: true });
  }
});
