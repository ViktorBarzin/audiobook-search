"""Tests for SMTP retry.

SMTP once disconnected transiently on the first attempt and surfaced as a 500
to the iOS Shortcut. These tests pin the retry behaviour.
"""

import smtplib
from unittest.mock import MagicMock

import pytest

from backend import main as bs_main


def _stub_smtp_class(side_effect_per_attempt):
    """Build a mock SMTP class whose context manager fails per-call sequence."""
    calls = {"n": 0}

    def factory(*args, **kwargs):
        calls["n"] += 1
        idx = calls["n"] - 1
        effect = side_effect_per_attempt[idx]
        ctx = MagicMock()
        if isinstance(effect, Exception):
            ctx.__enter__.side_effect = effect
        else:
            ctx.__enter__.return_value = MagicMock()
        ctx.__exit__.return_value = False
        return ctx

    factory.calls = calls
    return factory


def test_smtp_retry_succeeds_first_attempt(monkeypatch):
    factory = _stub_smtp_class([None])
    monkeypatch.setattr(smtplib, "SMTP", factory)
    monkeypatch.setattr(bs_main.time, "sleep", lambda *_: None)
    bs_main._smtp_send_with_retry(MagicMock(), max_attempts=3)
    assert factory.calls["n"] == 1


def test_smtp_retry_succeeds_after_transient_failures(monkeypatch):
    factory = _stub_smtp_class([
        smtplib.SMTPServerDisconnected("connection closed"),
        TimeoutError("banner timeout"),
        None,  # success
    ])
    monkeypatch.setattr(smtplib, "SMTP", factory)
    monkeypatch.setattr(bs_main.time, "sleep", lambda *_: None)
    bs_main._smtp_send_with_retry(MagicMock(), max_attempts=3)
    assert factory.calls["n"] == 3


def test_smtp_retry_exhausts_and_raises_last_exception(monkeypatch):
    factory = _stub_smtp_class([
        smtplib.SMTPServerDisconnected("attempt 1"),
        smtplib.SMTPServerDisconnected("attempt 2"),
        smtplib.SMTPServerDisconnected("attempt 3"),
    ])
    monkeypatch.setattr(smtplib, "SMTP", factory)
    monkeypatch.setattr(bs_main.time, "sleep", lambda *_: None)
    with pytest.raises(smtplib.SMTPServerDisconnected) as exc_info:
        bs_main._smtp_send_with_retry(MagicMock(), max_attempts=3)
    assert "attempt 3" in str(exc_info.value)
    assert factory.calls["n"] == 3


def test_smtp_retry_does_not_retry_on_non_retriable(monkeypatch):
    factory = _stub_smtp_class([smtplib.SMTPAuthenticationError(535, b"bad creds")])
    monkeypatch.setattr(smtplib, "SMTP", factory)
    monkeypatch.setattr(bs_main.time, "sleep", lambda *_: None)
    with pytest.raises(smtplib.SMTPAuthenticationError):
        bs_main._smtp_send_with_retry(MagicMock(), max_attempts=3)
    assert factory.calls["n"] == 1


