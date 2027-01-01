import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from time import perf_counter

from app.core.config import Settings
from app.embedding.assets import ModelUnavailable
from app.services.research.drafts import Claim, Draft
from app.services.research.generation import Context
from app.services.research.grounding import Policy, assess, elapsed, unavailable
from app.verification.assets import model_directory
from app.verification.model import InferenceLimit, LocalNLI


class VerificationExecutor:
    def __init__(self, settings: Settings):
        self.policy = Policy.from_settings(settings)
        # PyTorch's intra-op setting is process-wide. Share the embedding/rerank budget.
        self.model = LocalNLI(model_directory(), settings.embedding_cpu_threads)
        self.timeout = settings.nli_timeout_seconds
        self.capacity = settings.grounding_max_concurrent_requests
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="verity-nli")
        self.running: set[asyncio.Future] = set()

    def close(self) -> None:
        self.executor.shutdown(wait=False, cancel_futures=True)

    def completed(self, future: asyncio.Future) -> None:
        self.running.discard(future)
        if not future.cancelled():
            future.exception()

    async def verify(self, claims: list[Claim], context: Context, draft: Draft, prepared_ms: float):
        started = perf_counter()
        if len(self.running) >= self.capacity:
            return unavailable(self.policy, started, "verifier_busy", claims)
        cancelled = Event()
        future = asyncio.get_running_loop().run_in_executor(
            self.executor,
            assess,
            claims,
            context,
            draft.status,
            self.policy,
            self.model,
            cancelled.is_set,
            prepared_ms,
        )
        self.running.add(future)
        future.add_done_callback(self.completed)
        try:
            result = await asyncio.wait_for(asyncio.shield(future), self.timeout)
            return replace(result, duration_ms=round(elapsed(started) + prepared_ms, 2))
        except TimeoutError:
            return unavailable(self.policy, started, "verifier_timeout", claims)
        except ModelUnavailable:
            return unavailable(self.policy, started, "verifier_assets_unavailable", claims)
        except InferenceLimit:
            return unavailable(self.policy, started, "verifier_input_limit", claims)
        except (OSError, RuntimeError, ValueError, MemoryError):
            return unavailable(self.policy, started, "verifier_execution_failed", claims)
        finally:
            cancelled.set()
