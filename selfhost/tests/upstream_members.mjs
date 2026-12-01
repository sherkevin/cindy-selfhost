import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {createRequire} from 'node:module';
const {createChatServerClient}=createRequire(import.meta.url)(process.argv[2]);
const base=new URL(process.env.AINDY_SYNC_BASE);
assert.equal(base.hostname,'127.0.0.1');assert.equal(base.protocol,'https:');
const [owner,guest]=JSON.parse(process.env.AINDY_SYNC_FIXTURES);
const op=()=>randomUUID();
let requests=0;
const api=account=>async (path,method='GET',body,actorId,signal)=>{
  const headers={Authorization:'Bearer '+account.token};
  if(body!==undefined) headers['Content-Type']='application/json';
  if(actorId) headers['X-Chat-Actor']=actorId;
  const res=await fetch(base.href+path,{method,headers,signal,body:body===undefined?undefined:JSON.stringify(body)});
  const data=await res.json();requests++;
  if(!res.ok)throw Object.assign(new Error('HTTP '+res.status+': '+data.error?.code),{status:res.status});
  return data;
};
const a=api(owner),b=api(guest),host=createChatServerClient(a),member=createChatServerClient(b);
const denied=e=>[403,404].includes(e.status);
const reg=async (req,name)=>(await req('/actors','POST',{operationId:op(),kind:'bot',name,externalId:op()})).id;
const ownerBot=await reg(a,'Owner partner'),guestBot=await reg(b,'Guest partner');
const makeRoom=async name=>(await a('/conversations','POST',{operationId:op(),kind:'group',name,participants:[ownerBot]})).id;
const rooms=[await makeRoom('Alpha'),await makeRoom('Beta')];
const path=id=>'/conversations/'+id;
const act=(client,id,manager,action,actorId,more={})=>client.manageGroup(id,manager,{type:'member',action,actorId,...more},op());
const send=(client,id,text,bot)=>client.send(id,{clientId:op(),text,mentions:{all:false,botIds:bot?[bot]:[]}});
const settings=async (client,id)=>(await client.groupSettings(id)).snapshot;
const roster=async (client,id)=>new Map((await client.members(id)).map(m=>[m.id,m.role]));
const join=async id=>{
  const token=(await a(path(id)+'/invite-links','POST',{operationId:op()})).token;
  assert.equal((await member.previewInvite(token)).joined,false);
  assert.equal((await member.acceptInvite(token,op())).groupId,id);
  return token;
};
const [r1,r2]=rooms;
const invites=[await join(r1),await join(r2)];
for(const r of rooms){
  assert.equal((await settings(host,r)).room.allow_member_invites,false);
  // Every joined human can invite their own partner even with friend sharing disabled.
  await act(member,r,undefined,'invite',guestBot);
  assert.equal((await roster(host,r)).get(guestBot),'member');
  await assert.rejects(act(member,r,undefined,'invite',ownerBot),denied);
  await assert.rejects(act(host,r,undefined,'invite',guestBot),denied);
  await assert.rejects(act(member,r,undefined,'remove',ownerBot),denied);
  await assert.rejects(act(member,r,undefined,'role',guestBot,{role:'admin'}),denied);
}
await act(member,r1,undefined,'remove',guestBot);
assert(!(await roster(host,r1)).has(guestBot));
assert((await roster(host,r2)).has(guestBot));
await act(member,r1,undefined,'invite',guestBot);
// Native group settings and role mutation.
const initial=await settings(host,r1);
await host.manageGroup(r1,owner.actorId,{type:'update',expectedRevision:initial.room.revision,name:'Alpha revised',topic:'Native settings',description:'Isolated acceptance',responseMode:'mentioned',speakingMode:'auto'},op());
assert.equal((await settings(member,r1)).room.name,'Alpha revised');
await act(host,r1,owner.actorId,'role',guest.actorId,{role:'admin'});
assert.equal((await roster(member,r1)).get(guest.actorId),'admin');
await act(member,r1,guest.actorId,'role',guestBot,{role:'admin'});
assert.equal((await roster(host,r1)).get(guestBot),'admin');
await assert.rejects(act(member,r1,guest.actorId,'remove',owner.actorId),denied);
await act(host,r1,owner.actorId,'role',guest.actorId,{role:'member'});

