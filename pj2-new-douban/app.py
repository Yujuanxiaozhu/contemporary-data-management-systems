"""Local film community. All persistent application state is in PostgreSQL."""
import hashlib
import hmac
import secrets
from pathlib import Path
from typing import Annotated, Literal

import psycopg
from psycopg.rows import dict_row
from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

app = FastAPI(title="新豆瓣 · 电影候选", docs_url=None, redoc_url=None)
auth = HTTPBearer(auto_error=False)


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(Path(__file__).with_name("index.html"))


@app.exception_handler(RequestValidationError)
async def invalid(_, error):
    return JSONResponse({"detail": "字段缺失、格式错误或包含额外字段"}, status_code=422)


@app.exception_handler(psycopg.IntegrityError)
async def integrity(_, error):
    status, message = {
        "23505": (409, "记录已存在"),
        "23503": (404, "关联对象不存在"),
    }.get(error.sqlstate, (422, "数据违反约束"))
    return JSONResponse({"detail": message}, status_code=status)


def connect():
    with psycopg.connect("", row_factory=dict_row) as db:
        yield db


DB = Annotated[psycopg.Connection, Depends(connect, scope="function")]


def one(db, sql, *args):
    row = db.execute(sql, args).fetchone()
    if row is None:
        raise HTTPException(404, "记录不存在或不属于当前用户")
    return row


def rows(db, sql, *args):
    return db.execute(sql, args).fetchall()


def actor(db: DB, token: Annotated[HTTPAuthorizationCredentials | None, Depends(auth)]):
    if token:
        digest = hashlib.sha256(token.credentials.encode()).digest()
        session = db.execute("""SELECT user_id, token_hash FROM auth_session
            WHERE token_hash=%s AND expires_at>now()""", (digest,)).fetchone()
        if session:
            return session
    raise HTTPException(401, "请重新登录")


User = Annotated[dict, Depends(actor)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("*", mode="before")
    @classmethod
    def clean(cls, value, info):
        if isinstance(value, str):
            if "\x00" in value:
                raise ValueError("非法字符")
            if info.field_name != "password":
                return value.strip()
        return value


class Login(Input):
    username: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{2,31}$")
    password: str = Field(min_length=8, max_length=128)


class Register(Login):
    nickname: str = Field(min_length=1, max_length=64)


class Vote(Input):
    stars: StrictInt = Field(ge=1, le=5)


class Comment(Input):
    body: str = Field(min_length=1, max_length=2000)


class Evaluation(Vote, Comment):
    pass


class Mark(Input):
    state: Literal["wish", "watching", "watched"]


class ListInfo(Input):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=500)


class Item(Input):
    film_id: StrictInt = Field(gt=0, le=2**63-1)
    reason: str = Field(default="", max_length=500)


def password_hash(password, salt):
    value = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)
    return "scrypt$" + salt.hex() + "$" + value.hex()


@app.post("/api/register", status_code=201)
def register(data: Register, db: DB):
    return one(db, """INSERT INTO app_user(username,nickname,password_hash)
        VALUES(%s,%s,%s) RETURNING id,username,nickname,created_at""",
        data.username.lower(), data.nickname, password_hash(data.password, secrets.token_bytes(16)))


@app.post("/api/login")
def login(data: Login, db: DB):
    u = db.execute("SELECT id,password_hash FROM app_user WHERE username=%s",
                   (data.username.lower(),)).fetchone()
    if not u or not hmac.compare_digest(u["password_hash"], password_hash(
            data.password, bytes.fromhex(u["password_hash"].split("$")[1]))):
        raise HTTPException(401, "用户名或密码错误")
    token = secrets.token_urlsafe(32)
    db.execute("""INSERT INTO auth_session(token_hash,user_id,expires_at)
        VALUES(%s,%s,now()+interval '8 hours')""", (hashlib.sha256(token.encode()).digest(), u["id"]))
    return {"id": u["id"], "token": token}


@app.post("/api/logout")
def logout(db: DB, user: User):
    db.execute("DELETE FROM auth_session WHERE token_hash=%s", (user["token_hash"],))
    return {"ok": True}


