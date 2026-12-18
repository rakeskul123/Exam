"""Student journey: browse -> register -> pay -> take exam -> upload sheet -> result."""
import sqlite3
from datetime import timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, Response

from .. import clock, config, db, exams, payments, scoring, security, uploads
from ..web import flash, redirect, render

router = APIRouter()
student = Depends(security.require_student)


# --- browse ----------------------------------------------------------------------------------------------
@router.get("/exams")
def exam_list(request: Request):
    user = security.current_user(request)
    rows = db.query("SELECT * FROM exams WHERE published = 1 ORDER BY starts_at DESC")
    mine = {r["exam_id"]: r["status"] for r in db.query("SELECT exam_id, status FROM registrations WHERE user_id = ?", (user["id"],))} if user else {}
    return render(request, "exams.html", exams=rows, mine=mine, phase=exams.phase)


@router.get("/exams/{exam_id}")
def exam_detail(request: Request, exam_id: int):
    user = security.current_user(request)
    exam = exams.get_exam(exam_id, students_view=not (user and user["role"] == "admin"))
    reg = exams.registration(user["id"], exam_id) if user else None
    can_paper = bool(user) and exams.can_download_paper(exam, user, reg)
    n_questions = db.one("SELECT COUNT(*) AS n FROM questions WHERE exam_id = ?", (exam_id,))["n"]
    eligible = bool(user) and user["role"] == "student" and exam["grade_min"] <= (user["grade"] or 0) <= exam["grade_max"]
    return render(request, "exam_detail.html", exam=exam, reg=reg, phase=exams.phase(exam), can_paper=can_paper,
                  n_questions=n_questions, eligible=eligible)


@router.get("/exams/{exam_id}/paper")
def download_paper(request: Request, exam_id: int, user=Depends(security.require_user)):
    exam = exams.get_exam(exam_id, students_view=user["role"] != "admin")
    if not exams.can_download_paper(exam, user, exams.registration(user["id"], exam_id)):
        raise HTTPException(403, "The question paper is not available to you right now.")
    return uploads.file_response(exam["paper_file"], exam["paper_name"] or "question-paper.pdf")


# --- register + pay ---------------------------------------------------------------------------------------
@router.post("/exams/{exam_id}/register")
def register_for_exam(request: Request, exam_id: int, user=student):
    exam = exams.get_exam(exam_id)
    if not exam["grade_min"] <= (user["grade"] or 0) <= exam["grade_max"]:
        flash(request, f"This exam is for grades {exam['grade_min']}–{exam['grade_max']}.", "error")
        return redirect(f"/exams/{exam_id}")
    if exams.phase(exam) == "closed":
        flash(request, "Registration is closed: this exam has finished.", "error")
        return redirect(f"/exams/{exam_id}")
    with db.transaction() as conn:
        reg = conn.execute("SELECT * FROM registrations WHERE user_id = ? AND exam_id = ?", (user["id"], exam_id)).fetchone()
        if not reg:
            status = "paid" if exam["fee"] == 0 else "pending"
            cur = conn.execute("INSERT INTO registrations (user_id, exam_id, status, created_at) VALUES (?,?,?,?)",
                               (user["id"], exam_id, status, clock.now_str()))
            reg = {"id": cur.lastrowid, "status": status}
        if reg["status"] == "paid":
            flash(request, "You are registered for this exam.", "success")
            return redirect("/dashboard")
        payment_id = payments.start_payment(conn, reg["id"], exam["fee"])
    return redirect(f"/pay/{payment_id}")


@router.get("/dashboard")
def dashboard(request: Request, user=Depends(security.require_user)):
    if user["role"] == "admin":
        return redirect("/admin")
    scoring.finalize_expired()
    items = []
    for reg in db.query("SELECT * FROM registrations WHERE user_id = ? ORDER BY created_at DESC", (user["id"],)):
        exam = db.one("SELECT * FROM exams WHERE id = ?", (reg["exam_id"],))
        items.append({
            "reg": reg, "exam": exam, "phase": exams.phase(exam), "attempt": exams.attempt_for(reg["id"]),
            "sheet": db.one("SELECT * FROM sheets WHERE registration_id = ?", (reg["id"],)),
            "payment": db.one("SELECT * FROM payments WHERE registration_id = ? ORDER BY id DESC", (reg["id"],)),
            "upload_open": exams.upload_window_open(exam),
        })
    return render(request, "dashboard.html", items=items)


