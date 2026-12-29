from functools import cached_property

import boto3
from botocore.client import BaseClient, Config
from botocore.exceptions import ClientError

from app.core.config import Settings


class S3Storage:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @cached_property
    def client(self) -> BaseClient:
        settings = self.settings
        return boto3.client(
            "s3",
            endpoint_url=str(settings.s3_endpoint_url) if settings.s3_endpoint_url else None,
            region_name=settings.s3_region,
            aws_access_key_id=(
                settings.s3_access_key_id.get_secret_value() if settings.s3_access_key_id else None
            ),
            aws_secret_access_key=(
                settings.s3_secret_access_key.get_secret_value()
                if settings.s3_secret_access_key
                else None
            ),
            config=Config(
                connect_timeout=2,
                read_timeout=2,
                retries={"total_max_attempts": 1},
                s3={"addressing_style": "path"} if settings.s3_endpoint_url else None,
            ),
        )

    def check_bucket(self) -> None:
        self.client.head_bucket(Bucket=self.settings.s3_bucket)

    def ensure_bucket(self) -> None:
        """Create the local development bucket with the service's private defaults."""
        try:
            self.check_bucket()
        except ClientError as error:
            if error.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
                raise
            arguments = {}
            if self.settings.s3_region != "us-east-1":
                arguments["CreateBucketConfiguration"] = {
                    "LocationConstraint": self.settings.s3_region
                }
            self.client.create_bucket(Bucket=self.settings.s3_bucket, **arguments)
        self.check_bucket()

    def close(self) -> None:
        if client := self.__dict__.get("client"):
            client.close()


def main() -> None:
    settings = Settings()
    if settings.app_env != "development" or settings.s3_endpoint_url is None:
        raise SystemExit("Bucket initialization requires a development S3 endpoint")
    storage = S3Storage(settings)
    try:
        storage.ensure_bucket()
    finally:
        storage.close()


if __name__ == "__main__":
    main()
