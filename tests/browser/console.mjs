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
    await page.getByRole('link', {name: '微信账号池', exact: true}).click();
    const floor = page.locator('.reserveInput[data-file="workbuddy.json"][data-kind="floor"]');
    const trigger = page.locator('.reserveInput[data-file="workbuddy.json"][data-kind="trigger"]');
    await floor.waitFor({state: 'visible'});
    const initialFloor = Number(await floor.inputValue());
    const initialTrigger = Number(await trigger.inputValue());
    assert.ok(initialFloor >= 0 && initialTrigger >= initialFloor);
    const raisedFloor = initialTrigger + 7;
    const savedReserve = page.waitForResponse((response) =>
      response.url() === `${origin}/api/reserve` && response.request().method() === 'POST'
    ).catch((error) => error);
    await floor.fill(String(raisedFloor));
    await floor.dispatchEvent('change');
    await page.waitForTimeout(100);
    assert.deepEqual(errors, [], 'raising floor must not throw before the save request');
    const saved = await savedReserve;
    assert.equal(saved.status(), 200);
    assert.deepEqual(saved.request().postDataJSON(), {file: 'workbuddy.json', floor: raisedFloor, trigger: raisedFloor});
    await page.waitForTimeout(100);
    assert.equal(await floor.inputValue(), String(raisedFloor));
    assert.equal(await trigger.inputValue(), String(raisedFloor), 'trigger must follow the raised floor');
    await page.route('**/api/reserve', (route) => route.fulfill({
      status: 500, contentType: 'application/json', body: JSON.stringify({error: 'fixture rejection'}),
    }), {times: 1});
    const rejectedReserve = page.waitForResponse((response) =>
      response.url() === `${origin}/api/reserve` && response.request().method() === 'POST'
    );
    await floor.evaluate((element, values) => {
      const peer = document.querySelector('.reserveInput[data-kind="trigger"]');
      element.value = String(values.floor);
      peer.value = String(values.trigger);
      element.dispatchEvent(new Event('change', {bubbles: true}));
    }, {floor: raisedFloor + 5, trigger: raisedFloor + 10});
    assert.equal((await rejectedReserve).status(), 500);
    await page.waitForFunction((expected) => document.querySelector('.reserveInput[data-kind="floor"]')?.value === expected, String(raisedFloor));
    assert.equal(await trigger.inputValue(), String(raisedFloor), 'failed save must restore both edited inputs');

    await page.locator('#reserveBatch').waitFor({state: 'visible'});
    for (const [input, label] of [[floor, '最低保留值'], [trigger, '触发消耗值']]) {
      const field = input.locator('..');
      assert.equal(await field.evaluate((element) => element.tagName), 'LABEL');
      assert.equal((await field.innerText()).trim(), label);
      await field.waitFor({state: 'visible'});
    }

    const batchFloor = page.locator('#reserveAllFloor');
    const batchTrigger = page.locator('#reserveAllTrigger');
    const batchButton = page.locator('#reserveAllBtn');
    const batchRequests = [];
    page.on('request', (request) => {
      if (request.url() === `${origin}/api/reserve/all` && request.method() === 'POST') {
        batchRequests.push(request.postDataJSON());
      }
    });
    const confirmBatch = async (floorValue, triggerValue, expectedText) => {
      await batchFloor.fill(String(floorValue));
      await batchTrigger.fill(String(triggerValue));
      await batchButton.click();
      const dialog = page.getByRole('dialog');
      await dialog.waitFor({state: 'visible'});
      const message = await dialog.innerText();
      assert.ok(message.includes('所有账号'), message);
      assert.ok(message.includes(expectedText), message);
      return dialog;
    };
    const waitForBatchValues = async (floorValue, triggerValue) => {
      await page.waitForFunction(({floorValue, triggerValue}) => {
        const floors = [...document.querySelectorAll('td .reserveInput[data-kind="floor"]')];
        const triggers = [...document.querySelectorAll('td .reserveInput[data-kind="trigger"]')];
        return floors.length === 2 && triggers.length === 2
          && floors.every((input) => input.value === String(floorValue))
          && triggers.every((input) => input.value === String(triggerValue));
      }, {floorValue, triggerValue});
    };

    let dialog = await confirmBatch(50, 60, '50');
    assert.ok((await dialog.innerText()).includes('60'));
    await dialog.getByRole('button', {name: '取消', exact: true}).click();
    await dialog.waitFor({state: 'detached'});
    assert.equal(batchRequests.length, 0, 'cancelling must not send a batch write');
    assert.equal(await batchFloor.inputValue(), '50');
    assert.equal(await batchTrigger.inputValue(), '60');
    assert.equal(await batchButton.isEnabled(), true);

    dialog = await confirmBatch(50, 60, '50');
    let batchResponse = page.waitForResponse((response) =>
      response.url() === `${origin}/api/reserve/all` && response.request().method() === 'POST');
    await dialog.getByRole('button', {name: '确定', exact: true}).click();
    assert.equal((await batchResponse).status(), 200);
    assert.deepEqual(batchRequests, [{floor: 50, trigger: 60}]);
    await waitForBatchValues(50, 60);

    await page.route('**/api/reserve/all', (route) => route.fulfill({
      status: 500, contentType: 'application/json', body: JSON.stringify({error: 'batch fixture rejection'}),
    }), {times: 1});
    dialog = await confirmBatch(70, 80, '70');
    batchResponse = page.waitForResponse((response) =>
      response.url() === `${origin}/api/reserve/all` && response.request().method() === 'POST');
    await dialog.getByRole('button', {name: '确定', exact: true}).click();
    assert.equal((await batchResponse).status(), 500);
    await page.locator('.toast.err').waitFor({state: 'visible'});
    assert.equal(await batchFloor.inputValue(), '70');
    assert.equal(await batchTrigger.inputValue(), '80');
    assert.equal(await batchButton.isEnabled(), true);
    assert.equal(batchRequests.length, 2);

    dialog = await confirmBatch(70, 80, '70');
    batchResponse = page.waitForResponse((response) =>
      response.url() === `${origin}/api/reserve/all` && response.request().method() === 'POST');
    await dialog.getByRole('button', {name: '确定', exact: true}).click();
    assert.equal((await batchResponse).status(), 200);
    assert.equal(batchRequests.length, 3);
    await waitForBatchValues(70, 80);

    dialog = await confirmBatch(0, 28, '触发消耗值设为 28');
    const mixedMessage = await dialog.innerText();
    assert.match(mixedMessage, /最低保留值设为 0\b/u);
    assert.doesNotMatch(mixedMessage, /清零/u);
    assert.equal(batchRequests.length, 3, 'mixed values must not be saved before confirmation');
    batchResponse = page.waitForResponse((response) =>
      response.url() === `${origin}/api/reserve/all` && response.request().method() === 'POST');
    await dialog.getByRole('button', {name: '确定', exact: true}).click();
    assert.equal((await batchResponse).status(), 200);
    await waitForBatchValues(0, 28);
    assert.deepEqual(batchRequests.slice(3), [{floor: 0, trigger: 28}]);

    dialog = await confirmBatch(0, 0, '清零');
    batchResponse = page.waitForResponse((response) =>
      response.url() === `${origin}/api/reserve/all` && response.request().method() === 'POST');
    await dialog.getByRole('button', {name: '确定', exact: true}).click();
    assert.equal((await batchResponse).status(), 200);
    assert.deepEqual(batchRequests.slice(4), [{floor: 0, trigger: 0}]);
    await waitForBatchValues(0, 0);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    assert.ok(overflow <= 1, `page-level horizontal overflow: ${overflow}px`);
    await page.locator('#logoutLink').click();
    await page.waitForURL('**/login/**');
    assert.equal((await context.request.get(`${origin}/api/summary`)).status(), 401);
    assert.deepEqual(errors, []);
    await context.close();
    console.log(`PASS ${width}px: session, visible reserve labels, batch cancel/confirm/retry/mixed/clear, save/rollback, CSRF rejection, logout`);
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
