import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {createRequire} from 'node:module';
const {createChatServerClient,chatGroupView}=createRequire(import.meta.url)(process.argv[2]);
const base=new URL(process.env.TOPIC_BASE);assert.equal(base.hostname,'127.0.0.1');assert.equal(base.protocol,'https:');let requests=0;
function transport(token){return async(path,method='GET',body)=>{const r=await fetch(base.href+path,{method,headers:{authorization:'Bearer '+token,'content-type':'application/json'},body:body===undefined?undefined:JSON.stringify(body),redirect:'error'});requests++;const data=await r.json();if(!r.ok)throw Object.assign(new Error(data.error.code),{status:r.status});return data;};}
const a=transport(process.env.TOPIC_A),b=transport(process.env.TOPIC_B),A=createChatServerClient(a),B=createChatServerClient(b),room=process.env.TOPIC_ROOM,self=process.env.TOPIC_SELF;
const send=(client,text,threadRootId)=>client.send(room,{text,clientId:randomUUID(),mentions:{all:false,botIds:[]},...(threadRootId?{threadRootId}:{})});
const x=await send(A,'Topic one root'),y=await send(A,'Topic two root');const x1=await send(A,'UniqueAlpha reply',x.id),y1=await send(A,'UniqueBeta reply',y.id);
assert.deepEqual((await b(`/conversations/${room}/messages?threadRootId=${x.id}`)).map(m=>m.id),[x1.id]);
assert.deepEqual((await b(`/conversations/${room}/messages?threadRootId=${y.id}`)).map(m=>m.id),[y1.id]);
assert.deepEqual((await b(`/conversations/${room}/search?q=uniquealpha`)).map(m=>m.id),[x1.id]);
await B.react(room,x1.id,'👍',true,randomUUID());assert.deepEqual((await A.message(room,x1.id)).reactions,[{emoji:'👍',count:1,me:false}]);assert.deepEqual((await B.message(room,x1.id)).reactions,[{emoji:'👍',count:1,me:true}]);
console.log(JSON.stringify({phase:'existing thread separation, text search and cross-account reactions',result:'PASS',requests}));
try {await B.followThread(room,x.id,true,randomUUID());} catch(e){console.log(JSON.stringify({phase:'original client followThread',result:'FAIL',status:e.status,error:e.message,requests}));process.exit(1);}
const snapshot=await B.snapshot(room);assert.equal(snapshot.reads.find(r=>r.thread_key===x.id)?.following,true);assert.equal(snapshot.reads.find(r=>r.thread_key===x.id)?.read_seq,'0');assert.equal((await A.snapshot(room)).reads.find(r=>r.thread_key===x.id)?.following,undefined);
const backfill=await B.backfillThreads(room,snapshot,snapshot.messages);const all=[...new Map([...snapshot.messages,...backfill.messages].map(m=>[m.id,m])).values()];assert(all.some(m=>m.id===x1.id)&&all.some(m=>m.id===y1.id));const view=chatGroupView({snapshot:{...snapshot,messages:all},messages:all,before:null},self);assert.equal(view.threads.find(t=>t.rootId===x.id).following,true);assert.equal(view.threads.find(t=>t.rootId===x.id).unread.count,1);assert.equal(view.threads.find(t=>t.rootId===y.id).unread.count,1);
await b(`/conversations/${room}/read`,'POST',{operationId:randomUUID(),threadRootId:x.id,readSeq:x1.seq,following:true});assert.equal((await B.snapshot(room)).reads.find(r=>r.thread_key===x.id).read_seq,'0');await B.markRead(room,{snapshot,messages:[x1],threadRootId:x.id,before:null},[x1.id]);const read=await B.snapshot(room);assert.equal(read.reads.find(r=>r.thread_key===x.id)?.read_seq,x1.seq);assert.equal(read.reads.find(r=>r.thread_key===x.id)?.following,true);assert.equal(read.reads.find(r=>r.thread_key===y.id),undefined);
await B.followThread(room,x.id,false,randomUUID());const reset=await B.snapshot(room);assert.equal(reset.reads.find(r=>r.thread_key===x.id)?.following,false);assert.equal(reset.reads.find(r=>r.thread_key===x.id)?.read_seq,x1.seq);
console.log(JSON.stringify({phase:'original client follow, unread isolation, read and unfollow',result:'PASS',requests}));
