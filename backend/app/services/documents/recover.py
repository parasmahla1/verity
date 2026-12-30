import argparse
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from app.core.config import Settings
from app.core.exceptions import ApplicationError
from app.db.session import create_database_engine
from app.services.documents.lifecycle import (
    incomplete_documents,
    reconcile_document,
    recovery_cutoff,
)
from app.services.storage import S3Storage, StorageError


def main() -> int:
    parser = argparse.ArgumentParser(description="Reconcile incomplete Verity document operations.")
    parser.add_argument("--limit", type=int, choices=range(1, 1001), default=100, metavar="1-1000")
    parser.add_argument("--document-id", type=UUID)
    options = parser.parse_args()
    settings = Settings()
    engine = create_database_engine(settings)
    storage = S3Storage(settings)
    failed = False
    try:
        cutoff = recovery_cutoff(settings)
        for workspace_id, document_id, digest in incomplete_documents(
            engine, cutoff, options.limit, options.document_id
        ):
            try:
                outcome = reconcile_document(
                    engine, storage, workspace_id, document_id, digest, cutoff, settings
                )
            except (ApplicationError, SQLAlchemyError, StorageError):
                outcome = "unconfirmed"
                failed = True
            print(f"{document_id} {outcome}")
    except SQLAlchemyError:
        print("Could not read incomplete document operations.")
        failed = True
    finally:
        storage.close()
        engine.dispose()
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
