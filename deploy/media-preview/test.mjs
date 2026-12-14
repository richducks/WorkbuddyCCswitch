import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createRequire} from 'node:module';
const require=createRequire(import.meta.url);
const {chromium}=require(process.env.WB_PLAYWRIGHT || 'playwright');
const base='http://127.0.0.1:18082';
const password=readFileSync('/tmp/wbcc-media-preview-20261207/password','utf8').trim();
const browser=await chromium.launch({executablePath:'/usr/bin/google-chrome'});
try{
 const page=await browser.newPage({viewport:{width:1440,height:900}});const errors=[];page.on('pageerror',e=>errors.push(e.message));
 await page.goto(base+'/#media/accounts');await page.locator('input[name=username]').fill('admin');await page.locator('input[name=password]').fill(password);await page.locator('form button[type=submit], form input[type=submit]').click();
 await page.waitForFunction(()=>document.querySelector('#gwPill')?.textContent==='网关运行中');
 await page.goto(base+'/#media/accounts');await page.locator('#mediaPanelPage').waitFor({state:'visible'});
 await page.waitForFunction(()=>document.querySelector('#mediaPanelFrame')?.contentDocument?.querySelector('#wbccPanelEmbed'));
 assert.equal(await page.locator('#mediaPageTitle').innerText(),'账号管理');
 assert.equal(await page.locator('#mediaLocalTabs button').count(),2);
 await page.locator('#mediaLocalTabs').getByRole('button',{name:'代理池',exact:true}).click();await page.waitForFunction(()=>location.hash==='#media/proxies');
 await page.reload();await page.waitForFunction(()=>location.hash==='#media/proxies'&&document.querySelector('#mediaLocalTabs button[aria-selected=true]')?.textContent==='代理池');
 for(const [label,expected] of [['任务中心',1],['模型管理',3],['积分与用量',3],['高级配置',3]]){await page.locator('#sidenav').getByRole('link',{name:label,exact:true}).click();assert.equal(await page.locator('#mediaLocalTabs button').count(),expected);}
 await page.locator('#mediaPanelBackBtn').click();await page.locator('#mediaCard').waitFor({state:'visible'});await page.waitForFunction(()=>document.querySelector('#mediaStatus')?.textContent==='服务在线');assert.equal(await page.locator('#mediaTotal').innerText(),'0');
 // 主题控件只保留“深色/浅色”两种按钮状态；深色采用 Dark Reader 默认配色。
 const themeBtn = page.locator('#themeSelect');
 assert.equal(await themeBtn.evaluate(el => el.tagName), 'BUTTON');
 assert.equal(await themeBtn.getAttribute('aria-pressed'), 'true');
 assert.equal((await themeBtn.innerText()).trim(), '深色');
 const darkColors = await page.evaluate(() => {
   const body = getComputedStyle(document.body);
   const btn = getComputedStyle(document.querySelector('#themeSelect'));
   return {bg: body.backgroundColor, fg: body.color, border: btn.borderTopColor};
 });
 assert.equal(darkColors.bg, 'rgb(24, 26, 27)');
 assert.equal(darkColors.fg, 'rgb(232, 230, 227)');
 assert.equal(darkColors.border, 'rgb(119, 110, 98)');
 await themeBtn.click();
 assert.equal(await page.locator('html').getAttribute('data-wb-theme'), 'light');
 assert.equal(await themeBtn.getAttribute('aria-pressed'), 'false');
 assert.equal((await themeBtn.innerText()).trim(), '浅色');
 await page.reload();await page.waitForFunction(()=>document.documentElement.dataset.wbTheme==='light');
 assert.deepEqual(errors,[]);console.log('PASS desktop: login, direct media route, real panel embed, local tabs, refresh deep link, 5 groups, actual isolated status, theme persistence');
 await page.setViewportSize({width:390,height:844});await page.locator('#mediaCard').waitFor({state:'visible'});assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));console.log('PASS 390px media overview no horizontal overflow');
}finally{await browser.close();}
