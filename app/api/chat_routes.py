from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.agent import run_agent
from app.api.deps import get_current_user, get_db, too_many_requests
from app.api.schemas import (ActionBody, ActionResponse, CardOut, ChatRequest, ChatResponse,
                             PendingActionOut, SourceOut, TicketOut)
from app.guards import unbacked_claims
from app.models import User
from app.services import conversations
from app.services import tickets as ticket_service
from app.services.cancellation import (confirm_cancellation, decline_cancellation, describe_outcome,
                                       proposal_message)
from app.timeutil import utcnow
from app.tools.base import ToolContext

router = APIRouter(tags=["chat"])

@router.post("/chat", response_model=ChatResponse)
def chat(body: ChatRequest, request: Request,
         user: User = Depends(get_current_user), session: Session = Depends(get_db)):
    state = request.app.state
    if not state.chat_limiter.allow(str(user.id)):
        raise too_many_requests(60)

    conversation = conversations.get_or_create(session, user.id, body.conversation_id)
    history = conversations.load_history(session, conversation.id)  # from OUR database, not the client
    ctx = ToolContext(session, user.id, utcnow(), state.policy, retriever=state.retriever)
    result = run_agent(body.message, history, ctx, state.llm)

    # When a cancellation was proposed, the BACKEND writes the wording (amounts, "nothing is cancelled yet").
    answer = proposal_message(result.pending_action) if result.pending_action else result.answer

    items = [("user", body.message), ("assistant", answer)]

    # Compare the assistant's promises with what really happened.
    notices = unbacked_claims(answer, pending_action=result.pending_action)
    items += [("system", f"[App notice] {notice}") for notice in notices]

    ticket = result.ticket  # created by the agent's tool during this turn, if any
    if ticket is None and result.needs_escalation:
        # The assistant had to stop: the BACKEND records a ticket (no LLM involved).
        auto = ticket_service.auto_escalate(session, user.id, body.message,
                                            result.stopped_reason, utcnow())
        if auto is not None:
            ticket = ticket_service.ticket_dict(auto)
            items.append(("system", f"[App notice] Support ticket #{ticket['id']} was recorded "
                                    f"(priority {ticket['priority']}, team {ticket['assigned_team']}, "
                                    f"status {ticket['status']})."))
    conversations.add_messages(session, conversation.id, items)

    return ChatResponse(
        conversation_id=conversation.id,
        answer=answer,
        cards=[CardOut(**card) for card in result.data_cards],
        sources=[SourceOut(**source) for source in result.sources],
        invalid_citations=result.invalid_citations,
        pending_action=PendingActionOut(**result.pending_action) if result.pending_action else None,
        needs_escalation=result.needs_escalation,
        stopped_reason=result.stopped_reason,
        ticket=TicketOut(**ticket) if ticket else None,
        notices=notices,
    )


@router.post("/cancellations/{proposal_id}/confirm", response_model=ActionResponse)
def confirm(proposal_id: int, request: Request, body: ActionBody | None = None,
            user: User = Depends(get_current_user), session: Session = Depends(get_db)):
    """The confirmation button. The LLM has no way to call this."""
    result = confirm_cancellation(session, user.id, proposal_id, utcnow(), request.app.state.policy)
    message = describe_outcome(result)
    if body and body.conversation_id:
        conversations.get_or_create(session, user.id, body.conversation_id)  # ownership check
        conversations.add_messages(session, body.conversation_id,
                                   [("system", f"[App notice] {message}")])
    return ActionResponse(status="completed", message=message, result=result)


@router.post("/cancellations/{proposal_id}/decline", response_model=ActionResponse)
def decline(proposal_id: int, body: ActionBody | None = None,
            user: User = Depends(get_current_user), session: Session = Depends(get_db)):
    decline_cancellation(session, user.id, proposal_id)
    message = "Cancellation dropped. Your booking was not changed."
    if body and body.conversation_id:
        conversations.get_or_create(session, user.id, body.conversation_id)
        conversations.add_messages(session, body.conversation_id,
                                   [("system", f"[App notice] {message}")])
    return ActionResponse(status="declined", message=message)