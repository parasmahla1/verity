import asyncio
import logging
from collections.abc import Callable, Mapping

from botocore.exceptions import BotoCoreError, ClientError
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.schemas.health import DependencyStatus

logger = logging.getLogger(__name__)
READINESS_DEADLINE_SECONDS = 3.0


class Readiness:
    def __init__(self, probes: Mapping[str, Callable[[], object]]) -> None:
        self.probes = probes
        self.in_flight: dict[str, asyncio.Task[bool]] = {}

    async def check(self) -> dict[str, DependencyStatus]:
        # Share outstanding probes across requests so a stalled dependency cannot queue more work.
        for name, probe in self.probes.items():
            task = self.in_flight.get(name)
            if task is None or task.done():
                self.in_flight[name] = asyncio.create_task(
                    asyncio.to_thread(self.run_probe, name, probe)
                )

        tasks = self.in_flight.copy()
        done, _ = await asyncio.wait(tasks.values(), timeout=READINESS_DEADLINE_SECONDS)
        return {
            name: "up" if task in done and task.result() else "down" for name, task in tasks.items()
        }

    @staticmethod
    def run_probe(name: str, probe: Callable[[], object]) -> bool:
        try:
            probe()
        except Exception as error:
            expected = isinstance(
                error, (SQLAlchemyError, RedisError, BotoCoreError, ClientError, OSError)
            )
            # A timed-out request can leave a probe running. Keep its exception out of loop logs.
            logger.log(
                logging.WARNING if expected else logging.ERROR,
                "Dependency check failed",
                extra={"fields": {"dependency": name, "error_type": type(error).__name__}},
            )
            return False
        return True
