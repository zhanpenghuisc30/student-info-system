from functools import wraps
import secrets
from hashlib import sha256

from flask import (
    Blueprint, abort, flash, g, redirect, render_template, request, session, url_for,
)
from werkzeug.security import check_password_hash

from db import get_db, record_event

auth = Blueprint("auth", __name__)
ROLE_LABELS = {"admin": "管理员", "teacher": "教师", "student": "学生"}
USER_SELECT = (
    "SELECT u.*, s.active AS student_active, COALESCE(r.revision, 0) AS session_revision "
    "FROM users u LEFT JOIN students s ON s.id=u.student_id "
    "LEFT JOIN user_session_revisions r ON r.user_id=u.id"
)


def auth_stamp(user):
    state = f'{user["password_hash"]}:{user["session_revision"]}'
    return sha256(state.encode()).hexdigest()


@auth.before_app_request
def load_user_and_check_form():
    g.user = None
    if session.get("user_id") is not None:
        g.user = get_db().execute(
            USER_SELECT + " WHERE u.id=? AND u.active=1",
            (session["user_id"],),
        ).fetchone()
        if (
            g.user is None or g.user["student_active"] == 0
            or session.get("auth_stamp") != auth_stamp(g.user)
        ):
            g.user = None
            session.clear()
    if request.method == "POST":
        expected = session.get("csrf_token", "")
        received = request.form.get("csrf_token", "").encode()
        if not expected or not secrets.compare_digest(expected.encode(), received):
            abort(400)


@auth.app_context_processor
def common_values():
    def csrf_token():
        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_urlsafe(32)
        return session["csrf_token"]
    return {"csrf_token": csrf_token, "role_labels": ROLE_LABELS}


def require_role(*roles):
    def decorate(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if g.user is None:
                return redirect(url_for("auth.login"))
            if g.user["role"] not in roles:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorate


@auth.get("/")
def home():
    if g.user is None:
        return redirect(url_for("auth.login"))
    return redirect(url_for("dashboard.index"))


@auth.route("/login", methods=["GET", "POST"])
def login():
    if g.user is not None:
        return redirect(url_for("auth.home"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = get_db().execute(
            USER_SELECT + " WHERE u.username=? AND u.active=1",
            (username,),
        ).fetchone()
        if user and user["student_active"] != 0 and check_password_hash(user["password_hash"], password):
            db = get_db()
            with db:
                record_event(db, "登录", user["id"], actor=user["username"])
            session.clear()
            session["user_id"] = user["id"]
            session["auth_stamp"] = auth_stamp(user)
            return redirect(url_for("auth.home"))
        flash("账号或密码错误，或账号已停用。", "error")
        return render_template("login.html", username=username), 401
    return render_template("login.html")


@auth.post("/logout")
@require_role("admin", "teacher", "student")
def logout():
    db = get_db()
    with db:
        record_event(db, "退出", g.user["id"])
    session.clear()
    return redirect(url_for("auth.login"))

