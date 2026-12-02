"""Cleans query results before the model or the screen ever sees them.

The query paths already refuse to select PII, so in normal use this has one
real job: swapping customer ids for pseudonyms. Everything else here is a
safety net in case something slipped through anyway.

- **Customer ids become pseudonyms** like ``C-3f9a2b71c0``. The same id always
  gets the same pseudonym (HMAC with a secret key), so "top customers" and a
  follow-up "what did C-3f9a2b71c0 buy?" line up. Without the key you can't
  work backwards to the real id.
- **The vault** remembers which pseudonym belongs to which id, for this
  session only, so a follow-up question can be turned back into a real filter.
  It never leaves memory and never goes to the model.
- **PII columns are dropped** if one shows up in a result by name.
- **Email addresses are blanked** in any text cell.
"""

import hashlib
import hmac
import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass, field, replace

from retail_agent.domain.analytics.sql import CellValue, OutputColumn, QueryResult
from retail_agent.domain.privacy.policy import PrivacyPolicy

PSEUDONYM_PREFIX = "C-"
PSEUDONYM_PATTERN = re.compile(r"\bC-[0-9a-f]{10}\b")
EMAIL_PATTERN = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
HIDDEN_EMAIL = "[email hidden]"


class Pseudonymizer:
    """Turns a customer id into a stable pseudonym that can't be reversed without the key."""

    def __init__(self, secret: bytes | None = None) -> None:
        # Without a configured secret, pseudonyms are still stable for this run but
        # change on the next one, which is the safer default.
        self._key = secret or secrets.token_bytes(32)

    def pseudonym(self, customer_id: CellValue) -> str:
        message = f"customer:{customer_id}".encode()
        digest = hmac.new(self._key, message, hashlib.sha256).hexdigest()
        return f"{PSEUDONYM_PREFIX}{digest[:10]}"


@dataclass
class PseudonymVault:
    """Maps pseudonyms back to real ids for one session. Lives in memory only."""

    _real_ids: dict[str, CellValue] = field(default_factory=dict)

    def remember(self, pseudonym: str, real_id: CellValue) -> None:
        self._real_ids[pseudonym] = real_id

    def reveal(self, pseudonym: str) -> CellValue:
        return self._real_ids.get(pseudonym)

    def find_in(self, text: str) -> list[str]:
        """Pseudonyms mentioned in a question that this session knows about."""
        return [p for p in PSEUDONYM_PATTERN.findall(text) if p in self._real_ids]

    def __len__(self) -> int:
        return len(self._real_ids)


def scrub_text(text: str) -> str:
    return EMAIL_PATTERN.sub(HIDDEN_EMAIL, text)


class ResultMasker:
    def __init__(self, policy: PrivacyPolicy, pseudonymizer: Pseudonymizer) -> None:
        self._pseudonymizer = pseudonymizer
        self._pii_names = frozenset(c.column.lower() for c in policy.pii)

    def mask(
        self,
        result: QueryResult,
        columns: Iterable[OutputColumn],
        vault: PseudonymVault,
    ) -> QueryResult:
        to_pseudonymize = {c.name.lower() for c in columns if c.pseudonymize}
        keep = [i for i, name in enumerate(result.columns) if name.lower() not in self._pii_names]

        def clean(name: str, value: CellValue) -> CellValue:
            if value is None:
                return None
            if name.lower() in to_pseudonymize:
                pseudonym = self._pseudonymizer.pseudonym(value)
                vault.remember(pseudonym, value)
                return pseudonym
            if isinstance(value, str):
                return scrub_text(value)
            return value

        rows = tuple(tuple(clean(result.columns[i], row[i]) for i in keep) for row in result.rows)
        return replace(result, columns=tuple(result.columns[i] for i in keep), rows=rows)
