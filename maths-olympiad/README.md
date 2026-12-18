# Maths Olympiad

Registration, online exams, payment, answer-sheet upload, manual checking and published results.
FastAPI + Jinja + HTMX + Tailwind (CDN) + SQLite.

## Run it

```bat
uv venv --python 3.13
uv pip install -r requirements.txt --index-url https://pypi.ci.artifacts.walmart.com/artifactory/api/pypi/external-pypi/simple --native-tls
.venv\Scripts\python -m app.seed --admin-email you@example.com --demo
.venv\Scripts\python -m uvicorn app.main:app --port 8000
```

Open http://127.0.0.1:8000. The seed prints the generated admin password once. `--demo` adds a sample exam that is open for 30 days.

Tests: `.venv\Scripts\python -m pytest`

## How it works

| Who | What |
|---|---|
| Student | Sign up (grade + school) > register for an exam for their grade > pay > take the timed MCQ exam (answers autosave, server enforces the deadline, auto-submit at zero) > upload a scan of the written section > see score + rank once published |
| Admin | Create exams (window, duration, fee, grades, negative marking, written marks, question-paper PDF) > add questions one by one or by CSV > check uploaded sheets and enter marks + feedback > publish results (only after the window closes and every uploaded sheet is checked) > leaderboard |

CSV header for questions: `text,a,b,c,d,correct,marks` (UTF-8; marks optional, default 4; all-or-nothing import).

Ranking: total = online score + written score; ties share a rank (1, 2, 2, 4). Online score never goes below 0.

## Payments (Razorpay live gateway)

`OLYMPIAD_PAYMENT_PROVIDER` is `test` (fake button, no money, default) or `razorpay`.

**How a payment is trusted.** Card/UPI details go straight from the student's browser to Razorpay's hosted checkout; this server never sees them.
A payment becomes `paid` only with proof from Razorpay itself:
1. *Checkout return*: the page posts Razorpay's signed response to `/pay/<id>/verify`; we check the HMAC-SHA256 signature **and** re-fetch the payment from Razorpay (server to server, TLS) and require matching order id, amount and currency (capturing it if only authorised); or
2. *Webhook* `POST /webhooks/razorpay`: HMAC over the exact raw body with the webhook secret. It is the safety net when the student closes the tab after paying.

Both paths end in the same idempotent `settle()`. A gateway payment id can settle only one payment (unique index). With a live provider the fake `/pay/<id>/complete` endpoint returns 404.

### Go-live checklist
1. Razorpay dashboard: complete KYC, then *Settings > API Keys*: generate **test** keys first.
2. Put the keys in the environment (`.env`, see `.env.example`; never commit, never paste into chat/tickets).
3. Razorpay dashboard > *Webhooks* > add `https://YOUR-DOMAIN/webhooks/razorpay`, active events **`payment.captured`** and **`order.paid`**, and choose a webhook secret (that is `RAZORPAY_WEBHOOK_SECRET`).
4. Dashboard > *Settings > Payment Capture*: leave on **automatic** (the app also captures authorised payments defensively).
5. Run with test keys, pay with Razorpay's test cards/UPI, confirm the registration turns *paid* and the webhook shows 200 in the dashboard.
6. Swap in `rzp_live_` keys and set `OLYMPIAD_ENV=production`. The app then **refuses to start** unless: a live (non-test) provider is configured, `OLYMPIAD_HTTPS_ONLY=1`, and `OLYMPIAD_SECRET` is set.

Not built: refunds (use the Razorpay dashboard and handle the registration by hand), invoices/GST receipts, payment reconciliation reports.

## Secure channel (TLS)
The app speaks plain HTTP on localhost; a reverse proxy must terminate TLS. `deploy/Caddyfile` is a 3-line example with automatic certificates.
Start uvicorn with `--proxy-headers` so the app knows the original scheme. With `OLYMPIAD_HTTPS_ONLY=1` it redirects HTTP to HTTPS, sends HSTS, and marks the session cookie `Secure`.
Every response carries a Content-Security-Policy limiting scripts/frames to this site, the CDNs, and Razorpay. Outbound calls to Razorpay are HTTPS to a hardcoded host with certificate verification.

## Configuration (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `OLYMPIAD_DATA` | `./data` | SQLite DB, uploads, generated session secret |
| `OLYMPIAD_SECRET` | generated into data dir | session signing key; set explicitly in production |
| `OLYMPIAD_TZ` | `Asia/Kolkata` | timezone for entering/showing times (stored as UTC) |
| `OLYMPIAD_CURRENCY` | `₹` | currency symbol |
| `OLYMPIAD_HTTPS_ONLY` | `0` | `1` behind TLS: HTTPS redirect, HSTS, Secure cookie |
| `OLYMPIAD_ENV` | `development` | `production` enables refuse-to-start safety checks |
| `OLYMPIAD_PAYMENT_PROVIDER` | `test` | `test` or `razorpay` |
| `OLYMPIAD_CURRENCY_CODE` | `INR` | ISO currency sent to the gateway |
| `RAZORPAY_KEY_ID` / `RAZORPAY_KEY_SECRET` / `RAZORPAY_WEBHOOK_SECRET` | (none) | gateway credentials; secrets live only in the environment |

## Security notes

scrypt password hashes, signed HttpOnly SameSite=Lax session cookie (renewed on login), CSRF token on every POST (header for HTMX, hidden field for forms),
per-email login throttling (in-memory, per process), parameterised SQL, Jinja autoescape, uploads limited to PDF/PNG/JPG by extension **and** magic bytes with random stored names,
files served only through authorised routes, `nosniff` header, no open redirects.

Known limits of this MVP: no password reset / email verification, single-process login throttle, uploads are read into memory (10 MB cap),
Tailwind/HTMX load from CDNs (vendor them for an offline/locked-down deployment), no proctoring or anti-cheating beyond the server-side timer.
