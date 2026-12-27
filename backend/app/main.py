"""FastAPI application entrypoint."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import math
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.routes import auth, cart, chat, eval_token, orders, profile, restaurants
from app.core.config import settings
from app.mcp_server import build_mcp_asgi_app, get_mcp_http_app, mcp_server
from app.services.guardrails import GuardrailViolationError
from app.services.llm import close_http_client


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        get_mcp_http_app()
        try:
            async with mcp_server.session_manager.run():
                yield
        finally:
            await close_http_client()

    application = FastAPI(title="Twiggy Genie API", version="0.1.0", lifespan=lifespan)

    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Accept", "X-Eval-Api-Key"],
    )

    @application.middleware("http")
    async def add_security_headers(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    @application.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        def _sanitize(obj: Any) -> Any:
            if isinstance(obj, float) and not math.isfinite(obj):
                return str(obj)
            if isinstance(obj, dict):
                return {k: _sanitize(v) for k, v in obj.items()}
            if isinstance(obj, list):
                return [_sanitize(item) for item in obj]
            return obj

        return JSONResponse(
            status_code=422,
            content={"detail": _sanitize(jsonable_encoder(exc.errors()))},
        )

    @application.exception_handler(GuardrailViolationError)
    async def guardrail_exception_handler(
        _request: Request, exc: GuardrailViolationError
    ) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_dict())

    application.include_router(auth.router, prefix="/api")
    application.include_router(profile.router, prefix="/api")
    application.include_router(eval_token.router, prefix="/api")
    application.include_router(restaurants.router, prefix="/api")
    application.include_router(restaurants.suggestions_router, prefix="/api")
    application.include_router(cart.router, prefix="/api")
    application.include_router(orders.router, prefix="/api")
    application.include_router(chat.router, prefix="/api")

    # Mount authenticated Streamable HTTP MCP server at /mcp (no 307 redirects on POST /mcp).
    mcp_asgi = build_mcp_asgi_app()
    application.add_route("/mcp", mcp_asgi, methods=["GET", "POST", "DELETE"])

    @application.get("/health", tags=["health"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return application


app = create_app()
