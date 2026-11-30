"""Start a disposable, loopback-only Keycloak realm for the remote MCP browser test."""
from contextlib import asynccontextmanager, ExitStack
import asyncio
import hashlib
import json
from pathlib import Path
import secrets
import socket
import ssl
from urllib.request import urlopen
from uuid import uuid4
from zipfile import ZipFile


VERSION = "26.8.2"
ARCHIVE_SHA256 = "321ffee62ec28fab18fe885d8cd62cc814edce72a35cd062dc81b504c1a406b3"


def client_setup(resource, redirect):
    scopes = ["project.read", "project.manage", "project.review"]
    return {
        "realm":"mcp-test", "enabled":True, "registrationAllowed":False, "sslRequired":"all",
        "clientScopes":[{"name":name,"protocol":"openid-connect",
                         "attributes":{"include.in.token.scope":"true","display.on.consent.screen":"true"},
                         "protocolMappers":[]} for name in scopes],
        "clients":[{"clientId":"fixture-client","name":"Project supervisor","protocol":"openid-connect",
                    "enabled":True,"publicClient":True,"standardFlowEnabled":True,"consentRequired":True,
                    "directAccessGrantsEnabled":False,"implicitFlowEnabled":False,"fullScopeAllowed":False,
                    "redirectUris":[redirect],"defaultClientScopes":[],"optionalClientScopes":scopes,
                    "attributes":{"pkce.code.challenge.method":"S256","access.token.header.type.rfc9068":"true"},
                    "protocolMappers":[{"name":"project-service","protocol":"openid-connect",
                        "protocolMapper":"oidc-audience-mapper","config":{"included.custom.audience":resource,
                        "id.token.claim":"false","access.token.claim":"true"}},
                        {"name":"registered-client","protocol":"openid-connect","protocolMapper":"oidc-hardcoded-claim-mapper",
                         "config":{"claim.name":"client_id","claim.value":"fixture-client","jsonType.label":"String",
                         "id.token.claim":"false","access.token.claim":"true"}},
                        {"name":"subject","protocol":"openid-connect","protocolMapper":"oidc-sub-mapper",
                         "config":{"id.token.claim":"false","access.token.claim":"true"}}]}],
    }


@asynccontextmanager
async def identity_server(args, folder, cert, key):
    if not args.keycloak:
        yield {}, None
        return
    archive = args.keycloak.resolve(strict=True)
    with archive.open("rb") as file:
        if hashlib.file_digest(file,"sha256").hexdigest() != ARCHIVE_SHA256:
            raise ValueError("Expected the official Keycloak 26.8.2 distribution")
    with ZipFile(archive) as zipped:
        zipped.extractall(folder)
    base = folder / ("keycloak-"+VERSION)
    with ExitStack() as ports:
        sockets = [ports.enter_context(socket.socket()) for _ in range(3)]
        for sock in sockets:
            sock.bind(("127.0.0.1",0))
        id_port, mcp_port, callback_port = [s.getsockname()[1] for s in sockets]
    callback = f"https://127.0.0.1:{callback_port}/callback"
    registration = client_setup(f"https://127.0.0.1:{mcp_port}/mcp",callback)
    subject = str(uuid4())
    password = secrets.token_urlsafe(32)
    registration["users"] = [{"id":subject,"username":"test-manager","enabled":True,"emailVerified":True,
        "firstName":"Test","lastName":"Supervisor","email":"test-manager@example.invalid",
        "credentials":[{"type":"password","value":password,"temporary":False}]}]
    realm_dir = base / "data/import"
    realm_dir.mkdir(parents=True,exist_ok=True)
    (realm_dir/"mcp-test-realm.json").write_text(json.dumps(registration),encoding="utf-8")
    service = f"https://127.0.0.1:{id_port}"
    issuer = service + "/realms/mcp-test"
    args_java = [args.java,"-Xms64m","-Xmx512m",
        "-Djava.util.concurrent.ForkJoinPool.common.threadFactory=io.quarkus.bootstrap.forkjoin.QuarkusForkJoinWorkerThreadFactory",
        "-Djava.util.logging.manager=org.jboss.logmanager.LogManager","--add-opens=java.base/java.lang=ALL-UNNAMED",
        "-Dkc.home.dir="+base.as_posix(),"-Djboss.server.config.dir="+str(base/"conf"),
        "-Dkeycloak.theme.dir="+str(base/"themes"),"-cp",str(base/"lib/quarkus-run.jar"),
        "io.quarkus.bootstrap.runner.QuarkusEntryPoint","start-dev","--import-realm","--cache=local",
        "--http-host=127.0.0.1","--http-enabled=false","--https-port="+str(id_port),
        "--hostname="+service,"--https-certificate-file="+str(cert),"--https-certificate-key-file="+str(key)]
    tls = ssl.create_default_context(cafile=str(cert))
    def check():
        with urlopen(issuer+"/.well-known/openid-configuration",timeout=2,context=tls) as r:
            return r.status == 200 and json.load(r)["issuer"] == issuer
    with (folder/"keycloak.log").open("wb") as log:
        child = await asyncio.create_subprocess_exec(*args_java,cwd=base,stdout=log,stderr=log)
        rebuilt = False
        try:
            for _ in range(100):
                if child.returncode == 10 and not rebuilt:
                    # The distribution's kc launchers relaunch once after its implicit build.
                    child = await asyncio.create_subprocess_exec(args_java[0],"-Dkc.config.built=true",*args_java[1:],
                                                                 cwd=base,stdout=log,stderr=log)
                    rebuilt = True
                if child.returncode is not None:
                    lines = (folder/"keycloak.log").read_text(encoding="utf-8",errors="replace").splitlines()
                    errors = [s.replace(password,"[hidden]").replace(str(folder),"<scratch>") for s in lines if "ERROR" in s]
                    raise RuntimeError(f"Keycloak exited {child.returncode}: " + " ".join(errors[-3:])[:500])
                try:
                    if await asyncio.to_thread(check): break
                except OSError:
                    pass
                await asyncio.sleep(1)
            else:
                raise RuntimeError("The isolated issuer did not publish its discovery document")
            yield {"CINDY_TEST_ISSUER":issuer,"CINDY_TEST_SUBJECT":subject,"CINDY_TEST_RESOURCE_PORT":str(mcp_port),
                   "CINDY_TEST_CALLBACK_PORT":str(callback_port)}, password
        finally:
            if child.returncode is None:
                child.terminate()
                try: await asyncio.wait_for(child.wait(), 10)
                except asyncio.TimeoutError:
                    child.kill()
                    await child.wait()
