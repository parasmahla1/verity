from typing import Literal

from celery import shared_task


@shared_task(name="verity.diagnostic", ignore_result=False)
def diagnostic() -> dict[str, Literal["ok"]]:
    return {"status": "ok"}
