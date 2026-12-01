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
const reg=async name=>(await a('/actors','POST',{operationId:op(),kind:'bot',name,externalId:op()})).id;
const botA=await reg('Builder'),botB=await reg('Reviewer');
const room=(await a('/conversations','POST',{operationId:op(),kind:'group',name:'Discussion fixture',participants:[botA,botB]})).id;
const path='/conversations/'+room;
const invite=(await a(path+'/invite-links','POST',{operationId:op()})).token;
await other.acceptInvite(invite,op());
const src=await first.send(room,{clientId:op(),text:'Discuss this fixture',mentions:{all:false,botIds:[]}});
const all=async()=> (await a(path+'/executions')).filter(row=>row.source_message_id===src.id);
const queued=async()=> (await all()).filter(row=>row.status==='queued');
const assertQueue=async expected=>assert.deepEqual((await queued()).map(row=>row.bot_id),expected);
const claim=async bot=>(await a('/executions/claim','POST',{operationId:op(),executorId:'fixture-worker'},bot)).execution;
const finish=async(work,text)=>a(path+'/executions/'+work.id,'POST',{operationId:op(),executorId:'fixture-worker',epoch:work.epoch,action:'complete',...(text?{content:[{type:'text',text}]}:{})},work.bot_id);
assert.deepEqual(new Set((await queued()).map(row=>row.bot_id)),new Set([botA,botB]));
const startView=chatGroupView(await other.load(room),guest.actorId);
assert.equal(startView.round.status,'running');
const x=await claim(botA),y=await claim(botB);
assert.equal(Number(x.context_seq),Number(src.seq));assert.equal(Number(y.context_seq),Number(src.seq));
await finish(x,'first independent answer');await finish(y,'second independent answer');
await assertQueue([botB]);
const z=await claim(botB);assert.ok(Number(z.context_seq)>Number(y.context_seq));
await finish(z,'second circle');await assertQueue([botA]);await finish(await claim(botA));
await assertQueue([botA]);await finish(await claim(botA),'third circle');
await assertQueue([botB]);await finish(await claim(botB));await assertQueue([]);
assert.equal((await all()).length,6);
const ended=chatGroupView(await other.load(room),guest.actorId);
assert.equal(ended.round.status,'idle');
assert.equal(ended.messages.filter(m=>m.authorKind==='bot').length,4);
const route=path+'/messages/'+src.id+'/continue';
if(process.env.AINDY_ROUND_PROBE==='1'){
 // §4.2 explicitly says companions cannot start another round themselves.
 try{await a(route,'POST',{operationId:op()},botA);console.log(JSON.stringify({result:'FAIL',defect:'companion can start a fresh discussion',httpRequests:requests}));process.exitCode=1;}
 catch(e){assert.equal(e.status,403);console.log(JSON.stringify({result:'PASS',check:'companion cannot continue a finished discussion',httpRequests:requests}));}
}else{
 // Exact desktop continueRound HTTP shape; mobile v0.1.150 exposes no continueRound method.
 const resume=op();
 await b(route,'POST',{operationId:op(),automatic:true});await assertQueue([]);
 await assert.rejects(a(route,'POST',{operationId:op()},botA),e=>e.status===403);
 await assertQueue([]);
 await b(route,'POST',{operationId:resume});await assertQueue([botA]);
 await b(route,'POST',{operationId:resume});await assertQueue([botA]);
 await b(route,'POST',{operationId:op()});await assertQueue([botA]);
 await finish(await claim(botA),'continued answer');await assertQueue([botB]);
 await finish(await claim(botB));await assertQueue([botB]);
 await finish(await claim(botB));await assertQueue([botA]);await finish(await claim(botA));await assertQueue([]);
 assert.equal((await all()).length,10);
 const final=chatGroupView(await first.load(room),owner.actorId);
 assert.equal(final.round.status,'idle');
 assert.equal(final.messages.filter(m=>m.authorKind==='bot').length,5);
 console.log(JSON.stringify({result:'PASS',upstream:'v0.1.150',httpRequests:requests,accounts:2,companions:2,checks:['native mobile send and cross-account running/idle projections','independent first circle context fences','rotating sequential circles','three-circle limit','desktop continueRound HTTP shape, same responders and fresh quota','duplicate resume suppression','automatic release cannot reopen a finished round','companion cannot initiate a new round','quiet circle terminates'],scope:'original mobile client and view over real loopback HTTPS/SQLite, desktop HTTP shape only, synthetic workers, no native GUI or model'}));
}
