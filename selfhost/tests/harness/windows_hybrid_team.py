"""One real group, one Linux Codex, one Linux Claude, one Windows Claude."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import queue
import re
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
import time

from windows_queue_e2e import next_message, stop, stream
from platform_runtime import check_native, protect_new_windows_path, verify_access


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        return s.getsockname()[1]


def run(args, work):
    ssh = ["ssh","-T","-o","BatchMode=yes","-o","StrictHostKeyChecking=yes","-o","ConnectTimeout=8"]
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.@-]*",args.ssh):
        raise ValueError("Expected an SSH alias")
    binary=args.claude.resolve(strict=True)
    check_native(binary)
    scripts=Path(__file__).resolve().parent
    relay=(scripts/"hybrid_review_model.py").read_text("utf-8")
    module = "hybrid_dynamic_host.py" if args.dynamic else "hybrid_team_host.py"
    host=(scripts/module).read_text("utf-8")
    shipped=("import sys,types\nmodule=types.ModuleType('hybrid_review_model')\n"
             "sys.modules[module.__name__]=module\nexec("+repr(relay)+",module.__dict__)\nexec("+repr(host)+")")
    remote=["env","PYTHONDONTWRITEBYTECODE=1","PYTHONPATH="+args.remote_pythonpath,args.remote_python,"-u","-c",shipped,
            "--source",args.remote_source,"--lab",args.remote_lab,"--codex",args.remote_codex,"--claude",args.remote_claude,
            "--settings",args.remote_settings,"--model",args.model]
    with ExitStack() as running:
        linux=subprocess.Popen([*ssh,args.ssh,shlex.join(remote)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                               encoding="utf-8")
        running.callback(stop,linux)
        running.callback(linux.stdin.close)
        hostlines=queue.Queue()
        threading.Thread(target=stream,args=(linux,hostlines),daemon=True).start()
        ready=next_message(hostlines,35)
        assert ready["status"]=="ready" and ready["reviewGrant"].startswith("hst_" if args.dynamic else "rnr_")
        prt1,prt2=free_port(),free_port()
        while prt1==prt2:
            prt2=free_port()
        options=["-o","ExitOnForwardFailure=yes"]
        for local,remote_port in ((prt1,ready["port"]),(prt2,ready["modelPort"])):
            options.extend(["-L",f"127.0.0.1:{local}:127.0.0.1:{int(remote_port)}"])
        tunnel=subprocess.Popen([*ssh,"-N",*options,args.ssh],stdin=subprocess.DEVNULL)
        running.callback(stop,tunnel)
        for port in (prt1,prt2):
            for _ in range(50):
                if tunnel.poll() is not None:
                    raise RuntimeError("SSH transfer unavailable")
                try:
                    with socket.create_connection(("127.0.0.1",port),timeout=.2):
                        break
                except OSError:
                    time.sleep(.15)
            else:
                raise TimeoutError("SSH forward not ready")
        grant,model_file,config_file=[work / f for f in ("grant","model.json","worker.json")]
        for file in (grant,model_file,config_file):
            file.touch()
            verify_access(file,True)
        grant.write_text(ready.pop("reviewGrant"),encoding="utf-8")
        model_file.write_text(json.dumps({"model":args.model,"env":{"ANTHROPIC_BASE_URL":f"http://127.0.0.1:{prt2}",
                              "ANTHROPIC_AUTH_TOKEN":ready.pop("modelGrant")}}),encoding="utf-8")
        role="Review engineer"
        config={"base_url":f"http://127.0.0.1:{prt1}","role":role,"harness":"claude",
                "binary":str(binary),"model":args.model,"settings_file":str(model_file),"members":ready.get("actors",{}),
                "instructions":"Check the synthetic submission and pass back the review in the agreed JSON format."}
        if args.git_bash:
            config["git_bash_path"]=str(args.git_bash.resolve(strict=True))
        entry=args.runner.resolve(strict=True)
        if args.dynamic:
            config["allowed_roles"]=["Project lead","Implementation engineer"]
            local_role=work/"review.json"
            local_role.write_text(json.dumps(config),encoding="utf-8")
            config={"base_url":config["base_url"],"max_workers":1,"templates":{"review":str(local_role)}}
            entry=entry.with_name("template_host.py")
        else:
            config["actor_id"]=ready["actors"][role]
        config_file.write_text(json.dumps(config),encoding="utf-8")
        cmd=[sys.executable,str(entry),"--config",str(config_file),"--state",
             str(work/"state"),"--token-file",str(grant)]
        worker=subprocess.Popen(cmd,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL if args.dynamic else None,encoding="utf-8",
                                env={**os.environ,"PYTHONUNBUFFERED":"1"})
        running.callback(stop,worker)
        turns,deadlines=[],time.monotonic()+380
        output=queue.Queue()
        threading.Thread(target=stream,args=(worker,output),daemon=True).start()
        while len(turns)<2 and time.monotonic()<deadlines:
            if worker.poll() is not None or linux.poll() is not None:
                raise RuntimeError("A cross-host worker stopped before completion")
            try:
                event=next_message(output,1)
            except queue.Empty:
                continue
            if event.get("status")=="failed":
                raise RuntimeError("Windows reviewer failed: "+str(event))
            if event.get("status")=="completed":
                turns.append(event)
                print("Windows reviewer completed turn "+str(len(turns)),file=sys.stderr,flush=True)
        if len(turns)!=2:
            raise TimeoutError("Windows reviewer did not complete two turns")
        final=next_message(hostlines,180 if args.dynamic else 90)
        assert final["status"]=="completed" and final["accepted"]=="accepted"
        assert len({t["nativeSessionId"] for t in turns})==1
        if args.dynamic:
            assert {t["jobId"] for t in turns}==set(final["windowsReviewJobs"])
            assert final["recovery"]["newNativeSession"]!=turns[0]["nativeSessionId"]
        else:
            assert all(t["heartbeatCount"]>=1 for t in turns)
        receipts=turns+final["linuxTurns"]
        assert set(final["jobs"])=={t["jobId"] for t in receipts}
        assert len({t["nativeSessionId"] for t in receipts})==(4 if args.dynamic else 3)
        linux.stdin.close()
        assert linux.wait(timeout=15)==0
        return {"result":"PASS","windowsHarness":subprocess.check_output([str(binary),"--version"],text=True).strip(),
                "windowsAccountsUsed":0,"windowsTurns":turns,**final}


if __name__=="__main__":
    if os.name!="nt":
        raise SystemExit("Run on Windows")
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("ssh","remote-python","remote-pythonpath","remote-source","remote-lab","remote-codex",
                 "remote-claude","remote-settings","model"):
        p.add_argument("--"+name,required=True)
    for name in ("local-lab","runner","claude"):
        p.add_argument("--"+name,type=Path,required=True)
    p.add_argument("--git-bash",type=Path)
    p.add_argument("--dynamic",action="store_true",help="Recruit named templates on two hosts, then revoke Windows and recover on Linux")
    p.add_argument("--receipt-file",type=Path,help="Write the completed, credential-free JSON receipt")
    args=p.parse_args()
    args.local_lab.mkdir(parents=True,exist_ok=True)
    lab=args.local_lab.resolve(strict=True)
    # Native Claude embeds the working path in transcript filenames. Give
    # Python's cleanup the Windows long-path form, but pass ordinary paths to
    # the native executable. Only this fresh child of the requested lab is used.
    raw=str(lab)
    extended="\\\\?\\UNC\\"+raw[2:] if raw.startswith("\\\\") else "\\\\?\\"+raw
    with tempfile.TemporaryDirectory(dir=extended,prefix="hybrid-") as directory:
        base=lab/Path(directory).name
        if base.resolve(strict=True).parent != lab or base.is_symlink():
            raise ValueError("Unexpected fixture directory")
        protect_new_windows_path(base)
        verify_access(base,True)
        result=run(args,base)
    result["privateFixtureRemoved"]=True
    output=json.dumps(result,indent=2)
    if args.receipt_file:
        args.receipt_file.write_text(output+"\n",encoding="utf-8")
    print(output)
