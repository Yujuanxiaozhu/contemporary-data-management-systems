"""Read-only API checks after loading a private real Douban snapshot."""
import sys,os,argparse
from pathlib import Path
from classroom import load_classroom,ROOT
from demo import database
from fastapi.testclient import TestClient
from app import app

def main(p):
    if not __debug__: raise RuntimeError("do not run with -O")
    batch=load_classroom(p,ROOT)
    with database("authorized",batch) as(env,call):
        old=dict(os.environ)
        try:
            os.environ.update({k:v for k,v in env.items() if k.startswith("PG")})
            with TestClient(app) as c:
                def get(path,**kw):
                    r=c.get(path,**kw);assert r.status_code==200,(path,r.status_code);return r.json()
                films=get('/api/films')
                by_source={x["source_id"]:x for x in films}
                assert len(films)==len(batch.films)
                def ids(**params):
                    actual = sorted(x["source_id"] for x in get("/api/films",params=params))
                    print("FILTER", params, actual, flush=True)
                    return actual
                for q,tag in [("星",""),("","科幻"),("星","科幻"),("星","犯罪"),("","不存在的测试分类")]:
                    expected=sorted(f.source_id for f in batch.films if q in f.title and (not tag or tag in f.tags))
                    assert ids(**{k:v for k,v in dict(q=q,tag=tag).items() if v})==expected
                for f in batch.films:
                    item=by_source[f.source_id]
                    assert item["title"]==f.title
                    fid=item["id"]
                    assert fid in [x["id"] for x in get('/api/films',params={'q':f.title,'tag':f.tags[0]})]
                    detail=get(f'/api/films/{fid}')
                    assert detail['synopsis']==f.synopsis and float(detail['source_score'])==float(f.score)
                    assert [x['excerpt'] for x in detail['samples']]==[x.excerpt for x in f.excerpts]
                    assert detail['voters']==0 and detail['distribution']==[0]*5 and detail['reviews']==[]
                assert get('/api/rankings')==[]
                print('PASS real snapshot list, title+tag filtering, exact details, source/interaction separation and rank exclusion',len(films))
        finally:
            for k in list(os.environ):
                if k not in old: del os.environ[k]
            os.environ.update(old)

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("private_directory",type=Path)
    p.add_argument("--reviewed-permission",action="store_true")
    a=p.parse_args()
    if not a.reviewed_permission:p.error("review data permission")
    main(a.private_directory)
