from typing import Literal

from pydantic import BaseModel

DependencyStatus = Literal["up", "down"]


class LivenessResponse(BaseModel):
    status: Literal["ok"] = "ok"


class ReadinessResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: dict[str, DependencyStatus]
