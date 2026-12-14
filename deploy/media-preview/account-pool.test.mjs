import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import {test} from 'node:test';

const require = createRequire(import.meta.url);
const {chromium} = require(process.env.WB_PLAYWRIGHT || 'playwright');
const html = readFileSync(process.env.WB_ACCOUNT_PAGE || new URL('./index.html', import.meta.url));
const asset = path => readFileSync(new URL(`../../app/static${path}`, import.meta.url));
const assets = {
  '/v2/assets/tabler-1.8.1.css': ['text/css', asset('/dist/assets/tabler-1.8.1.css')],
  '/vendor/vue.global.prod.js': ['text/javascript', asset('/vendor/vue.global.prod.js')],
  '/usage.js': ['text/javascript', asset('/usage.js')],
  '/providers.js': ['text/javascript', asset('/providers.js')],
};
const origin = 'http://workbuddy.test';
const login = {sessionId: 'fixture', file: 'workbuddy99.json', status: 'waiting', checkinOnly: false};
// Non-scannable block pattern: exercises the CLI-to-canvas path without real QR data.
const sample = ['▀'.repeat(25), ...Array(12).fill('█'.repeat(25))].join('\n');
const accounts = Array.from({length: 43}, (_, i) => ({
  file: `workbuddy${i + 2}.json`, label: i ? `示例账号 ${i + 1}` : '仅用于测试布局的较长账号名称',
  nickname: i ? '' : '测试昵称', edition: 'cn', state: i ? 'active' : 'disabled', loaded: true,
  liveness: {state: i ? 'online' : 'offline'}, manualEligible: !!i,
  quota: {known: !!i, remaining: 1234.56, reserve: 0, trigger: 1000},
  checkin: {status: i ? 'success' : 'missed', label: i ? '已签到' : '未签到', attempts: i ? 1 : 0,
    lastAt: 1796603980},
  credentialExpireAt: 1796690380,
}));

async function withPage(width, run, mode = 'new', media = false) {
  const browser = await chromium.launch({executablePath: process.env.WB_CHROME || '/usr/bin/google-chrome'});
  try {
    const page = await browser.newPage({viewport: {width, height: 900}});
    const errors = [], requests = [], unexpected = [];
    const fixtureAccounts = accounts.map(a => ({...a}));
    let fail = mode === 'retry';
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => {
      const req = route.request();
      const url = new URL(req.url());
      const json = (value, status = 200) => route.fulfill({status, json: value});
      if (url.origin === origin) {
        if (url.pathname === '/') return route.fulfill({contentType: 'text/html', body: html});
        if (url.pathname in assets) {
          const [contentType, body] = assets[url.pathname];
          return route.fulfill({contentType, body});
        }
        if (url.pathname === '/api/summary') return json({gatewayAlive: true, accounts: fixtureAccounts, bridgeUrl: '',
          modelCatalog: [{id: 'auto'}, {id: 'hy4std'}],
          hermes: {providerEntry: {}}, permissions: {accounts: true, media}, sessions: mode === 'resume' ? [login] : []});
        if (media && url.pathname === '/api/media/status') return json({reachable: true, total: 2, healthy: 2});
        if (media && url.pathname === '/panel/api/overview') return json({total: 2, healthy: 2, accounts: [
          {uid: 'u1', nickname: '媒体甲', realm: 'cn', credits: 100, credits_total: 200, disabled: false, cooling: false},
          {uid: 'u2', nickname: '媒体乙', realm: 'global', credits: 356, credits_total: 500, disabled: false, cooling: false},
        ]});
        if (media && url.pathname.startsWith('/panel/')) return route.fulfill({contentType: 'text/html', body: `
          <html data-theme="light"><head><style>
            html,body{height:100%;margin:0;background:#dbe8fa}
            .shell{display:grid;grid-template-columns:208px 1fr;min-height:100vh}
            .main{display:flex;flex-direction:column}.view{padding:24px}
            .box{height:1100px;background:var(--surface,#dbe8fa)}
          </style></head><body><div class="shell"><nav class="nav">第二套导航</nav>
          <div class="main"><div class="topbar">第二套任务中心标题</div>
          <section class="view" id="view-taskscenter"><div class="box">实时任务</div></section>
          </div></div><script>window.go = function(view){document.querySelector('.box').textContent = view}</script></body></html>`});
        if (url.pathname === '/api/accounts' && req.method() === 'POST') {
          requests.push({body: req.postDataJSON(), csrf: req.headers()['x-csrftoken']});
          if (fail) { fail = false; return json({error: 'fixture rejection'}, 400); }
          return json(login);
        }
        if (url.pathname === '/api/labels' && req.method() === 'POST') {
          const body = req.postDataJSON();
          requests.push({path: url.pathname, body});
          const account = fixtureAccounts.find(a => a.file === body.file);
          if (!account) return json({error: 'unknown account'}, 404);
          account.label = body.label;
          return json({ok: true});
        }
        if (url.pathname === '/api/session' && url.searchParams.get('id') === login.sessionId) {
          return json({...login, output: sample});
        }
        if (['/api/usage', '/api/providers'].includes(url.pathname)) return json({});
        if (url.pathname === '/favicon.ico') return route.fulfill({status: 204});
      }
      unexpected.push(`${req.method()} ${url.pathname}`);
      return route.abort();
    });
    await page.goto(`${origin}/${media ? '#media/taskscenter' : '#acctCard'}`);
    if (media) await page.locator('#mediaPanelPage').waitFor({state: 'visible', timeout: 5000});
    else await page.locator('#acctBody tr[data-pinned]').first().waitFor({state: 'visible', timeout: 5000});
    await run(page, requests);
    assert.deepEqual(errors, []);
    assert.deepEqual(unexpected, []);
  } finally { await browser.close(); }
}

