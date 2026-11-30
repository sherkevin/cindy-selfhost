import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { createRequire } from 'node:module';
import { createInterface } from 'node:readline/promises';
const require = createRequire(import.meta.url);
const [clientBundle, shareBundle, base] = process.argv.slice(2);
assert.equal(new URL(base).hostname,'127.0.0.1');
assert.equal(new URL(base).protocol,'https:');
const {createChatServerClient} = require(clientBundle);
const {createChatInviteShares} = require(shareBundle);
const [owner,guest,visitor] = JSON.parse(process.env.CINDY_INVITE_TEST_ACCOUNTS);
async function api(account,path,method='GET',body,actor) {
  const headers = {authorization:'Bearer '+account.token,'content-type':'application/json'};
  if (actor) headers['X-Chat-Actor'] = actor;
  const resp = await fetch(base + path,{method,headers,redirect:'error',body:body && JSON.stringify(body)});
  const data = await resp.json();
  if (!resp.ok) throw Object.assign(new Error(data.error.code),{status:resp.status});
  return data;
}
function mobile(account) {
  const shares = createChatInviteShares({
    baseUrl:()=>base,region:'global',realm:'global',current:()=>true,
    apiFetch:(path,options)=>{assert.equal(options.baseUrl,base);return api(account,path,options.method,options.body);},
  });
  return {
    shares, client:createChatServerClient((path,method,body,actor)=>api(account,'/v1'+path,method,body,actor),
                                         undefined,undefined,shares),
  };
}
const host = mobile(owner), member = mobile(guest), observer = mobile(visitor);
const bots = [];
for (const name of ['Technical lead','Review engineer']) bots.push((await api(owner,'/v1/actors','POST',
  {operationId:randomUUID(),kind:'bot',name,externalId:randomUUID()})).id);
const makeRoom = name => api(owner,'/v1/conversations','POST',{operationId:randomUUID(),kind:'group',name,participants:bots});
const room = (await makeRoom('Invitation fixture')).id;
const privateRoom = (await makeRoom('Unshared project')).id;
const id = randomUUID();
const invitation = await host.client.createInvite(room,owner.actorId,id);
assert.deepEqual(await host.client.createInvite(room,owner.actorId,id),invitation);
assert.equal(invitation.reusable,true);
assert.equal(invitation.expiresAt,null);
const shareId = new URL(invitation.link).pathname.split('/').at(-1);
assert.match(shareId,/^[A-Za-z0-9_-]{32}$/);
const token = await member.shares.resolve(shareId);
const preview = await member.client.previewInvite(token);
assert.equal(preview.joined,false);
assert.equal(preview.memberCount,3);
assert.equal(preview.memberAvatars.length,3);
assert.equal(preview.inviterName,'Synthetic group owner');
const notAllowed = err => [403,404].includes(err.status);
await assert.rejects(member.client.history(room),notAllowed);
// Browser driver gets a fixture-only opaque URL; the join token stays inside this process.
const waitBrowser = createInterface({input:process.stdin,terminal:false});
console.log(JSON.stringify({openPage:invitation.link}));
for await (const line of waitBrowser) { assert.equal(line,'browser-ready'); break; }
waitBrowser.close();
const joinOp = randomUUID();
assert.equal((await member.client.acceptInvite(token,joinOp)).groupId,room);
assert.equal((await member.client.acceptInvite(token,joinOp)).groupId,room);
assert.equal((await member.client.previewInvite(token)).joined,true);
await observer.client.acceptInvite(token,randomUUID());
assert.equal((await member.client.previewInvite(token)).memberCount,5);
await assert.rejects(member.client.history(privateRoom),notAllowed);
await assert.rejects(member.client.createInvite(room,guest.actorId,randomUUID()),notAllowed);
await assert.rejects(member.client.revokeInvite(room,guest.actorId,invitation.link,randomUUID()),notAllowed);
const roomPolicy = async value => {
  const {snapshot} = await host.client.groupSettings(room);
  const change = {type:'update',expectedRevision:snapshot.room.revision,allowMemberInvites:value};
  const operation = randomUUID();
  const result = await host.client.manageGroup(room,owner.actorId,change,operation);
  assert.deepEqual(await host.client.manageGroup(room,owner.actorId,change,operation),result);
  assert.equal((await host.client.groupSettings(room)).snapshot.room.allow_member_invites,value);
};
await roomPolicy(true);
const memberInvite = await member.client.createInvite(room,guest.actorId,randomUUID());
assert.notEqual(memberInvite.link,invitation.link);
const secondToken = await observer.shares.resolve(new URL(memberInvite.link).pathname.split('/').at(-1));
assert.equal((await observer.client.previewInvite(secondToken)).inviterName,'Guest A');
await assert.rejects(member.client.revokeInvite(room,guest.actorId,invitation.link,randomUUID()),notAllowed);
await roomPolicy(false);
await assert.rejects(observer.client.previewInvite(secondToken),notAllowed);
const post = await member.client.send(room,{clientId:randomUUID(),text:'Joined via the self-hosted invitation.',
                                         mentions:{all:false,botIds:[]}});
assert.equal((await host.client.message(room,post.id)).authorId,guest.actorId);
await api(owner,'/v1/conversations/'+room+'/members','POST',{action:'remove',actorId:guest.actorId,operationId:randomUUID()});
await assert.rejects(member.client.history(room),notAllowed);
const later = await host.client.send(room,{clientId:randomUUID(),text:'After removal.',mentions:{all:false,botIds:[]}});
await assert.rejects(member.client.message(room,later.id),notAllowed);
await assert.rejects(member.client.acceptInvite(token,joinOp),notAllowed);
await host.client.revokeInvite(room,owner.actorId,invitation.link,randomUUID());
await assert.rejects(member.shares.resolve(shareId));
await assert.rejects(member.client.acceptInvite(token,randomUUID()),notAllowed);
assert.equal((await observer.client.message(room,post.id)).id,post.id);
assert.equal((await fetch(invitation.link)).status,404);
console.log(JSON.stringify({result:'PASS',accounts:3,groups:2,partners:2,originalMobileShareClient:true,
  retrySameLink:true,previewBeforeJoining:true,reusable:true,memberInviteToggle:true,removedAccountDenied:true,
  revokedLinkDenied:true,otherProjectDenied:true,existingMemberRetained:true}));
