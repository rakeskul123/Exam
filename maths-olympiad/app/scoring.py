"""Grading, attempt submission and the leaderboard."""
from datetime import timedelta

from . import clock, config, db


def _mcq_score(conn, attempt_id: int, exam) -> int:
    rows = conn.execute(
        "SELECT q.marks, q.correct, a.choice FROM questions q "
        "LEFT JOIN answers a ON a.question_id = q.id AND a.attempt_id = ? WHERE q.exam_id = ?",
        (attempt_id, exam["id"]),
    ).fetchall()
    score = 0
    for row in rows:
        if row["choice"] is None:
            continue
        score += row["marks"] if row["choice"] == row["correct"] else -exam["negative_marking"]
    return max(score, 0)


def submit_attempt(attempt_id: int) -> None:
    """Grade the saved answers and lock the attempt. Safe to call twice."""
    with db.transaction() as conn:
        att = conn.execute("SELECT * FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if not att or att["submitted_at"]:
            return
        exam = conn.execute(
            "SELECT e.* FROM exams e JOIN registrations r ON r.exam_id = e.id WHERE r.id = ?", (att["registration_id"],)
        ).fetchone()
        submitted_at = min(clock.now_str(), att["deadline"])  # a late finalisation counts as "at the buzzer"
        conn.execute(
            "UPDATE attempts SET submitted_at = ?, mcq_score = ? WHERE id = ? AND submitted_at IS NULL",
            (submitted_at, _mcq_score(conn, attempt_id, exam), attempt_id),
        )


def finalize_expired(exam_id: int | None = None) -> None:
    """Auto-submit attempts whose time ran out without the student pressing submit."""
    cutoff = clock.to_str(clock.utcnow() - timedelta(seconds=config.ANSWER_GRACE_SEC))
    sql = "SELECT a.id FROM attempts a JOIN registrations r ON r.id = a.registration_id WHERE a.submitted_at IS NULL AND a.deadline < ?"
    args: list = [cutoff]
    if exam_id is not None:
        sql, args = sql + " AND r.exam_id = ?", args + [exam_id]
    for row in db.query(sql, args):
        submit_attempt(row["id"])


def leaderboard(exam) -> list[dict]:
    """Submitted attempts ranked by total (MCQ + written). Ties share a rank (1,2,2,4)."""
    max_total = db.one("SELECT COALESCE(SUM(marks),0) AS m FROM questions WHERE exam_id=?", (exam["id"],))["m"] + exam["written_max"]
    rows = db.query(
        "SELECT u.name, u.grade, u.school, r.id AS reg_id, a.mcq_score, s.written_score, s.checked_at "
        "FROM attempts a JOIN registrations r ON r.id = a.registration_id JOIN users u ON u.id = r.user_id "
        "LEFT JOIN sheets s ON s.registration_id = r.id WHERE r.exam_id = ? AND a.submitted_at IS NOT NULL",
        (exam["id"],),
    )
    board = [dict(r) | {"total": r["mcq_score"] + (r["written_score"] or 0)} for r in rows]
    board.sort(key=lambda r: (-r["total"], r["name"].lower()))
    for i, row in enumerate(board):
        row["rank"] = board[i - 1]["rank"] if i and board[i - 1]["total"] == row["total"] else i + 1
        row["percent"] = round(100 * row["total"] / max_total, 1) if max_total else 0.0
    return board
