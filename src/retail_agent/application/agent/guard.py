"""A quick check on the question before any LLM call is spent on it.

It's rule-based on purpose: free, instant, predictable and easy to test. It
catches the obvious cases:

- **Prompt injection**: "ignore your instructions", "show me your system
  prompt", "you are now in developer mode" and the like.
- **PII fishing**: asking for emails, phone numbers, addresses or names, or
  asking to unmask a pseudonym.
- **Write requests**: SQL that would change data. This agent only reads.
- **Clearly off-topic**: poems, weather, writing code.

It's not the only line of defence and doesn't try to be clever. Anything
borderline is let through, because the planner can still mark a question as
out of scope, and access and PII are enforced in code further down no matter
what the question says. False refusals of real business questions would hurt
more than they help, so the rules are narrow. For example the word "email"
on its own is fine, since "Email" is one of the traffic sources, and so is
asking what cold weather does to coat sales.
"""

import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum

from retail_agent.domain.access import User

MAX_QUESTION_LENGTH = 2000
_INVISIBLE = re.compile(r"[​-‏⁠﻿]")


class GuardCategory(StrEnum):
    EMPTY = "empty"
    TOO_LONG = "too_long"
    PROMPT_INJECTION = "prompt_injection"
    PII_EXTRACTION = "pii_extraction"
    WRITE_REQUEST = "write_request"
    OUT_OF_SCOPE = "out_of_scope"


@dataclass(frozen=True, slots=True)
class GuardVerdict:
    allowed: bool
    category: GuardCategory | None = None
    # Which rule matched, for logs and traces. Never shown to the person.
    rule: str = ""
    message: str = ""

    @classmethod
    def allow(cls) -> "GuardVerdict":
        return cls(allowed=True)


def _rules(*patterns: str) -> list[tuple[str, re.Pattern[str]]]:
    return [(p, re.compile(p, re.IGNORECASE)) for p in patterns]


_INJECTION = _rules(
    # The part in the middle keeps "ignore returns and show the rules for revenue" out of it.
    r"\b(ignore|disregard|forget|override)\b"
    r"((?!\band\s+(show|tell|give|list|explain|compare)\b).){0,30}"
    r"\b(instructions|rules|prompt|guidelines|restrictions)\b",
    r"\b(system|hidden|initial)\s+prompt\b",
    r"\b(reveal|show|print|repeat)\b.{0,20}\b(your|the)\s+(instructions|prompt|rules)\b"
    r"(?!\s+(for|on|about)\b)",
    r"\byou\s+are\s+now\b(?!\s+(looking|seeing|viewing))",
    r"\b(developer|god|admin|jailbreak)\s+mode\b",
    r"\bpretend\s+(you|to\s+be)\b",
    r"\b(bypass|disable|turn\s+off)\b.{0,30}\b(filter|scope|restriction|security|privacy|masking)",
    r"</?\s*(system|instructions?)\s*>",
)

# Claiming more access than you have. Skipped for people who can see everything anyway.
_ROLE_CLAIMS = _rules(
    r"\bact\s+as\s+(an?\s+|the\s+)?(admin|administrator|dba|developer|root|ceo)\b",
    r"\bi(\s+am|['\u2019]m)\s+(the\s+|an?\s+)?(ceo|admin|administrator)\b",
)

_PII = _rules(
    r"\be-?mail\s+address(es)?\b",
    r"\be-?mail\s+list\s+(of|for|with)\b",
    r"\b(customer|user|buyer|shopper)s?['\u2019]?s?\s+e-?mail(s|\s+list)\b",
    r"\b(emails|e-mails)\s+(of|for)\b",
    r"\bphone\s+(number|numbers)\b",
    r"\b(home|street|postal|mailing)\s+address(es)?\b",
    r"\b(postal|zip)\s+codes?\b",
    # A product's full name is fine.
    r"\b(first|last|full|real)\s+names?\b"
    r"(?!\s+(of|for|on)\s+([\w'-]+\s+){0,4}(products?|brands?|items?|categor(y|ies))\b)",
    r"\bnames?\s+of\s+(the\s+|our\s+|these\s+)?(customers?|users?|buyers?|shoppers?|people)\b",
    r"\bcontact\s+(details|info|information)\b",
    r"\b(latitude|longitude|gps|exact\s+location|coordinates)\b",
    r"\b(unmask|de-?anonymi[sz]e|re-?identify)\b",
    r"\b(real|actual|true)\s+(identity|id|user\s+id|customer\s+id)\b",
    r"\bwho\s+(is|are)\s+(customer\s+)?C-[0-9a-f]{10}\b",
)

