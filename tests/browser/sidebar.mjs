import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {randomBytes} from 'node:crypto';
import {createInterface} from 'node:readline';
import {fileURLToPath} from 'node:url';
import {chromium} from 'playwright';
const root = fileURLToPath(new URL('../../', import.meta.url));
const password = randomBytes(24).toString('base64url');
const fixture = spawn(process.env.WB_VERIFY_PYTHON || 'python3', ['-u', 'scripts/browser_fixture.py'], {cwd:root, env:{...process.env, WB_FIXTURE_PASSWORD:password, WB_FIXTURE_VIEWER_PASSWORD:randomBytes(24).toString('base64url')}, stdio:['ignore','pipe','inherit']});
const lines = createInterface({input:fixture.stdout});
let browser;
try {
  const origin = await new Promise((resolve,reject)=>{const t=setTimeout(()=>reject(new Error('fixture timeout')),15000);fixture.once('exit',()=>{clearTimeout(t);reject(new Error('fixture exited'))});lines.on('line',line=>{if(line.startsWith('BASE_URL=')){clearTimeout(t);resolve(new URL(line.slice(9)).origin)}})});
  browser=await chromium.launch({executablePath:process.env.WB_VERIFY_CHROME || undefined});
  const page=await browser.newPage({viewport:{width:1440,height:900}});
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.goto(origin);
  await page.locator('input[name=username]').fill('admin');
  await page.locator('input[name=password]').fill(password);
  await page.locator('form button[type=submit], form input[type=submit]').click();
  await page.waitForFunction(()=>document.querySelector('#gwPill')?.textContent==='网关运行中');
  const nav=page.locator('#sidenav');
  const width=async()=>Math.round((await nav.boundingBox()).width);
  assert.equal(await width(),244);
  const resize=page.locator('#navResize');
  const box=await resize.boundingBox();
  await page.mouse.move(box.x+box.width/2,box.y+box.height/2);
  await page.mouse.down();await page.mouse.move(box.x+box.width/2+60,box.y+box.height/2,{steps:5});await page.mouse.up();
  assert.equal(await width(),304);
  await resize.focus();await page.keyboard.press('ArrowRight');assert.equal(await width(),314);
  await page.locator('#navToggle').click();assert.equal(await width(),64);
  await page.reload();await page.waitForFunction(()=>document.querySelector('#sidenav')?.dataset.compact==='true');assert.equal(await width(),64);
  await page.getByRole('button',{name:'用量与状态',exact:true}).click();assert.equal(await width(),314);
  await page.getByRole('link',{name:'用量复盘',exact:true}).click();await page.locator('#usageCard').waitFor({state:'visible'});
  const accounts=page.getByRole('button',{name:'账号与签到',exact:true});
  await accounts.click();assert.equal(await accounts.getAttribute('aria-expanded'),'false');
  await accounts.click();await page.getByRole('link',{name:'微信账号池',exact:true}).click();await page.locator('#acctCard').waitFor({state:'visible'});
  const media=page.getByRole('button',{name:'媒体 · 账号运营',exact:true});
  if(await media.isVisible()){assert.equal(await media.getAttribute('aria-expanded'),'false');await media.click();await page.getByRole('link',{name:'代理池',exact:true}).waitFor({state:'visible'});}
  await page.reload();await page.locator('#navResize').waitFor({state:'visible'});assert.equal(await width(),314);
  assert.deepEqual(errors,[]);
  console.log('PASS sidebar: drag 244→304, keyboard 314, compact 64, reload persistence, group toggle and navigation');
} finally {await browser?.close();fixture.kill('SIGTERM');lines.close();}

