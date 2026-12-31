import asyncio
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter

from app.core.config import Settings
from app.core.exceptions import ApplicationError
from app.embedding.assets import ModelUnavailable, model_directory
from app.embedding.profile import BGE
from app.embedding.provider import InputTooLong, InvalidVector, provider, unit_vector


class QueryEncoder:
    def __init__(self, settings: Settings):
        self.engine = provider(model_directory(), settings.embedding_cpu_threads)
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bge-query")
        self.timeout = settings.retrieval_embedding_timeout_seconds
        self.running: asyncio.Future | None = None

    def close(self):
        self.executor.shutdown(wait=False, cancel_futures=True)

    def encode(self, question: str):
        start = perf_counter()
        configured = self.engine.get_profile()
        if configured != BGE:
            raise ModelUnavailable("The query model is incompatible.")
        before = self.engine.load_ms
        answer = self.engine.embed_query(question)
        if (
            answer.model_identifier != BGE.model
            or answer.model_revision != BGE.revision
            or not 0 < answer.input_token_count <= BGE.max_input_tokens
        ):
            raise InvalidVector("The query embedding is incompatible.")
        result = unit_vector(answer.vector)
        return result, {
            "query_embedding_ms": round((perf_counter() - start) * 1000, 2),
            "query_model_load_ms": round(self.engine.load_ms - before, 2),
            "query_native_tokens": answer.input_token_count,
        }

    async def embed(self, question: str):
        if self.running is not None and not self.running.done():
            raise ApplicationError(
                429, "embedding_busy", "Local query embedding is busy. Try again."
            )
        future = asyncio.get_running_loop().run_in_executor(self.executor, self.encode, question)
        self.running = future
        future.add_done_callback(lambda done: done.exception() if not done.cancelled() else None)
        try:
            return await asyncio.wait_for(asyncio.shield(future), self.timeout)
        except InputTooLong:
            raise ApplicationError(
                422, "question_too_long", "The question exceeds BGE's input limit."
            ) from None
        except TimeoutError:
            raise ApplicationError(
                504, "embedding_timeout", "Local query embedding timed out."
            ) from None
        except (ModelUnavailable, InvalidVector, RuntimeError):
            raise ApplicationError(
                503, "embedding_unavailable", "Local query embedding is unavailable."
            ) from None
