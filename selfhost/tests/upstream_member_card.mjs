// The unmodified v0.1.150 mobile client names one member for one group, and shows that name.
// This client uploads group avatars through the account's public asset service, which this
// fixture does not run; the picture write therefore uses the documented route, while every read,
// the own-name write and the reset go through the client's own code.
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {createRequire} from 'node:module';
const require=createRequire(import.meta.url), bundle=process.argv[2];
const {createChatServerClient, chatGroupView}=require(bundle);
const base=new URL(process.env.CARD_BASE);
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
const person=transport(process.env.CARD_TOKEN), owner=transport(process.env.CARD_OWNER_TOKEN);
const client=createChatServerClient(person);
const self=process.env.CARD_SELF, group=process.env.CARD_GROUP;
// The member page the client renders, built by the client's own projection from a real snapshot.
async function shown() {
  const snapshot=await client.snapshot(group);
  const view=chatGroupView({snapshot,messages:snapshot.messages,before:null},self);
  return {snapshot,view,mine:view.members.find(m=>m.actorId===self)};
}
const me=await person('/me');
assert.equal(me.actor.id,self);
assert.equal(me.capabilities.groupMemberAvatar,1);

// A message written before the rename keeps the text and the author it was stored with.
const earlier=await person(`/conversations/${group}/messages`,'POST',{operationId:randomUUID(),
  content:[{type:'text',text:'Sent before the rename'}]});

// This person picks the name the group sees. The client's own group-management path writes it.
let state=await shown();
assert.equal(state.mine.name,'Fixture person');
assert.equal(state.mine.nickname,null);
assert.equal(state.mine.avatar,'cindy://avatar/preset/lizi');
await client.manageGroup(group,undefined,{type:'nickname',actorId:self,nickname:'  Nana 本群  '},randomUUID());
state=await shown();
assert.equal(state.mine.name,'Nana 本群');
assert.equal(state.mine.nickname,'Nana 本群');
assert.equal(state.mine.displayName,'Fixture person');
// The plain roster endpoint carries the same projection, for anything that reads it directly.
const roster=(await client.members(group)).find(m=>m.id===self);
assert.equal(roster.name,'Nana 本群');
assert.equal(roster.displayName,'Fixture person');

// The stored message still carries the account name, while the page shows the current one for
// both the old and the new message because the roster is what resolves an author's name.
await client.send(group,{text:'I am here.',clientId:randomUUID(),mentions:{all:false,botIds:[]}});
state=await shown();
assert.equal(state.snapshot.messages.find(m=>m.id===earlier.id).author.name,'Fixture person');
assert.equal(state.view.messages.find(m=>m.id===earlier.id).authorName,'Nana 本群');
assert.equal(state.view.messages.filter(m=>m.authorBotId===self).length,2);

// The group picture overrides the account picture in this group only.
await person(`/conversations/${group}/nickname`,'POST',{operationId:randomUUID(),actorId:self,avatar:'cindy://avatar/preset/dash'});
state=await shown();
assert.equal(state.mine.groupAvatar,'cindy://avatar/preset/dash');
assert.equal(state.mine.avatar,'cindy://avatar/preset/dash');
assert.equal((await owner(`/conversations/${group}/members`)).find(m=>m.id===self).groupAvatar,
  'cindy://avatar/preset/dash');

// Resetting through the client's own action returns the account picture and keeps the name.
await client.manageGroup(group,undefined,{type:'avatar',actorId:self,avatar:null},randomUUID());
state=await shown();
assert.equal(state.mine.groupAvatar,null);
assert.equal(state.mine.avatar,'cindy://avatar/preset/lizi');
assert.equal(state.mine.name,'Nana 本群');

// Nobody else can rename this person, and clearing the name returns the account identity.
await assert.rejects(owner(`/conversations/${group}/nickname`,'POST',{operationId:randomUUID(),actorId:self,
  nickname:'Somebody else'}),error=>error.status===403&&error.message==='ACTOR_NOT_OWNED');
await client.manageGroup(group,undefined,{type:'nickname',actorId:self,nickname:''},randomUUID());
state=await shown();
assert.equal(state.mine.name,'Fixture person');
assert.equal(state.mine.nickname,null);
assert.equal((await person('/me')).actor.name,'Fixture person');
console.log(JSON.stringify({result:'PASS',upstream:'v0.1.150',httpRequests,namedForGroup:true,accountNameKept:true,
  historyTextKept:true,avatarOverridesOnlyHere:true,resetRestoresAccount:true,outsiderRejected:true,
  scope:'unmodified mobile client reads, own-name write and avatar reset; group picture and account picture seeded over documented routes; no native UI, public-avatar upload service or real model'}));
