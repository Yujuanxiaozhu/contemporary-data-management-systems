"""Local-only Edge regression. All interactions live in a disposable database."""
import argparse
import os
from pathlib import Path
import secrets
import threading
import time
import uvicorn
from playwright.sync_api import sync_playwright, expect
from classroom import ROOT, load_classroom
from demo import database, free_port


def exercise(page, films):
    expect.set_options(timeout=15000)
    page.set_default_timeout(15000)
    button = lambda name: page.get_by_role("button", name=name, exact=True)
    click = lambda name: button(name).click()
    cards = page.locator("#cards article")
    title = page.locator("#detail h2")
    expect(cards).to_have_count(len(films))
    for film in films:
        page.locator("#cards").get_by_role("button", name=film.title, exact=True).click()
        expect(title).to_contain_text(film.title)
        expect(page.locator("#detail > p").nth(1)).to_have_text(film.synopsis)
        expect(page.locator("#detail details p")).to_have_count(len(film.excerpts))
        expect(page.locator("#evaluation")).to_contain_text("登录后")
        click("← 返回列表")
    print("PASS catalog, synopsis and short review counts", len(films), flush=True)
    first, second = films[:2]
    page.fill("#q", first.title)
    page.fill("#tag", first.tags[0])
    click("查询")
    expect(cards).to_have_count(1)
    expect(cards.first).to_contain_text(first.title)
    click("全部电影")
    expect(cards).to_have_count(len(films))
    expect(cards.first).to_contain_text(first.title)
    print("PASS title and tag filter, reset", flush=True)
    page.fill("#username", "qa_" + secrets.token_hex(4))
    page.fill("#nickname", "QA")
    page.fill("#password", secrets.token_hex(12))
    click("注册并登录")
    expect(page.locator("#account")).to_contain_text("QA")
    page.set_viewport_size({"width":390,"height":844})
    last = cards.last.locator(".link")
    last.scroll_into_view_if_needed()
    y = page.evaluate("scrollY")
    last.click()
    expect(page.locator("#choices")).to_be_in_viewport(ratio=1)
    assert "#/film/" in page.url
    expect(page.locator("#catalog")).to_be_hidden()
    page.go_back()
    expect(last).to_be_in_viewport()
    assert abs(page.evaluate("scrollY") - y) <= 1
    print("PASS 390x844 detail stars and back scroll", flush=True)
    for film, stars in [(first, "3"), (second, "5")]:
        page.locator("#cards").get_by_role("button", name=film.title, exact=True).click()
        expect(title).to_contain_text(film.title)
        click(stars + " 星")
        expect(page.locator("#detail h3").first).to_contain_text(stars + ".00 / 5")
        click("← 返回列表")
    click("站内高分榜")
    expect(cards).to_have_count(2)
    expect(cards.first).to_contain_text(second.title)
    cards.first.locator(".link").click()
    expect(title).to_contain_text(second.title)
    page.fill("#body", "正在写的短评")
    click("2 星")
    expect(cards.first).to_contain_text(first.title)
    expect(page.locator("#detail h3").first).to_contain_text("2.00 / 5")
    expect(page.locator("#body")).to_have_value("正在写的短评")
    expect(page.locator("#choices .on")).to_have_count(2)
    click("撤销评分")
    expect(page.locator("#undoRating")).to_be_hidden()
    expect(page.locator("#body")).to_have_value("正在写的短评")
    expect(page.locator("#choices .on")).to_have_count(0)
    expect(cards).to_have_count(1)
    expect(cards.first).to_contain_text(first.title)
    print("PASS rank order, reversal after edit, withdrawal", flush=True)
    page.fill("#body", "[QA] UI")
    click("发表短评")
    click("删除短评")
    expect(button("发表短评")).to_be_visible()
    click("我的记录")
    page.fill("#name", "QA")
    click("创建片单")
    for i, film in enumerate([first, second]):
        page.select_option("#pick", label=film.title)
        page.fill("#reason", "QA " + str(i))
        click("加入片单")
        expect(button("移除")).to_have_count(i+1)
        expect(page.locator("#detail p").last).to_contain_text(film.title)
    button("移除").first.click()
    expect(button("移除")).to_have_count(1)
    page.once("dialog", lambda dialog: dialog.accept())
    click("删除片单")
    expect(button("创建片单")).to_be_visible()
    click("退出")
    expect(page.locator("#username")).to_be_visible()
    print("PASS review create/delete, two-film list, remove, delete, logout")


def main(folder):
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
                    page = browser.new_page()
                    page.goto(f"http://127.0.0.1:{port}/")
                    exercise(page, batch.films)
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
    main(parser.parse_args().folder)
