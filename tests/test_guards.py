import pytest

from app.guards import unbacked_claims


@pytest.mark.parametrize("answer", [
    "The app will now ask you to confirm the cancellation.",
    "The app will ask you to confirm.",
    "The APP is about to prompt you to confirm this.",
])
def test_a_promised_confirmation_without_a_pending_action_is_flagged(answer):
    assert len(unbacked_claims(answer, pending_action=None)) == 1


@pytest.mark.parametrize("answer", [
    "Would you like me to create a ticket? Please confirm.",
    "A refund of INR 3900 would be requested.",
    "I can't cancel bookings myself.",
])
def test_ordinary_answers_are_not_flagged(answer):
    assert unbacked_claims(answer, pending_action=None) == []


def test_nothing_is_flagged_when_a_confirmation_really_is_pending():
    assert unbacked_claims("The app will now ask you to confirm.", pending_action={"proposal_id": 1}) == []