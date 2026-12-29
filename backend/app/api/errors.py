import logging
from http import HTTPStatus

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app.core.exceptions import ApplicationError

logger = logging.getLogger(__name__)


def error_response(
    request: Request,
    status_code: int,
    message: str,
    headers: dict[str, str] | None = None,
    code: str | None = None,
    details: dict[str, str] | None = None,
) -> JSONResponse:
    error: dict[str, str | dict[str, str]] = {
        "code": code or f"http_{status_code}",
        "message": message,
        "request_id": request.state.request_id,
    }
    if details is not None:
        error["details"] = details
    return JSONResponse(
        status_code=status_code,
        headers=headers,
        content={"error": error},
    )


async def handle_http_error(request: Request, error: HTTPException) -> JSONResponse:
    try:
        message = HTTPStatus(error.status_code).phrase
    except ValueError:
        message = "Request failed"
    return error_response(request, error.status_code, message, error.headers)


async def handle_validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
    return error_response(request, 422, "Request validation failed")


async def handle_application_error(request: Request, error: ApplicationError) -> JSONResponse:
    headers = {"WWW-Authenticate": "Bearer"} if error.status == 401 else None
    return error_response(
        request, error.status, str(error), headers, code=error.code, details=error.details
    )


def handle_unexpected_error(request: Request, error: Exception) -> JSONResponse:
    logger.error(
        "Unhandled application error",
        extra={
            "fields": {"request_id": request.state.request_id, "error_type": type(error).__name__}
        },
    )
    return error_response(request, 500, "Internal server error")
