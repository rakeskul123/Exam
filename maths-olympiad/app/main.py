"""App factory + wiring."""
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from starlette.middleware.httpsredirect import HTTPSRedirectMiddleware
from starlette.middleware.sessions import SessionMiddleware

from . import config, db, security
from .routes import admin, pay, public, student
from .web import render

# Tailwind/HTMX come from CDNs and the pages use small inline scripts, hence 'unsafe-inline'.
# Razorpay's hosted checkout needs its script, an iframe and its API/telemetry endpoints.
CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' 'unsafe-inline' https://cdn.tailwindcss.com https://unpkg.com https://checkout.razorpay.com",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: https:",
    "font-src 'self' data:",
    "connect-src 'self' https://*.razorpay.com",
    "frame-src 'self' https://api.razorpay.com https://checkout.razorpay.com",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'self'",
])
HSTS = "max-age=31536000; includeSubDomains"


def create_app() -> FastAPI:
    config.validate()
    db.init_db()
    app = FastAPI(title="Maths Olympiad", dependencies=[Depends(security.csrf_protect)], docs_url=None, redoc_url=None)
    app.add_middleware(SessionMiddleware, secret_key=config.secret_key(), same_site="lax",
                       https_only=config.HTTPS_ONLY, max_age=8 * 3600)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Content-Security-Policy", CSP)
        if config.HTTPS_ONLY:
            response.headers.setdefault("Strict-Transport-Security", HSTS)
        return response

    if config.HTTPS_ONLY:  # added last = outermost: plain-HTTP requests never reach the app (needs --proxy-headers behind a proxy)
        app.add_middleware(HTTPSRedirectMiddleware)

    @app.exception_handler(HTTPException)
    async def friendly_errors(request: Request, exc: HTTPException):
        if exc.status_code in (301, 302, 303, 307):  # guards use these to redirect
            return RedirectResponse(exc.headers["Location"], status_code=exc.status_code)
        if "text/html" in request.headers.get("accept", ""):
            return render(request, "error.html", exc.status_code, code=exc.status_code, message=exc.detail)
        return PlainTextResponse(str(exc.detail), status_code=exc.status_code)

    app.include_router(public.router)
    app.include_router(student.router)
    app.include_router(pay.router)
    app.include_router(admin.router)
    return app


app = create_app()
