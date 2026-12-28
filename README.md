# Local AI File Catalog

A deeply integrated, locally-hosted AI document analysis pipeline. This system ingests a heterogeneous archive of digital files (PDFs, Images, Code, Web Pages, Word Documents) and utilizes a dynamic, multi-model orchestration engine to structure, summarize, and catalog your data natively in Python—without relying on external APIs or proxy servers.

## Core Features

### 1. Multi-Model Orchestration
- **OpenAI-Compatible Inference**: All text, vision and speech inference goes through the `openai` client to an
  OpenAI-compatible endpoint such as oMLX. The app doesn't load models itself or call cloud AI services. Includes
  reasoning support (`enable_thinking`) for models with explicit reasoning modes. `OpenAIProvider` caches connections via
  a class-level `_cache` dict and a `get_provider()` class method, so HTTP clients are reused across file processing tasks.

### 2. Intelligent Document Routing
- **Hybrid Router Paradigm**: The pipeline utilizes a dedicated `RouterPlugin` to act as a traffic controller before touching heavy, specialized reasoning models.
- **Fast Heuristics**: Instantly categorizes strict file types (e.g., Images, Videos, Source Code) via MIME types and extensions.
- **Zero-Shot LLM Fallback**: For ambiguous text documents, the Router utilizes a lightweight model context check to assign a taxonomy class (e.g., `Legal/Estate`, `Financial`, `Technical`, `GenericText`).

### 3. Conditional Plugin Execution
- **Skip Irrelevant Work**: The `TaskEngine` seamlessly evaluates `should_run()` conditions for every plugin. Heavy analytical models (like the Estate Analyzer) only trigger if the Router tags the document appropriately, saving immense compute time and context bloat.

### 4. Specialized Analytical Pipelines
- **Audio & Video Analysis**: Features an `AudioTranscriberPlugin` that transcribes audio and video files with the server's speech-to-text model (`ASR_MODEL_PATH`) and a `VideoAnalyzerPlugin` (v2.0) that performs 100-frame uniform sampling, batching, and synthesis to provide detailed video content descriptions.
- **Metadata & Language Detection**: Features a `MetadataExtractorPlugin` to extract basic file metadata, a `LanguageDetectorPlugin` to tag document language, and a `DuplicateDetectorPlugin` to find exact-duplicate files using hashes.
- **Two-Tier Summarization**:
  - **Universal Short Summary**: A lightning-fast, 3-sentence summary generated for *every* standard document. Supports summaries of parsed `.eml` and `.mbox` files.
  - **Deep Summarization**: `DeepSummarizerPlugin` summarizes long documents in one request when they fit. It splits
    longer ones into parts, summarizes each part (Map), and combines the results into one report (Reduce).
    For `.xlsx` files it reads up to 100,000 characters, shared between the sheets.
- **PII Harvesting**: A specialized `PIIHarvesterPlugin` leverages strict JSON-Schema enforcement to extract named entities (Names, Emails, Addresses) into the database.
- **Credential Detection**: A high-precision `PasswordExtractorPlugin` specifically identifies authentication passwords, PINs, and secrets with advanced hallucination filtering.
- **Locked File Detection**: `LockDetectorPlugin` flags files that need a password to open, or may need one, without
  trying any passwords. It checks PDF, Office, OpenDocument, Access, ZIP, 7z and RAR files, certificates, and encrypted
  PGP and KeePass files. The dashboard lists them under the **Locked** filter.
- **Estate & Legal Analysis**: `EstateAnalyzerPlugin` identifies critical documents for estate planning (Wills, Trusts, Financial Assets) using forensic-level reasoning.
- **Data Parsing & Spreadsheets**: An `EmailParserPlugin` accurately parses `.eml` and `.mbox` files (note: `.mbox` and `.xml` files are ignored by the scanner by default; `.mbox` must be extracted into `.eml` format first to be parsed). The `EmailParserPlugin` extracts email attachments to a dedicated `[file]_attachments/` directory located alongside the source email file. Meanwhile, the `SpreadsheetAnalyzerPlugin` extracts and summarizes tabular data from `.xlsx`, `.csv`, and `.ods`.

