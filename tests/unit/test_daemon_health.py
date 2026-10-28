from orchestrator.daemon.health import Health, Reason

TRACKER = Reason.TRACKER_UNREACHABLE
CODE_HOST = Reason.CODEHOST_UNREACHABLE


def test_a_project_is_not_degraded_before_its_first_failure() -> None:
    assert Health().reason("alpha") is None


def test_a_project_is_degraded_at_the_failed_reconcile_that_reaches_the_threshold() -> None:
    health = Health()

    entered = [health.failed("alpha", TRACKER, 3) for _ in range(3)]

    assert entered == [False, False, True]
    assert health.reason("alpha") is TRACKER


def test_a_project_stays_degraded_without_entering_again() -> None:
    health = Health()
    for _ in range(3):
        health.failed("alpha", TRACKER, 3)

    entered = [health.failed("alpha", TRACKER, 3) for _ in range(2)]

    assert entered == [False, False]
    assert health.reason("alpha") is TRACKER


def test_two_failures_then_a_good_reconcile_reset_the_count() -> None:
    health = Health()
    health.failed("alpha", TRACKER, 3)
    health.failed("alpha", TRACKER, 3)

    assert health.succeeded("alpha") is None
    assert [health.failed("alpha", TRACKER, 3) for _ in range(2)] == [False, False]
    assert health.reason("alpha") is None


def test_a_threshold_of_one_degrades_at_the_first_failure() -> None:
    health = Health()

    assert health.failed("alpha", TRACKER, 1) is True
    assert health.reason("alpha") is TRACKER


def test_failures_of_different_peers_in_a_row_count_together_and_the_latest_reason_stays() -> None:
    health = Health()
    health.failed("alpha", TRACKER, 2)

    assert health.failed("alpha", CODE_HOST, 2) is True
    assert health.reason("alpha") is CODE_HOST


def test_the_reason_follows_the_latest_failure_while_degraded() -> None:
    health = Health()
    health.failed("alpha", TRACKER, 1)

    assert health.failed("alpha", Reason.RECONCILE_ABANDONED, 1) is False
    assert health.reason("alpha") is Reason.RECONCILE_ABANDONED


def test_a_good_reconcile_lifts_the_overlay_and_names_the_reason_it_left() -> None:
    health = Health()
    health.failed("alpha", CODE_HOST, 1)

    assert health.succeeded("alpha") is CODE_HOST
    assert health.reason("alpha") is None
    assert health.succeeded("alpha") is None


def test_a_project_degraded_at_once_enters_once_whatever_the_threshold() -> None:
    health = Health()

    assert health.degrade("alpha", Reason.MAPPING_INVALID) is True
    assert health.reason("alpha") is Reason.MAPPING_INVALID
    assert health.degrade("alpha", TRACKER) is False
    assert health.reason("alpha") is TRACKER


def test_a_project_degraded_at_once_is_lifted_by_a_good_reconcile() -> None:
    health = Health()
    health.degrade("alpha", TRACKER)

    assert health.succeeded("alpha") is TRACKER
    assert health.reason("alpha") is None


def test_the_failures_of_a_project_do_not_count_for_another() -> None:
    health = Health()
    health.failed("alpha", TRACKER, 2)

    assert health.failed("beta", TRACKER, 2) is False
    assert health.reason("alpha") is None
    assert health.reason("beta") is None
