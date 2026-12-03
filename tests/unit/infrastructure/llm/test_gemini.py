"""The Gemini adapter, with the SDK replaced by a fake."""

from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, SecretStr

from retail_agent.application.llm import LLMMessage, LLMRequest, LLMResponse
from retail_agent.infrastructure.llm.gemini import GeminiClient
from retail_agent.shared.errors import ConfigurationError, ExternalServiceError, RateLimitedError
from retail_agent.shared.settings import Settings


class Plan(BaseModel):
    intent: str
    metrics: list[str]


def reply(text: str) -> types.GenerateContentResponse:
    return types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(role="model", parts=[types.Part(text=text)]),
                finish_reason=types.FinishReason.STOP,
            )
        ],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=120, candidates_token_count=30
        ),
        model_version="gemini-test-001",
    )


@dataclass
class FakeModels:
    result: types.GenerateContentResponse | Exception
    calls: list[dict[str, Any]] = field(default_factory=list)

    def generate_content(self, **kwargs: Any) -> types.GenerateContentResponse:
        self.calls.append(kwargs)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@dataclass
class FakeGenai:
    models: FakeModels


def gemini(result: types.GenerateContentResponse | Exception) -> tuple[GeminiClient, FakeModels]:
    models = FakeModels(result)
    return GeminiClient(FakeGenai(models), "gemini-main"), models  # type: ignore[arg-type]


REQUEST = LLMRequest(
    system="You are a retail analyst.",
    messages=(LLMMessage("user", "Revenue last month?"), LLMMessage("model", "Which brand?")),
    purpose="plan",
)


def test_sends_the_system_prompt_and_conversation() -> None:
    client, models = gemini(reply("hello"))

    client.generate(REQUEST)

    call = models.calls[0]
    assert call["model"] == "gemini-main"
    assert [c.role for c in call["contents"]] == ["user", "model"]
    assert call["contents"][0].parts[0].text == "Revenue last month?"
    assert call["config"].system_instruction == "You are a retail analyst."
    assert call["config"].temperature == 0.0
    assert call["config"].response_mime_type is None


def test_returns_text_with_usage_numbers() -> None:
    client, _ = gemini(reply("Revenue was $1.2M."))

    response = client.generate(REQUEST)

    assert response.text == "Revenue was $1.2M."
    assert response.model == "gemini-test-001"
    assert (response.input_tokens, response.output_tokens) == (120, 30)
    assert response.attempts == ("gemini-main",)


def test_structured_requests_ask_for_json_in_the_right_shape() -> None:
    client, models = gemini(reply('{"intent": "metrics", "metrics": ["revenue"]}'))

    response = client.generate(LLMRequest.ask("sys", "q", response_schema=Plan))

    config = models.calls[0]["config"]
    assert config.response_mime_type == "application/json"
    assert config.response_json_schema["properties"]["metrics"]["type"] == "array"
    assert response.parse(Plan) == Plan(intent="metrics", metrics=["revenue"])


def test_a_reply_in_the_wrong_shape_is_a_retryable_error() -> None:
    with pytest.raises(ExternalServiceError) as caught:
        LLMResponse(text='{"intent": 3}', model="m").parse(Plan)

    assert caught.value.retryable


def test_rate_limits_carry_the_wait_gemini_asked_for() -> None:
    error = genai_errors.ClientError(
        429,
        {
            "error": {
                "code": 429,
                "status": "RESOURCE_EXHAUSTED",
                "message": "quota",
                "details": [{"retryDelay": "17s"}],
            }
        },
    )
    client, _ = gemini(error)

    with pytest.raises(RateLimitedError) as caught:
        client.generate(REQUEST)

    assert caught.value.retry_after == 17.0
    assert caught.value.retryable


@pytest.mark.parametrize("code", [500, 503, 504])
def test_server_errors_are_retryable(code: int) -> None:
    client, _ = gemini(genai_errors.ServerError(code, {"error": {"message": "down"}}))

    with pytest.raises(ExternalServiceError) as caught:
        client.generate(REQUEST)

    assert caught.value.retryable


@pytest.mark.parametrize(
    "error",
    [httpx.ReadTimeout("slow"), httpx.ConnectError("refused"), ConnectionResetError("reset")],
)
def test_timeouts_and_dropped_connections_are_retryable(error: Exception) -> None:
    client, _ = gemini(error)

    with pytest.raises(ExternalServiceError) as caught:
        client.generate(REQUEST)

    assert caught.value.retryable
    assert type(error).__name__ in caught.value.detail


def test_a_bad_key_is_a_setup_problem_not_a_retry() -> None:
    client, _ = gemini(genai_errors.ClientError(403, {"error": {"message": "bad key"}}))

    with pytest.raises(ConfigurationError) as caught:
        client.generate(REQUEST)

    assert "GEMINI_API_KEY" in caught.value.user_message


def test_bad_requests_are_not_retried() -> None:
    client, _ = gemini(genai_errors.ClientError(400, {"error": {"message": "invalid"}}))

    with pytest.raises(ExternalServiceError) as caught:
        client.generate(REQUEST)

    assert not caught.value.retryable


def test_an_empty_reply_is_an_error() -> None:
    client, _ = gemini(reply("  "))

    with pytest.raises(ExternalServiceError, match="no text"):
        client.generate(REQUEST)


def test_the_key_must_come_from_the_environment() -> None:
    with pytest.raises(ConfigurationError) as caught:
        GeminiClient.from_settings(Settings(_env_file=None, gemini_api_key=None))

    assert "GEMINI_API_KEY" in caught.value.user_message


def test_builds_a_real_sdk_client_from_settings() -> None:
    settings = Settings(_env_file=None, gemini_api_key=SecretStr("test-key"))

    client = GeminiClient.from_settings(settings)

    assert client.model == settings.gemini_model
