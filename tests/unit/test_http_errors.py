import pytest

from orchestrator.adapters.http.errors import PeerUnavailable


def test_the_message_names_the_peer_and_the_reason() -> None:
    error = PeerUnavailable("tracker", "HTTP 503", status=503)

    assert (str(error), error.peer, error.reason, error.status) == (
        "tracker did not answer: HTTP 503",
        "tracker",
        "HTTP 503",
        503,
    )


def test_the_status_is_absent_when_the_peer_sent_no_answer() -> None:
    assert PeerUnavailable("codehost", "timeout").status is None


@pytest.mark.parametrize(
    ("error", "lost"),
    [
        (PeerUnavailable("tracker", "timeout"), True),
        (PeerUnavailable("tracker", "network error"), True),
        (PeerUnavailable("tracker", "HTTP 503", 503), False),
        (PeerUnavailable("tracker", "HTTP 429", 429), False),
        (PeerUnavailable("tracker", "credentials refused (HTTP 401)", 401), False),
        (PeerUnavailable("tracker", "circuit breaker open"), False),
    ],
    ids=["timeout", "network error", "503", "429", "401", "breaker open"],
)
def test_the_answer_is_lost_only_when_the_call_may_have_reached_the_peer(
    error: PeerUnavailable, lost: bool
) -> None:
    assert error.answer_lost is lost
