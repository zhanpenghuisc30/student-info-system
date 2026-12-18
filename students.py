from datetime import date
import re
import sqlite3

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from auth import require_role
from db import get_db, record_event
from fields import page_window
from transfer_review import review_transfer

students = Blueprint("students", __name__, url_prefix="/students")
STUDENT_SELECT = (
    "SELECT s.*, c.name AS class_name, c.class_no, c.active AS class_active FROM students s "
    "JOIN classrooms c ON c.id = s.class_id"
)
TEACHER_CLASS_SCOPE = (
    "(EXISTS (SELECT 1 FROM teacher_classrooms tc WHERE tc.class_id=c.id AND tc.user_id=?) "
    "OR EXISTS (SELECT 1 FROM offering_classrooms oc JOIN offerings o ON o.id=oc.offering_id "
    "JOIN teacher_profiles t ON t.id=o.teacher_id JOIN courses cr ON cr.id=o.course_id "
    "WHERE oc.class_id=c.id AND t.user_id=? AND o.active=1 AND t.active=1 AND cr.active=1))"
)
PAGE_SIZE = 10
GENDERS = ("未填写", "男", "女")
FIELDS = ("student_no", "name", "gender", "birthday", "phone", "email", "enrolled_on", "class_id")


def student_record(student_id):
    row = get_db().execute(STUDENT_SELECT + " WHERE s.id = ?", (student_id,)).fetchone()
    if row is None:
        abort(404)
    return row


def date_value(value, label, errors, required=False):
    if not value and not required:
        return None
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return parsed
    except ValueError:
        pass
    errors.append(f"请填写有效的{label}。")
    return None


def validate_contact(values):
    errors = []
    if values["phone"] and not re.fullmatch(r"[0-9+() -]{6,30}", values["phone"]):
        errors.append("联系电话格式不正确。")
    if values["email"] and (
        len(values["email"]) > 100 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", values["email"])
    ):
        errors.append("邮箱格式不正确。")
    return errors


def validate_student(values, current):
    errors = validate_contact(values)
    if not re.fullmatch(r"[A-Za-z0-9-]{1,24}", values["student_no"]):
        errors.append("学号须填写 1–24 位字母、数字或短横线。")
    if not 1 <= len(values["name"]) <= 40:
        errors.append("姓名须填写 1–40 个字符。")
    if values["gender"] not in GENDERS:
        errors.append("请选择有效的性别选项。")
    birthday = date_value(values["birthday"], "出生日期", errors)
    enrolled_on = date_value(values["enrolled_on"], "入学日期", errors, required=True)
    if birthday and (birthday > date.today() or (enrolled_on and birthday > enrolled_on)):
        errors.append("出生日期不得晚于今天或入学日期。")
    if not re.fullmatch(r"[0-9]{1,18}", str(values["class_id"])):
        errors.append("请选择有效班级。")
    elif not current or int(values["class_id"]) != current["class_id"]:
        picked = get_db().execute(
            "SELECT 1 FROM classrooms WHERE id = ? AND active = 1", (values["class_id"],)
        ).fetchone()
        if picked is None:
            errors.append("请选择一个启用班级。")
    return errors


