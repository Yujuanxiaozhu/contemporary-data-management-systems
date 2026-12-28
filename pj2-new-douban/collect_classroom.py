"""Two-film smoke / max ten, no login, no retries or comment/profile-page fetches."""
import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from douban_seed import Invalid, local_file, read_batch, inside_git_tree

ROOT=Path(__file__).resolve().parent
HOST="https://movie.douban.com"
ROBOTS=HOST+"/robots.txt"
UA="ECNU-PJ2-Classroom/1.0"
VOID=set("meta link br hr img input source area base embed param wbr col track".split())
PII=re.compile(r"https?://|www\.|@|(?:微信|加我|私聊|手机|邮箱|QQ)\s*[:：]|[0-9]{6,}|豆友",re.I)


class Stop(Invalid): pass

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kw): return None


@dataclass
class Element:
    tag:str
    a:dict=field(default_factory=dict)
    children:list=field(default_factory=list)

    def walk(self):
        yield self
        for n in self.children:
            if isinstance(n,Element): yield from n.walk()

    def text(self):
        if self.tag in ("script","style","noscript"): return ""
        if self.tag=="br": return "\n"
        return "".join(n if isinstance(n,str) else n.text() for n in self.children)

    def has(self,attr,name):
        return name in (self.a.get(attr) or "").split()


class Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack=[Element("root")]

    def handle_starttag(self,tag,attrs):
        n=Element(tag,dict(attrs)); self.stack[-1].children.append(n)
        if tag not in VOID:
            if len(self.stack)>120: raise Stop("unexpected HTML nesting")
            self.stack.append(n)

    def handle_startendtag(self,tag,attrs):
        self.handle_starttag(tag,attrs)
        if tag not in VOID: self.stack.pop()

    def handle_endtag(self,tag):
        for i in range(len(self.stack)-1,0,-1):
            if self.stack[i].tag==tag:
                del self.stack[i:]; break

    def handle_data(self,t): self.stack[-1].children.append(t)


def parse_subject(html,fid,stamp):
    url=f"{HOST}/subject/{fid}/"
    p=Page(); p.feed(html); p.close()
    nodes=list(p.stack[0].walk())

    def values(attr,marker):
        return list(dict.fromkeys(t for n in nodes if n.tag!="meta" and n.has(attr,marker)
                                   if (t:=" ".join(n.text().split()))))

    def one(prop,limit):
        a=values("property",prop)
        if len(a)!=1 or len(a[0])>limit: raise Stop("missing or unexpected "+prop)
        return a[0]

    canonical={n.a.get("href") for n in nodes if n.tag=="link" and n.has("rel","canonical")}
    if canonical and canonical!={url}: raise Stop("subject canonical URL mismatch")
    title=one("v:itemreviewed",220)
    synopsis=one("v:summary",1200)
    raw_score=one("v:average",10)
    if not re.fullmatch(r"(?:[1-9](?:\.[0-9]{1,2})?|10(?:\.0{1,2})?)",raw_score):
        raise Stop("missing real source rating")
    year=next((int(m.group(1)) for n in nodes if n.has("class","year")
               if (m:=re.fullmatch(r"\s*\(([0-9]{4})\)\s*",n.text()))),None)
    directors=values("rel","v:directedBy"); genres=values("property","v:genre")
    if not year or not directors or not genres: raise Stop("missing year, director or genre")
    comments=[]
    for item in nodes:
        if not item.has("class","comment-item"): continue
        body=next((n.text().strip() for n in item.walk() if n.has("class","short")),"")
        if 0<len(body)<=160 and body==" ".join(body.split()) and not PII.search(body):
            if body not in comments: comments.append(body)
        if len(comments)>=2: break
    if not comments: raise Stop("no eligible exact short-preview excerpt; no secondary request")
    return dict(id=fid,url=url,captured_at=stamp,title=title,year=year,directors=directors,
                tags=genres,synopsis=synopsis,score=float(raw_score),
                short_reviews=[{"excerpt":x,"url":url+"comments/"} for x in comments])


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get(url,mime,limit):
    try:
        op=build_opener(NoRedirect())
        with op.open(Request(url,headers={"User-Agent":UA,"Accept":mime}),timeout=12) as r:
            if r.status!=200 or r.geturl()!=url or r.headers.get_content_type()!=mime:
                raise Stop(f"{url}: unexpected response type/status; stopped")
            raw=r.read(limit+1)
            if not raw or len(raw)>limit: raise Stop(f"{url}: missing/oversized response; stopped")
            return raw.decode(r.headers.get_content_charset() or "utf-8"),sha256(raw).hexdigest()
    except HTTPError as e:
        raise Stop(f"{url}: HTTP {e.code} {e.reason}; no retry or alternate route") from None
    except (URLError,TimeoutError,UnicodeError,LookupError) as e:
        raise Stop(f"{url}: {type(e).__name__}: {e}") from None


