"""Create the first admin (and optionally a demo exam).

    python -m app.seed --admin-email you@example.com            # password is generated and printed once
    python -m app.seed --admin-email you@example.com --admin-password '...' --demo
"""
import argparse
import secrets
import sqlite3
from datetime import timedelta

from . import clock, db, security

DEMO_QUESTIONS = [
    ("What is 15% of 200?", "20", "25", "30", "35", "C"),
    ("Which number is prime?", "21", "27", "29", "33", "C"),
    ("If 3x + 5 = 20, what is x?", "3", "4", "5", "6", "C"),
    ("What is the next number: 2, 6, 12, 20, ...?", "28", "30", "32", "36", "B"),
    ("The sum of the angles of a triangle is:", "90 degrees", "180 degrees", "270 degrees", "360 degrees", "B"),
    ("What is 7 x 8?", "54", "56", "58", "64", "B"),
    ("What is the LCM of 4 and 6?", "8", "10", "12", "24", "C"),
    ("A square has side 5. Its area is:", "10", "20", "25", "30", "C"),
    ("What is 2 to the power 5?", "10", "16", "25", "32", "D"),
    ("Smallest positive integer divisible by 1, 2, 3, 4 and 5?", "20", "60", "120", "180", "B"),
]


def create_admin(email: str, password: str) -> None:
    db.execute("INSERT INTO users (email, name, password_hash, role, created_at) VALUES (?,?,?,?,?)",
               (email.lower(), "Administrator", security.hash_password(password), "admin", clock.now_str()))


def create_demo_exam() -> int:
    now = clock.utcnow()
    with db.transaction() as conn:
        exam_id = conn.execute(
            "INSERT INTO exams (title, description, grade_min, grade_max, fee, starts_at, ends_at, duration_min, negative_marking, "
            "written_max, published, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("Junior Maths Olympiad (demo)", "A short demo exam. 10 MCQs plus an optional written section.", 1, 12, 199,
             clock.to_str(now - timedelta(hours=1)), clock.to_str(now + timedelta(days=30)), 30, 1, 20, 1, clock.now_str())).lastrowid
        for i, (text, a, b, c, d, correct) in enumerate(DEMO_QUESTIONS, start=1):
            conn.execute("INSERT INTO questions (exam_id, position, text, opt_a, opt_b, opt_c, opt_d, correct, marks) VALUES (?,?,?,?,?,?,?,?,?)",
                         (exam_id, i, text, a, b, c, d, correct, 4))
    return exam_id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--admin-email", required=True)
    parser.add_argument("--admin-password")
    parser.add_argument("--demo", action="store_true", help="also create a demo exam")
    args = parser.parse_args()
    db.init_db()
    password = args.admin_password or secrets.token_urlsafe(12)
    try:
        create_admin(args.admin_email, password)
        print(f"Admin created: {args.admin_email}" + ("" if args.admin_password else f"  password: {password}  (shown once)"))
    except sqlite3.IntegrityError:
        print(f"Admin {args.admin_email} already exists; left unchanged.")
    if args.demo:
        print(f"Demo exam created (id {create_demo_exam()}).")


if __name__ == "__main__":
    main()
