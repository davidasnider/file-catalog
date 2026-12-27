import pytest
from src.plugins.pii_harvester import MAX_OUTPUT_TOKENS, PIIHarvesterPlugin
from src.core.analyzer_names import TEXT_EXTRACTOR_NAME


def test_pii_harvester_should_run():
    harvester = PIIHarvesterPlugin()

    # Should skip media
    assert not harvester.should_run(
        "/a.jpg", "image/jpeg", {"Router": {"category": "Image"}}
    )

    # Should skip text without enough content
    assert not harvester.should_run(
        "/a.txt", "text/plain", {TEXT_EXTRACTOR_NAME: {"text": "short"}}
    )

    # Should run on long text
    assert harvester.should_run(
        "/a.txt", "text/plain", {TEXT_EXTRACTOR_NAME: {"text": "a" * 100}}
    )


@pytest.mark.asyncio
async def test_pii_harvester_json_cleanup(monkeypatch):
    harvester = PIIHarvesterPlugin()

    class MockLLM:
        async def generate(self, prompt, **kwargs):
            # A long list of contacts needs more than the provider's default.
            assert kwargs["max_tokens"] == MAX_OUTPUT_TOKENS
            return '```json\n{"names": ["John Doe"], "emails": [], "addresses": [], "secrets": []}\n```'

        async def get_max_output_tokens(self):
            return 4096

        async def get_safe_output_tokens(self, prompt, max_output_tokens=4096):
            return max_output_tokens

        async def get_context_window(self):
            return 8192

    monkeypatch.setattr(
        "src.plugins.pii_harvester.get_llm_provider", lambda **kwargs: MockLLM()
    )

    context = {TEXT_EXTRACTOR_NAME: {"text": "John Doe was here." * 10}}
    res = await harvester.analyze("/doc.txt", "text/plain", context)

    assert res["skipped"] is False
    assert res["method"] == "llm_json_expert"
    assert "John Doe" in res["pii"]["names"]
