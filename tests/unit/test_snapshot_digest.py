import dataclasses
import os
import subprocess
import sys
from datetime import timedelta

import pytest

from orchestrator.core.model.snapshot import HoldReason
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
        == "f308ed18e8bf027aefb90aed044a657ab0ab82153a01133fda2ba1a07a468b60"
    )


def test_a_hold_changes_the_digest() -> None:
    free = given().milestone("M1").ticket("ALPHA-10").ready().build()
    held = given().milestone("M1").ticket("ALPHA-10").ready().held(HoldReason.ORPHAN).build()

    assert snapshot_digest(free) != snapshot_digest(held)


def test_an_unknown_code_host_changes_the_digest() -> None:
    known = given().milestone("M1").ticket("ALPHA-10").ready().build()
    unknown = given().milestone("M1").ticket("ALPHA-10").ready().code_host_unknown().build()

    assert snapshot_digest(known) != snapshot_digest(unknown)


def test_the_degraded_overlay_changes_the_digest() -> None:
    free = given().milestone("M1").ticket("ALPHA-10").ready().build()
    degraded = given().milestone("M1").ticket("ALPHA-10").ready().degraded_by("x").build()

    assert snapshot_digest(free) != snapshot_digest(degraded)


def test_every_hold_changes_the_digest() -> None:
    both = (
        given()
        .milestone("M1")
        .ticket("ALPHA-10")
        .held(HoldReason.ORPHAN)
        .ticket("ALPHA-11")
        .held(HoldReason.ORPHAN)
        .build()
    )
    last = given().milestone("M1").ticket("ALPHA-10").ticket("ALPHA-11").held(HoldReason.ORPHAN)

    assert snapshot_digest(both) != snapshot_digest(last.build())


def test_the_reason_of_a_hold_changes_the_digest() -> None:
    orphan = given().milestone("M1").ticket("ALPHA-10").held(HoldReason.ORPHAN).build()
    timed_out = given().milestone("M1").ticket("ALPHA-10").held(HoldReason.TIMED_OUT).build()

    assert snapshot_digest(orphan) != snapshot_digest(timed_out)


def test_the_digest_is_the_same_whatever_order_the_process_iterates_its_containers_in() -> None:
    program = (
        "import sys; sys.path.insert(0, 'tests'); "
        "from orchestrator.reconcile.digest import snapshot_digest; "
        "from support.snapshots import given; "
        "b = given().milestone('M1'); "
        "[b.container(f'ALPHA-{n}') for n in range(40)]; "
        "print(snapshot_digest(b.build()))"
    )

    digests = {
        subprocess.run(
            [sys.executable, "-c", program],
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in ("1", "2", "3")
    }

    assert len(digests) == 1


def test_the_digest_is_sixty_four_hexadecimal_characters() -> None:
    digest = snapshot_digest(given().milestone("M1").ticket("ALPHA-10").ready().build())

    assert len(digest) == 64
    assert set(digest) <= set("0123456789abcdef")


def test_a_value_with_no_json_form_is_refused_rather_than_digested() -> None:
    snapshot = given().milestone("M1").ticket("ALPHA-10").ready().build()
    unsupported = dataclasses.replace(snapshot, project=object())  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="object has no JSON form"):
        snapshot_digest(unsupported)


def test_a_release_changes_the_digest() -> None:
    free = given().milestone("M1").ticket("ALPHA-10").ready().build()
    released = (
        given().milestone("M1").ticket("ALPHA-10").ready().released_ago(timedelta(hours=1)).build()
    )

    assert snapshot_digest(free) != snapshot_digest(released)
