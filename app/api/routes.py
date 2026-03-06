from celery.result import AsyncResult
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.celery_app import celery
from app.tasks.example_task import run_test_task

router = APIRouter()


class TestTaskRequest(BaseModel):
    message: str = Field(default="hello")
    sleep_seconds: int = Field(default=2, ge=0, le=60)


@router.get("/health")
def health() -> dict:
    return {"status": "ok"}


@router.post("/tasks/test")
def enqueue_test_task(payload: TestTaskRequest) -> dict:
    task = run_test_task.delay(message=payload.message, sleep_seconds=payload.sleep_seconds)
    return {"task_id": task.id, "status": "queued"}


@router.get("/tasks/{task_id}")
def get_task_status(task_id: str) -> dict:
    task_result = AsyncResult(task_id, app=celery)

    response = {
        "task_id": task_id,
        "state": task_result.state,
    }

    if task_result.state == "FAILURE":
        response["error"] = str(task_result.result)
    elif task_result.state == "SUCCESS":
        response["result"] = task_result.result

    if task_result.state == "PENDING" and task_result.result is None:
        return response

    if task_result.state not in {"PENDING", "STARTED", "RETRY", "SUCCESS", "FAILURE"}:
        raise HTTPException(status_code=500, detail=f"Unexpected task state: {task_result.state}")

    return response
