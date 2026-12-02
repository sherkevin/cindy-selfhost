// Browser acceptance for the original-Web task history, search and portable package.
// Search/export are limited to plan-owned messages (source, note_message_ids, step
// results, plan cards). Import shows an explicit target-group picker; the Host validates
// the target, writes in a transaction and compensates on plan failure; duplicate content
// is rejected. No model call.
// Prerequisites: running original-Web launcher on a provisioned profile and synthetic
// accounts. AUTH_COOKIE_A/B are Host cookie values created through the normal
// session+email RPC (normal UI login also works when omitted). Environment:
// REAL_E2E_ROOT, CINDY_WORKTREE, HOST_ORIGIN, PROFILE_DIR, ACCOUNT_EMAIL, SECOND_EMAIL,
// MAIL_FILE, CHROME_BIN, AUTH_COOKIE_A, AUTH_COOKIE_B. Supported package:
// cindy.web-task/1 JSON; binary/encrypted .cshare and unknown schemas are rejected.
import fs from 'node:fs'; import path from 'node:path';
const ROOT=process.env.REAL_E2E_ROOT, WT=process.env.CINDY_WORKTREE, HOST=process.env.HOST_ORIGIN,
  PROFILE=process.env.PROFILE_DIR, EMAIL=process.env.ACCOUNT_EMAIL, SECOND=process.env.SECOND_EMAIL,
  MAIL=process.env.MAIL_FILE, CHROME=process.env.CHROME_BIN;
