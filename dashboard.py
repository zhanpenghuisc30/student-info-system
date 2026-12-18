from flask import Blueprint, g, render_template

from auth import require_role
from db import get_db
from grades import SCORE_JOIN, visible_offerings

dashboard = Blueprint("dashboard", __name__, url_prefix="/dashboard")


def admin_dashboard(db):
    counts = db.execute(
        "SELECT (SELECT count(*) FROM students WHERE active=1), "
        "(SELECT count(*) FROM classrooms WHERE active=1), "
        "(SELECT count(*) FROM teacher_profiles WHERE active=1), "
        "(SELECT count(*) FROM offerings o JOIN courses c ON o.course_id=c.id "
        "JOIN teacher_profiles t ON o.teacher_id=t.id WHERE o.active=1 AND c.active=1 AND t.active=1)"
    ).fetchone()
    metrics = [
        ("在校档案", counts[0], "students.index", {}),
        ("启用班级", counts[1], "classrooms.index", {}),
        ("启用教师", counts[2], "catalog.index", {"kind": "teachers"}),
        ("有效开课", counts[3], "catalog.index", {"kind": "courses"}),
    ]
    classes = db.execute(
        "SELECT c.id, c.name, count(s.id) AS headcount FROM classrooms c "
        "LEFT JOIN students s ON s.class_id=c.id AND s.active=1 WHERE c.active=1 "
        "GROUP BY c.id ORDER BY headcount DESC, c.class_no LIMIT 5"
    ).fetchall()
    events = db.execute(
        "SELECT actor, action, target, occurred_at FROM audit_log ORDER BY id DESC LIMIT 6"
    ).fetchall()
    return render_template("dashboard_admin.html", metrics=metrics, classes=classes, events=events)


def teacher_dashboard(db):
    totals = {
        row["offering_id"]: row
        for row in db.execute(
            "SELECT oc.offering_id, count(DISTINCT s.id) AS students, "
            "count(DISTINCT sc.student_id) AS entered FROM offering_classrooms oc "
            "JOIN offerings o ON o.id=oc.offering_id JOIN teacher_profiles t ON t.id=o.teacher_id "
            "JOIN classrooms cl ON cl.id=oc.class_id AND cl.active=1 "
            "LEFT JOIN students s ON s.class_id=cl.id AND s.active=1 "
            "LEFT JOIN scores sc ON sc.offering_id=oc.offering_id AND sc.student_id=s.id AND sc.exam_type='常规' "
            "WHERE t.user_id=? AND t.active=1 GROUP BY oc.offering_id", (g.user["id"],)
        )
    }
    offered = visible_offerings()
    summary = [
        (course, totals[course["id"]]["students"], totals[course["id"]]["entered"])
        if course["id"] in totals else (course, 0, 0)
        for course in offered
    ]
    active = [entry for entry in summary if entry[0]["writable"]]
    metrics = (
        ("可登记开课", len(active)),
        ("常规成绩已登记", sum(entry[2] for entry in active)),
        ("常规成绩待登记", sum(entry[1] - entry[2] for entry in active)),
    )
    return render_template("dashboard_teacher.html", courses=summary, metrics=metrics)


def student_dashboard(db):
    student_id = g.user["student_id"]
    student = db.execute(
        "SELECT s.name, s.student_no, cl.name AS class_name FROM students s "
        "JOIN classrooms cl ON s.class_id=cl.id WHERE s.id=?", (student_id,)
    ).fetchone()
    term = db.execute(
        "SELECT max(o.term)" + SCORE_JOIN + " WHERE sc.student_id=?", (student_id,)
    ).fetchone()[0]
    counts = db.execute(
        "SELECT count(*), round(avg(sc.score), 2), sum(sc.score>=60)" + SCORE_JOIN +
        " WHERE sc.student_id=? AND o.term=? AND sc.exam_type='常规'", (student_id, term)
    ).fetchone()
    results = db.execute(
        "SELECT c.name AS course, o.term, sc.exam_type, sc.score" + SCORE_JOIN +
        " WHERE sc.student_id=? ORDER BY o.term DESC, sc.updated_at DESC, sc.id DESC LIMIT 6",
        (student_id,),
    ).fetchall()
    return render_template(
        "dashboard_student.html", student=student, term=term, results=results,
        metrics=(("常规成绩条数", counts[0]), ("常规平均分", counts[1]), ("及格课程数", counts[2] or 0)),
    )


@dashboard.get("/")
@require_role("admin", "teacher", "student")
def index():
    render = {"admin": admin_dashboard, "teacher": teacher_dashboard, "student": student_dashboard}
    return render[g.user["role"]](get_db())

