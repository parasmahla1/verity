from base64 import b64encode
from dataclasses import dataclass
from functools import cached_property
from typing import BinaryIO

import boto3
from botocore.client import BaseClient, Config
from botocore.exceptions import BotoCoreError, ClientError
from botocore.response import StreamingBody

from app.core.config import Settings

PDF_TYPE = "application/pdf"


class StorageError(Exception):
    pass


@dataclass(frozen=True)
class ObjectMetadata:
    size: int
    content_type: str
    content_hash: str | None


def object_metadata(response: dict) -> ObjectMetadata:
    return ObjectMetadata(
        response["ContentLength"],
        response["ContentType"],
        response.get("Metadata", {}).get("sha256"),
    )


def error_status(error: ClientError) -> int | None:
    return error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")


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
                connect_timeout=min(2, settings.storage_operation_timeout),
                read_timeout=settings.storage_operation_timeout,
                retries={"total_max_attempts": 1},
                signature_version="s3v4",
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

    def put_pdf(self, key: str, body: BinaryIO, size: int, content_hash: str) -> None:
        try:
            self.client.put_object(
                Bucket=self.settings.s3_bucket,
                Key=key,
                Body=body,
                ContentType=PDF_TYPE,
                ContentLength=size,
                Metadata={"sha256": content_hash},
                ChecksumSHA256=b64encode(bytes.fromhex(content_hash)).decode("ascii"),
                IfNoneMatch="*",
            )
        except ClientError as error:
            # A prior attempt may have completed remotely. The caller verifies the existing object.
            if error_status(error) != 412:
                raise StorageError("Object write could not be confirmed") from None
        except (BotoCoreError, OSError):
            raise StorageError("Object write could not be confirmed") from None

    def stat(self, key: str) -> ObjectMetadata | None:
        try:
            return object_metadata(self.client.head_object(Bucket=self.settings.s3_bucket, Key=key))
        except ClientError as error:
            if error_status(error) == 404:
                try:
                    self.check_bucket()
                except (ClientError, BotoCoreError, OSError):
                    raise StorageError("Object metadata could not be read") from None
                return None
            raise StorageError("Object metadata could not be read") from None
        except (BotoCoreError, OSError):
            raise StorageError("Object metadata could not be read") from None

    def download(self, key: str) -> tuple[ObjectMetadata, StreamingBody]:
        metadata, _, body = self._download(key)
        return metadata, body

    def download_range(self, key: str, start: int, end: int):
        return self._download(key, Range=f"bytes={start}-{end}")

    def _download(self, key: str, **options):
        try:
            response = self.client.get_object(Bucket=self.settings.s3_bucket, Key=key, **options)
        except (ClientError, BotoCoreError, OSError):
            raise StorageError("Object could not be opened") from None
        body = response["Body"]
        try:
            return object_metadata(response), response.get("ContentRange"), body
        except (KeyError, TypeError):
            body.close()
            raise StorageError("Object metadata could not be read") from None

    def delete(self, key: str) -> None:
        try:
            self.client.delete_object(Bucket=self.settings.s3_bucket, Key=key)
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") != "NoSuchKey":
                raise StorageError("Object removal could not be confirmed") from None
        except (BotoCoreError, OSError):
            raise StorageError("Object removal could not be confirmed") from None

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