# --- take the exam ----------------------------------------------------------------------------------------
def _exam_and_reg(request: Request, exam_id: int, user):
    exam = exams.get_exam(exam_id)
    return exam, exams.paid_registration_or_403(user, exam_id)


@router.get("/exams/{exam_id}/take")
def take_exam(request: Request, exam_id: int, user=student):
    exam, reg = _exam_and_reg(request, exam_id, user)
    scoring.finalize_expired(exam_id)
    attempt = exams.attempt_for(reg["id"])
    if attempt and attempt["submitted_at"]:
        flash(request, "You have already submitted this exam.", "info")
        return redirect("/dashboard")
    questions = exams.questions(exam_id)
    if not attempt:
        if exams.phase(exam) != "open":
            flash(request, "This exam is not open right now.", "error")
            return redirect(f"/exams/{exam_id}")
        return render(request, "take.html", exam=exam, attempt=None, questions=questions, saved={}, deadline=None)
    saved = {a["question_id"]: a["choice"] for a in db.query("SELECT * FROM answers WHERE attempt_id = ?", (attempt["id"],))}
    return render(request, "take.html", exam=exam, attempt=attempt, questions=questions, saved=saved,
                  deadline=attempt["deadline"] + "Z", server_now=clock.now_str() + "Z")


@router.post("/exams/{exam_id}/start")
def start_exam(request: Request, exam_id: int, user=student):
    exam, reg = _exam_and_reg(request, exam_id, user)
    if exams.phase(exam) != "open":
        flash(request, "This exam is not open right now.", "error")
        return redirect(f"/exams/{exam_id}")
    if not exams.questions(exam_id):
        flash(request, "This exam has no questions yet. Please contact the organisers.", "error")
        return redirect(f"/exams/{exam_id}")
    now = clock.utcnow()
    deadline = min(clock.plus_minutes(now, exam["duration_min"]), clock.parse(exam["ends_at"]))
    try:
        db.execute("INSERT INTO attempts (registration_id, started_at, deadline) VALUES (?,?,?)",
                   (reg["id"], clock.to_str(now), clock.to_str(deadline)))
    except sqlite3.IntegrityError:  # UNIQUE(registration_id): double-click / second tab -> continue the same attempt
        pass
    return redirect(f"/exams/{exam_id}/take")


def _save_answer(attempt_id: int, exam_id: int, question_id: int, choice: str) -> bool:
    if choice not in ("A", "B", "C", "D"):
        return False
    if not db.one("SELECT 1 FROM questions WHERE id = ? AND exam_id = ?", (question_id, exam_id)):
        return False
    db.execute("INSERT INTO answers (attempt_id, question_id, choice) VALUES (?,?,?) "
               "ON CONFLICT(attempt_id, question_id) DO UPDATE SET choice = excluded.choice", (attempt_id, question_id, choice))
    return True


def _live_attempt_or_404(attempt_id: int, user):
    att = db.one("SELECT a.*, r.exam_id, r.user_id FROM attempts a JOIN registrations r ON r.id = a.registration_id WHERE a.id = ?", (attempt_id,))
    if not att or att["user_id"] != user["id"]:
        raise HTTPException(404, "Attempt not found.")
    return att


def _accepting_answers(att) -> bool:
    limit = clock.parse(att["deadline"]) + timedelta(seconds=config.ANSWER_GRACE_SEC)
    return att["submitted_at"] is None and clock.utcnow() <= limit


@router.post("/attempts/{attempt_id}/answer", response_class=HTMLResponse)
def autosave_answer(attempt_id: int, question_id: int = Form(...), choice: str = Form(...), user=student):
    att = _live_attempt_or_404(attempt_id, user)
    if not _accepting_answers(att):
        return HTMLResponse("Time is up", status_code=409)
    return HTMLResponse("Saved " if _save_answer(attempt_id, att["exam_id"], question_id, choice) else "Not saved", status_code=200)


