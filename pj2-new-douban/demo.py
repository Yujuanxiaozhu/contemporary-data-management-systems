"""Local demonstration only. Creates a new cluster and never targets an existing DB."""
import argparse
import json
import os
import secrets
import shutil
import socket
import subprocess as sp
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PYTHON = sys.executable
CONFIG = {"creationflags": sp.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session":True}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        return s.getsockname()[1]


def pg_binary(name):
    location = os.getenv("PJ2_PG_BIN")
    if location:
        f = Path(location).expanduser().resolve() / (name + (".exe" if os.name == "nt" else ""))
        if f.is_file():
            return str(f)
    else:
        binary = shutil.which(name)
        if binary:
            return binary
    raise SystemExit(f"Missing PostgreSQL binary: {name}. Set PJ2_PG_BIN to the PostgreSQL 17 bin folder.")


@contextmanager
def database(mode, batch=None):
    if mode != "authorized" or batch is None:
        raise ValueError("A validated Douban batch is required")
    if os.name != "nt" and os.geteuid() == 0:
        raise SystemExit("Run as a normal user, not root.")
    pg = {name: pg_binary(name) for name in ("pg_ctl","initdb","createdb","psql","postgres")}
    # Ignore parent connection settings; libpq always targets only this fresh cluster.
    env = {k:v for k,v in os.environ.items() if not k.upper().startswith("PG") and k not in ("PYTHONPATH","PYTHONHOME")}
    env.update(PGHOST="127.0.0.1",PGPORT=str(free_port()),PGUSER="pj2",PGDATABASE="pj2_new",
        PGCLIENTENCODING="UTF8",PGSSLMODE="disable",PGPASSWORD=secrets.token_hex(32),
        PYTHONDONTWRITEBYTECODE="1",PYTHONUTF8="1",TZ="UTC")
    def call(*args, **options):
        return sp.run(args, cwd=ROOT, env=env, check=True, **options)
    w = Path(tempfile.mkdtemp(prefix="pj2-"))
    db = w / "db"
    password = w / "initial-password"
    try:
        with open(password,"x",encoding="ascii") as fp:
            fp.write(env["PGPASSWORD"]+"\n")
        local_auth = [] if os.name=="nt" else ["--auth-local=reject"]
        call(pg["initdb"], "-D", str(db), "-U","pj2","-E","UTF8","--locale=C",*local_auth,
            "--auth-host=scram-sha-256","--pwfile="+str(password),stdout=sp.DEVNULL)
        password.unlink()
        opts = "-h 127.0.0.1 -p "+env["PGPORT"]+" -c jit=off"
        if os.name != "nt":
            opts += " -c unix_socket_directories=''"
        call(pg["pg_ctl"],"-D",str(db),"-l",str(w/"postgres.log"),"-o",opts,"-w","start",**CONFIG)
        call(pg["createdb"],"-T","template0",env["PGDATABASE"])
        def sql(*args):
            call(pg["psql"],"-X","-q","-v","ON_ERROR_STOP=1",*args)
        sql("-c","SELECT version(),current_database()","-f","schema.sql")
        import psycopg
        from douban_seed import import_batch, receipt_summary
        # Explicit DSN keyword values: Python still points to the same fresh pg instance.
        with psycopg.connect(host=env["PGHOST"], hostaddr=env["PGHOST"], port=env["PGPORT"],
                             user=env["PGUSER"], dbname=env["PGDATABASE"],
                             password=env["PGPASSWORD"], sslmode="disable",
                             gssencmode="disable", options="-c search_path=public") as conn:
            import_batch(conn, batch)
        print(receipt_summary(batch), flush=True)
        yield env, call
    finally:
        password.unlink(missing_ok=True)
        if (db/"postmaster.pid").exists():
            call(pg["pg_ctl"],"-D",str(db),"-m","fast","-w","stop",**CONFIG)
        if (db/"postmaster.pid").exists():
            raise RuntimeError(f"Cluster still active; retained {w} for inspection.")
        shutil.rmtree(w)


def serve(env, call, args):
    import httpx
    port = args.port or free_port()
    base = f"http://127.0.0.1:{port}"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1",port))
    service = sp.Popen([PYTHON,"-m","uvicorn","app:app","--host","127.0.0.1","--port",str(port),
                        "--no-access-log"],cwd=ROOT,env=env,**CONFIG)
    try:
        with httpx.Client(trust_env=False,timeout=2) as client:
            for _ in range(120):
                if service.poll() is not None:
                    raise RuntimeError("Application exited before it was ready.")
                try:
                    response=client.get(base+"/api/films")
                    if response.is_success:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(0.1)
            else:
                raise RuntimeError("No response from local server.")
        print("Open",base,"| temporary database only | Ctrl+C to stop",flush=True)
        if service.wait():
            raise RuntimeError("Application stopped unexpectedly.")
    finally:
        if service.poll() is None:
            service.terminate()
            try:
                service.wait(timeout=5)
            except sp.TimeoutExpired:
                service.kill()
                service.wait()


if __name__ == "__main__":
    raise SystemExit("Start with: python classroom.py serve PRIVATE_DIRECTORY --reviewed-permission")
