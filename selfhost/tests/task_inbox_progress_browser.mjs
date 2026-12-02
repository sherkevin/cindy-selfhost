// Browser acceptance for the S02/S09 progress and source-location journey.
// Reuses the original renderer, group plan cards, source ?messageId= jump and plans.comment
// note_message_ids. No model is called: plans stay proposed/running without work, and the
// older-source filler page is inserted directly as synthetic test data.
// Prerequisites: running original-Web launcher, provisioned profile, synthetic email login,
// a bot member (BOT_ID), a second account. Environment: REAL_E2E_ROOT, CINDY_WORKTREE,
// HOST_ORIGIN, PROFILE_DIR, ACCOUNT_EMAIL, SECOND_EMAIL, MAIL_FILE, CHROME_BIN, BOT_ID,
// PYTHON_BIN, LAUNCHER, BACKEND_REPO, SMTP_PORT. It creates two same-name tasks in one room,
// adds one real plan note, an unrelated announcement, an older-source room, verifies pin/
// snooze/archive, the second window, the same-browser account switch and a full restart.
import fs from 'node:fs'; import path from 'node:path'; import { execFileSync } from 'node:child_process';
import { DatabaseSync } from 'node:sqlite';
const ROOT=process.env.REAL_E2E_ROOT, WT=process.env.CINDY_WORKTREE, HOST=process.env.HOST_ORIGIN,
  PROFILE=process.env.PROFILE_DIR, EMAIL=process.env.ACCOUNT_EMAIL, SECOND=process.env.SECOND_EMAIL,
  MAIL=process.env.MAIL_FILE, CHROME=process.env.CHROME_BIN, BOT=process.env.BOT_ID,
  PYTHON=process.env.PYTHON_BIN, LAUNCHER=process.env.LAUNCHER, BACKEND=process.env.BACKEND_REPO,
  SMTP_PORT=process.env.SMTP_PORT||'34029';
