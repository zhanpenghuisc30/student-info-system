from db import get_db


def seed_academics():
    db = get_db()
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM app_flags WHERE name='academics-demo-v2'").fetchone():
            return
        user = db.execute("SELECT id FROM users WHERE username='teacher' AND role='teacher'").fetchone()
        classes = {
            row["class_no"]: row["id"]
            for row in db.execute("SELECT id, class_no FROM classrooms")
        }
        if not user or not {"SE2601", "SE2602"} <= classes.keys():
            return
        teacher_id = db.execute(
            "INSERT INTO teacher_profiles (teacher_no, name, department, user_id) "
            "VALUES ('T2601', '林老师', '计算机学院', ?) RETURNING id", (user["id"],)
        ).fetchone()[0]
        other_id = db.execute(
            "INSERT INTO teacher_profiles (teacher_no, name, department) "
            "VALUES ('T2602', '周老师', '计算机学院') RETURNING id"
        ).fetchone()[0]
        db.executemany(
            "INSERT INTO classroom_advisors (class_id, teacher_id) VALUES (?, ?)",
            [(classes["SE2601"], teacher_id), (classes["SE2602"], other_id)],
        )
        for course_no, name, credit, teacher, class_no, grades in (
            ("SE101", "软件工程导论", 3, teacher_id, "SE2601", [96, 88, 59, 78, 66, 92, 84, 58]),
            ("DB101", "数据库基础", 3, teacher_id, "SE2601", [91, 64, 81]),
            ("CS101", "计算机应用基础", 2, other_id, "SE2602", [82, 61, 95, 75]),
        ):
            course_id = db.execute(
                "INSERT INTO courses (course_no, name, credit) VALUES (?, ?, ?) RETURNING id",
                (course_no, name, credit),
            ).fetchone()[0]
            offering_id = db.execute(
                "INSERT INTO offerings (course_id, teacher_id, term) VALUES (?, ?, '2026-1') RETURNING id",
                (course_id, teacher),
            ).fetchone()[0]
            class_id = classes[class_no]
            db.execute("INSERT INTO offering_classrooms VALUES (?, ?)", (offering_id, class_id))
            ids = db.execute(
                "SELECT id FROM students WHERE class_id=? AND active=1 ORDER BY student_no", (class_id,)
            ).fetchall()
            db.executemany(
                "INSERT INTO scores (student_id, offering_id, class_id, exam_type, score) "
                "VALUES (?, ?, ?, '常规', ?)",
                [(row["id"], offering_id, class_id, grade) for row, grade in zip(ids, grades)],
            )
        db.execute("INSERT INTO app_flags VALUES ('academics-demo-v2')")

