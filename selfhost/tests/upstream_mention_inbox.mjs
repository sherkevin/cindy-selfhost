// The unmodified v0.1.150 mobile client reads a person's own mention inbox while their companion
// answers in their place. Claiming work is not part of the mobile client, so a raw worker stands in
// for the companion's computer; the settings screen of this feature is compiled out of this client,
// so the binding itself is written over the documented HTTP route.
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {createRequire} from 'node:module';
const require=createRequire(import.meta.url), bundle=process.argv[2];
const {createChatServerClient}=require(bundle);
const base=new URL(process.env.MASK_BASE);
assert.equal(base.hostname,'127.0.0.1');assert.equal(base.protocol,'https:');
let httpRequests=0;
function transport(token) {
  return async(path,method='GET',body,actor)=>{
    const headers={authorization:'Bearer '+token,'content-type':'application/json'};
    if(actor)headers['X-Chat-Actor']=actor;
    const res=await fetch(base.href+path,{method,headers,redirect:'error',body:body===undefined?undefined:JSON.stringify(body)});
    httpRequests++;
    const data=await res.json();
    if(!res.ok)throw Object.assign(new Error(data.error.code),{status:res.status,details:data.error.details});
    return data;
  };
}
const person=transport(process.env.MASK_TOKEN), owner=transport(process.env.MASK_OWNER_TOKEN);
const client=createChatServerClient(person);
const self=process.env.MASK_SELF, companion=process.env.MASK_COMPANION, group=process.env.MASK_GROUP;
assert.equal((await person('/me')).actor.id,self);

// The person binds one of their own companions to this group, against the revision they read.
const state0=await client.mask(group);
assert.equal(state0.status,'unbound');
assert.equal(state0.self.id,self);
assert.deepEqual(state0.companions.map(c=>c.id),[companion]);
const saved=await person(`/conversations/${group}/mask`,'POST',{operationId:randomUUID(),type:'save',expectedRevision:state0.revision,
  settings:{companionId:companion,enabled:true,trigger:'manual',start:'09:00',end:'18:00',timeZone:'UTC',resumeMinutes:30,collectTodos:false,digest:'manual'}});
assert.equal(saved.status,'enabled');
assert.equal(saved.revision,state0.revision+1);
assert.equal((await client.mask(group)).settings.companionId,companion);

// Someone else asks the person a question; their companion answers in their place.
const question=(await owner(`/conversations/${group}/messages`,'POST',{operationId:randomUUID(),
  content:[{type:'text',text:'When can you review this?'}],mentions:[self]})).id;
const claim=async()=>person('/executions/claim','POST',{operationId:randomUUID(),executorId:'stand-in-worker'},companion);
let work=(await claim()).execution;
assert.equal(work.mask_owner_id,self);
assert.equal(work.mask_kind,'reply');
assert.equal(work.access_mode,'owner');
assert.equal(work.source_message_id,question);
await person(`/conversations/${group}/executions/${work.id}`,'POST',{operationId:randomUUID(),action:'complete',
  executorId:'stand-in-worker',epoch:work.epoch,content:[{type:'text',text:'Reviewed just now, nothing blocks the merge.'}]},companion);

// The client reads its own inbox: the question, paired with what the stand-in said.
let inbox=await client.maskMentions(group);
assert.equal(inbox.mentions.length,1);
assert.equal(inbox.mentions[0].messageId,question);
assert.equal(inbox.mentions[0].authorName,'Fixture owner');
assert.equal(inbox.mentions[0].text,'When can you review this?');
assert.equal(inbox.mentions[0].reply.companion.id,companion);
assert.equal(inbox.mentions[0].reply.companion.name,'Stand-in');
assert.equal(inbox.mentions[0].reply.text,'Reviewed just now, nothing blocks the merge.');
assert.equal(inbox.hasMore,false);

// Confirming one mention moves only its own unread marker; the history still keeps it.
await client.maskMentions(group,undefined,[question],randomUUID());
assert.equal((await client.maskMentions(group)).mentions.length,0);
const history=await client.maskMentions(group,undefined,undefined,undefined,true);
assert.deepEqual(history.mentions.map(m=>m.messageId),[question]);

// The person answers for themselves through the client's own send path; the stand-in steps back.
await client.send(group,{text:'I am here, answering myself.',clientId:randomUUID(),mentions:{all:false,botIds:[]}});
const paused=await client.mask(group);
assert.equal(paused.status,'paused');
assert.equal(paused.manualRunning,false);
await owner(`/conversations/${group}/messages`,'POST',{operationId:randomUUID(),
  content:[{type:'text',text:'And this one?'}],mentions:[self]});
assert.equal((await claim()).execution,null);

// What the group sees: two questions from its owner and one attributed answer, never a new member.
const page=await client.history(group);
const answer=page.messages.find(m=>m.maskAttribution);
assert.equal(answer.authorId,companion);
assert.equal(answer.maskAttribution.self.id,self);
assert.equal(page.messages.filter(m=>m.authorId===companion).length,1);
console.log(JSON.stringify({result:'PASS',upstream:'v0.1.150',httpRequests,inbox:1,paired:true,markedRead:true,
  pausedByOwnMessage:true,revokedRetryQueuedNothing:true,
  scope:'unmodified mobile client inbox, mask state read and send path; settings written over the documented route; raw worker claims; no native UI, device-link pairing or real model'}));
