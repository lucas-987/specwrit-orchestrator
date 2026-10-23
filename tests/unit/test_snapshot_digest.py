from orchestrator.reconcile.digest import snapshot_digest
from support.snapshots import given


def test_equal_snapshots_built_separately_have_the_same_digest() -> None:
    first = given().milestone("M1").ticket("ALPHA-10").ready().container("ALPHA-9").build()
    second = given().milestone("M1").ticket("ALPHA-10").ready().container("ALPHA-9").build()

    assert first is not second
    assert snapshot_digest(first) == snapshot_digest(second)


def test_a_ticket_in_another_state_gives_another_digest() -> None:
    ready = given().milestone("M1").ticket("ALPHA-10").ready().build()
    blocked = given().milestone("M1").ticket("ALPHA-10").needs_human().build()

    assert snapshot_digest(ready) != snapshot_digest(blocked)


def test_the_digest_of_a_snapshot_is_the_same_in_every_process() -> None:
    snapshot = (
        given()
        .milestone("M1")
        .ticket("ALPHA-10")
        .ready()
        .container("ALPHA-3")
        .container("ALPHA-1")
        .container("ALPHA-2")
        .build()
    )

    assert (
        snapshot_digest(snapshot)
        == "1e2e504fc7e8a606809a23915d6689ba8ddb33dc05d822c1e6af21378a6012d2"
    )


def test_the_digest_is_sixty_four_hexadecimal_characters() -> None:
    digest = snapshot_digest(given().milestone("M1").ticket("ALPHA-10").ready().build())

    assert len(digest) == 64
    assert set(digest) <= set("0123456789abcdef")
