from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from redis import Redis
from redis.exceptions import RedisError

from app.config import settings

ALLOWED_SCRIPT_DIRS = {
    "backup": Path("/home/juan/Documents/infra-scripts/backup"),
    "deploy": Path("/home/juan/Documents/scripts/deploy"),
    "maintenance": Path("/home/juan/Documents/scripts/maintenance"),
}
LOGS_DIR = Path("/home/juan/Documents/logs")
REGISTRY_DIR = Path("/home/juan/Documents/scripts/.registry")
SYSTEMD_USER_DIR = Path("/home/juan/.config/systemd/user")
REDIS_SCRIPTS_KEY = "celery-server:scripts:registry"
REDIS_SCHEDULES_KEY = "celery-server:schedules:registry"
REDIS_JOBS_KEY = "celery-server:jobs:registry"
REDIS_COMMANDS_KEY = "celery-server:commands:history"
MAX_REDIS_COMMANDS = 100

SCRIPT_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
BLOCKED_PATTERNS = [
    re.compile(r"\brm\s+-rf\s+/\s*$"),
    re.compile(r"\bmkfs(\.|\s)"),
    re.compile(r"\bdd\s+if="),
    re.compile(r"\bshutdown\b"),
    re.compile(r"\breboot\b"),
    re.compile(r"\bpoweroff\b"),
    re.compile(r"\bgit\s+reset\s+--hard\b"),
]
SSH_DANGEROUS_PATTERNS = [
    re.compile(r"(>|>>|tee|cp|mv|rm|chmod|chown).*(~/.ssh|/home/juan/.ssh)"),
]
ALLOWED_ABSOLUTE_PREFIXES = [
    "/home/juan/Documents/scripts/",
    "/home/juan/Documents/infra-scripts/",
    "/home/juan/Documents/logs",
    "/home/juan/Documents/.env",
    "/tmp",
    "/usr/bin",
    "/bin",
]


class ScriptValidationResult(dict):
    pass


_redis_client: Redis | None = None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def ensure_dirs() -> None:
    for path in ALLOWED_SCRIPT_DIRS.values():
        path.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    REGISTRY_DIR.mkdir(parents=True, exist_ok=True)
    SYSTEMD_USER_DIR.mkdir(parents=True, exist_ok=True)


def _get_redis_client() -> Redis:
    global _redis_client
    if _redis_client is None:
        _redis_client = Redis.from_url(settings.redis_url, decode_responses=True)
    return _redis_client


def _load_json(key: str) -> dict[str, Any]:
    ensure_dirs()
    try:
        raw = _get_redis_client().get(key)
    except RedisError as exc:
        raise ValueError(f"Redis unavailable: {exc}") from exc
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {}


def _save_json(key: str, data: dict[str, Any]) -> None:
    ensure_dirs()
    try:
        _get_redis_client().set(key, json.dumps(data, ensure_ascii=True))
    except RedisError as exc:
        raise ValueError(f"Redis unavailable: {exc}") from exc


def _append_command_history(action: str, payload: dict[str, Any], result: str) -> None:
    history = _load_json(REDIS_COMMANDS_KEY)
    items = history.get("items", [])
    items.append(
        {
            "at": _now_iso(),
            "action": action,
            "result": result,
            "payload": payload,
        }
    )
    if len(items) > MAX_REDIS_COMMANDS:
        items = items[-MAX_REDIS_COMMANDS:]
    _save_json(REDIS_COMMANDS_KEY, {"items": items, "max_items": MAX_REDIS_COMMANDS})


def _trim_jobs(jobs: dict[str, Any]) -> dict[str, Any]:
    items = sorted(jobs.items(), key=lambda kv: kv[1].get("started_at", ""))
    if len(items) <= MAX_REDIS_COMMANDS:
        return jobs
    trimmed = dict(items[-MAX_REDIS_COMMANDS:])
    return trimmed


def _normalize_script_id(name: str) -> str:
    script_id = name.strip()
    if script_id.endswith(".sh"):
        script_id = script_id[:-3]
    if not SCRIPT_ID_RE.match(script_id):
        raise ValueError("name/script_id must match ^[a-zA-Z0-9_-]+$")
    return script_id


