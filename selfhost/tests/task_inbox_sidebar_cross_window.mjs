// Original Web paired-sidebar acceptance: two windows of the same owner see a
// hidden project/main-view change, survive reload, and do not leak to a second
// synthetic account. Environment: START_JSON, STATE_FILE, SECOND_STATE, OUT,
// CINDY_WORKTREE, CHROME_BIN.
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
const WT=process.env.CINDY_WORKTREE, CHROME=process.env.CHROME_BIN;
if(!WT||!CHROME) throw new Error('CINDY_WORKTREE and CHROME_BIN are required');
const start=JSON.parse(fs.readFileSync(process.env.START_JSON,'utf8'));
const {chromium}=await import(pathToFileURL(path.join(WT,'node_modules/playwright-core/index.mjs')).href);
const browser=await chromium.launch({executablePath:CHROME,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
const waitReady=async page=>{await page.goto(start.urls.root,{waitUntil:'domcontentloaded'}); await page.waitForTimeout(4500); for(const t of ['我知道了','开始使用']){const b=page.getByRole('button',{name:t}).first(); if(await b.count()&&await b.isVisible()) await b.click().catch(()=>{});} await page.waitForTimeout(400);};
const snapshot=page=>page.evaluate(()=>({...window.electronAPI.sidebarSettings.loadSnapshot()}));
const out={startedAt:new Date().toISOString()};
try{
 const ctx=await browser.newContext({viewport:{width:1400,height:900},storageState:process.env.STATE_FILE});
 const a=await ctx.newPage(); await waitReady(a); const b=await ctx.newPage(); await waitReady(b);
 const base=await a.evaluate(async()=>{const rows=await window.electronAPI.localDb.sessions.list(); const ghosts=await window.electronAPI.ghosts.listSync(); const list=Array.isArray(ghosts?.ghosts)?ghosts.ghosts:[]; return {projectKey:rows.find(r=>r.projectKey)?.projectKey||null, ghostId:list[0]?.id||list[0]?.ghostId||'d07-main-view-cross-window', ghostIdSource:list[0]?'installed':'fixture'};});
 if(!base.projectKey) throw new Error('fixture project key missing: '+JSON.stringify(base));
 out.base=base; out.bBefore=await snapshot(b);
 out.aHidden=await a.evaluate(async ({projectKey,ghostId})=>{await window.electronAPI.sidebarSettings.setProjectHidden(projectKey,true); await window.electronAPI.sidebarSettings.setMainViewHidden(ghostId,true); return true;},base);
 await b.waitForTimeout(1200); out.bAfterA=await snapshot(b);
 await b.reload({waitUntil:'domcontentloaded'}); await b.waitForTimeout(3500); out.bAfterReload=await snapshot(b);
 await a.reload({waitUntil:'domcontentloaded'}); await a.waitForTimeout(3500); out.aAfterReload=await snapshot(a);
 const files=fs.readdirSync(path.join(process.env.PROFILE_DIR,'original-web/host-profile/owners'),{withFileTypes:true}).filter(e=>e.isDirectory()).map(e=>path.join(process.env.PROFILE_DIR,'original-web/host-profile/owners',e.name,'sidebar-settings.json')).filter(p=>fs.existsSync(p));
 out.disk=files.map(p=>({file:p, value:JSON.parse(fs.readFileSync(p,'utf8'))}));
 const ctx2=await browser.newContext({viewport:{width:1400,height:900},storageState:process.env.SECOND_STATE}); const s=await ctx2.newPage(); await waitReady(s); out.second=await snapshot(s);
 const secondAlbum=out.second.hiddenProjectKeys.includes(base.projectKey)||out.second.hiddenMainViewGhostIds.includes(base.ghostId);
 out.passed=Boolean(out.bAfterA.hiddenProjectKeys.includes(base.projectKey)&&out.bAfterA.hiddenMainViewGhostIds.includes(base.ghostId)&&
   out.bAfterReload.hiddenProjectKeys.includes(base.projectKey)&&out.aAfterReload.hiddenMainViewGhostIds.includes(base.ghostId)&&
   out.disk.some(x=>x.value.hiddenProjectKeys?.includes(base.projectKey)&&x.value.hiddenMainViewGhostIds?.includes(base.ghostId))&&!secondAlbum);
 await a.screenshot({path:path.join(process.env.OUT,'sidebar-cross-window.png'),fullPage:true});
}catch(e){out.error=String(e); out.passed=false;}
fs.writeFileSync(path.join(process.env.OUT,'sidebar-cross-window.json'),JSON.stringify(out,null,2)); console.log(JSON.stringify(out).slice(0,2500)); await browser.close(); if(!out.passed) process.exitCode=1;
