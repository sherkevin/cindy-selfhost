// The two independently launched clients share only a server account; the worker fixture
// retains its own canonical transcript on disk. No access tokens are written to files.
import assert from 'node:assert/strict';
import {createHash, randomUUID} from 'node:crypto';
import {readFileSync, writeFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import {dirname, join} from 'node:path';
const require=createRequire(import.meta.url), bundle=process.argv[2], root=dirname(bundle);
const stage=process.argv[3], transcriptPath=process.argv[4];
assert(['first','second'].includes(stage));
const {createChatServerClient}=require(bundle);
const {createCompanionMirror}=require(join(root,'mirror.cjs'));
const {readTranscriptPage}=require(join(root,'room.cjs'));
const {deliverDirectRoomMessage,directRoomClientId}=require(join(root,'directRoom.cjs'));
const base=new URL(process.env.CONTINUATION_BASE);
assert.equal(base.hostname,'127.0.0.1');assert.equal(base.protocol,'https:');
let httpRequests=0;
function transport(token) {
  return async(path,method='GET',body,actor)=>{
    const headers={authorization:'Bearer '+token,'content-type':'application/json'};
    if(actor)headers['X-Chat-Actor']=actor;
    const res=await fetch(base.href+path,{method,headers,redirect:'error',body:body===undefined?undefined:JSON.stringify(body)});
    httpRequests++;
    const data=await res.json();
    if(!res.ok)throw Object.assign(new Error(data.error.code),{status:res.status});
    return data;
  };
}
const api=transport(process.env.CONTINUATION_TOKEN), worker=transport(process.env.CONTINUATION_WORKER),
      other=transport(process.env.CONTINUATION_OTHER), client=createChatServerClient(api);
const owner=process.env.CONTINUATION_OWNER;
assert.equal((await api('/me')).actor.id,owner);
const hash=async value=>createHash('sha256').update(value).digest('hex');
let fixture;
if(stage==='first'){
  const bot=await api('/actors','POST',{kind:'bot',name:'Continuation fixture',externalId:randomUUID(),operationId:randomUUID()});
  const group=(await api('/conversations','POST',{kind:'group',name:'Separate fixture',participants:[bot.id],operationId:randomUUID()})).id;
  const room=await client.companionRoom(bot.id,bot.name,hash);
  assert.notEqual(room,group);
  await client.send(group,{text:'Group-only message',clientId:randomUUID(),mentions:{all:false,botIds:[]}});
  fixture={bot,group,room,session:randomUUID(),journal:[]};
}else{
  fixture=JSON.parse(readFileSync(transcriptPath,'utf8'));
  const bots=await api('/actors');
  const bot=bots.find(b=>b.externalId===fixture.bot.externalId);
  assert.deepEqual(bot,fixture.bot);
  assert.equal(await client.companionRoom(bot.id,bot.name,hash),fixture.room);
  const prior=await readTranscriptPage(api,fixture.room,bot.id);
  assert.deepEqual(prior.messages.map(m=>m.text),['First question','First fixture reply']);
  assert.equal((await client.history(fixture.room)).messages.length,2);
}
const {bot,group,room,session,journal}=fixture;
await assert.rejects(other('/conversations/'+room+'/messages'),e=>e.status===403);
await assert.rejects(other('/conversations/'+room+'/search?q=First'),e=>e.status===403);
const prompt=stage==='first'?'First question':'Second question';
const reply=stage==='first'?'First fixture reply':'Second fixture reply';
const turn=await client.send(room,{text:prompt,clientId:randomUUID(),conversationKind:'direct',mentions:{all:false,botIds:[]}});
const jobs=await worker('/conversations/'+room+'/executions');
const queued=jobs.find(j=>j.source_message_id===turn.id);
assert(queued);
const executor='fixture-desktop';
const claim=await worker('/executions/claim','POST',{executorId:executor,executionId:queued.id,operationId:randomUUID(),directRoomVersion:1},bot.id);
assert.equal(claim.execution.id,queued.id);
const job=claim.execution;
const stamp=Math.max(Date.now(),(journal.at(-1)?.createdAt??0)+1);
const clientId=await deliverDirectRoomMessage({api:worker,roomId:room,executionId:job.id,sourceMessageId:turn.id,
  humanActorId:owner,botId:bot.externalId,deliver:async(botId,text,id)=>{
    assert.equal(botId,bot.externalId);assert.equal(text,prompt);
    journal.push({id:randomUUID(),role:'user',clientId:id,createdAt:stamp,content:JSON.stringify({text:prompt}),agentMeta:null});
    journal.push({id:randomUUID(),role:'assistant',clientId:randomUUID(),createdAt:stamp+1,
                  content:JSON.stringify([{type:'text',text:reply}]),agentMeta:null});
    return {ok:true};
  }});
assert.equal(clientId,directRoomClientId(job.id,turn.id));
await worker('/conversations/'+room+'/executions/'+job.id,'POST',{operationId:randomUUID(),action:'complete',executorId:executor,epoch:job.epoch,continueDiscussion:false},bot.id);
function mirror(){
  const local={};const state={bot:()=>local,update(_bot,id,mutate){local.actorId=id;mutate(local);}};
  return createCompanionMirror({api:worker,state,humanActorId:()=>owner,canonicalSession:async()=>session,
    rowsAfter:async(_s,cursor)=>journal.filter(r=>r.createdAt>cursor.createdAt),
    latestRows:async()=>[...journal].reverse()});
}
await mirror().syncBot(bot.externalId,bot.id,bot.name);
await mirror().syncBot(bot.externalId,bot.id,bot.name);
const expected=stage==='first'?[prompt,reply]:['First question','First fixture reply',prompt,reply];
const page=await readTranscriptPage(api,room,bot.id);
assert.deepEqual(page.messages.map(m=>m.text),expected);
assert.equal((await client.history(room)).messages.length,expected.length);
assert.equal((await client.history(group)).messages.length,1);
assert.equal((await worker('/conversations/'+room+'/executions')).length,expected.length/2);
if(stage==='first')writeFileSync(transcriptPath,JSON.stringify(fixture),{mode:0o600});
console.log(JSON.stringify({result:'PASS',stage,httpRequests,timelineMessages:expected.length,groupMessages:1,
  noDuplicateImports:true,accountIsolation:true}));
