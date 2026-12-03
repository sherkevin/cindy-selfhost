// Browser acceptance for the original-Web task inbox (P07/S02).
//
// Prerequisites: a provisioned preview profile whose launcher is running, a project
// room with at least one bot member, a test SMTP sink used by the normal email login,
// and an empty second synthetic email account. Environment:
//   REAL_E2E_ROOT  evidence directory
//   CINDY_WORKTREE repository root (for playwright-core)
//   HOST_ORIGIN    launcher root, e.g. http://127.0.0.1:44921
//   PROFILE_DIR    preview profile
//   ROOM_ID        project room id
//   ACCOUNT_EMAIL / SECOND_EMAIL  synthetic logins
//   MAIL_FILE      SMTP sink output file (test-only)
//   CHROME_BIN     Chromium headless shell
//   BOT_ID         a bot member of ROOM_ID (organizer for synthetic plans)
// It never calls a model: plans stay proposed, so no execution is started.
import fs from 'node:fs';
import assert from 'node:assert/strict';
import path from 'node:path';
const ROOT=process.env.REAL_E2E_ROOT, WT=process.env.CINDY_WORKTREE, HOST=process.env.HOST_ORIGIN,
  PROFILE=process.env.PROFILE_DIR, ROOM=process.env.ROOM_ID, EMAIL=process.env.ACCOUNT_EMAIL,
  MAIL=process.env.MAIL_FILE, CHROME=process.env.CHROME_BIN, SECOND=process.env.SECOND_EMAIL||'', BOT_ID=process.env.BOT_ID||'', SECOND_EMAIL=SECOND;
