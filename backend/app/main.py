import hmac
import uuid

from fastapi.exceptions import RequestValidationError

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.api.routes import health, v1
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
            request_id = request.headers.get("x-request-id") or f"req_{uuid.uuid4().hex[:12]}"
            return JSONResponse(
                {"error": {"code": "UNAUTHORIZED", "message": "Missing or invalid API token.", "details": {}, "request_id": request_id}},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer", "X-Request-ID": request_id},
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

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request, exc):
        request_id = request.headers.get("x-request-id") or f"req_{uuid.uuid4().hex[:12]}"
        return JSONResponse(
            status_code=400,
            headers={"X-Request-ID": request_id},
            content={"error": {"code": "INVALID_ARGUMENT", "message": "Request validation failed.", "details": {"errors": exc.errors()}, "request_id": request_id}},
        )

    app.include_router(health.router)
    app.include_router(v1.router)

    return app


app = create_app()
