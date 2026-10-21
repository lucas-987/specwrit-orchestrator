import pytest

from orchestrator.adapters.codehost_github.token import MissingToken, read_token


def test_the_token_is_read_from_the_variable_the_configuration_names() -> None:
    assert read_token("GITHUB_TOKEN", {"GITHUB_TOKEN": "ghp-s3cret"}) == "ghp-s3cret"


@pytest.mark.parametrize(
    "environ",
    [
        pytest.param({}, id="unset"),
        pytest.param({"GITHUB_TOKEN": ""}, id="empty"),
        pytest.param({"OTHER": "ghp-s3cret"}, id="other-variable-set"),
    ],
)
def test_a_variable_unset_or_empty_is_reported_by_name_and_never_by_value(
    environ: dict[str, str],
) -> None:
    with pytest.raises(MissingToken) as raised:
        read_token("GITHUB_TOKEN", environ)

    assert str(raised.value) == "code host token missing from the environment: GITHUB_TOKEN"
    assert raised.value.variable == "GITHUB_TOKEN"
