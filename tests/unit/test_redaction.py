"""Unit tests for secret redaction."""

from __future__ import annotations

from urllib.parse import quote, quote_plus

from kubios_runalyze.redact import Redactor, redact_text

TOKEN = "tok+en/with=odd chars&more"


def test_exact_token_is_replaced() -> None:
    assert redact_text("token is tok+en/with=odd chars&more.", [TOKEN]) == (
        "token is [redacted]."
    )


def test_repeated_occurrences_are_all_replaced() -> None:
    text = f"{TOKEN} then {TOKEN} again"
    assert redact_text(text, [TOKEN]) == "[redacted] then [redacted] again"


def test_urlencoded_variants_are_replaced() -> None:
    text = f"{quote(TOKEN, safe='')} {quote_plus(TOKEN, safe='')}"
    assert redact_text(text, [TOKEN]) == "[redacted] [redacted]"


def test_lowercase_percent_encoding_is_replaced() -> None:
    encoded = quote(TOKEN, safe="").lower()
    assert redact_text(encoded, [TOKEN]) == "[redacted]"


def test_unicode_token_is_replaced_in_encoded_form() -> None:
    token = "tökén"
    assert redact_text(quote(token, safe=""), [token]) == "[redacted]"


def test_longest_secret_wins() -> None:
    assert redact_text("abcdef", ["abc", "abcdef"]) == "[redacted]"


def test_empty_secrets_are_ignored() -> None:
    assert redact_text("plain text", ["", "   "]) == "plain text"


def test_text_without_secret_is_unchanged() -> None:
    assert redact_text("nothing to see", [TOKEN]) == "nothing to see"


def test_redactor_can_be_reused() -> None:
    redactor = Redactor([TOKEN])
    assert redactor.redact(f"a {TOKEN}") == "a [redacted]"
    assert redactor.redact(f"b {TOKEN}") == "b [redacted]"


def test_secrets_are_not_partially_leaked() -> None:
    text = f"prefix{TOKEN}suffix"
    redacted = redact_text(text, [TOKEN])
    assert TOKEN not in redacted
    assert redacted == "prefix[redacted]suffix"
