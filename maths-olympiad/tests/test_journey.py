"""The happy path, end to end, through the real HTTP routes."""
from app import db

from .helpers import PDF, answer, make_exam, new_admin, new_student, question_ids, register_and_pay, start_exam


def test_full_journey_register_pay_exam_upload_check_results():
    admin = new_admin()
    exam_id = make_exam(admin)
    kid = new_student()

    # register + pay
    resp = kid.post(f"/exams/{exam_id}/register")
    assert resp.url.path.startswith("/pay/") and "TEST MODE" in resp.text
    assert kid.get(f"/exams/{exam_id}/take").status_code == 403, "cannot sit the exam before paying"
    resp = kid.post(f"{resp.url.path}/complete", outcome="success")
    assert "You are registered" in resp.text

    # exam: A, B right; C wrong (-1); D unanswered  => 4 + 4 - 1 = 7
    attempt_id = start_exam(kid, exam_id)
    q = question_ids(exam_id)
    assert answer(kid, attempt_id, q[0], "A").status_code == 200
    assert answer(kid, attempt_id, q[1], "B").status_code == 200
    assert answer(kid, attempt_id, q[2], "A").status_code == 200
    assert answer(kid, attempt_id, q[1], "B").status_code == 200  # re-answering is an upsert, not a duplicate
    assert db.one("SELECT COUNT(*) AS n FROM answers")["n"] == 3
    resp = kid.post(f"/attempts/{attempt_id}/submit")
    assert "Exam submitted" in resp.text
    assert db.one("SELECT mcq_score FROM attempts")["mcq_score"] == 7
    assert "already submitted" in kid.get(f"/exams/{exam_id}/take").text

    # result hidden until published
    assert "Results will appear here" in kid.get(f"/exams/{exam_id}/result").text

    # upload written sheet, admin checks it
    assert "Answer sheet uploaded" in kid.post(f"/exams/{exam_id}/upload", files={"sheet": ("work.pdf", PDF, "application/pdf")}).text
    sheet_id = db.one("SELECT id FROM sheets")["id"]
    assert kid.get(f"/sheets/{sheet_id}/file").content == PDF

    resp = admin.post(f"/admin/exams/{exam_id}/results", action="publish")
    assert "still unchecked" in resp.text or "window is still open" in resp.text
    assert admin.post(f"/admin/sheets/{sheet_id}", written_score="15", feedback="Neat working").status_code == 200
    assert db.one("SELECT written_score FROM sheets")["written_score"] == 15

    # exam window is still open in this test, so publishing must be refused until it closes
    db.execute("UPDATE exams SET starts_at = '2020-01-01T00:00:00', ends_at = '2020-01-02T00:00:00'")
    assert "Results published" in admin.post(f"/admin/exams/{exam_id}/results", action="publish").text

    resp = kid.get(f"/exams/{exam_id}/result")
    assert "22" in resp.text and "/ 40" in resp.text and "Neat working" in resp.text
    assert "1</span>" in resp.text or "Rank" in resp.text
    assert "Test Kid" in admin.get(f"/admin/exams/{exam_id}/leaderboard").text


def test_failed_payment_can_be_retried():
    admin = new_admin()
    exam_id = make_exam(admin)
    kid = new_student()
    resp = register_and_pay(kid, exam_id, outcome="fail")
    assert "Payment failed" in resp.text and "Complete payment" in resp.text
    assert db.one("SELECT status FROM registrations")["status"] == "pending"
    resp = register_and_pay(kid, exam_id)  # retry reuses/creates an open payment
    assert db.one("SELECT status FROM registrations")["status"] == "paid"


def test_free_exam_registers_without_payment():
    admin = new_admin()
    exam_id = make_exam(admin, fee=0)
    kid = new_student()
    assert "You are registered" in kid.post(f"/exams/{exam_id}/register").text
    assert db.one("SELECT COUNT(*) AS n FROM payments")["n"] == 0


def test_double_payment_confirmation_is_idempotent():
    admin = new_admin()
    exam_id = make_exam(admin)
    kid = new_student()
    resp = kid.post(f"/exams/{exam_id}/register")
    pay_url = resp.url.path
    kid.post(f"{pay_url}/complete", outcome="success")
    kid.post(f"{pay_url}/complete", outcome="fail")  # must not flip a paid payment to failed
    assert db.one("SELECT status FROM payments")["status"] == "paid"


def test_ties_share_a_rank():
    admin = new_admin()
    exam_id = make_exam(admin, written_max=0)
    q = question_ids(exam_id)
    kids = [new_student(f"k{i}@example.com", 8, f"Kid {i}") for i in range(3)]
    for i, kid in enumerate(kids):
        register_and_pay(kid, exam_id)
        attempt_id = start_exam(kid, exam_id)
        answer(kid, attempt_id, q[0], "A")                 # everyone gets Q0 right
        if i == 0:
            answer(kid, attempt_id, q[1], "B")             # kid 0 gets one more right
        kid.post(f"/attempts/{attempt_id}/submit")
    from app import exams, scoring
    board = scoring.leaderboard(exams.get_exam(exam_id))
    assert [r["rank"] for r in board] == [1, 2, 2]
