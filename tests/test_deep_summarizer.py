from unittest.mock import AsyncMock

import pytest
from src.core.analyzer_names import TEXT_EXTRACTOR_NAME
from src.core.config import config
from src.core.office_text import XLSX_MIME
from src.llm.openai import OpenAIProvider
from src.plugins.deep_summarizer import MAX_OUTPUT_TOKENS, DeepSummarizerPlugin


@pytest.fixture
def llm(monkeypatch):
    """A real provider with a fake generate(), so the token limits are the real ones."""
    monkeypatch.setattr(config, "openai_api_key", "test")
    monkeypatch.setattr(config, "openai_context_window", 237_568)
    monkeypatch.setattr(config, "deep_summary_chunk_chars", 200_000)
    provider = OpenAIProvider("test-model")
    provider.generate = AsyncMock()
    monkeypatch.setattr(
        "src.plugins.deep_summarizer.get_llm_provider", lambda **kwargs: provider
    )
    return provider


async def summarize(text, mime_type="text/plain"):
    return await DeepSummarizerPlugin().analyze(
        "/large.txt", mime_type, {TEXT_EXTRACTOR_NAME: {"text": text}}
    )


@pytest.mark.asyncio
async def test_document_that_fits_is_summarized_in_one_request(llm):
    llm.generate.side_effect = ["The summary."]

    res = await summarize("A" * 200_000)

    assert res["summary"] == res["extensive_summary"] == "The summary."
    assert res["chunks_processed"] == 1
    call = llm.generate.call_args
    assert "A" * 200_000 in call.args[0]
    assert call.kwargs["max_tokens"] == MAX_OUTPUT_TOKENS
    # The saved prompt must not repeat the document.
    assert "AAAA" not in res["prompt"]


@pytest.mark.asyncio
async def test_longer_document_is_split_evenly_and_combined(llm):
    llm.generate.side_effect = ["Chunk 1.", "Chunk 2.", "Final."]

    res = await summarize("A" * 200_000 + "B" * 2)

    assert res["summary"] == "Final."
    assert res["chunks_processed"] == 2
    first, second, final = [call.args[0] for call in llm.generate.call_args_list]
    assert "A" * 100_001 in first and "BB" not in first
    assert "A" * 99_999 + "BB" in second
    assert "Part 1: Chunk 1.\n\nPart 2: Chunk 2." in final


@pytest.mark.asyncio
async def test_chunks_fit_a_smaller_context_window(llm, monkeypatch):
    monkeypatch.setattr(config, "openai_context_window", 32_768)
    llm.generate.return_value = "Part."

    res = await summarize("A" * 200_000)

    assert res["chunks_processed"] == 4
    for call in llm.generate.call_args_list:
        assert len(call.args[0]) / 3.5 + call.kwargs["max_tokens"] <= 32_768


@pytest.mark.asyncio
async def test_failed_chunk_fails_the_task(llm):
    llm.generate.side_effect = ["Chunk 1.", RuntimeError("server error")]

    with pytest.raises(RuntimeError, match="chunk 2 of 2: server error"):
        await summarize("A" * 200_001)


@pytest.mark.asyncio
async def test_deep_summarizer_retries_leaked_reasoning(llm):
    leaked = "1.  **Analyze User Input:**\n   - NO \n\nLeaked summary."
    llm.generate.side_effect = [leaked, "Chunk 1.", "Chunk 2.", leaked, leaked]

    with pytest.raises(RuntimeError, match="Reduce phase execution failed"):
        await summarize("A" * 200_001)

    final_prompt = llm.generate.call_args.args[0]
    assert "Part 1: Chunk 1.\n\nPart 2: Chunk 2." in final_prompt
    assert "think>" not in final_prompt


@pytest.mark.parametrize(
    "mime_type, chunks, truncated", [(XLSX_MIME, 1, True), ("text/plain", 2, False)]
)
async def test_only_spreadsheets_are_shortened(llm, mime_type, chunks, truncated):
    llm.generate.return_value = "Summary."
    text = f"Sheet: A\n{'a' * 200_000}\n\nSheet: Last\nend"

    result = await summarize(text, mime_type)

    assert (result["chunks_processed"], result["truncated"]) == (chunks, truncated)
    prompts = [call.args[0] for call in llm.generate.call_args_list]
    assert any("Sheet: Last\nend" in prompt for prompt in prompts)
    assert ("only the first rows" in prompts[-1]) == truncated


async def test_shortened_spreadsheet_that_needs_several_chunks(llm, monkeypatch):
    monkeypatch.setattr(config, "deep_summary_chunk_chars", 60_000)
    llm.generate.return_value = "Summary."

    result = await summarize("Sheet: A\n" + "a" * 200_000, XLSX_MIME)

    assert (result["chunks_processed"], result["truncated"]) == (2, True)
    assert "only the first rows" in llm.generate.call_args.args[0]
