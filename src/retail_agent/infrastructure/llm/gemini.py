"""Gemini behind the LLMClient port.

The API key always comes from the environment of whoever runs the agent
(GEMINI_API_KEY or GOOGLE_API_KEY), never from the code. Structured output uses
Gemini's own JSON mode with a schema, so the reply is valid JSON in the shape
we asked for instead of something we have to scrape out of prose.

The SDK's built-in retries are switched off. Retrying, backing off and falling
back to another model are handled one level up, in one place, so we can count
every attempt against the per-question budget.
"""

import logging
import re
import time
from importlib import import_module
from importlib.util import find_spec
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from retail_agent.application.llm import LLMRequest, LLMResponse
from retail_agent.shared.errors import ConfigurationError, ExternalServiceError, RateLimitedError
from retail_agent.shared.settings import Settings

logger = logging.getLogger(__name__)

SERVICE = "gemini"
_RETRY_DELAY = re.compile(r"^(\d+(?:\.\d+)?)s$")
# Timeouts and dropped connections. The SDK lets these through as they are, and
# which of the two libraries raises them depends on what's installed.
_NETWORK_ERRORS: tuple[type[Exception], ...] = (
    OSError,
    *(import_module(name).TransportError for name in ("httpx", "httpx2") if find_spec(name)),
)
_TRANSIENT_CODES = frozenset({500, 502, 503, 504})


def _retry_after(details: Any) -> float | None:
    """Gemini says how long to wait in a RetryInfo entry, like "17s"."""
    try:
        entries = details["error"]["details"]
    except (KeyError, TypeError):
        return None
    for entry in entries if isinstance(entries, list) else []:
        match = _RETRY_DELAY.match(str(entry.get("retryDelay", "")))
        if match:
            return float(match.group(1))
    return None


def translate_error(error: genai_errors.APIError, model: str) -> Exception:
    detail = f"{model}: {error.code} {error.status or ''} {error.message or ''}".strip()
    if error.code == 429:
        return RateLimitedError(SERVICE, detail, retry_after=_retry_after(error.details))
    if error.code in (401, 403):
        return ConfigurationError(
            detail,
            user_message=(
                "Gemini rejected the API key. Check GEMINI_API_KEY in your .env file "
                "(you can get a free key at https://aistudio.google.com/apikey)."
            ),
        )
    if error.code in _TRANSIENT_CODES:
        return ExternalServiceError(SERVICE, detail, retryable=True)
    # 400 and 404 won't get better by retrying the same model, but a fallback might work.
    return ExternalServiceError(SERVICE, detail, retryable=False)


class GeminiClient:
    def __init__(self, client: genai.Client, model: str, *, timeout_seconds: float = 60) -> None:
        self._client = client
        self.model = model
        self._timeout_ms = int(timeout_seconds * 1000)

    @classmethod
    def from_settings(cls, settings: Settings, model: str | None = None) -> "GeminiClient":
        if settings.gemini_api_key is None:
            raise ConfigurationError(
                "GEMINI_API_KEY is not set",
                user_message=(
                    "There's no Gemini API key yet. Add GEMINI_API_KEY to your .env file "
                    "(a free key from https://aistudio.google.com/apikey works)."
                ),
            )
        client = genai.Client(
            api_key=settings.gemini_api_key.get_secret_value(),
            http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=1)),
        )
        return cls(
            client,
            model or settings.gemini_model,
            timeout_seconds=settings.gemini_timeout_seconds,
        )

    def _config(self, request: LLMRequest) -> types.GenerateContentConfig:
        config = types.GenerateContentConfig(
            system_instruction=request.system,
            temperature=request.temperature,
            max_output_tokens=request.max_output_tokens,
            http_options=types.HttpOptions(timeout=self._timeout_ms),
        )
        if request.response_schema is not None:
            config.response_mime_type = "application/json"
            config.response_json_schema = request.response_schema.model_json_schema()
        return config

    def generate(self, request: LLMRequest) -> LLMResponse:
        contents = [
            types.Content(role=m.role, parts=[types.Part(text=m.text)]) for m in request.messages
        ]
        started = time.perf_counter()
        try:
            response = self._client.models.generate_content(
                model=self.model, contents=contents, config=self._config(request)
            )
        except genai_errors.APIError as error:
            raise translate_error(error, self.model) from error
        except _NETWORK_ERRORS as error:
            detail = f"{self.model}: {type(error).__name__} {error}".strip()
            raise ExternalServiceError(SERVICE, detail, retryable=True) from error
        latency_ms = (time.perf_counter() - started) * 1000

        text = response.text or ""
        if not text.strip():
            reason = response.candidates[0].finish_reason if response.candidates else None
            blocked = response.prompt_feedback.block_reason if response.prompt_feedback else None
            raise ExternalServiceError(
                SERVICE,
                f"{self.model} returned no text (finish={reason}, blocked={blocked})",
                retryable=False,
            )
        usage = response.usage_metadata
        result = LLMResponse(
            text=text,
            model=response.model_version or self.model,
            input_tokens=(usage.prompt_token_count or 0) if usage else 0,
            output_tokens=(usage.candidates_token_count or 0) if usage else 0,
            latency_ms=latency_ms,
            attempts=(self.model,),
        )
        logger.debug(
            "gemini call",
            extra={
                "purpose": request.purpose,
                "model": result.model,
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
                "latency_ms": round(latency_ms),
                "schema": request.response_schema.__name__ if request.response_schema else None,
            },
        )
        return result
