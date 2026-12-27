"""Control plane: eval hooks, admin UI and dashboard. It is not on the path of LLM requests."""

import secrets
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from control_plane import dashboard, eval_hooks, evals, login, prompts, shadow, teams
from control_plane.templating import templates
from shared.config import settings
from shared.errors import install_error_handlers
from shared.redactor import configure_logging

configure_logging()
app = FastAPI(title="Tomato control plane")
install_error_handlers(app)
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.session_secret or secrets.token_hex(32),
    session_cookie="tomato_admin",
    max_age=12 * 3600,
    same_site="strict",  # other websites cannot submit our forms with this cookie
    https_only=settings.uses_https(),
)
app.mount("/admin/static", StaticFiles(directory=Path(__file__).parent / "static"))
for page in (eval_hooks, login, dashboard, teams, prompts, evals, shadow):
    app.include_router(page.router)


@app.get("/")
async def home(request: Request):
    return templates.TemplateResponse(request, "home.html")


@app.get("/guide")
async def guide(request: Request):
    site = f"https://{settings.site_address}" if settings.uses_https() else "http://localhost"
    return templates.TemplateResponse(request, "guide.html", {"site": site})


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}
