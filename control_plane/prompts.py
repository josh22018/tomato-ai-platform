"""Prompt registry pages: create a prompt, add a version, choose the active version."""

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from control_plane.login import require_admin
from control_plane.templating import templates
from shared.database import open_session
from shared.tables import Prompt, PromptVersion

router = APIRouter(dependencies=[Depends(require_admin)])


@router.get("/admin/prompts")
async def list_prompts(request: Request):
    query = (
        select(Prompt, func.count(PromptVersion.id))
        .join(PromptVersion, PromptVersion.prompt_id == Prompt.id)
        .group_by(Prompt.id)
        .order_by(Prompt.name)
    )
    async with open_session() as session:
        prompts = (await session.execute(query)).all()
    return templates.TemplateResponse(request, "prompts.html", {"prompts": prompts})


@router.post("/admin/prompts")
async def create_prompt(name: str = Form(pattern=r"^[a-z0-9-]{1,60}$"), template: str = Form(min_length=1)):
    async with open_session() as session:
        prompt = Prompt(name=name, active_version=1)
        session.add(prompt)
        try:
            await session.flush()
        except IntegrityError as error:
            raise HTTPException(400, f"A prompt named {name} already exists.") from error
        session.add(PromptVersion(prompt_id=prompt.id, version=1, template=template))
        await session.commit()
    return RedirectResponse(f"/admin/prompts/{name}", status_code=303)


@router.get("/admin/prompts/{name}")
async def prompt_page(request: Request, name: str):
    async with open_session() as session:
        prompt = await find_prompt(session, name)
        query = select(PromptVersion).where(PromptVersion.prompt_id == prompt.id)
        versions = (await session.scalars(query.order_by(PromptVersion.version.desc()))).all()
    return templates.TemplateResponse(request, "prompt.html", {"prompt": prompt, "versions": versions})


@router.post("/admin/prompts/{name}/versions")
async def add_version(name: str, template: str = Form(min_length=1)):
    """The new version is not active until somebody promotes it."""
    async with open_session() as session:
        prompt = await find_prompt(session, name, lock=True)
        newest = await session.scalar(
            select(func.max(PromptVersion.version)).where(PromptVersion.prompt_id == prompt.id)
        )
        session.add(PromptVersion(prompt_id=prompt.id, version=newest + 1, template=template))
        await session.commit()
    return RedirectResponse(f"/admin/prompts/{name}", status_code=303)


@router.post("/admin/prompts/{name}/promote")
async def promote(name: str, version: int = Form()):
    async with open_session() as session:
        prompt = await find_prompt(session, name)
        exists = await session.scalar(
            select(PromptVersion.id).where(
                PromptVersion.prompt_id == prompt.id, PromptVersion.version == version
            )
        )
        if exists is None:
            raise HTTPException(404, "There is no such version.")
        prompt.active_version = version
        await session.commit()
    return RedirectResponse(f"/admin/prompts/{name}", status_code=303)


async def find_prompt(session: AsyncSession, name: str, lock: bool = False) -> Prompt:
    query = select(Prompt).where(Prompt.name == name)
    if lock:  # two people adding a version at once must not get the same number
        query = query.with_for_update()
    prompt = await session.scalar(query)
    if prompt is None:
        raise HTTPException(404, "There is no such prompt.")
    return prompt
