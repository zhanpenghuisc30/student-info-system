import re
import sqlite3

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from auth import require_role
from db import get_db, record_event
from fields import int_value, page_window
from grade_batches import ROSTER_JOIN

classrooms = Blueprint("classrooms", __name__, url_prefix="/classrooms")
FIELDS = ("class_no", "name", "major", "grade", "advisor")
CLASS_OFFERINGS = (
    " FROM offering_classrooms oc JOIN offerings o ON o.id=oc.offering_id "
    "JOIN courses c ON c.id=o.course_id JOIN teacher_profiles t ON t.id=o.teacher_id "
    "WHERE oc.class_id=?"
)
OFFERING_PROGRESS = (
    "SELECT o.id, o.term, c.course_no, c.name AS course_name, t.name AS teacher_name, "
    "o.active AND c.active AND t.active AND ? AS available, "
    "(SELECT count(*) FROM students s WHERE s.class_id=oc.class_id AND s.active=1) AS eligible, "
    "(SELECT count(sc.id) FROM students s JOIN scores sc ON sc.student_id=s.id "
    "AND sc.offering_id=o.id AND sc.exam_type='常规' "
    "WHERE s.class_id=oc.class_id AND s.active=1) AS entered" + CLASS_OFFERINGS
)
TRANSFER_JOIN = " FROM student_transfers st JOIN students s ON s.id=st.student_id"
TRANSFER_SELECT = "SELECT st.*, s.id AS profile_id, s.student_no, s.name" + TRANSFER_JOIN


def classroom_record(class_id):
    row = get_db().execute(
        "SELECT c.*, ca.teacher_id AS advisor_id, COALESCE(t.name, c.advisor) AS advisor_name "
        "FROM classrooms c LEFT JOIN classroom_advisors ca ON ca.class_id=c.id "
        "LEFT JOIN teacher_profiles t ON t.id=ca.teacher_id WHERE c.id=?", (class_id,),
    ).fetchone()
    if row is None:
        abort(404)
    return row


@classrooms.get("/")
@require_role("admin")
def index():
    q = request.args.get("q", "").strip()[:40]
    status = request.args.get("status", "active")
    if status not in {"active", "inactive", "all"}:
        status = "active"
    db = get_db()
    focused = "focus" in request.args
    if focused:
        where = " WHERE c.id=?"
        params = (int_value(request.args.get("focus")),)
        status = "all"
    else:
        where = (
            " WHERE (?='all' OR c.active=?) "
            "AND (instr(lower(c.class_no), lower(?)) > 0 OR instr(lower(c.name), lower(?)) > 0)"
        )
        params = (status, int(status == "active"), q, q)
    total = db.execute("SELECT count(*) FROM classrooms c" + where, params).fetchone()[0]
    size = 15
    page, pages, offset = page_window(total, request.args.get("page", 1, type=int), size)
    rows = db.execute(
        "SELECT c.*, COALESCE(t.name, c.advisor) AS advisor_name, "
        "(SELECT count(*) FROM students s WHERE s.class_id=c.id AND s.active=1) AS student_count "
        "FROM classrooms c LEFT JOIN classroom_advisors ca ON ca.class_id=c.id "
        "LEFT JOIN teacher_profiles t ON t.id=ca.teacher_id" + where + " ORDER BY c.class_no LIMIT ? OFFSET ?",
        (*params, size, offset),
    ).fetchall()
    if focused and rows:
        q = rows[0]["class_no"]
    return render_template("classrooms.html", rows=rows, q=q, status=status, total=total, page=page, pages=pages,
                           focused=focused)


@classrooms.get("/<int:class_id>")
@require_role("admin")
def detail(class_id):
    room = classroom_record(class_id)
    db = get_db()
    counts = db.execute(
        "SELECT COUNT(*) AS total, COUNT(CASE WHEN active=1 THEN 1 END) AS active "
        "FROM students WHERE class_id=?", (class_id,),
    ).fetchone()
    page, pages, offset = page_window(counts["total"], request.args.get("page", 1, type=int), 15)
    roster = db.execute(
        "SELECT id, student_no, name, active FROM students WHERE class_id=? "
        "ORDER BY active DESC, student_no, id LIMIT 15 OFFSET ?", (class_id, offset),
    ).fetchall()
    offerings = db.execute(
        OFFERING_PROGRESS + " ORDER BY o.term DESC, c.course_no, o.id LIMIT 8",
        (room["active"], class_id),
    ).fetchall()
    transfers = db.execute(
        TRANSFER_SELECT + " WHERE st.from_class_id=? OR st.to_class_id=? "
        "ORDER BY st.id DESC LIMIT 8", (class_id, class_id),
    ).fetchall()
    return render_template(
        "classroom_detail.html", room=room, counts=counts, roster=roster,
        offerings=offerings, transfers=transfers, page=page, pages=pages,
    )


