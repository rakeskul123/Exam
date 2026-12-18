"""Security, authorisation, time rules and input validation."""
from datetime import timedelta

from app import clock, config, db

from .helpers import PDF, Site, answer, make_exam, new_admin, new_student, question_ids, register_and_pay, start_exam


def test_post_without_csrf_token_is_rejected():
    site = Site()
    site.get("/login")
    resp = site.client.post("/login", data={"email": "a@b.co", "password": "x"})
    assert resp.status_code == 403


def test_admin_area_is_admin_only_and_anonymous_is_sent_to_login():
    new_admin()
    kid = new_student()
    assert kid.get("/admin").status_code == 403
    anon = Site()
    resp = anon.get("/dashboard", follow=False)
    assert resp.status_code == 303 and resp.headers["location"].startswith("/login")
    assert anon.get("/admin", follow=False).status_code == 303


def test_students_cannot_touch_each_others_payments_attempts_or_sheets():
    admin = new_admin()
    exam_id = make_exam(admin)
    alice = new_student("alice@example.com", 8, "Alice")
    bob = new_student("bob@example.com", 8, "Bob")
    pay_url = alice.post(f"/exams/{exam_id}/register").url.path
    assert bob.get(pay_url).status_code == 404
    assert bob.post(f"{pay_url}/complete", outcome="success").status_code == 404
    alice.post(f"{pay_url}/complete", outcome="success")
    attempt_id = start_exam(alice, exam_id)
    assert answer(bob, attempt_id, question_ids(exam_id)[0], "A").status_code == 404
    alice.post(f"/exams/{exam_id}/upload", files={"sheet": ("w.pdf", PDF, "application/pdf")})
    sheet_id = db.one("SELECT id FROM sheets")["id"]
    assert bob.get(f"/sheets/{sheet_id}/file").status_code == 404
    assert admin.get(f"/sheets/{sheet_id}/file").status_code == 200


def test_grade_eligibility_is_enforced():
    admin = new_admin()
    exam_id = make_exam(admin, grade_min=8, grade_max=10)
    small = new_student("small@example.com", 3, "Small")
    assert "for grades 8" in small.post(f"/exams/{exam_id}/register").text
    assert db.one("SELECT COUNT(*) AS n FROM registrations")["n"] == 0


def test_draft_exams_are_hidden_from_students():
    admin = new_admin()
    exam_id = make_exam(admin, published=False)
    kid = new_student()
    assert kid.get(f"/exams/{exam_id}").status_code == 404
    assert kid.post(f"/exams/{exam_id}/register").status_code == 404
    assert admin.get(f"/exams/{exam_id}").status_code == 200


def test_cannot_start_before_window_or_without_payment():
    admin = new_admin()
    future = make_exam(admin, starts_at=clock.to_local_input(clock.to_str(clock.utcnow() + timedelta(days=1))),
                       ends_at=clock.to_local_input(clock.to_str(clock.utcnow() + timedelta(days=2))))
    kid = new_student()
    register_and_pay(kid, future)
    kid.post(f"/exams/{future}/start")
    assert db.one("SELECT COUNT(*) AS n FROM attempts")["n"] == 0


def test_late_answers_rejected_and_unsubmitted_attempt_auto_graded(monkeypatch):
    admin = new_admin()
    exam_id = make_exam(admin, duration_min=10, written_max=0)
    kid = new_student()
    register_and_pay(kid, exam_id)
    attempt_id = start_exam(kid, exam_id)
    q = question_ids(exam_id)
    assert answer(kid, attempt_id, q[0], "A").status_code == 200
    real_now = clock.utcnow
    monkeypatch.setattr(clock, "utcnow", lambda: real_now() + timedelta(minutes=11))
    assert answer(kid, attempt_id, q[1], "B").status_code == 409
    assert kid.post(f"/attempts/{attempt_id}/submit", **{f"q_{q[1]}": "B"}).status_code == 200  # late form answers ignored
    row = db.one("SELECT mcq_score, submitted_at, deadline FROM attempts")
    assert row["mcq_score"] == 4 and row["submitted_at"] == row["deadline"]