@app.get("/api/me")
def profile(db: DB, user: User):
    uid = user["user_id"]
    data = one(db, "SELECT id,username,nickname,created_at FROM app_user WHERE id=%s", uid)
    for key, table in [("ratings", "rating"), ("reviews", "review"), ("marks", "watch_mark")]:
        data[key] = rows(db, f"""SELECT r.*,f.title FROM {table} r JOIN film f ON f.id=r.film_id
            WHERE user_id=%s ORDER BY updated_at DESC,film_id""", uid)
    data["lists"] = lists(uid, db)
    return data


@app.get("/api/films")
def films(db: DB, q: str = "", tag: Annotated[list[str] | None, Query()] = None):
    if "\x00" in q or any("\x00" in v for v in tag or []):
        raise HTTPException(422, "非法字符")
    pattern = "%" + q.strip().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
    return rows(db, """SELECT * FROM film_card f WHERE title ILIKE %s ESCAPE '!'
        AND (%s OR EXISTS (SELECT 1 FROM film_tag ft JOIN tag t ON ft.tag_id=t.id
            WHERE ft.film_id=f.id AND t.name=ANY(%s::text[]))) ORDER BY f.id""",
        pattern, not tag, tag or [])


@app.get("/api/rankings")
def rankings(db: DB):
    return rows(db, "SELECT * FROM film_card WHERE voters>0 ORDER BY raw_mean DESC,voters DESC,id")


@app.get("/api/films/{fid}")
def detail(fid: int, db: DB):
    db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    film = one(db, "SELECT * FROM film_card WHERE id=%s", fid)
    film["samples"] = rows(db, "SELECT * FROM source_comment WHERE film_id=%s ORDER BY ordinal", fid)
    film["reviews"] = rows(db, """SELECT r.*,u.nickname,
        (SELECT count(*) FROM review_like WHERE review_id=r.id) AS likes
        FROM review r JOIN app_user u ON r.user_id=u.id WHERE r.film_id=%s
        ORDER BY r.created_at DESC,r.id DESC""", fid)
    return film


@app.post("/api/films/{fid}/rating", status_code=201)
def vote(fid: int, data: Vote, db: DB, user: User):
    return one(db, "INSERT INTO rating(user_id,film_id,stars) VALUES(%s,%s,%s) RETURNING *",
               user["user_id"], fid, data.stars)


@app.patch("/api/films/{fid}/rating")
def edit_vote(fid: int, data: Vote, db: DB, user: User):
    return one(db, "UPDATE rating SET stars=%s,updated_at=now() WHERE user_id=%s AND film_id=%s RETURNING *",
               data.stars, user["user_id"], fid)


@app.delete("/api/films/{fid}/rating")
def withdraw(fid: int, db: DB, user: User):
    return one(db, "DELETE FROM rating WHERE user_id=%s AND film_id=%s RETURNING film_id", user["user_id"], fid)


@app.post("/api/films/{fid}/review", status_code=201)
def review(fid: int, data: Comment, db: DB, user: User):
    return one(db, "INSERT INTO review(user_id,film_id,body) VALUES(%s,%s,%s) RETURNING *",
               user["user_id"], fid, data.body)


@app.patch("/api/films/{fid}/review")
def edit_review(fid: int, data: Comment, db: DB, user: User):
    return one(db, "UPDATE review SET body=%s,updated_at=now() WHERE user_id=%s AND film_id=%s RETURNING *",
               data.body, user["user_id"], fid)


@app.delete("/api/films/{fid}/review")
def remove_review(fid: int, db: DB, user: User):
    return one(db, "DELETE FROM review WHERE user_id=%s AND film_id=%s RETURNING id", user["user_id"], fid)


@app.post("/api/films/{fid}/evaluation", status_code=201)
def evaluate(fid: int, data: Evaluation, db: DB, user: User):
    return {"rating": vote(fid, data, db, user), "review": review(fid, data, db, user)}


@app.put("/api/films/{fid}/mark")
def mark(fid: int, data: Mark, db: DB, user: User):
    return one(db, """INSERT INTO watch_mark(user_id,film_id,state) VALUES (%s,%s,%s)
        ON CONFLICT(user_id,film_id) DO UPDATE SET state=excluded.state,updated_at=now() RETURNING *""",
        user["user_id"], fid, data.state)


