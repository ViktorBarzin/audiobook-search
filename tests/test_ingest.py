"""Tests for ingest-folder file checks and publishing.

Regression: a stale .MISMATCH.epub file (154 bytes, a rate-limit error page) was
left in /cwa-book-ingest/ from a failed download, and a later unrelated job
emailed it to a Kindle. These tests pin the rules that tell a stub from a book.
"""

import os

import pytest

from backend import main as bs_main


def _write(path, content=b"x" * 100_000):
    with open(path, "wb") as f:
        f.write(content)


@pytest.fixture
def ingest(tmp_path, monkeypatch):
    monkeypatch.setattr(bs_main, "CWA_INGEST_PATH", str(tmp_path))
    return tmp_path


def test_invalid_reason_flags_mismatch(tmp_path):
    p = tmp_path / "x.MISMATCH.epub"
    p.write_bytes(b"x" * 100_000)
    assert "MISMATCH" in (bs_main._invalid_ingest_reason(p.name, str(p)) or "")


def test_invalid_reason_flags_tiny(tmp_path):
    p = tmp_path / "x.epub"
    p.write_bytes(b"too small")
    reason = bs_main._invalid_ingest_reason(p.name, str(p)) or ""
    assert "size" in reason.lower() or "small" in reason.lower()


def test_invalid_reason_passes_valid_file(tmp_path):
    p = tmp_path / "x.epub"
    p.write_bytes(b"x" * 100_000)
    assert bs_main._invalid_ingest_reason(p.name, str(p)) is None


def test_publish_ingest_file_uses_atomic_rename(ingest, monkeypatch):
    observed = {}
    real_replace = os.replace

    def inspect_replace(source, destination):
        observed["source"] = source
        observed["destination"] = destination
        observed["destination_existed"] = os.path.exists(destination)
        real_replace(source, destination)

    monkeypatch.setattr(os, "replace", inspect_replace)

    destination = bs_main._publish_ingest_file(b"complete ebook", "book.epub")

    assert observed["source"].endswith(".part")
    assert observed["destination"] == str(ingest / "book.epub")
    assert observed["destination_existed"] is False
    assert destination == str(ingest / "book.epub")
    assert (ingest / "book.epub").read_bytes() == b"complete ebook"
    assert not os.path.exists(observed["source"])


def test_prepare_audiobook_save_path_creates_writable_destination(tmp_path):
    destination = tmp_path / "Ray Dalio" / "How Countries Go Broke"

    bs_main._prepare_audiobook_save_path(str(destination))

    assert destination.is_dir()
    assert destination.stat().st_mode & 0o700 == 0o700
