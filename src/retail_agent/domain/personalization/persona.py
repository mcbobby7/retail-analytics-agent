"""The persona: the tone and style the CEO wants reports written in.

It's meant to be edited by non-developers (say, every week) without a
redeploy, so it lives in config and gets reloaded while the agent runs.

A persona only shapes *how* things are written. It can't loosen any safety
rule: brand access, PII masking and deletion checks are enforced in code, not
in the prompt, so whatever ends up in the persona text can't switch them off.
"""

from dataclasses import dataclass
from datetime import datetime

MAX_INSTRUCTIONS_LENGTH = 4000


@dataclass(frozen=True, slots=True)
class Persona:
    name: str
    tone: str
    instructions: str = ""
    version: int = 1
    updated_by: str = ""
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("The persona needs a name.")
        if not self.tone.strip():
            raise ValueError("The persona needs a tone, e.g. 'confident and concise'.")
        if len(self.instructions) > MAX_INSTRUCTIONS_LENGTH:
            # Keeps prompts small, which matters on free-tier limits.
            raise ValueError(
                f"Persona instructions are limited to {MAX_INSTRUCTIONS_LENGTH} characters."
            )
        if self.version < 1:
            raise ValueError("Persona versions start at 1.")
        if self.updated_at is not None and self.updated_at.tzinfo is None:
            raise ValueError("updated_at must include a timezone.")

    @classmethod
    def default(cls) -> "Persona":
        return cls(
            name="Default analyst",
            tone="clear, concise and business-focused",
            instructions=(
                "Lead with the answer, then the numbers that support it. "
                "Explain what's driving the result and finish with practical next steps."
            ),
        )

    def as_instructions(self) -> str:
        parts = [f"Tone: {self.tone.strip()}."]
        if self.instructions.strip():
            parts.append(self.instructions.strip())
        return "\n".join(parts)
