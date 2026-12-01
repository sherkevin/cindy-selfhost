"""Run a private SeaweedFS S3 service and the upstream mobile attachment client on loopback."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import tempfile
import time

from aiohttp.test_utils import TestServer
from botocore.exceptions import BotoCoreError, ClientError
from upstream_mobile import build_client, HERE
from media import collect, LINK_SECONDS, ObjectStore
from server import build_app
from store import Store, uid


def available_ports(count):
    sockets = [socket.socket() for _ in range(count)]
    try:
        for sock in sockets:
            sock.bind(("127.0.0.1",0))
        return [sock.getsockname()[1] for sock in sockets]
    finally:
        for sock in sockets:
            sock.close()


async def exercise(args, root):
    build_client(args.upstream, root, args.esbuild, media=True)
    cert, key = root/"tls.pem", root/"tls.key"
    subprocess.run([args.openssl,"req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                    "-subj","/CN=127.0.0.1","-addext","subjectAltName=IP:127.0.0.1",
                    "-keyout",str(key),"-out",str(cert)],check=True,capture_output=True)
    slots = ("master.port","master.port.grpc","filer.port","filer.port.grpc","volume.port","volume.port.grpc",
             "s3.port","s3.port.https","s3.port.grpc","admin.port","admin.port.grpc")
    *ports, chat_port = available_ports(len(slots)+1)
    flags = dict(zip(slots,ports))
    bucket = "test-"+secrets.token_hex(8)
    s3_origin = "https://127.0.0.1:"+str(flags["s3.port.https"])
    chat_origin = "https://127.0.0.1:"+str(chat_port)
    access, secret = secrets.token_hex(16), secrets.token_hex(32)
    objects = ObjectStore({"OPEN_CINDY_S3_ENDPOINT":s3_origin,"OPEN_CINDY_MEDIA_BASE":chat_origin,
                           "OPEN_CINDY_S3_BUCKET":bucket,"OPEN_CINDY_S3_ACCESS_KEY":access,
                           "OPEN_CINDY_S3_SECRET_KEY":secret,"OPEN_CINDY_S3_CA_FILE":str(cert)})
    # Test credentials are supplied only to this fresh, loopback instance.
    env = {k:v for k,v in os.environ.items() if k.upper() in ("PATH","SYSTEMROOT","WINDIR","COMSPEC","PATHEXT","LANG")}
    env.update(AWS_ACCESS_KEY_ID=access, AWS_SECRET_ACCESS_KEY=secret,
               HOME=str(root),USERPROFILE=str(root),TMPDIR=str(root),TEMP=str(root),TMP=str(root))
    data = root/"objects"
    data.mkdir()
    cmd = [args.weed,"mini","-ip=127.0.0.1","-ip.bind=127.0.0.1","-master.telemetry=false",
           "-admin.allowInsecureBind=false","-admin.port.legacy=0","-s3.port.iceberg=0","-s3.port.lance=0",
           "-volume.max=8","-master.volumeSizeLimitMB=32","-dir="+str(data),"-bucket="+bucket,
           "-s3.cert.file="+str(cert),"-s3.key.file="+str(key),*[f"-{k}={v}" for k,v in flags.items()]]
    with (root/"object-store.log").open("wb") as log:
        proc = subprocess.Popen(cmd,env=env,cwd=root,stdout=log,stderr=subprocess.STDOUT,
                                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        try:
            deadline = time.monotonic()+100
            while time.monotonic() < deadline and proc.poll() is None:
                try:
                    await asyncio.to_thread(objects.s3.head_bucket,Bucket=bucket)
                    break
                except (BotoCoreError,ClientError):
                    await asyncio.sleep(0.4)
            else:
                output = (root/"object-store.log").read_text(encoding="utf-8",errors="replace")
                safe = output.replace(access,"<test id>").replace(secret,"<test secret>").replace(str(root),"<scratch>")
                errors = [line for line in safe.splitlines() if any(
                    term in line.lower() for term in ("failed","error","in use","could not","bind:","fatal"))]
                raise RuntimeError(f"Private S3 test service did not become ready (exit {proc.poll()}): " +
                                   " | ".join(errors[-4:])[:700])
            objects.s3.put_bucket_versioning(Bucket=bucket,VersioningConfiguration={"Status":"Enabled"})
            db = root/"chat.sqlite"
            store = Store(db)
            try:
                owner = store.create_user("Attachment owner")
                guest = store.create_user("Independent attachment reader") if args.cross_account else None
                with store.transaction(True):
                    bot = store.register_bot(owner["actorId"],{"kind":"bot","name":"Reviewer","externalId":uid()})["id"]
                    room = store.create_room(owner["actorId"],{"kind":"group","name":"Attachments","participants":[bot]})["id"]
            finally:
                store.db.close()
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert,key)
            share_config = (secrets.token_bytes(32), {"global":chat_origin}) if guest else None
            http = TestServer(build_app(db,objects=objects,share_config=share_config),host="127.0.0.1",port=chat_port)
            await http.start_server(ssl=context)
            try:
                client_env = dict(os.environ,CHAT_MEDIA_TEST_TOKEN=owner["token"],CHAT_MEDIA_TEST_ORIGIN=chat_origin,
                                  CHAT_MEDIA_TEST_ROOM=room,CHAT_MEDIA_TEST_BOT=bot,CHAT_MEDIA_TEST_S3=s3_origin,
                                  NODE_EXTRA_CA_CERTS=str(cert))
                if guest:
                    client_env.update(CHAT_MEDIA_TEST_GUEST_TOKEN=guest["token"],CHAT_MEDIA_TEST_GUEST=guest["actorId"])
                script = Path(__file__).resolve().parent/"upstream_media_accounts.mjs" if guest else HERE/"upstream_media.mjs"
                child = await asyncio.create_subprocess_exec("node",str(script),str(root),env=client_env)
                try:
                    if await asyncio.wait_for(child.wait(),60):
                        raise RuntimeError("Upstream mobile attachment integration failed")
                finally:
                    if child.returncode is None:
                        child.kill()
                        await child.wait()
                # Exercise lifecycle handling in this disposable bucket with a fixed age.
                maintenance = Store(db)
                try:
                    rows = maintenance.db.execute("SELECT * FROM chat_media WHERE linked=1 ORDER BY name").fetchall()
                    assert len(rows)==(2 if guest else 1) and all(row["version"] for row in rows)
                    maintenance.db.execute("UPDATE chat_media SET created=created-?", (LINK_SECONDS+1,))
                    report = collect(maintenance,objects)
                    assert report == {"scanned":len(rows),"obsoleteVersions":1,"applied":False}, report
                    report = collect(maintenance,objects,True)
                    assert report["obsoleteVersions"] == 1
                    for row in rows:
                        assert objects.s3.head_object(**objects.key(row),VersionId=row["version"])["ContentLength"] == row["bytes"]
                    assert collect(maintenance,objects)["obsoleteVersions"] == 0
                    print(json.dumps({"cleanup":"PASS","obsoleteVersionsRemoved":1,"sealedVersionPreserved":True,"sealedObjects":len(rows)}))
                finally:
                    maintenance.db.close()
            finally:
                await http.close()
        finally:
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=8)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream",type=Path,required=True)
    parser.add_argument("--scratch",type=Path,required=True)
    parser.add_argument("--weed",required=True,help="Path to SeaweedFS 4.56 executable")
    parser.add_argument("--cross-account",action="store_true",help="Two independent human accounts, text and image fixtures")
    parser.add_argument("--esbuild",default="esbuild")
    parser.add_argument("--openssl",default="openssl")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=args.scratch,prefix="media-") as folder:
        asyncio.run(exercise(args,Path(folder).resolve()))
