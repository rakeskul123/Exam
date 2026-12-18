"""Small DSL so tests read like a user's journey."""
import re
from datetime import timedelta

from fastapi.testclient import TestClient

from app import clock, db, seed
from app.main import app

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
CSV_5 = "text,a,b,c,d,correct,marks\n" + "\n".join(f"Q{i}?,1,2,3,4,{'ABCD'[i % 4]},4" for i in range(5))


class Site:
    def __init__(self):
        self.client = TestClient(app)

    def token(self) -> str:
        page = self.client.get("/login").text
        return re.search(r'"X-CSRF-Token": "([^"]+)"', page).group(1)

    def post(self, url, files=None, headers=None, follow=True, **data):
        data["csrf"] = self.token()
        return self.client.post(url, data=data, files=files, headers=headers, follow_redirects=follow)

    def get(self, url, follow=True):
        return self.client.get(url, follow_redirects=follow)

    def signup(self, email="kid@example.com", grade=8, name="Test Kid"):
        return self.post("/register", name=name, email=email, password="correct-horse", grade=grade, school="Test School")

    def login(self, email, password="correct-horse"):
        return self.post("/login", email=email, password=password)


def new_student(email="kid@example.com", grade=8, name="Test Kid") -> Site:
    site = Site()
    assert site.signup(email, grade, name).status_code == 200
    return site


def new_admin() -> Site:
    seed.create_admin("boss@example.com", "correct-horse")
    site = Site()
    assert site.login("boss@example.com").url.path == "/admin"
    return site


def local_input(delta: timedelta) -> str:
    return clock.to_local_input(clock.to_str(clock.utcnow() + delta))


def make_exam(admin: Site, *, published=True, with_questions=True, **overrides) -> int:
    form = dict(title="Test Olympiad", description="desc", grade_min=6, grade_max=10, fee=199, duration_min=30,
                negative_marking=1, written_max=20, starts_at=local_input(timedelta(hours=-1)),
                ends_at=local_input(timedelta(days=7)))
    form.update(overrides)
    if published:
        form["published"] = "on"
    resp = admin.post("/admin/exams/new", **form)
    assert resp.status_code == 200, resp.text
    exam_id = db.one("SELECT MAX(id) AS i FROM exams")["i"]
    if with_questions:
        resp = admin.post(f"/admin/exams/{exam_id}/questions/import", files={"csv_file": ("q.csv", CSV_5.encode(), "text/csv")})
        assert "Imported 5 questions" in resp.text
    return exam_id


def register_and_pay(student: Site, exam_id: int, outcome="success"):
    resp = student.post(f"/exams/{exam_id}/register")
    if resp.url.path.startswith("/pay/"):
        resp = student.post(f"{resp.url.path}/complete", outcome=outcome)
    return resp


def start_exam(student: Site, exam_id: int) -> int:
    student.post(f"/exams/{exam_id}/start")
    return db.one("SELECT id FROM attempts ORDER BY id DESC")["id"]


def answer(student: Site, attempt_id: int, question_id: int, choice: str):
    return student.client.post(f"/attempts/{attempt_id}/answer", data={"question_id": question_id, "choice": choice},
                               headers={"X-CSRF-Token": student.token()})


def question_ids(exam_id: int) -> list[int]:
    return [r["id"] for r in db.query("SELECT id FROM questions WHERE exam_id = ? ORDER BY position", (exam_id,))]
