// Use original mobile and desktop modules with an isolated in-memory model transcript.
import assert from 'node:assert/strict';
import { createHash, randomUUID } from 'node:crypto';
import { createRequire } from 'node:module';
import { dirname,join } from 'node:path';
const require = createRequire(import.meta.url), bundle = process.argv[2], folder = dirname(bundle);
const {createChatServerClient} = require(bundle);
const {createCompanionMirror} = require(join(folder,'mirror.cjs'));
const {readTranscriptPage,searchCompanionRooms} = require(join(folder,'room.cjs'));
const {deliverDirectRoomMessage,directRoomClientId} = require(join(folder,'directRoom.cjs'));
const base = new URL(process.env.MOBILE_TEST_BASE);
assert.equal(base.protocol,'https:');
assert.equal(base.hostname,'127.0.0.1');
const owner = process.env.MOBILE_TEST_OWNER;
function transport(token) {
  return async (path,method='GET',body,actor) => {
    const headers = {authorization:'Bearer '+token,'content-type':'application/json'};
    if (actor) headers['X-Chat-Actor'] = actor;
    const response = await fetch(base.href+path,{method,headers,redirect:'error',body:body && JSON.stringify(body)});
    const data = await response.json();
    if (!response.ok) throw Object.assign(new Error(data.error.code),{status:response.status,code:data.error.code});
    return data;
  };
}
const api = transport(process.env.MOBILE_TEST_TOKEN), other = transport(process.env.MOBILE_TEST_OTHER);
const first = createChatServerClient(api),second = createChatServerClient(api);
const profile = await api('/actors','POST',{kind:'bot',name:'Review engineer',externalId:randomUUID(),operationId:randomUUID()});
const hash = async value => createHash('sha256').update(value).digest('hex');
const group = (await api('/conversations','POST',{kind:'group',name:'Work group',participants:[profile.id],operationId:randomUUID()})).id;
const room = await first.companionRoom(profile.id,profile.name,hash);
assert.equal(await second.companionRoom(profile.id,profile.name,hash),room);
assert.notEqual(group,room);
assert.equal((await api('/conversations/'+room+'/snapshot')).room.kind,'direct');
const notAllowed = e => e.status === 403;
await assert.rejects(other('/conversations/'+room+'/messages'),notAllowed);
await assert.rejects(api('/conversations/'+room+'/members','POST',{actorId:profile.id,action:'remove',operationId:randomUUID()}),notAllowed);
await first.send(group,{text:'Group-only fixture',clientId:randomUUID(),mentions:{all:false,botIds:[]}});
const turn = await first.send(room,{text:'Private fixture',clientId:randomUUID(),conversationKind:'direct',mentions:{all:false,botIds:[]}});
const [queued] = await api('/conversations/'+room+'/executions');
assert.equal(queued.source_message_id,turn.id);
const executor = 'isolated-desktop';
const claim = version => api('/executions/claim','POST',{executorId:executor,executionId:queued.id,
  operationId:randomUUID(),...(version && {directRoomVersion:1})},profile.id);
assert.equal((await claim(false)).execution,null);
const job = (await claim(true)).execution;
const session = randomUUID(), journal = [];
const clientId = await deliverDirectRoomMessage({api,roomId:room,executionId:job.id,sourceMessageId:turn.id,
  humanActorId:owner,botId:profile.externalId,deliver:async (botId,prompt,clientId)=>{
    assert.equal(prompt,'Private fixture');
    assert.equal(botId,profile.externalId);
    journal.push({id:randomUUID(),role:'user',clientId,createdAt:Date.now(),content:JSON.stringify({text:prompt}),agentMeta:null});
    journal.push({id:randomUUID(),role:'assistant',clientId:randomUUID(),createdAt:Date.now()+1,
                  content:JSON.stringify([{type:'text',text:'Réponse privée 原件'}]),agentMeta:null});
    return {ok:true};
  }});
assert.equal(clientId,directRoomClientId(job.id,turn.id));
await api('/conversations/'+room+'/executions/'+job.id,'POST',{operationId:randomUUID(),action:'complete',executorId:executor,
  epoch:job.epoch,continueDiscussion:false},profile.id);
function mirror() {
  const local = {};
  const state = {bot:()=>local,update(_bot,id,mutate){local.actorId=id;mutate(local);}};
  return createCompanionMirror({api,state,humanActorId:()=>owner,canonicalSession:async()=>session,
    rowsAfter:async(_s,cursor)=>journal.filter(row=>row.createdAt>cursor.createdAt),
    latestRows:async()=>[...journal].reverse()});
}
await mirror().syncBot(profile.externalId,profile.id,profile.name);
// Simulate a second cold desktop state using the same canonical transcript.
await mirror().syncBot(profile.externalId,profile.id,profile.name);
const page = await readTranscriptPage(api,room,profile.id);
assert.deepEqual(page.messages.map(m=>m.text),['Private fixture','Réponse privée 原件']);
assert.deepEqual((await second.history(room)).messages.map(m=>m.authorId).sort(),[owner,profile.id].sort());
assert.equal((await api('/conversations/'+room+'/executions')).length,1);
assert.equal((await second.history(group)).messages.length,1);
const roster = [{id:profile.id,externalId:profile.externalId,name:profile.name,room:async()=>room}];
const results = await searchCompanionRooms(api,roster,'RÉPONSE');
assert.equal(results.hits.length,1);
assert.equal(results.hits[0].text,'Réponse privée 原件');
assert.equal((await searchCompanionRooms(api,roster,'Group-only')).hits.length,0);
await assert.rejects(other('/conversations/'+room+'/search?q=R%C3%89PONSE'),notAllowed);
console.log(JSON.stringify({result:'PASS',source:'original mobile chat + desktop delivery, mirror and search',
  privateTimeline:page.messages.length,separateGroupMessages:1,noReplayDuplicates:true,legacyWorkerSkipped:true,
  searchIsolated:true,model:'synthetic canonical transcript'}));