// Active guest partner jobs in two rooms; leaving one must cancel only that room.
const sent1=await send(host,r1,'Alpha task',guestBot),sent2=await send(host,r2,'Beta task',guestBot);
const claim=async()=> (await b('/executions/claim','POST',{operationId:op(),executorId:'guest-fixture'},guestBot)).execution;
const work1=await claim(),work2=await claim();
assert.equal(work1.source_message_id,sent1.id);assert.equal(work2.source_message_id,sent2.id);
await member.leave(r1,op());
assert(!(await roster(host,r1)).has(guest.actorId));
assert(!(await roster(host,r1)).has(guestBot));
assert((await roster(host,r2)).has(guestBot));
assert.equal((await a(path(r1)+'/executions'))[0].status,'cancelled');
assert.equal((await a(path(r2)+'/executions'))[0].status,'running');
await assert.rejects(member.history(r1),denied);
await assert.rejects(b(path(r1)+'/snapshot','GET',undefined,guestBot),denied);
await assert.rejects(act(member,r1,undefined,'invite',guestBot),denied);
assert.equal((await member.message(r2,sent2.id)).id,sent2.id);
const after=await send(host,r1,'After departure');
await assert.rejects(member.message(r1,after.id),denied);

// Rejoin, then removal also cascades; former inviter's own link stays revoked on rejoin.
await member.acceptInvite(invites[0],op());
await act(member,r1,undefined,'invite',guestBot);
const rev=await settings(host,r1);
await host.manageGroup(r1,owner.actorId,{type:'update',expectedRevision:rev.room.revision,allowMemberInvites:true},op());
const guestInvite=(await b(path(r1)+'/invite-links','POST',{operationId:op()})).token;
await act(host,r1,owner.actorId,'remove',guest.actorId);
assert(!(await roster(host,r1)).has(guestBot));
await assert.rejects(member.history(r1),denied);
await assert.rejects(host.previewInvite(guestInvite),denied);
await member.acceptInvite(invites[0],op());
await assert.rejects(host.previewInvite(guestInvite),denied);
await act(member,r1,undefined,'invite',guestBot);
await assert.rejects(host.manageGroup(r1,owner.actorId,{type:'transfer',actorId:guestBot},op()),denied);
await host.manageGroup(r1,owner.actorId,{type:'transfer',actorId:guest.actorId},op());
assert.equal((await roster(member,r1)).get(guest.actorId),'owner');
assert.equal((await roster(member,r1)).get(owner.actorId),'member');
await assert.rejects(member.leave(r1,op()),denied);
await host.leave(r1,op());
assert(!(await roster(member,r1)).has(ownerBot));
await assert.rejects(host.history(r1),denied);
assert((await roster(host,r2)).has(ownerBot));
await act(host,r2,owner.actorId,'remove',guest.actorId);
assert(!(await roster(host,r2)).has(guestBot));
assert.equal((await a(path(r2)+'/executions'))[0].status,'cancelled');
assert.deepEqual((await member.list()).map(r=>r.id),[r1]);
console.log(JSON.stringify({result:'PASS',upstream:'v0.1.150',accounts:2,partners:2,groups:2,httpRequests:requests,
  ownPartnerInviteIndependentOfFriendToggle:true,ownPartnerWithdrawal:true,roles:true,humanOwnerTransfer:true,
  crossAccountInviteDenied:true,ownerLeaveDenied:true,departureCascadesPartners:true,
  removalCascadesPartners:true,scopedWorkCancellation:true,oldInviteRevokedAfterRejoin:true,
  formerOwnerDeparture:true,historyAfterLeavingDenied:true,otherGroupUnaffected:true,
  scope:'unmodified upstream mobile protocol; real HTTP/SQLite; no Android UI or LLM'}));
