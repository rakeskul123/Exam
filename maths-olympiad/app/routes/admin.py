"""Admin area: exams, questions, answer-sheet checking, publishing results."""
import csv
import io

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile

from .. import clock, db, exams, scoring, security, uploads
from ..web import flash, redirect, render

router = APIRouter(prefix="/admin", dependencies=[Depends(security.require_admin)])


# --- dashboard ----------------------------------------------------------------------------------------------
@router.get("")
def admin_home(request: Request):
    rows = db.query(
        "SELECT e.*, "
        "(SELECT COUNT(*) FROM registrations r WHERE r.exam_id = e.id AND r.status = 'paid') AS paid, "
        "(SELECT COUNT(*) FROM attempts a JOIN registrations r ON r.id = a.registration_id WHERE r.exam_id = e.id AND a.submitted_at IS NOT NULL) AS submitted, "
        "(SELECT COUNT(*) FROM sheets s JOIN registrations r ON r.id = s.registration_id WHERE r.exam_id = e.id AND s.checked_at IS NULL) AS to_check "
        "FROM exams e ORDER BY e.starts_at DESC")
    return render(request, "admin/home.html", exams=rows, phase=exams.phase)


# --- create / edit exam -------------------------------------------------------------------------------------
INT_FIELDS = {"grade_min": "Lowest grade", "grade_max": "Highest grade", "fee": "Fee", "duration_min": "Duration",
              "negative_marking": "Negative marking", "written_max": "Written marks"}


def _read_exam_form(form) -> tuple[dict, list[str]]:
    errors: list[str] = []
    data: dict = {"title": str(form.get("title", "")).strip(), "description": str(form.get("description", "")).strip(),
                  "published": 1 if form.get("published") else 0}
    if not data["title"]:
        errors.append("Title is required.")
    for key, label in INT_FIELDS.items():
        try:
            data[key] = int(str(form.get(key, "")).strip())
            if data[key] < 0:
                raise ValueError
        except ValueError:
            errors.append(f"{label} must be a whole number, 0 or more.")
    for key, label in (("starts_at", "Start"), ("ends_at", "End")):
        try:
            data[key] = clock.from_local_input(str(form.get(key, "")))
        except ValueError:
            errors.append(f"{label} date and time is required.")
    if not errors:
        if not 1 <= data["grade_min"] <= data["grade_max"] <= 12:
            errors.append("Grades must satisfy 1 <= lowest <= highest <= 12.")
        if data["ends_at"] <= data["starts_at"]:
            errors.append("The exam window must end after it starts.")
        if not 5 <= data["duration_min"] <= 480:
            errors.append("Duration must be between 5 and 480 minutes.")
    return data, errors


def _form_view(raw) -> dict:
    """Strings for re-populating the HTML form."""
    return {k: ("" if v is None else str(v)) for k, v in raw.items() if not hasattr(v, "read")}


def _exam_to_form(exam) -> dict:
    view = _form_view(dict(exam))
    view["starts_at"], view["ends_at"] = clock.to_local_input(exam["starts_at"]), clock.to_local_input(exam["ends_at"])
    return view


@router.get("/exams/new")
def new_exam_form(request: Request):
    defaults = {"grade_min": "1", "grade_max": "12", "fee": "199", "duration_min": "60", "negative_marking": "1", "written_max": "0"}
    return render(request, "admin/exam_form.html", exam=None, form=defaults, errors=[])


@router.get("/exams/{exam_id}/edit")
def edit_exam_form(request: Request, exam_id: int):
    exam = exams.get_exam(exam_id, students_view=False)
    return render(request, "admin/exam_form.html", exam=exam, form=_exam_to_form(exam), errors=[])


async def _save_exam(request: Request, exam_id: int | None):
    form = await request.form()
    data, errors = _read_exam_form(form)
    paper = form.get("paper")
    stored = None
    if isinstance(paper, UploadFile) and paper.filename:
        if not paper.filename.lower().endswith(".pdf"):
            errors.append("The question paper must be a PDF.")
        elif not errors:
            try:
                stored = await uploads.save_upload(paper)
            except uploads.UploadError as err:
                errors.append(str(err))
    existing = exams.get_exam(exam_id, students_view=False) if exam_id else None
    if errors:
        return render(request, "admin/exam_form.html", 400, exam=existing, form=_form_view(dict(form)), errors=errors)
    columns = ["title", "description", "grade_min", "grade_max", "fee", "starts_at", "ends_at", "duration_min",
               "negative_marking", "written_max", "published"]
    values = [data[c] for c in columns]
    if stored:
        columns += ["paper_file", "paper_name"]
        values += list(stored)
    if existing:
        db.execute(f"UPDATE exams SET {', '.join(c + ' = ?' for c in columns)} WHERE id = ?", (*values, exam_id))
        if stored:
            uploads.delete_upload(existing["paper_file"])
    else:
        exam_id = db.execute(f"INSERT INTO exams ({', '.join(columns)}, created_at) VALUES ({', '.join('?' * (len(columns) + 1))})",
                             (*values, clock.now_str()))
    flash(request, "Exam saved.", "success")
    return redirect(f"/admin/exams/{exam_id}")


