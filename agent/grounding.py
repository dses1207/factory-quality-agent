"""Number grounding: every number in an answer must come from a tool result or the question.

This catches the failure that matters most in a quality system: a fluent answer with a made-up
mean or Cpk. It is deliberately strict. Identifiers such as lot and machine ids are stripped
first, so their digits are not treated as measurements.
"""

from __future__ import annotations

import json
import re

IDS = re.compile(r"\b(?:L[A-Z]{4}\d{6}|[AB]-[A-Z]{3}-\d{2}|PN-\d{4}|INC-[0-9A-F]{8}|R[1-4]|P[1-3]|D[1-8])\b")
NUM = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?!\w)")


def numbers(text: str) -> set[str]:
    return {_norm(n) for n in NUM.findall(IDS.sub(" ", text))}


def _norm(n: str) -> str:
    try:
        f = float(n)
    except ValueError:
        return n
    return f"{f:.6g}"


def ungrounded(answer: str, sources: list[object], question: str = "") -> list[str]:
    """Return numbers in the answer that appear in no source. Empty list means the answer passes."""
    allowed = numbers(question)
    for s in sources:
        allowed |= numbers(s if isinstance(s, str) else json.dumps(s, ensure_ascii=False))
    # small counting words like "last 30 lots" or "2 of 3" are allowed when they are integers up to 10
    return sorted(n for n in numbers(answer) - allowed if not (n.isdigit() and int(n) <= 10))