const EVIDENCE=path.join(ROOT,'evidence'); fs.mkdirSync(EVIDENCE,{recursive:true});
const {chromium}=await import('file://'+path.join(WT,'node_modules/playwright-core/index.mjs'));
const token=fs.readFileSync(path.join(PROFILE,'original-web/host-profile/host-api-token'),'utf8').trim();
const browser=await chromium.launch({executablePath:CHROME,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
const ev={startedAt:new Date().toISOString(),room:ROOM};
const codeAfter=(offset)=>{try{const t=fs.readFileSync(MAIL,'utf8').slice(offset);return [...t.matchAll(/(\d{6})/g)].at(-1)?.[1]??null;}catch{return null;}};
async function login(page,email,pairBrowser=true){
  if(pairBrowser){
  const pair=await (await fetch(HOST+'/web/pair',{method:'POST',headers:{authorization:'Bearer '+token}})).json();
  await page.goto(HOST+'/#pair='+encodeURIComponent(pair.code),{waitUntil:'domcontentloaded'});
  }
  await page.waitForSelector('[data-testid=login-panel-entry], [data-testid=login-panel-identifier]',{timeout:180000});
  if(await page.locator('[data-testid=login-panel-entry]').count()) await page.click('[data-testid=login-entry-continue]');
  await page.waitForSelector('[data-testid=login-panel-identifier]',{timeout:60000});
  const offset=fs.existsSync(MAIL)?fs.statSync(MAIL).size:0;
  await page.fill('[data-testid=login-panel-identifier] input[type=email]',email);
  await page.click('[data-testid=login-continue-button]');
  for(let i=0;i<20;i++){const agree=page.locator('button').filter({hasText:/^\s*(同意|Agree|Accept)\s*$/}).first();
    if(await agree.count()&&await agree.isVisible()){await agree.click();break;}
    if(await page.locator('[data-testid=login-panel-verification]').count())break; await new Promise(r=>setTimeout(r,300));}
  await page.waitForSelector('[data-testid=login-panel-verification]',{timeout:40000});
  let code=null; for(let i=0;i<300&&!code;i++){code=codeAfter(offset); if(!code) await new Promise(r=>setTimeout(r,100));}
  if(!code) throw new Error('no code');
  await page.fill('[data-testid=login-panel-verification] input',code);
  await page.click('[data-testid=login-panel-verification] button[type=submit]');
  for(let i=0;i<180;i++){try{const u=await page.evaluate(()=>window.__cindyBoot?.auth?.user); if(u) return u.displayName??u.name??u.id;}catch{} await new Promise(r=>setTimeout(r,500));}
  throw new Error('login did not reach renderer');
}
const dismiss=async(page)=>{for(const t of ['我知道了','Got it']){const b=page.locator('button').filter({hasText:t}).first(); if(await b.count()&&await b.isVisible()){await b.click().catch(()=>{});break;}}};
const pending=page=>page.evaluate(()=>Object.keys(localStorage)
  .filter(key=>key.startsWith('cindy-selfhost-inbox-pending:'+window.__cindyBoot.auth.ownerId+':'))
  .map(key=>JSON.parse(localStorage.getItem(key))));
const rows=async(page)=>page.evaluate(async()=>await window.electronAPI.localDb.sessions.list());
try{
  const ctx=await browser.newContext({viewport:{width:1400,height:900}});
  const page=await ctx.newPage();
  ev.user=await login(page,EMAIL);
  await page.waitForTimeout(2000);
  await dismiss(page);
  const snap=await page.evaluate(async id=>await window.electronAPI.maker.getBotGroup(id),ROOM);
  const group=snap?.group||snap;
  const bots=(group?.members||[]).filter(m=>m.kind==='bot'||m.actorKind==='bot');
  ev.members=(group?.members||[]).map(m=>({id:m.actorId||m.id,name:m.name,kind:m.kind,role:m.role}));
  ev.botCount=bots.length;
  const organizer=BOT_ID||bots[0]?.actorId||bots[0]?.id;
  ev.organizer=organizer;
  if(!organizer) throw new Error('no bot member');
  const pre=await page.evaluate(async()=>await window.electronAPI.localDb.sessions.list()).catch(()=>[]);
  ev.reusedExisting=pre.length>=2;
  const sent=[];
  for(let i=0;i<2 && !ev.reusedExisting;i++){
    const r=await page.evaluate(async ({groupId,text,i})=>{
      try{return await window.electronAPI.maker.sendBotGroupMessage({groupId,text,clientId:'inbox-src-'+i+'-'+Date.now(),mentions:{botIds:[]}});}
      catch(e){return {error:String(e)};}},
      {groupId:ROOM,text:'Inbox source message '+(i+1),i});
    sent.push(r);
  }
  ev.sent=sent.map(r=>r?.ok??r?.error??r);
  await page.waitForTimeout(1200);
  const snap2=await page.evaluate(async id=>await window.electronAPI.maker.getBotGroup(id),ROOM);
  const messages=(snap2?.group?.messages||[]).filter(m=>typeof m.content==='string'&&m.content.includes('Inbox source'));
  ev.sourceMessages=messages.map(m=>m.id);
  if(!ev.reusedExisting && messages.length<2) throw new Error('source messages missing');
  for(let i=0;i<2 && !ev.reusedExisting;i++){
    const result=await page.evaluate(async ({groupId,sourceMessageId,organizerId,i})=>{
      try{return await window.electronAPI.maker.createBotGroupPlan({groupId,sourceMessageId,organizerId,
        request:'Inbox synthetic task '+(i+1),steps:[{botId:organizerId,task:'Synthetic step '+(i+1)}]});}
      catch(e){return {error:String(e)};}},
      {groupId:ROOM,sourceMessageId:messages[i].id,organizerId:organizer,i});
    ev['plan'+(i+1)]=result?.plan?.id||result?.error||result;
  }
  await page.reload({waitUntil:'domcontentloaded'});
  await page.waitForTimeout(4500);
  await dismiss(page);
  const list=await rows(page);
  ev.sessions=list.map(s=>({id:s.id,title:s.title,status:s.status,pinnedAt:s.pinnedAt,snoozedUntil:s.snoozedUntil,archivedAt:s.archivedAt}));
  await page.screenshot({path:path.join(EVIDENCE,'inbox-01-list.png'),fullPage:true});
  const toggle=page.locator('[title*="收件箱"], [aria-label*="收件箱"], [title*="Inbox"], [aria-label*="Inbox"]').first();
  ev.toggleCount=await toggle.count();
  if(await toggle.count()){await toggle.click(); await page.waitForTimeout(1500);}
  ev.bodyInbox=(await page.locator('body').innerText()).slice(0,1800);
  await page.screenshot({path:path.join(EVIDENCE,'inbox-02-inbox.png'),fullPage:true});
  const intro=page.getByRole('button',{name:'开始使用'}); if(await intro.count()) await intro.click().catch(()=>{});
  await page.waitForTimeout(800);
  const rowState=(rows)=>rows.map(s=>({id:s.id,title:s.title,status:s.status,pinnedAt:s.pinnedAt,snoozedUntil:s.snoozedUntil,archivedAt:s.archivedAt}));
  const currentRows=await rows(page);
  const id1=(typeof ev.plan1==='string'?'web-plan:'+ROOM+':'+ev.plan1:null)
    || currentRows.find(s=>/(task|step) 1/.test(s.title))?.id;
  const id2=(typeof ev.plan2==='string'?'web-plan:'+ROOM+':'+ev.plan2:null)
    || currentRows.find(s=>/(task|step) 2/.test(s.title))?.id;
  ev.ids=[id1,id2];
  if(!id1||!id2) throw new Error('task rows not found: '+JSON.stringify(currentRows.map(s=>s.title)));
  const row1=page.locator('[data-session-id="'+id1+'"]');
  await row1.hover();
  const complete=row1.locator('[aria-label="完成"]');
  ev.completeButtons=await complete.count();
  if(await complete.count()){
    await complete.first().click();
    await page.waitForTimeout(700);
    const confirm=page.getByRole('button',{name:/^归档$/});
    if(await confirm.count()&&await confirm.first().isVisible()) await confirm.first().click();
    await page.waitForTimeout(1500);
  }
  ev.afterComplete=rowState(await rows(page));
  const row2=page.locator('[data-session-id="'+id2+'"]');
  await row2.hover();
  const snooze=row2.locator('[title="稍后处理"], [aria-label="稍后处理"]').first();
  ev.snoozeButtons=await snooze.count();
  if(await snooze.count()){
    await snooze.click(); await page.waitForTimeout(500);
    const oneHour=page.getByRole('menuitem').filter({hasText:/1 小时后|In 1 hour/}).first();
    if(await oneHour.count()) await oneHour.click();
    else ev.snoozeMenu=await page.locator('[role=menu]').first().innerText().catch(()=>'');
  }
  await page.waitForTimeout(1200);
  // A snoozed row is collapsed under 稍后处理 and the pinned quick row has no
  // snooze action; exercise pin on a separate active inbox row.
  const pinPlan = await page.evaluate(async ({groupId, organizerId}) => {
    const maker = window.electronAPI.maker;
    const text = 'Inbox pin task';
    const sent = await maker.sendBotGroupMessage({groupId, text, clientId:crypto.randomUUID(), mentions:{botIds:[]}});
    if (!sent.ok) throw new Error('pin fixture message failed');
    const group = (await maker.getBotGroup(groupId)).group;
    const source = group.messages.find(m => m.content === text);
    const made = await maker.createBotGroupPlan({groupId, sourceMessageId:source.id, organizerId,
      request:text, steps:[{botId:organizerId,task:text}]});
    if (!made.ok) throw new Error('pin fixture plan failed');
    return made.plan.id;
  }, {groupId:ROOM, organizerId:organizer});
  const idPin = 'web-plan:' + ROOM + ':' + pinPlan;
  ev.pinTaskId = idPin;
  await page.reload({waitUntil:'domcontentloaded'}); await page.waitForTimeout(4500); await dismiss(page);
  const pinRow = page.locator('[data-session-id="'+idPin+'"]').first();
  await pinRow.click({button:'right'}); await page.waitForTimeout(400);
  const pin=page.getByRole('menuitem').filter({hasText:/^置顶$|^Pin/}).first();
  ev.pinItems=await pin.count();
  if(await pin.count()) await pin.click();
  else ev.pinMenu=await page.locator('[role=menu]').first().innerText().catch(()=>'');
  await page.waitForTimeout(1200);
  ev.afterSnoozePin=rowState(await rows(page));
  await page.reload({waitUntil:'domcontentloaded'}); await page.waitForTimeout(4000); await dismiss(page);
  ev.sectionAfterReload=(await page.locator('body').innerText()).slice(0,1400);
  const snoozedHeader=page.locator('[data-task-inbox-section="snoozed"] > button').first();
  if(await snoozedHeader.count()){await snoozedHeader.click(); await page.waitForTimeout(600);}
  ev.snoozedVisibleAfterReload=await page.locator('[data-task-inbox-section="snoozed"]')
    .getByText('Inbox synthetic task 2',{exact:true}).count()>0;
  await page.screenshot({path:path.join(EVIDENCE,'inbox-03-actions.png'),fullPage:true});

  // A second window with the same server session sees the same tasks and state.
  const storage=await ctx.storageState();
  const ctx2=await browser.newContext({storageState:storage,viewport:{width:1400,height:900}});
  const page2=await ctx2.newPage();
  await page2.goto(HOST+'/',{waitUntil:'domcontentloaded'});
  await page2.waitForTimeout(4500);
  ev.secondWindow=rowState(await rows(page2));
  await page2.screenshot({path:path.join(EVIDENCE,'inbox-04-second-window.png'),fullPage:true});
  // Change from the second window: wake the snoozed row with its visible action,
  // then reload the first window and see the server-confirmed state.
  const row2b=page2.locator('[data-session-id="'+id2+'"]');
  if(await row2b.count()){
    await row2b.hover();
    const wake=row2b.locator('[title="立即取回"], [aria-label="立即取回"]').first();
    ev.wakeButtons=await wake.count();
    if(await wake.count()) await wake.click();
  }
  await page2.waitForTimeout(1200);
  ev.secondAfterWake=rowState(await rows(page2));
  await page.reload({waitUntil:'domcontentloaded'}); await page.waitForTimeout(4000);
  ev.firstAfterSecondWindow=rowState(await rows(page));
  await page.screenshot({path:path.join(EVIDENCE,'inbox-05-first-after-second.png'),fullPage:true});

  // Offline: a third synthetic task is completed while the context is offline, then
  // flushed after reconnect; the server must apply it exactly once.
  await page.evaluate(async ({groupId,text})=>await window.electronAPI.maker.sendBotGroupMessage({groupId,text,clientId:'inbox-src-3-'+Date.now(),mentions:{botIds:[]}}),{groupId:ROOM,text:'Inbox source message 3'});
  await page.waitForTimeout(1000);
  const snap3=await page.evaluate(async id=>await window.electronAPI.maker.getBotGroup(id),ROOM);
  const src3=(snap3?.group?.messages||[]).find(m=>typeof m.content==='string'&&m.content.includes('Inbox source message 3'));
  if(src3){
    const plan3=await page.evaluate(async ({groupId,sourceMessageId,organizerId})=>{
      try{return await window.electronAPI.maker.createBotGroupPlan({groupId,sourceMessageId,organizerId,request:'Inbox synthetic task 3',steps:[{botId:organizerId,task:'Synthetic step 3'}]});}
      catch(e){return {error:String(e)};}},{groupId:ROOM,sourceMessageId:src3.id,organizerId:organizer});
    ev.plan3=plan3?.plan?.id||plan3?.error||plan3;
    await page.reload({waitUntil:'domcontentloaded'}); await page.waitForTimeout(4500);
    const r3=page.locator('[data-session-id="web-plan:'+ROOM+':'+(plan3?.plan?.id||'')+'"]');
    if(await r3.count()){
      await ctx.setOffline(true);
      await r3.hover();
      const done3=r3.locator('[aria-label="完成"]');
      if(await done3.count()){
        await done3.first().click(); await page.waitForTimeout(500);
        const c3=page.getByRole('button',{name:/^归档$/}); if(await c3.count()&&await c3.first().isVisible()) await c3.first().click();
      }
      await page.waitForTimeout(1200);
      ev.offlineQueue=await pending(page);
      ev.offlineBody=(await page.locator('body').innerText()).slice(0,900);
      await page.screenshot({path:path.join(EVIDENCE,'inbox-06-offline.png'),fullPage:true});
      await ctx.setOffline(false);
      await page.waitForTimeout(3500);
      ev.queueAfterReconnect=await pending(page);
      await page.reload({waitUntil:'domcontentloaded'}); await page.waitForTimeout(4000);
      ev.afterOfflineFlush=rowState(await rows(page));
      await page.screenshot({path:path.join(EVIDENCE,'inbox-07-after-offline.png'),fullPage:true});
    }
  }

  // The second window changes a proposed plan while the first is offline.
  // All setup and progress use the public project-room commands, without starting a runner.
  const newPlan = async (tab, number) => tab.evaluate(async ({groupId, organizerId, number}) => {
    const maker = window.electronAPI.maker;
    const text = 'Conflict sample ' + number;
    const sent = await maker.sendBotGroupMessage({groupId, text, clientId:crypto.randomUUID(), mentions:{botIds:[]}});
    if (!sent.ok) throw new Error('fixture message failed');
    const group = (await maker.getBotGroup(groupId)).group;
    const source = group.messages.find(m => m.content === text);
    const made = await maker.createBotGroupPlan({groupId, sourceMessageId:source.id, organizerId,
      request:text, steps:[{botId:organizerId,task:text}]});
    if (!made.ok) throw new Error('fixture plan failed');
    return made.plan.id;
  }, {groupId:ROOM, organizerId:organizer, number});
  const plan4 = await newPlan(page2, 4);
  const id4 = 'web-plan:' + ROOM + ':' + plan4;
  const show = async (tab, rowId=id4) => {
    await tab.reload({waitUntil:'domcontentloaded'});
    await tab.locator('[data-session-id="'+rowId+'"]').first().waitFor({timeout:30000});
    await dismiss(tab);
  };
  await Promise.all([show(page),show(page2)]);
  await ctx.setOffline(true);
  const r4 = page.locator('[data-session-id="'+id4+'"]').first();
  await r4.hover();
  await r4.locator('[aria-label="完成"]').click();
  const confirm4=page.getByRole('button',{name:/^归档$/});
  await confirm4.first().click({timeout:5000}).catch(()=>{});
  await page.waitForFunction(()=>Object.keys(localStorage).some(k=>k.startsWith('cindy-selfhost-inbox-pending:')));
  const beforeProgress = (await rows(page2)).find(row=>row.id===id4);
  const change=await page2.evaluate(async ({groupId,planId}) =>
    window.electronAPI.maker.dismissBotGroupPlan({groupId,planId}), {groupId:ROOM,planId:plan4});
  assert.equal(change.ok,true);
  await ctx.setOffline(false);
  await page.waitForFunction(()=>!Object.keys(localStorage).some(k=>k.startsWith('cindy-selfhost-inbox-pending:')));
  const afterProgress=(await rows(page)).find(row=>row.id===id4);
  assert.equal(afterProgress.status,'active');
  assert.equal(afterProgress.planStatus,'dismissed');
  assert.ok(afterProgress.planRevision>beforeProgress.planRevision);
  ev.offlineConflict={before:beforeProgress.planRevision,after:afterProgress.planRevision,
    planStatus:afterProgress.planStatus,inboxStatus:afterProgress.status};
  await Promise.all([show(page),show(page2)]);
  const rowA=page.locator('[data-session-id="'+id4+'"]').first();
  const rowB=page2.locator('[data-session-id="'+id4+'"]').first();
  await Promise.all([rowA.click({button:'right'}),rowB.hover()]);
  await rowB.locator('[aria-label="稍后处理"],[title="稍后处理"]').first().click();
  await Promise.all([
    page.getByRole('menuitem').filter({hasText:/^置顶$|^Pin/}).first().click(),
    page2.getByRole('menuitem').filter({hasText:/1 小时后|In 1 hour/}).first().click()
  ]);
  await page.waitForFunction(async id=>{
    const task=(await window.electronAPI.localDb.sessions.list()).find(row=>row.id===id);
    return task?.pinnedAt && task?.snoozedUntil;
  },id4);
  const concurrentA=(await rows(page)).find(row=>row.id===id4);
  const concurrentB=(await rows(page2)).find(row=>row.id===id4);
  assert.equal(concurrentA.pinnedAt,concurrentB.pinnedAt);
  assert.equal(concurrentA.snoozedUntil,concurrentB.snoozedUntil);
  ev.concurrentWindows={pin:concurrentA.pinnedAt,snooze:concurrentA.snoozedUntil,agreed:true};
  await page.screenshot({path:path.join(EVIDENCE,'inbox-09-concurrent.png')});
  const id5='web-plan:'+ROOM+':'+await newPlan(page2,5);
  await Promise.all([show(page,id5),show(page2,id5)]);
  const conflictA=page.locator('[data-session-id="'+id5+'"]').first();
  const conflictB=page2.locator('[data-session-id="'+id5+'"]').first();
  await Promise.all([conflictA.hover(),conflictB.hover()]);
  await conflictB.locator('[aria-label="稍后处理"],[title="稍后处理"]').first().click();
  await conflictA.locator('[aria-label="完成"]').click();
  await page.getByRole('button',{name:/^归档$/}).first().click({timeout:5000}).catch(()=>{});
  await page.waitForFunction(async id=>(await window.electronAPI.localDb.sessions.list()).find(r=>r.id===id)?.status==='archived',id5);
  await page2.getByRole('menuitem').filter({hasText:/1 小时后|In 1 hour/}).first().click();
  await page2.waitForFunction(async id=>(await window.electronAPI.localDb.sessions.list()).find(r=>r.id===id)?.status==='archived',id5);
  for(const tab of [page,page2]){
    const result=(await rows(tab)).find(r=>r.id===id5);
    assert.equal(result.status,'archived');
    assert.equal(result.snoozedUntil,null);
  }
  ev.overlappingWindows={earlier:'archive',later:'stale snooze',archivePreserved:true,snoozeCleared:true};
  // A second account with no access sees no tasks and no group.
  if(SECOND){
    const previousOwner=await page.evaluate(()=>window.__cindyBoot.auth.ownerId);
    await page.getByRole('button',{name:/更多.*当前用户|More.*current user/i}).first().click();
    await page.getByRole('menuitem',{name:/^设置$|^Settings$/i}).click();
    await page.getByRole('button',{name:/^退出登录$|^Sign out$/i}).click();
    await page.getByRole('button',{name:/^退出$|^Sign out$/i}).last().click();
    const page3=page;
    ev.secondUser=await login(page3,SECOND,false);
    ev.oldAccountKeys=await page3.evaluate(owner=>Object.keys(localStorage)
      .filter(k=>(k.startsWith('cindy-selfhost-inbox-')||k.startsWith('cindy-selfhost-sidebar:')) && k.includes(owner)),previousOwner);
    ev.secondSidebar=(await page3.evaluate(async()=>await window.electronAPI.sidebarSettings.loadSnapshot())).pinnedOrder;
    assert.deepEqual(ev.oldAccountKeys,[]);
    assert.ok(!ev.secondSidebar.some(id=>id.includes('web-plan:')));
    await page3.waitForTimeout(2500);
    ev.secondSessions=rowState(await rows(page3));
    const groupB=await page3.evaluate(async id=>await window.electronAPI.maker.getBotGroup(id),ROOM).catch(()=>null);
    ev.secondGroupOk=Boolean(groupB?.ok);
    await page3.screenshot({path:path.join(EVIDENCE,'inbox-08-second-account.png'),fullPage:true});
  }
  assert.equal(ev.toggleCount,1);
  assert.equal(ev.afterComplete.find(row=>row.id===id1)?.status,'archived');
  assert.ok(ev.afterSnoozePin.find(row=>row.id===ev.pinTaskId)?.pinnedAt);
  assert.ok(ev.afterSnoozePin.find(row=>row.id===id2)?.snoozedUntil);
  assert.equal(ev.snoozedVisibleAfterReload,true);
  assert.deepEqual(ev.secondWindow,ev.afterSnoozePin);
  assert.equal(ev.offlineQueue?.length,1);
  assert.equal(ev.queueAfterReconnect?.length,0);
  assert.equal(ev.afterOfflineFlush.find(row=>row.id===ev.offlineQueue[0].taskId)?.status,'archived');
  if(SECOND){assert.deepEqual(ev.secondSessions,[]);assert.equal(ev.secondGroupOk,false);}
  ev.passed=true;
}catch(e){ev.error=String(e); try{ev.body=(await browser.contexts()[0]?.pages()[0]?.locator('body').innerText())?.slice(0,1800);}catch{} ev.passed=false;}
finally{ev.finishedAt=new Date().toISOString(); fs.writeFileSync(path.join(EVIDENCE,'inbox-journey.json'),JSON.stringify(ev,null,2)); console.log('EVIDENCE',JSON.stringify(ev).slice(0,5000)); await browser.close();if(!ev.passed) process.exitCode=1;}
