"""What the agent remembers within one chat, so follow-up questions work.

"Now break that down by month" only makes sense if the planner knows what
"that" was. So each turn keeps the question, the answer and a compact note of
the queries that produced it, and the planner sees the last few turns before
the new question.

It's deliberately small and bounded:

- Only the last few turns are kept and shown, and long answers are trimmed, so
  the prompt (and the cost) doesn't grow over a long chat.
- Questions the guard blocked and questions that failed aren't remembered. A
  prompt-injection attempt shouldn't get a second chance by sitting in the
  history.
- It lives in memory for the session only. Everything in it is already masked
  (pseudonyms, no PII), since it's built from what the agent said.
"""

from collections import deque
from dataclasses import dataclass, field

from retail_agent.application.llm import LLMMessage

DEFAULT_MAX_TURNS = 10
DEFAULT_TURNS_SHOWN = 6
MAX_ANSWER_CHARS = 1500


@dataclass(frozen=True, slots=True)
class Turn:
    question: str
    answer: str
    # Compact JSON of the query steps behind the answer, so follow-ups can build on them.
    queries: tuple[str, ...] = ()


def _trim(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 15].rstrip() + " ... (trimmed)"


@dataclass
class ConversationMemory:
    max_turns: int = DEFAULT_MAX_TURNS
    _turns: deque[Turn] = field(init=False)

    def __post_init__(self) -> None:
        if self.max_turns < 1:
            raise ValueError("max_turns must be at least 1.")
        self._turns = deque(maxlen=self.max_turns)

    def remember(self, turn: Turn) -> None:
        self._turns.append(turn)

    def recent(self, count: int = DEFAULT_TURNS_SHOWN) -> list[Turn]:
        return list(self._turns)[-count:] if count > 0 else []

    def clear(self) -> None:
        self._turns.clear()

    def __len__(self) -> int:
        return len(self._turns)

    def as_messages(self, count: int = DEFAULT_TURNS_SHOWN) -> tuple[LLMMessage, ...]:
        """The recent turns as a user/model conversation, ready to go before a new question."""
        messages: list[LLMMessage] = []
        for turn in self.recent(count):
            messages.append(LLMMessage("user", turn.question))
            reply = _trim(turn.answer, MAX_ANSWER_CHARS)
            if turn.queries:
                reply += "\n\n[queries used: " + "; ".join(turn.queries) + "]"
            messages.append(LLMMessage("model", reply))
        return tuple(messages)
