from app.workers.celery_app import celery_app


def verify_worker() -> str:
    if not celery_app.conf.result_backend:
        raise RuntimeError("CELERY_RESULT_BACKEND is required for the diagnostic")
    celery_app.loader.import_default_modules()
    task = celery_app.tasks["verity.diagnostic"]
    result = task.apply_async(retry=False)
    if result.get(timeout=20) != {"status": "ok"}:
        raise RuntimeError("Unexpected diagnostic task result")
    return result.id


if __name__ == "__main__":
    print(f"Worker completed diagnostic task {verify_worker()}")
