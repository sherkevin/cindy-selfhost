// Original Web inbox offline-snooze acceptance: browser network isolation, local
// pending intent, visible snoozed projection, reconnect flush exactly once.
// Environment: START_JSON, STATE_FILE, OUT, BOT (a bot member of start.room).
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
const WT=process.env.CINDY_WORKTREE, CHROME=process.env.CHROME_BIN;
if(!WT||!CHROME) throw new Error('CINDY_WORKTREE and CHROME_BIN are required');
const start=JSON.parse(fs.readFileSync(process.env.START_JSON,'utf8'));
const {chromium}=await import(pathToFileURL(path.join(WT,'node_modules/playwright-core/index.mjs')).href);
const browser=await chromium.launch({executablePath:CHROME,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
const ctx=await browser.newContext({viewport:{width:1400,height:900},storageState:process.env.STATE_FILE}); const page=await ctx.newPage(); const ev={};
await page.goto(start.urls.root,{waitUntil:'domcontentloaded'}); await page.waitForTimeout(5000);
for(const t of ['我知道了','开始使用']){const b=page.getByRole('button',{name:t}).first(); if(await b.count()&&await b.isVisible()) await b.click().catch(()=>{});} await page.waitForTimeout(500);
const toggle=page.getByRole('button',{name:'切换到收件箱模式'}).first(); if(await toggle.count()){await toggle.click(); await page.waitForTimeout(1200);} const intro=page.getByRole('button',{name:'开始使用'}); if(await intro.count()) await intro.click().catch(()=>{}); await page.waitForTimeout(500);
const made=await page.evaluate(async ({groupId,organizerId})=>{const maker=window.electronAPI.maker; const text='Offline snooze task 8'; const sent=await maker.sendBotGroupMessage({groupId,text,clientId:crypto.randomUUID(),mentions:{botIds:[]}}); if(!sent.ok) return {error:sent}; const group=(await maker.getBotGroup(groupId)).group; const source=group.messages.find(m=>m.content===text); const r=await maker.createBotGroupPlan({groupId,sourceMessageId:source.id,organizerId,request:text,steps:[{botId:organizerId,task:text}]}); return {ok:r.ok,plan:r.plan?.id};},{groupId:start.room.roomId,organizerId:process.env.BOT});
if(!made.ok) throw new Error('fixture '+JSON.stringify(made)); const id='web-plan:'+start.room.roomId+':'+made.plan;
await page.reload({waitUntil:'domcontentloaded'}); await page.waitForTimeout(4500); await page.getByRole('button',{name:'开始使用'}).first().click().catch(()=>{}); await page.waitForTimeout(500);
await ctx.setOffline(true); const row=page.locator('[data-session-id="'+id+'"]').first(); await row.waitFor({timeout:15000}); await row.hover(); const snooze=row.locator('[title="稍后处理"],[aria-label="稍后处理"]').first(); await snooze.click(); await page.waitForTimeout(500); await page.getByRole('menuitem').filter({hasText:/1 小时后|In 1 hour/}).first().click(); await page.waitForTimeout(1200);
ev.offlineQueue=await page.evaluate(()=>Object.keys(localStorage).filter(k=>k.startsWith('cindy-selfhost-inbox-pending:'+window.__cindyBoot.auth.ownerId+':')).map(k=>JSON.parse(localStorage.getItem(k))));
const header=page.locator('[data-task-inbox-section="snoozed"] > button').first(); if(await header.count()){await header.click(); await page.waitForTimeout(600);} ev.offlineBody=(await page.locator('body').innerText()).slice(-1500); await page.screenshot({path:process.env.OUT+'/offline-snooze.png',fullPage:true});
// The Host page cannot be fetched while the browser is isolated offline; this test
// deliberately keeps the already-loaded page and makes no offline-reload claim.
await ctx.setOffline(false); await page.waitForTimeout(4000); ev.queueAfterOnline=await page.evaluate(()=>Object.keys(localStorage).filter(k=>k.startsWith('cindy-selfhost-inbox-pending:'+window.__cindyBoot.auth.ownerId+':')).length);
await page.reload({waitUntil:'domcontentloaded'}); await page.waitForTimeout(4000); const rows=await page.evaluate(async()=>await window.electronAPI.localDb.sessions.list()); ev.serverTask=rows.find(r=>r.id===id); ev.visibleAfter=(await page.locator('body').innerText()).slice(-1000);
const toggleAfter=page.getByRole('button',{name:/切换到收件箱模式/}).first(); if(await toggleAfter.count()) await toggleAfter.click(); await page.waitForTimeout(900); const introAfter=page.getByRole('button',{name:'开始使用'}); if(await introAfter.count()) await introAfter.click().catch(()=>{}); const snoozedHeader=page.locator('[data-task-inbox-section="snoozed"] > button').first(); if(await snoozedHeader.count()) await snoozedHeader.click(); await page.waitForTimeout(600); const snoozedSection=page.locator('[data-task-inbox-section="snoozed"]'); ev.snoozedVisible=await snoozedSection.getByText('Offline snooze task 8',{exact:true}).count()>0; ev.snoozedSectionText=await snoozedSection.innerText().catch(()=>''); await page.screenshot({path:process.env.OUT+'/offline-snooze-after-reconnect.png',fullPage:true});
ev.passed=Boolean(ev.offlineQueue.length===1&&ev.offlineQueue[0].patch.snoozedUntil&&ev.queueAfterOnline===0&&ev.serverTask?.snoozedUntil&&ev.snoozedVisible);
fs.writeFileSync(process.env.OUT+'/offline-snooze.json',JSON.stringify(ev,null,2)); console.log(JSON.stringify(ev).slice(0,3500)); await browser.close(); if(!ev.passed) process.exitCode=1;