def _script_path(script_id: str, category: str) -> Path:
    if category not in ALLOWED_SCRIPT_DIRS:
        raise ValueError("category must be one of: backup, deploy, maintenance")
    base = ALLOWED_SCRIPT_DIRS[category]
    path = (base / f"{script_id}.sh").resolve()
    if not str(path).startswith(str(base.resolve()) + os.sep):
        raise ValueError("resolved path outside allowed directory")
    return path


def list_scripts() -> list[dict[str, Any]]:
    return list(_load_json(REDIS_SCRIPTS_KEY).values())


def get_script(script_id: str) -> dict[str, Any] | None:
    db = _load_json(REDIS_SCRIPTS_KEY)
    return db.get(script_id)


def _scan_binaries(content: str) -> tuple[list[str], list[str]]:
    found: set[str] = set()
    missing: set[str] = set()
    for raw in content.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(("if ", "then", "fi", "for ", "do", "done", "while ", "case ", "esac")):
            continue
        try:
            parts = shlex.split(line, comments=True)
        except ValueError:
            continue
        if not parts:
            continue
        cmd = parts[0]
        if cmd in {"export", "local", "readonly", "unset", "source", ".", "echo", "cd", "set"}:
            continue
        if cmd.startswith("$"):
            continue
        found.add(cmd)
        if shutil.which(cmd) is None:
            missing.add(cmd)
    return sorted(found), sorted(missing)


def validate_script_content(content: str, category: str, env_file: str | None = None) -> ScriptValidationResult:
    ensure_dirs()
    errors: list[str] = []
    warnings: list[str] = []

    if category not in ALLOWED_SCRIPT_DIRS:
        errors.append("Invalid category")

    with NamedTemporaryFile("w", suffix=".sh", delete=False, encoding="utf-8") as tmp:
        tmp.write(content)
        tmp_path = Path(tmp.name)

    try:
        lint = subprocess.run(["bash", "-n", str(tmp_path)], capture_output=True, text=True)
        if lint.returncode != 0:
            errors.append(f"bash -n failed: {lint.stderr.strip() or lint.stdout.strip()}")
    finally:
        tmp_path.unlink(missing_ok=True)

    for idx, line in enumerate(content.splitlines(), start=1):
        if len(line) > 400:
            warnings.append(f"line {idx}: very long line")
        for pattern in BLOCKED_PATTERNS:
            if pattern.search(line):
                errors.append(f"line {idx}: blocked command pattern detected")
        for pattern in SSH_DANGEROUS_PATTERNS:
            if pattern.search(line):
                errors.append(f"line {idx}: dangerous write operation on ~/.ssh detected")

        for abs_path in re.findall(r"(/[^\s'\"]+)", line):
            if not any(abs_path.startswith(prefix) for prefix in ALLOWED_ABSOLUTE_PREFIXES):
                warnings.append(f"line {idx}: path outside preferred directories: {abs_path}")

    if "flock" not in content:
        warnings.append("No flock detected; concurrent runs may overlap")

    if env_file and env_file not in content and ".env" not in content:
        warnings.append("Script does not explicitly reference .env")

    found_bins, missing_bins = _scan_binaries(content)
    if missing_bins:
        warnings.append(f"Missing binaries in host PATH: {', '.join(missing_bins)}")

    return ScriptValidationResult(
        valid=len(errors) == 0,
        warnings=warnings,
        errors=errors,
        detected_binaries=found_bins,
        missing_binaries=missing_bins,
    )


def create_or_update_script(
    *,
    name_or_id: str,
    category: str,
    content: str,
    env_file: str | None,
    executable: bool,
    update: bool,
) -> dict[str, Any]:
    ensure_dirs()
    script_id = _normalize_script_id(name_or_id)

    validation = validate_script_content(content=content, category=category, env_file=env_file)
    if not validation["valid"]:
        raise ValueError("Script validation failed")

    db = _load_json(REDIS_SCRIPTS_KEY)
    existing = db.get(script_id)

    if update and not existing:
        raise ValueError("script_id not found")
    if (not update) and existing:
        raise ValueError("script_id already exists")

    if existing:
        category = existing["category"]

    path = _script_path(script_id=script_id, category=category)
    path.write_text(content, encoding="utf-8")

    mode = 0o700 if executable else 0o600
    os.chmod(path, mode)

    entry = {
        "script_id": script_id,
        "name": script_id,
        "category": category,
        "path": str(path),
        "env_file": env_file,
        "executable": executable,
        "chmod": oct(mode).replace("0o", ""),
        "updated_at": _now_iso(),
        "created_at": existing["created_at"] if existing else _now_iso(),
    }
    db[script_id] = entry
    _save_json(REDIS_SCRIPTS_KEY, db)
    _append_command_history(
        action="update_script" if update else "create_script",
        payload={"script_id": script_id, "category": category},
        result="ok",
    )
    return {**entry, "created": not update, "validation": validation}