@students.get("/")
@require_role("admin", "teacher")
def index():
    db = get_db()
    teacher = g.user["role"] == "teacher"
    q = request.args.get("q", "").strip()[:40]
    class_id = request.args.get("class_id", type=int)
    status = request.args.get("status", "active")
    if teacher or status not in {"active", "inactive", "all"}:
        status = "active"

    clauses, args = [], []
    if teacher:
        clauses.append(TEACHER_CLASS_SCOPE)
        args.extend((g.user["id"], g.user["id"]))
    options = db.execute(
        "SELECT c.id, c.name FROM classrooms c"
        + (" WHERE " + clauses[0] if teacher else "")
        + " ORDER BY c.class_no", args,
    ).fetchall()
    if status != "all":
        clauses.append("s.active = ?")
        args.append(int(status == "active"))
    if q:
        clauses.append("(instr(lower(s.name), lower(?)) > 0 OR instr(lower(s.student_no), lower(?)) > 0)")
        args.extend((q, q))
    if class_id is not None:
        clauses.append("s.class_id = ?")
        args.append(str(class_id))
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    total = db.execute(
        "SELECT count(*) FROM students s JOIN classrooms c ON c.id = s.class_id" + where, args
    ).fetchone()[0]
    page, pages, offset = page_window(total, request.args.get("page", 1, type=int), PAGE_SIZE)
    rows = db.execute(
        STUDENT_SELECT + where + " ORDER BY s.student_no LIMIT ? OFFSET ?",
        (*args, PAGE_SIZE, offset),
    ).fetchall()
    return render_template(
        "students.html", rows=rows, q=q, status=status, options=options, class_id=class_id,
        total=total, page=page, pages=pages,
    )


@students.get("/<int:student_id>")
@require_role("admin", "teacher", "student")
def detail(student_id):
    role = g.user["role"]
    if role == "student" and student_id != g.user["student_id"]:
        abort(403)
    row = student_record(student_id)
    if role == "teacher":
        assigned = get_db().execute(
            "SELECT 1 FROM classrooms c WHERE c.id=? AND " + TEACHER_CLASS_SCOPE,
            (row["class_id"], g.user["id"], g.user["id"]),
        ).fetchone()
        if not row["active"] or not assigned:
            abort(403)
    transfers = []
    if role == "admin":
        transfers = get_db().execute(
            "SELECT from_class_no, from_class_name, to_class_no, to_class_name, actor, created_at "
            "FROM student_transfers WHERE student_id=? ORDER BY id DESC",
            (student_id,),
        ).fetchall()
    return render_template("student_detail.html", row=row, transfers=transfers)


@students.route("/new", methods=["GET", "POST"])
@students.route("/<int:student_id>/edit", methods=["GET", "POST"])
@require_role("admin")
def edit(student_id=None):
    db = get_db()
    current = student_record(student_id) if student_id is not None else None
    values = {key: (current[key] or "") if current else "" for key in FIELDS}
    revision = current["revision"] if current else None
    errors = []
    if request.method == "POST":
        values = {key: request.form.get(key, "").strip() for key in FIELDS}
        if current:
            revision = request.form.get("revision", type=int)
            if revision is None or not 0 <= revision < 2**63:
                flash("编辑页面已失效。请从最新档案重新打开编辑。", "error")
                return redirect(url_for("students.detail", student_id=student_id), code=303)
        errors = validate_student(values, current)
        confirmation = "review_token" in request.form
        if confirmation and not current:
            abort(400)
        if not errors:
            params = tuple(
                (values[key] or None) if key == "birthday" else values[key] for key in FIELDS
            )
            try:
                with db:
                    if current:
                        # Never hold a lock while the administrator reads the preview.
                        previewing = not confirmation and int(values["class_id"]) != current["class_id"]
                        db.execute("BEGIN" if previewing else "BEGIN IMMEDIATE")
                        current = student_record(student_id)
                        if current["revision"] != revision:
                            flash("学生档案已有更新。请核对最新档案后重新编辑。", "error")
                            return redirect(url_for("students.detail", student_id=student_id), code=303)
                        target = int(values["class_id"])
                        if target != current["class_id"]:
                            if not current["active"]:
                                flash("请先恢复学生档案再转班。", "error")
                                return redirect(url_for("students.detail", student_id=student_id), code=303)
                            if not db.execute("SELECT id FROM classrooms WHERE id=? AND active=1", (target,)).fetchone():
                                abort(400)
                            impact, token, valid = review_transfer(current, values)
                            if not confirmation:
                                return render_template("transfer_review.html", student=current, values=values,
                                                       impact=impact, token=token)
                            if not valid:
                                flash("转班预览已失效，请重新核对名单、课程和成绩。", "error")
                                return redirect(url_for("students.edit", student_id=student_id), code=303)
                        elif confirmation:
                            abort(400)
                        result = db.execute(
                            "UPDATE students SET student_no=?, name=?, gender=?, birthday=?, phone=?, email=?, "
                            "enrolled_on=?, class_id=?, updated_at=CURRENT_TIMESTAMP WHERE id=? AND revision=?",
                            (*params, student_id, revision),
                        )
                        if not result.rowcount:
                            flash("学生档案已有更新。请核对最新档案后重新编辑。", "error")
                            return redirect(url_for("students.detail", student_id=student_id), code=303)
                        target_class_id = int(values["class_id"])
                        if target_class_id != current["class_id"]:
                            db.execute(
                                "INSERT INTO student_transfers (student_id, from_class_id, to_class_id, "
                                "from_class_no, from_class_name, to_class_no, to_class_name, actor) "
                                "SELECT ?, origin.id, target.id, origin.class_no, origin.name, "
                                "target.class_no, target.name, ? FROM classrooms AS origin "
                                "JOIN classrooms AS target ON target.id=? WHERE origin.id=?",
                                (student_id, g.user["username"], target_class_id, current["class_id"]),
                            )
                    else:
                        cursor = db.execute(
                            "INSERT INTO students (student_no, name, gender, birthday, phone, email, enrolled_on, class_id) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", params,
                        )
                        student_id = cursor.lastrowid
                    record_event(db, "修改学生" if current else "新增学生", student_id)
                flash("学生档案已保存。", "success")
                return redirect(url_for("students.detail", student_id=student_id))
            except sqlite3.IntegrityError as error:
                if error.sqlite_errorname == "SQLITE_CONSTRAINT_UNIQUE":
                    errors.append("学号已存在，已停用档案也保留原学号。")
                elif "class_inactive" in str(error):
                    errors.append("该班级已停用，请选择另一个班级。")
                else:
                    raise
    options = db.execute(
        "SELECT * FROM classrooms WHERE active = 1 OR id = ? ORDER BY class_no",
        (current["class_id"] if current else None,),
    ).fetchall()
    return render_template(
        "student_form.html", values=values, errors=errors, current=current,
        options=options, genders=GENDERS, revision=revision,
    ), 400 if errors else 200


