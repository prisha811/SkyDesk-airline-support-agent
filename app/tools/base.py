from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.business.policy_config import PolicyConfig
from app.errors import AppError as ToolError  # one shared error type for tools and services


@dataclass
class ToolContext:
    """Facts supplied by the BACKEND (never by the LLM)."""

    session: Session
    user_id: int
    now: datetime
    policy: PolicyConfig
    # Set by propose_cancellation: "the APP must now ask the user to confirm this".
    pending_action: dict | None = None
    # The policy-document search engine (None = policy search unavailable).
    retriever: Any = None
    # Set by create_support_ticket so the web page can show the ticket card.
    ticket: dict | None = None


__all__ = ["ToolContext", "ToolError"]