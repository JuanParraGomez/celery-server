# celery-server

Arquitectura mínima de backend con FastAPI + Celery + Redis orquestada con Docker Compose.

## Arquitectura

- `api`: servicio FastAPI que expone endpoints HTTP.
- `worker`: proceso Celery para ejecutar tareas asíncronas.
- `redis`: broker y backend de resultados de Celery.
- `mcp`: servidor MCP para que una IA cree/valide/programe/ejecute scripts via tools.

## Estructura

```text
app/
  api/routes.py
  celery_app.py
  config.py
  main.py
  tasks/
    __init__.py
    example_task.py
worker/
  worker.py
docker/
  Dockerfile
  Dockerfile.worker
.env.example
docker-compose.yml
requirements.txt
README.md
```

## Variables de entorno

Crea `.env` a partir de `.env.example`:

```bash
cp .env.example .env
```

Variables principales:

- `REDIS_URL`
- `APP_ENV`
- `LOG_LEVEL`
- `API_PORT`

## Ejecución local

```bash
docker compose up --build
```

API disponible en `http://localhost:${API_PORT}` (por defecto `8000`).

## Endpoints

- `GET /health`
- `POST /tasks/test`
- `GET /tasks/{task_id}`
- `POST /api/scripts`
- `PUT /api/scripts/{script_id}`
- `GET /api/scripts`
- `GET /api/scripts/{script_id}`
- `POST /api/scripts/validate`
- `POST /api/scripts/{script_id}/run`
- `GET /api/jobs/{job_id}`
- `GET /api/scripts/{script_id}/logs`
- `GET /api/commands`
- `POST /api/schedules`
- `PUT /api/schedules/{schedule_id}`
- `POST /api/schedules/{schedule_id}/enable`
- `POST /api/schedules/{schedule_id}/disable`
- `DELETE /api/schedules/{schedule_id}`
- `GET /api/schedules/{schedule_id}/status`

### Lanzar una tarea

```bash
curl -X POST http://localhost:8000/tasks/test \
  -H "Content-Type: application/json" \
  -d '{"message":"hola","sleep_seconds":2}'
```

Respuesta esperada:

```json
{"task_id":"<id>","status":"queued"}
```

### Consultar estado

```bash
curl http://localhost:8000/tasks/<task_id>
```

Estados posibles: `PENDING`, `STARTED`, `SUCCESS`, `FAILURE`, `RETRY`.

## Script Management API (Seguro)

Rutas permitidas para scripts:

- `/home/juan/Documents/infra-scripts/backup/`
- `/home/juan/Documents/scripts/deploy/`
- `/home/juan/Documents/scripts/maintenance/`

Politica aplicada:
- categoria `backup` se guarda en `infra-scripts/backup` (versionado Git)
- categorias `deploy` y `maintenance` se guardan en `scripts/` (runtime local)

Reglas clave de seguridad:

- `script_id` restringido a `^[a-zA-Z0-9_-]+$`
- `bash -n` obligatorio
- deteccion de comandos bloqueados peligrosos (`mkfs`, `dd`, `shutdown`, etc.)
- bloqueo de operaciones peligrosas sobre `~/.ssh`
- validacion de rutas absolutas fuera de prefijos permitidos (warning)
- validacion antes de crear, actualizar o ejecutar

Persistencia:

- metadata de scripts/schedules/jobs en Redis:
  - `celery-server:scripts:registry`
  - `celery-server:schedules:registry`
  - `celery-server:jobs:registry`
- logs de ejecucion en `/home/juan/Documents/logs/`
- historial de comandos limitado a los ultimos `100` en:
  - `celery-server:commands:history`

Ejemplo `POST /api/scripts`:

```json
{
  "name": "rag_backup_safe",
  "category": "backup",
  "content": "#!/usr/bin/env bash\nset -euo pipefail\n...",
  "env_file": "/home/juan/Documents/.env",
  "executable": true
}
```

## Scheduling

Soporta:

- `systemd_timer` (`systemctl --user`) cuando el entorno lo permite
- `cron` como alternativa operativa

Ejemplo:

```json
{
  "script_id": "rag_backup_safe",
  "schedule_type": "cron",
  "cron_expression": "0 3 */3 * *",
  "persistent": true,
  "description": "Backup cada 3 dias"
}
```

## MCP (Para IA)

MCP expone en `http://localhost:8082/mcp` y publica tools:

- `script_requirements`
- `validate_script`
- `create_script`
- `update_script`
- `schedule_script`
- `run_script`
- `get_job`
- `get_logs`

Flujo recomendado para IA:

1. La IA llama `script_requirements` para leer reglas.
2. La IA pega solo el contenido `.sh` en `validate_script`.
3. Si valida, llama `create_script`.
4. Define tiempo de ejecución:
  - `schedule_type=cron` + `cron_expression` (ej. `0 3 */3 * *`)
  - o `schedule_type=systemd_timer` + `on_calendar` (ej. `*-*-* 02:00:00`)
5. Lanza prueba con `run_script`.
6. Verifica con `get_job` y `get_logs`.

## Backup Recomendado

Backup de `celery-server` (Redis registry + scripts `.sh`) al VPS:

- script: `/home/juan/Documents/scripts/backup/celery_server_backup.sh`
- incluye:
  - claves Redis `celery-server:*` relevantes (scripts/schedules/jobs/commands)
  - carpetas `scripts/backup`, `scripts/deploy`, `scripts/maintenance`
- durante el backup aplica retencion de comandos para dejar solo los ultimos `100` en Redis.
