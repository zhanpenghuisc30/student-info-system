from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for
from itsdangerous import BadData, URLSafeTimedSerializer

from auth import require_role
from db import get_db, record_event
from fields import decimal_in_range, int_value, page_window
from grades import EXAMS, owned_offering

batches = Blueprint("batches", __name__, url_prefix="/grades/roster")
PAGE_SIZE = 20
ROSTER_JOIN = (
    " FROM students s LEFT JOIN scores sc "
    "ON sc.student_id=s.id AND sc.offering_id=? AND sc.exam_type=? "
    "WHERE s.active=1 AND s.class_id=?"
)


def active_classrooms(offering_id):
    return get_db().execute(
        "SELECT c.id, c.name FROM classrooms c JOIN offering_classrooms oc ON c.id=oc.class_id "
        "WHERE oc.offering_id=? AND c.active=1 ORDER BY c.class_no", (offering_id,)
    ).fetchall()


def signing():
    return URLSafeTimedSerializer(current_app.secret_key, salt="grade-batch-preview")


def input_grades():
    entries = {}
    failures = []
    for field in request.form:
        if not field.startswith("score_"):
            continue
        score = request.form[field].strip()
        if not score:
            continue
        student_id = int_value(field.removeprefix("score_"))
        if not student_id or len(request.form.getlist(field)) != 1 or student_id in entries:
            failures.append("名单数据已变化，请刷新本页后重试。")
            break
        entries[student_id] = score
    return entries, failures


def validate_entries(offering_id, exam, class_id, entries):
    if not entries:
        return [], ["请至少填写一项成绩。"]
    if len(entries) > PAGE_SIZE:
        return [], [f"每批最多可登记 {PAGE_SIZE} 条成绩。"]
    marks = ",".join("?" for _ in entries)
    rows = get_db().execute(
        "SELECT s.id, s.student_no, s.name, sc.id AS existing" + ROSTER_JOIN +
        f" AND s.id IN ({marks}) ORDER BY s.student_no, s.id",
        (offering_id, exam, class_id, *entries),
    ).fetchall()
    errors = []
    if len(rows) != len(entries):
        errors.append("有学生已不在该班的启用名单中，请刷新后重试。")
    values = []
    for row in rows:
        score = decimal_in_range(entries[row["id"]], 0, 100)
        student = f'{row["student_no"]} {row["name"]}'
        if row["existing"] is not None:
            errors.append(f"{student}已有该考试类型的成绩，请打开原记录修改。")
        elif score is None:
            errors.append(f"{student}的成绩须在 0 至 100 之间，最多两位小数。")
        else:
            values.append((row, score))
    return values, errors


def finish_batch(offering_id, exam, class_id, entries):
    db = get_db()
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not owned_offering(offering_id)["writable"]:
            abort(403)
        if class_id not in {item["id"] for item in active_classrooms(offering_id)}:
            abort(403)
        values, errors = validate_entries(offering_id, exam, class_id, entries)
        if errors:
            return None, errors
        batch_id = db.execute(
            "INSERT INTO grade_batches (offering_id, class_id, exam_type, actor_id) VALUES (?, ?, ?, ?)",
            (offering_id, class_id, exam, g.user["id"]),
        ).lastrowid
        for student, score in values:
            score_id = db.execute(
                "INSERT INTO scores (student_id, offering_id, class_id, exam_type, score) VALUES (?, ?, ?, ?, ?)",
                (student["id"], offering_id, class_id, exam, score),
            ).lastrowid
            db.execute("INSERT INTO grade_batch_items VALUES (?, ?, ?)", (batch_id, score_id, score))
        record_event(db, "批量录入成绩", f"批次 {batch_id}，{len(values)} 条")
    return batch_id, []


