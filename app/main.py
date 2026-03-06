from fastapi import FastAPI

from app.api.routes import router
from app.api.scripts_routes import scripts_router
from app.config import settings

app = FastAPI(title="celery-server", version="0.1.0")
app.include_router(router)
app.include_router(scripts_router)


@app.get("/")
def root() -> dict:
    return {
        "service": "celery-server",
        "environment": settings.app_env,
        "docs": "/docs",
    }
