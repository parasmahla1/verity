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
                command.upgrade(alembic, "head")
                command.check(alembic)
                assert conn.scalar(text("SELECT '[1,2,3]'::vector::text")) == "[1,2,3]"
            yield database.render_as_string(hide_password=False), engine
        finally:
            engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


@pytest.fixture
def database(postgres):
    url, engine = postgres
    with engine.begin() as connection:
        connection.execute(
            text("TRUNCATE documents, workspace_invitations, workspace_members, workspaces, users")
        )
    return url, engine
