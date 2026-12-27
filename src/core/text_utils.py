from typing import Dict, Any


from src.core.analyzer_names import (
    TEXT_EXTRACTOR_NAME,
    AUDIO_TRANSCRIBER_NAME,
    VISION_ANALYZER_NAME,
    VIDEO_ANALYZER_NAME,
    EMAIL_PARSER_NAME,
    SPREADSHEET_ANALYZER_NAME,
)


def get_spreadsheet_text(data: Dict[str, Any]) -> str:
    """Describe each sheet that SpreadsheetAnalyzer read: its size, columns and first rows."""
    sheets = []
    for sheet in data.get("sheets", []):
        # pandas names a column with no header "Unnamed: <number>".
        columns = [
            c
            for c in sheet.get("column_names", [])
            if not str(c).startswith("Unnamed: ")
        ]
        lines = [
            (
                f"Sheet: {sheet.get('sheet_name', 'unknown')} "
                f"({sheet.get('total_rows', 0)} rows read)"
            )
        ]
        if columns:
            lines.append("Columns: " + ", ".join(columns))
        for row in sheet.get("sample_data", []):
            lines.append(" | ".join(value for value in row.values() if value))
        sheets.append("\n".join(lines))
    return "\n\n".join(sheets)


def get_all_extracted_text(context: Dict[str, Any]) -> str:
    """
    Aggregates text extracted from all available analyzers in the context.
    This ensures that summaries and routing can use audio transcripts,
    video visual descriptions, and image descriptions in addition to standard text.

    The function aggregates content in the following order when present:

    1. ``TextExtractor["text"]`` (standard document / OCR text)
    2. ``EmailParser["emails"]`` (Extracted subject and body from emails)
    3. ``AudioTranscriber["text"]`` labeled as ``[Audio Transcript]``
    4. ``vision_analyzer["description"]`` labeled as ``[Visual Description]``
    5. ``video_analyzer["visual_description"]`` labeled as ``[Video Visual Description]``
    6. ``SpreadsheetAnalyzer["sheets"]`` labeled as ``[Spreadsheet Sample]``, if there is
       no ``TextExtractor`` text

    Empty or missing fields are ignored. Sections are separated by a blank line.
    """
    aggregated_parts = []

    # 1. Standard Document / OCR Text Extractor
    if TEXT_EXTRACTOR_NAME in context:
        text = context[TEXT_EXTRACTOR_NAME].get("text", "").strip()
        if text:
            aggregated_parts.append(text)

    # 2. Email Parser (robustly handles subjects and bodies)
    if EMAIL_PARSER_NAME in context:
        email_data = context[EMAIL_PARSER_NAME]
        emails = email_data.get("emails", [])
        for e in emails:
            email_parts = []
            if e.get("subject"):
                email_parts.append(f"Subject: {e['subject']}")
            if e.get("body_text"):
                email_parts.append(e["body_text"])
            if email_parts:
                aggregated_parts.append("\n".join(email_parts))

    # 3. Audio Transcriber
    if AUDIO_TRANSCRIBER_NAME in context:
        transcript = context[AUDIO_TRANSCRIBER_NAME].get("text", "").strip()
        if transcript:
            aggregated_parts.append(f"[Audio Transcript]\n{transcript}")

    # 4. Vision Analyzer (Image Descriptions)
    if VISION_ANALYZER_NAME in context:
        img_desc = context[VISION_ANALYZER_NAME].get("description", "").strip()
        if img_desc:
            aggregated_parts.append(f"[Visual Description]\n{img_desc}")

    # 5. Video Analyzer (Keyframe Descriptions)
    if VIDEO_ANALYZER_NAME in context:
        vid_desc = context[VIDEO_ANALYZER_NAME].get("visual_description", "").strip()
        if vid_desc:
            aggregated_parts.append(f"[Video Visual Description]\n{vid_desc}")

    # 6. Spreadsheet Analyzer (skipped when the full text is already included)
    if not context.get(TEXT_EXTRACTOR_NAME, {}).get("text"):
        sheets = get_spreadsheet_text(context.get(SPREADSHEET_ANALYZER_NAME, {}))
        if sheets:
            aggregated_parts.append(f"[Spreadsheet Sample]\n{sheets}")

    return "\n\n".join(aggregated_parts)


def repair_and_load_json(text: str) -> Dict[str, Any]:
    """
    Attempts to extract, repair, and parse JSON from a string.
    Useful for handling non-compliant LLM outputs.
    """
    import json
    import re
    from json_repair import repair_json

    # 1. Basic cleanup
    cleaned = text.strip()
    # Remove common markdown escapes that break JSON
    cleaned = cleaned.replace("\\_", "_").replace("\\*", "*")

    # 2. Extract JSON block if surrounded by text
    match = re.search(r"(\{.*\})", cleaned, re.DOTALL)
    if match:
        cleaned = match.group(1)

    # 3. Use json-repair to fix common issues
    repaired = repair_json(cleaned)

    # 4. Parse
    try:
        data = json.loads(repaired)
        if isinstance(data, dict):
            return data
        return {}
    except Exception:
        # 5. LAST RESORT HEURISTIC for severely truncated LLM JSON
        # e.g. {"description": "A woman standing... [TRUNCATED]
        data = {}
        # Try to extract anything that looks like "description": "..."
        desc_match = re.search(
            r'"description":\s*"(.*?)(?:"|$)', cleaned, re.IGNORECASE | re.DOTALL
        )
        if desc_match:
            data["description"] = desc_match.group(1).strip()

        # Try to extract score: "score": 5
        score_match = re.search(
            r'"(?:adult_content_)?score":\s*(\d+(?:\.\d+)?)', cleaned, re.IGNORECASE
        )
        if score_match:
            data["adult_content_score"] = float(score_match.group(1))

        # Try to extract is_sfw: "is_sfw": true
        sfw_match = re.search(r'"is_sfw":\s*(true|false)', cleaned, re.IGNORECASE)
        if sfw_match:
            data["is_sfw"] = sfw_match.group(1).lower() == "true"

        return data