test('account and editable remark are separate, without a source column', () => withPage(1150, async (page, requests) => {
  assert.deepEqual(await page.locator('#acctTableWrap thead th').allInnerTexts(),
    ['序号', '账号', '备注', '状态', '剩余积分', '保留积分', '今日签到', '自动签到', '置顶', '操作']);
  const row = page.locator('#acctBody tr[data-pinned]').filter({has: page.locator('.renameBtn[data-file="workbuddy3.json"]')});
  assert.equal(await row.locator('td').count(), 10);
  assert.match(await row.locator('td').nth(1).innerText(), /workbuddy3\.json/);
  assert.match(await row.locator('td').nth(2).innerText(), /示例账号 2/);
  await row.locator('.renameBtn').click();
  const editor = row.locator('.renameEditor');
  await editor.locator('input').waitFor({state: 'visible'});
  await editor.locator('input').fill('新的备注');
  await editor.getByRole('button', {name: '保存'}).click();
  await page.locator('#acctBody .renameBtn[data-file="workbuddy3.json"]').getByText('新的备注').waitFor();
  assert.deepEqual(requests, [{path: '/api/labels', body: {file: 'workbuddy3.json', label: '新的备注'}}]);
  assert.match(await row.locator('td').nth(1).innerText(), /workbuddy3\.json/);
}));

test('unset account remark starts empty and is only written by explicit edit', () => withPage(1150, async (page, requests) => {
  const row = page.locator('#acctBody tr[data-pinned]').filter({has: page.locator('.renameBtn[data-file="workbuddy3.json"]')});
  const button = row.locator('.renameBtn');
  assert.equal((await button.innerText()).trim(), '');
  assert.match(await button.getAttribute('title'), /备注/);
  await button.click();
  const input = row.locator('.renameEditor input');
  await input.waitFor({state: 'visible'});
  assert.equal(await input.inputValue(), '');
  await input.fill('我的备注');
  await row.locator('.renameEditor').getByRole('button', {name: '保存'}).click();
  await button.getByText('我的备注').waitFor();
  assert.deepEqual(requests, [{path: '/api/labels', body: {file: 'workbuddy3.json', label: '我的备注'}}]);
}));

