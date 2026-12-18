"""Public pages: home, sign-up, login, logout."""
import re
import sqlite3

from fastapi import APIRouter, Form, Request

from .. import clock, config, db, exams, security
from ..web import flash, redirect, render

router = APIRouter()
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _safe_next(target: str) -> str:
    return target if target.startswith("/") and not target.startswith("//") else "/dashboard"


def _home_for(user) -> str:
    return "/admin" if user["role"] == "admin" else "/dashboard"


@router.get("/")
def home(request: Request):
    upcoming = db.query("SELECT * FROM exams WHERE published = 1 AND ends_at >= ? ORDER BY starts_at LIMIT 6", (clock.now_str(),))
    return render(request, "home.html", exams=upcoming, phase=exams.phase)


@router.get("/register")
def register_form(request: Request):
    return render(request, "register.html", form={}, errors=[])


@router.post("/register")
def register(request: Request, name: str = Form(""), email: str = Form(""), password: str = Form(""),
             grade: int = Form(0), school: str = Form("")):
    name, email, school = name.strip(), email.strip().lower(), school.strip()
    errors = []
    if len(name) < 2:
        errors.append("Please enter the student's full name.")
    if not EMAIL_RE.match(email):
        errors.append("Please enter a valid email address.")
    if len(password) < config.MIN_PASSWORD_LEN:
        errors.append(f"Password must be at least {config.MIN_PASSWORD_LEN} characters.")
    if not 1 <= grade <= 12:
        errors.append("Please choose a grade between 1 and 12.")
    if not errors:
        try:
            uid = db.execute(
                "INSERT INTO users (email, name, password_hash, role, grade, school, created_at) VALUES (?,?,?,?,?,?,?)",
                (email, name, security.hash_password(password), "student", grade, school, clock.now_str()),
            )
        except sqlite3.IntegrityError:
            errors.append("That email is already registered. Try logging in.")
    if errors:
        return render(request, "register.html", 400, form={"name": name, "email": email, "grade": grade, "school": school}, errors=errors)
    security.login(request, uid)
    flash(request, "Welcome! Your account is ready. Pick an exam to register.", "success")
    return redirect("/exams")


@router.get("/login")
def login_form(request: Request, next: str = "/dashboard"):
    return render(request, "login.html", next=_safe_next(next), error=None)


@router.post("/login")
def login(request: Request, email: str = Form(""), password: str = Form(""), next: str = Form("/dashboard")):
    email = email.strip().lower()
    if security.login_locked(email):
        return render(request, "login.html", 429, next=_safe_next(next), error="Too many failed attempts. Try again in a few minutes.")
    user = db.one("SELECT * FROM users WHERE email = ?", (email,))
    # verify against a dummy hash for unknown users so timing doesn't reveal which emails exist
    stored = user["password_hash"] if user else _DUMMY_HASH
    ok = security.verify_password(password, stored) and user is not None
    if not ok:
        security.record_login_failure(email)
        return render(request, "login.html", 400, next=_safe_next(next), error="Wrong email or password.")
    security.clear_login_failures(email)
    security.login(request, user["id"])
    return redirect(_safe_next(next) if next != "/dashboard" else _home_for(user))


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return redirect("/")


_DUMMY_HASH = security.hash_password("not-a-real-password")
