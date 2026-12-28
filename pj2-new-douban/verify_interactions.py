"""Local API integration tests against a private, genuine Douban snapshot.

Explicit test accounts and requests are created only in a newly initialized
temporary PostgreSQL database. They are not seed data, Douban reviews, or
actual audience ratings; database cleanup discards them at exit.
"""
import argparse
import json
import os
from pathlib import Path
import secrets
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
from app import app
from classroom import load_classroom, ROOT
from demo import database


def verify(private):
    if not __debug__:
        raise RuntimeError("do not run verification with -O")
    batch = load_classroom(private, ROOT)
    passed = []
    skipped = []

    def check(label, condition):
        if not condition:
            raise AssertionError(label)
        passed.append(label)
        print(f"PASS {label}", flush=True)

    with database("authorized", batch) as (env, _):
        previous = dict(os.environ)
        try:
            for k in list(os.environ):
                if k.upper().startswith("PG"):
                    del os.environ[k]
            os.environ.update({k: v for k, v in env.items() if k.startswith("PG")})
            with TestClient(app) as c:
                def request(method, url, status=200, actor=None, data=None, params=None):
                    headers = {"Authorization": f"Bearer {actor}"} if actor else {}
                    options = {"headers": headers}
                    if data is not None:
                        options["json"] = data
                    if params is not None:
                        options["params"] = params
                    r = c.request(method, url, **options)
                    print("HTTP", method, url, r.status_code, flush=True)
                    if r.status_code != status:
                        raise AssertionError(f"{method} {url}: expected {status}, got {r.status_code}")
                    return r.json()

                def get(url, **kw):
                    return request("GET", url, **kw)

                def post(url, **kw):
                    return request("POST", url, **kw)

                def state(fid):
                    film = get(f"/api/films/{fid}")
                    print("STATS", fid, film["voters"], film["mean"], film["distribution"],
                          "likes", [r["likes"] for r in film["reviews"]], flush=True)
                    return film

                def score_condition(record, voters, mean, distribution):
                    return (record["voters"] == voters and
                            ((record["mean"] is None and mean is None) or
                             (record["mean"] is not None and mean is not None and
                              float(record["mean"]) == mean)) and
                            record["distribution"] == distribution)

                entries = get("/api/films")
                check("real film IDs match captured snapshot",
                      {x["source_id"] for x in entries} == {x.source_id for x in batch.films})
                fid = entries[0]["id"]
                film_path = f"/api/films/{fid}"
                initial = state(fid)
                source_before = (initial["source_score"], initial["synopsis"], initial["samples"])
                check("initial score and reviews contain only genuine imported source records",
                      not initial["reviews"] and score_condition(initial, 0, None, [0]*5))
                check("empty local ranking excludes films with no votes", get("/api/rankings") == [])
                request("GET", "/api/me", status=401)
                check("anonymous private profile denied", True)

                # Temporary test accounts, not accounts or opinions from Douban.
                suffix = secrets.token_hex(4)
                def create_account(letter):
                    name = "qa_" + letter + "_" + suffix
                    password = secrets.token_urlsafe(20)
                    data = {"username": name, "password": password}
                    user = post("/api/register", status=201,
                                data={**data, "nickname": "Temporary QA " + letter})
                    return user["id"], data

                uid_a, login_a = create_account("a")
                uid_b, login_b = create_account("b")
                request("POST", "/api/register", status=409,
                        data={**login_a, "nickname": "Temporary QA duplicate"})
                request("POST", "/api/login", status=401,
                        data={**login_a, "password": secrets.token_urlsafe(20)})
                token_a = post("/api/login", data=login_a)["token"]
                token_b = post("/api/login", data=login_b)["token"]
                check("register, duplicate-name rejection, wrong-password rejection, login and profile",
                      get("/api/me", actor=token_a)["id"] == uid_a and
                      get("/api/me", actor=token_b)["id"] == uid_b)
                check("logged-in initial personal interaction history is empty",
                      all(get("/api/me", actor=token_a)[x] == []
                          for x in ("ratings", "reviews", "marks", "lists")))

                for mark in ("wish", "watching", "watched"):
                    request("PUT", film_path + "/mark", data={"state": mark}, actor=token_a)
                    marks = get("/api/me", actor=token_a)["marks"]
                    check(f"watch mark {mark} is a single current record",
                          len(marks) == 1 and marks[0]["state"] == mark)
                request("DELETE", film_path + "/mark", actor=token_a)
                check("watch mark removed", not get("/api/me", actor=token_a)["marks"])

                # Each value is a deliberately chosen API test action, not a film opinion.
                for bad in (0, 6, 2.5, "5", True):
                    request("POST", film_path + "/rating", status=422,
                            actor=token_a, data={"stars": bad})
                check("five malformed rating cases leave source film unvoted",
                      score_condition(state(fid), 0, None, [0]*5))
                request("POST", film_path + "/rating", status=401, data={"stars": 3})
                check("anonymous rating write denied", True)

                evaluation = post(film_path + "/evaluation", status=201, actor=token_a,
                                  data={"stars": 3, "body": "[QA] API transaction verification"})
                rid_a = evaluation["review"]["id"]
                duplicate = {"stars": 3}
                request("POST", film_path + "/rating", status=409, actor=token_a, data=duplicate)
                check("atomic evaluation and duplicate rating rejection",
                      score_condition(state(fid), 1, 3, [0, 0, 1, 0, 0]))
                post(film_path + "/rating", status=201, actor=token_b, data={"stars": 5})
                check("two test votes yield exact mean/count/distribution equal to hand check",
                      score_condition(state(fid), 2, 4, [0, 0, 1, 0, 1]))
                check("rated genuine film present in ranking",
                      fid in [x["id"] for x in get("/api/rankings")])
                if len(entries) >= 2:
                    # Local transactions only. Source scores never enter the ranking.
                    other = entries[1]["id"]
                    path = f"/api/films/{other}/rating"
                    def ranking():
                        ids = [r["id"] for r in get("/api/rankings")]
                        print("RANK", ids, flush=True)
                        return ids
                    post(path, status=201, actor=token_a, data={"stars": 5})
                    check("higher average precedes larger vote count", ranking() == [other, fid])
                    request("PATCH", path, actor=token_a, data={"stars": 4})
                    check("equal average uses vote count", ranking() == [fid, other])
                    post(path, status=201, actor=token_b, data={"stars": 4})
                    check("equal average and count use ascending film ID", ranking() == sorted([fid, other]))
                    request("PATCH", path, actor=token_b, data={"stars": 5})
                    check("edited vote moves second film to first", ranking() == [other, fid])
                    request("DELETE", path, actor=token_b)
                    check("withdrawal restores previous order", ranking() == [fid, other])
                    request("DELETE", path, actor=token_a)
                    check("last withdrawal removes only the second film", ranking() == [fid])
                request("PATCH", film_path + "/rating", actor=token_a, data={"stars": 4})
                check("rating update recalculates rather than adding a second vote",
                      score_condition(state(fid), 2, 4.5, [0, 0, 0, 1, 1]))

                request("PATCH", film_path + "/review", actor=token_b,
                        data={"body": "[QA] actor B has no own review"}, status=404)
                request("DELETE", film_path + "/review", actor=token_b, status=404)
                request("PATCH", film_path + "/review", actor=token_a,
                        data={"body": "[QA] edited API transaction check"})
                check("review author-specific update/delete and valid edit",
                      state(fid)["reviews"][0]["body"] == "[QA] edited API transaction check")
                request("POST", f"/api/reviews/{rid_a}/like", actor=token_a, status=403)
                post(f"/api/reviews/{rid_a}/like", actor=token_b, status=201)
                post(f"/api/reviews/{rid_a}/like", actor=token_b, status=409)
                check("self-like and duplicate like rejected; exact visible like count",
                      state(fid)["reviews"][0]["likes"] == 1)
                request("DELETE", f"/api/reviews/{rid_a}/like", actor=token_b)
                check("unlike decreases visible count", state(fid)["reviews"][0]["likes"] == 0)
                post(f"/api/reviews/{rid_a}/like", actor=token_b, status=201)

                post(f"/api/users/{uid_b}/follow", actor=token_b, status=422)
                post(f"/api/users/{uid_a}/follow", actor=token_b, status=201)
                post(f"/api/users/{uid_a}/follow", actor=token_b, status=409)
                check("directed follow relation, self and duplicate rejection",
                      [i["id"] for i in get("/api/me/following", actor=token_b)] == [uid_a] and
                      [i["id"] for i in get("/api/me/followers", actor=token_a)] == [uid_b])
                feed = get("/api/me/feed", actor=token_b)
                check("following feed combines live rating and review without duplicate item",
                      len(feed) == 1 and feed[0]["film_id"] == fid and
                      int(feed[0]["stars"]) == 4 and feed[0]["body"].startswith("[QA]"))

                listing = post("/api/lists", actor=token_a, status=201,
                               data={"name": "QA temporary list", "description": "Integration check only"})
                lid = listing["id"]
                list_path = f"/api/lists/{lid}"
                post(list_path + "/items", actor=token_b, status=403,
                     data={"film_id": fid, "reason": "[QA] not owner"})
                post(list_path + "/items", actor=token_a, status=201,
                     data={"film_id": fid, "reason": "[QA] membership check"})
                post(list_path + "/items", actor=token_a, status=409,
                     data={"film_id": fid, "reason": "[QA] duplicate"})
                check("list creation, public viewing, owner write and duplicate rejection",
                      len(get(list_path)["items"]) == 1 and
                      get(list_path)["items"][0]["film_id"] == fid)
                if len(entries) >= 2:
                    second = entries[1]["id"]
                    post(list_path + "/items", actor=token_a, status=201,
                         data={"film_id": second, "reason": "[QA] second membership"})
                    check("two genuine films coexist in list", len(get(list_path)["items"]) == 2)
                    request("DELETE", list_path + f"/items/{second}", actor=token_a)
                else:
                    skipped.append("multi-film membership and inter-film ranking need at least two genuine films")
                request("DELETE", list_path + f"/items/{fid}", actor=token_b, status=403)
                request("DELETE", list_path + f"/items/{fid}", actor=token_a)
                check("only list owner can remove film", not get(list_path)["items"])
                request("DELETE", list_path, actor=token_b, status=403)
                request("DELETE", list_path, actor=token_a)
                check("list deletion leaves genuine film intact", state(fid)["id"] == fid)

                request("DELETE", film_path + "/rating", actor=token_a)
                check("rating withdrawal preserves author review and recalculates aggregate",
                      score_condition(state(fid), 1, 5, [0, 0, 0, 0, 1]) and
                      state(fid)["reviews"][0]["id"] == rid_a)
                feed = get("/api/me/feed", actor=token_b)
                check("feed keeps remaining review when rating withdrawn",
                      len(feed) == 1 and feed[0]["stars"] is None)
                # Duplicate review must roll back a preceding inserted rating in combined evaluation.
                post(film_path + "/evaluation", status=409, actor=token_a,
                     data={"stars": 2, "body": "[QA] duplicate review rollback"})
                check("combined rating+duplicate-review rolls back without extra rating",
                      score_condition(state(fid), 1, 5, [0, 0, 0, 0, 1]))

                request("DELETE", film_path + "/rating", actor=token_b)
                check("all votes withdrawn; film leaves ranking and histogram resets",
                      score_condition(state(fid), 0, None, [0]*5) and
                      fid not in [x["id"] for x in get("/api/rankings")])
                request("DELETE", film_path + "/review", actor=token_a)
                request("DELETE", f"/api/reviews/{rid_a}/like", actor=token_b, status=404)
                check("review deletion cascades likes and removes feed item",
                      state(fid)["reviews"] == [] and get("/api/me/feed", actor=token_b) == [])
                request("DELETE", f"/api/users/{uid_a}/follow", actor=token_b)
                check("unfollow clears both directions",
                      get("/api/me/following", actor=token_b) == [] and
                      get("/api/me/followers", actor=token_a) == [])

                # Verify real concurrent API requests, not fabricated benchmark data.
                def attempt():
                    with TestClient(app) as worker:
                        return worker.post(film_path + "/rating", json={"stars": 3},
                                           headers={"Authorization": f"Bearer {token_a}"}).status_code
                with ThreadPoolExecutor(max_workers=2) as pool:
                    result = sorted(pool.map(lambda _: attempt(), range(2)))
                print("CONCURRENT", result, flush=True)
                check("concurrent duplicate API rating yields one 201 and one 409",
                      result == [201, 409] and score_condition(state(fid), 1, 3, [0, 0, 1, 0, 0]))
                request("DELETE", film_path + "/rating", actor=token_a)
                final = state(fid)
                check("genuine source score, synopsis and original short reviews unchanged",
                      (final["source_score"], final["synopsis"], final["samples"]) == source_before)
                check("all test votes and reviews have been withdrawn",
                      final["reviews"] == [] and score_condition(final, 0, None, [0]*5))
                request("POST", "/api/logout", actor=token_a)
                request("GET", "/api/me", actor=token_a, status=401)
                check("logout invalidates session", True)
                request("POST", "/api/logout", actor=token_b)
                request("GET", "/api/me", actor=token_b, status=401)
                check("second session also invalidated", True)
        finally:
            for k in list(os.environ):
                if k not in previous:
                    del os.environ[k]
            os.environ.update(previous)
    result = {"genuine_films": len(batch.films),
              "genuine_source_reviews": sum(len(f.excerpts) for f in batch.films),
              "passed": len(passed), "skipped": skipped,
              "scope": "local isolated actual API/database test traffic only; no test data exported"}
    print(json.dumps(result, ensure_ascii=False))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("private_directory", type=Path)
    parser.add_argument("--reviewed-permission", action="store_true")
    args = parser.parse_args()
    if not args.reviewed_permission:
        parser.error("review permission before import")
    verify(args.private_directory)
