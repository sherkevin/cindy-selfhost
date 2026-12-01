// Two independent human identities use the original v0.1.150 mobile upload and chat client.
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {join} from 'node:path';
import {createHash,randomUUID} from 'node:crypto';
const require=createRequire(import.meta.url),root=process.argv[2];
const {createChatServerUpload}=require(join(root,'upload.cjs'));
const {createChatServerClient}=require(join(root,'client.cjs'));
const origin=new URL(process.env.CHAT_MEDIA_TEST_ORIGIN),storage=new URL(process.env.CHAT_MEDIA_TEST_S3),room=process.env.CHAT_MEDIA_TEST_ROOM;
for(const url of [origin,storage]){assert.equal(url.hostname,'127.0.0.1');assert.equal(url.protocol,'https:');}
const ownerToken=process.env.CHAT_MEDIA_TEST_TOKEN,guestToken=process.env.CHAT_MEDIA_TEST_GUEST_TOKEN,guestId=process.env.CHAT_MEDIA_TEST_GUEST;
assert.notEqual(ownerToken,guestToken);
let requests=0;const statuses={};
const transport=token=>async(path,method='GET',body,actor,signal)=>{
  const headers={authorization:'Bearer '+token,...(body!==undefined?{'content-type':'application/json'}:{}),...(actor?{'X-Chat-Actor':actor}:{})};
  const res=await fetch(origin.href.replace(/\/$/,'')+'/v1'+path,{method,headers,signal,redirect:'error',body:body===undefined?undefined:JSON.stringify(body)});
  requests++;statuses[res.status]=(statuses[res.status]??0)+1;
  const value=await res.json();if(!res.ok)throw Object.assign(new Error(value.error?.code),{status:res.status});return value;
};
const a=transport(ownerToken),b=transport(guestToken),owner=createChatServerClient(a),guest=createChatServerClient(b);
const text=Buffer.from('Synthetic attachment: group review draft.','utf8');
const image=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEklEQVR4nGP4z8DAAMIM/4EAAB/uBfsL2WiLAAAAAElFTkSuQmCC','base64');
const fixtures=new Map([['review.txt',{bytes:text,mimeType:'text/plain'}],['image.png',{bytes:image,mimeType:'image/png'}]]),putUrls=new Map();
const upload=createChatServerUpload({request:a,current:()=>true,operationId:randomUUID,put:async(url,uri,mimeType)=>{
  assert.equal(new URL(url).origin,storage.origin);const f=fixtures.get(uri);assert.equal(mimeType,f.mimeType);
  putUrls.set(uri,url);const response=await fetch(url,{method:'PUT',headers:{'Content-Type':mimeType},body:f.bytes,redirect:'error'});assert.equal(response.status,200);
}});
const attachments=[];
for(const [name,f] of fixtures){attachments.push(await upload(room,{name,size:f.bytes.length,mimeType:f.mimeType},name));}
const msg=await owner.send(room,{clientId:randomUUID(),text:'Two synthetic attachments.',attachments,mentions:{all:false,botIds:[]}});
assert.equal(msg.content.filter(c=>c.type==='media').length,2);
for(const x of attachments)await assert.rejects(guest.media(room,x.id),e=>e.status===403);
const invite=(await a('/conversations/'+room+'/invite-links','POST',{operationId:randomUUID()})).token;
assert.equal((await guest.previewInvite(invite)).joined,false);assert.equal((await guest.acceptInvite(invite,randomUUID())).groupId,room);
assert.equal((await guest.history(room)).messages[0].id,msg.id);
const grants=new Map(),proof=[];
for(const x of attachments){
 const f=fixtures.get(x.name);const metadata=await guest.media(room,x.id,undefined,{thumbnail:x.name==='image.png'});
 assert.equal(metadata.name,x.name);assert.equal(metadata.mimeType,f.mimeType);assert.equal(metadata.size,f.bytes.length);assert.equal(metadata.category,x.name==='image.png'?'image':'file');assert(!metadata.thumbnail);
 const response=await fetch(metadata.url,{redirect:'error'});assert.equal(response.status,200);assert.equal(response.headers.get('content-disposition'),x.name==='image.png'?'inline':'attachment');assert.equal(response.headers.get('content-type'),x.name==='image.png'?'image/png':'application/octet-stream');
 const received=Buffer.from(await response.arrayBuffer());assert.deepEqual(received,f.bytes);grants.set(x.name,metadata.url);proof.push({name:x.name,bytes:received.length,sha256:createHash('sha256').update(received).digest('hex'),category:metadata.category,disposition:response.headers.get('content-disposition')});
}
const partial=await fetch(grants.get('review.txt'),{headers:{Range:'bytes=1-5'}});assert.equal(partial.status,206);assert.deepEqual(Buffer.from(await partial.arrayBuffer()),text.subarray(1,6));
const changed=await fetch(putUrls.get('review.txt'),{method:'PUT',headers:{'Content-Type':'text/plain'},body:Buffer.alloc(text.length,65)});assert.equal(changed.status,200);assert.deepEqual(Buffer.from(await (await fetch(grants.get('review.txt'))).arrayBuffer()),text);
const unrelated=(await a('/conversations','POST',{operationId:randomUUID(),kind:'group',name:'Unrelated fixture',participants:[]})).id;
await assert.rejects(owner.media(unrelated,attachments[0].id),e=>e.status===404);
await a('/conversations/'+room+'/members','POST',{operationId:randomUUID(),action:'remove',actorId:guestId});
for(const x of attachments){assert.equal((await fetch(grants.get(x.name))).status,403);await assert.rejects(guest.media(room,x.id),e=>e.status===403);}
for(const x of attachments){const metadata=await owner.media(room,x.id);assert.deepEqual(Buffer.from(await (await fetch(metadata.url)).arrayBuffer()),fixtures.get(x.name).bytes);}
console.log(JSON.stringify({result:'PASS',source:'original mobile createChatServerUpload/send/media/invite',objectStore:'SeaweedFS 4.56',independentHumanAccounts:2,groups:2,groupRequests:requests,groupStatuses:statuses,attachments:proof,rangeStatus:206,removedMemberStatus:403,prejoinDenied:true,oldGrantsDenied:true,newGrantsDenied:true,ownerUnchanged:true,crossRoomDenied:true,sealedBytesPreserved:true,scope:'actual HTTPS/S3/SQLite and original client methods; no native UI/cache or dedicated thumbnail generation'}));