def robots_wait(text,path):
    """Conservative: honor any applicable matching Disallow, plus stricter pacing."""
    groups=[]; names=[]; rules=[]
    for orig in text.splitlines():
        line=orig.split("#",1)[0].strip()
        if ":" not in line: continue
        k,v=(x.strip() for x in line.split(":",1)); k=k.casefold()
        if k=="user-agent":
            if rules:
                groups.append((names,rules)); names=[]; rules=[]
            names.append(v.casefold())
        elif names and k in ("disallow","allow","crawl-delay","request-rate"):
            rules.append((k,v))
    if names: groups.append((names,rules))
    if not any("*" in agents for agents,_ in groups): raise Stop("no verified general robots group")
    seconds=5.0
    for agents,rules in groups:
        if "*" not in agents and not any(x and x in UA.casefold() for x in agents): continue
        for k,v in rules:
            if k=="disallow" and v:
                pattern=re.escape(v.removesuffix("$")).replace(r"\*",".*")
                if re.match(pattern+("$" if v.endswith("$") else ""),path):
                    raise Stop("robots does not allow "+path)
            if k=="crawl-delay": seconds=max(seconds,float(v))
            if k=="request-rate":
                count,period=map(int,v.split("/"))
                if count<1: raise Stop("unusable robots rate")
                seconds=max(seconds,period/count)
    if not 5<=seconds<=120: raise Stop("unsupported robots pacing; stopped")
    return seconds


def write(path,obj,validate=None):
    tmp=None
    try:
        with NamedTemporaryFile(mode="w",encoding="utf-8",dir=path.parent,delete=False) as f:
            tmp=Path(f.name); json.dump(obj,f,ensure_ascii=False,indent=2); f.write("\n")
        if validate: validate(tmp)
        os.replace(tmp,path)
    finally:
        if tmp: tmp.unlink(missing_ok=True)


def read_robots(p):
    c=p/"robots-cache.json"
    if c.exists():
        o=json.loads(local_file(c))
        age=(datetime.now(timezone.utc)-datetime.fromisoformat(o["observed_at"])).total_seconds()
        if o["url"]==ROBOTS and 0<=age<=900 and sha256(o["body"].encode()).hexdigest()==o["sha256"]:
            print("Reused official robots receipt",o["observed_at"],o["sha256"],flush=True)
            return o["body"]
    body,digest=get(ROBOTS,"text/plain",32768)
    write(c,dict(url=ROBOTS,observed_at=stamp(),body=body,sha256=sha256(body.encode()).hexdigest(),
                 http_body_sha256=digest))
    print("robots HTTP 200",digest)
    return body


def collect(private,ids,phase):
    p=private.resolve(strict=True)
    if not p.is_dir() or p.is_relative_to(ROOT) or inside_git_tree(p):
        raise Stop("choose a private directory outside Git and the program directory")
    snapshot,receipt,log,stop,cached=[p/x for x in ("snapshot.json","permission.receipt",
              "collection-audit.json","COLLECTION_STOPPED","robots-cache.json")]
    if any(x.is_symlink() for x in (snapshot,receipt,log,stop,cached)): raise Stop("symlinked input/log refused")
    if stop.exists(): raise Stop("prior refusal preserved; no automatic repeat")
    permit_hash=sha256(local_file(receipt)).hexdigest()
    if phase=="expand":
        prior=read_batch(snapshot,receipt); audit=json.loads(local_file(log))
        if prior.scope!="course_only" or len(prior.films)!=2 or audit["result"]!="complete smoke":
            raise Stop("expansion requires complete two-record smoke")
        obj=json.loads(local_file(snapshot))
    else:
        if snapshot.exists() or log.exists() or len(ids)>2: raise Stop("new smoke is at most two subjects")
        obj=dict(format="pj2-snapshot-v1",source="douban",scope="course_only",
                 permission_sha256=permit_hash,films=[])
        audit=dict(user_agent=UA,events=[])
    old={f["id"] for f in obj["films"]}
    if len(ids)!=len(set(ids)) or old.intersection(ids) or len(old)+len(ids)>10 or not all(
        re.fullmatch(r"[1-9][0-9]{5,11}",i) for i in ids):
        raise Stop("numeric unique subject IDs only; at most ten, no previously collected IDs")
    error=None
    try:
        robots=read_robots(p)
        delays=[robots_wait(robots,f"/subject/{fid}/") for fid in ids]
        for fid in ids:
            sleep(max(delays))
            u=f"{HOST}/subject/{fid}/"; ts=stamp()
            event=dict(url=u,at=ts); audit["events"].append(event)
            print(ts,"GET",u,flush=True)
            try:
                html,digest=get(u,"text/html",2_500_000)
                event["body_sha256"]=digest
                row=parse_subject(html,fid,ts)
                del html
                obj["films"].append(row)
                event.update(result="accepted",review_count=len(row["short_reviews"]))
                print("HTTP 200; normalized fields and",event["review_count"],"local excerpts",flush=True)
            except Stop as e:
                event.update(result="stopped",error=str(e)); raise
    except Stop as e:
        error=str(e); stop.write_text(stamp()+" "+error+"\n",encoding="utf-8")
    audit["result"]="stopped" if error else "complete "+phase
    if error: audit["blocker"]=error
    audit["retained_count"]=len(obj["films"])
    write(log,audit)
    if obj["films"]:
        write(snapshot,obj,lambda x:read_batch(x,receipt))
        print("local snapshot SHA-256",sha256(snapshot.read_bytes()).hexdigest(),flush=True)
    if error: raise Stop(error)


if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("phase",choices=["smoke","expand"])
    ap.add_argument("private_directory",type=Path)
    ap.add_argument("subject_id",nargs="+")
    ap.add_argument("--reviewed-permission",action="store_true")
    a=ap.parse_args()
    if not a.reviewed_permission: ap.error("verify course scope and applicable permission before collecting")
    os.umask(0o077)
    try: collect(a.private_directory,a.subject_id,a.phase)
    except (OSError,Invalid,KeyError,ValueError,TypeError) as e: ap.exit(2,f"Stopped: {e}\n")
