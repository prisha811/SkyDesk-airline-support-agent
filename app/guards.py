"""Checks that compare what the assistant SAID with what the backend knows really happened."""

import re

# "The app will now ask you to confirm", "the app is about to prompt you to confirm", ...
CONFIRMATION_CLAIM = re.compile(r"\bapp\b[^.]{0,50}\b(ask|prompt)\w*\b[^.]{0,30}\bconfirm", re.IGNORECASE)
# 'Typing "yes" confirms the cancellation', 'Reply yes to cancel', ...
TYPING_YES_CLAIM = re.compile(
    r"\b(typ(?:e|ing)|repl(?:y|ying)|say(?:ing)?)\b[^.]{0,15}\byes\b[^.]{0,60}\b(?:confirm|cancel)\w*",
    re.IGNORECASE)


def unbacked_claims(answer: str, *, pending_action: dict | None) -> list[str]:
    notices: list[str] = []
    if pending_action is None and CONFIRMATION_CLAIM.search(answer):
        notices.append(
            "The assistant said you would be asked to confirm a cancellation, but no cancellation "
            "was started. To begin one, say for example: cancel <your booking reference>.")
    if TYPING_YES_CLAIM.search(answer):
        notices.append(
            "Typing 'yes' in the chat does not confirm anything. Only the Confirm button on a "
            "proposed-action card can confirm a cancellation.")
    return notices