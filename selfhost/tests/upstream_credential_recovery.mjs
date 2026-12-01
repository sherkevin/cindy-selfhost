// The unmodified v0.1.150 auth client keeps its account across a server restart,
// a refresh rotation, a logout and a fresh email verification.
// The fixture orchestrator supplies the loopback endpoints and the SMTP codes.
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {createRequire} from 'node:module';
import {createInterface} from 'node:readline/promises';
const {CindyAuthClient, AuthApiError}=createRequire(import.meta.url)(process.argv[2]);
const api=new URL(process.env.AUTH_TEST_API), chat=new URL(process.env.AUTH_TEST_CHAT);
for(const url of [api,chat]){assert.equal(url.protocol,'http:');assert.equal(url.hostname,'127.0.0.1');}
const email=process.env.AUTH_TEST_EMAIL;
const requests=[];
async function transport(url,options={}){
  assert.equal(new URL(url).origin,api.origin);
  const response=await fetch(url,{...options,redirect:'error'});
  requests.push([options.method??'GET',new URL(url).pathname,response.status]);
  return response;
}
function make(clientType){
  return new CindyAuthClient({baseUrl:api.href.replace(/\/$/,''),region:'global',deviceId:randomUUID(),
    clientType,locale:'en',capabilities:['signup_confirmation_v1'],fetch:transport});
}
// One computer is enough here: the service allows one code per address per minute,
// so a second sign-in would only wait on the same anti-abuse rule.
const machineA=make('desktop');
const mailbox=createInterface({input:process.stdin,terminal:false});
const lines=mailbox[Symbol.asyncIterator]();
async function ask(what){
  console.log(JSON.stringify({need:what}));
  const {value,done}=await lines.next();
  assert(!done,`Fixture closed while waiting for ${what}`);
  return value.trim();
}
async function nextCode(){
  const code=await ask('code');
  assert.match(code,/^\d{6}$/);
  return code;
}
const rejects401=p=>assert.rejects(p,error=>error instanceof AuthApiError&&error.statusCode===401);
async function chatMe(token){
  const response=await fetch(new URL('/v1/me',chat),{headers:{authorization:'Bearer '+token},redirect:'error'});
  requests.push(['GET','/v1/me',response.status]);
  return {status:response.status,body:response.status===200?await response.json():null};
}

// The desktop signs in with a code delivered through the fixture mailbox.
await machineA.requestCode('email',email);
const first=await machineA.verifyCode('email',email,await nextCode());
assert.equal(first.status,'ok');
assert.equal(first.membership.email,email);
const actor=first.membership.id;
assert.equal((await machineA.getMe(first.accessToken)).membership.id,actor);
assert.equal((await chatMe(first.accessToken)).body.actor.id,actor);

// The service process restarts on the same database. Stored credentials keep working,
// with no new code and no new sign-in on either computer.
await ask('restart');
assert.equal((await machineA.getMe(first.accessToken)).membership.id,actor);
assert.equal((await chatMe(first.accessToken)).status,200);

// A reloaded refresh credential still rotates into a working pair for the same account.
const refreshed=await machineA.refresh(first.refreshToken);
assert.equal(refreshed.membership.id,actor);
assert.notEqual(refreshed.refreshToken,first.refreshToken);
assert.equal((await chatMe(refreshed.accessToken)).status,200);
// Rotation retires the pair it replaced instead of leaving two live copies.
await rejects401(machineA.refresh(first.refreshToken));

// Ending one sign-in ends its credentials everywhere and leaves the other computer alone.
await machineA.logout(refreshed.accessToken);
await rejects401(machineA.getMe(refreshed.accessToken));
assert.equal((await chatMe(refreshed.accessToken)).status,401);
await rejects401(machineA.refresh(refreshed.refreshToken));

// The invalidated computer verifies the address again and lands on the same account.
// One code per address per minute is the service's real limit, so the scenario waits.
await new Promise(resolve => setTimeout(resolve, 62000));
await machineA.requestCode('email',email);
const again=await machineA.verifyCode('email',email,await nextCode());
assert.equal(again.membership.id,actor,'Re-verification must not create another account');
assert.equal(again.membership.email,email);
assert.equal((await machineA.getMe(again.accessToken)).membership.id,actor);
assert.equal((await chatMe(again.accessToken)).body.actor.id,actor);

console.log(JSON.stringify({result:'PASS',upstream:'v0.1.150',
  httpRequests:requests.length,
  credentialsSurviveRestart:true,refreshRotates:true,logoutEndsThatSignIn:true,
  reverifyKeepsAccount:true,chatActorStable:true,
  scope:'unmodified auth client over loopback HTTP with a real SMTP code pipe and a real service restart; no OS keychain, no GUI, no model'}));
