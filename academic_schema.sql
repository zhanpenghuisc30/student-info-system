CREATE TABLE IF NOT EXISTS teacher_profiles (
    id INTEGER PRIMARY KEY,
    teacher_no TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name TEXT NOT NULL,
    department TEXT NOT NULL,
    phone TEXT NOT NULL DEFAULT '',
    user_id INTEGER UNIQUE REFERENCES users(id) ON DELETE RESTRICT,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS courses (
    id INTEGER PRIMARY KEY,
    course_no TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name TEXT NOT NULL,
    credit REAL NOT NULL CHECK (credit > 0 AND credit <= 30),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS offerings (
    id INTEGER PRIMARY KEY,
    course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE RESTRICT,
    teacher_id INTEGER NOT NULL REFERENCES teacher_profiles(id) ON DELETE RESTRICT,
    term TEXT NOT NULL CHECK (term GLOB '[1-2][0-9][0-9][0-9]-[12]'),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    UNIQUE (course_id, term)
);

CREATE TABLE IF NOT EXISTS offering_classrooms (
    offering_id INTEGER NOT NULL REFERENCES offerings(id) ON DELETE RESTRICT,
    class_id INTEGER NOT NULL REFERENCES classrooms(id) ON DELETE RESTRICT,
    PRIMARY KEY (offering_id, class_id)
);

CREATE TABLE IF NOT EXISTS scores (
    id INTEGER PRIMARY KEY,
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE RESTRICT,
    offering_id INTEGER NOT NULL REFERENCES offerings(id) ON DELETE RESTRICT,
    class_id INTEGER NOT NULL REFERENCES classrooms(id) ON DELETE RESTRICT,
    exam_type TEXT NOT NULL CHECK (exam_type IN ('常规', '补考', '重修')),
    score REAL NOT NULL CHECK (score BETWEEN 0 AND 100),
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (student_id, offering_id, exam_type)
);

CREATE TABLE IF NOT EXISTS classroom_advisors (
    class_id INTEGER PRIMARY KEY REFERENCES classrooms(id) ON DELETE RESTRICT,
    teacher_id INTEGER NOT NULL REFERENCES teacher_profiles(id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL,
    occurred_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS app_flags (
    name TEXT PRIMARY KEY
);

CREATE INDEX IF NOT EXISTS idx_offering_teacher_term ON offerings (teacher_id, term);
CREATE INDEX IF NOT EXISTS idx_score_offering_class ON scores (offering_id, class_id);
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_log (action, id);


CREATE TABLE IF NOT EXISTS user_session_revisions (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL CHECK (revision > 0)
);

CREATE TRIGGER IF NOT EXISTS revoke_disabled_user_sessions
AFTER UPDATE OF active ON users
WHEN OLD.active=1 AND NEW.active=0
BEGIN
    INSERT INTO user_session_revisions VALUES (NEW.id, 1)
    ON CONFLICT (user_id) DO UPDATE SET revision=revision+1;
END;

CREATE TRIGGER IF NOT EXISTS revoke_disabled_student_sessions
AFTER UPDATE OF active ON students
WHEN OLD.active=1 AND NEW.active=0
BEGIN
    INSERT INTO user_session_revisions (user_id, revision)
    SELECT id, 1 FROM users WHERE student_id=NEW.id
    ON CONFLICT (user_id) DO UPDATE SET revision=revision+1;
END;

CREATE TABLE IF NOT EXISTS grade_batches (
    id INTEGER PRIMARY KEY,
    offering_id INTEGER NOT NULL REFERENCES offerings(id) ON DELETE RESTRICT,
    class_id INTEGER NOT NULL REFERENCES classrooms(id) ON DELETE RESTRICT,
    exam_type TEXT NOT NULL CHECK (exam_type IN ('常规', '补考', '重修')),
    actor_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS grade_batch_items (
    batch_id INTEGER NOT NULL REFERENCES grade_batches(id) ON DELETE RESTRICT,
    score_id INTEGER NOT NULL UNIQUE REFERENCES scores(id) ON DELETE RESTRICT,
    recorded_score REAL NOT NULL CHECK (recorded_score BETWEEN 0 AND 100),
    PRIMARY KEY (batch_id, score_id)
);

CREATE INDEX IF NOT EXISTS idx_batch_offering ON grade_batches (offering_id, id);
