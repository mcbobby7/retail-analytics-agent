"""Readable, unique ids like ``rpt_3f9a1c7e2b4d``."""

import re
from uuid import uuid4

_PREFIX = re.compile(r"^[a-z]{2,6}$")


def new_id(prefix: str) -> str:
    """A short random id with a prefix that says what it's for (rpt, del, conv...)."""
    if not _PREFIX.match(prefix):
        raise ValueError(f"Id prefix should be 2-6 lowercase letters, got {prefix!r}.")
    return f"{prefix}_{uuid4().hex[:12]}"