### 5. Rich Text & Metadata Extraction
- **Broad File Support**: Extract metadata and content from PDFs (`pdfplumber`), Word Docs (`python-docx`), Excel workbooks (`openpyxl`), HTML web pages (`BeautifulSoup4`), EPUB books, CSV, JSON and SQL files, web shortcuts (`.url`), calendars (`.ics`), contacts (`.vcf`), ACDSee photo catalogs (`.dbf` and `.fpt`), and standard text/code files. The `TextExtractorPlugin` includes robust fallback parsing for malformed emails (e.g., Eudora) and HTML body extraction using BeautifulSoup cleanup and graceful charset handling. Blocking file I/O operations are offloaded using `asyncio.to_thread` for optimal performance.
- **Access and Microsoft Money**: Reads the tables of `.mdb` and `.accdb` databases, and the names and memos in Money
  files (`.mny`) and backups (`.mbf`). It never tries a password, but reads an Access file whose tables can be read
  without it.
- **MIME Type Correction**: Automatically re-detects and corrects MIME types for .wma files misidentified by libmagic as video.
- **Optical Character Recognition (OCR) & Vision Analysis**: Automatically detects images and extracts text using Tesseract OCR (`pytesseract`). PDFs with no text of their own, such as scans, are also read with OCR. The `OCRConfidenceScorerPlugin` scores the quality of local OCR extraction. Separately, `VisionAnalyzerPlugin` unconditionally runs on all images to utilize a multimodal Vision LLM to describe the visual content, maintaining a clear separation of concerns.
- **Vision Memory Safeguards**: Implements proactive image resizing (configurable via `VISION_MAX_PIXELS`) to prevent out-of-memory (OOM) crashes on the inference server for high-resolution scans. This logic is centralized in the `src/llm/vision_utils.py` utility module.

### 6. Interactive Visualization & Monitoring
- **Real-time Scanner UI**: A rich, multi-pane terminal interface showing:
  - **Live Progress**: Detailed status of concurrent document processing.
  - **Scanner Intel**: Real-time aggregated statistics for every plugin (Runs, Skips, Successes, Errors).
  - **Log Tail**: Integrated tail of `scanner.log` for immediate visibility into background LLM activity.
    At 50 MB the log is zipped to `scanner.log.1.gz`, and the five newest zipped logs are kept.
- **Streamlit Dashboard**: A dashboard at `localhost:8501` featuring:
  - **Files Page**: A search box over a list of files, with the selected file's details beside it.
  - **Quick Filters**: One click shows the files flagged as "Estate", "NSFW" or "Passwords". Filters for the file type,
    path, status and error message combine with the search, and stay in the page address so you can bookmark them.
  - **Full-Text Search**: Search through extracted text, AI summaries, and Vision descriptions using SQLite FTS5. To securely render search snippets without allowing unsafe HTML, the UI replaces control character delimiters (`\x01` / `\x02`) generated by the FTS query with Markdown bold formatting. Search queries are also sanitized to prevent SQL injection vulnerabilities by wrapping the query in double quotes and doubling internal quotes.
  - **Previews and Gallery**: View pictures, PDFs, recordings and videos in place. Formats that browsers can't play, such
    as Windows Media and Flash, are converted when you open them. The originals don't change. The gallery shows images as
    thumbnails and hides the ones flagged as NSFW until you ask for them.
  - **Processing Page**: File totals, failures grouped by step and error, and the number of files per type and label. A
    click opens the matching files.
  - **File Details**: The preview, summary, email headers and personal info come first. The full text and every analysis
    result, with versions and errors, are one tab away.
- **SQLite Concurrency Management**: Uses semantic locking and FTS-specific semaphores to prevent "database is locked" errors during high-concurrency ingestion and indexing.

### 7. Evaluation & Quality Assurance
- **Task Judging & Prioritization**: The system features an automated `TaskJudge` to evaluate the quality of AI extractions and summaries. To ensure efficient evaluation across runs, `AnalysisTask` records a `judged_at` timestamp, prioritizing unjudged and older tasks during evaluation.
- **Reasoning Model Support**: High-complexity plugins (e.g., `PIIHarvesterPlugin` and `PasswordExtractorPlugin`) leverage advanced reasoning models by enabling the `enable_thinking` flag in supported providers (like OpenAI o1/o3 and local equivalents) for maximum extraction accuracy.

## Configuration & Production Usage

The scanner can be configured via environment variables (in a `.env` file) or CLI arguments.

