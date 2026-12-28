import subprocess, datetime, hashlib, sys, platform, json
from pathlib import Path
from importlib.metadata import version
from classroom import ROOT, load_classroom
import argparse
def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")
def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()
def run(data, folder, suites):
    if not __debug__: raise RuntimeError("requires assertions")
    batch=load_classroom(data,ROOT)
    folder=folder.resolve()
    if folder.is_relative_to(ROOT): raise ValueError("choose a private output folder")
    folder.mkdir(exist_ok=True,parents=True)
    for name in suites:
        script=ROOT/(name+".py")
        argv=[sys.executable,"-B","-u",str(script),str(data.resolve()),"--reviewed-permission"]
        if name=="verify_design": argv+=["--stdout-only"]
        if name=="verify_screens": argv+=[str(folder/"screens")]
        log=folder/(name+".log")
        meta={"suite":name,"start":now(),"python":platform.python_version(),"snapshot":batch.snapshot_sha256,
              "packages":{k:version(k) for k in ["fastapi","httpx","uvicorn","psycopg","playwright"]},
              "files":{k.name:digest(k) for k in [*ROOT.glob("*.py"),ROOT/"index.html",ROOT/"schema.sql"]}}
        with log.open("xb") as out:
            proc=subprocess.run(argv,stderr=subprocess.STDOUT,stdout=out,cwd=ROOT)
        meta.update(end=now(),exit_code=proc.returncode,log_sha256=digest(log))
        log.with_suffix(".json").write_text(json.dumps(meta,indent=2),encoding="utf8")
        print(name,meta["start"],meta["end"],proc.returncode,flush=True)
        if proc.returncode: raise SystemExit(proc.returncode)
if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("data",type=Path)
    p.add_argument("output",type=Path)
    p.add_argument("--reviewed-permission",required=True,action="store_true")
    p.add_argument("--screens-only",action="store_true")
    a=p.parse_args()
    run(a.data,a.output,["verify_screens"] if a.screens_only else ["verify_real","verify_real_api","verify_design","verify_interactions","verify_ui"])
