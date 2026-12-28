"""Browser-based public detail collector. No stealth, session extraction or challenge handling."""
import argparse
from datetime import datetime,timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from time import sleep
from urllib.parse import urlsplit

from collect_classroom import HOST, ROOT, Stop, stamp, read_robots, robots_wait, write
from douban_seed import Invalid, inside_git_tree, local_file, read_batch

# Same read-only field extraction tested in user-authorized Windows Edge,
# adapted to the ordinary standalone Playwright API; no private account fields.
EXTRACT = r"""() => {
 const visible=e=>e&&e.getClientRects().length>0;
 const vals=q=>[...document.querySelectorAll(q)].filter(visible)
     .map(e=>e.innerText.trim().replace(/\s+/g,' ')).filter(Boolean);
 const u=new URL(location.href);
 const match=u.pathname.match(/^\/subject\/(\d+)\/$/);
 if(u.hostname!=='movie.douban.com'||!match) throw Error('not a movie detail');
 const summary=vals('.all.hidden, [property="v:summary"]');
 const versions=[...document.querySelectorAll('[property="v:summary"], #link-report .all, #link-report-intra .all')];
 if(!summary[0]||/展开全部/.test(summary[0])||
    versions.some(e=>!visible(e)&&e.textContent.trim().replace(/\s+/g,' ').length>summary[0].length)||
    vals('#link-report a, #link-report-intra a').some(s=>s.includes('展开全部')))
    throw Error('summary not expanded');
 const reviews=vals('#hot-comments .short')
    .filter(s=>s.length<=160&&!/https?:\/\/|www\.|@|\d{6,}|豆友/.test(s)).slice(0,2);
 return {id:match[1],url:u.origin+u.pathname,
     captured_at:new Date().toISOString().replace(/\.\d+Z$/,'Z'),
     title:vals('[property="v:itemreviewed"]')[0],
     year:Number((vals('h1 .year')[0]||'').replace(/[()]/g,'')),
     directors:vals('[rel="v:directedBy"]'),tags:vals('[property="v:genre"]'),
     synopsis:summary[0],score:Number(vals('[property="v:average"]')[0]),
     short_reviews:reviews.map(excerpt=>({excerpt,url:u.origin+u.pathname+'comments/'}))};
}"""

def collect(private, ids, channel):
    from playwright.sync_api import sync_playwright, Error
    p=private.resolve(strict=True)
    if not p.is_dir() or p.is_relative_to(ROOT) or inside_git_tree(p):
        raise Stop("private directory must be outside Git and code folder")
    if len(ids)>10 or len(ids)!=len(set(ids)) or not all(re.fullmatch(r"[1-9][0-9]{5,11}",i) for i in ids):
        raise Stop("choose 1–10 unique approved subject IDs")
    snapshot, receipt, auditfile, stopped = [p/n for n in (
        "snapshot.json","permission.receipt","browser-audit.json","COLLECTION_STOPPED")]
    if any(x.is_symlink() for x in (snapshot,receipt,auditfile,stopped)):
        raise Stop("linked inputs not accepted")
    if snapshot.exists() or auditfile.exists() or stopped.exists():
        raise Stop("use a fresh collection directory; no automatic repeat or replacement")
    permit_hash=sha256(local_file(receipt)).hexdigest()
    batch=dict(format="pj2-snapshot-v1",source="douban",scope="course_only",permission_sha256=permit_hash,films=[])
    audit=dict(method="ordinary browser navigation + visible DOM fields",events=[])
    error=None
    try:
        robots=read_robots(p)
        delay=max(robots_wait(robots,f"/subject/{i}/") for i in ids)
        with sync_playwright() as pw:
            # Default browser settings. No user profile, cookies, proxies, or
            # modifications to browser / security checks.
            browser=pw.chromium.launch(channel=channel,headless=False)
            try:
                page=browser.new_page()
                for fid in ids:
                    sleep(delay)
                    url=f"{HOST}/subject/{fid}/"
                    event=dict(requested=url,at=stamp())
                    audit["events"].append(event)
                    try:
                        nav=[]
                        def observe(r):
                            if r.request.is_navigation_request() and r.frame == page.main_frame:
                                nav.append(r)
                        page.on("response",observe)
                        try:
                            response=page.goto(url,wait_until="domcontentloaded",timeout=30000)
                            if response and response.status==200:
                                # Allow ordinary client-side navigation to settle. Never click an interstitial.
                                page.wait_for_timeout(4500)
                                page.wait_for_load_state("domcontentloaded",timeout=15000)
                        finally:
                            page.remove_listener("response",observe)
                        event["navigation_statuses"]=[r.status for r in nav]
                        event["final_host"]=urlsplit(page.url).hostname
                        response=nav[-1] if nav else response
                        if response is None:
                            raise Stop("no navigation response")
                        # Only the actual film route is accepted; no challenge
                        # interaction and no alternate requests.
                        if (page.url.split("?")[0].split("#")[0]!=url or response.status!=200
                                or response.url.split("?")[0]!=url):
                            raise Stop(f"final page not accepted (HTTP {response.status})")
                        if page.locator('h1 [property="v:itemreviewed"]').count()!=1:
                            raise Stop("film title not visible or unexpected page")
                        expand=page.locator('a:visible').filter(has_text=re.compile(r"^\s*[(（]?展开全部[)）]?\s*$"))
                        event['expand_buttons']=expand.count()
                        if expand.count()==1 and expand.is_visible():
                            expand.click(timeout=3000)
                            page.wait_for_timeout(500)
                        event['summary_lengths']=page.locator('[property="v:summary"], .all.hidden').evaluate_all(
                            "es=>es.map(e=>e.getClientRects().length?e.innerText.trim().length:0)")
                        row=page.evaluate(EXTRACT)
                        if row.get("id")!=fid or row.get("url")!=url:
                            raise Stop("unexpected subject")
                        candidate={**batch,"films":[*batch["films"],row]}
                        # Validate full record before making it durable.
                        write(snapshot,candidate,lambda x:read_batch(x,receipt))
                        batch=candidate
                        event.update(result="accepted",source_url=url,
                                     review_count=len(row["short_reviews"]),
                                     record_sha256=sha256(json.dumps(row,ensure_ascii=False,sort_keys=True).encode()).hexdigest())
                    except (Stop,Error,Invalid) as e:
                        event["result"]="stopped"
                        # Do not store verification URLs or other session details.
                        diagnostic=str(e).splitlines()[0].split("https:")[0][:100]
                        raise Stop(str(e) if isinstance(e,Stop) else diagnostic) from None
            finally:
                browser.close()
    except (Stop,Error,Invalid) as e:
        error=str(e)
        stopped.write_text(stamp()+" "+error+"\n",encoding="utf-8")
    audit.update(result="stopped" if error else "complete",
                 retained_count=len(batch["films"]))
    if error:audit["blocker"]=error
    write(auditfile,audit)
    print(json.dumps({"films":len(batch["films"]),"short_reviews":sum(len(r["short_reviews"]) for r in batch["films"]),"result":audit["result"]},ensure_ascii=False))
    if error: raise Stop(error)

if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("private_directory",type=Path)
    ap.add_argument("subject_ids",nargs="+")
    ap.add_argument("--channel",choices=["msedge","chrome","chromium"],default="msedge")
    ap.add_argument("--reviewed-permission",action="store_true")
    a=ap.parse_args()
    if not a.reviewed_permission: ap.error("verify permission before collection")
    os.umask(0o077)
    try: collect(a.private_directory,a.subject_ids,a.channel)
    except (Invalid,OSError,ImportError) as e: ap.exit(2,"Stopped: "+str(e)+"\n")
