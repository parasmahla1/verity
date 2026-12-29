"""Exercise the running Compose stack from the backend container."""

import json
from urllib.request import urlopen

from app.core.config import Settings
from app.db.session import create_database_engine
from app.services.storage import S3Storage
from app.workers.diagnostic import verify_worker
from botocore.exceptions import ClientError
from sqlalchemy import text


def get(url: str) -> tuple[int, str]:
    with urlopen(url, timeout=15) as response:
        return response.status, response.read().decode()


def main(
    api_origin: str = "http://127.0.0.1:8000", web_origin: str = "http://web:3000"
) -> None:
    status, live = get(f"{api_origin}/api/v1/health/live")
    assert status == 200 and json.loads(live) == {"status": "ok"}

    status, ready = get(f"{api_origin}/api/v1/health/ready")
    assert status == 200 and json.loads(ready) == {
        "status": "ready",
        "checks": {"postgres": "up", "redis": "up", "storage": "up"},
    }

    settings = Settings()
    engine = create_database_engine(settings)
    try:
        with engine.connect() as connection:
            assert (
                connection.execute(text("SELECT '[1,2,3]'::vector::text")).scalar_one()
                == "[1,2,3]"
            )
    finally:
        engine.dispose()

    storage = S3Storage(settings)
    try:
        storage.client.get_bucket_policy(Bucket=settings.s3_bucket)
    except ClientError as error:
        if error.response["Error"]["Code"] != "NoSuchBucketPolicy":
            raise
    else:
        raise AssertionError("The local MinIO bucket has an explicit access policy")
    finally:
        storage.close()

    task_id = verify_worker()
    status, homepage = get(f"{web_origin}/")
    assert (
        status == 200
        and "Answers you can verify." in homepage
        and "Backend online" in homepage
    )
    print(f"Infrastructure smoke test passed. Worker completed task {task_id}.")


if __name__ == "__main__":
    main()