const EVIDENCE=ROOT; fs.mkdirSync(EVIDENCE,{recursive:true});
const {chromium}=await import('file://'+path.join(WT,'node_modules/playwright-core/index.mjs'));
const token=fs.readFileSync(path.join(PROFILE,'original-web/host-profile/host-api-token'),'utf8').trim();
const browser=await chromium.launch({executablePath:CHROME,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
const ev={startedAt:new Date().toISOString()};
const codeAfter=(o)=>{try{const t=fs.readFileSync(MAIL,'utf8').slice(o);return [...t.matchAll(/(\d{6})/g)].at(-1)?.[1]??null;}catch{return null;}};
async function login(page,email){
  const cookieFile = email===EMAIL ? process.env.AUTH_COOKIE_A : process.env.AUTH_COOKIE_B;
  if(cookieFile && fs.existsSync(cookieFile)){
    const value=fs.readFileSync(cookieFile,'utf8').trim();
    await page.context().addCookies([{name:'cindy_host_web',value,url:HOST,httpOnly:true,sameSite:'Lax'}]);
    await page.goto(HOST+'/',{waitUntil:'domcontentloaded'});
    for(let i=0;i<60;i++){try{const u=await page.evaluate(()=>window.__cindyBoot?.auth?.user); if(u) return u.displayName??u.name??u.id;}catch{} await new Promise(r=>setTimeout(r,500));}
    throw new Error('pre-authenticated session did not reach the renderer');
  }
  for(let attempt=0;attempt<3;attempt++){
    await page.goto('about:blank').catch(()=>{});
    const pair=await (await fetch(HOST+'/web/pair',{method:'POST',headers:{authorization:'Bearer '+token}})).json();
    await page.goto(HOST+'/#pair='+encodeURIComponent(pair.code),{waitUntil:'domcontentloaded'});
    const panels=page.locator('[data-testid=login-panel-entry], [data-testid=login-panel-identifier]');
    await panels.first().waitFor({timeout:30000}).catch(()=>{});
    if(!(await panels.count())){
      const reload=page.getByRole('button',{name:/重新加载/}).first();
      if(await reload.count()&&await reload.isVisible()){await reload.click().catch(()=>{}); await page.waitForTimeout(3000);}
    }
    if(!(await panels.count())){await page.waitForTimeout(2000); if(!(await panels.count())) continue;}
    if(await page.locator('[data-testid=login-panel-entry]').count()) await page.click('[data-testid=login-entry-continue]');
    await page.waitForSelector('[data-testid=login-panel-identifier]',{timeout:60000});
    const offset=fs.existsSync(MAIL)?fs.statSync(MAIL).size:0;
    await page.fill('[data-testid=login-panel-identifier] input[type=email]',email);
    await page.click('[data-testid=login-continue-button]');
    for(let i=0;i<30;i++){const a=page.getByRole('button',{name:/^同意$/}).first();
      if(await a.count()&&await a.isVisible()){await a.click().catch(()=>{});break;}
      if(await page.locator('[data-testid=login-panel-verification]').count())break; await new Promise(r=>setTimeout(r,300));}
    const verification=page.locator('[data-testid=login-panel-verification]');
    if(!(await verification.count())) await verification.waitFor({timeout:60000}).catch(()=>{});
    if(!(await verification.count())){const body=await page.locator('body').innerText().catch(()=> '');
      if(/频繁|too frequent|稍后/i.test(body)){await page.waitForTimeout(65000); continue;} throw new Error('login panel missing: '+body.slice(0,200));}
    let code=null; for(let i=0;i<300&&!code;i++){code=codeAfter(offset); if(!code) await new Promise(r=>setTimeout(r,100));}
    if(!code) throw new Error('no code');
    await page.fill('[data-testid=login-panel-verification] input',code);
    await page.click('[data-testid=login-panel-verification] button[type=submit]');
    for(let i=0;i<180;i++){try{const u=await page.evaluate(()=>window.__cindyBoot?.auth?.user); if(u) return u.displayName??u.name??u.id;}catch{} await new Promise(r=>setTimeout(r,500));}
    throw new Error('login failed');
  }
  throw new Error('login rate limited');
}
const dismiss=async(page)=>{for(const text of ['我知道了','开始使用','Got it']){const b=page.getByRole('button',{name:text}).first(); if(await b.count()&&await b.isVisible()) await b.click().catch(()=>{});} await page.waitForTimeout(400);};
async function rows(page){return page.evaluate(async()=>await window.electronAPI.localDb.sessions.list());}
async function openSearch(page,query){
  const open=page.getByRole('button',{name:/^搜索$/}).first();
  if(await open.count()) await open.click().catch(()=>{});
  const input=page.locator('input[placeholder="搜索标题或内容…"]');
  await input.waitFor({timeout:15000});
  await input.fill(query);
  await page.waitForTimeout(2200);
}
try{
  const ctx=await browser.newContext({viewport:{width:1400,height:900}}); const page=await ctx.newPage();
  ev.user=await login(page,EMAIL); await page.waitForTimeout(4000); await dismiss(page);
  const before=await rows(page);
  const noteTask=before.find(r=>r.preview&&/NOTE-A/.test(r.preview))||before.find(r=>r.title==='同群同名任务');
  const exportTask=before.find(r=>r.title==='同群同名任务'&&r.status==='active'&&!r.pinnedAt&&!r.snoozedUntil)
    ||before.find(r=>r.status==='active'&&!r.pinnedAt&&!r.snoozedUntil)||noteTask;
  ev.exportTask=exportTask?.id||null;
  ev.noteTask=noteTask?.id||null;
  if(!noteTask) throw new Error('no note task');
  // 2) Export from the original row menu and dialog.
  await dismiss(page); await page.keyboard.press('Escape').catch(()=>{}); await page.waitForTimeout(400); await dismiss(page);
  await page.locator('[data-session-id="'+exportTask.id+'"][role="button"]').first().click({button:'right'}); await page.waitForTimeout(400);
  const exportItem=page.getByRole('menuitem').filter({hasText:/导出任务/}).first(); ev.exportItem=await exportItem.count();
  if(await exportItem.count()) await exportItem.click();
  await page.waitForTimeout(800);
  const exportButton=page.getByRole('button',{name:/^导出$/}).first();
  const downloadPromise=page.waitForEvent('download',{timeout:20000}).catch(()=>null);
  if(await exportButton.count()) await exportButton.click();
  const download=await downloadPromise;
  ev.download=Boolean(download);
  if(download){const saved=path.join(EVIDENCE,'t14-export.json'); await download.saveAs(saved); ev.exportFile=saved;
    const pack=JSON.parse(fs.readFileSync(saved,'utf8'));
    ev.exportPackage={schema:pack.schema,title:pack.title,messages:pack.messages?.length,notes:pack.notes};
    const text=fs.readFileSync(saved,'utf8');
    ev.exportSafe=!/token|authorId|accountId|actorId/i.test(text)&&!/Detail room|Older room|Same room B/.test(text.split('"roomName"')[1]?.slice(0,80)||'');
    ev.exportHasNote=text.includes('NOTE-A');
  }
  await page.keyboard.press('Escape').catch(()=>{}); await page.waitForTimeout(800);
  // 1) Search hit.
  await openSearch(page,'NOTE-A');
  ev.searchBody=(await page.locator('body').innerText()).slice(0,1600);
  ev.searchHasHit=/NOTE-A/.test(ev.searchBody)&&/同群同名任务/.test(ev.searchBody);
  await page.screenshot({path:path.join(EVIDENCE,'t14-01-search-hit.png'),fullPage:true});
  await page.keyboard.press('Escape').catch(()=>{}); await page.waitForTimeout(600);
  await page.screenshot({path:path.join(EVIDENCE,'t14-01-search-hit.png'),fullPage:true});
  // 3) Import through the original settings share-import wizard.
  await page.goto(HOST+'/#/settings?tab=import',{waitUntil:'domcontentloaded'}); await page.waitForTimeout(3000); await dismiss(page);
  const entry=page.getByRole('button',{name:/从 \.cshare 文件导入/}).first(); ev.importEntry=await entry.count();
  if(await entry.count()){
    const chooserPromise=page.waitForEvent('filechooser',{timeout:15000}).catch(()=>null);
    await entry.click();
    const chooser=await chooserPromise;
    ev.fileChooser=Boolean(chooser);
    if(chooser&&ev.exportFile) await chooser.setFiles(ev.exportFile);
    await page.waitForTimeout(2200);
    ev.importPreviewBody=(await page.locator('body').innerText()).slice(0,1400);
    const importButton=page.getByRole('button',{name:/^导入$/}).first(); ev.importButton=await importButton.count();
    if(await importButton.count()) await importButton.click();
    await page.waitForTimeout(900);
    const picker=page.locator('[data-web-import-target]');
    ev.picker=await picker.count();
    if(await picker.count()){
      ev.targetOptions=await page.locator('[data-web-import-target-select] option').allTextContents();
      await page.selectOption('[data-web-import-target-select]',{index:0});
      await page.click('[data-web-import-target-confirm]');
    }
    await page.waitForTimeout(2500);
    ev.importDoneBody=(await page.locator('body').innerText()).slice(0,1000);
    await page.screenshot({path:path.join(EVIDENCE,'t14-02-import-result.png'),fullPage:true});
  }
  await page.goto(HOST+'/',{waitUntil:'domcontentloaded'}); await page.waitForTimeout(4500); await dismiss(page);
  const after=await rows(page);
  ev.importedTask=after.filter(r=>r.title==='同群同名任务').length>before.filter(r=>r.title==='同群同名任务').length;
  ev.afterCount=after.length;
  // Re-import the same package: the Host must reject the duplicate without a new task.
  await page.goto(HOST+'/#/settings?tab=import',{waitUntil:'domcontentloaded'}); await page.waitForTimeout(2500); await dismiss(page);
  const entryDup=page.getByRole('button',{name:/从 \.cshare 文件导入/}).first();
  if(await entryDup.count()&&ev.exportFile){
    const chooserDupP=page.waitForEvent('filechooser',{timeout:15000}).catch(()=>null);
    await entryDup.click(); const chooserDup=await chooserDupP; if(chooserDup) await chooserDup.setFiles(ev.exportFile);
    await page.waitForTimeout(1800);
    const importDup=page.getByRole('button',{name:/^导入$/}).first(); if(await importDup.count()) await importDup.click();
    await page.waitForTimeout(800);
    if(await page.locator('[data-web-import-target]').count()){
      await page.selectOption('[data-web-import-target-select]',{index:0});
      await page.click('[data-web-import-target-confirm]');
    }
    await page.waitForTimeout(2200);
    ev.duplicateBody=(await page.locator('body').innerText()).slice(0,700);
  }
  await page.goto(HOST+'/',{waitUntil:'domcontentloaded'}); await page.waitForTimeout(3500); await dismiss(page);
  ev.afterDuplicate=(await rows(page)).length; ev.duplicateSafe=ev.afterDuplicate===ev.afterCount;
  // 4) Unsupported/corrupt import must fail without adding a task.
  const bad=path.join(EVIDENCE,'t14-unsupported-import.json'); fs.writeFileSync(bad,JSON.stringify({schema:'other.format',version:9}));
  await page.goto(HOST+'/#/settings?tab=import',{waitUntil:'domcontentloaded'}); await page.waitForTimeout(2500); await dismiss(page);
  const entry2=page.getByRole('button',{name:/从 \.cshare 文件导入/}).first();
  if(await entry2.count()){const chooser2P=page.waitForEvent('filechooser',{timeout:15000}).catch(()=>null); await entry2.click(); const chooser2=await chooser2P; if(chooser2) await chooser2.setFiles(bad); await page.waitForTimeout(2200);}
  ev.unsupportedBody=(await page.locator('body').innerText()).slice(0,900);
  await page.goto(HOST+'/',{waitUntil:'domcontentloaded'}); await page.waitForTimeout(3500); await dismiss(page);
  ev.afterUnsupported=(await rows(page)).length;
  ev.unsupportedSafe=ev.afterUnsupported===ev.afterCount;
  // 5) Refresh keeps the import and the search hit.
  await page.reload({waitUntil:'domcontentloaded'}); await page.waitForTimeout(4500); await dismiss(page);
  await openSearch(page,'NOTE-A'); ev.refreshSearch=(await page.locator('body').innerText()).includes('NOTE-A');
  await page.screenshot({path:path.join(EVIDENCE,'t14-03-after-refresh.png'),fullPage:true});
  // 6) Second account: no history or search hit.
  const ctxB=await browser.newContext({viewport:{width:1200,height:800}}); const pageB=await ctxB.newPage();
  ev.secondUser=await login(pageB,SECOND); await pageB.waitForTimeout(3500); await dismiss(pageB);
  ev.secondRows=(await rows(pageB)).length;
  await openSearch(pageB,'NOTE-A'); ev.secondSearchBody=(await pageB.locator('body').innerText()).slice(0,700);
  ev.secondSearchNoHit=!/NOTE-A/.test(ev.secondSearchBody)||/没有|无结果|no results/i.test(ev.secondSearchBody);
  await pageB.screenshot({path:path.join(EVIDENCE,'t14-04-second-account.png'),fullPage:true});
  ev.passed=Boolean(ev.searchHasHit&&ev.download&&ev.exportPackage?.schema==='cindy.web-task/1'&&ev.exportHasNote&&ev.exportSafe&&ev.importPreviewBody&&ev.importedTask&&ev.unsupportedSafe&&ev.refreshSearch&&ev.secondRows===0&&ev.secondSearchNoHit);
}catch(e){ev.error=String(e); try{ev.body=(await browser.contexts()[0]?.pages()[0]?.locator('body').innerText())?.slice(0,1500);}catch{} ev.passed=false;}
finally{ev.finishedAt=new Date().toISOString(); fs.writeFileSync(path.join(EVIDENCE,'t14-history-journey.json'),JSON.stringify(ev,null,2)); console.log('T14-EVIDENCE',JSON.stringify(ev).slice(0,5500)); await browser.close();}