def run_script(script_id: str, mode: str = "manual") -> dict[str, Any]:
    ensure_dirs()
    scripts = _load_json(REDIS_SCRIPTS_KEY)
    script = scripts.get(script_id)
    if not script:
        raise ValueError("script_id not found")

    path = Path(script["path"])
    if not path.exists():
        raise ValueError("script file missing on disk")

    validation = validate_script_content(
        content=path.read_text(encoding="utf-8"),
        category=script["category"],
        env_file=script.get("env_file"),
    )
    if not validation["valid"]:
        raise ValueError("script is no longer valid")

    job_id = f"job_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    log_path = LOGS_DIR / f"{job_id}.log"
    rc_path = LOGS_DIR / f"{job_id}.rc"

    cmd = f"{shlex.quote(str(path))} > {shlex.quote(str(log_path))} 2>&1; echo $? > {shlex.quote(str(rc_path))}"
    proc = subprocess.Popen(["/bin/bash", "-lc", cmd])

    jobs = _load_json(REDIS_JOBS_KEY)
    jobs[job_id] = {
        "job_id": job_id,
        "script_id": script_id,
        "mode": mode,
        "pid": proc.pid,
        "status": "running",
        "started_at": _now_iso(),
        "log_path": str(log_path),
        "rc_path": str(rc_path),
    }
    jobs = _trim_jobs(jobs)
    _save_json(REDIS_JOBS_KEY, jobs)
    _append_command_history(action="run_script", payload={"script_id": script_id, "job_id": job_id, "mode": mode}, result="started")

    return {"job_id": job_id, "started": True, "script_id": script_id, "status": "running"}


def get_job(job_id: str) -> dict[str, Any]:
    jobs = _load_json(REDIS_JOBS_KEY)
    job = jobs.get(job_id)
    if not job:
        raise ValueError("job_id not found")

    rc_path = Path(job["rc_path"])
    if rc_path.exists():
        rc_text = rc_path.read_text(encoding="utf-8").strip()
        try:
            rc = int(rc_text)
        except ValueError:
            rc = -1
        job["status"] = "success" if rc == 0 else "failed"
        job["exit_code"] = rc
        job.setdefault("ended_at", _now_iso())
        jobs[job_id] = job
        _save_json(REDIS_JOBS_KEY, jobs)

    return job


def get_script_logs(script_id: str, tail_lines: int = 200) -> dict[str, Any]:
    jobs = _load_json(REDIS_JOBS_KEY)
    script_jobs = [j for j in jobs.values() if j.get("script_id") == script_id]
    script_jobs.sort(key=lambda j: j.get("started_at", ""), reverse=True)

    schedule_log = LOGS_DIR / f"{script_id}.schedule.log"
    latest_job_log = Path(script_jobs[0]["log_path"]) if script_jobs else None

    log_file = latest_job_log if latest_job_log and latest_job_log.exists() else schedule_log
    if not log_file.exists():
        return {"script_id": script_id, "log_file": None, "content": "", "jobs": script_jobs[:10]}

    lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    return {
        "script_id": script_id,
        "log_file": str(log_file),
        "content": "\n".join(lines[-tail_lines:]),
        "jobs": script_jobs[:10],
    }


def _schedule_command(script_path: str, script_id: str) -> str:
    log_path = LOGS_DIR / f"{script_id}.schedule.log"
    return f'/bin/bash -lc "{shlex.quote(script_path)} >> {shlex.quote(str(log_path))} 2>&1"'


