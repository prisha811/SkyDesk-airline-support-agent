import os
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.models import Base

DEFAULT_DATABASE_URL = "sqlite:///./skydesk.db"


def make_engine(url: str) -> Engine:
        kwargs = {}
        if url.startswith("sqlite"):
        # The web server uses several threads; wait up to 30 s instead of failing on a busy file.
            kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
        engine = create_engine(url, **kwargs)


        @event.listens_for(engine, "connect")
        def _enable_foreign_keys(dbapi_connection, _record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()
        return engine


engine = make_engine(os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL))
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def init_db(target: Engine = engine) -> None:
    """Create all tables if they don't exist. (Prototype-level; see notes below.)"""
    Base.metadata.create_all(target)


@contextmanager
def get_session() -> Iterator[Session]:
    """One session = one transaction. Commit if the block succeeds,
    roll back everything if any exception escapes."""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()