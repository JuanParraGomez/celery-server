from __future__ import annotations

import os
from typing import Any, Callable

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

API_BASE_URL = os.getenv("CELERY_API_BASE_URL", "http://api:8000").rstrip("/")

app = FastAPI(title="celery-server-mcp", version="0.1.0")


class MCPRequest(BaseModel):
    jsonrpc: str = "2.0"
    id: int | str | None = None
    method: str
    params: dict[str, Any] = {}


def _client() -> httpx.Client:
    return httpx.Client(timeout=30)


def script_requirements() -> dict[str, Any]:
    return {
        "summary": "Paste only shell script content. The system validates and stores it under allowed folders.",
        "allowed_categories": ["backup", "deploy", "maintenance"],
        "allowed_script_paths": [
            "/home/juan/Documents/infra-scripts/backup/",
            "/home/juan/Documents/scripts/deploy/",
            "/home/juan/Documents/scripts/maintenance/",
        ],
        "required_checks": [
            "Use shebang: #!/usr/bin/env bash",
            "Use strict mode: set -euo pipefail",
            "Avoid destructive commands and unsafe ~/.ssh writes",
            "Prefer lock with flock for concurrent-safe jobs",
        ],
        "scheduling": {
            "cron_example_every_3_days": "0 3 */3 * *",
            "systemd_on_calendar_daily_2am": "*-*-* 02:00:00",
            "note": "Use cron_expression for schedule_type=cron or on_calendar for schedule_type=systemd_timer",
        },
        "flow": [
            "1) validate_script",
            "2) create_script",
            "3) schedule_script",
            "4) run_script",
            "5) get_job and get_logs",
        ],
    }


def validate_script(content: str, category: str, env_file: str = "/home/juan/Documents/.env") -> dict[str, Any]:
    payload = {"content": content, "category": category, "env_file": env_file}
    with _client() as client:
        r = client.post(f"{API_BASE_URL}/api/scripts/validate", json=payload)
        r.raise_for_status()
        return r.json()


def create_script(name: str, category: str, content: str, env_file: str = "/home/juan/Documents/.env", executable: bool = True) -> dict[str, Any]:
    payload = {
        "name": name,
        "category": category,
        "content": content,
        "env_file": env_file,
        "executable": executable,
    }
    with _client() as client:
        r = client.post(f"{API_BASE_URL}/api/scripts", json=payload)
        r.raise_for_status()
        return r.json()


def update_script(script_id: str, content: str, env_file: str = "/home/juan/Documents/.env", executable: bool = True) -> dict[str, Any]:
    payload = {"content": content, "env_file": env_file, "executable": executable}
    with _client() as client:
        r = client.put(f"{API_BASE_URL}/api/scripts/{script_id}", json=payload)
        r.raise_for_status()
        return r.json()


def schedule_script(
    script_id: str,
    schedule_type: str,
    cron_expression: str | None = None,
    on_calendar: str | None = None,
    persistent: bool = True,
    description: str | None = None,
) -> dict[str, Any]:
    payload = {
        "script_id": script_id,
        "schedule_type": schedule_type,
        "cron_expression": cron_expression,
        "on_calendar": on_calendar,
        "persistent": persistent,
        "description": description,
    }
    with _client() as client:
        r = client.post(f"{API_BASE_URL}/api/schedules", json=payload)
        r.raise_for_status()
        return r.json()


def run_script(script_id: str, mode: str = "manual") -> dict[str, Any]:
    with _client() as client:
        r = client.post(f"{API_BASE_URL}/api/scripts/{script_id}/run", json={"mode": mode})
        r.raise_for_status()
        return r.json()


def get_job(job_id: str) -> dict[str, Any]:
    with _client() as client:
        r = client.get(f"{API_BASE_URL}/api/jobs/{job_id}")
        r.raise_for_status()
        return r.json()


def get_logs(script_id: str, tail_lines: int = 200) -> dict[str, Any]:
    with _client() as client:
        r = client.get(f"{API_BASE_URL}/api/scripts/{script_id}/logs", params={"tail_lines": tail_lines})
        r.raise_for_status()
        return r.json()


TOOLS: dict[str, tuple[Callable[..., dict[str, Any]], str]] = {
    "script_requirements": (script_requirements, "Guidance for safe script + scheduling"),
    "validate_script": (validate_script, "Validate shell script content"),
    "create_script": (create_script, "Create script file in allowed directory"),
    "update_script": (update_script, "Update existing script"),
    "schedule_script": (schedule_script, "Create cron/systemd schedule"),
    "run_script": (run_script, "Run script manually"),
    "get_job": (get_job, "Read job status"),
    "get_logs": (get_logs, "Read latest logs for script"),
}


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "celery-server-mcp"}


@app.post("/mcp")
def mcp_endpoint(req: MCPRequest) -> dict[str, Any]:
    if req.jsonrpc != "2.0":
        raise HTTPException(status_code=400, detail="Only jsonrpc=2.0 supported")

    try:
        if req.method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": req.id,
                "result": {
                    "tools": [
                        {"name": name, "description": desc}
                        for name, (_, desc) in TOOLS.items()
                    ]
                },
            }

        if req.method == "tools/call":
            name = req.params.get("name")
            args = req.params.get("arguments", {})
            if name not in TOOLS:
                return {
                    "jsonrpc": "2.0",
                    "id": req.id,
                    "error": {"code": -32601, "message": f"Tool not found: {name}"},
                }
            func, _ = TOOLS[name]
            result = func(**args)
            return {
                "jsonrpc": "2.0",
                "id": req.id,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": str(result),
                        }
                    ]
                },
            }

        return {
            "jsonrpc": "2.0",
            "id": req.id,
            "error": {"code": -32601, "message": f"Method not found: {req.method}"},
        }
    except Exception as exc:
        return {
            "jsonrpc": "2.0",
            "id": req.id,
            "error": {"code": -32000, "message": str(exc)},
        }


if __name__ == "__main__":
    import uvicorn

    host = os.getenv("MCP_HOST", "0.0.0.0")
    port = int(os.getenv("MCP_PORT", "8082"))
    uvicorn.run("mcp_server.server:app", host=host, port=port)
