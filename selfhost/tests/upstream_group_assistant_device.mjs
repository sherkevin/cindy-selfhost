import assert from 'node:assert/strict';
import {randomUUID as op} from 'node:crypto';
import {createRequire} from 'node:module';
const {createChatServerClient,chatGroupView}=createRequire(import.meta.url)(process.argv[2]);
const base=new URL(process.env.AINDY_MODE_BASE);
assert.equal(base.hostname,'127.0.0.1');assert.equal(base.protocol,'https:');
const [owner,guest]=JSON.parse(process.env.AINDY_MODE_FIXTURES);
let requests=0;
const api=token=>async(path,method='GET',body,actorId)=>{
 const headers={Authorization:'Bearer '+token};
 if(body!==undefined)headers['Content-Type']='application/json';
 if(actorId)headers['X-Chat-Actor']=actorId;
 const r=await fetch(base.href+path,{method,headers,body:body===undefined?undefined:JSON.stringify(body)});
 const data=await r.json();requests++;
 if(!r.ok)throw Object.assign(new Error('HTTP '+r.status+': '+data.error?.code),{status:r.status,code:data.error?.code});
 return data;
};
const bare=api(owner.token),deskA=api(owner.devices.a),deskB=api(owner.devices.b),b=api(guest.token);
// The pinned client runs on the first of the owner's two computers.
const first=createChatServerClient(deskA),other=createChatServerClient(b);
const reg=async name=>(await bare('/actors','POST',{operationId:op(),kind:'bot',name,externalId:op()})).id;
const bot=await reg('Builder');
// A phone opened this group: no desktop header, so nothing is bound yet.
const room=(await bare('/conversations','POST',{operationId:op(),kind:'group',name:'Device fixture',participants:[bot]})).id;
const path='/conversations/'+room;
const invite=(await bare(path+'/invite-links','POST',{operationId:op()})).token;
await other.acceptInvite(invite,op());
const view=async(client,id)=>{const page=await client.load(room);return chatGroupView(page,id);};
const all=async message=>(await bare(path+'/executions')).filter(row=>row.source_message_id===message.id);
const claim=async(token,botId)=>(await api(token)('/executions/claim','POST',{operationId:op(),executorId:'fixture-worker'},botId)).execution;
const finish=(token,work,text)=>api(token)(path+'/executions/'+work.id,'POST',{operationId:op(),executorId:'fixture-worker',epoch:work.epoch,action:'complete',content:[{type:'text',text}]},work.bot_id);
const send=(client,text,botIds=[])=>client.send(room,{clientId:op(),text,mentions:{all:false,botIds}});
const members=async()=>(await first.groupSettings(room)).snapshot.members.filter(member=>member.state==='joined');
const cindy=async()=>{const found=(await members()).filter(member=>member.assistant===true);assert.equal(found.length,1);return found[0];};

const me=await deskA('/me');
assert.equal(me.capabilities.groupAssistant,1);
assert.equal(me.capabilities.groupAssistantDevice,1);
// The token names the computer this client runs on; the same account's second computer does not.
assert.equal(me.deviceId,'device-a');
const assistant=await cindy();
assert.equal(assistant.name,'Cindy');
const fresh=await view(first,owner.actorId);
assert.deepEqual(fresh.assistantComputers.map(row=>row.id).sort(),['device-a','device-b']);
assert.equal(fresh.assistantDeviceId,null);
assert.equal(await first.groupSettings(room).then(page=>page.snapshot.room.assistant_device_id),null);

// Asking Cindy before any computer is chosen holds the turn for its requester.
const asked=await send(first,'What is the status?');
let work=await all(asked);
assert.deepEqual(work.map(row=>row.bot_id),[assistant.id]);
assert.deepEqual(work.map(row=>row.status),['queued']);
assert.equal(await claim(owner.devices.a,assistant.id),null);
const waiting=await view(first,owner.actorId);
assert.equal(waiting.assistantDeviceWaits.length,1);
assert.equal(waiting.assistantDeviceWaits[0].sourceMessageId,asked.id);
assert.match(waiting.assistantDeviceWaits[0].requestText,/status/);
// An explicit unbound notice is hidden for everyone; the requester's own card is the wait above.
assert.ok(!waiting.messages.some(message=>message.authorBotId===assistant.id));
assert.ok(!waiting.messages.some(message=>message.canChooseAssistantDevice));
// Nobody else sees a request that waits only on its requester's computer.
const outsider=await view(other,guest.actorId);
assert.equal(outsider.assistantDeviceWaits,undefined);
assert.ok(!outsider.messages.some(message=>message.canChooseAssistantDevice));
assert.ok(!(outsider.round?.speakers ?? []).some(speaker=>speaker.sourceMessageId===asked.id));
assert.equal(await claim(guest.token,assistant.id),null);

// The native settings action binds one of the account's computers and releases the turn.
const saved=await first.manageGroup(room,owner.actorId,{type:'assistantDevice',deviceId:'device-a'},op());
assert.equal(saved.assistantDeviceId,'device-a');
const bound=await view(first,owner.actorId);
assert.equal(bound.assistantDeviceId,'device-a');
assert.equal(bound.assistantDeviceWaits,undefined);
assert.ok(!bound.messages.some(message=>message.canChooseAssistantDevice));
// The account's other computer is not the one chosen for this group.
assert.equal(await claim(owner.devices.b,assistant.id),null);
// The chosen computer has not probed yet, so that attempt says it is away — once.
const away=(await bare(path+'/snapshot')).messages.filter(message=>message.authorId===assistant.id&&message.content[0]?.data?.reason==='offline');
assert.equal(away.length,1);
assert.equal(away[0].content[0].data.requesterId,owner.actorId);
assert.equal(away[0].actingFor.actorId,owner.actorId);
const running=await claim(owner.devices.a,assistant.id);
assert.equal(running.bot_id,assistant.id);
assert.equal(running.requester_id,owner.actorId);
assert.equal(running.executor.deviceId,'device-a');
await finish(owner.devices.a,running,'All systems are up.');
const answered=await view(first,owner.actorId);
assert.ok(answered.messages.some(message=>message.authorBotId===assistant.id&&message.authorName==='Cindy'));
// §9: on the wire the reply names the member it spoke for, while the author stays Cindy.
const wire=(await bare(path+'/snapshot')).messages;
const reply=wire.find(message=>message.authorId===assistant.id&&message.content[0]?.text==='All systems are up.');
assert.equal(reply.actingFor.actorId,owner.actorId);
assert.equal(typeof reply.actingFor.name,'string');
assert.ok(reply.actingFor.name.length>0);
assert.equal(reply.author.name,'Cindy');

