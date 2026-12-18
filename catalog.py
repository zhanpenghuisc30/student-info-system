import re
import sqlite3

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for
from werkzeug.security import generate_password_hash

from auth import ROLE_LABELS, require_role
from db import get_db, record_event
from fields import decimal_in_range, identifier, int_value, page_window, valid_term

catalog = Blueprint("catalog", __name__, url_prefix="/catalog")
TITLES = {"teachers": "教师管理", "courses": "课程管理", "users": "账号管理"}
TABLES = {"teachers": "teacher_profiles", "courses": "courses", "users": "users"}
FIELDS = {
    "teachers": (("teacher_no", "教师编号", "text", True), ("name", "姓名", "text", True),
                 ("department", "所属院系", "text", True), ("phone", "联系电话", "tel", False),
                 ("user_id", "关联教师账号", "select", False)),
    "courses": (("course_no", "课程编号", "text", True), ("name", "课程名称", "text", True),
                ("credit", "学分", "decimal", True)),
    "users": (("username", "账号", "text", True), ("password", "密码", "password", False),
              ("role", "角色", "select", True), ("student_id", "关联学生", "select", False)),
}
COLUMNS = {
    "teachers": (("teacher_no", "编号"), ("name", "教师姓名"), ("department", "院系"),
                 ("phone", "联系电话"), ("related", "账号")),
    "courses": (("course_no", "编号"), ("name", "课程名"), ("credit", "学分")),
    "users": (("username", "账号"), ("role_name", "角色"), ("related", "关联档案")),
}
ACTIONS = {"teachers": "教师", "courses": "课程", "users": "账号"}


def table_name(kind):
    if kind not in TABLES:
        abort(404)
    return TABLES[kind]


def catalog_row(kind, row_id):
    row = get_db().execute(f"SELECT * FROM {table_name(kind)} WHERE id=?", (row_id,)).fetchone()
    if row is None:
        abort(404)
    return row


@catalog.get("/<kind>/")
@require_role("admin")
def index(kind):
    table_name(kind)
    q = request.args.get("q", "").strip()[:50]
    status = request.args.get("status", "active")
    if status not in {"active", "inactive", "all"}:
        status = "active"
    db = get_db()
    statements = {
        "teachers": (
            "SELECT t.*, u.username AS related FROM teacher_profiles t LEFT JOIN users u ON u.id=t.user_id",
            "t.active", "t.teacher_no", "t.name"
        ),
        "courses": ("SELECT c.* FROM courses c", "c.active", "c.course_no", "c.name"),
        "users": (
            "SELECT u.id, u.username, u.role, u.active, COALESCE(s.name, t.name) AS related FROM users u "
            "LEFT JOIN students s ON s.id=u.student_id LEFT JOIN teacher_profiles t ON t.user_id=u.id",
            "u.active", "u.username", "COALESCE(s.name, t.name, '')"
        ),
    }
    sql, status_column, number, name = statements[kind]
    filters = (
        f" WHERE (?='all' OR {status_column}=?) "
        f"AND (instr(lower({number}), lower(?)) > 0 OR instr(lower({name}), lower(?)) > 0)"
    )
    params = (status, int(status == "active"), q, q)
    total = db.execute(f"SELECT count(*) FROM ({sql}{filters})", params).fetchone()[0]
    size = 15
    page, pages, offset = page_window(total, request.args.get("page", 1, type=int), size)
    rows = [
        dict(row) for row in db.execute(
            f"{sql}{filters} ORDER BY {number} LIMIT ? OFFSET ?", (*params, size, offset),
        )
    ]
    if kind == "users":
        for row in rows:
            row["role_name"] = ROLE_LABELS[row["role"]]
    return render_template(
        "catalog.html", kind=kind, title=TITLES[kind], entity=ACTIONS[kind], rows=rows,
        columns=COLUMNS[kind], q=q, status=status, total=total, page=page, pages=pages,
    )