for (const width of [360, 768, 1150, 1440]) {
  test(`account layout at ${width}px`, () => withPage(width, async page => {
    // 微信账号池只保留在线账号（43 个 fixture 中 1 个离线），离线账号归到待重新扫码。
    assert.equal(await page.locator('#acctBody tr[data-pinned]').count(), 42);
    assert.equal(await page.locator('#rescanBody tr').count(), 1);
    assert.ok((await page.locator('#rescanBody').innerText()).includes('workbuddy2.json'));
    assert.deepEqual(await page.locator('#rescanCard thead th').allInnerTexts(),
      ['微信名', '备注 / 凭据', '状态 / 原因', '操作']);
    const rescanCells = await page.locator('#rescanBody tr td').allInnerTexts();
    assert.equal(rescanCells.length, 4);
    assert.match(rescanCells[0], /测试昵称/);
    assert.match(rescanCells[1], /仅用于测试布局的较长账号名称/);
    assert.match(rescanCells[1], /workbuddy2\.json/);
    const layout = await page.locator('#acctCard').evaluate(card => {
      const wrap = card.querySelector('#acctTableWrap');
      const row = card.querySelector('#acctBody tr[data-pinned]');
      const bounds = card.getBoundingClientRect();
      return {
        pageFits: document.documentElement.scrollWidth <= innerWidth + 1,
        tableFits: wrap.scrollWidth <= wrap.clientWidth + 1,
        actionFits: row.querySelector('.removeBtn').getBoundingClientRect().right <= bounds.right,
        mode: getComputedStyle(row).display,
      };
    });
    assert.deepEqual(layout, {pageFits: true, tableFits: true, actionFits: true,
      mode: width === 1440 ? 'table-row' : 'grid'});
    await page.locator('#acctStatusFilter').selectOption('offline');
    assert.equal(await page.locator('#acctBody tr[data-pinned]').count(), 0);
    assert.equal(await page.locator('#rescanBody tr').count(), 1);
    await page.locator('#acctStatusFilter').selectOption('');
    const sort = page.locator('#acctTableWrap .sortTitle[data-key="status"]');
    await sort.click();
    await sort.click();
    assert.ok((await sort.getAttribute('class')).includes('desc'));
    if (width === 1440) {
      await page.setViewportSize({width: 1250, height: 900});
      assert.equal(await page.locator('#acctBody tr').first().evaluate(el => getComputedStyle(el).display), 'grid');
      await page.locator('#navToggle').click();
      assert.equal(await page.locator('#acctBody tr').first().evaluate(el => getComputedStyle(el).display), 'table-row');
      await page.setViewportSize({width, height: 900});
      assert.equal(await page.locator('#acctBody tr').first().evaluate(el => getComputedStyle(el).display), 'table-row');
      assert.ok((await sort.getAttribute('class')).includes('desc'));
    }
  }));
}

test('rescan table drags horizontally', () => withPage(360, async page => {
  await page.evaluate(() => { location.hash = '#rescanCard'; });
  const wrap = page.locator('#rescanCard .table-wrap.drag-x');
  await wrap.waitFor({state: 'visible'});
  // Fixture has one rescan row; force overflow to exercise the drag handler itself.
  await wrap.evaluate(el => { el.querySelector('table').style.minWidth = '1200px'; });
  const before = await wrap.evaluate(el => ({left: el.scrollLeft, over: el.scrollWidth - el.clientWidth}));
  assert.ok(before.over > 0, 'table should overflow at 360px');
  const box = await wrap.boundingBox();
  const y = box.y + 12;
  await page.mouse.move(box.x + box.width - 20, y);
  await page.mouse.down();
  await page.mouse.move(box.x + 20, y, {steps: 8});
  await page.mouse.up();
  const after = await wrap.evaluate(el => el.scrollLeft);
  assert.ok(after > before.left, `scrollLeft should increase when dragging left (${before.left} -> ${after})`);
}));

test('rescan cells stay readable in both themes', () => withPage(1150, async page => {
  await page.evaluate(() => { location.hash = '#rescanCard'; });
  // Tabler ships a td color rule that used to pin these cells to dark grey on a dark panel.
  for (const theme of ['dark', 'light']) {
    await page.evaluate(t => { document.documentElement.dataset.wbTheme = t; }, theme);
    const colors = await page.evaluate(() => {
      const fg = getComputedStyle(document.body).color;
      const cells = [...document.querySelectorAll('#rescanBody tr td')];
      return {fg, cell2: getComputedStyle(cells[1]).color, cell3: getComputedStyle(cells[2]).color};
    });
    assert.deepEqual(colors, {fg: colors.fg, cell2: colors.fg, cell3: colors.fg}, `theme ${theme}`);
  }
}));

test('model card text stays readable in both themes', () => withPage(1150, async page => {
  for (const theme of ['dark', 'light']) {
    await page.evaluate(t => { document.documentElement.dataset.wbTheme = t; }, theme);
    const colors = await page.evaluate(() => {
      const kv = document.querySelector('#modelsCard > .kv:nth-of-type(1)');
      return {fg: getComputedStyle(document.body).color,
        kv: getComputedStyle(kv).color, v: getComputedStyle(kv.querySelector('.v')).color,
        code: getComputedStyle(kv.querySelector('code')).color};
    });
    assert.deepEqual(colors, {fg: colors.fg, kv: colors.fg, v: colors.fg, code: colors.fg}, `theme ${theme}`);
  }
}));

