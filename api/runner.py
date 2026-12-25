"""What a connected computer may do: ask for a job, fetch its files, say that it is alive, and deliver. Nothing else.

Its key opens only these addresses. The server's own token opens the rest, and does not work here.
"""
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from core import agents

router = APIRouter(prefix="/api/runner", tags=["runner"])


async def who(request: Request) -> agents.Runner:
    kind, _, key = request.headers.get("Authorization", "").partition(" ")
    runner = await agents.runner_for(key.strip()) if kind == "Bearer" and key.strip() else None
    if runner is None:
        raise HTTPException(status_code=401, detail="This runner key is not valid.")
    return runner


Name = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,40}$")]
Model = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:/@-]{1,120}$")]
Text = Annotated[str, StringConstraints(max_length=400_000)]


class Tools(BaseModel):
    tools: dict[Name, Model] = Field(max_length=20)


class Result(BaseModel):
    files: dict[Annotated[str, StringConstraints(min_length=1, max_length=400)], Optional[Text]] = Field(default={}, max_length=60)
    summary: str = Field(default="", max_length=8000)
    problem: Literal["", "quota", "login", "failed", "timeout"] = ""
    model: Optional[Model] = None
    prompt_tokens: int = Field(default=0, ge=0, le=100_000_000)
    completion_tokens: int = Field(default=0, ge=0, le=100_000_000)


def _over(e: LookupError):
    return HTTPException(status_code=410, detail=str(e))


@router.post("/next")
async def next_job(req: Tools, runner: agents.Runner = Depends(who)):
    job = await agents.next_job(runner, req.tools)
    return {"job": job and {"id": job.id, "task_id": job.task_id, "title": job.title, "prompt": job.prompt, "tool": job.tool}}


@router.get("/jobs/{job_id}/files")
async def job_files(job_id: str, runner: agents.Runner = Depends(who)):
    try:
        return Response(await agents.copy_for(runner, job_id), media_type="application/zip")
    except LookupError as e:
        raise _over(e)


@router.post("/jobs/{job_id}/alive")
async def job_alive(job_id: str, runner: agents.Runner = Depends(who)):
    try:
        agents.alive(runner, job_id)
    except LookupError as e:
        raise _over(e)
    return {"status": "ok"}


@router.post("/jobs/{job_id}/result")
async def job_result(job_id: str, req: Result, runner: agents.Runner = Depends(who)):
    try:
        agents.finish(runner, job_id, **req.model_dump())
    except LookupError as e:
        raise _over(e)
    return {"status": "ok"}
