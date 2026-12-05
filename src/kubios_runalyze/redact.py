"""Redact secrets from text bound for logs, stdout, stderr or exceptions."""

from __future__ import annotations

import re
import urllib.parse
from typing import Iterable

_PLACEHOLDER = "[redacted]"
_PERCENT_ESCAPE = re.compile(r"%[0-9A-Fa-f]{2}")


def _lower_percent_escapes(value: str) -> str:
    return _PERCENT_ESCAPE.sub(lambda match: match.group(0).lower(), value)


def _variants(secret: str) -> set[str]:
    quoted = urllib.parse.quote(secret, safe="")
    plus = urllib.parse.quote_plus(secret, safe="")
    return {
        secret,
        quoted,
        plus,
        _lower_percent_escapes(quoted),
        _lower_percent_escapes(plus),
    }


class Redactor:
    """Replace secrets and their URL-encoded forms with ``[redacted]``."""

    def __init__(self, secrets: Iterable[str]) -> None:
        variants: set[str] = set()
        for secret in secrets:
            if secret:
                variants.update(_variants(secret))
        # Replace longer variants first so a secret that is a prefix of
        # another one cannot leave a partially visible suffix behind.
        self._variants = sorted(
            (variant for variant in variants if variant),
            key=len,
            reverse=True,
        )

    def redact(self, text: str) -> str:
        for variant in self._variants:
            if variant in text:
                text = text.replace(variant, _PLACEHOLDER)
        return text


def redact_text(text: str, secrets: Iterable[str]) -> str:
    """Convenience wrapper for one-off redaction."""

    return Redactor(secrets).redact(text)