def form_options(kind, current):
    db = get_db()
    options = {}
    if kind == "teachers":
        options["user_id"] = [
            (row["id"], row["username"]) for row in db.execute(
                "SELECT id, username FROM users u WHERE role='teacher' AND (u.id=? OR (u.active=1 AND "
                "NOT EXISTS (SELECT 1 FROM teacher_profiles t WHERE t.user_id=u.id))) ORDER BY username",
                (current["user_id"] if current else None,),
            )
        ]
    if kind == "users":
        options["role"] = list(ROLE_LABELS.items())
        options["student_id"] = [
            (row["id"], f'{row["student_no"]} {row["name"]}')
            for row in db.execute(
                "SELECT id, student_no, name FROM students s WHERE s.id=? OR (s.active=1 AND "
                "NOT EXISTS (SELECT 1 FROM users u WHERE u.student_id=s.id)) ORDER BY student_no",
                (current["student_id"] if current else None,),
            )
        ]
    return options


def validate_values(kind, values, current, options):
    errors = []
    if kind != "users":
        key = "teacher_no" if kind == "teachers" else "course_no"
        values[key] = values[key].upper()
        if not identifier(values[key]):
            errors.append("编号须填写 1–24 位字母、数字或短横线。")
        if not 1 <= len(values["name"]) <= 60:
            errors.append("名称须填写 1–60 个字符。")
    if kind == "teachers":
        if not 1 <= len(values["department"]) <= 60:
            errors.append("院系须填写 1–60 个字符。")
        if values["phone"] and not re.fullmatch(r"[0-9+() -]{6,30}", values["phone"]):
            errors.append("联系电话格式不正确。")
        chosen = int_value(values["user_id"])
        if values["user_id"] and chosen not in dict(options["user_id"]):
            errors.append("请选择可关联的教师账号。")
        values["user_id"] = chosen
    if kind == "courses":
        credit = decimal_in_range(values["credit"], .01, 30)
        if credit is None:
            errors.append("学分须为 0.01 至 30，最多两位小数。")
        else:
            values["credit"] = credit
    if kind == "users":
        if not re.fullmatch(r"[A-Za-z0-9_.-]{3,40}", values["username"]):
            errors.append("账号须填写 3–40 位字母、数字、点、下划线或短横线。")
        password = values["password"]
        if (not current and not password) or (password and not 10 <= len(password) <= 128):
            errors.append("新密码长度须为 10–128 个字符。")
        if current:
            values["role"] = current["role"]
            values["student_id"] = current["student_id"]
        elif values["role"] not in ROLE_LABELS:
            errors.append("请选择有效角色。")
        elif values["role"] == "student":
            chosen = int_value(values["student_id"])
            if chosen not in dict(options["student_id"]):
                errors.append("新建学生账号时，请选择尚未关联账号的启用学生。")
            values["student_id"] = chosen
        else:
            values["student_id"] = None
    return errors


