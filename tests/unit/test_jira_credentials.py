import pytest

from orchestrator.adapters.tracker_jira.credentials import (
    Credentials,
    MissingCredential,
    read_credentials,
)


def test_credentials_are_read_from_the_variables_the_configuration_names() -> None:
    environ = {"SVC_EMAIL": "service@example.org", "SVC_TOKEN": "s3cret-token"}

    assert read_credentials("SVC_EMAIL", "SVC_TOKEN", environ) == Credentials(
        "service@example.org", "s3cret-token"
    )


@pytest.mark.parametrize(
    ("environ", "named"),
    [
        pytest.param({"SVC_TOKEN": "s3cret-token"}, "SVC_EMAIL", id="email-unset"),
        pytest.param({"SVC_EMAIL": "service@example.org"}, "SVC_TOKEN", id="token-unset"),
        pytest.param({}, "SVC_EMAIL, SVC_TOKEN", id="both-unset"),
        pytest.param({"SVC_EMAIL": "", "SVC_TOKEN": "s3cret-token"}, "SVC_EMAIL", id="email-empty"),
        pytest.param(
            {"SVC_EMAIL": "service@example.org", "SVC_TOKEN": ""}, "SVC_TOKEN", id="token-empty"
        ),
    ],
)
def test_a_variable_unset_or_empty_is_reported_by_name_and_never_by_value(
    environ: dict[str, str], named: str
) -> None:
    with pytest.raises(MissingCredential) as raised:
        read_credentials("SVC_EMAIL", "SVC_TOKEN", environ)

    assert str(raised.value) == f"tracker credentials missing from the environment: {named}"


def test_the_token_does_not_appear_in_the_repr_of_the_credentials() -> None:
    credentials = Credentials("service@example.org", "s3cret-token")

    assert repr(credentials) == "Credentials(email='service@example.org')"
