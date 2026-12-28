"""Merge a historical classroom snapshot with audited browser batches, without changing inputs."""
import argparse
import json
from hashlib import sha256
from pathlib import Path
from classroom import load_classroom, ROOT
from collect_classroom import write
from douban_seed import inside_git_tree, read_batch, require


def merge(dest, sources):
    dest = dest.resolve()
    require(dest.parent.is_dir() and not dest.exists() and not dest.is_relative_to(ROOT)
            and not inside_git_tree(dest.parent), "choose a fresh private directory outside Git")
    rows, manifest, seen = [], [], set()
    receipt = (sources[0] / "permission.receipt").read_bytes()
    for index, src in enumerate(sources):
        batch = load_classroom(src, ROOT)
        require((src / "permission.receipt").read_bytes() == receipt, "permission mismatch")
        raw = (src / "snapshot.json").read_bytes()
        require(sha256(raw).hexdigest() == batch.snapshot_sha256, "input changed")
        source = json.loads(raw)
        if index == 0:
            require(batch.snapshot_sha256 == "742c4d9fa4ccd69cb25ec22eab55c7efef4da2588dd1243d4fea85463fa3fd3a",
                    "expected original classroom snapshot first")
        else:
            audit = json.loads((src / "browser-audit.json").read_bytes())
            accepted = {e["source_url"]: e for e in audit["events"] if e["result"] == "accepted"}
        for row in source["films"]:
            digest = sha256(json.dumps(row, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            if index:
                e = accepted[row["url"]]
                require(e["record_sha256"] == digest and e["navigation_statuses"][-1] == 200
                        and e["final_host"] == "movie.douban.com", "browser evidence mismatch")
            require(row["id"] not in seen, "duplicate subject")
            seen.add(row["id"])
            rows.append(row)
            manifest.append(dict(id=row["id"], title=row["title"], url=row["url"],
                                 captured_at=row["captured_at"], source_batch=src.name,
                                 source_sha256=batch.snapshot_sha256, record_sha256=digest,
                                 comments=len(row["short_reviews"])))
    require(1 <= len(rows) <= 10, "classroom limit")
    dest.mkdir()
    permit = dest / "permission.receipt"
    permit.write_bytes(receipt)
    write(dest / "snapshot.json", {**source, "films": rows}, lambda p: read_batch(p, permit))
    out = load_classroom(dest, ROOT)
    write(dest / "sources.json", dict(snapshot_sha256=out.snapshot_sha256, records=manifest))
    print("Verified", len(out.films), "films,", sum(len(f.excerpts) for f in out.films), "reviews",
          out.snapshot_sha256)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("sources", nargs="+", type=Path)
    args = parser.parse_args()
    merge(args.destination, args.sources)
