"""One admin login, from ADMIN_PASSWORD."""

import asyncio
import secrets

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from control_plane.templating import templates
from shared.config import settings

router = APIRouter()


def require_admin(request: Request) -> None:
    """Every admin page depends on this. Anyone can look; only the admin can change something."""
    if request.method != "GET" and not request.session.get("is_admin"):
        raise HTTPException(303, headers={"Location": "/admin/login"})


@router.get("/admin/login")
async def login_page(request: Request):
    return templates.TemplateResponse(request, "login.html", {"error": ""})


@router.post("/admin/login")
async def log_in(request: Request, password: str = Form()):
    correct = settings.admin_password
    if not correct or not secrets.compare_digest(password.encode(), correct.encode()):
        await asyncio.sleep(1)  # slows down guessing
        return templates.TemplateResponse(
            request, "login.html", {"error": "Wrong password."}, status_code=401
        )
    request.session["is_admin"] = True
    return RedirectResponse("/admin", status_code=303)


@router.post("/admin/logout")
async def log_out(request: Request):
    request.session.clear()
    return RedirectResponse("/admin/login", status_code=303)
