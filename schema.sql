CREATE TABLE IF NOT EXISTS classrooms (
    id INTEGER PRIMARY KEY,
    class_no TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    major TEXT NOT NULL,
    grade INTEGER NOT NULL CHECK (grade BETWEEN 2000 AND 2100),
    advisor TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS students (
    id INTEGER PRIMARY KEY,
    student_no TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    gender TEXT NOT NULL CHECK (gender IN ('男', '女', '未填写')),
    birthday TEXT,
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    enrolled_on TEXT NOT NULL,
    class_id INTEGER NOT NULL REFERENCES classrooms(id) ON DELETE RESTRICT,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin', 'teacher', 'student')),
    student_id INTEGER UNIQUE REFERENCES students(id) ON DELETE RESTRICT,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    CHECK ((role = 'student' AND student_id IS NOT NULL)
        OR (role != 'student' AND student_id IS NULL))
);

CREATE TABLE IF NOT EXISTS teacher_classrooms (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    class_id INTEGER NOT NULL REFERENCES classrooms(id) ON DELETE RESTRICT,
    PRIMARY KEY (user_id, class_id)
);

CREATE INDEX IF NOT EXISTS idx_students_class_active ON students (class_id, active);

CREATE TABLE IF NOT EXISTS student_transfers (
    id INTEGER PRIMARY KEY,
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE RESTRICT,
    from_class_id INTEGER NOT NULL REFERENCES classrooms(id) ON DELETE RESTRICT,
    to_class_id INTEGER NOT NULL REFERENCES classrooms(id) ON DELETE RESTRICT,
    from_class_no TEXT NOT NULL,
    from_class_name TEXT NOT NULL,
    to_class_no TEXT NOT NULL,
    to_class_name TEXT NOT NULL,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (from_class_id <> to_class_id)
);

CREATE INDEX IF NOT EXISTS idx_student_transfers_history ON student_transfers (student_id, id DESC);


CREATE TRIGGER IF NOT EXISTS student_insert_active_class
BEFORE INSERT ON students
WHEN NOT EXISTS (SELECT 1 FROM classrooms WHERE id = NEW.class_id AND active = 1)
BEGIN
    SELECT RAISE(ABORT, 'class_inactive');
END;

CREATE TRIGGER IF NOT EXISTS student_transfer_active_class
BEFORE UPDATE OF class_id ON students
WHEN NEW.class_id <> OLD.class_id
    AND NOT EXISTS (SELECT 1 FROM classrooms WHERE id = NEW.class_id AND active = 1)
BEGIN
    SELECT RAISE(ABORT, 'class_inactive');
END;
