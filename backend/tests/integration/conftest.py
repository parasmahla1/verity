import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

pytestmark = pytest.mark.integration
BACKEND = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="session")
def postgres():
    url = os.getenv("VERITY_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set VERITY_TEST_DATABASE_URL to a PostgreSQL instance for integration tests")
    base = make_url(url)
    assert base.drivername == "postgresql+psycopg"
    control = base.set(drivername="postgresql").render_as_string(hide_password=False)
    name = f"verity_it_{uuid4().hex}"
    with psycopg.connect(control, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        database = base.set(database=name)
        engine = create_engine(database, hide_parameters=True, pool_size=8)
        try:
            alembic = Config(str(BACKEND / "alembic.ini"))
            with engine.connect() as conn:
                alembic.attributes["connection"] = conn
                command.upgrade(alembic, "0001_enable_vector")
                assert conn.scalar(text("SELECT to_regclass('workspaces')")) is None
                conn.rollback()
                command.upgrade(alembic, "0003_documents")
                legacy = {
                    "user": uuid4(),
                    "workspace": uuid4(),
                    "id": uuid4(),
                    "key": "legacy-fixture.pdf",
                    "hash": "1" * 64,
                }
                conn.execute(
                    text("INSERT INTO users (id, clerk_user_id) VALUES (:user, 'legacy-test')"),
                    legacy,
                )
                conn.execute(
                    text("""
                        INSERT INTO workspaces (id, name, created_by)
                        VALUES (:workspace, 'Legacy workspace', :user)
                    """),
                    legacy,
                )
                conn.execute(
                    text("""
                        INSERT INTO documents (id, workspace_id, uploaded_by, name,
                            original_filename, storage_key, content_type, size_bytes, content_hash,
                            storage_status, ingestion_status, uploaded_at)
                        VALUES (:id, :workspace, :user, 'Legacy', 'legacy.pdf', :key,
                            'application/pdf', 120, :hash, 'uploaded', 'not_started', now())
                    """),
                    legacy,
                )
                conn.commit()
                command.upgrade(alembic, "head")
                command.check(alembic)
                assert conn.scalar(text("SELECT '[1,2,3]'::vector::text")) == "[1,2,3]"
                assert conn.execute(
                    text("""
                        SELECT storage_key, content_hash, storage_status, ingestion_status
                        FROM documents WHERE id = :id AND workspace_id = :workspace
                    """),
                    legacy,
                ).one() == (legacy["key"], legacy["hash"], "uploaded", "not_started")
                assert conn.scalar(text("SELECT count(*) FROM ingestion_jobs")) == 0
            yield database.render_as_string(hide_password=False), engine
        finally:
            engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


@pytest.fixture
def database(postgres):
    url, engine = postgres
    with engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE parsed_elements, parsed_pages, parsed_documents, ingestion_jobs, "
                "documents, workspace_invitations, workspace_members, workspaces, users"
            )
        )
    return url, engine