@classrooms.get("/<int:class_id>/transfers")
@require_role("admin")
def transfer_history(class_id):
    room = classroom_record(class_id)
    direction = request.args.get("direction", "all")
    query = request.args.get("q", "").strip()[:40]
    directions = {
        "all": ("(st.from_class_id=? OR st.to_class_id=?)", (class_id, class_id)),
        "in": ("st.to_class_id=?", (class_id,)),
        "out": ("st.from_class_id=?", (class_id,)),
    }
    if direction not in directions:
        abort(400)
    condition, params = directions[direction]
    where = " WHERE " + condition
    if query:
        where += " AND (instr(lower(s.student_no),lower(?))>0 OR instr(lower(s.name),lower(?))>0)"
        params += (query, query)
    db = get_db()
    total = db.execute("SELECT count(*)" + TRANSFER_JOIN + where, params).fetchone()[0]
    page, pages, offset = page_window(total, request.args.get("page", 1, type=int), 15)
    transfers = db.execute(
        TRANSFER_SELECT + where + " ORDER BY st.id DESC LIMIT 15 OFFSET ?", (*params, offset),
    ).fetchall()
    return render_template(
        "classroom_transfers.html", room=room, transfers=transfers, direction=direction,
        query=query, total=total, page=page, pages=pages,
    )


@classrooms.get("/<int:class_id>/grade-progress")
@require_role("admin")
def grade_progress(class_id):
    room = classroom_record(class_id)
    db = get_db()
    terms = [row["term"] for row in db.execute(
        "SELECT DISTINCT o.term" + CLASS_OFFERINGS + " ORDER BY o.term DESC", (class_id,),
    )]
    term = request.args.get("term", terms[0] if terms else "")
    if term and term not in terms:
        abort(400)
    status = request.args.get("status", "all")
    if status not in {"all", "pending"}:
        abort(400)
    query = " FROM (" + OFFERING_PROGRESS + " AND (?='' OR o.term=?)) AS progress"
    if status == "pending":
        query += " WHERE available=1 AND entered<eligible"
    params = (room["active"], class_id, term, term)
    total = db.execute("SELECT count(*)" + query, params).fetchone()[0]
    page, pages, offset = page_window(total, request.args.get("page", 1, type=int), 15)
    offerings = db.execute(
        "SELECT *" + query + " ORDER BY term DESC, course_no, id LIMIT 15 OFFSET ?",
        (*params, offset),
    ).fetchall()
    return render_template(
        "classroom_grade_progress.html", room=room, offerings=offerings, terms=terms,
        term=term, status=status, total=total, page=page, pages=pages,
    )


@classrooms.get("/<int:class_id>/offerings/<int:offering_id>/pending")
@require_role("admin")
def pending_grades(class_id, offering_id):
    room = classroom_record(class_id)
    db = get_db()
    offering = db.execute(
        "SELECT c.name AS course_name, o.term FROM offering_classrooms oc "
        "JOIN offerings o ON o.id=oc.offering_id JOIN courses c ON c.id=o.course_id "
        "JOIN teacher_profiles t ON t.id=o.teacher_id "
        "WHERE oc.class_id=? AND o.id=? AND o.active=1 AND c.active=1 AND t.active=1",
        (class_id, offering_id),
    ).fetchone()
    if not room["active"] or offering is None:
        abort(404)
    condition = ROSTER_JOIN + " AND sc.id IS NULL"
    params = (offering_id, "常规", class_id)
    total = db.execute("SELECT count(*)" + condition, params).fetchone()[0]
    page, pages, offset = page_window(total, request.args.get("page", 1, type=int), 15)
    rows = db.execute(
        "SELECT s.id, s.name, s.student_no" + condition +
        " ORDER BY s.student_no, s.id LIMIT 15 OFFSET ?", (*params, offset),
    ).fetchall()
    if request.args.get("source") == "progress":
        back = url_for(
            "classrooms.grade_progress", class_id=class_id, term=request.args.get("term", ""),
            status=request.args.get("status", "all"), page=request.args.get("progress_page", 1, type=int),
        )
    else:
        back = url_for("classrooms.detail", class_id=class_id, _anchor="class-offerings")
    return render_template(
        "classroom_pending.html", room=room, offering=offering, offering_id=offering_id,
        rows=rows, total=total, page=page, pages=pages, back=back, source_args={
            key: request.args[key] for key in ("source", "term", "status", "progress_page") if key in request.args
        },
    )


