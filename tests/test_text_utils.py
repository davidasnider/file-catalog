from src.core.text_utils import get_all_extracted_text, repair_and_load_json
from src.core.analyzer_names import (
    TEXT_EXTRACTOR_NAME,
    AUDIO_TRANSCRIBER_NAME,
    VISION_ANALYZER_NAME,
    VIDEO_ANALYZER_NAME,
    SPREADSHEET_ANALYZER_NAME,
)


def test_get_all_extracted_text_aggregation():
    ctx = {
        TEXT_EXTRACTOR_NAME: {"text": "Doc text"},
        AUDIO_TRANSCRIBER_NAME: {"text": "Spoken transcript"},
        VISION_ANALYZER_NAME: {"description": "Image description"},
        VIDEO_ANALYZER_NAME: {"visual_description": "Keyframe summary"},
    }
    result = get_all_extracted_text(ctx)

    assert "Doc text" in result
    assert "[Audio Transcript]\nSpoken transcript" in result
    assert "[Visual Description]\nImage description" in result
    assert "[Video Visual Description]\nKeyframe summary" in result

    # Check ordering (implied by content order in result)
    assert result.index("Doc text") < result.index("[Audio Transcript]")
    assert result.index("[Audio Transcript]") < result.index("[Visual Description]")
    assert result.index("[Visual Description]") < result.index(
        "[Video Visual Description]"
    )


def test_get_all_extracted_text_partial():
    ctx = {
        TEXT_EXTRACTOR_NAME: {"text": "Doc text"},
        VISION_ANALYZER_NAME: {"description": "Image description"},
    }
    result = get_all_extracted_text(ctx)

    assert "Doc text" in result
    assert "Image description" in result
    assert "[Audio Transcript]" not in result
    assert "[Video Visual Description]" not in result


def test_spreadsheet_is_used_only_without_extracted_text():
    sheet = {
        "sheet_name": "Budget",
        "total_rows": 2,
        "column_names": ["Item", "Unnamed: 1"],
        "sample_data": [{"Item": "Rent", "Unnamed: 1": "900"}, {"Item": "Food"}],
    }
    ctx = {SPREADSHEET_ANALYZER_NAME: {"sheets": [sheet]}}
    assert get_all_extracted_text(ctx) == (
        "[Spreadsheet Sample]\nSheet: Budget (2 rows read)\nColumns: Item\n"
        "Rent | 900\nFood"
    )

    ctx[TEXT_EXTRACTOR_NAME] = {"text": "Item,Cost"}
    assert get_all_extracted_text(ctx) == "Item,Cost"


def test_repair_and_load_json_basic():
    text = '{"name": "test", "value": 123}'
    assert repair_and_load_json(text) == {"name": "test", "value": 123}


def test_repair_and_load_json_markdown():
    text = '```json\n{"name": "test"}\n```'
    assert repair_and_load_json(text) == {"name": "test"}


def test_repair_and_load_json_truncated_heuristic():
    text = '{"description": "A beautiful sunset'
    result = repair_and_load_json(text)
    assert result["description"] == "A beautiful sunset"
