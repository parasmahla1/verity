from celery import Celery

from app.core.config import Settings


def create_celery_app(settings: Settings) -> Celery:
    app = Celery(
        "verity",
        broker=str(settings.celery_broker_url),
        backend=str(settings.celery_result_backend) if settings.celery_result_backend else None,
    )
    app.conf.update(
        task_routes={"verity.embed_chunks": {"queue": "embeddings"}},
        accept_content=["json"],
        task_serializer="json",
        result_serializer="json",
        task_ignore_result=True,
        result_expires=300,
        worker_concurrency=settings.celery_concurrency,
        worker_prefetch_multiplier=1,
        broker_transport_options={
            "socket_connect_timeout": 3,
            "socket_timeout": 3,
            "visibility_timeout": max(
                settings.ingestion_lease_seconds,
                settings.chunk_execution_lease_seconds,
                settings.embedding_lease_seconds,
            )
            * 2,
        },
        task_annotations={
            "verity.embed_chunks": {
                "soft_time_limit": settings.embedding_timeout_seconds,
                "time_limit": settings.embedding_timeout_seconds + 10,
            },
            "verity.chunk_document": {
                "soft_time_limit": settings.chunk_process_timeout_seconds,
                "time_limit": settings.chunk_process_timeout_seconds + 10,
            },
            "verity.ingest_document": {
                "soft_time_limit": settings.ingestion_task_soft_seconds,
                "time_limit": settings.ingestion_task_hard_seconds,
            },
        },
        task_soft_time_limit=settings.celery_task_soft_time_limit,
        task_time_limit=settings.celery_task_time_limit,
        broker_connection_retry_on_startup=True,
        broker_connection_timeout=3,
        redis_socket_connect_timeout=3,
        redis_socket_timeout=3,
        redis_retry_on_timeout=False,
    )
    app.autodiscover_tasks(["app.workers"])
    return app


celery_app = create_celery_app(Settings())
