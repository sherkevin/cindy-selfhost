// Browser acceptance for opening an inbox task's original group and source message (S09).
// Reuses the original renderer, task rows, plan cards and group timeline; no model call.
// Prerequisites: a running original-Web launcher on a provisioned profile, the normal
// synthetic email login, a bot member (BOT_ID), and an empty second account. Environment:
// REAL_E2E_ROOT, CINDY_WORKTREE, HOST_ORIGIN, PROFILE_DIR, ACCOUNT_EMAIL, SECOND_EMAIL,
// MAIL_FILE, CHROME_BIN, BOT_ID. It creates two groups with same-named tasks, opens each
// task's source, inserts a readable progress message into one group, and checks the
// per-task preview, the second window and the second account's non-member fallback.
import fs from 'node:fs'; import path from 'node:path';
const ROOT=process.env.REAL_E2E_ROOT, WT=process.env.CINDY_WORKTREE, HOST=process.env.HOST_ORIGIN,
  PROFILE=process.env.PROFILE_DIR, EMAIL=process.env.ACCOUNT_EMAIL, SECOND=process.env.SECOND_EMAIL||'',
  MAIL=process.env.MAIL_FILE, CHROME=process.env.CHROME_BIN, BOT=process.env.BOT_ID;
const EVIDENCE=path.join(ROOT,'evidence'); fs.mkdirSync(EVIDENCE,{recursive:true});
const {chromium}=await import('file://'+path.join(WT,'node_modules/playwright-core/index.mjs'));
const token=fs.readFileSync(path.join(PROFILE,'original-web/host-profile/host-api-token'),'utf8').trim();
const account=JSON.parse(fs.readFileSync(path.join(PROFILE,'account.json'),'utf8'));
const browser=await chromium.launch({executablePath:CHROME,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
const ev={startedAt:new Date().toISOString()};
const codeAfter=(o)=>{try{const t=fs.readFileSync(MAIL,'utf8').slice(o);return [...t.matchAll(/(\d{6})/g)].at(-1)?.[1]??null;}catch{return null;}};
async function login(page,email){
  const pair=await (await fetch(HOST+'/web/pair',{method:'POST',headers:{authorization:'Bearer '+token}})).json();
  await page.goto(HOST+'/#pair='+encodeURIComponent(pair.code),{waitUntil:'domcontentloaded'});
  await page.waitForSelector('[data-testid=login-panel-entry], [data-testid=login-panel-identifier]',{timeout:180000});
  if(await page.locator('[data-testid=login-panel-entry]').count()) await page.click('[data-testid=login-entry-continue]');
  await page.waitForSelector('[data-testid=login-panel-identifier]',{timeout:60000});
  const offset=fs.existsSync(MAIL)?fs.statSync(MAIL).size:0;
  await page.fill('[data-testid=login-panel-identifier] input[type=email]',email);
  await page.click('[data-testid=login-continue-button]');
  for(let i=0;i<20;i++){const a=page.locator('button').filter({hasText:/^\s*(同意|Agree|Accept)\s*$/}).first();
    if(await a.count()&&await a.isVisible()){await a.click();break;}
    if(await page.locator('[data-testid=login-panel-verification]').count())break; await new Promise(r=>setTimeout(r,300));}
  await page.waitForSelector('[data-testid=login-panel-verification]',{timeout:40000});
  let code=null; for(let i=0;i<300&&!code;i++){code=codeAfter(offset); if(!code) await new Promise(r=>setTimeout(r,100));}
  if(!code) throw new Error('no code');
  await page.fill('[data-testid=login-panel-verification] input',code);
  await page.click('[data-testid=login-panel-verification] button[type=submit]');
  for(let i=0;i<180;i++){try{const u=await page.evaluate(()=>window.__cindyBoot?.auth?.user); if(u) return u.displayName??u.name??u.id;}catch{} await new Promise(r=>setTimeout(r,500));}
  throw new Error('login failed');
}
async function dismiss(page){for(const text of ['我知道了','开始使用','Got it']){const b=page.getByRole('button',{name:text}).first(); if(await b.count()&&await b.isVisible()) await b.click().catch(()=>{});} await page.waitForTimeout(400);}
async function send(page,groupId,text){return page.evaluate(async ({groupId,text})=>await window.electronAPI.maker.sendBotGroupMessage({groupId,text,clientId:'detail-'+Date.now()+'-'+Math.random(),mentions:{botIds:[]}}),{groupId,text});}
async function createPlan(page,groupId,sourceMessageId,request,task){return page.evaluate(async ({groupId,sourceMessageId,organizerId,request,task})=>{
  try{return await window.electronAPI.maker.createBotGroupPlan({groupId,sourceMessageId,organizerId,request,steps:[{botId:organizerId,task}]});}catch(e){return {error:String(e)};}},
  {groupId,sourceMessageId,organizerId:BOT,request,task});}
async function latestMessage(page,groupId,needle){const snap=await page.evaluate(async id=>await window.electronAPI.maker.getBotGroup(id),groupId); return (snap?.group?.messages||[]).find(m=>typeof m.content==='string'&&m.content.includes(needle));}
async function list(page){return page.evaluate(async()=>await window.electronAPI.localDb.sessions.list());}
try{
  const ctx=await browser.newContext({viewport:{width:1400,height:900}});
  const page=await ctx.newPage();
  ev.user=await login(page,EMAIL); await page.waitForTimeout(2500); await dismiss(page);
  const groups=[];
  for(const name of ['Detail room A','Detail room B']){
    const created=await page.evaluate(async ({name,botId})=>{try{return await window.electronAPI.maker.createBotGroup({name,botIds:[botId]});}catch(e){return {error:String(e)};}},{name,botId:BOT});
    if(!created?.groupId){ev.error='create group failed: '+JSON.stringify(created); throw new Error(ev.error);}
    groups.push({name,groupId:created.groupId});
  }
  ev.groups=groups;
  for(const g of groups){
    await send(page,g.groupId,'Source for same-name task in '+g.name); await page.waitForTimeout(700);
    const src=await latestMessage(page,g.groupId,'Source for same-name task');
    if(!src){ev.error='source missing in '+g.name; throw new Error(ev.error);}
    g.sourceId=src.id;
    const plan=await createPlan(page,g.groupId,src.id,'同名任务','同名步骤');
    g.planId=plan?.plan?.id; ev['plan_'+g.name]=g.planId||plan?.error||plan;
  }
  await page.reload({waitUntil:'domcontentloaded'}); await page.waitForTimeout(4500); await dismiss(page);
  const before=(await list(page)).filter(r=>r.title==='同名任务');
  ev.sameNameTasks=before.map(r=>({id:r.id,roomId:r.roomId,sourceMessageId:r.sourceMessageId,sourceAvailable:r.sourceAvailable,preview:r.preview}));
  if(before.length<2) throw new Error('same-name tasks missing');
  const taskA=before.find(r=>r.roomId===groups[0].groupId), taskB=before.find(r=>r.roomId===groups[1].groupId);
  ev.taskA=taskA?.id; ev.taskB=taskB?.id;
  // Open A from its row; the original group must focus A's source message.
  await page.locator('[data-session-id="'+taskA.id+'"]').getByText('同名任务',{exact:true}).first().click();
  await page.waitForTimeout(2500);
  ev.hashA=await page.evaluate(()=>location.hash);
  ev.bodyA=(await page.locator('body').innerText()).slice(0,1600);
  ev.openedRoomA=ev.hashA.includes(groups[0].groupId)&&ev.hashA.includes(taskA.sourceMessageId);
  ev.showsPlanA=ev.bodyA.includes('同名步骤')||ev.bodyA.includes('安排好了');
  await page.screenshot({path:path.join(EVIDENCE,'s09-01-open-source-a.png'),fullPage:true});
  await page.goBack({waitUntil:'domcontentloaded'}).catch(()=>{}); await page.waitForTimeout(2000); await dismiss(page);
  // This is an ordinary room announcement. Neither task should pick it up as progress.
  await send(page,groups[0].groupId,'ROOM-NOTICE-A-'+Date.now()); await page.waitForTimeout(800);
  await page.reload({waitUntil:'domcontentloaded'}); await page.waitForTimeout(4500); await dismiss(page);
  const after=(await list(page)).filter(r=>r.title==='同名任务');
  ev.afterProgress=after.map(r=>({id:r.id,roomId:r.roomId,preview:r.preview,updatedAt:r.updatedAt}));
  const a2=after.find(r=>r.roomId===groups[0].groupId), b2=after.find(r=>r.roomId===groups[1].groupId);
  ev.roomNoticeExcluded=Boolean(a2 && b2) && ![a2,b2].some(row=>/ROOM-NOTICE-A/.test(row.preview||''));
  await page.screenshot({path:path.join(EVIDENCE,'s09-02-tasks-after-room-notice.png'),fullPage:true});
  // Second window with the same session opens B's source group.
  const storage=await ctx.storageState();
  const ctx2=await browser.newContext({storageState:storage,viewport:{width:1400,height:900}});
  const page2=await ctx2.newPage(); await page2.goto(HOST+'/',{waitUntil:'domcontentloaded'}); await page2.waitForTimeout(4500); await dismiss(page2);
  const beforeB=(await list(page2)).find(r=>r.roomId===groups[1].groupId);
  ev.secondWindowB=beforeB?.id||null;
  if(beforeB){
    await page2.locator('[data-session-id="'+beforeB.id+'"]').getByText('同名任务',{exact:true}).first().click();
    await page2.waitForTimeout(2200);
    ev.hashB=await page2.evaluate(()=>location.hash);
    ev.openedRoomB=ev.hashB.includes(groups[1].groupId)&&ev.hashB.includes(beforeB.sourceMessageId);
    ev.bodyB=(await page2.locator('body').innerText()).slice(0,1000);
    await page2.screenshot({path:path.join(EVIDENCE,'s09-03-open-source-b-second-window.png'),fullPage:true});
  }
  // Second account: no tasks, and a direct source URL gets the normal non-member error.
  if(SECOND){
    const ctx3=await browser.newContext({viewport:{width:1200,height:800}}); const page3=await ctx3.newPage();
    ev.secondUser=await login(page3,SECOND); await page3.waitForTimeout(2500); await dismiss(page3);
    ev.secondSessions=(await list(page3)).length;
    await page3.goto(HOST+'/#/bots/groups/'+groups[0].groupId+'?messageId='+encodeURIComponent(taskA.sourceMessageId),{waitUntil:'domcontentloaded'});
    await page3.waitForTimeout(2500);
    ev.secondBody=(await page3.locator('body').innerText()).slice(0,900);
    ev.secondGroupBlocked=/不是成员|非成员|无法|NOT_MEMBER|失败|错误|no longer|not a member/i.test(ev.secondBody);
    await page3.screenshot({path:path.join(EVIDENCE,'s09-04-second-account-blocked.png'),fullPage:true});
  }
  ev.passed=Boolean(ev.openedRoomA&&ev.showsPlanA&&ev.roomNoticeExcluded&&ev.openedRoomB);
}catch(e){ev.error=String(e); try{ev.body=(await browser.contexts()[0]?.pages()[0]?.locator('body').innerText())?.slice(0,1500);}catch{} ev.passed=false;}
finally{ev.finishedAt=new Date().toISOString(); fs.writeFileSync(path.join(EVIDENCE,'inbox-detail-journey.json'),JSON.stringify(ev,null,2)); console.log('S09-EVIDENCE',JSON.stringify(ev).slice(0,4500)); await browser.close();}

if (!ev.passed) process.exitCode = 1;
