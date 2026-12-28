"""Inspect a fresh database. No existing instance, source texts or test identities are exported."""
import argparse
import hashlib
import json
from pathlib import Path

import psycopg
from classroom import ROOT, load_classroom
from demo import database


def inspect(db, batch):
    def rows(query, args=()):
        return db.execute(query, args).fetchall()

    out = {"version": rows("SHOW server_version")[0][0],
           "schema_sha256": hashlib.sha256((ROOT / "schema.sql").read_bytes()).hexdigest(),
           "snapshot_sha256": batch.snapshot_sha256}
    out["columns"] = rows("""
        SELECT c.relname,a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,
               a.attidentity,pg_get_expr(d.adbin,d.adrelid)
        FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
        LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
        WHERE c.relnamespace='public'::regnamespace AND c.relkind='r'
          AND a.attnum>0 AND NOT a.attisdropped ORDER BY c.oid,a.attnum""")
    out["constraints"] = rows("""
        SELECT coalesce(nullif(conrelid,0)::regclass::text,contypid::regtype::text),
               contype,conname,pg_get_constraintdef(oid)
        FROM pg_constraint WHERE connamespace='public'::regnamespace ORDER BY 1,2,3""")
    out["foreign_keys"] = rows("""
        SELECT c.conrelid::regclass::text,a.attname,c.confrelid::regclass::text,b.attname,
               c.confdeltype,c.confupdtype
        FROM pg_constraint c JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=c.conkey[1]
        JOIN pg_attribute b ON b.attrelid=c.confrelid AND b.attnum=c.confkey[1]
        WHERE c.connamespace='public'::regnamespace AND c.contype='f' ORDER BY 1,2""")
    out["indexes"] = rows("SELECT tablename,indexname,indexdef FROM pg_indexes WHERE schemaname='public' ORDER BY 1,2")
    out["views"] = rows("SELECT viewname FROM pg_views WHERE schemaname='public' ORDER BY 1")
    out["triggers"] = rows("""SELECT tgname,pg_get_triggerdef(t.oid) FROM pg_trigger t
        JOIN pg_class c ON c.oid=t.tgrelid WHERE NOT tgisinternal AND c.relnamespace='public'::regnamespace ORDER BY 1""")
    out["counts"] = dict(zip(("film","tag","film_tag","film_director","source_comment","rating","review"),
        rows("""SELECT (SELECT count(*) FROM film),(SELECT count(*) FROM tag),(SELECT count(*) FROM film_tag),
            (SELECT count(*) FROM film_director),(SELECT count(*) FROM source_comment),
            (SELECT count(*) FROM rating),(SELECT count(*) FROM review)""")[0]))
    for table in ("film", "film_tag", "tag", "rating", "source_comment"):
        db.execute("ANALYZE " + table)
    out["plans"] = {}
    for name, query, args in [
        ("exact", "SELECT id FROM film WHERE title=%s", (batch.films[0].title,)),
        ("substring", "SELECT id FROM film WHERE title ILIKE %s", ("%"+batch.films[0].title[:2]+"%",)),
        ("tag", "SELECT ft.film_id FROM film_tag ft JOIN tag t ON t.id=ft.tag_id WHERE t.name=%s", (batch.films[0].tags[0],)),
        ("rank", "SELECT film_id FROM film_stats WHERE voters>0 ORDER BY raw_mean DESC,voters DESC,film_id", ())]:
        plan = rows("EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) "+query, args)[0][0][0]["Plan"]
        def summary(node):
            obj = {k:node[k] for k in ("Node Type","Relation Name","Index Name","Actual Rows",
                  "Actual Loops","Shared Hit Blocks","Shared Read Blocks") if k in node}
            obj["Plans"] = [summary(p) for p in node.get("Plans", [])]
            return obj
        out["plans"][name] = summary(plan)
    out["checks"] = {}
    def reject(name, expected, sql, args=()):
        try:
            with db.transaction():
                db.execute(sql, args)
        except psycopg.Error as e:
            if e.sqlstate != expected:
                raise
            out["checks"][name] = [e.sqlstate, e.diag.constraint_name]
        else:
            raise AssertionError(name)

    # Disposable QA inputs, never written to the classroom snapshot.
    with db.transaction(force_rollback=True):
        fid = rows("SELECT min(id) FROM film")[0][0]
        a,b = [r[0] for r in rows("""INSERT INTO app_user(username,nickname,password_hash)
            VALUES ('qa_one','QA','disabled'),('qa_two','QA','disabled') RETURNING id""")]
        reject("username","23505","INSERT INTO app_user(username,nickname,password_hash) VALUES ('qa_one','QA','disabled')")
        reject("missing_title","23502","UPDATE film SET title=NULL WHERE id=%s",(fid,))
        reject("missing_score","23514","UPDATE film SET source_score=NULL WHERE id=%s",(fid,))
        reject("blank_tag","23514","INSERT INTO tag(name) VALUES ('　')")
        reject("missing_parent","23503","INSERT INTO rating(user_id,film_id,stars) VALUES (%s,-1,3)",(a,))
        for value in ("0","4.5","6"):
            reject("stars_"+value,"23514","INSERT INTO rating(user_id,film_id,stars) VALUES (%s,%s,%s)",(a,fid,value))
        db.execute("INSERT INTO rating(user_id,film_id,stars) VALUES (%s,%s,3),(%s,%s,5)",(a,fid,b,fid))
        reject("duplicate_vote","23505","INSERT INTO rating(user_id,film_id,stars) VALUES (%s,%s,4)",(a,fid))
        reject("self_follow","23514","INSERT INTO follow VALUES (%s,%s)",(a,a))
        db.execute("INSERT INTO follow VALUES (%s,%s)",(a,b))
        reject("duplicate_follow","23505","INSERT INTO follow VALUES (%s,%s)",(a,b))
        rid = rows("INSERT INTO review(user_id,film_id,body) VALUES (%s,%s,'QA') RETURNING id",(a,fid))[0][0]
        reject("self_like","23514","INSERT INTO review_like VALUES (%s,%s)",(a,rid))
        db.execute("INSERT INTO review_like VALUES (%s,%s)",(b,rid))
        reject("duplicate_like","23505","INSERT INTO review_like VALUES (%s,%s)",(b,rid))
        reject("author_change","23514","UPDATE review SET user_id=%s WHERE id=%s",(b,rid))
        db.execute("DELETE FROM review WHERE id=%s",(rid,))
        if rows("SELECT count(*) FROM review_like")[0][0]:
            raise AssertionError("cascade")
        out["cascade"] = True
        out["stats"] = []
        for action, expected in [
            ("insert",(2,"4.00",[0,0,1,0,1])), ("edit",(2,"4.50",[0,0,0,1,1])),
            ("withdraw",(1,"4.00",[0,0,0,1,0])), ("clear",(0,None,[0]*5))]:
            if action=="edit":
                db.execute("UPDATE rating SET stars=4 WHERE user_id=%s",(a,))
            if action in ("withdraw","clear"):
                db.execute("DELETE FROM rating WHERE user_id=%s",(b if action=="withdraw" else a,))
            result = rows("SELECT voters,mean::text,distribution FROM film_stats WHERE film_id=%s",(fid,))[0]
            if result != expected:
                raise AssertionError(action)
            out["stats"].append([action,*result])
    if rows("SELECT count(*) FROM app_user")[0][0]:
        raise AssertionError("rollback")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("folder",type=Path)
    ap.add_argument("--reviewed-permission",action="store_true",required=True)
    ap.add_argument("--stdout-only", action="store_true")
    args = ap.parse_args()
    batch = load_classroom(args.folder,ROOT)
    with database("authorized",batch) as (env,_):
        with psycopg.connect(host="127.0.0.1",hostaddr="127.0.0.1",port=env["PGPORT"],
                            dbname=env["PGDATABASE"],user=env["PGUSER"],password=env["PGPASSWORD"],
                            sslmode="disable",gssencmode="disable",options="-c search_path=public") as db:
            result = inspect(db,batch)
    print(json.dumps(result,ensure_ascii=False,indent=2))
    if not args.stdout_only:
        (ROOT/"evidence"/"design.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
