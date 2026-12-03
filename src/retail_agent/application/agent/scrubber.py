"""The last check on everything the agent says, right before it's shown.

By this point there shouldn't be anything personal left: PII is refused in the
queries, customer ids are pseudonyms, and the model never saw a name or an
email. This exists for the case where all of that somehow failed, or the model
made something up that looks like personal data. It's cheap, so it always runs.

It looks for things that are easy to spot reliably: email addresses, phone
numbers, street addresses and GPS coordinates. Names can't be caught reliably
with patterns, which is why the real protection is upstream: the model never
gets them in the first place.
"""

import re
from dataclasses import dataclass

from retail_agent.domain.privacy.masking import EMAIL_PATTERN, HIDDEN_EMAIL

_PHONE = re.compile(
    # Not glued to other digits or decimals, but a full stop after it is fine.
    r"(?<![\w.])(?:\+?\d{1,3}[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]\d{3}[\s.-]\d{4}(?!\w|\.\d)"
)
# "120 Ocean Avenue Women's Pants" is a sales figure, not somewhere people live. Only words
# right after the street name count, so "742 Maple Street and buys jeans" is still hidden.
_CLOTHING = (
    r"(?:(?:wo)?men|juniors?|girls?|boys?|kids?|jackets?|jeans?|pants?|shorts|tops?|shirts?"
    r"|t-shirts?|tees?|sweaters?|hoodies?|coats?|blazers?|dress(?:es)?|skirts?|bras?|socks?"
    r"|suits?|bottoms?|tights|pantyhose|leggings?|gloves?|swimwear|items?|units?|products?"
    r"|boardshorts?|pullovers?|scar(?:f|ves)|vests?|tanks?|sunglasses|wallets?|belts?|hats?|caps?"
    r"|jocks?|briefs?|boxers?|trunks?|thongs?|pant(?:y|ies)|robes?|pajamas?|polos?|denim)"
)
_STREET = re.compile(
    r"(?<![\w-])\d{1,5}\s+"
    r"(?:(?:[A-Z][\w'-]*\s+){1,4}(?:Apt|Apartment|Suite|Ste)\b\.?\s*#?\d+\b"
    r"|(?:[A-Z][a-z]+\s+){1,3}(?:Street|St|Avenue|Ave|Road|Rd|Lane|Ln|Drive|Dr|Boulevard|Blvd|Court|Ct|Way|Place|Pl"
    r"|Terrace|Parkway|Highway|Freeway|Turnpike|Expressway|Trafficway|Skyway"
    r"|Stravenue|Overpass|Underpass|Bypass)\b\.?"
    r"(?!\s+(?:[A-Z(][^\s.,|]*\s+){0,6}(?i:" + _CLOTHING + r")\b))"
)
_COORDINATES = re.compile(r"-?\b\d{1,3}\.\d{4,}\s*,\s*-?\d{1,3}\.\d{4,}\b")

_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("email", EMAIL_PATTERN, HIDDEN_EMAIL),
    ("coordinates", _COORDINATES, "[location hidden]"),
    ("phone", _PHONE, "[phone hidden]"),
    ("address", _STREET, "[address hidden]"),
)


@dataclass(frozen=True, slots=True)
class ScrubResult:
    text: str
    # What was hidden, by kind, for logs and traces. Empty when nothing was found.
    redactions: tuple[str, ...] = ()

    @property
    def changed(self) -> bool:
        return bool(self.redactions)


class OutputScrubber:
    def scrub(self, text: str) -> ScrubResult:
        found: list[str] = []
        for kind, pattern, replacement in _RULES:
            text, count = pattern.subn(replacement, text)
            found.extend([kind] * count)
        return ScrubResult(text, tuple(found))
