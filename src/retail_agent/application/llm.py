"""The port for talking to a language model, and the types that go through it.

The agent only ever sees this interface. Gemini lives behind it in
infrastructure, and so do the retry, fallback and budget wrappers, which all
implement the same interface and stack on top of each other. Tests use a fake.
"""

from dataclasses import dataclass, field
from typing import Literal, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from retail_agent.shared.errors import ExternalServiceError

Role = Literal["user", "model"]
T = TypeVar("T", bound=BaseModel)


@dataclass(frozen=True, slots=True)
class LLMMessage:
    role: Role
    text: str


@dataclass(frozen=True, slots=True)
class LLMRequest:
    system: str
    messages: tuple[LLMMessage, ...]
    # When set, the model must reply with JSON matching this pydantic model.
    response_schema: type[BaseModel] | None = None
    temperature: float = 0.0
    max_output_tokens: int = 2048
    # What the call is for ("plan", "answer", "repair"...). Used in logs and traces.
    purpose: str = "general"

    @classmethod
    def ask(
        cls,
        system: str,
        question: str,
        *,
        response_schema: type[BaseModel] | None = None,
        purpose: str = "general",
    ) -> "LLMRequest":
        return cls(
            system,
            (LLMMessage("user", question),),
            response_schema=response_schema,
            purpose=purpose,
        )


@dataclass(frozen=True, slots=True)
class LLMResponse:
    text: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0
    # Every model that was tried, in order. More than one means a fallback happened.
    attempts: tuple[str, ...] = field(default_factory=tuple)

    def parse(self, schema: type[T]) -> T:
        try:
            return schema.model_validate_json(self.text)
        except ValidationError as error:
            raise ExternalServiceError(
                "gemini",
                f"model reply didn't match {schema.__name__}: {error}",
                retryable=True,
            ) from error


class LLMClient(Protocol):
    def generate(self, request: LLMRequest) -> LLMResponse: ...
