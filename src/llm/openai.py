import logging
import base64
import mimetypes
import re
from typing import AsyncGenerator

from openai import AsyncOpenAI
from src.llm.provider import LLMProvider
from src.core.config import config

logger = logging.getLogger(__name__)


class OpenAIProvider(LLMProvider):
    """
    LLM Provider using OpenAI compatible endpoint.
    """

    _cache: dict[tuple[str, str], "OpenAIProvider"] = {}

    @classmethod
    def _get_kwargs_hash(cls, kwargs: dict) -> str:
        import hashlib
        import json

        if not kwargs:
            return "default"
        return hashlib.sha256(json.dumps(kwargs, sort_keys=True).encode()).hexdigest()

    @classmethod
    def get_provider(cls, model_name: str, **kwargs) -> "OpenAIProvider":
        """Return a cached provider for the model and kwargs, creating it on first use.

        Instances are keyed by (model_name, hash of kwargs) so the underlying
        HTTP client is reused across file processing tasks.
        """
        key = (model_name, cls._get_kwargs_hash(kwargs))
        if key not in cls._cache:
            cls._cache[key] = cls(model_name, **kwargs)
        return cls._cache[key]

    @classmethod
    def clear_cache(cls) -> None:
        """Clear the cached provider instances."""
        cls._cache.clear()

    def __init__(self, model_name: str, **kwargs):
        self.model_name = model_name
        self.client = AsyncOpenAI(
            base_url=config.openai_base_url, api_key=config.openai_api_key
        )
        logger.info(
            f"Initializing OpenAIProvider with model: {self.model_name} at {config.openai_base_url}"
        )

    def _prepare_chat_kwargs(self, kwargs: dict) -> dict:
        """Prepare chat completion kwargs, handling reasoning/thinking models."""
        enable_thinking = kwargs.pop("enable_thinking", False)
        # Remove response_format because callers pass it explicitly as an arg
        kwargs.pop("response_format", None)

        extra_body = {}
        create_kwargs = {}

        # Default parameters from kwargs
        max_tokens = kwargs.pop("max_tokens", None)
        temperature = kwargs.pop("temperature", None)

        if enable_thinking:
            # Official OpenAI o1/o3 reasoning models
            if re.match(r"^o[13](-|$)", self.model_name):
                create_kwargs["reasoning_effort"] = "high"
                # o1/o3 models use max_completion_tokens instead of max_tokens
                if max_tokens is not None:
                    create_kwargs["max_completion_tokens"] = max_tokens
                # o1/o3 models do not support temperature; leave it omitted
            else:
                # Many local reasoning servers (vLLM, llama.cpp) support a 'thinking' flag in extra_body
                extra_body["thinking"] = True
                if max_tokens is not None:
                    create_kwargs["max_tokens"] = max_tokens
                if temperature is not None:
                    create_kwargs["temperature"] = temperature
        else:
            if max_tokens is not None:
                create_kwargs["max_tokens"] = max_tokens
            if temperature is not None:
                create_kwargs["temperature"] = temperature

        if extra_body:
            create_kwargs["extra_body"] = extra_body

        # Whitelist of known OpenAI chat completion parameters to avoid passing
        # arbitrary plugin kwargs that would cause the client to raise TypeError.
        openai_whitelist = {
            "top_p",
            "n",
            "stop",
            "presence_penalty",
            "frequency_penalty",
            "logit_bias",
            "user",
            "seed",
            "logprobs",
            "top_logprobs",
        }

        # Pass through only whitelisted remaining kwargs
        for k, v in kwargs.items():
            if k in openai_whitelist:
                create_kwargs[k] = v

        return create_kwargs

    async def generate(self, prompt: str, **kwargs) -> str:
        """Run generation asynchronously."""
        messages = [{"role": "user", "content": prompt}]

        response_format = None
        rf = kwargs.get("response_format")
        if rf == "json":
            response_format = {"type": "json_object"}
        elif isinstance(rf, dict):
            # Standardize complex formats (like those with "schema") to basic "json_object"
            # for the OpenAI chat completion API.
            response_format = {"type": "json_object"}

        # Prepare parameters (handling thinking/reasoning)
        chat_kwargs = self._prepare_chat_kwargs(
            {
                "max_tokens": 1024,
                "temperature": 0.7,
                **kwargs,
            }
        )

        response = await self.client.chat.completions.create(
            model=self.model_name,
            messages=messages,
            response_format=response_format,
            **chat_kwargs,
        )
        content = response.choices[0].message.content
        return content.strip() if content else ""

    async def generate_stream(self, prompt: str, **kwargs) -> AsyncGenerator[str, None]:
        """Stream the generated response."""
        messages = [{"role": "user", "content": prompt}]

        # Stream defaults
        chat_kwargs = self._prepare_chat_kwargs(
            {
                "max_tokens": 1024,
                "temperature": 0.7,
                **kwargs,
            }
        )

        stream = await self.client.chat.completions.create(
            model=self.model_name,
            messages=messages,
            stream=True,
            **chat_kwargs,
        )

        async for chunk in stream:
            if chunk.choices[0].delta.content:
                yield chunk.choices[0].delta.content

    async def process_image(
        self, image_path: str | list[str], prompt: str, **kwargs
    ) -> str:
        """Run multimodal (vision) analysis asynchronously."""
        import asyncio
        import io

        from src.core.image_file import load_image
        from src.llm.vision_utils import resize_image_for_vision, widen_thin_image

        image_paths = [image_path] if isinstance(image_path, str) else image_path

        content = [{"type": "text", "text": prompt}]

        def _load_image(path: str) -> dict | None:
            """Decode, resize and encode one image; None if it can't be read."""
            mime_type, _ = mimetypes.guess_type(path)
            if not mime_type:
                mime_type = "image/jpeg"

            try:
                # Convert to RGB (standard for most VLMs)
                image = load_image(path).convert("RGB")

                image = widen_thin_image(image, config.vision_max_pixels)

                # Prevent memory explosion and request payload limits
                image = resize_image_for_vision(
                    image, config.vision_max_pixels, "OpenAI vision processing"
                )

                # Encode to base64 from the potentially resized image
                buffer = io.BytesIO()
                image.save(buffer, format="JPEG")
                base64_image = base64.b64encode(buffer.getvalue()).decode("utf-8")

                return {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/jpeg;base64,{base64_image}"},
                }
            except Exception as e:
                logger.error(f"Failed to process image {path} in OpenAIProvider: {e}")
                return None

        # Decoding and resizing large images is CPU/IO heavy; keep it off the event loop.
        for path in image_paths:
            if entry := await asyncio.to_thread(_load_image, path):
                content.append(entry)

        if len(content) == 1:
            raise ValueError("No images were successfully processed.")

        messages = [{"role": "user", "content": content}]

        response_format = None
        rf = kwargs.get("response_format")
        if rf == "json":
            response_format = {"type": "json_object"}
        elif isinstance(rf, dict) and "type" in rf:
            response_format = rf

        # Prepare parameters (handling thinking/reasoning)
        chat_kwargs = self._prepare_chat_kwargs(
            {
                "max_tokens": 512,
                "temperature": 0.2,
                **kwargs,
            }
        )

        response = await self.client.chat.completions.create(
            model=self.model_name,
            messages=messages,
            response_format=response_format,
            **chat_kwargs,
        )
        content = response.choices[0].message.content
        return content.strip() if content else ""

    async def transcribe(
        self, audio_path: str, max_tokens: int | None = None
    ) -> tuple[str, str | None]:
        """Transcribe an audio file with the endpoint's speech-to-text model."""
        with open(audio_path, "rb") as audio:
            response = await self.client.audio.transcriptions.create(
                model=self.model_name,
                file=audio,
                # An oMLX extension, so the client has no named argument for it.
                extra_body={"max_tokens": max_tokens} if max_tokens else None,
            )
        # "language" isn't part of the standard JSON response, but oMLX includes it.
        return (response.text or "").strip(), getattr(response, "language", None)

    async def convert_document(self, file_path: str, mime_type: str) -> str:
        """Convert a document to Markdown with oMLX's MarkItDown model."""
        import asyncio
        from pathlib import Path

        path = Path(file_path)
        data = base64.b64encode(await asyncio.to_thread(path.read_bytes)).decode()
        response = await self.client.with_options(
            timeout=120, max_retries=0
        ).chat.completions.create(
            model=self.model_name,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "file",
                            "file": {
                                "filename": f"document{path.suffix.lower()}",
                                "file_data": f"data:{mime_type};base64,{data}",
                            },
                        }
                    ],
                }
            ],
        )
        return response.choices[0].message.content or ""

    async def get_context_window(self) -> int:
        """Get the configured context window size for the OpenAI-compatible endpoint."""
        return config.openai_context_window

    async def get_max_output_tokens(self) -> int:
        """
        Returns the max output tokens. OpenAI doesn't expose this via the chat API,
        so we return a generous default.
        """
        return 4096
