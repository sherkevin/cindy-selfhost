// One client phase per process. The orchestrator supplies a bundled copy of the
// unmodified v0.1.150 auth client, the Host's real safeStorage credential store
// and the real service endpoints. Nothing here reads or writes a user profile.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {createInterface} from 'node:readline/promises';
import {pathToFileURL} from 'node:url';

const [bundle, phase]=process.argv.slice(2);
const {
  CindyAuthClient, AuthApiError, parseAuthSessionRecord,
  createCredentialStore, readAdoptedSessionState, getOrCreateHostDeviceId,
  serializeHostSession, refreshHostSession, hostAccountVaultLock,
  AUTH_SESSION_KEY,
}=await import(pathToFileURL(bundle).href);

const api=new URL(process.env.AUTH_TEST_API);
const chat=new URL(process.env.AUTH_TEST_CHAT);
const email=process.env.AUTH_TEST_EMAIL;
const profile=process.env.AUTH_TEST_PROFILE;
const keyringApplication=process.env.CINDY_HOST_KEYRING_APPLICATION;
assert.equal(api.protocol,'http:');
assert.equal(api.hostname,'127.0.0.1');
assert.equal(chat.origin,api.origin);

const requests=[];
async function transport(url,options={}){
  const target=new URL(url);
  assert.equal(target.origin,api.origin);
  const response=await fetch(url,{...options,redirect:'error'});
  requests.push([options.method??'GET',target.pathname,response.status]);
  return response;
}
const deviceId=getOrCreateHostDeviceId(profile);
const client=new CindyAuthClient({baseUrl:api.href.replace(/\/$/,''),region:'global',deviceId,
  clientType:'desktop',locale:'en',capabilities:['signup_confirmation_v1'],fetch:transport});
const store=await createCredentialStore({userDataDir:profile,keyringApplication});
const tag=id=>createHash('sha256').update(id).digest('hex').slice(0,16);
const expected=process.env.AUTH_TEST_ACCOUNT_TAG||null;
const lines=createInterface({input:process.stdin,terminal:false})[Symbol.asyncIterator]();
async function nextCode(){
  console.log(JSON.stringify({need:'code'}));
  const {value,done}=await lines.next();
  assert(!done,'The fixture closed while waiting for a verification code');
  const code=value.trim();
  assert.match(code,/^\d{6}$/);
  return code;
}
async function chatIdentity(token){
  const response=await fetch(new URL('/v1/me',chat),{headers:{authorization:'Bearer ' + token},redirect:'error'});
  requests.push(['GET','/v1/me',response.status]);
  assert.equal(response.status,200);
  return response.json();
}
async function refreshStoredSession(){
  return refreshHostSession({store,refresh:token=>client.refresh(token),
    withVaultLock:hostAccountVaultLock(profile),buildRegion:'global'});
}
function report(result,extra={}){
  console.log(JSON.stringify({result,deviceIdStable:getOrCreateHostDeviceId(profile)===deviceId,
    requests:requests.length,...extra}));
}

if(phase==='login'){
  await client.requestCode('email',email);
  const pair=await client.verifyCode('email',email,await nextCode());
  assert.equal(pair.status,'ok');
  assert.equal(pair.membership.email,email);
  store.write(AUTH_SESSION_KEY,serializeHostSession('global',pair.refreshToken,deviceId));
  const me=await client.getMe(pair.accessToken);
  assert.equal(me.membership.id,pair.membership.id);
  const chatMe=await chatIdentity(pair.accessToken);
  assert.equal(chatMe.actor.id,pair.membership.id);
  report('signed-in',{accountTag:tag(pair.membership.id),chatActorMatches:true});
}else if(phase==='reload'){
  const adopted=await readAdoptedSessionState({userDataDir:profile,keyringApplication});
  assert.deepEqual(adopted,{authenticated:true,realm:'global'});
  const refreshed=await refreshStoredSession();
  assert.equal(refreshed.rotated,true);
  const me=await client.getMe(refreshed.sessionToken);
  assert.equal(tag(me.membership.id),expected,'The reloaded credential named another account');
  const chatMe=await chatIdentity(refreshed.sessionToken);
  assert.equal(chatMe.actor.id,me.membership.id);
  report('reloaded-after-client-restart',{adopted:true,rotated:true,sameAccount:true,chatActorMatches:true});
}else if(phase==='lapsed'){
  const raw=store.read(AUTH_SESSION_KEY);
  assert(parseAuthSessionRecord(raw),'The stored session record disappeared');
  let rejected=false;
  try{await refreshStoredSession();}
  catch(error){
    rejected=error instanceof AuthApiError&&error.statusCode===401;
    if(!rejected)throw error;
  }
  assert.equal(rejected,true,'A revoked sign-in must be a definitive 401');
  await client.requestCode('email',email);
  const pair=await client.verifyCode('email',email,await nextCode());
  assert.equal(pair.status,'ok');
  assert.equal(tag(pair.membership.id),expected,'Re-verification created another account');
  store.write(AUTH_SESSION_KEY,serializeHostSession('global',pair.refreshToken,deviceId));
  const me=await client.getMe(pair.accessToken);
  const chatMe=await chatIdentity(pair.accessToken);
  assert.equal(chatMe.actor.id,me.membership.id);
  assert.equal(me.membership.id,pair.membership.id);
  report('reverified-after-expiry',{sameAccount:true,chatActorMatches:true});
}else if(phase==='final'){
  const refreshed=await refreshStoredSession();
  const me=await client.getMe(refreshed.sessionToken);
  assert.equal(tag(me.membership.id),expected);
  report('reloaded-again',{sameAccount:true,rotated:refreshed.rotated});
}else if(phase==='unavailable'){
  let code=null;
  try{
    await createCredentialStore({userDataDir:profile,
      keyringApplication:process.env.AUTH_TEST_MISSING_KEYRING_APPLICATION});
  }catch(error){code=error?.code??null;}
  assert.equal(code,'CREDENTIAL_STORE_UNAVAILABLE','An unreadable keyring must fail closed');
  console.log(JSON.stringify({result:'keyring-unavailable',failClosed:true,code}));
}else{
  throw new Error('Unknown phase: '+phase);
}