@app.delete("/api/films/{fid}/mark")
def unmark(fid: int, db: DB, user: User):
    return one(db, "DELETE FROM watch_mark WHERE user_id=%s AND film_id=%s RETURNING film_id", user["user_id"], fid)


@app.post("/api/lists", status_code=201)
def create_list(data: ListInfo, db: DB, user: User):
    return one(db, "INSERT INTO film_list(owner_id,name,description) VALUES(%s,%s,%s) RETURNING *",
               user["user_id"], data.name, data.description)


@app.get("/api/users/{uid}/lists")
def lists(uid: int, db: DB):
    return rows(db, "SELECT * FROM film_list WHERE owner_id=%s ORDER BY id DESC", uid)


@app.get("/api/lists/{lid}")
def list_detail(lid: int, db: DB):
    db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    result = one(db, "SELECT * FROM film_list WHERE id=%s", lid)
    result["items"] = rows(db, """SELECT i.*,f.title FROM list_item i JOIN film f ON f.id=i.film_id
        WHERE list_id=%s ORDER BY added_at,film_id""", lid)
    return result


def require_owner(db, lid, user):
    obj = one(db, "SELECT owner_id FROM film_list WHERE id=%s FOR UPDATE", lid)
    if obj["owner_id"] != user["user_id"]:
        raise HTTPException(403, "只有创建者能修改片单")


@app.delete("/api/lists/{lid}")
def remove_list(lid: int, db: DB, user: User):
    require_owner(db, lid, user)
    return one(db, "DELETE FROM film_list WHERE id=%s RETURNING id", lid)


@app.post("/api/lists/{lid}/items", status_code=201)
def add_item(lid: int, data: Item, db: DB, user: User):
    require_owner(db, lid, user)
    return one(db, "INSERT INTO list_item(list_id,film_id,reason) VALUES(%s,%s,%s) RETURNING *",
               lid, data.film_id, data.reason)


@app.delete("/api/lists/{lid}/items/{fid}")
def remove_item(lid: int, fid: int, db: DB, user: User):
    require_owner(db, lid, user)
    return one(db, "DELETE FROM list_item WHERE list_id=%s AND film_id=%s RETURNING film_id", lid, fid)


@app.post("/api/reviews/{rid}/like", status_code=201)
def like(rid: int, db: DB, user: User):
    if one(db, "SELECT user_id FROM review WHERE id=%s", rid)["user_id"] == user["user_id"]:
        raise HTTPException(403, "不能赞自己的短评")
    return one(db, "INSERT INTO review_like VALUES(%s,%s) RETURNING *", user["user_id"], rid)


@app.delete("/api/reviews/{rid}/like")
def unlike(rid: int, db: DB, user: User):
    return one(db, "DELETE FROM review_like WHERE user_id=%s AND review_id=%s RETURNING review_id",
               user["user_id"], rid)


@app.post("/api/users/{uid}/follow", status_code=201)
def follow(uid: int, db: DB, user: User):
    return one(db, "INSERT INTO follow(follower_id,followee_id) VALUES(%s,%s) RETURNING *", user["user_id"], uid)


@app.delete("/api/users/{uid}/follow")
def unfollow(uid: int, db: DB, user: User):
    return one(db, "DELETE FROM follow WHERE follower_id=%s AND followee_id=%s RETURNING followee_id",
               user["user_id"], uid)


@app.get("/api/me/following")
def following(db: DB, user: User):
    return rows(db, """SELECT id,nickname FROM follow JOIN app_user ON followee_id=id
        WHERE follower_id=%s ORDER BY id""", user["user_id"])


@app.get("/api/me/followers")
def followers(db: DB, user: User):
    return rows(db, """SELECT id,nickname FROM follow JOIN app_user ON follower_id=id
        WHERE followee_id=%s ORDER BY id""", user["user_id"])


@app.get("/api/me/feed")
def feed(db: DB, user: User):
    return rows(db, """SELECT c.*,u.nickname,f.title FROM follow fo
        JOIN feed_card c ON fo.followee_id=c.user_id JOIN app_user u ON u.id=c.user_id
        JOIN film f ON f.id=c.film_id WHERE follower_id=%s
        ORDER BY published DESC,user_id,film_id LIMIT 50""", user["user_id"])
