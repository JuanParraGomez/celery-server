from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.script_ops import (
    create_or_update_schedule,
    create_or_update_script,
    delete_schedule,
    get_job,
    get_command_history,
    get_schedule_status,
    get_script,
    get_script_logs,
    list_scripts,
    run_script,
    set_schedule_enabled,
    validate_script_content,
)

scripts_router = APIRouter(prefix="/api", tags=["scripts"])


class ScriptCreateRequest(BaseModel):
    name: str
    category: Literal["backup", "deploy", "maintenance"]
    content: str
    env_file: str | None = "/home/juan/Documents/.env"
    executable: bool = True


class ScriptUpdateRequest(BaseModel):
    content: str
    env_file: str | None = None
    executable: bool = True


class ScriptValidateRequest(BaseModel):
    content: str
    category: Literal["backup", "deploy", "maintenance"]
    env_file: str | None = "/home/juan/Documents/.env"


class ScriptRunRequest(BaseModel):
    mode: str = Field(default="manual")


class ScheduleCreateRequest(BaseModel):
    script_id: str
    schedule_type: Literal["systemd_timer", "cron"]
    on_calendar: str | None = None
    cron_expression: str | None = None
    persistent: bool = True
    description: str | None = None


class ScheduleUpdateRequest(BaseModel):
    on_calendar: str | None = None
    cron_expression: str | None = None
    persistent: bool = True
    description: str | None = None


@scripts_router.post("/scripts")
def create_script(payload: ScriptCreateRequest) -> dict[str, Any]:
    try:
        return create_or_update_script(
            name_or_id=payload.name,
            category=payload.category,
            content=payload.content,
            env_file=payload.env_file,
            executable=payload.executable,
            update=False,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@scripts_router.put("/scripts/{script_id}")
def update_script(script_id: str, payload: ScriptUpdateRequest) -> dict[str, Any]:
    script = get_script(script_id)
    if not script:
        raise HTTPException(status_code=404, detail="script not found")

    try:
        return create_or_update_script(
            name_or_id=script_id,
            category=script["category"],
            content=payload.content,
            env_file=payload.env_file or script.get("env_file"),
            executable=payload.executable,
            update=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@scripts_router.get("/scripts/{script_id}")
def read_script(script_id: str) -> dict[str, Any]:
    script = get_script(script_id)
    if not script:
        raise HTTPException(status_code=404, detail="script not found")
    return script


@scripts_router.get("/scripts")
def list_all_scripts() -> dict[str, Any]:
    return {"items": list_scripts()}


@scripts_router.post("/scripts/validate")
def validate_script(payload: ScriptValidateRequest) -> dict[str, Any]:
    return validate_script_content(content=payload.content, category=payload.category, env_file=payload.env_file)


@scripts_router.post("/scripts/{script_id}/run")
def run_script_now(script_id: str, payload: ScriptRunRequest) -> dict[str, Any]:
    try:
        return run_script(script_id=script_id, mode=payload.mode)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@scripts_router.get("/jobs/{job_id}")
def read_job(job_id: str) -> dict[str, Any]:
    try:
        return get_job(job_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@scripts_router.get("/scripts/{script_id}/logs")
def read_script_logs(script_id: str, tail_lines: int = Query(default=200, ge=1, le=2000)) -> dict[str, Any]:
    if not get_script(script_id):
        raise HTTPException(status_code=404, detail="script not found")
    return get_script_logs(script_id=script_id, tail_lines=tail_lines)


@scripts_router.get("/commands")
def read_command_history(limit: int = Query(default=100, ge=1, le=1000)) -> dict[str, Any]:
    return get_command_history(limit=limit)


@scripts_router.post("/schedules")
def create_schedule(payload: ScheduleCreateRequest) -> dict[str, Any]:
    try:
        return create_or_update_schedule(
            script_id=payload.script_id,
            schedule_type=payload.schedule_type,
            on_calendar=payload.on_calendar,
            persistent=payload.persistent,
            description=payload.description,
            cron_expression=payload.cron_expression,
            update=False,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@scripts_router.put("/schedules/{schedule_id}")
def update_schedule(schedule_id: str, payload: ScheduleUpdateRequest) -> dict[str, Any]:
    if "." not in schedule_id:
        raise HTTPException(status_code=400, detail="schedule_id must be <script_id>.<schedule_type>")
    script_id, schedule_type = schedule_id.rsplit(".", 1)
    if schedule_type not in {"cron", "systemd_timer"}:
        raise HTTPException(status_code=400, detail="invalid schedule_type in schedule_id")

    try:
        return create_or_update_schedule(
            script_id=script_id,
            schedule_type=schedule_type,
            on_calendar=payload.on_calendar,
            persistent=payload.persistent,
            description=payload.description,
            cron_expression=payload.cron_expression,
            update=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@scripts_router.post("/schedules/{schedule_id}/enable")
def enable_schedule(schedule_id: str) -> dict[str, Any]:
    try:
        return set_schedule_enabled(schedule_id=schedule_id, enabled=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@scripts_router.post("/schedules/{schedule_id}/disable")
def disable_schedule(schedule_id: str) -> dict[str, Any]:
    try:
        return set_schedule_enabled(schedule_id=schedule_id, enabled=False)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@scripts_router.delete("/schedules/{schedule_id}")
def remove_schedule(schedule_id: str) -> dict[str, Any]:
    try:
        return delete_schedule(schedule_id=schedule_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@scripts_router.get("/schedules/{schedule_id}/status")
def schedule_status(schedule_id: str) -> dict[str, Any]:
    try:
        return get_schedule_status(schedule_id=schedule_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
