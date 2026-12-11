"""Workspace authentication and append-only audit events."""

import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import HTTPException, Request
from pydantic import StringConstraints

from ..contracts import Contract

Role = Literal["viewer", "operator", "reviewer", "admin"]
Username = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_.-]{3,50}$")]
Password = Annotated[str, StringConstraints(min_length=12, max_length=160)]
COOKIE = "gongtu_session"
SESSION_SECONDS = 8 * 60 * 60
WRITE = ("operator", "reviewer", "admin")
REVIEW = ("reviewer", "admin")


class SignIn(Contract):
    username: Username
    password: Password


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def audit(db, actor, action, resource, detail=None):
    db.execute(
        "INSERT INTO enterprise_audit(actor,action,resource,detail,created_at) VALUES(?,?,?,?,?)",
        (actor, action, resource, json.dumps(detail or {}, ensure_ascii=False), utcnow()),
    )


def password_hash(password, salt):
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)


def token_digest(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class Access:
    def __init__(self, store):
        self.store = store
        self.dummy_salt = secrets.token_bytes(16)

    def create_user(self, username, display_name, role, password):
        salt = secrets.token_bytes(16)
        hashed = password_hash(password, salt)
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO staff VALUES(?,?,?,?,?,?)", (username, display_name, role, salt, hashed, utcnow()))
            audit(db, "local-cli", "staff.created", username, {"role": role})

    def login(self, credentials):
        with self.store.connect() as db:
            user = db.execute("SELECT * FROM staff WHERE username=?", (credentials.username,)).fetchone()
        expected = user["password_hash"] if user else b"\x00" * 32
        found = password_hash(credentials.password, user["salt"] if user else self.dummy_salt)
        if not hmac.compare_digest(expected, found) or not user:
            raise HTTPException(401, "用户名或口令不正确")
        token = secrets.token_urlsafe(32)
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM staff_sessions WHERE expires_at<=?", (time.time(),))
            db.execute("INSERT INTO staff_sessions VALUES(?,?,?)",
                       (token_digest(token), user["username"], time.time() + SESSION_SECONDS))
            audit(db, user["username"], "session.started", user["username"])
        return token

    def current(self, request: Request):
        token = request.cookies.get(COOKIE)
        if not token or len(token) > 100:
            return None
        with self.store.connect() as db:
            user = db.execute(
                "SELECT u.username,u.display_name,u.role FROM staff u JOIN staff_sessions s "
                "ON s.username=u.username WHERE s.token_hash=? AND s.expires_at>?",
                (token_digest(token), time.time()),
            ).fetchone()
            return dict(user) if user else None

    def require(self, request: Request, roles=None):
        actor = self.current(request)
        if not actor:
            raise HTTPException(401, "请先登录工作台")
        if roles and actor["role"] not in roles:
            raise HTTPException(403, "当前角色无此权限")
        return actor

    def logout(self, request):
        actor = self.current(request)
        if actor:
            with self.store.connect() as db:
                db.execute("DELETE FROM staff_sessions WHERE token_hash=?", (token_digest(request.cookies[COOKIE]),))
                audit(db, actor["username"], "session.ended", actor["username"])
