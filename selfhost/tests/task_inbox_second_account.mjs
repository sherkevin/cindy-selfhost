// Original Web second-account inbox isolation: a second synthetic account creates
// its own project/task and completes it through the visible inbox; owner cannot read it.
// Environment: START_JSON, STATE_FILE, OUT, CINDY_WORKTREE, CHROME_BIN.
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
const WT=process.env.CINDY_WORKTREE, CHROME=process.env.CHROME_BIN;
if(!WT||!CHROME) throw new Error('CINDY_WORKTREE and CHROME_BIN are required');
const start=JSON.parse(fs.readFileSync(process.env.START_JSON,'utf8'));
const {chromium}=await import(pathToFileURL(path.join(WT,'node_modules/playwright-core/index.mjs')).href);
const browser=await chromium.launch({executablePath:CHROME,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
const ctx=await browser.newContext({viewport:{width:1400,height:900},storageState:process.env.STATE_FILE}); const page=await ctx.newPage(); await page.goto(start.urls.root,{waitUntil:'domcontentloaded'}); await page.waitForTimeout(5000);
for(const t of ['我知道了','开始使用']){const b=page.getByRole('button',{name:t}).first(); if(await b.count()&&await b.isVisible()) await b.click().catch(()=>{});} await page.waitForTimeout(500);
const rpc=async(action,args=[])=>await page.evaluate(async ({action,args})=>{const r=await fetch('/selfhost-web/rpc',{method:'POST',headers:{'content-type':'application/json'},credentials:'same-origin',body:JSON.stringify({action,args})});return await r.json();},{action,args});
const partner=await rpc('createPartner',[{id:'s02-second-bot',name:'S02 Second Partner'}]); const group=await rpc('createGroup',[{operationId:'s02-second-group-'+Date.now(),name:'S02 Second Project',botIds:[partner.partner.id]}]); const sent=await rpc('send',[{groupId:group.groupId,text:'S02 second task v2 source v2',clientId:'s02-second-'+Date.now(),mentions:{botIds:[]}}]); const g=await rpc('group',[group.groupId]); const src=g.group.messages.find(m=>String(m.content).includes('S02 second task v2 source v2')); const plan=await rpc('planCreate',[{groupId:group.groupId,operationId:'s02-second-plan-'+Date.now(),sourceMessageId:src.id,organizerId:partner.partner.id,request:'S02 second task v2',steps:[{botId:partner.partner.id,task:'S02 second step'}]}]);
await page.goto(start.urls.root,{waitUntil:'domcontentloaded'}); await page.waitForTimeout(4500); for(const t of ['我知道了','开始使用']){const b=page.getByRole('button',{name:t}).first(); if(await b.count()&&await b.isVisible()) await b.click().catch(()=>{});} await page.waitForTimeout(500); const toggle=page.getByRole('button',{name:/切换到收件箱模式/}).first(); if(await toggle.count()) await toggle.click(); await page.waitForTimeout(1000); const intro=page.getByRole('button',{name:'开始使用'}); if(await intro.count()) await intro.click().catch(()=>{}); await page.waitForTimeout(500);
const id='web-plan:'+group.groupId+':'+plan.plan.id; const row=page.locator('[data-session-id="'+id+'"]').first(); await row.waitFor({timeout:15000}); await row.hover(); await row.locator('[aria-label="完成"]').click(); await page.waitForTimeout(500); const confirm=page.getByRole('button',{name:/^归档$/}); if(await confirm.count()&&await confirm.first().isVisible()) await confirm.first().click(); await page.waitForTimeout(1800);
const rows=await page.evaluate(async()=>await window.electronAPI.localDb.sessions.list()); const task=rows.find(r=>r.id===id); const out={groupId:group.groupId,planId:plan.plan.id,id,status:task?.status,archivedAt:task?.archivedAt,body:(await page.locator('body').innerText()).slice(-1000)};
let ownerIsolation=null;
if(process.env.OWNER_STATE){
 const ownerCtx=await browser.newContext({storageState:process.env.OWNER_STATE}); const owner=await ownerCtx.newPage(); await owner.goto(start.urls.root,{waitUntil:'domcontentloaded'}); await owner.waitForTimeout(4000);
 ownerIsolation=await owner.evaluate(async ({taskId,groupId})=>{const rows=await window.electronAPI.localDb.sessions.list(); const group=await window.electronAPI.maker.getBotGroup(groupId).catch(()=>null); return {hasSecondTask:rows.some(r=>r.id===taskId),secondGroupOk:Boolean(group?.ok)};},{taskId:id,groupId:group.groupId});
}
out.ownerIsolation=ownerIsolation; out.passed=Boolean(task?.status==='archived'&&ownerIsolation&&!ownerIsolation.hasSecondTask&&!ownerIsolation.secondGroupOk);
fs.writeFileSync(process.env.OUT+'/second-action.json',JSON.stringify(out,null,2)); console.log(JSON.stringify(out)); await page.screenshot({path:process.env.OUT+'/second-action.png',fullPage:true}); await browser.close(); if(!out.passed) process.exitCode=1;
