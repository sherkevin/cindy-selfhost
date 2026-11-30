import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { join } from 'node:path';
import { createHash, randomUUID } from 'node:crypto';

const require = createRequire(import.meta.url);
const { createChatServerUpload } = require(join(process.argv[2],'upload.cjs'));
const { createChatServerClient } = require(join(process.argv[2],'client.cjs'));
const origin = process.env.CHAT_MEDIA_TEST_ORIGIN;
const room = process.env.CHAT_MEDIA_TEST_ROOM;
const bot = process.env.CHAT_MEDIA_TEST_BOT;
const bytes = Buffer.from('Synthetic attachment: group review draft.','utf8');
let putUrl;
const responses = [];
async function request(path, method = 'GET', body, actor) {
  const res = await fetch(origin+'/v1'+path, {method, headers:{
    authorization:'Bearer '+process.env.CHAT_MEDIA_TEST_TOKEN, ...(actor ? {'X-Chat-Actor':actor} : {}),
    ...(body ? {'content-type':'application/json'} : {}),
  }, body:body ? JSON.stringify(body) : undefined});
  const value = await res.json();
  if (!res.ok) throw new Error(method + ' failed: ' + res.status + ' ' + value.error?.code);
  responses.push(res.status);
  return value;
}
const upload = createChatServerUpload({
  request, current:() => true, operationId:randomUUID,
  put:async (url, _uri, type) => {
    putUrl = url;
    assert.equal(new URL(url).origin, process.env.CHAT_MEDIA_TEST_S3);
    const response = await fetch(url,{method:'PUT',headers:{'Content-Type':type},body:bytes,redirect:'error'});
    assert.equal(response.status,200);
  },
});
const attachment = await upload(room, {name:'review.txt',size:bytes.length,mimeType:'text/plain'}, 'fixture');
const mobile = createChatServerClient(request);
const message = await mobile.send(room,{clientId:randomUUID(),text:'See attached.',attachments:[attachment],mentions:{all:false,botIds:[]}});
assert.equal(message.content.at(-1).mediaId, attachment.id);
const other = createChatServerClient((path, method, body) => request(path,method,body,bot));
const metadata = await other.media(room,attachment.id);
assert.equal(metadata.name,'review.txt');
const first = await fetch(metadata.url);
assert.equal(first.status,200);
const returned = Buffer.from(await first.arrayBuffer());
assert.deepEqual(returned,bytes);
const partial = await fetch(metadata.url,{headers:{Range:'bytes=1-5'}});
assert.equal(partial.status,206);
assert.deepEqual(Buffer.from(await partial.arrayBuffer()),bytes.subarray(1,6));
// PUT capability may remain valid briefly. Reads always address the sealed object version.
const changed = await fetch(putUrl,{method:'PUT',headers:{'Content-Type':'text/plain'},body:Buffer.alloc(bytes.length,65)});
assert.equal(changed.status,200);
assert.deepEqual(Buffer.from(await (await fetch(metadata.url)).arrayBuffer()),bytes);
await request('/conversations/'+room+'/members','POST',{operationId:randomUUID(),action:'remove',actorId:bot});
assert.equal((await fetch(metadata.url)).status,403);
console.log(JSON.stringify({result:'PASS',client:'Cindy v0.1.150 createChatServerUpload/send/media',
  objectStore:'SeaweedFS',bytes:bytes.length,digest:createHash('sha256').update(returned).digest('hex'),
  groupRequests:responses.length,rangeStatus:partial.status,removedMemberStatus:403,sealedBytesPreserved:true}));
