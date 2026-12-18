import sqlite3
from pathlib import Path

from flask import current_app, g
from werkzeug.security import generate_password_hash


def get_db():
    if "db" not in g:
        path = Path(current_app.config["DATABASE"])
        path.parent.mkdir(parents=True, exist_ok=True)
        g.db = sqlite3.connect(path)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_app(app):
    app.teardown_appcontext(close_db)
    with app.app_context():
        db = get_db()
        for name in ("schema.sql", "academic_schema.sql"):
            db.executescript(Path(__file__).with_name(name).read_text(encoding="utf-8"))
        with db:
            db.execute("BEGIN IMMEDIATE")
            if not any(row["name"] == "revision" for row in db.execute("PRAGMA table_info(students)")):
                db.execute("ALTER TABLE students ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
            db.execute(
                "CREATE TRIGGER IF NOT EXISTS advance_student_revision "
                "AFTER UPDATE OF student_no, name, gender, birthday, phone, email, enrolled_on, class_id, active "
                "ON students FOR EACH ROW BEGIN "
                "UPDATE students SET revision = OLD.revision + 1 WHERE id = NEW.id; END"
            )

def record_event(db, action, target, actor=None):
    if actor is None:
        user = getattr(g, "user", None)
        actor = user["username"] if user is not None else "system"
    db.execute(
        "INSERT INTO audit_log (actor, action, target) VALUES (?, ?, ?)", (actor, action, str(target))
    )


def seed_demo(*, admin_username="admin", admin_password_hash=None):
    db = get_db()
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM app_flags WHERE name='base-demo-v1'").fetchone():
            return
        db.execute("INSERT INTO app_flags VALUES ('base-demo-v1')")
        if db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            return
        for class_no, name, grade, advisor in [
            ("SE2601", "软件工程 2601", 2026, "林老师"),
            ("SE2602", "软件工程 2602", 2026, "周老师"),
            ("SE2501", "软件工程 2501", 2025, "许老师"),
        ]:
            db.execute(
                "INSERT INTO classrooms (class_no, name, major, grade, advisor) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (class_no) DO NOTHING",
                (class_no, name, "软件工程", grade, advisor),
            )
        class_ids = {
            row["class_no"]: row["id"]
            for row in db.execute("SELECT id, class_no FROM classrooms")
        }
        names = [
            "沈亦航", "林若岚", "许念安", "周子沐", "顾嘉树", "梁清禾",
            "苏明远", "叶以宁", "贺景行", "方知夏", "宋书言", "程晚晴",
            "陆云舟", "何星澄",
        ]
        for index, name in enumerate(names, 1):
            class_no = "SE2601" if index <= 8 else "SE2602" if index <= 12 else "SE2501"
            year = 2025 if class_no == "SE2501" else 2026
            db.execute(
                "INSERT INTO students (student_no, name, gender, email, enrolled_on, class_id) "
                "VALUES (?, ?, '未填写', ?, ?, ?) ON CONFLICT (student_no) DO NOTHING",
                (f"{year}{index:04}", name, f"student{index}@example.test",
                 f"{year}-09-01", class_ids[class_no]),
            )
        student_id = db.execute(
            "SELECT id FROM students WHERE student_no = '20260001'"
        ).fetchone()["id"]
        for username, role, linked_id in [
            (admin_username, "admin", None), ("teacher", "teacher", None), ("student", "student", student_id),
        ]:
            if not db.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
                db.execute(
                    "INSERT INTO users (username, password_hash, role, student_id) VALUES (?, ?, ?, ?)",
                    (username, (admin_password_hash if role == "admin" else None)
                     or generate_password_hash("SchoolDemo2026!"), role, linked_id),
                )
        teacher_id = db.execute(
            "SELECT id FROM users WHERE username = 'teacher' AND role = 'teacher'"
        ).fetchone()
        if teacher_id:
            db.execute(
                "INSERT INTO teacher_classrooms (user_id, class_id) VALUES (?, ?) "
                "ON CONFLICT (user_id, class_id) DO NOTHING",
                (teacher_id["id"], class_ids["SE2601"]),
            )