@catalog.route("/<kind>/new", methods=["GET", "POST"])
@catalog.route("/<kind>/<int:row_id>/edit", methods=["GET", "POST"])
@require_role("admin")
def edit(kind, row_id=None):
    table = table_name(kind)
    current = catalog_row(kind, row_id) if row_id is not None else None
    fields = FIELDS[kind]
    db = get_db()
    options = form_options(kind, current)
    values = {key: (current[key] or "") if current and key != "password" else "" for key, *_ in fields}
    errors = []
    if request.method == "POST":
        values = {
            key: request.form.get(key, "") if key == "password" else request.form.get(key, "").strip()
            for key, *_ in fields
        }
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                options = form_options(kind, current)
                errors = validate_values(kind, values, current, options)
                if not errors:
                    changes = {key: values[key] for key, *_ in fields if key != "password"}
                    if kind == "users" and values["password"]:
                        changes["password_hash"] = generate_password_hash(values["password"])
                    if current:
                        sets = ", ".join(f"{key}=?" for key in changes)
                        db.execute(f"UPDATE {table} SET {sets} WHERE id=?", (*changes.values(), row_id))
                    else:
                        marks = ", ".join("?" for _ in changes)
                        row_id = db.execute(
                            f"INSERT INTO {table} ({', '.join(changes)}) VALUES ({marks})", tuple(changes.values())
                        ).lastrowid
                    record_event(db, ("修改" if current else "新增") + ACTIONS[kind], row_id)
        except sqlite3.IntegrityError as error:
            if error.sqlite_errorname != "SQLITE_CONSTRAINT_UNIQUE":
                raise
            errors.append("编号、账号或关联对象已被使用。请检查后重试。")
        if not errors:
            flash(f"{ACTIONS[kind]}已保存。", "success")
            return redirect(url_for("catalog.index", kind=kind, status="all"))
        if kind == "users":
            values["password"] = ""
    return render_template(
        "catalog_form.html", kind=kind, title=("编辑" if current else "新增") + ACTIONS[kind],
        fields=fields, values=values, options=options, current=current, errors=errors,
    ), 400 if errors else 200


@catalog.post("/<kind>/<int:row_id>/status")
@require_role("admin")
def toggle(kind, row_id):
    table = table_name(kind)
    requested = request.form.get("active")
    if requested not in {"0", "1"}:
        abort(400)
    active = int(requested)
    db = get_db()
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = catalog_row(kind, row_id)
        if kind == "users" and row["id"] == g.user["id"] and not active:
            flash("当前登录账号不能停用自身。", "error")
        elif row["active"] == active:
            flash(f"{ACTIONS[kind]}已处于所选状态。", "success")
        else:
            db.execute(f"UPDATE {table} SET active=? WHERE id=?", (active, row_id))
            record_event(db, ("启用" if active else "停用") + ACTIONS[kind], row_id)
            flash(f"{ACTIONS[kind]}状态已更新。", "success")
    return redirect(url_for("catalog.index", kind=kind, status="all"))


OFFERING_SELECT = (
    "SELECT o.*, c.name AS course_name, c.course_no, t.name AS teacher_name, "
    "t.user_id, (o.active=1 AND c.active=1 AND t.active=1) AS writable "
    "FROM offerings o JOIN courses c ON c.id=o.course_id JOIN teacher_profiles t ON t.id=o.teacher_id"
)


@catalog.route("/courses/<int:course_id>/offerings", methods=["GET", "POST"])
@require_role("admin")
def offerings(course_id):
    db = get_db()
    course = catalog_row("courses", course_id)
    teachers = db.execute("SELECT id, teacher_no, name FROM teacher_profiles WHERE active=1 ORDER BY teacher_no").fetchall()
    classes = db.execute("SELECT id, class_no, name FROM classrooms WHERE active=1 ORDER BY class_no").fetchall()
    errors = []
    term = request.form.get("term", "").strip()
    teacher_id = int_value(request.form.get("teacher_id"))
    chosen = {int_value(raw) for raw in request.form.getlist("class_ids")}
    if request.method == "POST":
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                current = catalog_row("courses", course_id)
                if not current["active"] or not valid_term(term):
                    errors.append("请选择启用课程，并填写 YYYY-1 或 YYYY-2 格式的学期。")
                if not db.execute("SELECT 1 FROM teacher_profiles WHERE id=? AND active=1", (teacher_id,)).fetchone():
                    errors.append("请选择启用教师。")
                valid_classes = {row["id"] for row in db.execute("SELECT id FROM classrooms WHERE active=1")}
                if not chosen or not chosen <= valid_classes:
                    errors.append("请至少选择一个启用班级。")
                if not errors:
                    offering_id = db.execute(
                        "INSERT INTO offerings (course_id, teacher_id, term) VALUES (?, ?, ?)",
                        (course_id, teacher_id, term),
                    ).lastrowid
                    db.executemany("INSERT INTO offering_classrooms VALUES (?, ?)",
                                   [(offering_id, class_id) for class_id in sorted(chosen)])
                    record_event(db, "新增开课", offering_id)
        except sqlite3.IntegrityError as error:
            if error.sqlite_errorname != "SQLITE_CONSTRAINT_UNIQUE":
                raise
            errors.append("该课程在这学期已开设，可在下方管理教师、班级和状态。")
        if not errors:
            flash("开课设置已保存。", "success")
            return redirect(url_for("catalog.offerings", course_id=course_id))
    rows = db.execute(
        "SELECT o.*, t.name AS teacher, group_concat(c.name, '、') AS class_names FROM offerings o "
        "JOIN teacher_profiles t ON t.id=o.teacher_id JOIN offering_classrooms oc ON oc.offering_id=o.id "
        "JOIN classrooms c ON c.id=oc.class_id WHERE o.course_id=? GROUP BY o.id ORDER BY o.term DESC",
        (course_id,),
    ).fetchall()
    return render_template(
        "offerings.html", course=course, teachers=teachers, classes=classes, rows=rows,
        errors=errors, term=term, teacher_id=teacher_id, chosen=chosen,
    ), 400 if errors else 200


