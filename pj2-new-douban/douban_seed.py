"""Offline import of a teacher/rights-holder-permitted snapshot; never fetches URLs."""
import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from unicodedata import category

REAL_HOST = "https://movie.douban.com"
LIMIT = 1024 * 1024
STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:Z|[+-]\d\d:\d\d)", re.ASCII)


class Invalid(ValueError):
    """A safe diagnostic: positions and validation rules, never the input values."""


def require(condition, rule):
    if not condition:
        raise Invalid(rule)


def unique_keys(pairs):
    out = {}
    for key, value in pairs:
        require(key not in out, "duplicate JSON key")
        out[key] = value
    return out


def reject_special(_):
    raise Invalid("non-finite JSON number")


def inside_git_tree(path):
    """Reject real Git ancestors, including linked worktrees and malformed markers.
    An empty directory named .git is not a repository.
    """
    p = Path(path).resolve(strict=True)
    for ancestor in (p, *p.parents):
        marker = ancestor / ".git"
        if marker.is_symlink() or marker.is_file():
            return True
        if marker.exists():
            if not marker.is_dir() or any(marker.iterdir()):
                return True
    return False


def local_file(path):
    with open(path, "rb") as stream:
        data = stream.read(LIMIT + 1)
    require(0 < len(data) <= LIMIT, "file must contain 1 to 1048576 bytes")
    return data


def shape(obj, names, at):
    require(type(obj) is dict and obj.keys() == set(names.split()),
            f"{at}: missing or unexpected fields")


def cleaned(value, limit, at):
    require(type(value) is str and len(value) <= limit * 2,
            f"{at}: text required or input too long")
    require(not any(category(c) in {"Cc", "Cf", "Cs"} and c not in "\r\n\t"
                    for c in value), f"{at}: invalid text characters")
    result = " ".join(value.split())
    require(0 < len(result) <= limit, f"{at}: blank or too long")
    return result


def texts(seq, count, limit, at):
    require(type(seq) is list and 1 <= len(seq) <= count, f"{at}: item count out of bounds")
    normalized = [cleaned(x, limit, at) for x in seq]
    return tuple(dict.fromkeys(normalized))


def utc(value, at):
    require(type(value) is str and STAMP.fullmatch(value), f"{at}: timestamp with explicit timezone required")
    try:
        ts = datetime.fromisoformat(value).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise Invalid(f"{at}: invalid timestamp") from None
    require(2005 <= ts.year and ts <= datetime.now(timezone.utc), f"{at}: timestamp outside observed range")
    return ts


@dataclass(frozen=True)
class Excerpt:
    excerpt: str
    source_url: str


@dataclass(frozen=True)
class Film:
    source_id: str
    source_url: str
    captured_at: datetime
    title: str
    year: int
    directors: tuple[str, ...]
    tags: tuple[str, ...]
    synopsis: str
    score: Decimal
    excerpts: tuple[Excerpt, ...]


@dataclass(frozen=True)
class Batch:
    source_site: str
    scope: str
    snapshot_sha256: str
    receipt_sha256: str
    films: tuple[Film, ...]