test('media panel text stays readable in both themes', () => withPage(1150, async page => {
  await page.evaluate(() => { location.hash = '#media/accounts'; });
  await page.locator('#mediaNativeAccBody tr').first().waitFor({state: 'visible'});
  for (const theme of ['dark', 'light']) {
    await page.evaluate(t => { document.documentElement.dataset.wbTheme = t; }, theme);
    const colors = await page.evaluate(() => ({
      fg: getComputedStyle(document.body).color,
      card: getComputedStyle(document.querySelector('#mediaPanelPage')).color,
      title: getComputedStyle(document.querySelector('#mediaPageTitle')).color,
      cell: getComputedStyle(document.querySelector('#mediaNativeAccBody td')).color,
    }));
    assert.deepEqual(colors, {fg: colors.fg, card: colors.fg, title: colors.fg, cell: colors.fg}, `theme ${theme}`);
  }
}, 'new', true));

for (const width of [360, 1150]) {
  test(`media task page has one shell and one scroll at ${width}px`, () => withPage(width, async page => {
    const frame = page.locator('#mediaPanelFrame');
    await page.waitForFunction(() => document.querySelector('#mediaPanelFrame').contentDocument?.getElementById('wbccPanelEmbed'));
    const layout = await frame.evaluate(f => {
      const doc = f.contentDocument;
      return {native: document.querySelector('#mediaNativeView').hidden,
        nav: getComputedStyle(doc.querySelector('nav.nav')).display,
        topbar: getComputedStyle(doc.querySelector('.topbar')).display,
        padding: getComputedStyle(doc.querySelector('.view')).padding,
        frameHeight: f.clientHeight, contentHeight: doc.querySelector('.main').scrollHeight,
        innerScroll: doc.documentElement.scrollHeight > doc.documentElement.clientHeight + 2};
    });
    assert.equal(layout.native, true);
    assert.equal(layout.nav, 'none');
    assert.equal(layout.topbar, 'none');
    assert.equal(layout.padding, '0px');
    assert.ok(layout.frameHeight >= layout.contentHeight, JSON.stringify(layout));
    assert.equal(layout.innerScroll, false);
    for (const theme of ['dark', 'light']) {
      await page.evaluate(t => { document.documentElement.dataset.wbTheme = t; }, theme);
      await page.waitForFunction(t => document.querySelector('#mediaPanelFrame').contentDocument.documentElement.dataset.theme === t, theme);
      const colors = await frame.evaluate(f => {
        const doc = f.contentDocument;
        return {outer: getComputedStyle(document.querySelector('#mediaPanelPage')).backgroundColor,
          inner: getComputedStyle(doc.querySelector('.box')).backgroundColor};
      });
      assert.equal(colors.inner, colors.outer, `theme ${theme}`);
    }
  }, 'new', true));
}

for (const [width, mode] of [[1150, 'new'], [360, 'resume'], [1150, 'retry']]) {
  test(`QR dialog at ${width}px (${mode})`, () => withPage(width, async (page, requests) => {
    await page.locator('meta[name=wb-csrf]').evaluate(meta => { meta.content = 'fixture-csrf'; });
    await page.locator('#addBtn').click();
    const dialog = page.getByRole('dialog', {name: '添加微信账号'});
    await dialog.waitFor({state: 'visible', timeout: 3000});
    if (mode === 'retry') {
      await dialog.getByText('无法生成二维码：fixture rejection').waitFor({state: 'visible'});
      await dialog.getByRole('button', {name: '生成登录二维码'}).click();
    }
    const canvas = dialog.locator('#qrCanvasWrap canvas');
    await canvas.waitFor({state: 'visible', timeout: 3000});
    const [qrBounds, dialogBounds] = await Promise.all([canvas.boundingBox(), dialog.boundingBox()]);
    assert.ok(qrBounds.x >= dialogBounds.x && qrBounds.x + qrBounds.width <= dialogBounds.x + dialogBounds.width);
    assert.ok(await canvas.evaluate(el => {
      const ctx = el.getContext('2d');
      return ctx.getImageData(0, 0, 1, 1).data[0] === 255 && ctx.getImageData(0, 20, 1, 1).data[0] === 0;
    }));
    assert.deepEqual(requests, Array.from({length: mode === 'resume' ? 0 : mode === 'retry' ? 2 : 1},
      () => ({body: {checkinOnly: false}, csrf: 'fixture-csrf'})));
    await page.keyboard.press('Escape');
    await dialog.waitFor({state: 'hidden'});
    assert.equal(await page.locator('#addBtn').evaluate(el => el === document.activeElement), true);
  }, mode));
}
