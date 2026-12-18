"""Passwords, sessions, CSRF, route guards, login throttling."""
import hashlib
import hmac
import secrets
import time

from fastapi import HTTPException, Request

from . import config, db

# --- passwords: scrypt, per-user salt, constant-time compare -------------------------------------
_N, _R, _P = 2**14, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, digest = stored.split("$")
        candidate = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p))
        return hmac.compare_digest(candidate, bytes.fromhex(digest))
    except (ValueError, TypeError):
        return False


# --- current user + guards -------------------------------------------------------------------------
def current_user(request: Request):
    if not hasattr(request.state, "user"):
        uid = request.session.get("uid")
        request.state.user = db.one("SELECT * FROM users WHERE id = ?", (uid,)) if uid else None
    return request.state.user


def _redirect_to_login(request: Request):
    nxt = request.url.path
    return HTTPException(status_code=303, headers={"Location": f"/login?next={nxt}"})


def require_user(request: Request):
    user = current_user(request)
    if not user:
        raise _redirect_to_login(request)
    return user


def require_student(request: Request):
    user = require_user(request)
    if user["role"] != "student":
        raise HTTPException(403, "Only student accounts can do this.")
    return user


def require_admin(request: Request):
    user = require_user(request)
    if user["role"] != "admin":
        raise HTTPException(403, "Admins only.")
    return user


def login(request: Request, user_id: int) -> None:
    request.session.clear()  # fresh session on login (fixation defence)
    request.session["uid"] = user_id


# --- CSRF: per-session token, accepted as header (HTMX) or form field -------------------------------
def csrf_token(request: Request) -> str:
    return request.session.setdefault("csrf", secrets.token_urlsafe(32))


# Server-to-server callbacks carry no browser session; they authenticate with an HMAC signature instead.
CSRF_EXEMPT_PREFIXES = ("/webhooks/",)


async def csrf_protect(request: Request) -> None:
    if request.method in ("GET", "HEAD", "OPTIONS") or request.url.path.startswith(CSRF_EXEMPT_PREFIXES):
        return
    sent = request.headers.get("x-csrf-token") or (await request.form()).get("csrf") or ""
    expected = request.session.get("csrf", "")
    if not expected or not hmac.compare_digest(str(sent), expected):
        raise HTTPException(403, "Invalid or missing CSRF token. Reload the page and try again.")


# --- login throttling (in-memory: per-process; fine for a single instance) --------------------------
_failures: dict[str, list[float]] = {}


def _recent(key: str) -> list[float]:
    cutoff = time.time() - config.LOGIN_LOCKOUT_MIN * 60
    _failures[key] = [t for t in _failures.get(key, []) if t > cutoff]
    return _failures[key]


def login_locked(email: str) -> bool:
    return len(_recent(email.lower())) >= config.LOGIN_MAX_FAILURES


def record_login_failure(email: str) -> None:
    _recent(email.lower()).append(time.time())


def clear_login_failures(email: str) -> None:
    _failures.pop(email.lower(), None)
