// Original-Web delivery review browser acceptance (S07).
// Requires a provisioned launcher with CINDY_WORKTREE_TEST_PAUSE_MS for the
// revocation/token security test, a synthetic delivery from
// task_worktree_web_setup.py, and AUTH cookie files t15-cookie-a/b.txt in
// REAL_E2E_ROOT. The owner reads the real delivery diff/commit, records reject/
// rework/accept including an HTML-looking note, refreshes, and the second account
// is denied. The script exits nonzero on any failure. No model or agent run.
import fs from 'node:fs'; import path from 'node:path'; import { execFileSync } from 'node:child_process';
import { DatabaseSync } from 'node:sqlite';
const ROOT=process.env.REAL_E2E_ROOT, WT=process.env.CINDY_WORKTREE, HOST=process.env.HOST_ORIGIN,
  PROFILE=process.env.PROFILE_DIR, CHROME=process.env.CHROME_BIN;
const EVIDENCE=ROOT; fs.mkdirSync(EVIDENCE,{recursive:true});
const setup=JSON.parse(fs.readFileSync(path.join(EVIDENCE,'worktree-web-setup.json'),'utf8'));
const ROOM=setup.room, DELIVERY=setup.delivery, REPO=setup.repo, HEAD=setup.headCommit;
const cookieA=fs.readFileSync(path.join(EVIDENCE,'t15-cookie-a.txt'),'utf8').trim();
const cookieB=fs.readFileSync(path.join(EVIDENCE,'t15-cookie-b.txt'),'utf8').trim();
const config=JSON.parse(fs.readFileSync(path.join(PROFILE,'config.json'),'utf8'));
const dbFile=config.database;
const {chromium}=await import('file://'+path.join(WT,'node_modules/playwright-core/index.mjs'));
const browser=await chromium.launch({executablePath:CHROME,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
const ev={schemaVersion:1,delivery:DELIVERY,room:ROOM,headCommit:HEAD};
const XSS='<img src=x onerror="window.__worktreeXss=1">';
const dismiss=async(page)=>{for(const text of ['我知道了','开始使用','Got it']){const b=page.getByRole('button',{name:text}).first(); if(await b.count()&&await b.isVisible()) await b.click().catch(()=>{});} await page.waitForTimeout(300);};
async function ownerPage(ctx){
  const page=await ctx.newPage();
  await page.goto(HOST+'/#/bots/groups/'+ROOM,{waitUntil:'domcontentloaded'});
  for(let i=0;i<40;i++){ if(await page.locator('[data-worktree-open]').count()) break; await page.waitForTimeout(500); }
  await dismiss(page);
  return page;
}
async function openDrawer(page){
  await page.locator('[data-worktree-open]').first().click();
  await page.waitForSelector('[data-worktree-drawer]',{timeout:20000});
  await page.waitForSelector('[data-worktree-diff]',{timeout:30000});
}
async function decide(page,decision,note){
  await page.fill('[data-worktree-note]',note);
  await page.locator('[data-worktree-decision="'+decision+'"]').click();
  await page.waitForTimeout(4500);
  return (await page.locator('[data-worktree-reviews]').innerText()).slice(0,2000);
}
try{
  const ctxA=await browser.newContext({viewport:{width:1400,height:950}});
  await ctxA.addCookies([{name:'cindy_host_web',value:cookieA,url:HOST,httpOnly:true,sameSite:'Lax'}]);
  const page=await ownerPage(ctxA);
  ev.ownerViewport=await page.evaluate(()=>location.hash);
  ev.button=await page.locator('[data-worktree-open]').count();
  if(!ev.button) throw new Error('review button missing: '+(await page.locator('body').innerText()).slice(0,600));
  await openDrawer(page);
  const meta=(await page.locator('[data-worktree-meta]').innerText()).slice(0,1000);
  const diff=(await page.locator('[data-worktree-diff]').innerText()).slice(0,4000);
  ev.meta=meta; ev.diffHasDelivered=/delivered-section|Delivered review section/i.test(diff); ev.diffPreview=diff.slice(0,800);
  ev.headShown=meta.includes(HEAD);
  await page.screenshot({path:path.join(EVIDENCE,'t20-01-delivery-diff.png'),fullPage:true});
  const afterReject=await decide(page,'rejected','拒绝：缺少安全影响说明，请补充后再审。'+XSS);
  ev.afterReject=afterReject; ev.rejectedRecorded=/拒绝/.test(afterReject);
  ev.xssExecuted=await page.evaluate(()=>Boolean(window.__worktreeXss)); ev.xssLiteral=afterReject.includes(XSS);
  await page.screenshot({path:path.join(EVIDENCE,'t20-02-review-rejected.png'),fullPage:true});
  const afterRework=await decide(page,'needs_changes','退修：请补充回滚步骤和测试说明。');
  ev.afterRework=afterRework; ev.reworkRecorded=/退修/.test(afterRework);
  const afterAccept=await decide(page,'accepted','通过：变更与说明一致，可以合入。');
  ev.afterAccept=afterAccept; ev.acceptedRecorded=/通过/.test(afterAccept);
  ev.reviewerShown=afterAccept.includes(setup.owner)||afterAccept.includes('Inbox3 owner');
  await page.screenshot({path:path.join(EVIDENCE,'t20-03-accepted.png'),fullPage:true});
  // Reload and read back the persisted reviews and delivery source.
  await page.reload({waitUntil:'domcontentloaded'}); await page.waitForTimeout(2000);
  for(let i=0;i<30;i++){ if(await page.locator('[data-worktree-open]').count()) break; await page.waitForTimeout(500); }
  await dismiss(page); await openDrawer(page);
  const persistedMeta=(await page.locator('[data-worktree-meta]').innerText()).slice(0,1000);
  const persistedReviews=(await page.locator('[data-worktree-reviews]').innerText()).slice(0,2000);
  ev.persisted={meta:persistedMeta,reviews:persistedReviews,allThree:/拒绝/.test(persistedReviews)&&/退修/.test(persistedReviews)&&/通过/.test(persistedReviews),headStill:persistedMeta.includes(HEAD)};
  await page.screenshot({path:path.join(EVIDENCE,'t20-04-persisted-after-refresh.png'),fullPage:true});
  // Real Git and backend state.
  ev.gitLog=execFileSync('git',['-C',REPO,'log','--oneline','--decorate','--all'],{encoding:'utf8'}).slice(0,3000);
  ev.gitShow=execFileSync('git',['-C',REPO,'show','--stat','--oneline',HEAD],{encoding:'utf8'}).slice(0,3000);
  ev.gitDiff=execFileSync('git',['-C',REPO,'diff',setup.baseCommit+'..'+HEAD],{encoding:'utf8'}).slice(0,6000);
  const db=new DatabaseSync(dbFile,{readOnly:true});
  try{ ev.reviewRows=db.prepare('SELECT decision,note,reviewer_id,reviewer_name,reviewer_kind,commit_sha FROM worktree_reviews WHERE delivery=? ORDER BY rowid').all(DELIVERY); }
  finally{db.close();}
  ev.backendIdentities=ev.reviewRows.map(r=>({reviewerId:r.reviewer_id,reviewerName:r.reviewer_name,reviewerKind:r.reviewer_kind,decision:r.decision,head:r.commit_sha===HEAD}));
  // Second account: no delivery entry and the Host action is denied for this room.
  const ctxB=await browser.newContext({viewport:{width:1200,height:820}});
  await ctxB.addCookies([{name:'cindy_host_web',value:cookieB,url:HOST,httpOnly:true,sameSite:'Lax'}]);
  const pageB=await ctxB.newPage();
  await pageB.goto(HOST+'/#/bots/groups/'+ROOM,{waitUntil:'domcontentloaded'}); await pageB.waitForTimeout(3500);
  ev.secondBody=(await pageB.locator('body').innerText()).slice(0,700);
  ev.secondButton=await pageB.locator('[data-worktree-open]').count();
  ev.secondAction=await pageB.evaluate(async ({delivery})=>{const res=await fetch('/selfhost-web/rpc',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({action:'worktreeReview',args:[{delivery,decision:'accepted',note:'unauthorized',expectCommit:'0000000'}]})}); return {status:res.status,body:await res.text()};},{delivery:DELIVERY});
  ev.secondList=await pageB.evaluate(async()=>{const res=await fetch('/selfhost-web/rpc',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({action:'worktreeList',args:[]})}); return await res.json();});
  await pageB.screenshot({path:path.join(EVIDENCE,'t20-05-second-account.png'),fullPage:true});
  ev.passed=Boolean(ev.button&&ev.diffHasDelivered&&ev.headShown&&ev.rejectedRecorded&&ev.reworkRecorded&&ev.acceptedRecorded&&ev.xssExecuted===false&&ev.xssLiteral&&ev.persisted.allThree&&ev.persisted.headStill&&ev.secondButton===0&&ev.secondAction.status===200&&/NOT_FOUND/.test(ev.secondAction.body)&&ev.secondList.items?.length===0);
}catch(e){ev.error=String(e); try{ev.body=(await browser.contexts()[0]?.pages()[0]?.locator('body').innerText()).slice(0,1500);}catch{} ev.passed=false;}
finally{ev.finishedAt=new Date().toISOString(); fs.writeFileSync(path.join(EVIDENCE,'worktree-review-browser.json'),JSON.stringify(ev,null,2)); console.log('WORKTREE-EVIDENCE',JSON.stringify(ev).slice(0,5000)); await browser.close(); process.exit(ev.passed ? 0 : 1);}
