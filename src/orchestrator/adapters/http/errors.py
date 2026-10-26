"""The one failure the observe and act steps handle when a peer cannot be used."""

TIMEOUT = "timeout"
NETWORK_ERROR = "network error"


class PeerUnavailable(Exception):
    """A peer did not answer: timeout, network error, 5xx or 429 after the retries, an open
    breaker, or a 401 (the same credentials serve every call, so the whole peer is unusable).

    Any other HTTP answer, 4xx included, reaches the caller as an answer instead.
    """

    def __init__(self, peer: str, reason: str, status: int | None = None) -> None:
        super().__init__(f"{peer} did not answer: {reason}")
        self.peer = peer
        self.reason = reason
        self.status = status

    @property
    def answer_lost(self) -> bool:
        """The call may have reached the peer, whose answer never came back: a timeout or a
        network error. After a 5xx, a 429 or a 401 the peer answered, and an open breaker sent
        nothing."""
        return self.reason in (TIMEOUT, NETWORK_ERROR)
