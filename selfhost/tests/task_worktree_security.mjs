// S07 security regression: revocation during async show/review, token lifecycle,
// and no private content after revocation. Requires the launcher with a test-only
// CINDY_WORKTREE_TEST_PAUSE_MS, AUTH cookie, and the synthetic delivery.
import fs from 'node:fs'; import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
const ROOT=process.env.EVIDENCE_DIR, PROFILE=process.env.PROFILE_DIR, HOST=process.env.HOST_ORIGIN;
const setup=JSON.parse(fs.readFileSync(path.join(ROOT,'worktree-web-setup.json'),'utf8'));
const DELIVERY=setup.delivery, ROOM=setup.room, HEAD=setup.headCommit;
const cookie='cindy_host_web='+fs.readFileSync(path.join(ROOT,'t15-cookie-a.txt'),'utf8').trim();
const config=JSON.parse(fs.readFileSync(path.join(PROFILE,'config.json'),'utf8'));
const account=JSON.parse(fs.readFileSync(path.join(PROFILE,'account.json'),'utf8'));
const dbFile=config.database; const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const ev={schemaVersion:1,delivery:DELIVERY,room:ROOM};
const rpc=async(action,args=[])=>{const res=await fetch(HOST+'/selfhost-web/rpc',{method:'POST',headers:{'content-type':'application/json',cookie,origin:HOST},body:JSON.stringify({action,args})}); return {status:res.status,body:await res.json().catch(()=>null)};};
const db=()=>new DatabaseSync(dbFile);
function removeMember(){const d=db(); try{d.prepare('DELETE FROM members WHERE room=? AND actor=?').run(ROOM,account.actorId);}finally{d.close();}}
function restoreMember(role){const d=db(); try{d.prepare('INSERT OR IGNORE INTO members(room,actor,role) VALUES(?,?,?)').run(ROOM,account.actorId,role||'owner');}finally{d.close();}}
const reviewCount=()=>{const d=db(); try{return d.prepare('SELECT count(*) AS n FROM worktree_reviews WHERE delivery=?').get(DELIVERY).n;}finally{d.close();}};
try{
  const listed=await rpc('worktreeList'); ev.listBefore=listed.body?.items?.length??0;
  const detail=await rpc('worktreeDetail',[{delivery:DELIVERY}]);
  ev.positiveDetail=Boolean(detail.body?.ok && detail.body?.delivery?.diff?.diff);
  // Revocation during the async show/diff must withhold all content.
  const pendingDetail=rpc('worktreeDetail',[{delivery:DELIVERY}]);
  await sleep(300); removeMember();
  const revokedDetail=await pendingDetail;
  ev.revokedDetail={status:revokedDetail.status,body:revokedDetail.body};
  ev.revokedDetailNoContent=revokedDetail.body?.ok===false && !('delivery' in (revokedDetail.body||{}));
  restoreMember();
  const afterRestore=await rpc('worktreeDetail',[{delivery:DELIVERY}]);
  ev.restoredDetail=Boolean(afterRestore.body?.ok);
  // Revocation during the review wait must not submit a new review.
  const before=reviewCount();
  const pendingReview=rpc('worktreeReview',[{delivery:DELIVERY,decision:'needs_changes',
    note:'撤销权限期间不应提交的审阅',expectCommit:HEAD}]);
  await sleep(300); removeMember();
  const revokedReview=await pendingReview;
  ev.revokedReview={status:revokedReview.status,body:revokedReview.body};
  ev.revokedReviewNoContent=revokedReview.body?.ok===false;
  ev.revokedReviewNotRecorded=reviewCount()===before;
  restoreMember();
  const restoredReview=await rpc('worktreeReview',[{delivery:DELIVERY,decision:'needs_changes',
    note:'恢复权限后的审阅',expectCommit:HEAD}]);
  ev.restoredReview=Boolean(restoredReview.body?.ok);
  ev.restoredReviewRecorded=reviewCount()===before+1;
  // Stale token dir from a dead Host must be removed by the next worktree action.
  const tokenRoot=path.join(PROFILE,'original-web','worktree-tokens');
  const deadDir=path.join(tokenRoot,'999999');
  fs.mkdirSync(deadDir,{recursive:true,mode:0o700});
  fs.writeFileSync(path.join(deadDir,'dead.tmp'),'synthetic-dead-token',{mode:0o600});
  await rpc('worktreeDetail',[{delivery:DELIVERY}]);
  ev.staleTokenRemoved=!fs.existsSync(deadDir);
  // A failed review must clean its transient token file and directory.
  const failedReview=await rpc('worktreeReview',[{delivery:DELIVERY,decision:'accepted',
    note:'应失败并清理临时令牌',expectCommit:'deadbeef'}]);
  ev.failedReview={body:failedReview.body};
  const residue=fs.existsSync(tokenRoot)
    ? fs.readdirSync(tokenRoot,{recursive:true}).filter((name)=>String(name).endsWith('.tmp')) : [];
  ev.tokenResidue=residue;
  ev.noTokenResidue=residue.length===0;
  ev.passed=Boolean(ev.positiveDetail&&ev.revokedDetailNoContent&&ev.restoredDetail
    &&ev.revokedReviewNoContent&&ev.revokedReviewNotRecorded&&ev.restoredReview&&ev.restoredReviewRecorded
    &&ev.staleTokenRemoved&&ev.noTokenResidue);
}catch(error){ev.error=String(error); ev.passed=false;}
finally{fs.writeFileSync(path.join(ROOT,'worktree-security.json'),JSON.stringify(ev,null,2));
  console.log('SECURITY-EVIDENCE',JSON.stringify(ev).slice(0,3500)); process.exit(ev.passed?0:1);}
