"""Template environment + tiny response helpers shared by all routers."""
from fastapi import Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from . import clock, config, security

templates = Jinja2Templates(directory=str(config.BASE_DIR / "templates"))
templates.env.filters["local"] = clock.fmt_local
templates.env.filters["money"] = lambda amount: "Free" if not amount else f"{config.CURRENCY}{amount:,}"
templates.env.globals["tz_name"] = config.APP_TZ


def flash(request: Request, message: str, kind: str = "info") -> None:
    request.session.setdefault("flash", []).append([kind, message])


def render(request: Request, name: str, status_code: int = 200, **context):
    context.update(
        user=security.current_user(request),
        csrf=security.csrf_token(request),
        flashes=request.session.pop("flash", []),
    )
    return templates.TemplateResponse(request, name, context, status_code=status_code)


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)  # 303: POST -> GET
