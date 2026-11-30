import { test, after, before } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import https from 'node:https';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { execFileSync } from 'node:child_process';
const require = createRequire(import.meta.url);
const root = fileURLToPath(new URL('../../', import.meta.url));
const scratch = fs.mkdtempSync(path.join(os.tmpdir(), 'native-ca-'));
const openssl = process.env.OPENSSL || 'openssl';
const modulePath = path.join(root, 'apps/desktop/src/main/nativeServiceTransport.ts');
const esbuild = require(process.env.ESBUILD_MODULE || 'esbuild');
const code = esbuild.transformSync(fs.readFileSync(modulePath, 'utf8'), {loader:'ts',format:'cjs'}).code;
const requests = [], fallback = [];
const servers = [];
let api, profile;
function ssl(...args) { execFileSync(openssl,args,{cwd:scratch,stdio:'pipe'}); }
function moduleFor(value) {
 const target = {exports:{}};
 const get = id => {
  if (id === '@cindy/maker-shared/client-endpoints') return {nativeEndpointProfile:value};
  if (id === 'electron') return {net:{fetch:async input => {fallback.push(String(input));return new Response('system');}}};
  return require(id);
 };
 new Function('require','module','exports',code)(get,target,target.exports);
 return target.exports;
}
async function runServer(host, cert, key) {
 const socket = https.createServer({cert:fs.readFileSync(path.join(scratch,cert)),key:fs.readFileSync(path.join(scratch,key))},(req,res)=>{
  requests.push(req.url);
  if (req.url === '/redirect') { res.writeHead(302,{Location:'/redirect-followed'}); res.end(); }
  else if (req.url === '/big') {res.end(Buffer.alloc(1024*1024 + 1));}
  else if (req.url === '/send') {const data=[];req.on('data', c=>data.push(c));req.on('end',()=>res.end(Buffer.concat(data)));}
  else res.end('owned');
 });
 await new Promise((resolve,reject)=>socket.once('error',reject).listen(0,host,resolve));
 servers.push(socket);
 return 'https://' + host + ':' + socket.address().port;
}
before(async()=>{
 ssl('req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN=Native test root','-addext','basicConstraints=critical,CA:TRUE','-keyout','ca.key','-out','ca.pem');
 ssl('req','-new','-newkey','rsa:2048','-nodes','-subj','/CN=127.0.0.1','-keyout','leaf.key','-out','leaf.csr');
 fs.writeFileSync(path.join(scratch,'ext.cnf'),'basicConstraints=critical,CA:FALSE\nsubjectAltName=IP:127.0.0.1\nextendedKeyUsage=serverAuth\n');
 ssl('x509','-req','-in','leaf.csr','-CA','ca.pem','-CAkey','ca.key','-CAcreateserial','-days','1','-extfile','ext.cnf','-out','leaf.pem');
 ssl('req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN=Other private root','-addext','subjectAltName=IP:127.0.0.1','-keyout','other.key','-out','other.pem');
 profile={global:await runServer('127.0.0.1','leaf.pem','leaf.key'),cn:await runServer('127.0.0.2','leaf.pem','leaf.key'),sharedChatOrigin:await runServer('127.0.0.1','other.pem','other.key')};
 process.env.OPEN_CINDY_DESKTOP_CA_FILE=path.join(scratch,'ca.pem');
 api=moduleFor(profile);
});
after(async()=>{
 delete process.env.OPEN_CINDY_DESKTOP_CA_FILE;
 await Promise.all(servers.map(s=>new Promise(resolve=>{s.close(resolve);s.closeAllConnections();})));
 fs.rmSync(scratch,{recursive:true,force:true});
});
test('the custom origin can send a method, body and request object over authenticated TLS',async()=>{
 const response=await api.fetchDesktopService(new Request(profile.global+'/send',{method:'POST',body:'hello'}));
 assert.equal(await response.text(),'hello');
 assert.equal(api.nativeSocketTrust(profile.global.replace('https:','wss:')).rejectUnauthorized,true);
});
test('another IP or an untrusted issuer is rejected before HTTP reaches the server',async()=>{
 await assert.rejects(api.fetchDesktopService(profile.cn+'/name-mismatch'),e=>e.cause?.code==='ERR_TLS_CERT_ALTNAME_INVALID');
 await assert.rejects(api.fetchDesktopService(profile.sharedChatOrigin+'/untrusted'),e=>['DEPTH_ZERO_SELF_SIGNED_CERT','SELF_SIGNED_CERT_IN_CHAIN'].includes(e.cause?.code));
 assert.equal(requests.includes('/untrusted'),false);
 assert.equal(requests.includes('/name-mismatch'),false);
});
test('the source rejects all redirects and a manifest over one MiB',async()=>{
 await assert.rejects(api.fetchDesktopService(profile.global+'/redirect'));
 assert.equal(requests.includes('/redirect-followed'),false);
 assert.deepEqual(await api.fetchPrivateManifest(profile.global+'/manifest',2000),{ok:true,text:'owned'});
 assert.deepEqual(await api.fetchPrivateManifest(profile.global+'/big',2000),{ok:false,detail:'oversized'});
});
test('unconfigured origins and upstream builds use the system transport without any private trust',async()=>{
 assert.equal(api.nativeSocketTrust('wss://outside.example'),undefined);
 assert.equal(await (await api.fetchDesktopService('https://outside.example')).text(),'system');
 assert.equal(await (await moduleFor(null).fetchDesktopService(profile.global)).text(),'system');
 assert.deepEqual(fallback,['https://outside.example',profile.global]);
});
