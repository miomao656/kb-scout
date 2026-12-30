// Headless-Chromium browser check for the kb-scout dashboard under the strict CSP.
// Uses the DevTools Protocol directly (Node >= 22 global WebSocket); no npm dependency.
// Env: KB_URL, EXPECT_DOCS (3), EXPECT_QUERY (needle), EXPECT_MIN_HITS (1),
//      BROWSER_OUT (tests/browser/out), CHROMIUM (optional executable path).
import { spawn } from 'node:child_process';
import fsSync from 'node:fs';
import fs from 'node:fs/promises';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';

const EXPECTED_CSP = "default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'";

function findChromium() {
  if (process.env.CHROMIUM) return process.env.CHROMIUM;
  const roots = [
    path.join(os.homedir(), 'Library', 'Caches', 'ms-playwright'),
    path.join(os.homedir(), '.cache', 'ms-playwright'),
  ];
  const rels = [
    'chrome-mac/Chromium.app/Contents/MacOS/Chromium',
    'chrome-linux/chrome',
    'chrome-linux64/chrome',
    'chrome-headless-shell-linux64/chrome-headless-shell',
  ];
  for (const root of roots) {
    let entries = [];
    try { entries = fsSync.readdirSync(root); } catch { continue; }
    for (const entry of entries.filter((e) => e.startsWith('chromium-')).sort().reverse()) {
      for (const rel of rels) {
        const candidate = path.join(root, entry, rel);
        if (fsSync.existsSync(candidate)) return candidate;
      }
    }
  }
  for (const candidate of [
    '/usr/bin/chromium', '/usr/bin/chromium-browser', '/usr/bin/google-chrome',
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/Applications/Brave Browser.app/Contents/MacOS/Brave Browser',
  ]) {
    if (fsSync.existsSync(candidate)) return candidate;
  }
  throw new Error('Chromium not found; set CHROMIUM to a Chromium/Chrome executable');
}

const TARGET = process.env.KB_URL || 'http://127.0.0.1:8117/';
const EXPECT_DOCS = Number(process.env.EXPECT_DOCS || '3');
const EXPECT_QUERY = process.env.EXPECT_QUERY || 'needle';
const EXPECT_MIN_HITS = Number(process.env.EXPECT_MIN_HITS || '1');
const OUT = path.resolve(process.env.BROWSER_OUT || 'tests/browser/out');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function freePort() {
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.on('error', reject);
    s.listen(0, '127.0.0.1', () => {
      const p = s.address().port;
      s.close(() => resolve(p));
    });
  });
}

const port = await freePort();
const profile = await fs.mkdtemp(path.join(os.tmpdir(), 'kb-dashboard-cdp-'));
await fs.mkdir(OUT, { recursive: true });
const chrome = findChromium();
const chromeArgs = [
  '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
  `--remote-debugging-port=${port}`, `--user-data-dir=${profile}`, '--window-size=1280,900',
  'about:blank',
];
if (process.env.CHROMIUM_NO_SANDBOX === '1') chromeArgs.push('--no-sandbox', '--disable-dev-shm-usage');
const proc = spawn(chrome, chromeArgs, { stdio: ['ignore', 'ignore', 'pipe'] });
let chromeStderr = '';
proc.stderr.on('data', (d) => { chromeStderr += d.toString(); });
let ws;
let nextId = 1;
const pending = new Map();
const events = [];

async function getJson(p) {
  const r = await fetch(`http://127.0.0.1:${port}${p}`);
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
}

async function waitFor(fn, timeout = 15000, label = 'condition') {
  const start = Date.now();
  let last;
  while (Date.now() - start < timeout) {
    try {
      last = await fn();
      if (last) return last;
    } catch (e) { last = e; }
    await sleep(100);
  }
  throw new Error(`timeout waiting for ${label}: ${last && last.stack ? last.stack : JSON.stringify(last)}`);
}

function send(method, params = {}) {
  return new Promise((resolve, reject) => {
    const id = nextId++;
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params }));
  });
}

async function evaluate(expression) {
  const r = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(`JS exception: ${JSON.stringify(r.exceptionDetails)}`);
  return r.result.value;
}

