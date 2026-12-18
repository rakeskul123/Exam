"""Settings. Everything overridable by environment variable; sane defaults for local dev."""
import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("OLYMPIAD_DATA", BASE_DIR / "data"))
DB_PATH = DATA_DIR / "olympiad.db"
UPLOAD_DIR = DATA_DIR / "uploads"

APP_TZ = os.getenv("OLYMPIAD_TZ", "Asia/Kolkata")  # how admins enter / users see times (stored as UTC)
CURRENCY = os.getenv("OLYMPIAD_CURRENCY", "₹")
HTTPS_ONLY = os.getenv("OLYMPIAD_HTTPS_ONLY", "0") == "1"  # set to 1 behind TLS (Secure cookie, HTTPS redirect, HSTS)
ENV = os.getenv("OLYMPIAD_ENV", "development")           # "production" turns on the strict startup checks below

# Payments: "test" (fake checkout button, no money) or "razorpay". Secrets come from the environment only.
PAYMENT_PROVIDER = os.getenv("OLYMPIAD_PAYMENT_PROVIDER", "test")
CURRENCY_CODE = os.getenv("OLYMPIAD_CURRENCY_CODE", "INR")  # ISO code sent to the gateway
RAZORPAY_KEY_ID = os.getenv("RAZORPAY_KEY_ID", "")           # public; rzp_test_... or rzp_live_...
RAZORPAY_KEY_SECRET = os.getenv("RAZORPAY_KEY_SECRET", "")   # PRIVATE: never log, render or commit
RAZORPAY_WEBHOOK_SECRET = os.getenv("RAZORPAY_WEBHOOK_SECRET", "")  # PRIVATE: set in the Razorpay dashboard webhook

MAX_UPLOAD_MB = 10
ALLOWED_UPLOADS = {".pdf": b"%PDF", ".png": b"\x89PNG", ".jpg": b"\xff\xd8\xff", ".jpeg": b"\xff\xd8\xff"}
UPLOAD_GRACE_MIN = 120      # students may upload their answer sheet this long after the exam window closes
ANSWER_GRACE_SEC = 5        # network slack when accepting the last autosaves
MIN_PASSWORD_LEN = 8
LOGIN_MAX_FAILURES = 5
LOGIN_LOCKOUT_MIN = 15


def validate() -> None:
    """Fail fast at startup on unsafe or incomplete configuration (names only, never values)."""
    if PAYMENT_PROVIDER not in ("test", "razorpay"):
        raise RuntimeError(f"OLYMPIAD_PAYMENT_PROVIDER must be 'test' or 'razorpay', got {PAYMENT_PROVIDER!r}")
    if PAYMENT_PROVIDER == "razorpay":
        required = {"RAZORPAY_KEY_ID": RAZORPAY_KEY_ID, "RAZORPAY_KEY_SECRET": RAZORPAY_KEY_SECRET,
                    "RAZORPAY_WEBHOOK_SECRET": RAZORPAY_WEBHOOK_SECRET}
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise RuntimeError(f"Razorpay is enabled but these variables are not set: {', '.join(missing)}")
    if ENV == "production":
        problems = []
        if PAYMENT_PROVIDER == "test":
            problems.append("OLYMPIAD_PAYMENT_PROVIDER=test (the fake checkout lets anyone register for free)")
        if not HTTPS_ONLY:
            problems.append("OLYMPIAD_HTTPS_ONLY=1 is required (TLS only)")
        if not os.getenv("OLYMPIAD_SECRET"):
            problems.append("OLYMPIAD_SECRET must be set explicitly")
        if PAYMENT_PROVIDER == "razorpay" and RAZORPAY_KEY_ID.startswith("rzp_test_"):
            problems.append("RAZORPAY_KEY_ID is a TEST key")
        if problems:
            raise RuntimeError("Refusing to start in production: " + "; ".join(problems))


def secret_key() -> str:
    """Session signing key: env var, else a random key persisted in the data dir."""
    if os.getenv("OLYMPIAD_SECRET"):
        return os.environ["OLYMPIAD_SECRET"]
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    key_file = DATA_DIR / ".secret"
    if not key_file.exists():
        key_file.write_text(secrets.token_hex(32))
    return key_file.read_text().strip()