@classrooms.route("/new", methods=["GET", "POST"])
@classrooms.route("/<int:class_id>/edit", methods=["GET", "POST"])
@require_role("admin")
def edit(class_id=None):
    db = get_db()
    current = classroom_record(class_id) if class_id is not None else None
    values = {key: current[key] if current else "" for key in FIELDS}
    errors = []
    advisor_id = current["advisor_id"] if current else None
    options = db.execute(
        "SELECT id, name, teacher_no FROM teacher_profiles WHERE active=1 OR id=? ORDER BY teacher_no",
        (advisor_id,),
    ).fetchall()
    if request.method == "POST":
        values = {key: request.form.get(key, "").strip() for key in FIELDS}
        advisor_raw = request.form.get("advisor_id", str(advisor_id or ""))
        advisor_id = int_value(advisor_raw)
        if advisor_raw and advisor_id not in {row["id"] for row in options}:
            errors.append("请选择当前班主任或启用教师。")
        if not re.fullmatch(r"[A-Za-z0-9-]{1,24}", values["class_no"]):
            errors.append("班级编号须填写 1–24 位字母、数字或短横线。")
        if not all(1 <= len(values[key]) <= 60 for key in ("name", "major")):
            errors.append("班级名称和专业均须填写 1–60 个字符。")
        if not re.fullmatch(r"20[0-9]{2}|2100", values["grade"]):
            errors.append("年级须填写 2000 至 2100 的四位入学年份。")
        if len(values["advisor"]) > 40:
            errors.append("班主任姓名最多填写 40 个字符。")
        if not errors:
            params = tuple(values[key] for key in FIELDS)
            try:
                with db:
                    if current:
                        db.execute(
                            "UPDATE classrooms SET class_no=?, name=?, major=?, grade=?, advisor=? WHERE id=?",
                            (*params, class_id),
                        )
                    else:
                        class_id = db.execute(
                            "INSERT INTO classrooms (class_no, name, major, grade, advisor) VALUES (?, ?, ?, ?, ?)",
                            params,
                        ).lastrowid
                    if advisor_id is None:
                        db.execute("DELETE FROM classroom_advisors WHERE class_id=?", (class_id,))
                    else:
                        db.execute(
                            "INSERT INTO classroom_advisors VALUES (?, ?) "
                            "ON CONFLICT (class_id) DO UPDATE SET teacher_id=excluded.teacher_id",
                            (class_id, advisor_id),
                        )
                    record_event(db, "修改班级" if current else "新增班级", class_id)
                flash("班级信息已保存。", "success")
                return redirect(url_for("classrooms.index", focus=class_id))
            except sqlite3.IntegrityError as error:
                if error.sqlite_errorname != "SQLITE_CONSTRAINT_UNIQUE":
                    raise
                errors.append("班级编号已存在，已停用班级也保留原编号。")
    return render_template("classroom_form.html", values=values, errors=errors, current=current,
                           advisor_id=advisor_id, options=options), 400 if errors else 200


@classrooms.post("/<int:class_id>/deactivate")
@require_role("admin")
def deactivate(class_id):
    classroom_record(class_id)
    db = get_db()
    with db:
        result = db.execute("UPDATE classrooms SET active=0 WHERE id=? AND active=1", (class_id,))
        if result.rowcount:
            record_event(db, "停用班级", class_id)
    flash("班级已停用，已有学生关联仍然保留。", "success")
    return redirect(url_for("classrooms.index", focus=class_id))


@classrooms.post("/<int:class_id>/restore")
@require_role("admin")
def restore(class_id):
    classroom_record(class_id)
    db = get_db()
    with db:
        result = db.execute("UPDATE classrooms SET active=1 WHERE id=? AND active=0", (class_id,))
        if result.rowcount:
            record_event(db, "恢复班级", class_id)
    flash("班级已启用，可以接收学生。", "success")
    return redirect(url_for("classrooms.index", focus=class_id))
