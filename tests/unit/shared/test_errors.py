import pytest

from retail_agent.shared.errors import (
    AccessDeniedError,
    AgentError,
    ConfigurationError,
    ExternalServiceError,
    LLMBudgetExceededError,
    NotFoundError,
    PrivacyViolationError,
    QueryRejectedError,
)

ALL_ERRORS: list[type[AgentError]] = [
    ConfigurationError,
    AccessDeniedError,
    PrivacyViolationError,
    QueryRejectedError,
    NotFoundError,
    LLMBudgetExceededError,
]


@pytest.mark.parametrize("error_type", ALL_ERRORS)
def test_every_error_is_an_agent_error_with_a_friendly_default(
    error_type: type[AgentError],
) -> None:
    error = error_type()

    assert isinstance(error, AgentError)
    assert error.user_message
    assert error.retryable is False


def test_internal_detail_stays_out_of_the_user_message() -> None:
    error = QueryRejectedError("SELECT email FROM users -- blocked column 'email'")

    assert "email" not in error.user_message
    assert "SELECT" not in error.user_message
    assert error.detail == "SELECT email FROM users -- blocked column 'email'"
    assert str(error) == error.detail


def test_user_message_can_be_customised() -> None:
    error = AccessDeniedError(
        "user=mgr_1 asked for brand=Levi's", user_message="Levi's isn't one of your brands."
    )

    assert error.user_message == "Levi's isn't one of your brands."


def test_error_without_detail_still_has_a_readable_str() -> None:
    assert str(NotFoundError()) == NotFoundError.default_user_message


def test_external_service_errors_are_retryable_by_default() -> None:
    error = ExternalServiceError("gemini", "429 Too Many Requests")

    assert error.service == "gemini"
    assert error.retryable is True


def test_external_service_errors_can_be_marked_permanent() -> None:
    error = ExternalServiceError("bigquery", "403 Access Denied", retryable=False)

    assert error.retryable is False
