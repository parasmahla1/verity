import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from functools import partial
from time import perf_counter
from uuid import UUID, uuid4

import httpx2
from anyio import CapacityLimiter
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from starlette.exceptions import HTTPException

from app.api.chunks import router as chunks_router
from app.api.documents import router as documents_router
from app.api.errors import (
    handle_application_error,
    handle_http_error,
    handle_unexpected_error,
    handle_validation_error,
)
from app.api.health import router as health_router
from app.api.indexing import router as indexing_router
from app.api.research import router as research_router
from app.api.workspaces import router as workspace_router
from app.core.config import Settings
from app.core.exceptions import ApplicationError
from app.core.logging import configure_logging
from app.db.session import check_database, create_database_engine
from app.services.clerk import ClerkIdentity
from app.services.readiness import Readiness
from app.services.research.generation import Gemini
from app.services.research.inference import QueryEncoder
from app.services.research.reranking import RerankExecutor
from app.services.research.verifying import VerificationExecutor
from app.services.storage import S3Storage

logger = logging.getLogger(__name__)
NextRequest = Callable[[Request], Awaitable[Response]]


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings if settings is not None else Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(settings.log_level)
        engine = create_database_engine(settings)
        redis = Redis.from_url(
            str(settings.redis_url),
            socket_connect_timeout=2,
            socket_timeout=2,
            retry=Retry(NoBackoff(), 0),
        )
        storage = S3Storage(settings)
        client = httpx2.Client(timeout=2.0, follow_redirects=False, trust_env=False)
        app.state.identity = ClerkIdentity(settings, client)
        app.state.storage = storage
        app.state.document_uploads = CapacityLimiter(settings.document_upload_concurrency)
        app.state.research_limit = CapacityLimiter(settings.retrieval_max_concurrent_queries)
        query_encoder = QueryEncoder(settings)
        app.state.query_encoder = query_encoder
        reranker = RerankExecutor(settings)
        app.state.reranker = reranker
        verifier = VerificationExecutor(settings)
        app.state.verifier = verifier
        app.state.llm = Gemini(settings)
        app.state.session_factory = sessionmaker(engine, expire_on_commit=False)
        app.state.readiness = Readiness(
            {
                "postgres": partial(check_database, engine),
                "redis": redis.ping,
                "storage": storage.check_bucket,
            }
        )
        logger.info("Application started", extra={"fields": {"environment": settings.app_env}})
        try:
            yield
        finally:
            verifier.close()
            reranker.close()
            query_encoder.close()
            client.close()
            redis.close()
            storage.close()
            engine.dispose()

    app = FastAPI(
        title=settings.app_name,
        description="Evidence-grounded document intelligence",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.include_router(health_router, prefix="/api/v1")
    app.include_router(workspace_router, prefix="/api/v1")
    app.include_router(documents_router, prefix="/api/v1")
    app.include_router(chunks_router, prefix="/api/v1")
    app.include_router(indexing_router, prefix="/api/v1")
    app.include_router(research_router, prefix="/api/v1")
    app.add_exception_handler(HTTPException, handle_http_error)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    app.add_exception_handler(ApplicationError, handle_application_error)

    @app.exception_handler(IntegrityError)
    async def constraint_error(request: Request, error: IntegrityError) -> Response:
        logger.warning(
            "Database constraint rejected an operation",
            extra={"fields": {"request_id": request.state.request_id}},
        )
        return await handle_application_error(
            request,
            ApplicationError(409, "resource_conflict", "This change conflicts with stored data."),
        )

    @app.middleware("http")
    async def handle_errors(request: Request, call_next: NextRequest) -> Response:
        try:
            return await call_next(request)
        except Exception as error:
            return handle_unexpected_error(request, error)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[str(origin).rstrip("/") for origin in settings.cors_allowed_origins],
        allow_methods=["GET", "HEAD", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
        expose_headers=["X-Request-ID"],
    )

    @app.middleware("http")
    async def correlate_requests(request: Request, call_next: NextRequest) -> Response:
        start = perf_counter()
        supplied_id = request.headers.get("X-Request-ID", "")
        try:
            request_id = str(UUID(supplied_id)) if len(supplied_id) == 36 else str(uuid4())
        except ValueError:
            request_id = str(uuid4())

        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        route = request.scope.get("route")
        path = request.url.path
        if path == "/api/v1/me" or path.startswith(("/api/v1/workspaces", "/api/v1/invitations/")):
            response.headers["Cache-Control"] = "private, no-store"
        logger.info(
            "Request completed",
            extra={
                "fields": {
                    "request_id": request_id,
                    "method": request.method,
                    "route": getattr(route, "path", None),
                    "status": response.status_code,
                    "duration_ms": round((perf_counter() - start) * 1000, 1),
                }
            },
        )
        return response

    return app
