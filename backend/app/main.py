from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import citations, evidence, files, health, papers, references, tasks
from app.core.config import get_settings


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app_name, version=settings.app_version)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(health.router)
    app.include_router(papers.router)
    app.include_router(tasks.router)
    app.include_router(files.router)
    app.include_router(evidence.router)
    app.include_router(citations.router)
    app.include_router(references.router)

    return app


app = create_app()
