"""Classroom-only local input and explicit source-only export boundaries."""
import argparse
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZipFile

from douban_seed import Invalid, read_batch, receipt_summary, inside_git_tree

ROOT = Path(__file__).resolve().parent
MANIFEST = "PUBLIC_FILES.txt"


def safe_files(project):
    names = (project / MANIFEST).read_text(encoding="utf-8").splitlines()
    if not names or len(set(names)) != len(names):
        raise Invalid("empty or duplicated public file entries")
    for name in names:
        key = PurePosixPath(name)
        if (not name or key.as_posix() != name or key.is_absolute() or ".." in key.parts
            or "\\" in name or ":" in name):
            raise Invalid("nonrelative manifest entry")
        piece = project
        for part in key.parts:
            piece /= part
            if piece.is_symlink():
                raise Invalid("symlinks not allowed in code exports")
        if not piece.is_file():
            raise Invalid("manifest entry is not a regular file")
    return tuple(names)


def check_git_index(project):
    env = {k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
    git = ["git","-C",str(project)]
    try:
        top = subprocess.run(git+["rev-parse","--show-toplevel"],check=True,
                             capture_output=True,env=env).stdout.decode("utf-8").strip()
        prefix = project.resolve().relative_to(Path(top).resolve())
        if prefix.parts and prefix.parts != ("pj2-new-douban",):
            raise Invalid("unexpected project location")
        # With a pathspec relative to cwd, Git reports only this project's paths.
        entries = subprocess.run(git+["ls-files","--cached","-z","--","."],check=True,
                                 capture_output=True,env=env).stdout.decode("utf-8")
    except (OSError, ValueError, subprocess.CalledProcessError):
        raise Invalid("cannot inspect the project inside the course repository") from None
    unexpected = set(entries.split("\0")) - {""} - set(safe_files(project))
    if unexpected:
        raise Invalid("Git index contains paths not in code allowlist: "+
                      ", ".join(repr(x) for x in sorted(unexpected)))
    return len(set(entries.split("\0"))-{""})


def export_code(project, out):
    paths = safe_files(project)
    out = Path(out)
    if out.exists():
        raise Invalid("refusing to overwrite existing code archive")
    # Exclusive archive creation; does NOT consult IDE, Git index, or private folder.
    with ZipFile(out,"x",ZIP_DEFLATED) as dst:
        for name in paths:
            dst.writestr(name,(project/name).read_bytes())
    return len(paths)


def load_classroom(private, project):
    p = Path(private).resolve(strict=True)
    if not p.is_dir() or p.is_relative_to(project.resolve()):
        raise Invalid("put allowed snapshot and receipts in a separate directory outside the project")
    if inside_git_tree(p):
        raise Invalid("private input must not be inside a Git working tree")
    files = [p/"snapshot.json",p/"permission.receipt"]
    if not all(f.is_file() and not f.is_symlink() and f.resolve().parent==p for f in files):
        raise Invalid("expected two regular, non-linked files: snapshot.json and permission.receipt")
    batch = read_batch(*files)
    if batch.scope != "course_only":
        raise Invalid("this entry point only accepts a course_only manifest")
    return batch


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    sub=ap.add_subparsers(dest="mode",required=True)
    validate=sub.add_parser("validate")
    serve=sub.add_parser("serve")
    for p in (validate,serve):
        p.add_argument("private_directory",type=Path)
    serve.add_argument("--reviewed-permission",action="store_true")
    serve.add_argument("--port",type=int,default=0)
    sub.add_parser("check-index")
    export=sub.add_parser("export-code")
    export.add_argument("archive",type=Path)
    a=ap.parse_args()
    try:
        if a.mode=="check-index":
            print("Git index check OK:",check_git_index(ROOT),"allowed paths.")
        elif a.mode=="export-code":
            print("Source-only archive:",export_code(ROOT,a.archive),"files.")
        elif a.mode=="validate":
            print(receipt_summary(load_classroom(a.private_directory,ROOT)))
        else:
            if not a.reviewed_permission:
                ap.error("review the permission and specific snapshots before using --reviewed-permission")
            if not 0<=a.port<=65535:
                ap.error("port must be 0–65535")
            batch=load_classroom(a.private_directory,ROOT)
            from demo import database, serve
            a.mode="authorized"
            with database(a.mode,batch) as (env, call):
                serve(env,call,a)
    except (OSError,Invalid) as e:
        ap.exit(2,f"Rejected: {e}\n")
    except KeyboardInterrupt:
        print("Stopped.")


if __name__=="__main__":
    main()
