"""Review the exact changes before a student switches classrooms."""
from hashlib import sha256
import json

from flask import current_app, g, request
from itsdangerous import BadData, URLSafeTimedSerializer

from db import get_db


def transfer_impact(student, target):
    """Read the roster, recorded scores and currently available offerings."""
    db = get_db()
    rooms = []
    for class_id, delta in ((student["class_id"], -1), (target, 1)):
        room = dict(db.execute(
            "SELECT id, class_no, name, active FROM classrooms WHERE id=?", (class_id,)
        ).fetchone())
        members = [row[0] for row in db.execute(
            "SELECT id FROM students WHERE class_id=? AND active=1 ORDER BY id", (class_id,)
        )]
        room.update(before=len(members), after=len(members) + delta, members=members)
        rooms.append(room)
    grades = [dict(row) for row in db.execute(
        "SELECT sc.offering_id, sc.exam_type, sc.score, o.term, c.name, cl.class_no "
        "FROM scores sc JOIN offerings o ON sc.offering_id=o.id "
        "JOIN courses c ON c.id=o.course_id JOIN classrooms cl ON sc.class_id=cl.id "
        "WHERE sc.student_id=? ORDER BY o.term DESC, sc.id", (student["id"],)
    )]
    recorded = {r["offering_id"] for r in grades if r["exam_type"] == "常规"}
    courses = [dict(row) for row in db.execute(
        "SELECT o.id, o.term, c.name, c.course_no FROM offering_classrooms oc "
        "JOIN offerings o ON o.id=oc.offering_id JOIN courses c ON c.id=o.course_id "
        "JOIN teacher_profiles t ON t.id=o.teacher_id "
        "WHERE oc.class_id=? AND o.active=1 AND c.active=1 AND t.active=1 "
        "ORDER BY o.term DESC, o.id", (target,)
    )]
    for course in courses:
        course["pending"] = course["id"] not in recorded
    return {"rooms": rooms, "grades": grades, "courses": courses,
            "pending": sum(c["pending"] for c in courses)}


def review_transfer(student, values):
    """Bind confirmation to the operator, form, revision and reviewed data."""
    impact = transfer_impact(student, int(values["class_id"]))
    snapshot = [g.user["id"], student["id"], student["revision"], values, impact]
    digest = sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
    signer = URLSafeTimedSerializer(current_app.secret_key, salt="transfer-review-v1")
    token = request.form.get("review_token")
    if token is None:
        return impact, signer.dumps(digest), False
    try:
        valid = signer.loads(token, max_age=600) == digest
    except BadData:
        valid = False
    return impact, None, valid
