from unittest.mock import AsyncMock

import pytest
from src.plugins.summarizer import SummarizerPlugin
from src.core.analyzer_names import TEXT_EXTRACTOR_NAME


class MockLLM:
    async def generate(self, prompt, **kwargs):
        return "This is a mocked 3-sentence summary of the document."

    async def get_max_output_tokens(self):
        return 4096

    async def get_safe_output_tokens(self, prompt, chars_per_token=3.5):
        return 4096

    async def get_context_window(self):
        return 8192


@pytest.fixture
def mock_get_llm_provider(monkeypatch):
    monkeypatch.setattr(
        "src.plugins.summarizer.get_llm_provider", lambda **kwargs: MockLLM()
    )


@pytest.mark.asyncio
async def test_summarizer_skips_empty_text():
    plugin = SummarizerPlugin()
    result = await plugin.analyze(
        "/fake/doc.pdf", "application/pdf", {TEXT_EXTRACTOR_NAME: {"text": ""}}
    )

    assert result["skipped"] is True
    assert result["summary"] == ""


@pytest.mark.asyncio
async def test_summarizer_uses_context_text(mock_get_llm_provider):
    plugin = SummarizerPlugin()

    context = {
        TEXT_EXTRACTOR_NAME: {
            "text": "A full long document text that needs summarizing."
        }
    }
    result = await plugin.analyze("/fake/doc.pdf", "application/pdf", context)

    assert result["skipped"] is False
    assert result["summary"] == "This is a mocked 3-sentence summary of the document."


@pytest.mark.asyncio
async def test_summarizer_skips_large_text(mock_get_llm_provider):
    plugin = SummarizerPlugin()

    # Generate text > 20,000 chars
    large_text = "A" * 20001
    context = {TEXT_EXTRACTOR_NAME: {"text": large_text}}

    result = await plugin.analyze("/fake/doc.pdf", "application/pdf", context)

    assert result["skipped"] is True
    assert result["summary"] == ""
    assert result["reason"] == "text_too_large"


REASONING = "Here's a thinking process:\n\n1.  **Analyze User Input:**\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        # The server removed the text from a quoted opening tag to the real closing tag.
        REASONING + "   - Constraints: NO thinking process, NO \n\nA short summary.",
        "1.  **Deconstruct the Request:**\n    *   No tags, no `\n\nA short summary.",
        "The user wants a 3-sentence summary of the text.\n- NO \n\nA short summary.",
        "2.  **Drafting the Summary:**\n    *   Tags? NO \n\nA short summary.",
        # The reasoning never reached an answer.
        REASONING + "   - Checks done.\n</think>",
        "<think>\nThe text is about",
    ],
)
async def test_summarizer_rejects_leaked_reasoning(monkeypatch, response):
    llm = MockLLM()
    llm.generate = AsyncMock(return_value=response)
    monkeypatch.setattr("src.plugins.summarizer.get_llm_provider", lambda **kw: llm)

    with pytest.raises(Exception, match="Summarization execution failed"):
        await SummarizerPlugin().analyze(
            "/fake/doc.pdf", "application/pdf", {TEXT_EXTRACTOR_NAME: {"text": "Text"}}
        )

    # Naming the tag in the prompt is what made the model quote it.
    assert "think>" not in llm.generate.call_args.args[0]


@pytest.mark.parametrize(
    "response, expected",
    [
        # The server split at a quoted closing tag, which left the real one.
        ("`? Yes.\n    *   3 sentences? Yes.\n</think>\n\nA summary.", "A summary."),
        ("<think>\nNo `</think>` tag.\n</think>\n\nA summary.", "A summary."),
        ("<think>Short.</think>A summary.", "A summary."),
        (
            "The parser reads `<think>` and `</think>` tags.",
            "The parser reads `<think>` and `</think>` tags.",
        ),
        ("The user wants a refund.", "The user wants a refund."),
    ],
)
def test_strip_thinking_keeps_only_the_answer(response, expected):
    assert SummarizerPlugin()._strip_thinking(response) == expected