@router.post("/exams/new")
async def create_exam(request: Request):
    return await _save_exam(request, None)


@router.post("/exams/{exam_id}/edit")
async def update_exam(request: Request, exam_id: int):
    return await _save_exam(request, exam_id)


# --- manage one exam ----------------------------------------------------------------------------------------
@router.get("/exams/{exam_id}")
def manage_exam(request: Request, exam_id: int):
    exam = exams.get_exam(exam_id, students_view=False)
    scoring.finalize_expired(exam_id)
    people = db.query(
        "SELECT r.id AS reg_id, r.status, u.name, u.email, u.grade, a.submitted_at, a.mcq_score, "
        "s.id AS sheet_id, s.uploaded_at, s.checked_at, s.written_score "
        "FROM registrations r JOIN users u ON u.id = r.user_id LEFT JOIN attempts a ON a.registration_id = r.id "
        "LEFT JOIN sheets s ON s.registration_id = r.id WHERE r.exam_id = ? ORDER BY u.name", (exam_id,))
    unchecked = sum(1 for p in people if p["sheet_id"] and not p["checked_at"])
    return render(request, "admin/exam.html", exam=exam, phase=exams.phase(exam), questions=exams.questions(exam_id),
                  people=people, unchecked=unchecked, max_marks=exams.max_marks(exam))


def _next_position(exam_id: int) -> int:
    return db.one("SELECT COALESCE(MAX(position), 0) + 1 AS n FROM questions WHERE exam_id = ?", (exam_id,))["n"]


def _insert_question(conn, exam_id: int, position: int, q: dict) -> None:
    conn.execute("INSERT INTO questions (exam_id, position, text, opt_a, opt_b, opt_c, opt_d, correct, marks) VALUES (?,?,?,?,?,?,?,?,?)",
                 (exam_id, position, q["text"], q["a"], q["b"], q["c"], q["d"], q["correct"], q["marks"]))


def _clean_question(raw: dict) -> dict | str:
    """Return a clean question dict, or an error string."""
    q = {k: str(raw.get(k, "")).strip() for k in ("text", "a", "b", "c", "d")}
    q["correct"] = str(raw.get("correct", "")).strip().upper()
    if not all(q[k] for k in ("text", "a", "b", "c", "d")):
        return "question text and all four options are required"
    if q["correct"] not in ("A", "B", "C", "D"):
        return "correct answer must be A, B, C or D"
    try:
        q["marks"] = int(str(raw.get("marks") or 4).strip())
        if q["marks"] < 1:
            raise ValueError
    except ValueError:
        return "marks must be a positive whole number"
    return q


@router.post("/exams/{exam_id}/questions")
def add_question(request: Request, exam_id: int, text: str = Form(""), a: str = Form(""), b: str = Form(""), c: str = Form(""),
                 d: str = Form(""), correct: str = Form(""), marks: str = Form("4")):
    exams.get_exam(exam_id, students_view=False)
    q = _clean_question(dict(text=text, a=a, b=b, c=c, d=d, correct=correct, marks=marks))
    if isinstance(q, str):
        flash(request, f"Question not added: {q}.", "error")
    else:
        with db.transaction() as conn:
            _insert_question(conn, exam_id, _next_position(exam_id), q)
        flash(request, "Question added.", "success")
    return redirect(f"/admin/exams/{exam_id}#questions")


@router.post("/exams/{exam_id}/questions/import")
async def import_questions(request: Request, exam_id: int, csv_file: UploadFile):
    exams.get_exam(exam_id, students_view=False)
    try:
        text = (await csv_file.read(1_000_000)).decode("utf-8-sig")
    except UnicodeDecodeError:
        flash(request, "The CSV must be UTF-8 encoded.", "error")
        return redirect(f"/admin/exams/{exam_id}#questions")
    rows, problems = [], []
    for n, raw in enumerate(csv.DictReader(io.StringIO(text)), start=2):
        q = _clean_question({(k or "").strip().lower(): v for k, v in raw.items()})
        (problems.append(f"row {n}: {q}") if isinstance(q, str) else rows.append(q))
    if not rows and not problems:
        problems.append("no rows found (expected header: text,a,b,c,d,correct,marks)")
    if problems or len(rows) > 500:
        flash(request, "Nothing imported. " + "; ".join(problems[:5] or ["max 500 questions per file"]), "error")
    else:
        with db.transaction() as conn:  # all-or-nothing
            start = _next_position(exam_id)
            for i, q in enumerate(rows):
                _insert_question(conn, exam_id, start + i, q)
        flash(request, f"Imported {len(rows)} questions.", "success")
    return redirect(f"/admin/exams/{exam_id}#questions")


