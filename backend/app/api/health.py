from fastapi import APIRouter, Request, Response, status

from app.schemas.health import LivenessResponse, ReadinessResponse
from app.services.readiness import Readiness

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live")
async def live() -> LivenessResponse:
    return LivenessResponse()


@router.get(
    "/ready",
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ReadinessResponse}},
)
async def ready(request: Request, response: Response) -> ReadinessResponse:
    readiness: Readiness = request.app.state.readiness
    checks = await readiness.check()
    if all(result == "up" for result in checks.values()):
        return ReadinessResponse(status="ready", checks=checks)

    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessResponse(status="not_ready", checks=checks)