@batches.route("/<int:offering_id>/batch", methods=["GET", "POST"])
@require_role("teacher")
def index(offering_id):
    offering = owned_offering(offering_id)
    if not offering["writable"]:
        abort(403)
    classes = active_classrooms(offering_id)
    if not classes:
        if request.method == "POST":
            abort(403)
        return render_template("grade_batch.html", offering=offering, classes=classes, errors=[])
    raw_class = request.args.get("class_id")
    class_id = classes[0]["id"] if raw_class is None else int_value(raw_class)
    classroom = next((item for item in classes if item["id"] == class_id), None)
    if classroom is None:
        abort(403)
    exam = request.args.get("exam_type", EXAMS[0])
    if exam not in EXAMS:
        abort(400)

    db = get_db()
    q = request.args.get("q", "").strip()[:40]
    progress = request.args.get("status", "all")
    filters = (
        " AND (instr(lower(s.student_no), lower(?))>0 OR instr(lower(s.name), lower(?))>0)"
    )
    if progress == "pending":
        filters += " AND sc.id IS NULL"
    elif progress == "entered":
        filters += " AND sc.id IS NOT NULL"
    else:
        progress = "all"
    params = (offering_id, exam, class_id, q, q)
    total, entered = db.execute("SELECT count(*), count(sc.id)" + ROSTER_JOIN + filters, params).fetchone()
    page, pages, offset = page_window(total, request.args.get("page", 1, type=int), PAGE_SIZE)
    options = dict(offering_id=offering_id, class_id=class_id, exam_type=exam, page=page, q=q, status=progress)
    entries, errors = {}, []

    if request.method == "POST":
        intent = request.form.get("intent")
        context = [g.user["id"], offering_id, class_id, exam]
        if intent in {"commit", "revise"}:
            try:
                signed = signing().loads(request.form.get("preview_token", ""), max_age=900)
                if signed["context"] != context:
                    abort(400)
                entries = {int(key): value for key, value in signed["entries"].items()}
            except BadData:
                flash("预览已过期，请重新填写并预览成绩。", "error")
                return redirect(url_for("batches.index", **options))
            if intent == "commit":
                batch_id, errors = finish_batch(offering_id, exam, class_id, entries)
                if batch_id:
                    flash(f"本批已登记 {len(entries)} 条成绩。", "success")
                    return redirect(url_for("batches.detail", offering_id=offering_id, batch_id=batch_id))
        elif intent == "preview":
            entries, errors = input_grades()
            if not errors:
                values, errors = validate_entries(offering_id, exam, class_id, entries)
                if not errors:
                    token = signing().dumps({"context": context, "entries": entries})
                    return render_template(
                        "grade_batch_review.html", offering=offering, classroom=classroom, exam=exam, values=values,
                        token=token, options=options,
                    )
        else:
            abort(400)

    rows = db.execute(
        "SELECT s.id, s.student_no, s.name, sc.id AS score_id, sc.score" +
        ROSTER_JOIN + filters + " ORDER BY s.student_no, s.id LIMIT ? OFFSET ?",
        (*params, PAGE_SIZE, offset),
    ).fetchall()
    return render_template(
        "grade_batch.html", offering=offering, classes=classes, exams=EXAMS, exam=exam, options=options,
        rows=rows, page=page, pages=pages, total=total, entered=entered, entries=entries, errors=errors,
    ), 400 if errors else 200


@batches.get("/<int:offering_id>/batches")
@require_role("teacher")
def history(offering_id):
    offering = owned_offering(offering_id)
    db = get_db()
    total = db.execute("SELECT count(*) FROM grade_batches WHERE offering_id=?", (offering_id,)).fetchone()[0]
    page, pages, offset = page_window(total, request.args.get("page", 1, type=int), PAGE_SIZE)
    rows = db.execute(
        "SELECT b.id, b.exam_type, b.created_at, cl.name AS class_name, count(i.score_id) AS size "
        "FROM grade_batches b JOIN classrooms cl ON cl.id=b.class_id "
        "JOIN grade_batch_items i ON i.batch_id=b.id WHERE b.offering_id=? "
        "GROUP BY b.id ORDER BY b.id DESC LIMIT ? OFFSET ?", (offering_id, PAGE_SIZE, offset)
    ).fetchall()
    return render_template("grade_batch_history.html", offering=offering, rows=rows, page=page, pages=pages)


@batches.get("/<int:offering_id>/batches/<int:batch_id>")
@require_role("teacher")
def detail(offering_id, batch_id):
    offering = owned_offering(offering_id)
    db = get_db()
    batch = db.execute(
        "SELECT b.*, cl.name AS class_name FROM grade_batches b JOIN classrooms cl ON cl.id=b.class_id "
        "WHERE b.id=? AND b.offering_id=?", (batch_id, offering_id)
    ).fetchone()
    if batch is None:
        abort(404)
    rows = db.execute(
        "SELECT s.student_no, s.name, i.recorded_score, sc.score "
        "FROM grade_batch_items i JOIN scores sc ON i.score_id=sc.id JOIN students s ON sc.student_id=s.id "
        "WHERE i.batch_id=? ORDER BY s.student_no", (batch_id,)
    ).fetchall()
    return render_template("grade_batch_detail.html", offering=offering, batch=batch, rows=rows)
