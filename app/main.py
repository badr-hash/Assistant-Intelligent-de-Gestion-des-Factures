from __future__ import annotations

import secrets
from urllib.parse import urlencode

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.core.config import settings
from app.core.logging import configure_logging
from app.db.session import create_session_factory
from app.routes import router
from app.services.auth import CSRF_COOKIE_NAME, SESSION_COOKIE_NAME, get_session_email
from app.services.extraction_results import InvoiceExtractionResultConsumer


PUBLIC_PATHS = {"/login", "/logout", "/metrics", "/health", "/docs", "/openapi.json", "/redoc"}


def create_app() -> FastAPI:
    configure_logging()

    app = FastAPI(title=settings.app_name)
    app.state.settings = settings
    app.state.session_factory = create_session_factory(settings.database_url)

    settings.uploads_dir.mkdir(parents=True, exist_ok=True)

    app.mount("/static", StaticFiles(directory="app/static"), name="static")
    app.mount("/uploads", StaticFiles(directory=str(settings.uploads_dir)), name="uploads")

    app.include_router(router)

    @app.on_event("startup")
    async def start_extraction_result_consumer() -> None:
        if not settings.rabbitmq_url:
            return
        consumer = InvoiceExtractionResultConsumer(settings, app.state.session_factory)
        await consumer.start()
        app.state.extraction_result_consumer = consumer

    @app.on_event("shutdown")
    async def stop_extraction_result_consumer() -> None:
        consumer = getattr(app.state, "extraction_result_consumer", None)
        if consumer is not None:
            await consumer.stop()

    @app.middleware("http")
    async def require_admin_session(request, call_next):
        path = request.url.path
        is_public = (
            path in PUBLIC_PATHS
            or path.startswith("/static/")
            or path.startswith("/api/")
            or path.startswith("/internal/")
        )
        if is_public:
            return await call_next(request)

        admin_email = get_session_email(
            request.cookies.get(SESSION_COOKIE_NAME),
            settings.secret_key,
        )
        if (
            not admin_email
            or not settings.admin_email
            or admin_email.casefold() != settings.admin_email.casefold()
        ):
            if request.method in {"GET", "HEAD"}:
                target = path + (f"?{request.url.query}" if request.url.query else "")
                return RedirectResponse(
                    url=f"/login?{urlencode({'next': target})}",
                    status_code=303,
                )
            return RedirectResponse(url="/login", status_code=303)

        request.state.admin_email = admin_email
        csrf_token = request.cookies.get(CSRF_COOKIE_NAME)
        if not csrf_token:
            csrf_token = secrets.token_urlsafe(32)
            request.state.new_csrf_cookie = True
        request.state.csrf_token = csrf_token
        response = await call_next(request)
        if getattr(request.state, "new_csrf_cookie", False):
            response.set_cookie(
                CSRF_COOKIE_NAME,
                csrf_token,
                httponly=True,
                secure=settings.environment.casefold() in {"production", "prod"},
                samesite="strict",
                max_age=8 * 60 * 60,
                path="/",
            )
        return response

    return app


app = create_app()
