"""SQLite access. Plain sqlite3 + parameterised SQL: small app, no ORM needed (YAGNI)."""
import sqlite3
from contextlib import closing, contextmanager

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, name TEXT NOT NULL, password_hash TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'student' CHECK (role IN ('student','admin')),
  grade INTEGER, school TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS exams (
  id INTEGER PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
  grade_min INTEGER NOT NULL, grade_max INTEGER NOT NULL, fee INTEGER NOT NULL DEFAULT 0,
  starts_at TEXT NOT NULL, ends_at TEXT NOT NULL, duration_min INTEGER NOT NULL,
  negative_marking INTEGER NOT NULL DEFAULT 0, written_max INTEGER NOT NULL DEFAULT 0,
  paper_file TEXT, paper_name TEXT, published INTEGER NOT NULL DEFAULT 0,
  results_published INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS questions (
  id INTEGER PRIMARY KEY, exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
  position INTEGER NOT NULL, text TEXT NOT NULL,
  opt_a TEXT NOT NULL, opt_b TEXT NOT NULL, opt_c TEXT NOT NULL, opt_d TEXT NOT NULL,
  correct TEXT NOT NULL CHECK (correct IN ('A','B','C','D')), marks INTEGER NOT NULL DEFAULT 4
);
CREATE TABLE IF NOT EXISTS registrations (
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
  exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','paid')),
  created_at TEXT NOT NULL, UNIQUE (user_id, exam_id)
);
CREATE TABLE IF NOT EXISTS payments (
  id INTEGER PRIMARY KEY, registration_id INTEGER NOT NULL REFERENCES registrations(id) ON DELETE CASCADE,
  amount INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'created' CHECK (status IN ('created','paid','failed')),
  provider TEXT NOT NULL, provider_ref TEXT, created_at TEXT NOT NULL, paid_at TEXT
);
CREATE TABLE IF NOT EXISTS attempts (
  id INTEGER PRIMARY KEY, registration_id INTEGER NOT NULL UNIQUE REFERENCES registrations(id) ON DELETE CASCADE,
  started_at TEXT NOT NULL, deadline TEXT NOT NULL, submitted_at TEXT, mcq_score INTEGER
);
CREATE TABLE IF NOT EXISTS answers (
  attempt_id INTEGER NOT NULL REFERENCES attempts(id) ON DELETE CASCADE,
  question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
  choice TEXT NOT NULL CHECK (choice IN ('A','B','C','D')), PRIMARY KEY (attempt_id, question_id)
);
CREATE TABLE IF NOT EXISTS sheets (
  id INTEGER PRIMARY KEY, registration_id INTEGER NOT NULL UNIQUE REFERENCES registrations(id) ON DELETE CASCADE,
  stored_file TEXT NOT NULL, original_name TEXT NOT NULL, uploaded_at TEXT NOT NULL,
  written_score INTEGER, feedback TEXT, checked_at TEXT, checked_by INTEGER REFERENCES users(id)
);
"""


def connect() -> sqlite3.Connection:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _add_column_if_missing(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    """Tiny forward-only migration helper (table/column names are constants, never user input)."""
    if column not in {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def init_db() -> None:
    with closing(connect()) as conn:
        conn.executescript(SCHEMA)
        _add_column_if_missing(conn, "payments", "provider_payment_id", "TEXT")
        # one gateway payment can settle at most one of our payments (replay defence)
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_payments_gateway_payment "
                     "ON payments(provider, provider_payment_id) WHERE provider_payment_id IS NOT NULL")
        conn.execute("CREATE INDEX IF NOT EXISTS ix_payments_ref ON payments(provider, provider_ref)")
        conn.commit()


def query(sql: str, args=()) -> list[sqlite3.Row]:
    with closing(connect()) as conn:
        return conn.execute(sql, args).fetchall()


def one(sql: str, args=()) -> sqlite3.Row | None:
    with closing(connect()) as conn:
        return conn.execute(sql, args).fetchone()


def execute(sql: str, args=()) -> int:
    with closing(connect()) as conn, conn:
        return conn.execute(sql, args).lastrowid


@contextmanager
def transaction():
    """Several statements, all-or-nothing."""
    with closing(connect()) as conn, conn:
        yield conn
