import logging
import math
from typing import Dict, Any

from src.core.config import config
from src.core.office_text import XLSX_MIME, sample_sheets
from src.core.plugin_registry import AnalyzerBase, register_analyzer
from src.llm.factory import get_llm_provider
from src.llm.provider import LLMProvider
from src.core.analyzer_names import (
    TEXT_EXTRACTOR_NAME,
    DEEP_SUMMARIZER_NAME,
    ROUTER_NAME,
    SUMMARIZER_NAME,
    EMAIL_PARSER_NAME,
)

logger = logging.getLogger(__name__)

# The model's reasoning counts toward this limit, so the provider's default of 4,096
# can run out before the summary is finished.
MAX_OUTPUT_TOKENS = 16_384

# A large workbook is mostly repeated rows and can hold millions of characters, so the
# model reads only this much of it. The full text is still stored and searchable.
MAX_SPREADSHEET_CHARS = 100_000


@register_analyzer(
    name=DEEP_SUMMARIZER_NAME,
    depends_on=[
        TEXT_EXTRACTOR_NAME,
        ROUTER_NAME,
        SUMMARIZER_NAME,
        EMAIL_PARSER_NAME,
    ],
    version="1.4",
)
class DeepSummarizerPlugin(AnalyzerBase):
    """
    Summarizes documents that are too long for the Summarizer.

    A document that fits in one request is summarized directly. A longer one is split into
    parts, and the summaries of the parts are combined (Map-Reduce).
    """

    def should_run(
        self, file_path: str, mime_type: str, context: Dict[str, Any]
    ) -> bool:
        from src.core.text_utils import get_all_extracted_text

        extracted_text = get_all_extracted_text(context)
        from src.core.analyzer_names import SUMMARIZER_NAME

        summarizer_data = context.get(SUMMARIZER_NAME, {})
        is_skipped_large = (
            summarizer_data.get("skipped") is True
            and summarizer_data.get("reason") == "text_too_large"
        )

        # Only trigger Deep Summarization for large texts (> 20,000 characters)
        # OR if the standard summarizer was explicitly skipped due to context window limitations.
        if len(extracted_text) < 20000 and not is_skipped_large:
            return False

        router_data = context.get(ROUTER_NAME, {})
        category = router_data.get("category", "")
        # Optionally restrict to important categories, but for now we'll do it for all large text docs
        # where deep insight is needed.
        if category in ["Image", "Video", "Audio"]:
            return False

        return True

    async def _generate(self, llm: LLMProvider, prompt: str, temperature: float) -> str:
        """Generate a summary, trying once more if it is empty or has leaked reasoning.

        One bad response shouldn't discard the summaries of the other chunks.
        """
        safe_tokens = await llm.get_safe_output_tokens(
            prompt, max_output_tokens=MAX_OUTPUT_TOKENS
        )
        for attempts_left in (1, 0):
            response = await llm.generate(
                prompt,
                max_tokens=safe_tokens,
                temperature=temperature,
                enable_thinking=True,
            )
            try:
                summary = self._strip_thinking(response)
                if not summary:
                    raise ValueError("LLM returned an empty summary.")
                return summary
            except ValueError as e:
                if not attempts_left:
                    raise
                logger.warning(f"{e} Trying once more.")
        raise AssertionError("unreachable")

    def _result(
        self,
        llm: LLMProvider,
        summary: str,
        chunks: int,
        prompt: str,
        truncated: bool,
    ) -> Dict[str, Any]:
        return {
            "extensive_summary": summary,
            "summary": summary,  # duplicate for UI backward compatibility
            "skipped": False,
            "chunks_processed": chunks,
            "truncated": truncated,
            "model": getattr(llm, "model_name", "Unknown Deep Model"),
            "prompt": prompt,
        }

    async def analyze(
        self, file_path: str, mime_type: str, context: Dict[str, Any]
    ) -> Dict[str, Any]:
        logger.info(f"Starting Deep Summarization for {file_path}")

        from src.core.text_utils import get_all_extracted_text

        extracted_text = get_all_extracted_text(context)

        llm = get_llm_provider(is_vision=False)
        if not llm:
            return {
                "extensive_summary": "",
                "skipped": True,
                "error": "LLM Provider uninitialized",
            }
        elif isinstance(llm, str):
            provider = getattr(config, "llm_provider", None)
            error_msg = llm

            if llm == "MISSING_LIBRARY":
                if provider:
                    error_msg = f"Required LLM library for provider '{provider}' is not installed"
                else:
                    error_msg = "Required LLM library is not installed"
            elif llm == "PROVIDER_INIT_FAILED":
                error_msg = f"Failed to initialize LLM provider '{provider}'"

            return {
                "extensive_summary": "",
                "skipped": True,
                "error": error_msg,
            }

        truncated = (
            mime_type == XLSX_MIME and len(extracted_text) > MAX_SPREADSHEET_CHARS
        )
        excerpt_note = ""
        if truncated:
            logger.info(
                f"Summarizing {MAX_SPREADSHEET_CHARS} of {len(extracted_text)} chars "
                f"for {file_path}."
            )
            extracted_text = sample_sheets(extracted_text, MAX_SPREADSHEET_CHARS)
            excerpt_note = (
                "The document is a spreadsheet, and only the first rows of its longer "
                "sheets were read. Do not present totals or counts as complete."
            )

        # 1. Chunking
        total_ctx = await llm.get_context_window()
        max_safe_input_tokens = total_ctx - MAX_OUTPUT_TOKENS - 1000
        if max_safe_input_tokens < 1000:
            max_safe_input_tokens = int(total_ctx * 0.7)
        max_safe_chars = int(max_safe_input_tokens * 3.5)

        # Equal parts, so that the last one isn't a short leftover
        chunk_limit = min(config.deep_summary_chunk_chars, max_safe_chars)
        chunk_count = max(1, math.ceil(len(extracted_text) / chunk_limit))
        chunk_size = max(1, math.ceil(len(extracted_text) / chunk_count))
        chunks = [
            extracted_text[i : i + chunk_size]
            for i in range(0, len(extracted_text), chunk_size)
        ]

        if len(chunks) == 1:
            instructions = f"""
        You are an expert document analyst. Read the whole document below and write a single, cohesive, extensive summary that fully explains what it is about, highlighting key terms, legal implications, financial data, or important narratives.
        Write a professional, comprehensive overview of at most 1,000 words.
        {excerpt_note}

        CRITICAL INSTRUCTION: Output ONLY the summary.
        Do NOT include your reasoning or any notes about these instructions.
        Do NOT include any conversational filler or preambles.
        """
            summary = await self._generate(
                llm,
                f"{instructions}\n        DOCUMENT:\n{chunks[0]}\n\n        EXTENSIVE SUMMARY:\n",
                0.3,
            )
            # Save the instructions only. The document's text is already in the catalog.
            return self._result(llm, summary, 1, instructions, truncated)

        logger.info(
            f"Document {file_path} split into {len(chunks)} chunks for Map-Reduce."
        )

        # 2. Map Phase: Summarize each chunk
        chunk_summaries = []
        for i, chunk in enumerate(chunks):
            prompt = f"""
            You are analyzing a portion of a massive document. Read the following text chunk and summarize the main points, facts, and events within it. Do not miss any critical details.

            CRITICAL INSTRUCTION: Output ONLY the summary.
            Do NOT include your reasoning or any notes about these instructions.
            Do NOT include any conversational filler or preambles.

            TEXT CHUNK {i + 1}/{len(chunks)}:
            {chunk}

            SUMMARY:
            """
            try:
                chunk_summaries.append(await self._generate(llm, prompt, 0.2))
            except Exception as e:
                # A chunk can be half of the document, so don't summarize without it.
                # The engine retries the task.
                raise RuntimeError(
                    f"Failed to summarize chunk {i + 1} of {len(chunks)}: {e}"
                ) from e

        # 3. Reduce Phase: Combine chunk summaries recursively if needed to fit model context window
        current_summaries = list(chunk_summaries)
        reduction_level = 1

        while True:
            combined_summaries = "\n\n".join(
                [f"Part {j + 1}: {s}" for j, s in enumerate(current_summaries)]
            )

            if len(combined_summaries) <= max_safe_chars or len(current_summaries) <= 1:
                break

            logger.info(
                f"Combined summaries length ({len(combined_summaries)} chars) exceeds safe limit ({max_safe_chars} chars). "
                f"Performing intermediate hierarchical reduction level {reduction_level}..."
            )

            group_size = 4
            next_level_summaries = []
            for i in range(0, len(current_summaries), group_size):
                group = current_summaries[i : i + group_size]
                group_text = "\n\n".join(
                    [f"Sub-part {j + 1}: {s}" for j, s in enumerate(group)]
                )

                intermediate_prompt = f"""
                You are an intermediate summarization assistant. Synthesize the following sequential document part summaries into a single, cohesive intermediate summary.
                Do not lose important facts, legal terms, or dates.

                CRITICAL INSTRUCTION: Output ONLY the summary.
                Do NOT include your reasoning or any notes about these instructions.
                Do NOT include any conversational filler or preambles.

                SUMMARIES TO COMBINE:
                {group_text}

                COHESIVE INTERMEDIATE SUMMARY:
                """

                try:
                    next_level_summaries.append(
                        await self._generate(llm, intermediate_prompt, 0.2)
                    )
                except Exception as e:
                    logger.error(
                        f"Error in intermediate reduction level {reduction_level}, group {i // group_size + 1}: {e}"
                    )
                    next_level_summaries.append("\n\n".join(group))

            current_summaries = next_level_summaries
            reduction_level += 1

        combined_summaries = "\n\n".join(
            [f"Part {j + 1}: {s}" for j, s in enumerate(current_summaries)]
        )

        final_prompt = f"""
        You are finalizing a deep summarization task. Below are the sequential summaries of different parts of a massive document.
        Synthesize these parts into a single, cohesive, extensive summary that fully explains what this document is about, highlighting key terms, legal implications, financial data, or important narratives.
        Write a professional, comprehensive overview of at most 1,000 words.
        {excerpt_note}

        CRITICAL INSTRUCTION: Output ONLY the summary.
        Do NOT include your reasoning or any notes about these instructions.
        Do NOT include any conversational filler or preambles.

        DOCUMENT PARTS:
        {combined_summaries}

        FINAL EXTENSIVE SUMMARY:
        """

        try:
            cleaned_final = await self._generate(llm, final_prompt, 0.3)
            return self._result(
                llm, cleaned_final, len(chunk_summaries), final_prompt, truncated
            )
        except Exception as e:
            logger.error(f"Error during Reduce phase for {file_path}: {e}")
            raise RuntimeError(f"Reduce phase execution failed: {e}") from e