def _run_cmd(args: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run(args, capture_output=True, text=True)
    return proc.returncode, proc.stdout, proc.stderr


def create_or_update_schedule(
    *,
    script_id: str,
    schedule_type: str,
    on_calendar: str | None,
    persistent: bool,
    description: str | None,
    cron_expression: str | None,
    update: bool,
) -> dict[str, Any]:
    ensure_dirs()
    scripts = _load_json(REDIS_SCRIPTS_KEY)
    script = scripts.get(script_id)
    if not script:
        raise ValueError("script_id not found")

    db = _load_json(REDIS_SCHEDULES_KEY)
    schedule_id = f"{script_id}.{schedule_type}"
    if update and schedule_id not in db:
        raise ValueError("schedule not found")
    if (not update) and schedule_id in db:
        raise ValueError("schedule already exists")

    if schedule_type not in {"systemd_timer", "cron"}:
        raise ValueError("schedule_type must be systemd_timer or cron")

    cmd = _schedule_command(script["path"], script_id)

    warnings: list[str] = []
    if schedule_type == "systemd_timer":
        on_calendar_value = on_calendar or "daily"
        service_name = f"{script_id}.service"
        timer_name = f"{script_id}.timer"
        service_path = SYSTEMD_USER_DIR / service_name
        timer_path = SYSTEMD_USER_DIR / timer_name

        service_path.write_text(
            "\n".join(
                [
                    "[Unit]",
                    f"Description={description or f'Script runner for {script_id}'}",
                    "After=network-online.target",
                    "Wants=network-online.target",
                    "",
                    "[Service]",
                    "Type=oneshot",
                    f"ExecStart={cmd}",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        timer_path.write_text(
            "\n".join(
                [
                    "[Unit]",
                    f"Description=Timer for {script_id}",
                    "",
                    "[Timer]",
                    f"OnCalendar={on_calendar_value}",
                    f"Persistent={'true' if persistent else 'false'}",
                    f"Unit={service_name}",
                    "",
                    "[Install]",
                    "WantedBy=timers.target",
                ]
            ),
            encoding="utf-8",
        )

        code, _, err = _run_cmd(["systemctl", "--user", "daemon-reload"])
        if code != 0:
            warnings.append(f"systemd --user unavailable: {err.strip()}")
        else:
            _run_cmd(["systemctl", "--user", "enable", "--now", timer_name])

        schedule_payload = {
            "schedule_id": schedule_id,
            "script_id": script_id,
            "schedule_type": schedule_type,
            "on_calendar": on_calendar_value,
            "persistent": persistent,
            "service_unit": service_name,
            "timer_unit": timer_name,
            "enabled": True if not warnings else False,
            "description": description,
            "updated_at": _now_iso(),
        }
    else:
        cron_expr = cron_expression or "0 3 */3 * *"
        marker = f"# celery-server-schedule:{schedule_id}"
        code, out, _ = _run_cmd(["crontab", "-l"])
        lines = out.splitlines() if code == 0 else []
        cleaned = [ln for ln in lines if marker not in ln and schedule_id not in ln]
        cleaned.append(f"{cron_expr} {cmd} {marker}")

        tmp = REGISTRY_DIR / "cron.tmp"
        tmp.write_text("\n".join(cleaned) + "\n", encoding="utf-8")
        code, _, err = _run_cmd(["crontab", str(tmp)])
        tmp.unlink(missing_ok=True)
        if code != 0:
            raise ValueError(f"failed to update crontab: {err.strip()}")

        schedule_payload = {
            "schedule_id": schedule_id,
            "script_id": script_id,
            "schedule_type": schedule_type,
            "cron_expression": cron_expr,
            "enabled": True,
            "description": description,
            "updated_at": _now_iso(),
        }

    if not update:
        schedule_payload["created_at"] = _now_iso()
    else:
        schedule_payload["created_at"] = db[schedule_id].get("created_at", _now_iso())
    schedule_payload["warnings"] = warnings

    db[schedule_id] = schedule_payload
    _save_json(REDIS_SCHEDULES_KEY, db)
    _append_command_history(
        action="update_schedule" if update else "create_schedule",
        payload={"schedule_id": schedule_id, "schedule_type": schedule_type, "script_id": script_id},
        result="ok",
    )
    return schedule_payload


def set_schedule_enabled(schedule_id: str, enabled: bool) -> dict[str, Any]:
    db = _load_json(REDIS_SCHEDULES_KEY)
    schedule = db.get(schedule_id)
    if not schedule:
        raise ValueError("schedule not found")

    if schedule["schedule_type"] == "systemd_timer":
        timer_name = schedule["timer_unit"]
        cmd = ["systemctl", "--user", "enable", "--now", timer_name] if enabled else ["systemctl", "--user", "disable", "--now", timer_name]
        code, _, err = _run_cmd(cmd)
        if code != 0:
            raise ValueError(f"systemd operation failed: {err.strip()}")
    else:
        code, out, err = _run_cmd(["crontab", "-l"])
        if code != 0 and enabled:
            out = ""
        elif code != 0:
            raise ValueError(f"unable to read crontab: {err.strip()}")

        marker = f"# celery-server-schedule:{schedule_id}"
        lines = out.splitlines()
        new_lines: list[str] = []
        for line in lines:
            if marker in line:
                if enabled and line.startswith("# "):
                    new_lines.append(line[2:])
                elif (not enabled) and (not line.startswith("# ")):
                    new_lines.append("# " + line)
                else:
                    new_lines.append(line)
            else:
                new_lines.append(line)

        tmp = REGISTRY_DIR / "cron.tmp"
        tmp.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        code, _, err = _run_cmd(["crontab", str(tmp)])
        tmp.unlink(missing_ok=True)
        if code != 0:
            raise ValueError(f"failed to update crontab: {err.strip()}")

    schedule["enabled"] = enabled
    schedule["updated_at"] = _now_iso()
    db[schedule_id] = schedule
    _save_json(REDIS_SCHEDULES_KEY, db)
    _append_command_history(action="set_schedule_enabled", payload={"schedule_id": schedule_id, "enabled": enabled}, result="ok")
    return schedule


def delete_schedule(schedule_id: str) -> dict[str, Any]:
    db = _load_json(REDIS_SCHEDULES_KEY)
    schedule = db.get(schedule_id)
    if not schedule:
        raise ValueError("schedule not found")

    if schedule["schedule_type"] == "systemd_timer":
        timer_name = schedule.get("timer_unit")
        service_name = schedule.get("service_unit")
        if timer_name:
            _run_cmd(["systemctl", "--user", "disable", "--now", timer_name])
            (SYSTEMD_USER_DIR / timer_name).unlink(missing_ok=True)
        if service_name:
            (SYSTEMD_USER_DIR / service_name).unlink(missing_ok=True)
        _run_cmd(["systemctl", "--user", "daemon-reload"])
    else:
        code, out, _ = _run_cmd(["crontab", "-l"])
        if code == 0:
            marker = f"# celery-server-schedule:{schedule_id}"
            lines = [ln for ln in out.splitlines() if marker not in ln]
            tmp = REGISTRY_DIR / "cron.tmp"
            tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            _run_cmd(["crontab", str(tmp)])
            tmp.unlink(missing_ok=True)

    deleted = db.pop(schedule_id)
    _save_json(REDIS_SCHEDULES_KEY, db)
    _append_command_history(action="delete_schedule", payload={"schedule_id": schedule_id}, result="ok")
    return {"deleted": True, "schedule": deleted}


def get_schedule_status(schedule_id: str) -> dict[str, Any]:
    db = _load_json(REDIS_SCHEDULES_KEY)
    schedule = db.get(schedule_id)
    if not schedule:
        raise ValueError("schedule not found")

    status: dict[str, Any] = {"schedule_id": schedule_id, "configured": schedule, "runtime": {}}
    if schedule["schedule_type"] == "systemd_timer":
        timer_name = schedule.get("timer_unit", "")
        code, out, err = _run_cmd(["systemctl", "--user", "status", timer_name, "--no-pager"])
        status["runtime"] = {
            "available": code == 0,
            "output": out[-3000:] if out else "",
            "error": err[-1000:] if err else "",
        }
    else:
        code, out, err = _run_cmd(["crontab", "-l"])
        marker = f"# celery-server-schedule:{schedule_id}"
        lines = [ln for ln in out.splitlines() if marker in ln] if code == 0 else []
        status["runtime"] = {
            "available": code == 0,
            "matches": lines,
            "error": err[-1000:] if err else "",
        }

    return status


def get_command_history(limit: int = 100) -> dict[str, Any]:
    data = _load_json(REDIS_COMMANDS_KEY)
    items = data.get("items", [])
    if limit > 0:
        items = items[-limit:]
    return {"items": items, "max_items": data.get("max_items", MAX_REDIS_COMMANDS)}