### Key Configuration Options:
Configuration is centrally managed via `pydantic-settings` in `src/core/config.py`. The `update_config_from_cli` utility function is designed to patch the global `config` object with CLI arguments, applying only non-`None` values that correspond to existing attributes in the `Settings` class.
- `LLM_PROVIDER` / `VISION_PROVIDER`: `openai` is the only supported value (and the default).
- `OPENAI_BASE_URL`: Base URL of the OpenAI-compatible endpoint (default: `http://127.0.0.1:8000/v1`). Point this at your oMLX server (vLLM, Ollama and LM Studio also work).
- `OMLX_API_KEY` / `OPENAI_API_KEY`: API key sent with each request to the OpenAI-compatible endpoint (no default).
  `OMLX_API_KEY` takes precedence. Required: if neither is set (in `.env` or the environment), client construction fails and the provider factory
  reports `PROVIDER_INIT_FAILED`. Most local servers ignore auth, so any non-empty placeholder
  is sufficient for a local endpoint.
- `LLM_MODEL_PATH` / `VISION_MODEL_PATH`: Passed as the model name in the API request. Use a name or alias your server knows.
- `ASR_MODEL_PATH`: Speech-to-text model used for audio and video files (default: `asr-default`).
- `MAX_CONCURRENT`: Number of documents to process in parallel (default: 4).
- `INGEST_BATCH_SIZE`: Number of files to commit to the database in a single transaction (default: 100).
- `MAX_RETRIES`: Number of times to retry a failed plugin task with exponential backoff (default: 3).
- `OPENAI_CONTEXT_WINDOW`: Context window of the text model in tokens (default: 237568). Lower this if your server's limit is smaller.
- `DEEP_SUMMARY_CHUNK_CHARS`: Longest text sent in one deep summary request (default: 200000 characters).
- `VISION_MAX_PIXELS`: Maximum total pixels for vision LLM inputs (default: 1048576). Prevents OOM on high-res scans.
- `LOG_FORMAT`: Set to `json` for structured logging or `standard` for human-readable logs.

### System Programs

Some file types are read by programs that `uv sync` can't install:

- `tesseract` for text in pictures and scanned PDFs
- `libmagic` to detect file types
- `antiword` for old Word files (`.doc`). macOS includes `textutil`, which the app uses when `antiword` is missing or
  finds no text
- `mdbtools` for Access and Money files
- 7-Zip for Money backups

Run `make install` to install them with the Python packages, on macOS (with Homebrew), Debian or Ubuntu.
`make check-system` says which programs are missing.

### Performance: Incremental Scanning

- **Optimized Batch Loading:** The scanner uses SQLite's `json_each()` function to expand JSON arrays into rows. This allows batching database queries efficiently, avoiding parameter limits (usually 999) without chunking, while maintaining a chunked `.in_()` clause fallback for non-SQLite backends. Evaluation scripts similarly batch fetch with `.in_()` to resolve N+1 queries.
- **Dashboard Metrics:** The totals on the Processing page come from one grouped query per table.

The system implements a **Quick Skip** mechanism. It tracks the `file_size` and `mtime` of every ingested file. On subsequent runs, if a file's metadata hasn't changed and its status is `COMPLETED`, the scanner skips the entire analysis pipeline for that file, significantly reducing processing time for large, stable archives. The system also handles deleted or moved files by utilizing the core `DocumentStatus.NOT_PRESENT` state. It is used to mark files that were previously cataloged but are now deleted or missing from their original location on disk. When the system runs an incremental scan and detects that a file is missing, its `status` is set to `NOT_PRESENT` (bypassing the standard processing pipeline). Crucially, when a document transitions to this state, it is automatically purged from the Full-Text Search (FTS) index, ensuring that search results remain accurate and do not surface stale data for files that no longer exist.
Additionally, when resuming scans, a **Priority-Based Hydration** logic is used to aggressively push incomplete tasks forward: unprocessed files are prioritized first, followed by failed files, and finally partially processed/retrying files. For evaluation, use `python src/scanner.py --judge` to run a standalone LLM-as-a-Judge on unjudged/older tasks to track analysis quality.

## Utility Scripts
For more details on utility scripts such as MBOX Exploder, Archive Extractor, FTS Index Synchronizer, Duplicate Remover, Inspect File with YAML output, Remove XML Records, Report Failures, Scan Text Extraction Failures, Task Invalidation, and Summary Evaluation, please refer to the [utility scripts README](src/scripts/README.md).

---
*Built with Python, SQLite (SQLModel), and Streamlit.*

<!-- -->
