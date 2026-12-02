import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {randomBytes} from 'node:crypto';
import {once} from 'node:events';
import {createInterface} from 'node:readline';
import {fileURLToPath} from 'node:url';
import {chromium} from 'playwright';

const root = fileURLToPath(new URL('../../', import.meta.url));
const password = randomBytes(24).toString('base64url');
const fixture = spawn(process.env.WB_VERIFY_PYTHON || 'python3', ['-u', 'scripts/browser_fixture.py'], {
  cwd: root,
  env: {...process.env, WB_FIXTURE_PASSWORD: password},
  stdio: ['ignore', 'pipe', 'inherit'],
});
const lines = createInterface({input: fixture.stdout});
let browser;
try {
  const origin = await new Promise((resolve, reject) => {
    const timeout = setTimeout(() => reject(new Error('fixture startup timed out')), 15000);
    fixture.once('error', (error) => { clearTimeout(timeout); reject(error); });
    fixture.once('exit', (code) => { clearTimeout(timeout); reject(new Error(`fixture exited (${code})`)); });
    lines.on('line', (line) => {
      if (!line.startsWith('BASE_URL=')) return;
      clearTimeout(timeout);
      const url = new URL(line.slice('BASE_URL='.length));
      if (url.hostname !== '127.0.0.1') return reject(new Error('fixture must bind loopback'));
      resolve(url.origin);
    });
  });
  browser = await chromium.launch({executablePath: process.env.WB_VERIFY_CHROME || undefined});
  for (const width of [360, 768, 1440]) {
    const context = await browser.newContext({viewport: {width, height: 900}});
    const errors = [];
    await context.route('**/*', (route) => {
      if (new URL(route.request().url()).origin === origin) return route.continue();
      errors.push('unexpected cross-origin browser request');
      return route.abort();
    });
    const page = await context.newPage();
    page.on('pageerror', (error) => errors.push(error.message));
    assert.equal((await context.request.get(`${origin}/api/summary`)).status(), 401);
    await page.goto(origin);
    await page.waitForURL('**/login/**');
    await page.locator('input[name=username]').fill('admin');
    await page.locator('input[name=password]').fill(password);
    await page.locator('form button[type=submit], form input[type=submit]').click();
    await page.waitForURL((url) => url.origin === origin && url.pathname !== '/login/');
    await page.goto(origin);
    await page.waitForFunction(() => document.querySelector('#gwPill')?.textContent === '网关运行中');
    assert.equal(await page.locator('meta[name=wb-csrf]').count(), 1);
    assert.ok(await page.locator('meta[name=wb-csrf]').getAttribute('content'));
    await page.getByRole('link', {name: '用量复盘', exact: true}).click();
    await page.locator('#usageCard').waitFor({state: 'visible'});
    await page.getByText('S0 fixture: no usage data', {exact: true}).waitFor({state: 'visible'});
    assert.equal((await context.request.post(`${origin}/api/usage/refresh`, {data: {}})).status(), 400);
    await page.locator('#logoutLink').click();
    await page.waitForURL('**/login/**');
    assert.equal((await context.request.get(`${origin}/api/summary`)).status(), 401);
    assert.deepEqual(errors, []);
    await context.close();
    console.log(`PASS ${width}px: session, status, usage, CSRF rejection, logout`);
  }
} finally {
  await browser?.close();
  lines.close();
  if (fixture.exitCode === null && fixture.signalCode === null && fixture.pid) {
    const exited = once(fixture, 'exit');
    fixture.kill();
    await exited;
  }
}
