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
