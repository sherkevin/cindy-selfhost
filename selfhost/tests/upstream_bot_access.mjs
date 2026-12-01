// The unmodified v0.1.150 mobile client switches a companion's grant in one group.
// Its own send path retries after the grant was withdrawn; only a raw worker read is used
// to observe what was queued, because claiming is not part of the mobile client.
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {createRequire} from 'node:module';
const require=createRequire(import.meta.url), bundle=process.argv[2];
const {createChatServerClient}=require(bundle);
const base=new URL(process.env.ACCESS_BASE);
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
const api=transport(process.env.ACCESS_TOKEN), client=createChatServerClient(api);
const owner=process.env.ACCESS_OWNER;
assert.equal((await api('/me')).actor.id,owner);

const bot=await api('/actors','POST',{kind:'bot',name:'Grant fixture',externalId:randomUUID(),operationId:randomUUID()});
const group=(await api('/conversations','POST',{kind:'group',name:'Grant fixture group',participants:[bot.id],operationId:randomUUID()})).id;
const memberOf=async()=>{
  const {snapshot}=await client.groupSettings(group);
  return snapshot.members.find(m=>m.id===bot.id);
};
const claim=()=>api('/executions/claim','POST',{operationId:randomUUID(),executorId:'grant-worker'},bot.id);

// A member without an explicit grant may talk, and that is what a worker is told.
let member=await memberOf();
assert.equal(member.guestAccess,'chat');
assert.equal(member.accessRevision,1);
await client.send(group,{text:'First question',clientId:randomUUID(),mentions:{all:false,botIds:[bot.id]}});
let work=(await claim()).execution;
assert.equal(work.access_mode,'chat');
assert.equal(work.access_revision,1);

// The client raises the grant through its own settings action, against the revision it just read.
await client.manageGroup(group,undefined,{type:'botAccess',actorId:bot.id,access:'tools',expectedRevision:1},randomUUID());
member=await memberOf();
assert.equal(member.guestAccess,'tools');
assert.equal(member.accessRevision,2);

// Another client still on the older revision is refused rather than silently winning.
let stale;
try {
  await client.manageGroup(group,undefined,{type:'botAccess',actorId:bot.id,access:'none',expectedRevision:1},randomUUID());
} catch (error) { stale=error; }
assert.equal(stale?.status,409);
assert.equal(stale?.message,'REVISION_CONFLICT');
assert.equal((await memberOf()).guestAccess,'tools');

// Withdrawing cancels what is already running and refuses the late result.
await client.manageGroup(group,undefined,{type:'botAccess',actorId:bot.id,access:'none',expectedRevision:2},randomUUID());
assert.equal((await claim()).execution,null);
let late;
try {
  await api(`/conversations/${group}/executions/${work.id}`,'POST',{operationId:randomUUID(),action:'complete',executorId:'grant-worker',epoch:work.epoch,content:[{type:'text',text:'Late answer'}]},bot.id);
} catch (error) { late=error; }
assert.equal(late?.status,409);

// The client's own retry after the withdrawal is an ordinary message and starts no work.
await client.send(group,{text:'Second question',clientId:randomUUID(),mentions:{all:false,botIds:[bot.id]}});
assert.equal((await claim()).execution,null);
const page=await client.history(group);
const texts=page.messages.map(m=>(m.content??[]).map(block=>block.text??'').join('')).sort();
assert.deepEqual(texts,['First question','Second question']);

// Leaving the group with a grant still set does not smuggle work back in: membership decides.
member=await memberOf();
assert.equal(member.guestAccess,'none');
assert.equal(member.accessRevision,3);
console.log(JSON.stringify({result:'PASS',upstream:'v0.1.150',httpRequests,grants:['chat','tools','none'],
  revokedRetry:true,cancelledExecution:1,groupMessages:2,
  scope:'unmodified mobile client settings action and send path, real HTTPS/SQLite, synthetic worker; no native UI, device-link pairing or real model'}));
