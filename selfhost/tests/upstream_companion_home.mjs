// The unmodified v0.1.150 desktop companion-home registration, run against this server.
// The client's own registerCompanionHomes() (apps/desktop/src/main/companion-cloud/homes.ts)
// claims empty homes with a compare-and-set against null, and adopts the winner of a lost race.
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {createRequire} from 'node:module';
const require=createRequire(import.meta.url), bundle=process.argv[2];
const {registerCompanionHomes}=require(bundle);
const base=new URL(process.env.HOME_BASE);
assert.equal(base.hostname,'127.0.0.1');assert.equal(base.protocol,'https:');
const logA=[], logB=[];
function transport(token, log) {
  return async(path,method='GET',body,actor)=>{
    const headers={authorization:'Bearer '+token,'content-type':'application/json'};
    if(actor)headers['X-Chat-Actor']=actor;
    const res=await fetch(base.href+path,{method,headers,redirect:'error',body:body===undefined?undefined:JSON.stringify(body)});
    log.push({method,path});
    const data=await res.json();
    if(!res.ok)throw Object.assign(new Error(data.error.code),{status:res.status,details:data.error.details});
    return data;
  };
}
const a=transport(process.env.HOME_TOKEN_A,logA), b=transport(process.env.HOME_TOKEN_B,logB);
const LAPTOP='laptop-a', DESKTOP='desktop-b';
const patches=log=>log.filter(entry=>entry.method==='PATCH').length;

// Two computers signed in to the same account. Each learns its own name from /me.
const meA=await a('/me'), meB=await b('/me');
assert.equal(meA.deviceId,LAPTOP);
assert.equal(meB.deviceId,DESKTOP);
assert.equal(meA.capabilities.companionHome,true);
// chatServer.ts:1346 — the feature is on only with the capability and a known device.
assert.equal(meA.capabilities?.companionHome===true&&!!meA.deviceId,true);
assert.equal(meB.capabilities?.companionHome===true&&!!meB.deviceId,true);

// Companions registered by this account: two claimable, one retired, one demoted here.
async function companion(externalId,name) {
  return a('/actors','POST',{operationId:randomUUID(),kind:'bot',externalId,name});
}
const one=await companion('companion-one','One');
const two=await companion('companion-two','Two');
const retired=await companion('companion-retired','Retired');
const demoted=await companion('companion-demoted','Demoted');
const three=await companion('companion-three','Three');
await a(`/actors/${retired.id}`,'PATCH',{disabled:true,homeDeviceId:null,expectedHomeDeviceId:null});
const ids=['companion-one','companion-two','companion-retired','companion-demoted','companion-three'];
const isDemoted=id=>id==='companion-demoted';

// Both computers read the actor list before either writes, so both see empty homes.
const actorsA=await a('/actors');
const actorsB=await b('/actors');

// This computer claims the companions it runs. Retired and demoted copies are left alone.
let before=patches(logA);
await registerCompanionHomes({api:a,selfDeviceId:LAPTOP,actors:actorsA,botIds:ids,isDemoted});
assert.equal(patches(logA)-before,3); // one, two and three; the other two are skipped
const home=id=>actorsA.find(actor=>actor.externalId===id).homeDeviceId;
assert.equal(home('companion-one'),LAPTOP);
assert.equal(home('companion-two'),LAPTOP);
assert.equal(home('companion-three'),LAPTOP);
assert.equal(home('companion-retired'),null);
assert.equal(home('companion-demoted'),null);

// The other computer's stale list loses the race and adopts the winner the server names.
before=patches(logB);
await registerCompanionHomes({api:b,selfDeviceId:DESKTOP,actors:actorsB,botIds:ids,isDemoted});
assert.equal(patches(logB)-before,3);
const shown=id=>actorsB.find(actor=>actor.externalId===id).homeDeviceId;
assert.equal(shown('companion-one'),LAPTOP);
assert.equal(shown('companion-two'),LAPTOP);
assert.equal(shown('companion-three'),LAPTOP);
assert.equal(shown('companion-demoted'),null);
// The server kept exactly one winner; the loser changed nothing.
const truth=Object.fromEntries((await a('/actors')).map(actor=>[actor.externalId,actor.homeDeviceId]));
assert.equal(truth['companion-one'],LAPTOP);
assert.equal(truth['companion-two'],LAPTOP);
assert.equal(truth['companion-retired'],null);

// A companion that already has a home is not touched by a later registration pass.
const freshA=await a('/actors');
before=patches(logA);
await registerCompanionHomes({api:a,selfDeviceId:LAPTOP,actors:freshA,botIds:ids,isDemoted});
assert.equal(patches(logA)-before,0);

// Handing one companion to the other computer quotes the home the caller saw.
const moved=await a(`/actors/${one.id}`,'PATCH',{homeDeviceId:DESKTOP,expectedHomeDeviceId:LAPTOP});
assert.equal(moved.homeDeviceId,DESKTOP);
assert.equal((await b('/actors')).find(actor=>actor.id===one.id).homeDeviceId,DESKTOP);

// A first claim is this computer naming itself: a foreign device is refused outright.
const four=await companion('companion-four','Four');
await assert.rejects(a(`/actors/${four.id}`,'PATCH',{homeDeviceId:'someone-elses-computer',expectedHomeDeviceId:null}),
  error=>error.status===403&&error.message==='HOME_DEVICE_MISMATCH');
assert.equal((await a('/actors')).find(actor=>actor.id===four.id).homeDeviceId,null);
// The same computer then claims it with its own name.
assert.equal((await a(`/actors/${four.id}`,'PATCH',{homeDeviceId:LAPTOP,expectedHomeDeviceId:null})).homeDeviceId,LAPTOP);
// Releasing a home returns it to empty, and the next registration can claim it again.
const released=await a(`/actors/${two.id}`,'PATCH',{homeDeviceId:null,expectedHomeDeviceId:LAPTOP});
assert.equal(released.homeDeviceId,null);
await registerCompanionHomes({api:b,selfDeviceId:DESKTOP,actors:await b('/actors'),
  botIds:['companion-two'],isDemoted:()=>false});
assert.equal((await a('/actors')).find(actor=>actor.id===two.id).homeDeviceId,DESKTOP);
console.log(JSON.stringify({result:'PASS',upstream:'v0.1.150',
  httpRequests:logA.length+logB.length,
  deviceNamedByMe:true,claimsEmptyHomes:true,skipsRetiredAndDemoted:true,adoptsConflictWinner:true,
  handoverQuotesCurrentHome:true,foreignFirstClaimRejected:true,releaseIsClaimable:true,
  scope:'unmodified desktop companion-home registration over real HTTPS; no GUI, no device-link service, no model'}));
