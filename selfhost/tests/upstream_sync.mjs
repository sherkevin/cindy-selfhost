import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
const require = createRequire(import.meta.url);
const {createChatServerClient} = require(process.argv[2]);
const {subscribeChatServer} = require(join(dirname(process.argv[2]), 'subscription.cjs'));
const base = new URL(process.env.AINDY_SYNC_BASE);
assert.equal(base.hostname,'127.0.0.1');
assert.equal(base.protocol,'https:');
const [owner,guest] = JSON.parse(process.env.AINDY_SYNC_FIXTURES);
const requests = [];
const req = account => async (path, method='GET', body, actorId, signal) => {
  const headers={Authorization:'Bearer '+account.token};
  if(body!==undefined) headers['Content-Type']='application/json';
  if(actorId) headers['X-Chat-Actor']=actorId;
  const res=await fetch(base.href+path,{method,headers,signal,body:body===undefined?undefined:JSON.stringify(body)});
  const data=await res.json();
  requests.push(res.status);
  if(!res.ok) throw Object.assign(new Error('HTTP '+res.status+': '+data.error?.code),{status:res.status});
  return data;
};
const ownerReq=req(owner),guestReq=req(guest);
const writer=createChatServerClient(ownerReq),reader=createChatServerClient(guestReq);
const operation=()=>randomUUID();
const sendInput=(text,ids=[])=>({clientId:operation(),text,mentions:{all:false,botIds:ids}});
const denied=e=>[403,404].includes(e.status);
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function until(check,phase,ms=12000){
  const deadline=Date.now()+ms;
  while(Date.now()<deadline){if(check())return;await delay(30);}
  throw new Error('Timeout: '+phase);
}
assert.equal(await writer.me(),owner.actorId);
assert.equal(await reader.me(),guest.actorId);
const bots=[];
for(const name of ['Target engineer','Other engineer'])
  bots.push((await ownerReq('/actors','POST',{operationId:operation(),kind:'bot',name,externalId:operation()})).id);
