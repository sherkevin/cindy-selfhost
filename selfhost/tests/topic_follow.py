import asyncio,json,os,ssl,subprocess,tempfile,sys,time
from pathlib import Path
from uuid import uuid4
from aiohttp.test_utils import TestServer
from upstream_mobile import Store,build_app,build_client
async def run(folder):
    bundle=build_client(Path(sys.argv[1]),folder,sys.argv[2],presentation=True)
    path=folder/'topic.sqlite'; db=Store(path)
    a=db.auth.enroll('topic-a@example.invalid','Topic A')['actorId']; b=db.auth.enroll('topic-b@example.invalid','Topic B')['actorId']
    tokens=[db.auth.personal_login(x,str(uuid4()),'mobile',int(time.time()))['accessToken'] for x in (a,b)]
    room=db.create_room(a,{'kind':'group','name':'Topic acceptance','participants':[]})['id']
    db.db.execute("INSERT INTO members VALUES(?,?,'member')",(room,b)); db.notify_members_changed(room,[b],[a]); db.db.close()
    cert,key=folder/'cert.pem',folder/'key.pem'
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN=127.0.0.1','-addext','subjectAltName=IP:127.0.0.1','-keyout',str(key),'-out',str(cert)],check=True,capture_output=True)
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);ctx.load_cert_chain(cert,key)
    s=TestServer(build_app(path),host='127.0.0.1');await s.start_server(ssl=ctx)
    try:
        env={**os.environ,'NODE_EXTRA_CA_CERTS':str(cert),'TOPIC_BASE':str(s.make_url('/v1')),'TOPIC_A':tokens[0],'TOPIC_B':tokens[1],'TOPIC_SELF':b,'TOPIC_ROOM':room}
        p=await asyncio.create_subprocess_exec('node',str(Path(__file__).with_suffix('.mjs')),str(bundle),env=env,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
        out,err=await asyncio.wait_for(p.communicate(),120)
        print(out.decode(),end='');print(err.decode(),end='');return p.returncode
    finally:await s.close()
with tempfile.TemporaryDirectory(prefix='topic-follow-') as folder:
    sys.exit(asyncio.run(run(Path(folder))))
