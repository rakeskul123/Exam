"""Exam lookups and the rules about *when* things are allowed."""
from fastapi import HTTPException

from . import clock, config, db


def get_exam(exam_id: int, *, students_view: bool = True):
    """Students only see published exams; admins pass students_view=False to see drafts too."""
    exam = db.one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam or (students_view and not exam["published"]):
        raise HTTPException(404, "Exam not found.")
    return exam


def phase(exam) -> str:
    now = clock.now_str()  # ISO strings sort chronologically
    if now < exam["starts_at"]:
        return "upcoming"
    return "open" if now <= exam["ends_at"] else "closed"


def upload_window_open(exam) -> bool:
    now = clock.utcnow()
    last = clock.plus_minutes(clock.parse(exam["ends_at"]), config.UPLOAD_GRACE_MIN)
    return clock.parse(exam["starts_at"]) <= now <= last


def questions(exam_id: int):
    return db.query("SELECT * FROM questions WHERE exam_id = ? ORDER BY position, id", (exam_id,))


def max_marks(exam) -> int:
    row = db.one("SELECT COALESCE(SUM(marks), 0) AS m FROM questions WHERE exam_id = ?", (exam["id"],))
    return row["m"] + exam["written_max"]


def registration(user_id: int, exam_id: int):
    return db.one("SELECT * FROM registrations WHERE user_id = ? AND exam_id = ?", (user_id, exam_id))


def paid_registration_or_403(user, exam_id: int):
    reg = registration(user["id"], exam_id)
    if not reg or reg["status"] != "paid":
        raise HTTPException(403, "You need a paid registration for this exam.")
    return reg


def attempt_for(registration_id: int):
    return db.one("SELECT * FROM attempts WHERE registration_id = ?", (registration_id,))


def can_download_paper(exam, user, reg) -> bool:
    if not exam["paper_file"]:
        return False
    if user["role"] == "admin":
        return True
    if phase(exam) == "closed":
        return True  # past papers are public to signed-in users
    return bool(reg and reg["status"] == "paid" and phase(exam) == "open")