const makeRoom=async name=>(await ownerReq('/conversations','POST',{operationId:operation(),kind:'group',name,participants:bots})).id;
const room=await makeRoom('Shared group'), privateRoom=await makeRoom('Separate group');
const invite=(await ownerReq('/conversations/'+room+'/invite-links','POST',{operationId:operation()})).token;
const joined=await reader.acceptInvite(invite,operation());
assert.equal(joined.groupId,room);
assert.deepEqual((await reader.list()).map(r=>r.id),[room]);
await assert.rejects(reader.history(privateRoom),denied);
const start=(await reader.groupSettings(room)).snapshot;
let cursor=start.cursor, currentSocket, connections=0, disconnects=0, readyCalls=0;
const frames=[], messageIds=[], scope='conversation:'+room;
let offlineDone;
const offlineGate=new Promise(resolve=>{offlineDone=resolve;});
const stop=subscribeChatServer({
  baseUrl:base.origin,token:async()=>guest.token,current:()=>true,
  socket:url=>{currentSocket=new WebSocket(url);connections++;return currentSocket;},
  ready:async actor=>{assert.equal(actor,guest.actorId);if(++readyCalls>1)await offlineGate;return {scope,cursor};},
  available:()=>{}, unavailable:()=>{disconnects++;},
  receive:frame=>{
    assert.equal(frame.scope,scope);
    assert.equal(frame.subscribedAfter,cursor);
    assert(BigInt(frame.cursor)>BigInt(cursor));
    frames.push({after:frame.subscribedAfter,cursor:frame.cursor});
    cursor=frame.cursor;
    for(const event of frame.changes) if(event.type==='message.created')messageIds.push(event.entityId);
  },changed:()=>{throw new Error('Unexpected reload instead of cursor replay');}
});
try{
  await until(()=>readyCalls===1&&currentSocket.readyState===1,'initial subscription');
  const first=await writer.send(room,sendInput('Online fixture'));
  await until(()=>messageIds.includes(first.id),'online message');
  const onlineCursor=cursor;
  currentSocket.close();
  await until(()=>disconnects>0,'socket disconnected');
  const offline=[];
  for(let i=0;i<3;i++)offline.push((await writer.send(room,sendInput('Offline fixture '+i))).id);
  const foreign=await writer.send(privateRoom,sendInput('Private fixture'));
  offlineDone();
  await until(()=>readyCalls>=2&&offline.every(id=>messageIds.includes(id)),'reconnect and offline replay');
  await delay(450);
  assert(connections>=2);
  assert.deepEqual(messageIds,[first.id,...offline]);
  assert(frames.some(f=>f.after===onlineCursor));
  assert(!messageIds.includes(foreign.id));
  const history=await reader.history(room);
  assert.deepEqual(history.messages.map(m=>m.id),[...offline].reverse().concat(first.id));
  const page={snapshot:(await reader.groupSettings(room)).snapshot,messages:history.messages,before:history.before};
  await reader.markRead(room,page,offline);
  const readSeq=history.messages[0].seq;
  const reopened=createChatServerClient(guestReq);
  assert.equal((await reopened.groupSettings(room)).snapshot.reads.find(r=>r.thread_key==='main').read_seq,readSeq);
  assert.equal((await writer.groupSettings(room)).snapshot.reads.find(r=>r.thread_key==='main'),undefined);
  await reader.markRead(room,page,[first.id]);
  assert.equal((await reader.groupSettings(room)).snapshot.reads.find(r=>r.thread_key==='main').read_seq,readSeq);

  // True queue claim/complete contract; fixture worker, not a real model.
  const input=sendInput('Only the named engineer should respond',[bots[0]]);
  const posted=await writer.send(room,input);
  const repeated=await Promise.all([writer.send(room,input),writer.send(room,input)]);
  assert(repeated.every(m=>m.id===posted.id));
  assert.deepEqual(posted.mentions,[bots[0]]);
  const path='/conversations/'+room;
  const jobs=await ownerReq(path+'/executions');
  assert.equal(jobs.length,1);
  assert.equal(jobs[0].bot_id,bots[0]);
  assert.equal(jobs[0].source_message_id,posted.id);
  await assert.rejects(guestReq('/executions/claim','POST',{operationId:operation(),executorId:'guest-worker'},bots[0]),denied);
  assert.equal((await ownerReq('/executions/claim','POST',{operationId:operation(),executorId:'other-worker'},bots[1])).execution,null);
  const claim={operationId:operation(),executorId:'fixture-worker'};
  const job=(await ownerReq('/executions/claim','POST',claim,bots[0])).execution;
  assert.equal(job.id,jobs[0].id);
  assert.deepEqual((await ownerReq('/executions/claim','POST',claim,bots[0])).execution,job);
  const noSecond=await ownerReq('/executions/claim','POST',{operationId:operation(),executorId:'second-worker'},bots[0]);
  assert.equal(noSecond.execution,null);
  const complete={operationId:operation(),executorId:claim.executorId,epoch:job.epoch,action:'complete',
    content:[{type:'text',text:'Fixture work complete'}],mentions:[]};
  await ownerReq(path+'/executions/'+job.id,'POST',complete,bots[0]);
  await ownerReq(path+'/executions/'+job.id,'POST',complete,bots[0]);
  assert.equal((await ownerReq('/executions/claim','POST',{operationId:operation(),executorId:'second-worker'},bots[0])).execution,null);
  assert.equal((await ownerReq(path+'/executions')).filter(j=>j.status==='completed').length,1);
  const final=await reader.history(room);
  assert.equal(final.messages.filter(m=>m.authorId===bots[0]).length,1);
  assert.equal(final.messages.filter(m=>m.id===posted.id).length,1);
  assert.equal(final.messages.filter(m=>m.authorId===bots[1]).length,0);
  await until(()=>messageIds.includes(posted.id)&&messageIds.includes(final.messages[0].id),'live work result');

  // Revoke membership while connected, then check history + new messages + scope.
  const disconnectedBefore=disconnects;
  await writer.manageGroup(room,owner.actorId,{type:'member',action:'remove',actorId:guest.actorId},operation());
  await until(()=>disconnects>disconnectedBefore,'revoked socket disconnected');
  stop();
  const after=await writer.send(room,sendInput('After guest removal'));
  await assert.rejects(reader.history(room),denied);
  await assert.rejects(reader.message(room,first.id),denied);
  await assert.rejects(reader.message(room,after.id),denied);
  assert(!messageIds.includes(after.id));
  assert.deepEqual(await reader.list(),[]);
  console.log(JSON.stringify({result:'PASS',upstream:'v0.1.150',accounts:2,partners:2,groups:2,
    httpRequests:requests.length,onlineMessages:1,offlineMessagesRecovered:offline.length,
    socketConnections:connections,readCursorPersisted:true,readCursorAccountIsolation:true,
    noDuplicateMessageEvents:true,roomIsolation:true,revokedSocket:true,
    targetedJobCount:1,acceptedCompletionCount:1,otherPartnerExecutions:0,
    fixtureWorker:true,scope:'unmodified mobile client and subscription protocol; synthetic worker, no Android UI or LLM'}));
}finally{offlineDone();stop();}