try {
  await waitFor(async () => { const v = await getJson('/json/version'); return v && v.webSocketDebuggerUrl; }, 12000, 'chrome devtools');
  const targets = await getJson('/json/list');
  const page = targets.find((t) => t.type === 'page');
  if (!page) throw new Error('no page target');
  ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = (e) => reject(new Error(String(e))); });
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.id) {
      const p = pending.get(msg.id);
      if (p) {
        pending.delete(msg.id);
        if (msg.error) p.reject(new Error(JSON.stringify(msg.error)));
        else p.resolve(msg.result);
      }
    } else {
      events.push(msg);
    }
  };

  await send('Page.enable');
  await send('Runtime.enable');
  await send('Log.enable');
  await send('Network.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  await send('Page.addScriptToEvaluateOnNewDocument', {
    source: `window.__cspViolations=[];document.addEventListener('securitypolicyviolation',e=>window.__cspViolations.push({blockedURI:e.blockedURI,violatedDirective:e.violatedDirective,effectiveDirective:e.effectiveDirective,sourceFile:e.sourceFile,lineNumber:e.lineNumber}));`,
  });

  const nav = await send('Page.navigate', { url: TARGET });
  if (nav.errorText) throw new Error(`navigation failed: ${nav.errorText}`);
  await waitFor(async () => await evaluate(`document.readyState === 'complete' && !!document.getElementById('docs-sub') && document.getElementById('docs-sub').textContent.includes('${EXPECT_DOCS} of ${EXPECT_DOCS}')`), 20000, 'dashboard data');
  await sleep(400);

  const initial = await evaluate(`(() => {
    const cs = (sel) => getComputedStyle(document.querySelector(sel));
    const resources = performance.getEntriesByType('resource').map((r) => r.name);
    return {
      title: document.title,
      docsSub: document.getElementById('docs-sub').textContent,
      rows: document.querySelectorAll('#docs-body tr').length,
      cards: [...document.querySelectorAll('.cards .card')].map((c) => c.textContent.trim()),
      bodyBg: getComputedStyle(document.body).backgroundColor,
      brandFontSize: cs('.brand').fontSize,
      rootMeta: document.getElementById('root-meta').textContent.trim(),
      styleSheets: [...document.styleSheets].map((s) => s.href),
      resources,
      deleteDisabled: [...document.querySelectorAll('[data-del]')].slice(0, 2).map((b) => b.disabled),
      cspViolations: window.__cspViolations,
    };
  })()`);
  const shot1 = await send('Page.captureScreenshot', { format: 'png', fromSurface: true, captureBeyondViewport: false });
  await fs.writeFile(path.join(OUT, 'dashboard-csp-initial.png'), Buffer.from(shot1.data, 'base64'));

  await evaluate(`(() => {
    const q = document.getElementById('q');
    q.value = ${JSON.stringify(EXPECT_QUERY)};
    q.dispatchEvent(new Event('input', { bubbles: true }));
    document.getElementById('do-search').click();
    return true;
  })()`);
  const search = await waitFor(async () => {
    const s = await evaluate(`(() => ({
      visible: document.getElementById('search-panel').offsetParent !== null,
      sub: document.getElementById('search-sub').textContent,
      hits: [...document.querySelectorAll('#search-hits .hit .t')].map((e) => e.textContent),
    }))()`);
    return s.visible && s.hits.length > 0 ? s : null;
  }, 12000, 'search results');
  const shot2 = await send('Page.captureScreenshot', { format: 'png', fromSurface: true, captureBeyondViewport: false });
  await fs.writeFile(path.join(OUT, 'dashboard-csp-search.png'), Buffer.from(shot2.data, 'base64'));

  await evaluate(`document.querySelector('#search-hits .hit .t').click()`);
  await waitFor(async () => await evaluate(`document.getElementById('view-overlay').classList.contains('show')`), 8000, 'doc viewer');
  const view = await evaluate(`({
    title: document.getElementById('view-title').textContent,
    meta: document.getElementById('view-meta').textContent,
    bodyChars: document.getElementById('view-body').textContent.length,
  })`);
  await evaluate(`document.getElementById('view-close').click()`);

  await evaluate(`(() => {
    const t = document.getElementById('token');
    t.value = 'dummy-token';
    t.dispatchEvent(new Event('input', { bubbles: true }));
    return true;
  })()`);
  await waitFor(async () => await evaluate(`(() => { const b = document.querySelector('[data-del]'); return !!(b && !b.disabled); })()`), 8000, 'delete buttons enabled');
  await evaluate(`document.querySelector('[data-del]').click()`);
  await waitFor(async () => await evaluate(`document.getElementById('del-overlay').classList.contains('show')`), 8000, 'delete dialog');
  const deleteDialog = await evaluate(`({
    id: document.getElementById('del-id').textContent,
    tokenType: document.getElementById('token').type,
    confirmText: document.getElementById('del-confirm').textContent,
  })`);
  await evaluate(`(() => {
    document.getElementById('del-cancel').click();
    const t = document.getElementById('token');
    t.value = '';
    t.dispatchEvent(new Event('input', { bubbles: true }));
    return true;
  })()`);
  await sleep(300);
  const after = await evaluate(`({
    deleteOverlay: document.getElementById('del-overlay').classList.contains('show'),
    deleteDisabled: [...document.querySelectorAll('[data-del]')].slice(0, 2).map((b) => b.disabled),
    searchPanelVisible: document.getElementById('search-panel').offsetParent !== null,
    cspViolations: window.__cspViolations,
  })`);
  await sleep(500);

  const consoleErrors = events.filter((e) =>
    e.method === 'Runtime.exceptionThrown' ||
    (e.method === 'Runtime.consoleAPICalled' && ['error', 'warning'].includes(e.params.type)) ||
    (e.method === 'Log.entryAdded' && ['error', 'warning'].includes(e.params.entry.level))
  ).map((e) => {
    if (e.method === 'Runtime.exceptionThrown') return { method: e.method, text: e.params.exceptionDetails.text };
    if (e.method === 'Runtime.consoleAPICalled') return { method: e.method, type: e.params.type, args: e.params.args.map((a) => a.value || a.description) };
    return { method: e.method, level: e.params.entry.level, source: e.params.entry.source, text: e.params.entry.text };
  });
  const failed = events.filter((e) => e.method === 'Network.loadingFailed')
    .map((e) => ({ errorText: e.params.errorText, blockedReason: e.params.blockedReason }));
  const docResponses = events.filter((e) => e.method === 'Network.responseReceived' && e.params.type === 'Document')
    .map((e) => ({
      url: e.params.response.url,
      status: e.params.response.status,
      csp: (Object.entries(e.params.response.headers || {}).find(([k]) => k.toLowerCase() === 'content-security-policy') || [null, null])[1],
    }));
  const assetResponses = events.filter((e) => e.method === 'Network.responseReceived' && e.params.type !== 'Document' && /\/assets\/dashboard\./.test(e.params.response.url))
    .map((e) => ({ url: e.params.response.url, status: e.params.response.status, mime: e.params.response.mimeType }));
  const cspFromDom = await evaluate('window.__cspViolations');

  const result = { target: TARGET, expectedDocs: EXPECT_DOCS, query: EXPECT_QUERY, initial, search, view, deleteDialog, after, consoleErrors, failed, docResponses, assetResponses, cspFromDom };
  await fs.writeFile(path.join(OUT, 'browser-check-result.json'), JSON.stringify(result, null, 2) + '\n');
  console.log(JSON.stringify(result, null, 2));

  const docCsp = docResponses.length ? docResponses[0].csp : null;
  const hitCount = Number((search.sub.match(/(\d+) hit\(s\)/) || [])[1] || 0);
  if (docCsp !== EXPECTED_CSP) throw new Error(`unexpected CSP: ${docCsp}`);
  if (!Array.isArray(cspFromDom) || cspFromDom.length) throw new Error('CSP violations: ' + JSON.stringify(cspFromDom));
  if (!Array.isArray(initial.cspViolations) || initial.cspViolations.length) throw new Error('initial CSP violations: ' + JSON.stringify(initial.cspViolations));
  if (consoleErrors.length) throw new Error('console errors: ' + JSON.stringify(consoleErrors));
  if (failed.length) throw new Error('network failures: ' + JSON.stringify(failed));
  if (initial.docsSub !== `${EXPECT_DOCS} of ${EXPECT_DOCS}`) throw new Error('unexpected docsSub: ' + initial.docsSub);
  if (initial.rows !== EXPECT_DOCS) throw new Error('unexpected row count: ' + initial.rows);
  if (initial.bodyBg !== 'rgb(19, 20, 23)') throw new Error('CSS not applied, body bg: ' + initial.bodyBg);
  if (!initial.styleSheets.some((h) => h && h.endsWith('/assets/dashboard.css'))) throw new Error('dashboard.css not loaded');
  if (!initial.resources.some((u) => u.endsWith('/assets/dashboard.js'))) throw new Error('dashboard.js not loaded');
  if (search.hits.length < EXPECT_MIN_HITS || hitCount < EXPECT_MIN_HITS) throw new Error('search returned too few hits');
  if (!view.bodyChars) throw new Error('document viewer empty');
  if (!deleteDialog.id || deleteDialog.tokenType !== 'password' || !/Delete/.test(deleteDialog.confirmText)) throw new Error('delete dialog not as expected');
  if (after.deleteOverlay || !after.deleteDisabled.every(Boolean)) throw new Error('delete dialog/buttons not reset');
  if (!after.searchPanelVisible) throw new Error('search panel disappeared');
  if (!assetResponses.length || assetResponses.some((a) => a.status !== 200)) throw new Error('asset responses missing: ' + JSON.stringify(assetResponses));
  console.log(`BROWSER_CHECK_OK docs=${EXPECT_DOCS} query=${JSON.stringify(EXPECT_QUERY)} hits=${hitCount}`);
} catch (err) {
  console.error(err && err.stack ? err.stack : String(err));
  if (chromeStderr) console.error('chromium stderr:', chromeStderr.slice(-1000));
  process.exitCode = 1;
} finally {
  try { if (ws) ws.close(); } catch {}
  try { proc.kill('SIGTERM'); } catch {}
  await sleep(200);
  try { proc.kill('SIGKILL'); } catch {}
  await fs.rm(profile, { recursive: true, force: true });
}
