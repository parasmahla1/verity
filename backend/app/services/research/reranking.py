import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from app.core.config import Settings
from app.core.exceptions import ApplicationError
from app.embedding.assets import ModelUnavailable
from app.reranking.assets import model_directory
from app.reranking.model import Limits, LocalReranker, RerankingLimit


def configured_limits(settings: Settings) -> Limits:
    return Limits(
        settings.reranker_batch_size,
        settings.reranker_max_candidates,
        settings.reranker_max_windows_per_candidate,
        settings.reranker_max_total_pairs,
    )


class RerankExecutor:
    def __init__(self, settings: Settings):
        self.model = LocalReranker(model_directory(), settings.embedding_cpu_threads)
        self.limits = configured_limits(settings)
        self.timeout = settings.reranker_timeout_seconds
        self.max_requests = settings.reranker_max_concurrent_requests
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bge-rerank")
        self.running: set[asyncio.Future] = set()

    def close(self):
        self.executor.shutdown(wait=False, cancel_futures=True)

    def completed(self, future: asyncio.Future):
        self.running.discard(future)
        if not future.cancelled():
            future.exception()

    async def rerank(self, question: str, passages: list[str]):
        if len(self.running) >= self.max_requests:
            raise ApplicationError(429, "reranker_busy", "The local reranker is busy. Try again.")
        cancelled = Event()
        future = asyncio.get_running_loop().run_in_executor(
            self.executor, self.model.score, question, passages, self.limits, cancelled.is_set
        )
        self.running.add(future)
        future.add_done_callback(self.completed)
        try:
            return await asyncio.wait_for(asyncio.shield(future), self.timeout)
        except RerankingLimit:
            raise ApplicationError(
                422,
                "reranker_input_limit",
                "The full query and passages exceed the reranker limits.",
            ) from None
        except TimeoutError:
            raise ApplicationError(504, "reranker_timeout", "Local reranking timed out.") from None
        except ModelUnavailable:
            raise ApplicationError(
                503,
                "reranker_unavailable",
                "Install the pinned local reranker model to use this profile.",
            ) from None
        except (MemoryError, RuntimeError, ValueError):
            raise ApplicationError(
                503, "reranking_failed", "Local reranking could not score the passages."
            ) from None
        finally:
            cancelled.set()
