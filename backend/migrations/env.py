from alembic import context
from sqlalchemy import Connection

from app.core.config import Settings
from app.db.session import create_database_engine
from app.models.chunks import ChunkSet
from app.models.documents import Document
from app.models.embeddings import EmbeddingSet
from app.models.ingestion import IngestionJob
from app.models.research import Conversation

assert (
    Document.metadata
    is IngestionJob.metadata
    is ChunkSet.metadata
    is EmbeddingSet.metadata
    is Conversation.metadata
)
metadata = IngestionJob.metadata


def run_migrations() -> None:
    engine = create_database_engine(Settings())
    try:
        with engine.connect() as connection:
            migrate(connection)
    finally:
        engine.dispose()


def migrate(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=metadata)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    context.configure(dialect_name="postgresql", literal_binds=True, target_metadata=metadata)
    with context.begin_transaction():
        context.run_migrations()
elif connection := context.config.attributes.get("connection"):
    migrate(connection)
else:
    run_migrations()