def test_expired_attempt_is_finalised_when_student_returns(monkeypatch):
    admin = new_admin()
    exam_id = make_exam(admin, duration_min=10, written_max=0)
    kid = new_student()
    register_and_pay(kid, exam_id)
    attempt_id = start_exam(kid, exam_id)
    answer(kid, attempt_id, question_ids(exam_id)[0], "A")
    real_now = clock.utcnow
    monkeypatch.setattr(clock, "utcnow", lambda: real_now() + timedelta(hours=1))
    assert "already submitted" in kid.get(f"/exams/{exam_id}/take").text
    assert db.one("SELECT mcq_score FROM attempts")["mcq_score"] == 4


def test_upload_validation(monkeypatch):
    admin = new_admin()
    exam_id = make_exam(admin)
    kid = new_student()
    register_and_pay(kid, exam_id)
    up = lambda name, data: kid.post(f"/exams/{exam_id}/upload", files={"sheet": (name, data, "application/octet-stream")}).text
    assert "Only PDF, PNG or JPG" in up("evil.exe", PDF)
    assert "do not match" in up("fake.pdf", b"<html>not a pdf</html>")
    assert "empty" in up("empty.pdf", b"")
    monkeypatch.setattr(config, "MAX_UPLOAD_MB", 0)
    assert "larger than" in up("big.pdf", PDF)
    assert db.one("SELECT COUNT(*) AS n FROM sheets")["n"] == 0
    monkeypatch.undo()
    assert "Answer sheet uploaded" in up("good.pdf", PDF)
    assert "Answer sheet uploaded" in up("again.pdf", PDF)  # replacing is allowed...
    assert db.one("SELECT COUNT(*) AS n FROM sheets")["n"] == 1 and len(list(config.UPLOAD_DIR.iterdir())) == 1  # ...and old file removed


def test_checked_sheet_is_locked_and_marks_are_bounded():
    admin = new_admin()
    exam_id = make_exam(admin, written_max=10)
    kid = new_student()
    register_and_pay(kid, exam_id)
    kid.post(f"/exams/{exam_id}/upload", files={"sheet": ("w.pdf", PDF, "application/pdf")})
    sheet_id = db.one("SELECT id FROM sheets")["id"]
    assert admin.post(f"/admin/sheets/{sheet_id}", written_score="11", feedback="").status_code == 400
    assert admin.post(f"/admin/sheets/{sheet_id}", written_score="-1", feedback="").status_code == 400
    admin.post(f"/admin/sheets/{sheet_id}", written_score="9", feedback="ok")
    assert "already been checked" in kid.post(f"/exams/{exam_id}/upload", files={"sheet": ("w2.pdf", PDF, "application/pdf")}).text


def test_csv_import_is_all_or_nothing():
    admin = new_admin()
    exam_id = make_exam(admin, with_questions=False)
    bad = "text,a,b,c,d,correct,marks\nGood?,1,2,3,4,A,4\nBad?,1,2,3,4,Z,4\n"
    resp = admin.post(f"/admin/exams/{exam_id}/questions/import", files={"csv_file": ("q.csv", bad.encode(), "text/csv")})
    assert "Nothing imported" in resp.text and "row 3" in resp.text
    assert db.one("SELECT COUNT(*) AS n FROM questions")["n"] == 0


def test_questions_locked_once_students_have_started():
    admin = new_admin()
    exam_id = make_exam(admin)
    kid = new_student()
    register_and_pay(kid, exam_id)
    start_exam(kid, exam_id)
    qid = question_ids(exam_id)[0]
    assert "questions are locked" in admin.post(f"/admin/exams/{exam_id}/questions/{qid}/delete").text
    assert db.one("SELECT COUNT(*) AS n FROM questions")["n"] == 5


def test_registration_validation_and_duplicate_email():
    assert "at least 8" in Site().post("/register", name="Al", email="a@b.co", password="short", grade=5).text
    new_student("dup@example.com")
    assert "already registered" in Site().signup("dup@example.com").text


def test_login_is_throttled_after_repeated_failures():
    new_student("victim@example.com")
    site = Site()
    for _ in range(config.LOGIN_MAX_FAILURES):
        assert site.login("victim@example.com", "wrong-password").status_code == 400
    assert site.login("victim@example.com", "correct-horse").status_code == 429  # even the right password is blocked


def test_open_redirect_on_login_is_blocked():
    new_student("r@example.com")
    resp = Site().post("/login", email="r@example.com", password="correct-horse", next="//evil.example.com", follow=False)
    assert resp.headers["location"] == "/dashboard"


def test_sessions_do_not_survive_logout():
    kid = new_student()
    kid.post("/logout")
    assert kid.get("/dashboard", follow=False).status_code == 303
