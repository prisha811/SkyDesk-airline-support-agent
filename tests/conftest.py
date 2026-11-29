from datetime import datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.business.policy_config import PolicyConfig
from app.db import init_db, make_engine
from app.models import User
from app.seed import seed_database
from app.tools.base import ToolContext

# Same numbers as config/policy_config.yaml, written inline so rule tests don't
# break if you later tune the YAML.
POLICY_DICT = {
    "currency": "INR",
    "cancellation": {
        "cutoff_hours_before_departure": 2,
        "grace_period": {"hours_after_booking": 24, "min_days_before_departure": 7},
        "fares": {
            "saver": {
                "fee_inr": 300,
                "tiers": [
                    {"min_hours_before": 72, "refund_percent": 70},
                    {"min_hours_before": 24, "refund_percent": 40},
                    {"min_hours_before": 0, "refund_percent": 0},
                ],
            },
            "flex": {
                "fee_inr": 0,
                "tiers": [
                    {"min_hours_before": 72, "refund_percent": 100},
                    {"min_hours_before": 24, "refund_percent": 80},
                    {"min_hours_before": 0, "refund_percent": 50},
                ],
            },
        },
    },
}


@pytest.fixture
def policy() -> PolicyConfig:
    return PolicyConfig.model_validate(POLICY_DICT)


@pytest.fixture
def now() -> datetime:
    return datetime(2026, 1, 15, 10, 0, 0)


@pytest.fixture
def db_session(tmp_path, now):
    """A fresh, seeded throwaway database for each test."""
    engine = make_engine(f"sqlite:///{tmp_path / 'tools.db'}")
    init_db(engine)
    with Session(engine) as session:
        seed_database(session, now)
        session.commit()
        yield session
    engine.dispose()


def _ctx_for(session, email, now, policy) -> ToolContext:
    user = session.scalar(select(User).where(User.email == email))
    return ToolContext(session, user.id, now, policy)


@pytest.fixture
def riya_ctx(db_session, now, policy):
    return _ctx_for(db_session, "riya@example.com", now, policy)


@pytest.fixture
def kabir_ctx(db_session, now, policy):
    return _ctx_for(db_session, "kabir@example.com", now, policy)