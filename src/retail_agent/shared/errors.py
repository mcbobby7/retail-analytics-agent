"""The errors the agent can raise, and what the user gets told about each one.

Every error carries two messages:

- ``user_message`` is what the CLI shows. It's written for an executive and
  never contains SQL, stack traces, table internals or anything sensitive.
- ``detail`` is for logs and traces only, so we can debug what actually happened.

``retryable`` tells the resilience layer whether trying again could help
(a rate limit or timeout) or would just waste money (a rejected query).
"""


class AgentError(Exception):
    """Base class for every error the agent raises on purpose."""

    default_user_message = "Something went wrong on my side. Please try again in a moment."
    retryable = False

    def __init__(self, detail: str = "", *, user_message: str | None = None) -> None:
        super().__init__(detail or self.default_user_message)
        self.detail = detail
        self.user_message = user_message or self.default_user_message


class ConfigurationError(AgentError):
    """Missing or invalid setup, like no Gemini key or no BigQuery credentials."""

    default_user_message = (
        "The agent isn't fully set up yet. Check the README for the required configuration."
    )


class AccessDeniedError(AgentError):
    """The user asked for data outside their brands, or for something that isn't theirs."""

    default_user_message = "You don't have access to that data."


class PrivacyViolationError(AgentError):
    """A query or result would expose personal information."""

    default_user_message = (
        "I can't share personal customer details, but I can give you aggregated numbers."
    )


class QueryRejectedError(AgentError):
    """A query failed validation before it ran (not read-only, unknown table, too costly...)."""

    default_user_message = (
        "I couldn't build a safe query for that. Could you rephrase the question?"
    )


class NotFoundError(AgentError):
    """Something the user referred to doesn't exist, like a report id."""

    default_user_message = "I couldn't find what you're referring to."


class LLMBudgetExceededError(AgentError):
    """The question used up its allowed number of LLM calls."""

    default_user_message = (
        "That one turned out to be harder than expected and I stopped before it got costly. "
        "Try breaking it into smaller questions."
    )


class ExternalServiceError(AgentError):
    """BigQuery, Gemini or another outside service failed."""

    default_user_message = (
        "One of the services I rely on isn't responding right now. Please try again shortly."
    )

    def __init__(
        self,
        service: str,
        detail: str = "",
        *,
        retryable: bool = True,
        user_message: str | None = None,
    ) -> None:
        super().__init__(detail, user_message=user_message)
        self.service = service
        self.retryable = retryable


class RateLimitedError(ExternalServiceError):
    """The service said "slow down" (HTTP 429). Worth retrying, but after a pause."""

    default_user_message = (
        "I'm getting a lot of requests through right now. Give it a few seconds and try again."
    )

    def __init__(self, service: str, detail: str = "", *, retry_after: float | None = None) -> None:
        super().__init__(service, detail, retryable=True)
        # Seconds the service asked us to wait, when it told us.
        self.retry_after = retry_after