// §9: the computer running a turn reports with a card in Cindy's name and keeps it current.
const card=(data)=>({type:'card',namespace:'cindy.task',schemaRevision:2,
 fallback:'[Task] '+data.title+' · '+data.state+(data.summary?' · '+data.summary:''),data});
const live={taskId:'task-1',deviceId:'device-a',title:'Audit the deployment',state:'running',
 requesterName:'Device owner',botName:'Cindy'};
const askedAgain=await send(first,'Cindy, open a task',[assistant.id]);
const second=await claim(owner.devices.a,assistant.id);
assert.equal(second.source_message_id,askedAgain.id);
// The same account's other computer does not report on a turn it does not hold.
await assert.rejects(deskB(path+'/messages','POST',{operationId:op(),content:[card(live)],mentions:[]},assistant.id),
 error=>error.status===403&&error.code==='DEVICE_NOT_ASSIGNED');
const postedCard=await deskA(path+'/messages','POST',{operationId:op(),content:[card(live)],mentions:[]},assistant.id);
assert.equal(postedCard.content[0].namespace,'cindy.task');
assert.equal(postedCard.revision,1);
assert.equal(postedCard.actingFor.actorId,owner.actorId);
// A card reports on work already running: it opens no turn of its own.
assert.equal((await all(postedCard)).length,0);
// The unmodified client reads the card back as Cindy's message, fallback line included.
const shaped=(await view(first,owner.actorId)).messages.find(message=>message.id===postedCard.id);
assert.equal(shaped.authorBotId,assistant.id);
assert.equal(shaped.authorName,'Cindy');
assert.match(shaped.content,/Audit the deployment/);
// The card is edited in place at the revision last seen.
const moved=card({...live,state:'idle',summary:'Waiting for review'});
// Matching actingFor alone is not enough: the same account's other computer does not hold
// the lease and must not modify the bound executor's card.
await assert.rejects(deskB(path+'/messages/'+postedCard.id,'PATCH',{operationId:op(),expectedRevision:1,content:[moved]},assistant.id),
 error=>error.status===403&&error.code==='DEVICE_NOT_ASSIGNED');
// Nor can a different account, even while acting as Cindy.
await assert.rejects(b(path+'/messages/'+postedCard.id,'PATCH',{operationId:op(),expectedRevision:1,content:[moved]},assistant.id),
 error=>error.status===403);
const editBody={operationId:'task-card:'+postedCard.id+':1',expectedRevision:1,content:[moved]};
const edit=await deskA(path+'/messages/'+postedCard.id,'PATCH',editBody,assistant.id);
assert.equal(edit.revision,2);
// Replaying the same operation returns the stored result without another revision.
assert.equal((await deskA(path+'/messages/'+postedCard.id,'PATCH',editBody,assistant.id)).revision,2);
await assert.rejects(deskA(path+'/messages/'+postedCard.id,'PATCH',{operationId:op(),expectedRevision:1,content:[moved]},assistant.id),
 error=>error.status===409&&error.code==='EDIT_CONFLICT');
const reread=(await view(first,owner.actorId)).messages.find(message=>message.id===postedCard.id);
assert.match(reread.content,/idle/);
assert.match(reread.content,/Waiting for review/);
// The bound computer records the documented terminal failure.
const failed=card({...live,state:'failed',summary:'Build broke'});
assert.equal((await deskA(path+'/messages/'+postedCard.id,'PATCH',{operationId:op(),expectedRevision:2,content:[failed]},assistant.id)).revision,3);
const failedRead=(await view(first,owner.actorId)).messages.find(message=>message.id===postedCard.id);
assert.match(failedRead.content,/failed/);
assert.match(failedRead.content,/Build broke/);
await finish(owner.devices.a,second,'Task opened.');
// Another member's turn is not this member's to report on.
await send(other,'Cindy, another task',[assistant.id]);
await assert.rejects(deskA(path+'/messages','POST',{operationId:op(),content:[card(live)],mentions:[]},assistant.id),
 error=>error.status===409&&error.code==='NO_ACTIVE_EXECUTION');

console.log(JSON.stringify({result:'PASS',upstream:'v0.1.150',httpRequests:requests,accounts:2,companions:1,checks:['/me declares groupAssistantDevice and the device of this session','snapshot lists exactly this account\'s computers and no bound one','a request before binding is held for its requester with the unbound notice','another member sees neither the wait nor the notice and cannot claim it','the native assistantDevice action binds the chosen computer and releases the turn','only the bound computer claims; the execution names it','the answer projects as Cindy','the reply names the member it spoke for through actingFor','a quiet chosen computer is reported offline once','the computer holding the turn writes and edits its card; no other does','matching actingFor alone cannot edit the bound executor\'s card'],scope:'unmodified mobile client and view projection over real loopback HTTPS/SQLite, synthetic worker; device sessions issued server-side, no GUI or model'}));
