import re
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from academic_seed import seed_academics
from app import create_app
from db import get_db, seed_demo
from start import DEMO_ADMIN_PASSWORD_HASH, DEMO_ADMIN_USERNAME, main


class SystemTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = {"TESTING": True, "DATABASE": Path(self.temp.name) / "test.sqlite3"}
        self.app = create_app(self.config)
        with self.app.app_context():
            seed_demo()
        self.client = self.app.test_client()

    def post(self, path, data=None, follow=False):
        with self.client.session_transaction() as signed_session:
            token = signed_session.get("csrf_token")
        if not token:
            self.client.get("/")
            self.client.get("/login")
            with self.client.session_transaction() as signed_session:
                token = signed_session.get("csrf_token")
        form = {"csrf_token": token, **(data or {})}
        response = self.client.post(path, data=form, follow_redirects=follow)
        match = re.search(r'name="review_token" value="([^"]+)"', response.get_data(as_text=True)) if "/edit" in path else None
        if match:
            form["review_token"] = match[1]
            return self.client.post(path, data=form, follow_redirects=follow)
        return response

    def login(self, user="admin", password="SchoolDemo2026!"):
        return self.post("/login", {"username": user, "password": password}, follow=True)

    def record(self, sql, *params):
        with self.app.app_context():
            return get_db().execute(sql, params).fetchone()

    def contains(self, response, text):
        self.assertIn(text, response.get_data(as_text=True))

    def valid_student(self, **changes):
        return dict(
            student_no="TEST001", name="测试同学", gender="未填写", enrolled_on="2026-09-01",
            class_id=1,
        ) | changes

    def valid_class(self, **changes):
        return dict(
            class_no="TEST26", name="测试班级", major="软件工程", grade="2026", advisor="示例老师"
        ) | changes

    def test_01_login_roles_logout_and_password_hash(self):
        self.contains(self.login(), "学生档案")
        stored = self.record("SELECT password_hash FROM users WHERE username = 'admin'")[0]
        self.assertTrue(stored.startswith("scrypt:"))
        self.assertNotIn("SchoolDemo2026!", stored)
        self.assertEqual(self.post("/logout").status_code, 302)
        self.contains(self.login("teacher"), "查看分配给你的班级")
        self.post("/logout")
        self.contains(self.login("student"), "我的档案")

    def test_02_invalid_and_disabled_account(self):
        response = self.login(password="incorrect")
        self.assertEqual(response.status_code, 401)
        self.contains(response, "账号或密码错误")
        with self.app.app_context():
            db = get_db()
            db.execute("UPDATE users SET active=0 WHERE username='admin'")
            db.commit()
        self.assertEqual(self.login().status_code, 401)

    def test_03_create_and_edit_student_persists(self):
        self.login()
        response = self.post("/students/new", self.valid_student(), follow=True)
        self.contains(response, "学生档案已保存")
        student_id = self.record("SELECT id FROM students WHERE student_no='TEST001'")[0]
        response = self.post(f"/students/{student_id}/edit", self.valid_student(name="姓名已改", class_id=2, revision=0), follow=True)
        self.contains(response, "姓名已改")
        with create_app(self.config).app_context():
            row = get_db().execute("SELECT name, class_id FROM students WHERE id=?", (student_id,)).fetchone()
            self.assertEqual(tuple(row), ("姓名已改", 2))

    def test_04_duplicate_student_no(self):
        self.login()
        response = self.post("/students/new", self.valid_student(student_no="20260001"))
        self.assertEqual(response.status_code, 400)
        self.contains(response, "学号已存在")
        self.assertEqual(self.record("SELECT count(*) FROM students")[0], 14)

    def test_05_search_by_name_number_class_and_paginate(self):
        self.login()
        self.contains(self.client.get("/students/"), "第 1 / 2 页")
        page_2 = self.client.get("/students/?page=2").get_data(as_text=True)
        self.assertIn("第 2 / 2 页", page_2)
        for q in ("沈亦航", "20260001"):
            response = self.client.get("/students/", query_string={"q": q, "class_id": 1})
            self.contains(response, "沈亦航")
            self.assertNotIn("林若岚", response.get_data(as_text=True))
        self.contains(self.client.get("/students/?class_id=2&q=20260001"), "没有符合查询条件")

    def test_06_student_own_data_and_contact(self):
        self.contains(self.login("student"), "沈亦航")
        self.assertEqual(self.client.get("/students/2").status_code, 403)
        self.assertEqual(self.post("/students/1/edit", self.valid_student()).status_code, 403)
        self.contains(self.post("/students/me/contact", {"email": "new@example.test"}, follow=True), "new@example.test")
        self.assertEqual(self.record("SELECT email FROM students WHERE id=2")[0], "student2@example.test")

    def test_07_invalid_fields_and_missing_active_class(self):
        self.login()
        response = self.post("/students/new", self.valid_student(enrolled_on="2026-02-30", class_id=999, email="bad"))
        self.assertEqual(response.status_code, 400)
        for text in ("入学日期", "启用班级", "邮箱格式"):
            self.contains(response, text)
        self.assertIsNone(self.record("SELECT id FROM students WHERE student_no='TEST001'"))

    def test_08_class_counts_match_active_students(self):
        self.login()
        self.assertIsNotNone(re.search(r'/students/\?class_id=1">8</a>', self.client.get("/classrooms/").get_data(as_text=True)))
        self.post("/students/1/deactivate")
        self.assertIsNotNone(re.search(r'/students/\?class_id=1">7</a>', self.client.get("/classrooms/").get_data(as_text=True)))

    def test_09_create_filter_edit_and_validate_classroom(self):
        self.login()
        self.contains(self.post("/classrooms/new", self.valid_class(), follow=True), "测试班级")
        class_id = self.record("SELECT id FROM classrooms WHERE class_no='TEST26'")[0]
        response = self.post(f"/classrooms/{class_id}/edit", self.valid_class(name="改名后的班级"), follow=True)
        self.contains(response, "改名后的班级")
        self.contains(self.client.get("/classrooms/?q=TEST26"), "改名后的班级")
        self.contains(self.post("/classrooms/new", self.valid_class()), "班级编号已存在")
        self.contains(self.post("/classrooms/new", self.valid_class(grade="22")), "四位入学年份")

    def test_10_class_deactivation_preserves_students_and_restart(self):
        self.login()
        self.post("/classrooms/1/deactivate")
        self.assertNotIn("SE2601", self.client.get("/classrooms/").get_data(as_text=True))
        self.contains(self.client.get("/classrooms/?status=inactive"), "SE2601")
        detail = self.client.get("/students/1")
        self.contains(detail, "软件工程 2601")
        self.contains(detail, "所属班级已停用，当前档案仍保留原班级归属")
        rejected = self.post("/students/new", self.valid_student())
        self.assertEqual(rejected.status_code, 400)
        self.contains(rejected, "请选择一个启用班级")
        self.assertIsNone(self.record("SELECT id FROM students WHERE student_no='TEST001'"))
        before = tuple(self.record("SELECT student_no, name, class_id FROM students WHERE id=9"))
        transfer = self.post("/students/9/edit", self.valid_student(
            student_no=before[0], name=before[1], revision=0, class_id=1,
        ))
        self.assertEqual(transfer.status_code, 400)
        self.contains(transfer, "请选择一个启用班级")
        self.assertEqual(tuple(self.record("SELECT student_no, name, class_id FROM students WHERE id=9")), before)
        self.assertEqual(self.record("SELECT count(*) FROM audit_log WHERE action='修改学生'")[0], 0)
        self.assertEqual(self.record("SELECT count(*) FROM student_transfers")[0], 0)
        self.assertEqual(self.record("SELECT class_id FROM students WHERE id=1")[0], 1)
        with create_app(self.config).app_context():
            seed_demo()
            self.assertEqual(get_db().execute("SELECT active FROM classrooms WHERE id=1").fetchone()[0], 0)
            with self.assertRaises(sqlite3.IntegrityError):
                get_db().execute("DELETE FROM classrooms WHERE id=1")

    def test_11_student_deactivate_is_logical(self):
        self.login()
        self.post("/students/1/deactivate")
        self.assertNotIn("沈亦航", self.client.get("/students/?q=20260001").get_data(as_text=True))
        self.contains(self.client.get("/students/?status=inactive&q=20260001"), "沈亦航")
        self.assertEqual(self.record("SELECT active FROM students WHERE id=1")[0], 0)
        self.post("/logout")
        self.assertEqual(self.login("student").status_code, 401)

    def test_12_teacher_scoped_read_only(self):
        self.login("teacher")
        self.contains(self.client.get("/students/1"), "沈亦航")
        self.assertNotIn("student1@example.test", self.client.get("/students/1").get_data(as_text=True))
        self.assertEqual(self.client.get("/students/9").status_code, 403)
        self.contains(self.client.get("/students/?class_id=2"), "没有符合查询条件")
        self.assertEqual(self.post("/students/1/deactivate").status_code, 403)
        self.assertEqual(self.client.get("/classrooms/").status_code, 403)

    def test_13_unauthenticated_and_csrf(self):
        response = self.client.get("/students/")
        self.assertEqual((response.status_code, response.location), (302, "/login"))
        self.login()
        self.assertEqual(self.client.post("/students/1/deactivate").status_code, 400)
        self.assertEqual(self.record("SELECT active FROM students WHERE id=1")[0], 1)

    def test_14_stale_student_form_preserves_new_class_and_audit(self):
        self.login()
        self.contains(self.client.get("/students/1/edit"), 'name="revision" value="0"')
        data = self.valid_student(student_no="20260001", revision=0)
        self.assertEqual(self.post("/students/1/edit", data | {"class_id": 2, "name": "已转班"}).status_code, 302)
        invalid = self.post("/students/1/edit", data | {"name": ""})
        self.assertEqual(invalid.status_code, 400)
        self.contains(invalid, 'name="revision" value="0"')
        stale = self.post("/students/1/edit", data | {"name": "旧表单"})
        self.assertEqual((stale.status_code, stale.location), (303, "/students/1"))
        self.contains(self.client.get(stale.location), "学生档案已有更新")
        self.assertEqual(tuple(self.record("SELECT name, class_id FROM students WHERE id=1")), ("已转班", 2))
        self.assertEqual(self.record("SELECT count(*) FROM audit_log WHERE action='修改学生'")[0], 1)
        self.assertEqual(
            tuple(self.record("SELECT from_class_id, to_class_id FROM student_transfers WHERE student_id=1")),
            (1, 2),
        )
        self.assertEqual(self.record("SELECT count(*) FROM student_transfers WHERE student_id=1")[0], 1)
        self.contains(self.client.get("/students/1/edit"), 'name="revision" value="1"')

    def test_15_class_status_action_reopens_target_record(self):
        self.login()
        self.assertEqual(self.post("/classrooms/new", self.valid_class(class_no="SE26010")).status_code, 302)
        search = self.client.get("/classrooms/?q=SE2601")
        self.contains(search, "SE2601")
        self.contains(search, "SE26010")
        for action, notice in (("deactivate", "班级已停用"), ("restore", "班级已启用")):
            response = self.post(f"/classrooms/1/{action}")
            self.assertEqual(response.location, "/classrooms/?focus=1")
            target = self.client.get(response.location)
            self.contains(target, notice)
            self.contains(target, "SE2601")
            self.contains(target, "共 <strong>1</strong> 个班级")
            self.assertNotIn("SE26010", target.get_data(as_text=True))
        self.assertEqual(self.record("SELECT count(*) FROM audit_log WHERE target='1' AND action IN ('停用班级','恢复班级')")[0], 2)

    def test_16_stale_edit_in_same_class_preserves_student_contact(self):
        self.login()
        self.contains(self.client.get("/students/1/edit"), 'name="revision" value="0"')
        self.post("/logout")
        self.login("student")
        self.assertEqual(self.post("/students/me/contact", {"email": "fresh@example.test"}).status_code, 302)
        self.post("/logout")
        self.login()
        baseline = self.record("SELECT name, email, class_id, revision FROM students WHERE id=1")
        self.assertEqual(tuple(baseline)[1:], ("fresh@example.test", 1, 1))
        data = self.valid_student(student_no="20260001", email="old@example.test")
        self.assertEqual(self.post("/students/1/edit", data).status_code, 303)
        self.assertEqual(self.post("/students/1/edit", data | {"revision": 0}).status_code, 303)
        self.assertEqual(tuple(self.record("SELECT name, email, class_id, revision FROM students WHERE id=1")), tuple(baseline))
        self.assertEqual(self.record("SELECT count(*) FROM audit_log WHERE action='修改学生'")[0], 0)
        self.assertEqual(self.post("/students/1/edit", data | {"revision": 1, "email": "fresh@example.test"}).status_code, 302)

    def test_17_class_create_and_rename_open_exact_record(self):
        self.login()
        created = self.post("/classrooms/new", self.valid_class(class_no="SE26010"))
        row_id = self.record("SELECT id FROM classrooms WHERE class_no='SE26010'")[0]
        self.assertEqual(created.location, f"/classrooms/?focus={row_id}")
        self.post("/classrooms/new", self.valid_class(class_no="NEW26010"))
        edited = self.post(f"/classrooms/{row_id}/edit", self.valid_class(class_no="NEW2601"))
        self.assertEqual(edited.location, created.location)
        visible = self.client.get(edited.location)
        self.contains(visible, "NEW2601")
        self.contains(visible, "共 <strong>1</strong> 个班级")
        self.assertNotIn("NEW26010", visible.get_data(as_text=True))


    def test_18_practice_restarts_with_fresh_isolated_demo(self):
        paths = []

        def exercise(app, *, host, port):
            self.assertEqual((host, port), ("127.0.0.1", 5042))
            paths.append(app.config["DATABASE"])
            self.assertNotEqual(paths[-1], self.config["DATABASE"])
            client = app.test_client()
            login = client.get("/login")
            self.contains(login, "答辩练习模式")
            self.assertIn("student_practice_session=", login.headers.get("Set-Cookie", ""))
            with client.session_transaction() as session:
                token = session["csrf_token"]
            old_login = client.post("/login", data={
                "username": "admin", "password": "SchoolDemo2026!", "csrf_token": token,
            }, follow_redirects=True)
            self.assertEqual(old_login.status_code, 401)
            with app.app_context():
                db = get_db()
                admin = db.execute("SELECT username, password_hash FROM users WHERE role='admin'").fetchone()
                self.assertEqual(tuple(admin), (DEMO_ADMIN_USERNAME, DEMO_ADMIN_PASSWORD_HASH))
                self.assertEqual(db.execute("SELECT count(*) FROM students").fetchone()[0], 14)
                self.assertEqual(db.execute("SELECT name FROM students WHERE id=1").fetchone()[0], "沈亦航")
                with db:
                    db.execute("UPDATE students SET name='练习时修改的姓名' WHERE id=1")

        with (
            patch("sys.argv", ["start.py", "--practice"]),
            patch("flask.Flask.run", autospec=True, side_effect=exercise),
            patch("start.backup_if_due"),
        ):
            main()
            self.assertFalse(paths[0].exists())
            main()
            self.assertFalse(paths[1].exists())
        self.assertNotEqual(paths[0], paths[1])
        self.assertEqual(self.record("SELECT name FROM students WHERE id=1")[0], "沈亦航")


    def test_19_class_detail_follows_roster_and_preserves_both_transfer_views(self):
        with self.app.app_context():
            seed_academics()
        self.login()
        self.contains(self.client.get("/classrooms/"), 'href="/classrooms/1"')
        before = self.client.get("/classrooms/1")
        self.contains(before, "软件工程导论")
        self.contains(before, "沈亦航")
        self.contains(before, "8 人")
        revision = self.record("SELECT revision FROM students WHERE id=1")[0]
        response = self.post("/students/1/edit", self.valid_student(
            student_no="20260001", name="沈亦航", class_id=2, revision=revision,
        ), follow=True)
        self.contains(response, 'href="/classrooms/2"')
        for class_id, direction, count in ((1, "转出", 7), (2, "转入", 5)):
            detail = self.client.get(f"/classrooms/{class_id}")
            self.contains(detail, f"{count} 人")
            self.contains(detail, f"<td>{direction}</td>")
            self.contains(detail, "沈亦航")
        former = self.client.get("/classrooms/1").get_data(as_text=True)
        self.assertNotIn("20260001", former.split('id="roster"', 1)[1].split("</section>", 1)[0])
        self.assertEqual(self.client.get("/classrooms/999").status_code, 404)

    def test_20_class_detail_permission_pagination_and_empty_state(self):
        with self.app.app_context():
            seed_academics()
        self.assertEqual(self.client.get("/classrooms/1").status_code, 302)
        for role in ("teacher", "student"):
            self.login(role)
            self.assertEqual(self.client.get("/classrooms/1").status_code, 403)
            self.post("/logout")
        self.login()
        for i in range(8):
            self.assertEqual(self.post("/students/new", self.valid_student(
                student_no=f"Z-ROSTER-{i}", name=f"名单测试 {i}",
            )).status_code, 302)
        first = self.client.get("/classrooms/1")
        self.contains(first, "第 1 / 2 页")
        self.contains(first, 'href="/classrooms/1?page=2#roster"')
        second = self.client.get("/classrooms/1?page=99")
        self.contains(second, "第 2 / 2 页")
        self.contains(second, "Z-ROSTER-7")
        self.assertEqual(self.post("/classrooms/1/deactivate").status_code, 302)
        halted = self.client.get("/classrooms/1")
        self.contains(halted, "已停用")
        self.contains(halted, "<td>暂停</td>")
        self.contains(halted, "16 人")
        self.assertEqual(self.post("/classrooms/new", self.valid_class()).status_code, 302)
        empty_id = self.record("SELECT id FROM classrooms WHERE class_no='TEST26'")[0]
        empty = self.client.get(f"/classrooms/{empty_id}")
        for label in ("还没有学生档案", "还没有关联开课", "还没有转班记录"):
            self.contains(empty, label)


    def test_21_class_transfer_history_filters_pages_and_keeps_snapshots(self):
        self.login()
        for move in range(32):
            result = self.post("/students/1/edit", self.valid_student(
                student_no="20260001", name="沈亦航", class_id=2 if move % 2 == 0 else 1, revision=move,
            ))
            self.assertEqual(result.status_code, 302)
        detail = self.client.get("/classrooms/1")
        self.contains(detail, "查看全部转班记录")
        with self.app.app_context():
            db = get_db()
            with db:
                db.execute("UPDATE classrooms SET name='新班名' WHERE id=1")
        page = self.client.get("/classrooms/1/transfers?q=20260001&direction=out")
        self.contains(page, "共 <strong>16</strong> 条")
        self.contains(page, "第 1 / 2 页")
        self.contains(page, "软件工程 2601（SE2601）")
        self.contains(page, "新班名")
        content = page.get_data(as_text=True)
        self.assertEqual(content.count("<td>转出</td>"), 15)
        self.assertNotIn("<td>转入</td>", content)
        second = self.client.get("/classrooms/1/transfers?q=20260001&direction=out&page=2")
        self.assertEqual(second.get_data(as_text=True).count("<td>转出</td>"), 1)
        self.contains(self.client.get("/classrooms/2/transfers?direction=in&q=沈亦航"), "共 <strong>16</strong> 条")
        self.contains(self.client.get("/classrooms/3/transfers"), "没有符合条件的转班记录")

    def test_22_class_transfer_history_permissions_and_inactive_class(self):
        path = "/classrooms/1/transfers"
        self.assertEqual(self.client.get(path).status_code, 302)
        for role in ("teacher", "student"):
            self.login(role)
            self.assertEqual(self.client.get(path).status_code, 403)
            self.post("/logout")
        self.login()
        self.assertEqual(self.client.get(path+"?direction=unknown").status_code, 400)
        self.assertEqual(self.client.get("/classrooms/999/transfers").status_code, 404)
        self.assertEqual(self.post("/students/1/edit", self.valid_student(
            student_no="20260001", name="沈亦航", class_id=2, revision=0,
        )).status_code, 302)
        self.assertEqual(self.post("/classrooms/1/deactivate").status_code, 302)
        self.contains(self.client.get(path), "<td>转出</td>")


if __name__ == "__main__":
    unittest.main(verbosity=2)
