import hmac

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.api.routes import agent, citations, evidence, files, health, papers, references, tasks
from app.core.config import get_settings


class ApiAuthMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, token: str | None) -> None:
        super().__init__(app)
        self.token = token

    async def dispatch(self, request, call_next):
        if not self.token or request.url.path == "/health":
            return await call_next(request)

        authorization = request.headers.get("authorization", "")
        prefix = "Bearer "
        supplied = authorization[len(prefix) :] if authorization.startswith(prefix) else ""
        if not supplied or not hmac.compare_digest(supplied, self.token):
            return JSONResponse(
                {"detail": "Missing or invalid API token."},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        return await call_next(request)


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app_name, version=settings.app_version)
    app.add_middleware(ApiAuthMiddleware, token=settings.api_auth_token)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(health.router)
    app.include_router(papers.router)
    app.include_router(papers.v1_router)
    app.include_router(tasks.router)
    app.include_router(files.router)
    app.include_router(evidence.router)
    app.include_router(agent.router)
    app.include_router(citations.router)
    app.include_router(references.router)

    return app


app = create_app()