def read_batch(snapshot, receipt):
    payload, permit = local_file(snapshot), local_file(receipt)
    digest = sha256(permit).hexdigest()
    try:
        obj = json.loads(payload.decode("utf-8"), parse_float=Decimal,
                         parse_constant=reject_special, object_pairs_hook=unique_keys)
    except (UnicodeError, ValueError, RecursionError) as exc:
        if isinstance(exc, Invalid):
            raise
        raise Invalid("invalid UTF-8 JSON") from None
    shape(obj, "format source scope permission_sha256 films", "snapshot")
    site, host = "douban", REAL_HOST
    require(obj["format"] == "pj2-snapshot-v1" and obj["source"] == site,
            "snapshot: format/source mismatch")
    scope = obj["scope"]
    require(scope == "course_only",
            "snapshot: invalid declared scope")
    require(obj["permission_sha256"] == digest, "snapshot: permission receipt hash mismatch")
    require(type(obj["films"]) is list and 1 <= len(obj["films"]) <= 20,
            "snapshot: expected 1–20 films")
    out, seen = [], set()
    for index, row in enumerate(obj["films"], 1):
        at = f"film[{index}]"
        shape(row, "id url captured_at title year directors tags synopsis score short_reviews", at)
        fid = row["id"]
        require(type(fid) is str and re.fullmatch(r"[1-9][0-9]{5,11}", fid), f"{at}: invalid source id")
        require(fid not in seen, f"{at}: repeated source id")
        seen.add(fid)
        expected = f"{host}/subject/{fid}/"
        require(row["url"] == expected, f"{at}: URL does not match source film id")
        year = row["year"]
        require(type(year) is int and 1880 <= year <= 2100, f"{at}: integer release year required")
        score = row["score"]
        require(type(score) in (int, Decimal), f"{at}: actual numeric source score required")
        score = Decimal(score)
        require(score.is_finite() and Decimal("1") <= score <= Decimal("10")
                and score.as_tuple().exponent >= -2, f"{at}: source score must be 1–10, up to 2 decimals")
        score = score.quantize(Decimal("0.01"))
        stamp = utc(row["captured_at"], at)
        title = cleaned(row["title"], 220, f"{at}.title")
        synopsis = cleaned(row["synopsis"], 1200, f"{at}.synopsis")
        directors = texts(row["directors"], 12, 100, f"{at}.directors")
        tags = texts(row["tags"], 20, 60, f"{at}.tags")
        comments = row["short_reviews"]
        require(type(comments) is list and 1 <= len(comments) <= 3, f"{at}: 1–3 permitted excerpts required")
        excerpts, used = [], set()
        for i, c in enumerate(comments, 1):
            ctx = f"{at}.short_reviews[{i}]"
            shape(c, "excerpt url", ctx)
            url = c["url"]
            require(url in (expected+"comments", expected+"comments/"), f"{ctx}: matched short-review source URL required")
            excerpt = cleaned(c["excerpt"], 160, ctx)
            require(excerpt not in used, f"{ctx}: duplicate excerpt")
            used.add(excerpt)
            excerpts.append(Excerpt(excerpt, expected+"comments/"))
        out.append(Film(fid, expected, stamp, title, year, directors, tags, synopsis, score, tuple(excerpts)))
    return Batch(site, scope, sha256(payload).hexdigest(), digest, tuple(out))


def import_batch(db, batch):
    """All-or-nothing; update source rows in place, never update local reviews or votes."""
    with db.transaction():
        db.execute("LOCK TABLE film IN SHARE ROW EXCLUSIVE MODE")
        require(not db.execute("SELECT 1 FROM film WHERE source_site <> %s LIMIT 1", (batch.source_site,)).fetchone(),
                "import requires a DB with no other source")
        for row in batch.films:
            existing = db.execute("SELECT fetched_at FROM film WHERE (source_site,source_id)=(%s,%s)",
                                  (batch.source_site,row.source_id)).fetchone()
            require(not existing or row.captured_at >= existing[0], "snapshot older than existing film record")
            fid, = db.execute("""
                INSERT INTO film(source_site,source_id,source_url,fetched_at,title,release_year,synopsis,source_score)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(source_site,source_id) DO UPDATE SET
                    source_url=excluded.source_url, fetched_at=excluded.fetched_at, title=excluded.title,
                    release_year=excluded.release_year, synopsis=excluded.synopsis, source_score=excluded.source_score
                RETURNING id""", (batch.source_site,row.source_id,row.source_url,row.captured_at,
                                  row.title,row.year,row.synopsis,row.score)).fetchone()
            for stmt in ("DELETE FROM film_director WHERE film_id=%s",
                         "DELETE FROM film_tag WHERE film_id=%s",
                         "DELETE FROM source_comment WHERE film_id=%s"):
                db.execute(stmt, (fid,))
            for idx, director in enumerate(row.directors, 1):
                db.execute("INSERT INTO film_director VALUES (%s,%s,%s)",(fid,idx,director))
            for tag in row.tags:
                db.execute("INSERT INTO tag(name) VALUES (%s) ON CONFLICT DO NOTHING",(tag,))
                db.execute("INSERT INTO film_tag SELECT %s,id FROM tag WHERE name=%s",(fid,tag))
            for idx, review in enumerate(row.excerpts, 1):
                db.execute("INSERT INTO source_comment VALUES (%s,%s,%s,%s,%s)",
                           (fid,idx,review.excerpt,review.source_url,row.captured_at))
    return len(batch.films)


def receipt_summary(batch):
    return json.dumps({"source":batch.source_site, "declared_scope":batch.scope,
                       "snapshot_sha256":batch.snapshot_sha256, "permission_receipt_sha256":batch.receipt_sha256,
                       "films":len(batch.films), "short_reviews":sum(len(f.excerpts) for f in batch.films),
                       "note":"Format and hash only; permission and authenticity require human verification."},
                      ensure_ascii=False, sort_keys=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("permission_receipt", type=Path)
    args = parser.parse_args()
    try:
        print(receipt_summary(read_batch(args.snapshot, args.permission_receipt)))
    except (OSError, Invalid) as exc:
        sys.exit(f"Rejected: {exc}")


if __name__ == "__main__":
    main()
