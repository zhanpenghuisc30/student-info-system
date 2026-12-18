from flask import Blueprint, render_template, request

from auth import require_role
from db import get_db

audit_pages = Blueprint("audit", __name__, url_prefix="/audit")


@audit_pages.get("/")
@require_role("admin")
def index():
    db = get_db()
    actor = request.args.get("actor", "").strip()[:64]
    action = request.args.get("action", "").strip()[:50]
    clauses = "WHERE instr(lower(actor), lower(?)) > 0 AND (? = '' OR action = ?)"
    args = (actor, action, action)
    total = db.execute("SELECT COUNT(*) FROM audit_log " + clauses, args).fetchone()[0]
    pages = max(1, (total + 24) // 25)
    page = max(1, min(pages, request.args.get("page", 1, type=int)))
    rows = db.execute(
        "SELECT * FROM audit_log " + clauses + " ORDER BY id DESC LIMIT 25 OFFSET ?",
        (*args, (page - 1) * 25),
    ).fetchall()
    actions = db.execute("SELECT DISTINCT action FROM audit_log ORDER BY action")
    return render_template(
        "audit.html", rows=rows, actions=actions, actor=actor, action=action,
        page=page, pages=pages, total=total,
    )