@router.post("/attempts/{attempt_id}/submit")
async def submit_exam(request: Request, attempt_id: int, user=student):
    att = _live_attempt_or_404(attempt_id, user)
    if _accepting_answers(att):  # the form also carries every answer, so no-JS browsers still work
        form = await request.form()
        for key, value in form.items():
            if key.startswith("q_") and key[2:].isdigit():
                _save_answer(attempt_id, att["exam_id"], int(key[2:]), str(value))
    scoring.submit_attempt(attempt_id)
    flash(request, "Exam submitted. Good luck!", "success")
    return redirect("/dashboard")


# --- written section: upload answer sheet -------------------------------------------------------------------
@router.get("/exams/{exam_id}/upload")
def upload_form(request: Request, exam_id: int, user=student):
    exam, reg = _exam_and_reg(request, exam_id, user)
    if not exam["written_max"]:
        raise HTTPException(404, "This exam has no written section.")
    return render(request, "upload.html", exam=exam, sheet=db.one("SELECT * FROM sheets WHERE registration_id = ?", (reg["id"],)),
                  open=exams.upload_window_open(exam), max_mb=config.MAX_UPLOAD_MB)


@router.post("/exams/{exam_id}/upload")
async def upload_sheet(request: Request, exam_id: int, sheet: UploadFile, user=student):
    exam, reg = _exam_and_reg(request, exam_id, user)
    if not exam["written_max"] or not exams.upload_window_open(exam):
        flash(request, "Uploads are not open for this exam.", "error")
        return redirect("/dashboard")
    old = db.one("SELECT * FROM sheets WHERE registration_id = ?", (reg["id"],))
    if old and old["checked_at"]:
        flash(request, "Your sheet has already been checked and can't be replaced.", "error")
        return redirect("/dashboard")
    try:
        stored, original = await uploads.save_upload(sheet)
    except uploads.UploadError as err:
        flash(request, str(err), "error")
        return redirect(f"/exams/{exam_id}/upload")
    db.execute("INSERT INTO sheets (registration_id, stored_file, original_name, uploaded_at) VALUES (?,?,?,?) "
               "ON CONFLICT(registration_id) DO UPDATE SET stored_file=excluded.stored_file, original_name=excluded.original_name, "
               "uploaded_at=excluded.uploaded_at", (reg["id"], stored, original, clock.now_str()))
    if old:
        uploads.delete_upload(old["stored_file"])
    flash(request, "Answer sheet uploaded. You can replace it until the upload window closes.", "success")
    return redirect("/dashboard")


@router.get("/sheets/{sheet_id}/file")
def sheet_file(sheet_id: int, user=Depends(security.require_user)):
    sheet = db.one("SELECT s.*, r.user_id FROM sheets s JOIN registrations r ON r.id = s.registration_id WHERE s.id = ?", (sheet_id,))
    if not sheet or (user["role"] != "admin" and sheet["user_id"] != user["id"]):
        raise HTTPException(404, "File not found.")
    return uploads.file_response(sheet["stored_file"], sheet["original_name"])


# --- result -----------------------------------------------------------------------------------------------
@router.get("/exams/{exam_id}/result")
def result(request: Request, exam_id: int, user=student):
    exam, reg = _exam_and_reg(request, exam_id, user)
    scoring.finalize_expired(exam_id)
    attempt = exams.attempt_for(reg["id"])
    if not attempt or not attempt["submitted_at"]:
        flash(request, "You haven't taken this exam, so there is no result.", "info")
        return redirect("/dashboard")
    if not exam["results_published"]:
        return render(request, "result.html", exam=exam, row=None, board_size=0)
    board = scoring.leaderboard(exam)
    row = next((r for r in board if r["reg_id"] == reg["id"]), None)
    sheet = db.one("SELECT * FROM sheets WHERE registration_id = ?", (reg["id"],))
    return render(request, "result.html", exam=exam, row=row, board_size=len(board), max_total=exams.max_marks(exam), sheet=sheet)
