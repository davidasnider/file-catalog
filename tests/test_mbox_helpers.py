"""Tests for the message-header helpers in extract_and_cleanup_mbox.py.

Covers _extract_sort_timestamp, _get_message_id, _get_references and
_make_eml_filename — pure helpers with several branches that were previously
untested.
"""

import email
from datetime import datetime, timezone

from src.scripts.extract_and_cleanup_mbox import (
    _extract_sort_timestamp,
    _get_message_id,
    _get_references,
    _make_eml_filename,
)


def _msg(headers: str) -> email.message.Message:
    return email.message_from_string(headers)


class TestExtractSortTimestamp:
    def test_empty_header_returns_zero(self):
        assert _extract_sort_timestamp("") == 0.0

    def test_valid_tz_aware_date(self):
        ts = _extract_sort_timestamp("Mon, 15 Jan 2024 10:00:00 +0000")
        expected = datetime(2024, 1, 15, 10, tzinfo=timezone.utc).timestamp()
        assert ts == expected

    def test_naive_date_assumed_utc(self):
        # No timezone in the header -> treated as UTC, not local time.
        ts = _extract_sort_timestamp("Mon, 15 Jan 2024 10:00:00")
        expected = datetime(2024, 1, 15, 10, tzinfo=timezone.utc).timestamp()
        assert ts == expected

    def test_malformed_date_returns_zero(self):
        assert _extract_sort_timestamp("not a date at all") == 0.0


class TestGetMessageId:
    def test_strips_angle_brackets(self):
        msg = _msg("Message-ID: <abc123@example.com>\n")
        assert _get_message_id(msg) == "abc123@example.com"

    def test_bare_id_without_brackets(self):
        msg = _msg("Message-ID: abc123@example.com\n")
        assert _get_message_id(msg) == "abc123@example.com"

    def test_missing_header_returns_none(self):
        msg = _msg("Subject: Hello\n")
        assert _get_message_id(msg) is None

    def test_empty_header_returns_none(self):
        msg = _msg("Message-ID: \n")
        assert _get_message_id(msg) is None


class TestGetReferences:
    def test_in_reply_to_only(self):
        msg = _msg("In-Reply-To: <a@x.com>\n")
        assert _get_references(msg) == ["a@x.com"]

    def test_references_only(self):
        msg = _msg("References: <a@x.com> <b@x.com>\n")
        assert _get_references(msg) == ["a@x.com", "b@x.com"]

    def test_deduplicates_between_headers(self):
        msg = _msg("In-Reply-To: <a@x.com>\nReferences: <a@x.com> <b@x.com>\n")
        assert _get_references(msg) == ["a@x.com", "b@x.com"]

    def test_no_headers_returns_empty_list(self):
        msg = _msg("Subject: Hello\n")
        assert _get_references(msg) == []


class TestMakeEmlFilename:
    def test_full_headers(self):
        msg = _msg(
            "Date: Mon, 15 Jan 2024 10:00:00 +0000\n"
            "From: Jane Doe <jane.doe@example.com>\n"
            "Subject: Quarterly Report\n"
        )
        assert (
            _make_eml_filename(msg, 1)
            == "2024-01-15_0001_jane.doe_Quarterly_Report.eml"
        )

    def test_missing_subject_uses_sanitize_fallback(self):
        # NOTE: the "no_subject" fallback in _make_eml_filename is dead code:
        # _sanitize_filename("") returns "unnamed", never an empty string.
        msg = _msg(
            "Date: Mon, 15 Jan 2024 10:00:00 +0000\n"
            "From: Jane Doe <jane.doe@example.com>\n"
        )
        assert _make_eml_filename(msg, 7) == "2024-01-15_0007_jane.doe_unnamed.eml"

    def test_missing_date_and_from_use_fallbacks(self):
        msg = _msg("Subject: Hello World\n")
        assert _make_eml_filename(msg, 42) == "0000-00-00_0042_unknown_Hello_World.eml"

    def test_index_is_zero_padded_to_four_digits(self):
        msg = _msg("Subject: S\n")
        assert "_0123_" in _make_eml_filename(msg, 123)