@router.post("/exams/{exam_id}/questions/{question_id}/delete")
def delete_question(request: Request, exam_id: int, question_id: int):
    exam = exams.get_exam(exam_id, students_view=False)
    if db.one("SELECT 1 FROM attempts a JOIN registrations r ON r.id = a.registration_id WHERE r.exam_id = ?", (exam["id"],)):
        flash(request, "Students have already started this exam; questions are locked.", "error")
    else:
        db.execute("DELETE FROM questions WHERE id = ? AND exam_id = ?", (question_id, exam_id))
        flash(request, "Question deleted.", "success")
    return redirect(f"/admin/exams/{exam_id}#questions")


# --- checking answer sheets ---------------------------------------------------------------------------------
def _sheet_or_404(sheet_id: int):
    sheet = db.one(
        "SELECT s.*, u.name AS student, u.grade, r.exam_id, e.title, e.written_max FROM sheets s "
        "JOIN registrations r ON r.id = s.registration_id JOIN users u ON u.id = r.user_id JOIN exams e ON e.id = r.exam_id WHERE s.id = ?",
        (sheet_id,))
    if not sheet:
        raise HTTPException(404, "Sheet not found.")
    return sheet


@router.get("/sheets/{sheet_id}")
def check_sheet_form(request: Request, sheet_id: int):
    return render(request, "admin/check.html", sheet=_sheet_or_404(sheet_id), error=None)


@router.post("/sheets/{sheet_id}")
def check_sheet(request: Request, sheet_id: int, written_score: str = Form(""), feedback: str = Form(""),
                admin=Depends(security.require_admin)):
    sheet = _sheet_or_404(sheet_id)
    try:
        score = int(written_score)
        if not 0 <= score <= sheet["written_max"]:
            raise ValueError
    except ValueError:
        return render(request, "admin/check.html", 400, sheet=sheet, error=f"Marks must be a whole number from 0 to {sheet['written_max']}.")
    exam = db.one("SELECT results_published FROM exams WHERE id = ?", (sheet["exam_id"],))
    if exam["results_published"]:
        flash(request, "Results are published. Unpublish them before changing marks.", "error")
        return redirect(f"/admin/exams/{sheet['exam_id']}")
    db.execute("UPDATE sheets SET written_score = ?, feedback = ?, checked_at = ?, checked_by = ? WHERE id = ?",
               (score, feedback.strip()[:1000], clock.now_str(), admin["id"], sheet_id))
    flash(request, f"Saved {score}/{sheet['written_max']} for {sheet['student']}.", "success")
    return redirect(f"/admin/exams/{sheet['exam_id']}#checking")


# --- results ------------------------------------------------------------------------------------------------
@router.post("/exams/{exam_id}/results")
def set_results(request: Request, exam_id: int, action: str = Form("publish")):
    exam = exams.get_exam(exam_id, students_view=False)
    scoring.finalize_expired(exam_id)
    if action == "unpublish":
        db.execute("UPDATE exams SET results_published = 0 WHERE id = ?", (exam_id,))
        flash(request, "Results hidden from students.", "info")
    elif exams.phase(exam) != "closed":
        flash(request, "The exam window is still open or hasn't started. Publish after it closes.", "error")
    elif db.one("SELECT 1 FROM sheets s JOIN registrations r ON r.id = s.registration_id WHERE r.exam_id = ? AND s.checked_at IS NULL", (exam_id,)):
        flash(request, "Some uploaded answer sheets are still unchecked. Check them all first.", "error")
    else:
        db.execute("UPDATE exams SET results_published = 1 WHERE id = ?", (exam_id,))
        flash(request, "Results published. Students can now see their scores and ranks.", "success")
    return redirect(f"/admin/exams/{exam_id}")


@router.get("/exams/{exam_id}/leaderboard")
def leaderboard(request: Request, exam_id: int):
    exam = exams.get_exam(exam_id, students_view=False)
    scoring.finalize_expired(exam_id)
    return render(request, "admin/leaderboard.html", exam=exam, board=scoring.leaderboard(exam), max_marks=exams.max_marks(exam))
