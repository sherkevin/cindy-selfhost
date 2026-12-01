import assert from 'node:assert/strict';
import {randomUUID as op} from 'node:crypto';
import {createRequire} from 'node:module';
const {createChatServerClient,chatGroupView}=createRequire(import.meta.url)(process.argv[2]);
const base=new URL(process.env.AINDY_MODE_BASE);
assert.equal(base.hostname,'127.0.0.1');assert.equal(base.protocol,'https:');
const [owner,guest]=JSON.parse(process.env.AINDY_MODE_FIXTURES);
let requests=0;
const api=account=>async(path,method='GET',body,actorId,signal)=>{
 const headers={Authorization:'Bearer '+account.token};
 if(body!==undefined)headers['Content-Type']='application/json';
 if(actorId)headers['X-Chat-Actor']=actorId;
 const r=await fetch(base.href+path,{method,headers,signal,body:body===undefined?undefined:JSON.stringify(body)});
 const data=await r.json();requests++;
 if(!r.ok)throw Object.assign(new Error('HTTP '+r.status+': '+data.error?.code),{status:r.status,code:data.error?.code});
 return data;
};
const a=api(owner),b=api(guest),first=createChatServerClient(a),other=createChatServerClient(b);
const me=await a('/me');
assert.equal(me.capabilities.groupSingleSpeaker,1);
const reg=async name=>(await a('/actors','POST',{operationId:op(),kind:'bot',name,externalId:op()})).id;
const bots=[];for(const name of ['First','Second','Third','Fourth','Fifth','Sixth'])bots.push(await reg(name));
const room=(await a('/conversations','POST',{operationId:op(),kind:'group',name:'Queue fixture',participants:bots})).id;
const path='/conversations/'+room;
const invite=(await a(path+'/invite-links','POST',{operationId:op()})).token;
await other.acceptInvite(invite,op());
const src=await first.send(room,{clientId:op(),text:'Answer in turn, one at a time',mentions:{all:false,botIds:[]}});
// The settings screen resolves the account identity, which adopts `/me`'s queue capability.
await first.groupSettings(room);
assert.equal(first.lifecycleCapabilities().singleSpeaker,true);
const all=async()=> (await a(path+'/executions')).filter(row=>row.source_message_id===src.id);
const queued=async()=> (await all()).filter(row=>row.status==='queued');
const claim=async bot=>(await a('/executions/claim','POST',{operationId:op(),executorId:'fixture-worker'},bot)).execution;
// NO_REPLY is a completion without content: the client must read the step as skipped.
const finish=(work,text)=>a(path+'/executions/'+work.id,'POST',{operationId:op(),executorId:'fixture-worker',epoch:work.epoch,action:'complete',...(text===null?{}:{content:[{type:'text',text}]})},work.bot_id);
const planOf=async client=>{const page=await client.load(room);return {page,plan:page.plans.find(p=>p.kind==='talk')};};
// §4.0: an unaddressed message in an all group opens one queue, and only its head runs.
assert.deepEqual((await queued()).map(row=>row.bot_id),[bots[0]]);
let {page,plan}=await planOf(first);
assert.equal(plan.status,'running');
assert.equal(plan.current_step,0);
// Only the head is dispatched; the rest wait untouched behind it.
assert.deepEqual(plan.steps.map(step=>step.status),['running',...Array(5).fill('pending')]);
// The pinned client shows the queue card and no speaking-mode section for this group.
let view=chatGroupView(page,owner.actorId);
assert.equal(view.plans.length,1);assert.equal(view.plans[0].kind,'talk');
assert.equal(view.plans[0].canManage,true);
for(let i=0;i<5;i++){
  const work=await claim(bots[i]);
  await finish(work,i===2?null:`answer ${i+1}`);
  if(i<4)assert.deepEqual((await queued()).map(row=>row.bot_id),[bots[i+1]]);
}
// Five turns ran by themselves; the sixth waits for the human's 继续 (`waiting`).
assert.deepEqual(await queued(),[]);
({page,plan}=await planOf(other));
assert.equal(plan.status,'waiting');
assert.equal(plan.current_step,4);
assert.deepEqual(plan.steps.map(step=>step.status),['done','done','done','done','done','pending']);
// The client's own follow-up rule: the current step is done and a pending step follows.
view=chatGroupView(page,guest.actorId);
assert.equal(view.plans[0].status,'waiting');
// A plain invitee is neither the creator nor a manager: the card offers them nothing.
assert.equal(view.plans[0].canManage,false);
// The creator presses 继续 through the pinned client; the sixth turn is the only one released.
await first.actPlan(room,plan,{action:'continue'},op());
assert.deepEqual((await queued()).map(row=>row.bot_id),[bots[5]]);
await finish(await claim(bots[5]),'answer 6');
assert.deepEqual(await queued(),[]);
({page,plan}=await planOf(first));
assert.equal(plan.status,'done');
assert.equal(plan.steps.filter(step=>step.status==='done').length,6);
// §4.0: a new question ends a waiting queue instead of stacking another one beside it.
const second=await first.send(room,{clientId:op(),text:'Second question',mentions:{all:false,botIds:[]}});
const secondRuns=async()=> (await a(path+'/executions')).filter(row=>row.source_message_id===second.id);
for(let i=0;i<5;i++)await finish(await claim(bots[i]),`second ${i+1}`);
assert.deepEqual((await secondRuns()).filter(row=>['queued','running'].includes(row.status)),[]);
let pageNow=await first.load(room);
assert.equal(pageNow.plans.find(p=>p.source_message_id===second.id).status,'waiting');
const third=await first.send(room,{clientId:op(),text:'Third question replaces the wait',mentions:{all:false,botIds:[]}});
pageNow=await first.load(room);
assert.equal(pageNow.plans.find(p=>p.source_message_id===second.id).status,'stopped');
assert.equal(pageNow.plans.find(p=>p.source_message_id===third.id).status,'running');
const thirdQueued=(await a(path+'/executions')).filter(row=>row.source_message_id===third.id&&row.status==='queued');
assert.deepEqual(thirdQueued.map(row=>row.bot_id),[bots[0]]);
console.log(JSON.stringify({result:'PASS',upstream:'v0.1.150',httpRequests:requests,accounts:2,companions:6,
  checks:['capability read by the pinned client','unaddressed all-group message opens one talk queue','only the head companion runs',
    'five turns advance by themselves','sixth turn waits for 继续','NO_REPLY is reported as a skipped step',
    'creator continues from the client','plain member sees no management affordance','a new question ends a waiting queue'],
  scope:'original mobile client and projection over real loopback HTTPS/SQLite, synthetic workers, no native GUI or model'}));