@students.post("/<int:student_id>/deactivate")
@require_role("admin")
def deactivate(student_id):
    student_record(student_id)
    db = get_db()
    with db:
        result = db.execute(
            "UPDATE students SET active = 0, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND active = 1",
            (student_id,),
        )
        if result.rowcount:
            record_event(db, "停用学生", student_id)
    flash("学生档案已停用，可在“已停用”列表查询。", "success")
    return redirect(url_for("students.index"))


@students.post("/<int:student_id>/restore")
@require_role("admin")
def restore(student_id):
    db = get_db()
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = student_record(student_id)
        if row["active"]:
            flash("这份学生档案已经启用。", "success")
        elif not row["class_active"]:
            flash("所属班级已停用。请先恢复班级，或将学生转入一个启用班级。", "error")
        else:
            db.execute(
                "UPDATE students SET active=1, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (student_id,),
            )
            record_event(db, "恢复学生", student_id)
            flash("学生档案已恢复，可在启用列表查到。", "success")
    return redirect(url_for("students.detail", student_id=student_id))


@students.route("/me/contact", methods=["GET", "POST"])
@require_role("student")
def contact():
    row = student_record(g.user["student_id"])
    values = {key: row[key] for key in ("phone", "email")}
    errors = []
    if request.method == "POST":
        values = {key: request.form.get(key, "").strip() for key in values}
        errors = validate_contact(values)
        if not errors:
            db = get_db()
            with db:
                db.execute(
                    "UPDATE students SET phone = ?, email = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (values["phone"], values["email"], row["id"]),
                )
                record_event(db, "修改本人联系方式", row["id"])
            flash("联系方式已保存。", "success")
            return redirect(url_for("students.detail", student_id=row["id"]))
    return render_template("contact.html", values=values, errors=errors), 400 if errors else 200
