"""Edge-case coverage for src/core/text_utils.py helpers.

Complements tests/test_text_utils.py by covering the email-parser
aggregation branch, empty/whitespace-only inputs, non-dict JSON results,
markdown escape cleanup and the last-resort truncation heuristics.
"""

import pytest

from src.core.text_utils import get_all_extracted_text, repair_and_load_json
from src.core.analyzer_names import (
    EMAIL_PARSER_NAME,
    TEXT_EXTRACTOR_NAME,
)


def test_get_all_extracted_text_email_variants():
    """Subject+body, body-only and subject-only emails are all aggregated;
    empty email dicts contribute nothing."""
    ctx = {
        EMAIL_PARSER_NAME: {
            "emails": [
                {"subject": "Hello", "body_text": "Body text"},
                {"body_text": "No subject here"},
                {},
                {"subject": "Only a subject"},
            ]
        }
    }
    result = get_all_extracted_text(ctx)

    assert "Subject: Hello\nBody text" in result
    assert "No subject here" in result
    assert "Subject: Only a subject" in result
    # Sections are separated by blank lines; the empty email adds no section.
    assert result.count("\n\n") == 2


def test_get_all_extracted_text_email_ordering_after_text():
    """Email sections come after the standard text extractor section."""
    ctx = {
        TEXT_EXTRACTOR_NAME: {"text": "Doc text"},
        EMAIL_PARSER_NAME: {
            "emails": [{"subject": "Re: Doc", "body_text": "In reply"}]
        },
    }
    result = get_all_extracted_text(ctx)

    assert result.index("Doc text") < result.index("Subject: Re: Doc")


def test_get_all_extracted_text_empty_and_whitespace_ignored():
    """Whitespace-only fields and empty email lists produce no output."""
    ctx = {
        TEXT_EXTRACTOR_NAME: {"text": "   \n  "},
        EMAIL_PARSER_NAME: {"emails": []},
    }
    assert get_all_extracted_text(ctx) == ""

    # Missing keys inside a present analyzer are also ignored.
    ctx2 = {TEXT_EXTRACTOR_NAME: {"other": "value"}}
    assert get_all_extracted_text(ctx2) == ""


def test_repair_and_load_json_non_dict_returns_empty():
    """Valid JSON that is not an object (e.g. a list) yields {}."""
    assert repair_and_load_json("[1, 2, 3]") == {}


def test_repair_and_load_json_strips_markdown_escapes():
    """Markdown escapes (\\_ and \\*) are removed before parsing."""
    text = '{"name": "\\_test \\*x\\*"}'
    assert repair_and_load_json(text) == {"name": "_test *x*"}


def test_repair_and_load_json_last_resort_heuristics(monkeypatch):
    """When json-repair itself fails, the regex heuristics extract fields."""

    def unhelpful_repair(_text):
        # Simulate a repair that returns something json.loads cannot parse.
        return ""

    import json_repair

    monkeypatch.setattr(json_repair, "repair_json", unhelpful_repair)

    truncated = (
        '{"description": "A woman standing on a beach", '
        '"adult_content_score": 3.5, "is_sfw": false'
    )
    result = repair_and_load_json(truncated)

    assert result == {
        "description": "A woman standing on a beach",
        "adult_content_score": 3.5,
        "is_sfw": False,
    }


def test_repair_and_load_json_last_resort_plain_score(monkeypatch):
    """A plain "score" key is normalized to adult_content_score as a float."""

    def unhelpful_repair(_text):
        return ""

    import json_repair

    monkeypatch.setattr(json_repair, "repair_json", unhelpful_repair)

    result = repair_and_load_json('{"score": 5, "is_sfw": TRUE')

    assert result["adult_content_score"] == 5.0
    assert result["is_sfw"] is True


def test_repair_and_load_json_last_resort_no_fields(monkeypatch):
    """Unrepairable text with no recognizable fields returns {}."""

    def unhelpful_repair(_text):
        return ""

    import json_repair

    monkeypatch.setattr(json_repair, "repair_json", unhelpful_repair)

    assert repair_and_load_json("totally not json at all") == {}


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
