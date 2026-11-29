from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import Conversation, Message
from app.timeutil import utcnow


def get_or_create(session: Session, user_id: int, conversation_id: int | None) -> Conversation:
    if conversation_id is None:
        conversation = Conversation(user_id=user_id, created_at=utcnow())
        session.add(conversation)
        session.commit()
        return conversation
    conversation = session.scalar(select(Conversation).where(
        Conversation.id == conversation_id, Conversation.user_id == user_id))
    if conversation is None:
        raise AppError("CONVERSATION_NOT_FOUND", "Conversation not found.")
    return conversation


def load_history(session: Session, conversation_id: int, limit: int = 20) -> list[dict]:
    rows = session.scalars(select(Message).where(Message.conversation_id == conversation_id)
                           .order_by(Message.id.desc()).limit(limit)).all()
    return [{"role": r.role, "content": r.content} for r in reversed(rows)]


def add_messages(session: Session, conversation_id: int, items: list[tuple[str, str]]) -> None:
    for role, content in items:
        session.add(Message(conversation_id=conversation_id, role=role, content=content,
                            created_at=utcnow()))
    session.commit()