import pytest
from unittest.mock import AsyncMock, patch
from src.llm.openai import OpenAIProvider


@pytest.mark.asyncio
async def test_openai_generate():
    with patch("src.llm.openai.AsyncOpenAI") as mock_openai_class:
        mock_client = mock_openai_class.return_value
        mock_client.chat.completions.create = AsyncMock()
        mock_client.chat.completions.create.return_value.choices[
            0
        ].message.content = "Test response"

        provider = OpenAIProvider(model_name="test-model")
        response = await provider.generate("Hello")

        assert response == "Test response"
        mock_client.chat.completions.create.assert_called_once()


@pytest.mark.asyncio
async def test_openai_process_image(tmp_path):
    from PIL import Image

    image_path = tmp_path / "test.jpg"
    # Create a real 1x1 image
    img = Image.new("RGB", (1, 1), color="white")
    img.save(image_path, "JPEG")

    with patch("src.llm.openai.AsyncOpenAI") as mock_openai_class:
        mock_client = mock_openai_class.return_value
        mock_client.chat.completions.create = AsyncMock()
        mock_client.chat.completions.create.return_value.choices[
            0
        ].message.content = "Vision response"

        provider = OpenAIProvider(model_name="test-model")
        response = await provider.process_image(
            str(image_path), "What is in this image?"
        )

        assert response == "Vision response"
        mock_client.chat.completions.create.assert_called_once()


@pytest.mark.asyncio
async def test_openai_process_multi_image(tmp_path):
    from PIL import Image
    from unittest.mock import AsyncMock, patch

    image_path1 = tmp_path / "test1.jpg"
    image_path2 = tmp_path / "test2.jpg"
    img = Image.new("RGB", (1, 1), color="white")
    img.save(image_path1, "JPEG")
    img.save(image_path2, "JPEG")

    with patch("src.llm.openai.AsyncOpenAI") as mock_openai_class:
        mock_client = mock_openai_class.return_value
        mock_client.chat.completions.create = AsyncMock()
        mock_client.chat.completions.create.return_value.choices[
            0
        ].message.content = "Multi-vision response"

        provider = OpenAIProvider(model_name="test-model")
        response = await provider.process_image(
            [str(image_path1), str(image_path2)], "Describe these images."
        )

        assert response == "Multi-vision response"
        # Verify that two image objects were added to the prompt content
        call_args = mock_client.chat.completions.create.call_args
        messages = call_args.kwargs["messages"]
        content = messages[0]["content"]
        # content[0] is text, content[1] and content[2] should be images
        image_urls = [c for c in content if c["type"] == "image_url"]
        assert len(image_urls) == 2


def test_openai_clear_cache():
    with patch("src.llm.openai.AsyncOpenAI"):
        OpenAIProvider.clear_cache()
        assert len(OpenAIProvider._cache) == 0

        provider1 = OpenAIProvider.get_provider(model_name="test-model-1")
        OpenAIProvider.get_provider(model_name="test-model-2")
        assert len(OpenAIProvider._cache) == 2
        assert OpenAIProvider.get_provider(model_name="test-model-1") is provider1

        OpenAIProvider.clear_cache()
        assert len(OpenAIProvider._cache) == 0


@pytest.mark.asyncio
async def test_openai_transcribe(tmp_path):
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFF")

    with patch("src.llm.openai.AsyncOpenAI") as mock_openai_class:
        create = AsyncMock()
        mock_openai_class.return_value.audio.transcriptions.create = create
        create.return_value.text = " hello "
        create.return_value.language = "English"

        provider = OpenAIProvider(model_name="asr-default")
        assert await provider.transcribe(str(audio), max_tokens=99) == (
            "hello",
            "English",
        )
        assert create.call_args.kwargs["model"] == "asr-default"
        assert create.call_args.kwargs["extra_body"] == {"max_tokens": 99}
