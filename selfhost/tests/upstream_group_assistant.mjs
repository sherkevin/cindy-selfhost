import assert from 'node:assert/strict';
import {randomUUID as op} from 'node:crypto';
import {createRequire} from 'node:module';
const {createChatServerClient,chatGroupView}=createRequire(import.meta.url)(process.argv[2]);
const base=new URL(process.env.AINDY_MODE_BASE);
assert.equal(base.hostname,'127.0.0.1');assert.equal(base.protocol,'https:');
const [owner,guest]=JSON.parse(process.env.AINDY_MODE_FIXTURES);
let requests=0;
const api=account=>async(path,method='GET',body,actorId)=>{
 const headers={Authorization:'Bearer '+account.token};
 if(body!==undefined)headers['Content-Type']='application/json';
 if(actorId)headers['X-Chat-Actor']=actorId;
 const r=await fetch(base.href+path,{method,headers,body:body===undefined?undefined:JSON.stringify(body)});
 const data=await r.json();requests++;
 if(!r.ok)throw Object.assign(new Error('HTTP '+r.status+': '+data.error?.code),{status:r.status,code:data.error?.code});
 return data;
};
const a=api(owner),b=api(guest),first=createChatServerClient(a),other=createChatServerClient(b);
const reg=async name=>(await a('/actors','POST',{operationId:op(),kind:'bot',name,externalId:op()})).id;
const bot=await reg('Builder');
const room=(await a('/conversations','POST',{operationId:op(),kind:'group',name:'Assistant fixture',participants:[bot]})).id;
const path='/conversations/'+room;
const invite=(await a(path+'/invite-links','POST',{operationId:op()})).token;
await other.acceptInvite(invite,op());
const snapshot=async client=>(await client.groupSettings(room)).snapshot;
const all=async message=>(await a(path+'/executions')).filter(row=>row.source_message_id===message.id);
const claim=async(api,botId)=>(await api('/executions/claim','POST',{operationId:op(),executorId:'fixture-worker'},botId)).execution;
const finish=(api,work,text)=>api(path+'/executions/'+work.id,'POST',{operationId:op(),executorId:'fixture-worker',epoch:work.epoch,action:'complete',content:[{type:'text',text}]},work.bot_id);
const send=(client,text,botIds=[])=>client.send(room,{clientId:op(),text,mentions:{all:false,botIds}});
const members=async()=>(await snapshot(first)).members.filter(member=>member.state==='joined');
const cindy=async()=>{const found=(await members()).filter(member=>member.assistant===true);assert.equal(found.length,1);return found[0];};

const me=await a('/me');
assert.equal(me.capabilities.groupAssistant,1);
// Both clients gate the feature on this id; it is the actor that shows up as the member.
const assistant=await cindy();
assert.equal(me.groupAssistantActorId,assistant.id);
assert.equal(assistant.name,'Cindy');assert.equal(assistant.kind,'bot');
assert.equal((await snapshot(first)).room.assistant,true);
// The identity is public, not one of the account's own companions.
assert.ok(!(await a('/actors')).some(actor=>actor.id===assistant.id));
// The pinned client adopts the capability only with a valid groupAssistantActorId.
await first.groupSettings(room);
assert.equal(first.lifecycleCapabilities().supportsGroupAssistant,true);
assert.equal(first.groupAssistant({id:room,revision:(await snapshot(first)).room.revision,assistant:true},owner.actorId).assistantEnabled,true);
// Desktop needs a bound computer before claiming Cindy's work; this server declares no such
// capability yet, so the fixture runs the turn itself over the same HTTP contract.
assert.equal(me.capabilities.groupAssistantDevice,undefined);

// An unaddressed "all" message is answered by Cindy once, not by the companions.
const asked=await send(first,'What is the status?');
let work=await all(asked);
assert.deepEqual(work.map(row=>row.bot_id),[assistant.id]);
assert.deepEqual(work.map(row=>row.status),['queued']);
let page=await first.load(room);
assert.ok(chatGroupView(page,owner.actorId).members.some(member=>member.actorId===assistant.id&&member.assistant===true&&member.name==='Cindy'));
let running=await claim(a,assistant.id);
assert.equal(running.bot_id,assistant.id);
assert.equal(running.requester_id,owner.actorId);
await finish(a,running,'All systems are up.');
page=await first.load(room);
let answer=chatGroupView(page,owner.actorId).messages.find(message=>message.authorBotId===assistant.id);
assert.ok(answer);
assert.equal(answer.authorName,'Cindy');
assert.equal(answer.isSelf,false);
assert.ok(!chatGroupView(page,owner.actorId).messages.some(message=>message.authorBotId===bot));

// "mentioned" mode keeps an unaddressed message quiet and wakes Cindy only when named.
const revision=async()=> (await snapshot(first)).room.revision;
await first.manageGroup(room,owner.actorId,{type:'update',expectedRevision:await revision(),responseMode:'mentioned'},op());
const quiet=await send(first,'Nobody is called');
assert.deepEqual(await all(quiet),[]);
const named=await send(other,'Cindy, take this',[assistant.id]);
work=await all(named);
assert.deepEqual(work.map(row=>row.bot_id),[assistant.id]);
running=await claim(b,assistant.id);
// The member who asked owns this turn; another member's stop is refused.
await assert.rejects(a('/conversations/'+room+'/executions/'+running.id+'/control?runEpoch=1','POST',{operationId:op(),action:'stop'}),e=>e.status===403);
const stopped=await b('/conversations/'+room+'/executions/'+running.id+'/control?runEpoch=1','POST',{operationId:op(),action:'stop'});
assert.equal(stopped.execution.status,'stopping');
await b(path+'/executions/'+running.id,'POST',{operationId:op(),executorId:'fixture-worker',epoch:running.epoch,action:'cancel'},assistant.id);

// The switch is a native settings action; off removes the member and restores companions.
await first.manageGroup(room,owner.actorId,{type:'update',expectedRevision:await revision(),responseMode:'all',assistant:false},op());
page=await snapshot(first);
assert.equal(page.room.assistant,false);
assert.ok(!page.members.some(member=>member.id===assistant.id));
assert.equal(first.groupAssistant({id:room,revision:page.room.revision,assistant:false},owner.actorId).assistantEnabled,false);
const restored=await send(first,'Who answers now?');
work=await all(restored);
assert.deepEqual(work.map(row=>row.bot_id),[bot]);
assert.equal((await claim(a,bot)).bot_id,bot);

// Turning it back on returns the same public identity, not a second Cindy.
await first.manageGroup(room,owner.actorId,{type:'update',expectedRevision:page.room.revision,assistant:true},op());
page=await snapshot(first);
assert.equal(page.room.assistant,true);
assert.equal((await cindy()).id,assistant.id);

console.log(JSON.stringify({result:'PASS',upstream:'v0.1.150',httpRequests:requests,accounts:2,companions:1,checks:['same public Cindy actor advertised and shown in the group','pinned client adopts groupAssistant only with that actor id','unaddressed all message creates one Cindy execution','requesting member claims and completes it; answer projects as Cindy','mentioned mode stays quiet until named','only the requester may stop the turn','native settings switch off restores companion dispatch and keeps the identity'],scope:'unmodified mobile client and view projection over real loopback HTTPS/SQLite, synthetic worker; the fixture claims Cindy itself because groupAssistantDevice is deliberately not declared, no GUI or model'}));
