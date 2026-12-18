import sqlite3

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from auth import require_role
from catalog import OFFERING_SELECT
from db import get_db, record_event
from fields import decimal_in_range, int_value

grades = Blueprint("grades", __name__, url_prefix="/grades")
EXAMS = ("常规", "补考", "重修")
SCORE_JOIN = (
    " FROM scores sc JOIN students s ON s.id=sc.student_id JOIN classrooms cl ON cl.id=sc.class_id "
    "JOIN offerings o ON o.id=sc.offering_id JOIN courses c ON c.id=o.course_id "
    "JOIN teacher_profiles t ON t.id=o.teacher_id"
)


def visible_offerings():
    db = get_db()
    if g.user["role"] == "teacher":
        return db.execute(
            OFFERING_SELECT + " WHERE t.user_id=? AND t.active=1 ORDER BY o.term DESC, c.course_no",
            (g.user["id"],),
        ).fetchall()
    return db.execute(OFFERING_SELECT + " ORDER BY o.term DESC, c.course_no").fetchall()


def scope():
    if g.user["role"] == "teacher":
        return ["t.user_id=? AND t.active=1"], [g.user["id"]]
    if g.user["role"] == "student":
        return ["s.id=?"], [g.user["student_id"]]
    return [], []


@grades.get("/")
@require_role("admin", "teacher", "student")
def index():
    db = get_db()
    role = g.user["role"]
    q = request.args.get("q", "").strip()[:40] if role != "student" else ""
    offering_id = int_value(request.args.get("offering_id"))
    class_id = int_value(request.args.get("class_id")) if role != "student" else None
    exam_type = request.args.get("exam_type", "")
    term = request.args.get("term", "").strip()[:6]
    base, base_args = scope()
    if role == "student":
        options = db.execute(
            OFFERING_SELECT + " WHERE EXISTS (SELECT 1 FROM scores sc WHERE sc.offering_id=o.id AND sc.student_id=?) "
            "ORDER BY o.term DESC, c.course_no", (g.user["student_id"],)
        ).fetchall()
    else:
        options = visible_offerings()
    if role == "teacher":
        classes = db.execute(
            "SELECT DISTINCT cl.id, cl.name FROM classrooms cl WHERE EXISTS "
            "(SELECT 1 FROM offerings o JOIN teacher_profiles t ON t.id=o.teacher_id "
            "WHERE t.user_id=? AND t.active=1 AND (EXISTS (SELECT 1 FROM offering_classrooms oc "
            "WHERE oc.offering_id=o.id AND oc.class_id=cl.id) OR EXISTS (SELECT 1 FROM scores sc "
            "WHERE sc.offering_id=o.id AND sc.class_id=cl.id))) ORDER BY cl.name",
            (g.user["id"],),
        ).fetchall()
    else:
        classes = db.execute("SELECT id, name FROM classrooms ORDER BY class_no").fetchall() if role == "admin" else []
    clauses, args = list(base), list(base_args)
    for column, value in (("o.id", offering_id), ("sc.class_id", class_id), ("o.term", term),
                          ("sc.exam_type", exam_type if exam_type in EXAMS else None)):
        if value is not None and value != "":
            clauses.append(column + "=?")
            args.append(value)
    if q:
        clauses.append("(instr(lower(s.name), lower(?)) > 0 OR instr(lower(s.student_no), lower(?)) > 0)")
        args.extend((q, q))
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    total = db.execute("SELECT count(*)" + SCORE_JOIN + where, args).fetchone()[0]
    pages = max(1, (total + 14) // 15)
    page = max(1, min(pages, request.args.get("page", 1, type=int)))
    rows = db.execute(
        "SELECT sc.*, s.student_no, s.name AS student_name, s.active AS student_active, "
        "cl.name AS class_name, c.name AS course_name, o.term, t.name AS teacher_name, "
        "(o.active=1 AND c.active=1 AND t.active=1) AS writable" + SCORE_JOIN + where +
        " ORDER BY o.term DESC, c.course_no, s.student_no, sc.exam_type LIMIT 15 OFFSET ?",
        (*args, (page - 1) * 15),
    ).fetchall()
    return render_template(
        "grades.html", rows=rows, options=options, classes=classes, q=q, term=term,
        offering_id=offering_id, class_id=class_id, exams=EXAMS, exam_type=exam_type,
        page=page, pages=pages, total=total,
    )


@grades.get("/my-courses")
@require_role("student")
def my_courses():
    db = get_db()
    student_id = g.user["student_id"]
    rows = db.execute(
        "WITH current_courses AS (SELECT oc.offering_id FROM students s "
        "JOIN classrooms cl ON cl.id=s.class_id JOIN offering_classrooms oc ON oc.class_id=cl.id "
        "JOIN offerings o ON o.id=oc.offering_id JOIN courses c ON c.id=o.course_id "
        "JOIN teacher_profiles t ON t.id=o.teacher_id "
        "WHERE s.id=? AND cl.active=1 AND o.active=1 AND c.active=1 AND t.active=1), "
        "student_grades AS (SELECT offering_id, count(*) AS grade_count FROM scores "
        "WHERE student_id=? GROUP BY offering_id), "
        "visible AS (SELECT offering_id FROM current_courses UNION SELECT offering_id FROM student_grades) "
        "SELECT c.name, c.course_no, t.name AS teacher_name, o.id, o.term, "
        "cc.offering_id IS NOT NULL AS current, COALESCE(sg.grade_count,0) AS grade_count "
        "FROM visible v JOIN offerings o ON o.id=v.offering_id "
        "JOIN courses c ON c.id=o.course_id JOIN teacher_profiles t ON t.id=o.teacher_id "
        "LEFT JOIN current_courses cc ON cc.offering_id=o.id LEFT JOIN student_grades sg ON sg.offering_id=o.id "
        "ORDER BY o.term DESC, current DESC, c.course_no",
        (student_id, student_id),
    ).fetchall()
    return render_template("my_courses.html", rows=rows)


def owned_offering(offering_id):
    row = get_db().execute(
        OFFERING_SELECT + " WHERE o.id=? AND t.user_id=? AND t.active=1", (offering_id, g.user["id"])
    ).fetchone()
    if row is None:
        abort(403)
    return row


def eligible_students(offering_id, student_id=None):
    condition = " AND s.id=?" if student_id is not None else ""
    args = (offering_id, student_id) if student_id is not None else (offering_id,)
    return get_db().execute(
        "SELECT s.id, s.name, s.student_no, s.class_id, cl.name AS class_name "
        "FROM students s JOIN classrooms cl ON cl.id=s.class_id "
        "JOIN offering_classrooms oc ON oc.class_id=s.class_id "
        "WHERE oc.offering_id=? AND s.active=1 AND cl.active=1" + condition + " ORDER BY cl.class_no, s.student_no",
        args,
    ).fetchall()


@grades.route("/roster/<int:offering_id>", methods=["GET", "POST"])
@require_role("teacher")
def roster(offering_id):
    db = get_db()
    offering = owned_offering(offering_id)
    students = eligible_students(offering_id)
    records = db.execute(
        "SELECT sc.id, sc.score, sc.exam_type, sc.student_id FROM scores sc WHERE sc.offering_id=? "
        "ORDER BY CASE exam_type WHEN '常规' THEN 1 WHEN '补考' THEN 2 ELSE 3 END",
        (offering_id,),
    ).fetchall()
    results = {}
    for record in records:
        results.setdefault(record["student_id"], []).append(record)
    values = {"student_id": "", "exam_type": "常规", "score": ""}
    errors = []
    if request.method == "POST":
        values = {key: request.form.get(key, "").strip() for key in values}
        score = decimal_in_range(values["score"], 0, 100)
        student_id = int_value(values["student_id"])
        if score is None:
            errors.append("成绩须在 0 至 100 之间，最多两位小数。")
        if values["exam_type"] not in EXAMS:
            errors.append("请选择有效的考试类型。")
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                offering = owned_offering(offering_id)
                if not offering["writable"]:
                    abort(403)
                eligible = eligible_students(offering_id, student_id) if student_id is not None else []
                student = eligible[0] if eligible else None
                if student is None:
                    errors.append("请选择本开课班级中的启用学生。")
                if not errors:
                    score_id = db.execute(
                        "INSERT INTO scores (student_id, offering_id, class_id, exam_type, score) VALUES (?, ?, ?, ?, ?)",
                        (student_id, offering_id, student["class_id"], values["exam_type"], score),
                    ).lastrowid
                    record_event(db, "录入成绩", score_id)
        except sqlite3.IntegrityError as error:
            if error.sqlite_errorname != "SQLITE_CONSTRAINT_UNIQUE":
                raise
            errors.append("该学生的同课程、同学期、同考试类型已有成绩，请编辑原记录。")
        if not errors:
            flash("成绩已录入。", "success")
            return redirect(url_for("grades.roster", offering_id=offering_id))
    return render_template(
        "grade_roster.html", offering=offering, rows=students, results=results,
        exams=EXAMS, values=values, errors=errors,
    ), 400 if errors else 200


def owned_score(score_id):
    row = get_db().execute(
        "SELECT sc.*, s.name AS student_name, s.student_no, s.active AS student_active, c.name AS course_name, o.term, "
        "(o.active=1 AND c.active=1 AND t.active=1) AS writable" + SCORE_JOIN +
        " WHERE sc.id=? AND t.user_id=? AND t.active=1", (score_id, g.user["id"])
    ).fetchone()
    if row is None:
        abort(403)
    return row


@grades.route("/<int:score_id>/edit", methods=["GET", "POST"])
@require_role("teacher")
def edit(score_id):
    db = get_db()
    current = owned_score(score_id)
    if not current["writable"] or not current["student_active"]:
        abort(403)
    value = current["score"]
    errors = []
    if request.method == "POST":
        value = request.form.get("score", "").strip()
        score = decimal_in_range(value, 0, 100)
        if score is None:
            errors.append("成绩须在 0 至 100 之间，最多两位小数。")
        else:
            with db:
                db.execute("BEGIN IMMEDIATE")
                current = owned_score(score_id)
                if not current["writable"] or not current["student_active"]:
                    abort(403)
                db.execute("UPDATE scores SET score=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", (score, score_id))
                record_event(db, "修改成绩", score_id)
            flash("成绩已更新。", "success")
            return redirect(url_for("grades.index", offering_id=current["offering_id"]))
    return render_template("grade_edit.html", current=current, value=value, errors=errors), 400 if errors else 200

