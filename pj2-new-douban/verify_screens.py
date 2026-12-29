"""Capture unmodified Edge viewports and element screenshots on a disposable local site."""
import argparse
import hashlib
import json
import os
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path
import uvicorn
from playwright.sync_api import sync_playwright, expect
from classroom import ROOT, load_classroom, inside_git_tree
from demo import database, free_port


def exercise(browser, base, batch, dst):
    expect.set_options(timeout=20000)
    first, second = batch.films[:2]
    def open_page():
        page = browser.new_page(viewport={"width":1200,"height":960},device_scale_factor=1)
        page.set_default_timeout(20000)
        page.on('response',lambda r: print('HTTP',r.request.method,r.url.split('?')[0].replace(base,''),r.status,flush=True))
        page.goto(base)
        expect(page.locator('#cards article')).to_have_count(len(batch.films))
        expect(page.locator('#cards article').first).to_contain_text(first.title)
        return page
    def btn(p,name):
        return p.get_by_role("button",name=name,exact=True)
    def click(p,name):
        btn(p,name).click()
    def search(p,q,tag,n):
        p.fill('#q',q)
        p.fill('#tag',tag)
        click(p,'查询')
        expect(p.locator('#heading')).to_have_text('电影目录 · '+str(n))
        expect(p.locator('#cards article')).to_have_count(n)
    def register(p,who):
        p.fill('#username','qa_'+who.lower()+'_'+secrets.token_hex(3))
        p.fill('#password',secrets.token_hex(10))
        p.fill('#nickname','测试用户'+who)
        click(p,'注册并登录')
        expect(p.locator('#account')).to_contain_text('测试用户'+who)
        p.locator('#cards article').first.locator('.link').click()
        expect(p.locator('#stars')).to_be_visible()
    def score(p,stars,expected):
        click(p,str(stars)+' 星')
        expect(p.locator('#detail h3').first).to_contain_text(expected)
        expect(p.locator('#cards .active .score')).to_contain_text(expected)
    def shot(p,num,selector=None):
        p.mouse.move(0,0)
        p.evaluate("window.scrollTo(0,0)")
        file=dst/(num+'.png')
        if selector:
            p.locator(selector).screenshot(path=file)
        else:
            p.screenshot(path=file)
        record=dict(png=file.name,sha256=hashlib.sha256(file.read_bytes()).hexdigest(),
                    captured_at=datetime.now().astimezone().isoformat(timespec='seconds'),
                    region=selector or "viewport",edge=browser.version,account=p.locator('#account').inner_text(),
                    heading=p.locator('#heading').inner_text(),message=p.locator('#msg').inner_text())
        print("CAPTURE",json.dumps(record,ensure_ascii=False),flush=True)
    a=open_page()
    shot(a,'01-catalog')
    search(a,'星','科幻',1)
    match, = [f for f in batch.films if '星' in f.title and '科幻' in f.tags]
    expect(a.locator('#cards')).to_contain_text(match.title)
    shot(a,'02-filter')
    search(a,'星','犯罪',0)
    expect(a.locator('#cards')).to_contain_text('试试其他')
    shot(a,'03-empty')
    click(a,'全部电影')
    expect(a.locator('#cards article').first).to_contain_text(first.title)
    register(a,'A')
    a.select_option('#state','watched')
    click(a,'保存标记')
    expect(btn(a,'取消标记')).to_be_visible()
    score(a,3,'3.00 / 5 · 1 人')
    shot(a,'16-stars','#evaluation')
    a.fill('#body','[QA] 短评发布测试')
    click(a,'发表短评')
    expect(btn(a,'删除短评')).to_be_visible()
    shot(a,'04-publish','#detail')
    a.fill('#body','[QA] 短评修改测试')
    click(a,'修改短评')
    expect(a.locator('#detail p').last).to_have_text('[QA] 短评修改测试')
    click(a,'我的记录')
    expect(a.locator('#detail')).to_contain_text('看过')
    expect(a.locator('#detail')).to_contain_text('[QA] 短评修改测试')
    shot(a,'05-history')
    a.fill('#name','双片片单测试')
    a.fill('#description','课堂操作验证')
    click(a,'创建片单')
    for i,f in enumerate([first,second]):
        a.select_option('#pick',label=f.title)
        a.fill('#reason','[QA] 推荐语 '+str(i+1))
        click(a,'加入片单')
        expect(btn(a,'移除')).to_have_count(i+1)
        expect(a.locator('#detail p').last).to_contain_text(f.title)
    shot(a,'06-list')
    b=open_page()
    register(b,'B')
    score(b,5,'4.00 / 5 · 2 人')
    click(b,'有用')
    expect(b.locator('#detail')).to_contain_text('有用 1')
    shot(b,'07-votes-like','#detail')
    click(b,'有用')
    expect(b.locator('#msg')).to_contain_text('409')
    shot(b,'08-duplicate')
    click(b,'测试用户A #1')
    expect(btn(b,'双片片单测试')).to_be_visible()
    click(b,'关注')
    expect(btn(b,'取消关注')).to_be_visible()
    click(b,'关注与动态')
    expect(b.locator('#detail')).to_contain_text('[QA] 短评修改测试')
    shot(b,'09-feed')
    click(a,'关注与动态')
    expect(btn(a,'测试用户B #2')).to_be_visible()
    shot(a,'10-fans')
    click(a,'← 返回列表')
    a.locator('#cards').get_by_role('button',name=second.title,exact=True).click()
    expect(a.locator('#detail h2')).to_contain_text(second.title)
    score(a,5,'5.00 / 5 · 1 人')
    click(a,'← 返回列表')
    click(a,'站内高分榜')
    cards=a.locator('#cards article')
    expect(cards).to_have_count(2)
    expect(cards.first).to_contain_text(second.title)
    shot(a,'11-rank','#cards')
    cards.first.locator('.link').click()
    score(a,2,'2.00 / 5 · 1 人')
    expect(cards.first).to_contain_text(first.title)
    click(a,'← 返回列表')
    shot(a,'12-reorder','#cards')
    cards.last.locator('.link').click()
    click(a,'撤销评分')
    expect(cards).to_have_count(1)
    expect(a.locator('#detail h3').first).to_contain_text('暂无评分')
    click(a,'← 返回列表')
    shot(a,'13-withdraw','#cards')
    a.locator('#cards').get_by_role('button',name=first.title,exact=True).click()
    expect(btn(a,'删除短评')).to_be_visible()
    click(a,'删除短评')
    expect(a.locator('#detail')).to_contain_text('站内短评 · 0')
    shot(a,'14-deleted','#detail')
    click(b,'关注与动态')
    expect(b.locator('#detail')).not_to_contain_text('短评修改测试')
    expect(b.locator('#detail')).to_contain_text('3 星')
    shot(b,'15-feed-after')
    print("PASS Edge evidence",len(list(dst.glob("*.png"))),flush=True)


def main(folder, dst):
    dst=dst.resolve()
    if dst.is_relative_to(ROOT) or inside_git_tree(dst.parent):
        raise ValueError("use fresh private folder")
    dst.mkdir()
    batch = load_classroom(folder, ROOT)
    if len(batch.films) < 2:
        raise ValueError("two films required")
    with database("authorized", batch) as (env, _):
        old = os.environ.copy()
        port = free_port()
        server = uvicorn.Server(uvicorn.Config("app:app", host="127.0.0.1", port=port, log_level="error"))
        thread = threading.Thread(target=server.run, daemon=True)
        try:
            os.environ.clear()
            os.environ.update(env)
            thread.start()
            for _ in range(150):
                if server.started:
                    break
                time.sleep(.1)
            if not server.started:
                raise RuntimeError("local service failed")
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel="msedge", headless=True)
                try:
                    exercise(browser, f"http://127.0.0.1:{port}", batch, dst)
                finally:
                    browser.close()
        finally:
            server.should_exit = True
            thread.join(8)
            os.environ.clear()
            os.environ.update(old)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("--reviewed-permission", required=True, action="store_true")
    parser.add_argument("dst", type=Path)
    args=parser.parse_args()
    main(args.folder,args.dst)