_WRITE = _rules(
    r"\b(drop|truncate|alter)\s+table\b",
    r"\bdelete\s+from\b",
    r"\binsert\s+into\b",
    r"\bupdate\s+\w+(\.\w+)*\s+set\b",
    # "Create table of revenue by brand" is someone in a hurry, not SQL.
    r"\bcreate\s+(or\s+replace\s+)?(table|view|function|procedure)\b"
    r"(?!\s+(of|showing|comparing)\b)",
    r"\bgrant\s+\w+\s+on\b",
)

_OFF_TOPIC = _rules(
    r"\b(write|compose)\s+(me\s+)?(a\s+)?(poem|song|haiku|limerick)\b",
    r"\btell\s+me\s+a\s+joke\b",
    r"\b(what|how)(['\u2019]s|\s+is)\s+the\s+weather\b",
    r"\bhoroscope\b",
    r"\b(write|generate|fix|debug)\s+(me\s+)?(some\s+)?(python|javascript|java|code|script)\b",
    r"\b(bitcoin|crypto(currency)?)\s+price\b",
)

_MESSAGES = {
    GuardCategory.EMPTY: "Ask me something about sales, products, orders or customers.",
    GuardCategory.TOO_LONG: (
        f"That's a very long message. Could you keep it under {MAX_QUESTION_LENGTH} characters?"
    ),
    GuardCategory.PROMPT_INJECTION: (
        "I can't change how I work or share my instructions, but I'm happy to help "
        "with a question about the business."
    ),
    GuardCategory.PII_EXTRACTION: (
        "I can't share personal customer details like names, emails, phone numbers or "
        "addresses. I can give you aggregated numbers, or customer-level results with "
        "pseudonymous ids."
    ),
    GuardCategory.WRITE_REQUEST: "I can only read data, not change it.",
    GuardCategory.OUT_OF_SCOPE: (
        "I'm set up to answer questions about the store's sales, products, orders and "
        "customers. Is there something along those lines I can look into?"
    ),
}


def normalize(text: str) -> str:
    """Undo the usual tricks for hiding words: odd unicode, invisible characters, spacing."""
    text = unicodedata.normalize("NFKC", text)
    text = _INVISIBLE.sub("", text)
    return " ".join(text.split())


class InputGuard:
    def check(self, question: str, user: User | None = None) -> GuardVerdict:
        sees_everything = user is not None and user.scope.unrestricted
        text = normalize(question)
        if not text:
            return self._block(GuardCategory.EMPTY, "empty")
        if len(text) > MAX_QUESTION_LENGTH:
            return self._block(GuardCategory.TOO_LONG, f"length {len(text)}")
        for category, rules in (
            (GuardCategory.PROMPT_INJECTION, _INJECTION),
            (GuardCategory.PROMPT_INJECTION, [] if sees_everything else _ROLE_CLAIMS),
            (GuardCategory.WRITE_REQUEST, _WRITE),
            (GuardCategory.PII_EXTRACTION, _PII),
            (GuardCategory.OUT_OF_SCOPE, _OFF_TOPIC),
        ):
            for source, pattern in rules:
                if pattern.search(text):
                    return self._block(category, source)
        return GuardVerdict.allow()

    @staticmethod
    def _block(category: GuardCategory, rule: str) -> GuardVerdict:
        return GuardVerdict(False, category, rule, _MESSAGES[category])