@catalog.route("/offerings/<int:offering_id>/edit", methods=["GET", "POST"])
@require_role("admin")
def edit_offering(offering_id):
    db = get_db()
    offering = db.execute(OFFERING_SELECT + " WHERE o.id=?", (offering_id,)).fetchone()
    if offering is None:
        abort(404)
    teachers = db.execute(
        "SELECT id, name, teacher_no FROM teacher_profiles WHERE active=1 OR id=? ORDER BY teacher_no",
        (offering["teacher_id"],),
    ).fetchall()
    existing = {row[0] for row in db.execute(
        "SELECT class_id FROM offering_classrooms WHERE offering_id=?", (offering_id,)
    )}
    classes = db.execute(
        "SELECT id, name, class_no FROM classrooms c WHERE c.active=1 OR EXISTS "
        "(SELECT 1 FROM offering_classrooms oc WHERE oc.offering_id=? AND oc.class_id=c.id) ORDER BY c.class_no",
        (offering_id,),
    ).fetchall()
    chosen = existing
    teacher_id = offering["teacher_id"]
    active = offering["active"]
    errors = []
    if request.method == "POST":
        chosen = {int_value(raw) for raw in request.form.getlist("class_ids")}
        teacher_id = int_value(request.form.get("teacher_id"))
        active = int(request.form.get("active") == "1")
        with db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT teacher_id FROM offerings WHERE id=?", (offering_id,)).fetchone()
            allowed = {row[0] for row in db.execute(
                "SELECT id FROM classrooms WHERE active=1 UNION "
                "SELECT class_id FROM offering_classrooms WHERE offering_id=?", (offering_id,)
            )}
            teacher = db.execute(
                "SELECT id FROM teacher_profiles WHERE id=? AND (active=1 OR id=?)",
                (teacher_id, current["teacher_id"]),
            ).fetchone()
            if not teacher or not chosen or not chosen <= allowed:
                errors.append("请重新选择可用的教师和开课班级。")
            else:
                db.execute("UPDATE offerings SET teacher_id=?, active=? WHERE id=?", (teacher_id, active, offering_id))
                db.execute("DELETE FROM offering_classrooms WHERE offering_id=?", (offering_id,))
                db.executemany("INSERT INTO offering_classrooms VALUES (?, ?)",
                               [(offering_id, class_id) for class_id in sorted(chosen)])
                record_event(db, "修改开课", offering_id)
        if not errors:
            flash("开课设置已更新，历史成绩保留。", "success")
            return redirect(url_for("catalog.offerings", course_id=offering["course_id"]))
    return render_template(
        "offering_form.html", offering=offering, teachers=teachers, classes=classes,
        teacher_id=teacher_id, chosen=chosen, active=active, errors=errors,
    ), 400 if errors else 200

