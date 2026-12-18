from contextlib import closing
from io import BytesIO
from pathlib import Path
import re
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from openpyxl import Workbook, load_workbook
from werkzeug.datastructures import MultiDict

from academic_seed import seed_academics
from app import create_app
from backup import backup_database, backup_if_due, restore_snapshot
from db import get_db, seed_demo
from excel_io import HEADERS


class AcademicTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "test.sqlite3"
        self.config = {"TESTING": True, "DATABASE": self.path}
        self.app = create_app(self.config)
        with self.app.app_context():
            seed_demo()
            seed_academics()
        self.client = self.app.test_client()

    def browser_login(self, role="admin", password="SchoolDemo2026!", client=None):
        client = client or self.client
        client.get("/login")
        return self.post("/login", {"username": role, "password": password}, client=client)

    def post(self, url, data=None, client=None, follow=False):
        client = client or self.client
        with client.session_transaction() as signed:
            token = signed.get("csrf_token")
        if token is None:
            client.get("/login", follow_redirects=True)
            with client.session_transaction() as signed:
                token = signed["csrf_token"]
        form = data.copy() if isinstance(data, MultiDict) else MultiDict(list((data or {}).items()))
        form["csrf_token"] = token
        response = client.post(url, data=form, follow_redirects=follow)
        # Complete the two UI steps in the existing end-to-end transfer scenarios.
        match = re.search(r'name="review_token" value="([^"]+)"', response.get_data(as_text=True)) if "/edit" in url else None
        if match:
            form["review_token"] = match[1]
            return client.post(url, data=form, follow_redirects=follow)
        return response

    def scalar(self, statement, params=()):
        with self.app.app_context():
            return get_db().execute(statement, params).fetchone()[0]

    def contains(self, response, expected):
        self.assertIn(expected, response.get_data(as_text=True))

    def test_a01_teacher_admin_catalog_and_advisor(self):
        self.browser_login()
        url = "/catalog/teachers/new"
        info = {"teacher_no": "TS100", "name": "测试老师", "department": "计算机学院"}
        self.assertEqual(self.post(url, info).status_code, 302)
        self.contains(self.post(url, info), "已被使用")
        teacher_id = self.scalar("SELECT id FROM teacher_profiles WHERE teacher_no='TS100'")
        self.assertEqual(self.post(
            f"/catalog/teachers/{teacher_id}/edit", {**info, "department": "软件学院"}
        ).status_code, 302)
        self.contains(self.client.get("/catalog/teachers/?q=TS100"), "软件学院")
        self.assertEqual(self.post("/classrooms/new", {
            "class_no": "S1", "name": "测试班级", "major": "软件", "grade": 2026, "advisor_id": teacher_id,
        }).status_code, 302)
        self.contains(self.client.get("/classrooms/?q=S1"), "测试老师")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM classroom_advisors"), 3)

    def test_a02_create_teacher_account_link_and_course_offering(self):
        self.browser_login()
        self.assertEqual(self.post("/catalog/users/new", {
            "username": "teacher2", "password": "SecondTeacher!", "role": "teacher",
        }).status_code, 302)
        user_id = self.scalar("SELECT id FROM users WHERE username='teacher2'")
        self.assertEqual(self.post("/catalog/teachers/2/edit", {
            "teacher_no": "T2602", "name": "周老师", "department": "计算机学院", "user_id": user_id,
        }).status_code, 302)
        self.assertEqual(self.post("/catalog/courses/new", {
            "course_no": "TE101", "name": "新课", "credit": "2.50",
        }).status_code, 302)
        course_id = self.scalar("SELECT id FROM courses WHERE course_no='TE101'")
        data = MultiDict([("teacher_id", 2), ("term", "2026-2"), ("class_ids", 2), ("class_ids", 3)])
        self.assertEqual(self.post(f"/catalog/courses/{course_id}/offerings", data).status_code, 302)
        self.contains(self.post(f"/catalog/courses/{course_id}/offerings", data), "这学期已开设")
        self.post("/logout")
        self.browser_login("teacher2", "SecondTeacher!")
        self.contains(self.client.get("/grades/"), "新课")
        self.contains(self.client.get("/students/?class_id=3"), "陆云舟")
        self.assertEqual(self.client.get("/grades/roster/1").status_code, 403)

    def test_a03_account_reset_revokes_session_and_preserves_hash(self):
        self.browser_login()
        teacher = self.app.test_client()
        self.browser_login("teacher", client=teacher)
        self.assertEqual(teacher.get("/grades/").status_code, 200)
        self.assertEqual(self.post("/catalog/users/2/edit", {
            "username": "teacher", "password": "ResetTeacher2026!"
        }).status_code, 302)
        self.assertEqual(teacher.get("/grades/").location, "/login")
        self.assertEqual(self.browser_login("teacher", client=teacher).status_code, 401)
        self.assertEqual(self.browser_login("teacher", "ResetTeacher2026!", teacher).status_code, 302)
        self.assertTrue(self.scalar("SELECT password_hash FROM users WHERE id=2").startswith("scrypt:"))

    def test_a04_teacher_grade_range_duplicate_exam_and_audit(self):
        self.browser_login("teacher")
        url = "/grades/roster/1"
        self.contains(self.client.get(url), "沈亦航")
        for score in ("101", "-1", "86.333", "NaN"):
            self.contains(self.post(url, {"student_id": 1, "exam_type": "常规", "score": score}), "0 至 100")
        self.contains(self.post(url, {"student_id": 1, "exam_type": "常规", "score": 80}), "已有成绩")
        self.assertEqual(self.post(url, {"student_id": 1, "exam_type": "补考", "score": 0}).status_code, 302)
        score_id = self.scalar("SELECT id FROM scores WHERE exam_type='补考'")
        self.assertEqual(self.post(f"/grades/{score_id}/edit", {"score": 100}).status_code, 302)
        self.assertEqual(self.scalar("SELECT score FROM scores WHERE id=?", (score_id,)), 100)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM audit_log WHERE action LIKE '%成绩'"), 2)

    def test_a05_teacher_unauthorized_course_or_student(self):
        self.browser_login("teacher")
        self.assertEqual(self.client.get("/grades/roster/3").status_code, 403)
        foreign_score = self.scalar("SELECT id FROM scores WHERE offering_id=3 LIMIT 1")
        self.assertEqual(self.post(f"/grades/{foreign_score}/edit", {"score": 60}).status_code, 403)
        self.contains(self.post("/grades/roster/1", {
            "student_id": 9, "exam_type": "补考", "score": 70
        }), "本开课班级")
        self.assertNotIn("计算机应用基础", self.client.get("/grades/?offering_id=3").get_data(as_text=True))

    def test_a06_student_can_only_view_personal_grades(self):
        self.browser_login("student")
        response = self.client.get("/grades/?q=20260002&class_id=2")
        self.contains(response, "数据库基础")
        self.contains(response, '<td class="strong">96</td>')
        self.assertNotIn('<td class="strong">88</td>', response.get_data(as_text=True))
        self.assertEqual(self.client.get("/grades/1/edit").status_code, 403)
        self.assertEqual(self.client.get("/grades/roster/1").status_code, 403)
        self.assertEqual(self.client.get("/statistics/").status_code, 403)

    def test_a07_statistics_match_seed_and_exclude_inactive_students(self):
        self.browser_login()
        response = self.client.get("/statistics/")
        self.contains(response, "名启用学生")
        self.contains(response, '<strong>14</strong>')
        self.contains(response, '<td class="strong">77.63</td><td>96</td><td>58</td><td>6</td>')
        self.post("/students/1/deactivate")
        response = self.client.get("/statistics/")
        self.contains(response, '<strong>13</strong>')
        self.contains(response, '<td class="strong">75.00</td><td>92</td><td>58</td><td>5</td>')
        self.contains(self.client.get("/statistics/?exam_type=补考"), "当前范围暂无成绩")

    def test_a08_excel_template_import_partial_and_export(self):
        self.browser_login()
        template = self.client.get("/excel/template")
        self.assertEqual(template.status_code, 200)
        book = load_workbook(BytesIO(template.data))
        self.assertEqual(tuple(cell.value for cell in book.active[1]), HEADERS)
        for values in (
            ("00112", "示例学生", "", "", "", "", "2026-09-01", "SE2601"),
            ("20260001", "重复", "", "", "", "", "2026-09-01", "SE2601"),
            ("NOCLASS", "无班", "", "", "", "", "2026-09-01", "NONE"),
        ):
            book.active.append(values)
        payload = BytesIO()
        book.save(payload)
        payload.seek(0)
        response = self.post("/excel/", {"workbook": (payload, "demo.xlsx")})
        self.contains(response, "成功 1 行，失败 2 行")
        self.contains(response, "学号已存在")
        exported = self.client.get("/excel/export")
        self.assertEqual(exported.headers.get("Cache-Control"), "no-store")
        rows = list(load_workbook(BytesIO(exported.data)).active.values)
        self.assertEqual(rows[0], HEADERS)
        self.assertIn(("00112", "示例学生", "未填写", None, None, None, "2026-09-01", "SE2601"), rows)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM audit_log WHERE action IN ('导入学生','导出学生')"), 2)

    def test_a09_excel_bad_file_and_permission(self):
        self.browser_login()
        self.contains(self.post("/excel/", {"workbook": (BytesIO(b"not a workbook"), "bad.txt")}), ".xlsx")
        self.contains(self.post("/excel/", {"workbook": (BytesIO(b"not a workbook"), "bad.xlsx")}), "无法读取")
        invalid = Workbook()
        invalid.active.append(["表头错误"] * 8)
        payload = BytesIO()
        invalid.save(payload)
        payload.seek(0)
        self.contains(self.post("/excel/", {"workbook": (payload, "bad.xlsx")}), "表头名称")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM students"), 14)
        self.post("/logout")
        self.browser_login("teacher")
        self.assertEqual(self.client.get("/excel/export").status_code, 403)
        self.assertEqual(self.client.get("/audit/").status_code, 403)

    def test_a10_archived_course_is_readable_but_cannot_change_grade(self):
        self.browser_login()
        self.assertEqual(self.post("/catalog/offerings/1/edit", {
            "class_ids": 1, "teacher_id": 1, "active": 0,
        }).status_code, 302)
        self.assertTrue(self.scalar("SELECT COUNT(*) FROM scores WHERE offering_id=1"))
        self.post("/logout")
        self.browser_login("teacher")
        self.contains(self.client.get("/grades/"), "只读")
        self.assertEqual(self.post("/grades/roster/1", {
            "student_id": 1, "exam_type": "补考", "score": 80,
        }).status_code, 403)
        self.assertEqual(self.client.get("/grades/1/edit").status_code, 403)

    def test_a11_backup_has_real_data_and_daily_copy_is_idempotent(self):
        path = Path(self.directory.name) / "backup.sqlite3"
        self.assertEqual(backup_database(self.path, path), path.resolve())
        db = sqlite3.connect(path)
        try:
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM scores").fetchone()[0], 15)
        finally:
            db.close()
        self.assertTrue(backup_if_due(self.path).is_file())
        self.assertIsNone(backup_if_due(self.path))
        with self.assertRaises(FileExistsError):
            backup_database(self.path, path)

    def test_a12_old_schema_migrates_and_keeps_modified_data(self):
        old_path = Path(self.directory.name) / "legacy.sqlite3"
        with closing(sqlite3.connect(old_path)) as legacy, legacy:
            legacy.executescript(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
            legacy.execute("INSERT INTO classrooms (class_no, name, major, grade) VALUES ('OLD', '原班级', '软件', 2025)")
            legacy.execute("INSERT INTO students (student_no, name, gender, enrolled_on, class_id) VALUES ('OLD1', '原学生', '未填写', '2025-09-01', 1)")
        app = create_app({"TESTING": True, "DATABASE": old_path})
        with app.app_context():
            seed_demo()
            seed_academics()
            db = get_db()
            self.assertEqual(db.execute("SELECT name FROM students WHERE student_no='OLD1'").fetchone()[0], "原学生")
            self.assertEqual(db.execute("SELECT count(*) FROM scores").fetchone()[0], 15)
            db.execute("UPDATE users SET username='campus_admin' WHERE username='admin'")
            db.commit()
            seed_demo()
            self.assertEqual(db.execute("SELECT COUNT(*) FROM users").fetchone()[0], 3)

    def test_a13_audit_filter_does_not_expose_passwords(self):
        self.browser_login()
        self.assertEqual(self.post("/catalog/courses/new", {
            "course_no": "TE201", "name": "审计测试课程", "credit": "1",
        }).status_code, 302)
        response = self.client.get("/audit/?actor=admin&action=新增课程")
        self.contains(response, "共 <strong>1</strong> 条记录")
        self.assertNotIn("SchoolDemo2026!", response.get_data(as_text=True))


    def test_a14_restore_student_requires_active_class_and_preserves_history(self):
        self.browser_login()
        with self.app.app_context():
            historical_scores = [
                tuple(row) for row in get_db().execute(
                    "SELECT id, offering_id, class_id, exam_type, score FROM scores WHERE student_id=1 ORDER BY id"
                )
            ]
        self.assertEqual(len(historical_scores), 2)
        original_class = self.scalar("SELECT class_id FROM students WHERE id=1")
        self.post("/classrooms/1/deactivate")
        self.post("/students/1/deactivate")
        self.contains(self.post("/students/1/restore", follow=True), "请先恢复班级")
        self.assertEqual(self.scalar("SELECT active FROM students WHERE id=1"), 0)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM scores WHERE student_id=1"), 2)
        self.post("/classrooms/1/restore")
        self.post("/classrooms/1/restore")
        self.contains(self.post("/students/1/restore", follow=True), "学生档案已恢复")
        self.post("/students/1/restore")
        self.assertEqual(self.scalar("SELECT active FROM students WHERE id=1"), 1)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM scores WHERE student_id=1"), 2)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM audit_log WHERE action IN ('恢复学生', '恢复班级')"), 2)
        self.assertEqual(self.scalar("SELECT class_id FROM students WHERE id=1"), original_class)
        self.assertNotIn("所属班级已停用，当前档案仍保留原班级归属", self.client.get("/students/1").get_data(as_text=True))
        with self.app.app_context():
            recovered_scores = [
                tuple(row) for row in get_db().execute(
                    "SELECT id, offering_id, class_id, exam_type, score FROM scores WHERE student_id=1 ORDER BY id"
                )
            ]
        self.assertEqual(recovered_scores, historical_scores)
        student = self.app.test_client()
        self.assertEqual(self.browser_login("student", client=student).status_code, 302)
        grades = student.get("/grades/")
        self.assertEqual(grades.status_code, 200)
        self.contains(grades, "共 <strong>2</strong> 条成绩")
        for _, _, _, _, score in historical_scores:
            self.contains(grades, f'<td class="strong">{score:g}</td>')

    def test_a15_restore_requires_fresh_student_and_teacher_sessions(self):
        self.browser_login()
        student = self.app.test_client()
        teacher = self.app.test_client()
        self.browser_login("student", client=student)
        self.browser_login("teacher", client=teacher)
        self.post("/students/1/deactivate")
        self.post("/students/1/restore")
        self.post("/catalog/users/2/status", {"active": "0"})
        self.post("/catalog/users/2/status", {"active": "1"})
        self.assertEqual(student.get("/grades/").location, "/login")
        self.assertEqual(teacher.get("/grades/").location, "/login")
        self.assertEqual(self.browser_login("student", client=student).status_code, 302)
        self.assertEqual(student.get("/grades/").status_code, 200)
        self.assertEqual(self.browser_login("teacher", client=teacher).status_code, 302)

    def test_a16_restore_requires_administrator_and_csrf(self):
        self.browser_login("teacher")
        self.assertEqual(self.post("/students/1/restore").status_code, 403)
        self.assertEqual(self.post("/classrooms/1/restore").status_code, 403)
        self.post("/logout")
        self.browser_login()
        self.assertEqual(self.client.post("/students/1/restore").status_code, 400)
        self.assertEqual(self.client.post("/classrooms/1/restore").status_code, 400)

    def test_a17_search_pages_for_catalog_and_classrooms(self):
        with self.app.app_context():
            db = get_db()
            rows = [(f"PAGE{i:03}", f"分页测试 {i:03}", int(i % 2 == 0)) for i in range(35)]
            with db:
                db.executemany("INSERT INTO teacher_profiles (teacher_no,name,active,department) VALUES (?,?,?,'软件学院')", rows)
                db.executemany("INSERT INTO courses (course_no,name,active,credit) VALUES (?,?,?,1)", rows)
                db.executemany("INSERT INTO classrooms (class_no,name,active,major,grade) VALUES (?,?,?,'软件',2026)", rows)
                db.executemany(
                    "INSERT INTO users (username,active,password_hash,role) VALUES (?,?,'fixture','teacher')",
                    [(code, active) for code, _, active in rows],
                )
        self.browser_login()
        for endpoint in ("/catalog/teachers/", "/catalog/courses/", "/catalog/users/", "/classrooms/"):
            with self.subTest(endpoint=endpoint):
                first = self.client.get(endpoint + "?q=PAGE&status=inactive")
                self.contains(first, "<strong>17</strong>")
                self.contains(first, "第 1 / 2 页")
                self.contains(first, "q=PAGE&amp;status=inactive")
                self.assertNotIn("PAGE033", first.get_data(as_text=True))
                last = self.client.get(endpoint + "?q=PAGE&status=inactive&page=99")
                self.contains(last, "第 2 / 2 页")
                self.contains(last, "PAGE033")
                self.assertNotIn("PAGE000", last.get_data(as_text=True))

    def test_a18_distribution_chart_uses_same_counts_as_table_and_filters(self):
        self.browser_login()
        page = self.client.get("/statistics/?term=2026-1&exam_type=常规")
        self.contains(page, "11 条成绩")
        self.contains(page, 'class="score-band band-failing" style="flex-grow:2"')
        self.contains(page, '<td>2</td><td>2</td><td>1</td><td>3</td><td>3</td>')
        empty = self.client.get("/statistics/?term=2026-1&exam_type=补考")
        self.contains(empty, "当前范围暂无成绩")
        self.assertNotIn('class="score-track"', empty.get_data(as_text=True))


    def test_a19_duplicate_status_submission_cannot_reverse_the_new_state(self):
        self.browser_login()
        for _ in range(2):
            result = self.post("/catalog/users/2/status", {"active": "0"})
            self.assertEqual(result.status_code, 302)
        self.assertEqual(self.scalar("SELECT active FROM users WHERE id=2"), 0)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM audit_log WHERE action='停用账号'"), 1)
        self.assertEqual(self.post("/catalog/users/2/status", {"active": "invalid"}).status_code, 400)
        self.post("/catalog/users/1/status", {"active": "0"})
        self.assertEqual(self.scalar("SELECT active FROM users WHERE id=1"), 1)

    def test_a20_database_error_displays_retry_page_and_rolls_back(self):
        self.browser_login()
        with patch("catalog.record_event", side_effect=sqlite3.OperationalError("internal-test-detail")):
            result = self.post("/catalog/courses/new", {"course_no": "ROLLBACK", "name": "验证回滚", "credit": "2"})
        self.assertEqual(result.status_code, 503)
        self.contains(result, "本次操作未完成")
        self.assertNotIn("internal-test-detail", result.get_data(as_text=True))
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM courses WHERE course_no='ROLLBACK'"), 0)

    def test_a21_failed_backup_leaves_no_destination_and_valid_retry_works(self):
        invalid = Path(self.directory.name) / "invalid.sqlite3"
        invalid.write_bytes(b"corrupted snapshot " * 100)
        output = Path(self.directory.name) / "validated.sqlite3"
        with self.assertRaises(sqlite3.DatabaseError):
            backup_database(invalid, output)
        self.assertFalse(output.exists())
        self.assertFalse(list(output.parent.glob(".backup-*")))
        self.assertEqual(backup_database(self.path, output), output.resolve())
        with closing(sqlite3.connect(output)) as copy:
            self.assertEqual(copy.execute("SELECT count(*) FROM students").fetchone()[0], 14)


    def batch_token(self, response):
        self.assertEqual(response.status_code, 200)
        match = re.search(r'name="preview_token" value="([^"]+)"', response.get_data(as_text=True))
        self.assertIsNotNone(match)
        return match[1]

    def test_a22_dashboards_expose_only_the_current_role_and_scope(self):
        self.browser_login()
        self.contains(self.client.get("/dashboard/"), "管理工作台")
        self.contains(self.client.get("/dashboard/"), "在校档案")
        self.post("/logout")
        self.browser_login("teacher")
        teacher = self.client.get("/dashboard/")
        self.contains(teacher, "授课工作台")
        self.contains(teacher, "8 / 8")
        self.contains(teacher, "3 / 8")
        self.assertNotIn("计算机应用基础", teacher.get_data(as_text=True))
        self.post("/logout")
        self.browser_login("student")
        student = self.client.get("/dashboard/")
        self.contains(student, "沈亦航")
        self.contains(student, "93.5")
        self.assertNotIn("林若岚", student.get_data(as_text=True))
        self.assertNotIn("计算机应用基础", student.get_data(as_text=True))

    def test_a23_batch_preview_commit_and_history_keep_original_score(self):
        self.browser_login("teacher")
        path = "/grades/roster/1/batch?exam_type=补考"
        review = self.post(path, {"intent": "preview", "score_1": "81.5", "score_2": "0"})
        self.contains(review, "软件工程 2601　补考考试")
        token = self.batch_token(review)
        self.assertEqual(self.scalar("SELECT count(*) FROM scores WHERE exam_type='补考'"), 0)
        self.contains(self.post(path, {"intent": "revise", "preview_token": token}), 'value="81.5"')
        result = self.post(path, {"intent": "commit", "preview_token": token}, follow=True)
        self.contains(result, "本批已登记 2 条成绩")
        self.assertEqual(self.scalar("SELECT count(*) FROM grade_batch_items"), 2)
        self.contains(self.client.get("/grades/roster/1/batches"), "批次 1")
        score_id = self.scalar("SELECT id FROM scores WHERE student_id=1 AND exam_type='补考'")
        self.post(f"/grades/{score_id}/edit", {"score": "90"})
        detail = self.client.get("/grades/roster/1/batches/1")
        self.contains(detail, "<td>81.5</td><td>90</td>")
        self.assertEqual(self.scalar("SELECT count(*) FROM audit_log WHERE action='批量录入成绩'"), 1)

    def test_a24_batch_preview_reports_invalid_duplicate_and_foreign_entries(self):
        self.browser_login("teacher")
        path = "/grades/roster/1/batch?exam_type=常规"
        response = self.post(path, {"intent": "preview", "score_1": "60", "score_9": "72"})
        self.contains(response, "已有该考试类型的成绩")
        self.contains(response, "已不在该班")
        response = self.post("/grades/roster/1/batch?exam_type=补考", {
            "intent": "preview", "score_1": "101", "score_2": "90.125"
        })
        self.assertEqual(response.status_code, 400)
        self.contains(response, "成绩须在 0 至 100")
        self.assertEqual(self.scalar("SELECT count(*) FROM grade_batches"), 0)

    def test_a25_stale_batch_blocks_other_valid_rows(self):
        self.browser_login("teacher")
        path = "/grades/roster/1/batch?exam_type=补考"
        token = self.batch_token(self.post(path, {"intent": "preview", "score_1": "89", "score_2": "90"}))
        self.post("/grades/roster/1", {"student_id": 1, "exam_type": "补考", "score": "85"})
        response = self.post(path, {"intent": "commit", "preview_token": token})
        self.assertEqual(response.status_code, 400)
        self.contains(response, "已有该考试类型的成绩")
        self.assertEqual(self.scalar("SELECT count(*) FROM scores WHERE exam_type='补考'"), 1)
        self.assertEqual(self.scalar("SELECT count(*) FROM grade_batches"), 0)

    def test_a26_batch_permissions_and_preview_context(self):
        self.browser_login("teacher")
        self.assertEqual(self.client.get("/grades/roster/3/batch").status_code, 403)
        self.assertEqual(self.client.get("/grades/roster/1/batch?class_id=2").status_code, 403)
        path = "/grades/roster/1/batch?exam_type=补考"
        token = self.batch_token(self.post(path, {"intent": "preview", "score_1": "75"}))
        wrong = self.post("/grades/roster/1/batch?exam_type=重修", {"intent": "commit", "preview_token": token})
        self.assertEqual(wrong.status_code, 400)
        self.assertEqual(self.scalar("SELECT count(*) FROM grade_batches"), 0)
        self.post("/logout")
        self.browser_login("student")
        self.assertEqual(self.client.get("/grades/roster/1/batch").status_code, 403)
        self.assertEqual(self.client.get("/grades/roster/1/batches").status_code, 403)

    def test_a27_failed_batch_rolls_back_batch_scores_and_audit(self):
        self.browser_login("teacher")
        path = "/grades/roster/1/batch?exam_type=补考"
        token = self.batch_token(self.post(path, {"intent": "preview", "score_1": "85", "score_2": "90"}))
        with patch("grade_batches.record_event", side_effect=sqlite3.OperationalError("simulated")):
            result = self.post(path, {"intent": "commit", "preview_token": token})
        self.assertEqual(result.status_code, 503)
        self.assertEqual(self.scalar("SELECT count(*) FROM grade_batch_items"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM grade_batches"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM scores WHERE exam_type='补考'"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM audit_log WHERE action='批量录入成绩'"), 0)


    def test_a28_excel_audit_write_failure_rolls_back_import(self):
        self.browser_login()
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(HEADERS)
        sheet.append(("RB001", "回滚甲", "未填写", None, None, None, "2026-09-01", "SE2601"))
        sheet.append(("RB002", "回滚乙", "未填写", None, None, None, "2026-09-01", "SE2601"))
        payload = BytesIO()
        workbook.save(payload)
        payload.seek(0)
        with patch("excel_io.record_event", side_effect=sqlite3.OperationalError("fixture")):
            result = self.post("/excel/", {"workbook": (payload, "rollback.xlsx")})
        self.assertEqual(result.status_code, 503)
        self.contains(result, "本次操作未完成")
        self.assertEqual(self.scalar("SELECT count(*) FROM students WHERE student_no IN ('RB001','RB002')"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM audit_log WHERE action='导入学生'"), 0)


    def test_a29_restored_database_preserves_login_counts_and_grades(self):
        directory = Path(self.directory.name)
        self.browser_login("teacher")
        self.post("/grades/roster/1", {"student_id": 1, "exam_type": "补考", "score": "87.5"})
        backup_file = backup_database(self.path, directory / "school-backup.sqlite3")
        recovered = restore_snapshot(backup_file, directory / "recovered.sqlite3")
        restored_app = create_app({"TESTING": True, "DATABASE": recovered})
        with restored_app.app_context():
            self.assertEqual(get_db().execute("SELECT count(*) FROM students").fetchone()[0], 14)
            self.assertEqual(get_db().execute("SELECT count(*) FROM scores").fetchone()[0], 16)
        restored = restored_app.test_client()
        self.assertEqual(self.browser_login("student", client=restored).status_code, 302)
        self.contains(restored.get("/grades/?exam_type=补考"), "87.5")

    def test_a30_restore_rejects_unrelated_invalid_and_existing_targets(self):
        directory = Path(self.directory.name)
        wrong = directory / "unrelated.sqlite3"
        with closing(sqlite3.connect(wrong)) as db:
            db.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
        target = directory / "restored.sqlite3"
        with self.assertRaises(ValueError):
            restore_snapshot(wrong, target)
        self.assertFalse(target.exists())
        corrupt = directory / "corrupt.sqlite3"
        corrupt.write_bytes(b"corrupt backup" * 100)
        with self.assertRaises(sqlite3.DatabaseError):
            restore_snapshot(corrupt, target)
        self.assertFalse(target.exists())
        target.write_bytes(b"existing user's data")
        with self.assertRaises(FileExistsError):
            restore_snapshot(self.path, target)
        self.assertEqual(target.read_bytes(), b"existing user's data")


    def test_a31_transfer_history_preserves_grade_and_class_labels(self):
        self.browser_login()
        form = {
            "student_no": "20260001", "name": "沈亦航", "gender": "未填写",
            "enrolled_on": "2026-09-01", "revision": 0, "class_id": 2,
        }
        student = self.app.test_client()
        self.browser_login("student", client=student)
        before = student.get("/grades/").get_data(as_text=True)
        score_cells = re.compile(r'<td class="strong">([^<]+)</td>')
        self.assertTrue(score_cells.findall(before))
        saved = self.post("/students/1/edit", form, follow=True)
        self.contains(saved, "转班记录")
        self.contains(saved, "软件工程 2601（SE2601）")
        self.contains(saved, "软件工程 2602（SE2602）")
        self.contains(saved, "<td>admin</td>")
        after = student.get("/grades/")
        self.assertEqual(after.status_code, 200)
        self.assertEqual(score_cells.findall(after.get_data(as_text=True)), score_cells.findall(before))
        self.assertNotIn("转班记录", student.get("/students/1").get_data(as_text=True))
        self.assertEqual(self.post("/students/1/edit", form | {"revision": 1, "name": "新姓名"}).status_code, 302)
        self.assertEqual(self.scalar("SELECT count(*) FROM student_transfers"), 1)
        with self.app.app_context(), get_db() as db:
            db.execute("UPDATE classrooms SET name='新班名', class_no='RENAMED' WHERE id=1")
        self.contains(self.client.get("/students/1"), "软件工程 2601（SE2601）")

    def test_a32_transfer_and_history_roll_back_together_on_write_error(self):
        self.browser_login()
        with self.app.app_context(), get_db() as db:
            db.execute(
                "CREATE TRIGGER fail_transfer_for_test BEFORE INSERT ON student_transfers "
                "BEGIN SELECT RAISE(ABORT, 'test transfer history failure'); END"
            )
        form = {
            "student_no": "20260001", "name": "沈亦航", "gender": "未填写",
            "enrolled_on": "2026-09-01", "revision": 0, "class_id": 2,
        }
        with self.assertRaises(sqlite3.IntegrityError):
            self.post("/students/1/edit", form)
        self.assertEqual(self.scalar("SELECT class_id FROM students WHERE id=1"), 1)
        self.assertEqual(self.scalar("SELECT revision FROM students WHERE id=1"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM student_transfers"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM audit_log WHERE action='修改学生'"), 0)


    def test_a33_class_grade_progress_matches_current_roster_and_regular_scores(self):
        self.browser_login()
        pending = "/classrooms/1/offerings/2/pending"
        self.contains(self.client.get("/classrooms/1"), "待录 5 人")
        self.contains(self.client.get(pending), "20260004")
        self.assertNotIn("20260001", self.client.get(pending).get_data(as_text=True))
        self.assertEqual(self.client.get("/classrooms/2/offerings/2/pending").status_code, 404)
        teacher = self.app.test_client()
        self.browser_login("teacher", client=teacher)
        self.assertEqual(teacher.get(pending).status_code, 403)
        roster = "/grades/roster/2"
        for exam, remaining in (("补考", 5), ("常规", 4)):
            result = self.post(roster, {
                "student_id": 4, "exam_type": exam, "score": 85,
            }, client=teacher)
            self.assertEqual(result.status_code, 302)
            self.contains(self.client.get("/classrooms/1"), f"待录 {remaining} 人")
        self.assertNotIn("20260004", self.client.get(pending).get_data(as_text=True))
        revision = self.scalar("SELECT revision FROM students WHERE id=5")
        result = self.post("/students/5/edit", {
            "student_no": "20260005", "name": "顾嘉树", "gender": "未填写",
            "enrolled_on": "2026-09-01", "revision": revision, "class_id": 2,
        })
        self.assertEqual(result.status_code, 302)
        self.contains(self.client.get("/classrooms/1"), "待录 3 人")
        self.contains(self.client.get("/classrooms/2/offerings/3/pending"), "20260005")
        self.assertEqual(self.scalar("SELECT class_id FROM scores WHERE student_id=5"), 1)
        self.assertEqual(self.post("/classrooms/1/deactivate").status_code, 302)
        self.assertEqual(self.client.get(pending).status_code, 404)

    def test_a34_my_courses_updates_after_transfer_and_keeps_own_history(self):
        self.browser_login()
        student = self.app.test_client()
        self.browser_login("student", client=student)
        path = "/grades/my-courses"
        self.assertEqual(self.client.get(path).status_code, 403)
        before = student.get(path)
        self.contains(before, "我的课程")
        self.contains(before, "软件工程导论")
        self.assertNotIn("计算机应用基础", before.get_data(as_text=True))
        self.assertEqual(self.post("/students/1/edit", {
            "student_no": "20260001", "name": "沈亦航", "gender": "未填写",
            "enrolled_on": "2026-09-01", "revision": 0, "class_id": 2,
        }).status_code, 302)
        after = student.get(path)
        for value in ("计算机应用基础", "历史成绩", "软件工程导论", "暂无成绩"):
            self.contains(after, value)
        self.contains(student.get("/grades/?offering_id=1"), ">96<")
        self.assertNotIn("贺景行", student.get("/grades/?offering_id=3").get_data(as_text=True))


    def test_a35_grade_progress_filters_paginates_and_preserves_drilldown(self):
        self.browser_login()
        path = "/classrooms/1/grade-progress"
        self.contains(self.client.get("/classrooms/1"), "查看全部录分进度")
        all_rows = self.client.get(path)
        self.contains(all_rows, "已录齐")
        pending = self.client.get(path + "?term=2026-1&status=pending")
        self.contains(pending, "数据库基础")
        self.assertNotIn("软件工程导论", pending.get_data(as_text=True))
        with self.app.app_context():
            db = get_db()
            with db:
                for i in range(16):
                    course = db.execute("INSERT INTO courses (course_no,name,credit) VALUES (?,?,1)",
                                        (f"OLD{i:02}", f"前期课程 {i:02}")).lastrowid
                    offering = db.execute(
                        "INSERT INTO offerings (course_id,teacher_id,term) VALUES (?,1,'2025-1')", (course,),
                    ).lastrowid
                    db.execute("INSERT INTO offering_classrooms VALUES (?,1)", (offering,))
        filtered = path + "?term=2025-1&status=pending"
        first = self.client.get(filtered)
        self.contains(first, "第 1 / 2 页")
        self.assertNotIn("数据库基础", first.get_data(as_text=True))
        self.contains(self.client.get(filtered + "&page=2"), "前期课程 15")
        drilldown = self.client.get(
            f"/classrooms/1/offerings/{offering}/pending?source=progress&term=2025-1&status=pending&progress_page=2"
        )
        self.contains(drilldown, f'{path}?term=2025-1&amp;status=pending&amp;page=2')
        self.contains(drilldown, "待录 <strong>8</strong> 人")
        self.assertEqual(self.client.get(path + "?status=unknown").status_code, 400)

    def test_a36_grade_progress_respects_class_role_and_inactive_offerings(self):
        self.assertEqual(self.client.get("/classrooms/1/grade-progress").status_code, 302)
        for role in ("teacher", "student"):
            client = self.app.test_client()
            self.browser_login(role, client=client)
            self.assertEqual(client.get("/classrooms/1/grade-progress").status_code, 403)
        self.browser_login()
        self.contains(self.client.get("/classrooms/3/grade-progress"), "没有符合条件的开课")
        self.assertEqual(self.post("/classrooms/1/deactivate").status_code, 302)
        self.contains(self.client.get("/classrooms/1/grade-progress"), "暂停录分")
        self.contains(self.client.get("/classrooms/1/grade-progress?status=pending"), "没有符合条件的开课")



    def preview(self, **overrides):
        self.browser_login()
        self.client.get("/students/1/edit")
        with self.client.session_transaction() as session:
            csrf = session["csrf_token"]
        fields = {"csrf_token": csrf, "student_no": "20260001", "name": "沈亦航",
                  "gender": "未填写", "class_id": 2, "revision": 0, "enrolled_on": "2026-09-01",
                  "email": "student1@example.test", **overrides}
        response = self.client.post("/students/1/edit", data=fields)
        self.assertEqual(response.status_code, 200)
        found = re.search(r'name="review_token" value="([^"]+)"', response.get_data(as_text=True))
        self.assertIsNotNone(found)
        return fields | {"review_token": found[1]}, response

    def confirm(self, fields):
        return self.client.post("/students/1/edit", data=fields)

    def unchanged(self):
        self.assertEqual(self.scalar("SELECT class_id FROM students WHERE id=1"), 1)
        self.assertEqual(self.scalar("SELECT count(*) FROM student_transfers WHERE student_id=1"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM audit_log WHERE action='修改学生' AND target='1'"), 0)

    def test_a37_review_counts_grades_and_no_writes(self):
        fields, page = self.preview()
        for value in ("8 → 7 人", "4 → 5 人", "96 分", "91 分", "计算机应用基础", "待录 · 1 门"):
            self.contains(page, value)
        self.client.get("/students/1")
        self.unchanged()
        self.assertEqual(self.scalar("SELECT revision FROM students WHERE id=1"), 0)

    def test_a38_confirm_once_and_retry(self):
        fields, _ = self.preview()
        self.assertEqual(self.confirm(fields).status_code, 302)
        self.assertEqual(self.confirm(fields).status_code, 303)
        self.assertEqual(self.scalar("SELECT count(*) FROM student_transfers"), 1)
        self.assertEqual(self.scalar("SELECT count(*) FROM scores WHERE student_id=1 AND class_id=1"), 2)

    def test_a39_review_binds_form_and_destination(self):
        fields, _ = self.preview()
        for change in ({"name":"新姓名"}, {"class_id":3}, {"review_token":"broken"}):
            self.assertEqual(self.confirm(fields | change).status_code, 303)
        self.unchanged()

    def test_a40_review_target_disabled(self):
        fields, _ = self.preview()
        self.post("/classrooms/2/deactivate")
        self.assertEqual(self.confirm(fields).status_code, 400)
        self.unchanged()

    def test_a41_review_roster_changed(self):
        fields, _ = self.preview()
        with self.app.app_context(), get_db() as db:
            db.execute("UPDATE students SET active=0 WHERE id=9")
        self.assertEqual(self.confirm(fields).status_code, 303)
        self.unchanged()

    def test_a42_review_new_scores_or_offering_change(self):
        for query in ["UPDATE scores SET score=90 WHERE student_id=1",
                      "UPDATE offerings SET active=0 WHERE id=3"]:
            fields, _ = self.preview()
            with self.app.app_context(), get_db() as db:
                db.execute(query)
            self.assertEqual(self.confirm(fields).status_code, 303)
            self.unchanged()

    def test_a43_review_expiry_and_permissions(self):
        fields, _ = self.preview()
        import time
        with patch("itsdangerous.timed.TimestampSigner.get_timestamp", return_value=int(time.time())+601):
            self.assertEqual(self.confirm(fields).status_code, 303)
        for role in ("teacher", "student"):
            client = self.app.test_client()
            self.browser_login(role, client=client)
            self.assertEqual(self.post("/students/1/edit", fields, client=client).status_code, 403)
        self.unchanged()

    def test_a44_eligible_courses_and_shared_scores(self):
        with self.app.app_context(), get_db() as db:
            db.execute("INSERT INTO offering_classrooms (offering_id,class_id) VALUES (1,2)")
            db.execute("UPDATE offerings SET active=0 WHERE id=3")
        fields, page = self.preview()
        self.contains(page, "待录 · 0 门")
        self.contains(page, "已录")
        self.assertNotIn("计算机应用基础", page.get_data(as_text=True))
        self.unchanged()

if __name__ == "__main__":
    unittest.main(verbosity=2)