const EVIDENCE=ROOT; fs.mkdirSync(EVIDENCE,{recursive:true});
const config=JSON.parse(fs.readFileSync(path.join(PROFILE,'config.json'),'utf8'));
const account=JSON.parse(fs.readFileSync(path.join(PROFILE,'account.json'),'utf8'));
const dbPath=path.join(PROFILE,'data/preview.sqlite');
const chat=`http://127.0.0.1:${config.port}`;
const db=()=>{const d=new DatabaseSync(dbPath); d.exec('PRAGMA busy_timeout=5000'); return d;};
const {chromium}=await import('file://'+path.join(WT,'node_modules/playwright-core/index.mjs'));
const token=fs.readFileSync(path.join(PROFILE,'original-web/host-profile/host-api-token'),'utf8').trim();
const browser=await chromium.launch({executablePath:CHROME,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
const ev={startedAt:new Date().toISOString()};
const codeAfter=(o)=>{try{const t=fs.readFileSync(MAIL,'utf8').slice(o);return [...t.matchAll(/(\d{6})/g)].at(-1)?.[1]??null;}catch{return null;}};
async function login(page,email){
  for(let attempt=0;attempt<3;attempt++){
    await page.goto('about:blank').catch(()=>{});
    const pair=await (await fetch(HOST+'/web/pair',{method:'POST',headers:{authorization:'Bearer '+token}})).json();
    await page.goto(HOST+'/#pair='+encodeURIComponent(pair.code),{waitUntil:'domcontentloaded'});
    await page.waitForSelector('[data-testid=login-panel-entry], [data-testid=login-panel-identifier]',{timeout:180000});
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
async function ensureInbox(page){
  await dismiss(page);
  const body=await page.locator('body').innerText().catch(()=> '');
  const pressed=await page.locator('[data-task-list-mode-toggle][aria-pressed="true"]').count();
  if(!pressed && !/待处理/.test(body)){
    const toggle=page.locator('[data-task-list-mode-toggle]').first();
    if(await toggle.count()) await toggle.click({force:true}).catch(()=>{});
    await page.waitForTimeout(900); await dismiss(page);
  }
}
async function dismiss(page){for(const text of ['我知道了','开始使用','Got it']){const b=page.getByRole('button',{name:text}).first(); if(await b.count()&&await b.isVisible()) await b.click().catch(()=>{});} await page.waitForTimeout(400);}
async function send(page,groupId,text){return page.evaluate(async ({groupId,text})=>await window.electronAPI.maker.sendBotGroupMessage({groupId,text,clientId:'t13b-'+Date.now()+'-'+Math.random(),mentions:{botIds:[]}}),{groupId,text});}
async function createRoom(page,name){return page.evaluate(async ({name})=>{try{return await window.electronAPI.maker.createBotGroup({name,botIds:[]});}catch(e){return {error:String(e)};}},{name});}
async function membership(page,roomId,actorId,action){return page.evaluate(async ({roomId,actorId,action})=>{
  const token=JSON.parse(localStorage.getItem('__noop')||'null');
  return await (await fetch(window.__cindyBoot?.selfhostWeb ? '/selfhost-web/rpc' : '/selfhost-web/rpc',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({action:'manage',args:[{groupId:roomId,operationId:'t13b-'+Date.now(),action:{type:action,actorId}}]})})).json();
},{roomId,actorId,action});}
async function inviteViaHttp(roomId,actorId,action){const res=await fetch(chat+'/v1/conversations/'+roomId+'/members',{method:'POST',headers:{'content-type':'application/json',authorization:'Bearer '+account.token},body:JSON.stringify({operationId:'t13b-'+Date.now()+'-'+Math.random(),actorId,action})}); return res.status;}
async function sourceOf(page,groupId,needle){const snap=await page.evaluate(async id=>await window.electronAPI.maker.getBotGroup(id),groupId); return (snap?.group?.messages||[]).find(m=>typeof m.content==='string'&&m.content.includes(needle));}
async function createPlan(page,groupId,sourceMessageId,request,task){return page.evaluate(async ({groupId,sourceMessageId,organizerId,request,task})=>{try{return await window.electronAPI.maker.createBotGroupPlan({groupId,sourceMessageId,organizerId,request,steps:[{botId:organizerId,task}]});}catch(e){return {error:String(e)};}},{groupId,sourceMessageId,organizerId:BOT,request,task});}
async function comment(page,groupId,planId,text){return page.evaluate(async ({groupId,planId,text})=>await (await fetch('/selfhost-web/rpc',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({action:'planComment',args:[{groupId,planId,text}]})})).json(),{groupId,planId,text});}
async function list(page){return page.evaluate(async()=>await window.electronAPI.localDb.sessions.list());}
const workCount=()=>{const d=db(); try{return d.prepare('SELECT count(*) AS n FROM group_work').get().n;} finally{d.close();}};
function fillers(roomId,count){const d=db(); try{
  const maxSeq=d.prepare('SELECT COALESCE(MAX(seq),0) AS s FROM messages WHERE room=?').get(roomId).s;
  const insert=d.prepare('INSERT INTO messages(room,id,seq,root,body) VALUES(?,?,?,NULL,?)');
  for(let i=0;i<count;i++){const id=crypto.randomUUID(); const seq=maxSeq+1+i;
    const body={author:{kind:'human',name:'Inbox3 owner'},authorId:account.actorId,clientId:'filler-'+i,
      content:[{type:'text',text:'filler-'+i}],createdAt:new Date().toISOString(),deleted:false,id,
      mentions:[],reactions:[],replyCount:0,revision:1,seq:String(seq),threadRootId:null};
    insert.run(roomId,id,seq,JSON.stringify(body));}
  return count;
} finally{d.close();}}
try{
  const ctx=await browser.newContext({viewport:{width:1400,height:900}}); const page=await ctx.newPage();
  const workBefore=workCount(); ev.workBefore=workBefore;
  ev.user=await login(page,EMAIL); await page.waitForTimeout(2500); await dismiss(page);
  // Room C: messages are sent before the bot joins, so no group turn is queued.
  const roomC=await createRoom(page,'Same room C');
  await send(page,roomC.groupId,'Source C-A'); await page.waitForTimeout(500);
  const srcA=await sourceOf(page,roomC.groupId,'Source C-A');
  await send(page,roomC.groupId,'Source C-B'); await page.waitForTimeout(500);
  const srcB=await sourceOf(page,roomC.groupId,'Source C-B');
  await send(page,roomC.groupId,'无关群公告-ANNOUNCE-'+Date.now()); await page.waitForTimeout(500);
  await inviteViaHttp(roomC.groupId,BOT,'invite');
  const planA=await createPlan(page,roomC.groupId,srcA.id,'同群同名任务','同群步骤');
  const planB=await createPlan(page,roomC.groupId,srcB.id,'同群同名任务','同群步骤');
  ev.plans={a:planA?.plan?.id,b:planB?.plan?.id,room:roomC.groupId};
  if(!planA?.plan?.id||!planB?.plan?.id) throw new Error('plans: '+JSON.stringify([planA,planB]));
  {const d=db(); d.prepare("UPDATE group_plans SET status='running', current=0, updated=? WHERE id=?").run(new Date().toISOString(),planA.plan.id); d.close();}
  ev.note=await comment(page,roomC.groupId,planA.plan.id,'NOTE-A 真实计划补充：这一步需要先确认范围');
  // Room D: old source; the bot leaves before the filler page is inserted directly.
  const roomD=await createRoom(page,'Older room D');
  await send(page,roomD.groupId,'OLD-SOURCE-D'); await page.waitForTimeout(400);
  const srcD=await sourceOf(page,roomD.groupId,'OLD-SOURCE-D');
  await inviteViaHttp(roomD.groupId,BOT,'invite');
  const planD=await createPlan(page,roomD.groupId,srcD.id,'旧来源任务','旧来源步骤');
  ev.planD=planD?.plan?.id||planD;
  await inviteViaHttp(roomD.groupId,BOT,'remove'); await page.waitForTimeout(300);
  ev.fillers=fillers(roomD.groupId,101);
  await page.reload({waitUntil:'domcontentloaded'}); await page.waitForTimeout(5000); await ensureInbox(page);
  const rows=await list(page);
  const cRows=rows.filter(r=>r.roomId===roomC.groupId&&r.title==='同群同名任务');
  const dRow=rows.find(r=>r.roomId===roomD.groupId);
  ev.cRows=cRows.map(r=>({id:r.id,preview:r.preview,sourceAvailable:r.sourceAvailable,sourceMessageId:r.sourceMessageId}));
  ev.dRow=dRow?{id:dRow.id,preview:dRow.preview,sourceAvailable:dRow.sourceAvailable}:null;
  const aRow=cRows.find(r=>r.id.endsWith(planA.plan.id)), bRow=cRows.find(r=>r.id.endsWith(planB.plan.id));
  ev.aHasNote=/(NOTE-A|补充\s*1)/.test(aRow?.preview||''); ev.bHasNote=/(NOTE-A|补充\s*1)/.test(bRow?.preview||'');
  ev.neitherHasAnnouncement=!cRows.some(r=>/ANNOUNCE/.test(r.preview||''));
  await page.screenshot({path:path.join(EVIDENCE,'t13b-01-same-room-note.png'),fullPage:true});
  if(!aRow||!bRow) throw new Error('rows missing');
  for(const [row,label] of [[aRow,'A'],[bRow,'B']]){
    await page.locator('[data-session-id="'+row.id+'"]').getByText('同群同名任务',{exact:true}).first().click();
    await page.waitForTimeout(1600);
    ev['hash'+label]=await page.evaluate(()=>location.hash);
    ev['opened'+label]=ev['hash'+label].includes(roomC.groupId)&&ev['hash'+label].includes(row.sourceMessageId);
    await page.goBack({waitUntil:'domcontentloaded'}).catch(()=>{}); await page.waitForTimeout(1200); await dismiss(page);
  }
  let dialogText=''; page.once('dialog',async d=>{dialogText=d.message(); await d.accept();});
  if(dRow){await page.locator('[data-session-id="'+dRow.id+'"]').getByText('旧来源任务',{exact:true}).first().click(); await page.waitForTimeout(1600);
    ev.hashD=await page.evaluate(()=>location.hash); ev.dialogText=dialogText;
    ev.dOpenedWithoutMessage=ev.hashD.includes(roomD.groupId)&&!ev.hashD.includes('messageId');
    await page.screenshot({path:path.join(EVIDENCE,'t13b-02-older-source-fallback.png'),fullPage:true});
    await page.goBack({waitUntil:'domcontentloaded'}).catch(()=>{}); await page.waitForTimeout(1200); await dismiss(page);
  }
  await ensureInbox(page);
  // Visible state actions: pin A, snooze B, archive D.
  await page.locator('[data-session-id="'+aRow.id+'"]').click({button:'right'}); await page.waitForTimeout(400);
  const pin=page.getByRole('menuitem').filter({hasText:/^置顶$|^Pin/}).first(); if(await pin.count()) await pin.click();
  await page.waitForTimeout(800);
  await page.locator('[data-session-id="'+bRow.id+'"]').hover();
  await page.waitForTimeout(300);
  const snooze=page.locator('[data-session-id="'+bRow.id+'"]').locator('[title="稍后处理"], [aria-label="稍后处理"]').first();
  ev.snoozeButtons=await snooze.count();
  if(await snooze.count()){await snooze.click(); await page.waitForTimeout(400); const one=page.getByRole('menuitem').filter({hasText:/1 小时后|In 1 hour/}).first(); ev.snoozeMenuItems=await page.getByRole('menuitem').count(); if(await one.count()) await one.click();}
  await page.waitForTimeout(1000);
  await page.locator('[data-session-id="'+dRow.id+'"]').hover();
  await page.waitForTimeout(300);
  const doneD=page.locator('[data-session-id="'+dRow.id+'"]').locator('[aria-label="完成"]').first();
  ev.doneButtons=await doneD.count();
  if(await doneD.count()){await doneD.click(); await page.waitForTimeout(600); const confirm=page.getByRole('button',{name:/^归档$/}); ev.archiveConfirm=await confirm.count(); if(await confirm.count()&&await confirm.first().isVisible()) await confirm.first().click();}
  await page.waitForTimeout(1200);
  const stateRows=await list(page);
  ev.states={
    a:stateRows.find(r=>r.id===aRow.id)?.pinnedAt||null,
    b:stateRows.find(r=>r.id===bRow.id)?.snoozedUntil||null,
    d:stateRows.find(r=>r.id===dRow.id)?.status||null
  };
  await page.screenshot({path:path.join(EVIDENCE,'t13b-03-states.png'),fullPage:true});
  // A in a second window before switching accounts.
  const aState=await ctx.storageState();
  const ctxA2=await browser.newContext({storageState:aState,viewport:{width:1200,height:800}}); const pageA2=await ctxA2.newPage();
  await pageA2.goto(HOST+'/',{waitUntil:'domcontentloaded'}); await pageA2.waitForTimeout(4500); await dismiss(pageA2);
  const a2rows=await list(pageA2); ev.aSecondWindow=stateRows.filter(r=>r.roomId===roomC.groupId).length;
  await pageA2.screenshot({path:path.join(EVIDENCE,'t13b-04-a-second-window.png'),fullPage:true});
  // Same browser: clear the paired session, then B logs in.
  await page.waitForTimeout(1500); await ctx.clearCookies();
  ev.bUser=await login(page,SECOND); await page.waitForTimeout(3000); await dismiss(page);
  ev.bTasks=(await list(page)).map(r=>({id:r.id,title:r.title}));
  await page.goto(HOST+'/#/bots/groups/'+roomC.groupId,{waitUntil:'domcontentloaded'}); await page.waitForTimeout(2200);
  ev.bGroupBody=(await page.locator('body').innerText()).slice(0,700); ev.bBlocked=/无法加载|不是成员|NOT_MEMBER|失败|错误/i.test(ev.bGroupBody);
  await page.screenshot({path:path.join(EVIDENCE,'t13b-05-account-b.png'),fullPage:true});
  // Restart the launcher, then A logs in again.
  execFileSync(PYTHON,[LAUNCHER,'stop','--profile',PROFILE,'--json'],{env:process.env,timeout:120000});
  execFileSync(PYTHON,[LAUNCHER,'start','--profile',PROFILE,'--repo',WT,'--backend-repo',BACKEND,'--link-harness','--json'],
    {env:{...process.env,OPEN_CINDY_SMTP_HOST:'127.0.0.1',OPEN_CINDY_SMTP_PORT:SMTP_PORT,OPEN_CINDY_SMTP_MODE:'loopback',OPEN_CINDY_SMTP_FROM:EMAIL},timeout:600000});
  const ctx3=await browser.newContext({viewport:{width:1400,height:900}}); const page3=await ctx3.newPage();
  ev.aAfterRestartUser=await login(page3,EMAIL); await page3.waitForTimeout(4500); await dismiss(page3);
  const afterRows=await list(page3);
  const aAfter=afterRows.find(r=>r.id===aRow.id), bAfter=afterRows.find(r=>r.id===bRow.id), dAfter=afterRows.find(r=>r.id===dRow.id);
  ev.afterRestart={aPinned:Boolean(aAfter?.pinnedAt),bSnoozed:Boolean(bAfter?.snoozedUntil),dArchived:dAfter?.status==='archived',aNote:/NOTE-A/.test(aAfter?.preview||''),aPreview:aAfter?.preview};
  if(aAfter){await page3.locator('[data-session-id="'+aAfter.id+'"]').getByText('同群同名任务',{exact:true}).first().click(); await page3.waitForTimeout(2000);
    ev.hashAfterRestart=await page3.evaluate(()=>location.hash); ev.bodyAfterRestart=(await page3.locator('body').innerText()).slice(0,1200);
    ev.sourceAfterRestart=ev.hashAfterRestart.includes(aAfter.sourceMessageId);
    await page3.screenshot({path:path.join(EVIDENCE,'t13b-06-after-restart.png'),fullPage:true});
  }
  ev.workAfterRestart=workCount(); ev.workUnchanged=ev.workAfterRestart===workBefore;
  ev.passed=Boolean(ev.aHasNote&&!ev.bHasNote&&ev.neitherHasAnnouncement&&ev.openedA&&ev.openedB&&ev.dOpenedWithoutMessage&&ev.states?.a&&ev.states?.b&&ev.states?.d==='archived'&&ev.bTasks.length===0&&ev.bBlocked&&ev.afterRestart?.aPinned&&ev.afterRestart?.bSnoozed&&ev.afterRestart?.dArchived&&ev.afterRestart?.aNote&&ev.sourceAfterRestart&&ev.workUnchanged);
}catch(e){ev.error=String(e); try{ev.body=(await browser.contexts()[0]?.pages()[0]?.locator('body').innerText())?.slice(0,1400);}catch{} ev.passed=false;}
finally{ev.finishedAt=new Date().toISOString(); fs.writeFileSync(path.join(EVIDENCE,'t13b-journey.json'),JSON.stringify(ev,null,2)); console.log('T13B-EVIDENCE',JSON.stringify(ev).slice(0,5500)); await browser.close();}

if (!ev.passed) process.exitCode = 1;
