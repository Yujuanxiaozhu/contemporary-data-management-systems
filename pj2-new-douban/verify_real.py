"""Real-data-only verification; never creates example films, votes or reviews."""
import argparse
from pathlib import Path
import json
from classroom import load_classroom, ROOT
from douban_seed import import_batch, Invalid
from demo import database
import psycopg

def run(private):
    if not __debug__: raise Invalid("run verification without -O")
    batch = load_classroom(private, ROOT)
    with database("authorized", batch) as (env, call):
        with psycopg.connect(host=env["PGHOST"], hostaddr=env["PGHOST"], port=env["PGPORT"],
                user=env["PGUSER"], dbname=env["PGDATABASE"], password=env["PGPASSWORD"],
                sslmode="disable", gssencmode="disable") as db:
            def check():
                films = db.execute("SELECT source_id,id,title,release_year,synopsis,source_score,source_url,fetched_at,directors,tags,voters,distribution FROM film_card").fetchall()
                assert len(films)==len(batch.films)
                by_source={x[0]:x for x in films}
                for f in batch.films:
                    r=by_source[f.source_id]
                    assert r[2:8]==(f.title,f.year,f.synopsis,f.score,f.source_url,f.captured_at)
                    assert tuple(r[8])==f.directors and set(r[9])==set(f.tags)
                    assert r[10]==0 and r[11]==[0]*5
                    samples=db.execute("SELECT excerpt,source_url FROM source_comment WHERE film_id=%s ORDER BY ordinal",(r[1],)).fetchall()
                    assert samples==[(v.excerpt,v.source_url) for v in f.excerpts]
                    assert db.execute("SELECT id FROM film_card WHERE title=%s AND %s=ANY(tags) AND id=%s",(f.title,f.tags[0],r[1])).fetchone()==(r[1],)
                for t in ("rating","review","app_user"):
                    assert db.execute("SELECT count(*) FROM "+t).fetchone()==(0,)
                return {r[0]:r[1] for r in films}
            before=check()
            import_batch(db,batch)
            assert before==check()
            print(json.dumps({"verified_films":len(before),"verified_source_short_reviews":sum(len(x.excerpts) for x in batch.films),
                              "exact_readback":True,"title_tag_filter":True,"idempotent_reimport":True,"local_votes_reviews_users":0,
                              "snapshot_sha256":batch.snapshot_sha256},ensure_ascii=False),flush=True)

if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("private_directory",type=Path)
    ap.add_argument("--reviewed-permission",action="store_true")
    a=ap.parse_args()
    if not a.reviewed_permission: ap.error("review permission before import")
    try: run(a.private_directory)
    except (Invalid,OSError) as e: ap.exit(2,"Rejected: "+str(e)+"\n")
