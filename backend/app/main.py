from fastapi import FastAPI

from app.api.routes import citations, evidence, health, papers, references, tasks
from app.core.config import get_settings


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app_name, version=settings.app_version)

    app.include_router(health.router)
    app.include_router(papers.router)
    app.include_router(tasks.router)
    app.include_router(evidence.router)
    app.include_router(citations.router)
    app.include_router(references.router)

    return app


app = create_app()

