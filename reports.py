from flask import Blueprint, render_template, request

from auth import require_role
from db import get_db
from grades import EXAMS

statistics = Blueprint("statistics", __name__, url_prefix="/statistics")
SCORE_BANDS = (
    ("failing", "低于 60"), ("passed", "60 至不足 70"), ("fair", "70 至不足 80"),
    ("good", "80 至不足 90"), ("excellent", "90 至 100"),
)


@statistics.get("/")
@require_role("admin")
def index():
    db = get_db()
    terms = [row[0] for row in db.execute("SELECT DISTINCT term FROM offerings ORDER BY term DESC")]
    term = request.args.get("term", terms[0] if terms else "")
    if term not in terms:
        term = ""
    exam_type = request.args.get("exam_type", "常规")
    if exam_type not in EXAMS:
        exam_type = "常规"
    classrooms = db.execute(
        "SELECT c.id, c.name, c.active, count(s.id) AS n FROM classrooms c "
        "LEFT JOIN students s ON s.class_id=c.id AND s.active=1 "
        "GROUP BY c.id ORDER BY c.class_no"
    ).fetchall()
    joins = (
        " FROM scores sc JOIN students s ON s.id=sc.student_id AND s.active=1 "
        "JOIN offerings o ON sc.offering_id=o.id AND o.active=1 "
        "JOIN courses c ON o.course_id=c.id AND c.active=1 "
        "JOIN classrooms cl ON sc.class_id=cl.id "
        "WHERE sc.exam_type=? AND (?='' OR o.term=?)"
    )
    params = (exam_type, term, term)
    courses = db.execute(
        "SELECT c.course_no, c.name, o.term, count(*) AS n, round(avg(sc.score), 2) AS average, "
        "min(sc.score) AS lowest, max(sc.score) AS highest, sum(sc.score>=60) AS passed" +
        joins + " GROUP BY o.id ORDER BY o.term DESC, c.course_no", params
    ).fetchall()
    distributions = db.execute(
        "SELECT cl.name, count(*) AS n, round(avg(sc.score), 2) AS average, "
        "sum(sc.score<60) AS failing, sum(sc.score>=60 AND sc.score<70) AS passed, "
        "sum(sc.score>=70 AND sc.score<80) AS fair, sum(sc.score>=80 AND sc.score<90) AS good, "
        "sum(sc.score>=90) AS excellent" + joins + " GROUP BY cl.id ORDER BY cl.class_no",
        params,
    ).fetchall()
    return render_template(
        "statistics.html", classrooms=classrooms, courses=courses, distributions=distributions, bands=SCORE_BANDS,
        term=term, terms=terms, exam_type=exam_type, exams=EXAMS, total=sum(row["n"] for row in classrooms),
        peak=max((row["n"] for row in classrooms), default=0) or 1,
    )

