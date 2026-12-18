from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from app import create_app
from academic_seed import seed_academics
from db import get_db, seed_demo

with TemporaryDirectory() as folder:
    app = create_app({"TESTING": True, "DATABASE": Path(folder) / "bench.sqlite3"})
    with app.app_context():
        seed_demo()
        seed_academics()
        db = get_db()
        with db:
            db.executemany(
                "INSERT INTO students (student_no, name, gender, enrolled_on, class_id) "
                "VALUES (?, ?, '未填写', '2026-09-01', 1)",
                [(f'P{i:04}', f'模拟学生{i:04}') for i in range(986)]
            )
            db.execute(
                "INSERT INTO scores (student_id, offering_id, class_id, exam_type, score) "
                "SELECT id,1,1,'常规',80 FROM students WHERE student_no LIKE 'P%'"
            )
    client = app.test_client()
    client.get("/login")
    with client.session_transaction() as session:
        token = session["csrf_token"]
    client.post("/login", data={"csrf_token": token, "username": "admin", "password": "SchoolDemo2026!"})
    for route in ("/students/?q=模拟&class_id=1&page=10", "/grades/?offering_id=1", "/statistics/?term=2026-1"):
        values = []
        for _ in range(5):
            start = perf_counter()
            response = client.get(route)
            assert response.status_code == 200
            values.append((perf_counter() - start) * 1000)
        print(route, f"max={max(values):.1f} ms")
        assert max(values) < 3000

