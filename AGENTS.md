# Local AI File Catalog - Project Context

A robust, local-first AI document analysis pipeline that ingests heterogeneous archives (PDFs, Images, Code, etc.) and uses multi-model orchestration to structure and catalog data in a searchable SQLite database.

## 🛠 Tech Stack
- **Language:** Python 3.12+ (managed by `uv`)
- **Database:** SQLite via `SQLModel` (SQLAlchemy + Pydantic)
- **UI:** Streamlit for the analysis dashboard
- **LLM Engine:** `openai` client against an OpenAI-compatible endpoint (oMLX), set by `OPENAI_BASE_URL`. The app
  doesn't load models itself or call cloud AI services.
- **Processing:** `asyncio` Task Engine with bounded concurrency.
- **Extraction:** `pdfplumber`, `python-docx`, `Tesseract OCR`, `BeautifulSoup4`.

## 📂 Project Structure
- `src/scanner.py`: Main CLI entry point for directory ingestion and analysis.
- `app.py`: Entry point of the Streamlit dashboard. Its pages are in `app_pages/`, and their queries and shared parts
  are in `src/ui/`.
- `src/core/`:
  - `task_engine.py`: Orchestrates document processing and plugin execution.
  - `plugin_registry.py`: Dynamically loads analysis plugins from `src/plugins/`.
  - `config.py`: Global settings using `pydantic-settings`.
- `src/plugins/`: Modular analysis units (e.g., `TextExtractor`, `Summarizer`, `EstateAnalyzer`, `PIIHarvester`).
- `src/db/`: Database models (`models.py`), engine setup (`engine.py`), and FTS5 search (`fts.py`).
- `src/llm/`: Provider abstractions (`provider.py`, `factory.py`, `openai.py`, `vision_utils.py`).
- `src/scripts/`: Utility scripts for archive extraction, mailbox processing, and FTS synchronization.

## 🚀 Key Commands

### Development Setup
```bash
# Install the system programs and Python packages (macOS, Debian or Ubuntu)
make install
# Install only the Python packages
uv sync --all-extras --dev
# The tests need Tesseract, and a program that reads .doc files: "antiword", or "textutil" on macOS.
# Add a new system program to the package lists in the Makefile.
```

### Running the Pipeline
```bash
# Ingest and analyze a directory
python src/scanner.py /path/to/your/files --concurrency 4

# Clean database and re-scan
python src/scanner.py /path/to/your/files --clean

# Scan only a specific file type
python src/scanner.py /path/to/files --mime-type "image/"

# Process only the unfinished documents listed in a file, one ID per line
python src/scanner.py --ids-file ids.txt
```

### Launching the Dashboard
```bash
streamlit run app.py
```

### Testing
```bash
pytest
```
Note: The test suite in `tests/` uses `tests/conftest.py` which imports `sqlmodel`.
If `sqlmodel` is missing from the environment, test collection will fail for the entire suite,
even for unit tests that do not use database features.

### Utilities
```bash
# Find and delete duplicate files based on SHA-256 hashes
python -m src.scripts.delete_duplicates "/path/to/directory"

# Extract .mbox files into individual .eml files before scanning
python -m src.scripts.extract_and_cleanup_mbox /path/to/mailboxes

# Split Outlook .pst files into one .eml file per message, then scan that folder
python -m src.scripts.split_pst /path/to/mailbox.pst --output /path/to/new/folder

# Manually sync Full-Text Search index
python -m src.scripts.sync_fts

# Evaluate generated summaries using an LLM-as-a-judge
python -m src.scripts.evaluate_summaries --samples 10

# Run standalone LLM-as-a-Judge mode on completed tasks
python src/scanner.py --judge

# Repair and review a few results while the GPU is idle (for cron)
python -m src.scripts.idle_review

# List files that need a password to open, and flag them in the catalog
python -m src.scripts.find_locked_files --save

# Inspect a file's metadata and analysis results
python -m src.scripts.inspect_file "/path/to/document.pdf"

# Remove XML-related documents and tasks
python -m src.scripts.remove_xml_records

# Report pipeline failures
python -m src.scripts.report_failures

# Scan a directory for text extraction failures
python -m src.scripts.scan_text_failures "/path/to/directory"
```

## 🏛 Architecture & Domain Concepts

- **Dashboard Queries:** The dashboard reads only the columns it shows and runs its filters in SQLite
  (`fetch_files` in `src/ui/queries.py`). Filters are part of the search query, so a match is never dropped because a
  limit was applied first. Don't load `Document` or `AnalysisTask` objects for
  the whole catalog, or `result_data` for many documents: a large catalog has millions of tasks.
- **Dashboard Theme and Reloads:** Colors, fonts and spacing live in `.streamlit/config.toml`, not in CSS. Use only the
  built-in fonts, so the app loads nothing from the internet. The file also stops Streamlit from watching `src/`,
  because reloading `src/db` crashes the app. Restart the dashboard after you change anything in `src/`.
- **Batch Loading:** Resolve N+1 queries in evaluation scripts by replacing loops containing individual `select` queries with a single batch fetch using `.in_()` on a list of IDs, mapping results in Python memory.
- **Database Sessions**: Database sessions are configured with `expire_on_commit=False` by default (see `src/db/engine.py`), which allows model instances to remain valid and accessible after a session commit without requiring explicit re-fetching or refreshing.
- **Archive Extraction**: Archive extraction (Tar, Zip, 7z) must be hardened against path traversal. For Tar files on Python 3.12+, use `extractall(dest, filter="data")`. For 7z archives using `py7zr`, `extractall` lacks a safe filter; use a manual loop iterating over `archive.list()`, validate that member paths (and symlink link targets) resolve within the destination, and only extract the validated members using `archive.extract(..., targets=[...])`. For ZIP files, validate member paths to prevent traversal (note: symlink link targets are not checked per-member).
- **Text Extraction Offloading**: The `TextExtractorPlugin` uses `asyncio.to_thread` to offload
  blocking file I/O operations (like reading PDFs or HTML) to separate threads. It also includes
  robust fallback parsing for malformed emails (e.g., Eudora) and HTML body extraction using
  BeautifulSoup cleanup and graceful charset handling.
- **Locked Files**: `find_lock` in `src/core/file_lock.py` recognizes files that need a password. `LockDetectorPlugin`
  saves its result, and never fails a damaged file. Completed documents aren't scanned again, so
  `src/scripts/find_locked_files.py` flags those and clears old flags. Like `idle_review.py`, it must not call
  `init_db()`.
- **Access and Money Files**: `src/core/access_text.py` runs `mdb-export` on each table, and unpacks Money backups
  (`.mbf`) with 7-Zip. It chooses the reader by signature, because `.mbf` files are typed as cabinet archives. It never
  tries a password: it reads a locked Access file if `mdb-export` can, and refuses a locked Money file. A missing program
  fails the task, so it can be retried.
- **OneNote and Family Trees**: `src/core/onenote_text.py` reads `.one` sections and returns each text once, including
  text from older versions of a page. `legacy_text.py` reads names and places from Family Tree Maker files, but not
  dates or who is related to whom.
- **Text Decoding**: Decode text files, web pages and emails with `decode_text` in `src/core/file_text.py`, or
  `read_part_text` and `read_header` in `src/core/email_text.py`. Many old files declare no charset or a wrong one, so
  don't call `bytes.decode` with the declared charset directly.
- **ACDSee Catalogs**: `src/core/dbase_text.py` reads file and folder names from the `.dbf` tables. Captions come from the
  `.fpt` files, which take the photo names from the tables beside them, so no caption is stored twice.
- **Outlook Mailboxes**: `src/scripts/split_pst.py` writes each message of a `.pst` file to its own `.eml` file, in a
  new folder. It keeps deleted items, but leaves out junk mail and copies of the same message. `TextExtractorPlugin`
  stores only the folder names and message counts of the mailbox itself.
- **Email Parsing**: The `EmailParserPlugin` handles `.eml` and `.mbox` files, but `.mbox` files
  must be extracted into `.eml` format first, as `.mbox` and `.xml` are ignored by the scanner by
  default. It extracts email attachments to a dedicated `[file]_attachments/` directory located
  alongside the source email file.
- **Task Invalidation**: The `invalidate_failed_tasks.py` utility script in `src/scripts/` finds tasks matching filters and status, resets them to PENDING, and resets their parent documents to PENDING so they are re-scanned, supporting dry-runs and various filters.
- **JSON Output Handling**: The utility function `repair_and_load_json` in `src/core/text_utils.py` is the standard way to handle malformed LLM JSON outputs. It functions correctly by calling `repair_json` followed by `json.loads`. Do not refactor this to use `json_repair.loads` exclusively, as doing so may unintentionally remove necessary local imports (e.g., `import json`) and break existing localized error handling.
- **Search Snippets Rendering**: To securely render SQLite FTS5 search snippets in the Streamlit UI, the project uses control character delimiters (`\x01` for start and `\x02` for end) in the FTS query (defined as `FTS_HL_START` and `FTS_HL_END` in `src/db/fts.py`). The dashboard applies `html.escape()` and replaces these delimiters with Markdown bold (`**`) markers via the `render_snippet` function in `src/ui/snippets.py`, to avoid using `unsafe_allow_html=True`.
- **Configuration Updates**: The `src/core/config.py` file includes an `update_config_from_cli` utility function designed to patch the global `config` object with CLI arguments, applying only non-`None` values that correspond to existing attributes in the `Settings` class.
- **Database Retry Loops**: In retry loops involving database models, initialize the model variable (e.g., `task = None`) outside the `while` block and use an explicit `is not None` guard in exception handlers to prevent `UnboundLocalError` if the initial fetch fails.
- **SQL Injection Prevention**: When constructing SQLite FTS5 queries, wrap the user search string in double quotes to execute a phrase search. Additionally, escape internal double quotes by doubling them (e.g., `query.replace(chr(34), chr(34) * 2)`).
- **Safe Substring Searches**: For safe substring searches in SQLAlchemy/SQLModel, prefer `Column.contains(val, autoescape=True)`, `Column.startswith(val, autoescape=True)`, or `Column.endswith(val, autoescape=True)` over `.like(f'%{val}%')` for user input to ensure proper parameterization and prevent SQL injection vulnerabilities. Note: When converting from `.like()` to these methods, ensure you remove the manually appended `%` wildcard from the search string, as these methods automatically apply the wildcard. Do not apply `autoescape=True` to hardcoded strings without user-controlled variables, and do not use `.contains()` on JSON columns as it causes database crashes.
- **Unique Attributes**: Prefer using set comprehensions (e.g., `{doc.status.name for doc in documents}`) over the `list(set([...]))` pattern to extract unique attributes from collections.
- **Testing Configuration**: When testing `pydantic-settings` configuration classes, instantiate them with `_env_file=None` and use `monkeypatch.delenv` to clear relevant environment variables.
- **Testing Global State**: When writing tests that modify global state, use `monkeypatch.setattr` or `unittest.mock.patch` to safely isolate state changes instead of simple `try...finally` blocks.
- **Simulating Missing Dependencies**: When writing tests that simulate `ImportError` (or `ModuleNotFoundError`) for missing dependencies, use `patch.dict('sys.modules', {'module_name': None})` to safely mock the missing module.
- **Image Analysis Separation**: The application separates image analysis concerns between plugins: `TextExtractorPlugin` uses local OCR strictly for text extraction, while `VisionAnalyzerPlugin` runs unconditionally on all images to generate multimodal visual descriptions. Text extractors should not fall back to Vision LLMs.
- **Process Names**: The scanner, idle review and dashboard name themselves with `setproctitle`, such as
  `file-catalog scan`. Search for that name with `pgrep -f`, because `ps` no longer shows the command line.
- **Opening Images**: Open pictures for OCR and vision with `load_image` in `src/core/image_file.py`. When Pillow can't
  read a file, it draws SVGs with `resvg-py`, decodes PSD, PICT and damaged JPEG files with PyAV, and falls back to the
  preview inside a Canon CRW or damaged JPEG. A type that libmagic gets wrong belongs in `_WRONG_TYPES` in
  `src/core/file_type.py`, not here. `widen_thin_image` stretches line pictures, because the model server refuses a
  picture whose long side is over 200 times its short side. From an EMF it takes the largest bitmap, not the drawing.
- **Old Office Files**: `src/core/office_text.py` reads the slides of old `.ppt` files and skips the template's prompts.
  It uses OCR on the pictures in a `.docx` only when the file has no other text.
- **LLM Connection Caching**: `OpenAIProvider` implements connection caching via a class-level `_cache` dict and a
  `get_provider()` class method, so underlying HTTP clients are reused across file processing tasks.
- **Idle GPU Review**: `src/scripts/idle_review.py` sends every LLM call through `IdleGate` (`src/core/gpu_idle.py`), which
  yields to other GPU users. Its stop signals derive from `BaseException` because plugins catch `Exception`. The script
  must not call `init_db()`, which drops all tables if a column is missing.
- **Audio Transcription**: `AudioTranscriberPlugin` decodes audio locally with PyAV and sends 10-minute WAV chunks to the
  endpoint's `/audio/transcriptions` API, because oMLX limits upload size.
- **Async I/O Offloading**: Blocking file I/O operations (like reading PDFs or HTML in
  `TextExtractorPlugin`) are offloaded to separate threads using `asyncio.to_thread` for optimal
  performance.
- **Enum Iteration**: Replace `SELECT DISTINCT` queries on static Enum columns (like `DocumentStatus`) with direct Python Enum iteration to avoid unnecessary database queries.
- **Streamlit UI Tooltips & Empty States**: Utilize `help='...'` parameters on interactive components like `st.metric`, `st.multiselect`, and dataframe columns to provide accessible tooltips. When implementing or updating empty states, use `st.warning` to better highlight the need for user adjustment and provide helpful context to explain why it might be empty. Additionally, structural UI elements like section headers (e.g., `st.subheader`) should be rendered before evaluating conditional logic that early-returns or displays empty states (e.g., `if not data:`). This prevents jarring layout shifts and preserves user context.
- **Dashboard Previews**: Files on disk can be missing, damaged or huge. Show them through `src/ui/previews.py`, which
  handles these cases. Don't pass a cataloged path to `st.image` directly.
  Play videos and recordings through `src/ui/media.py`, which converts old formats to MP4 when they are opened. The copy
  is cached in memory and never saved to the archive.
- **Dashboard Metrics**: Get the totals of the Processing page with one grouped query per table, not one query per
  status.
- **Email & HTML Fallbacks**: The `TextExtractorPlugin` includes robust fallback parsing for
  malformed emails (e.g., Eudora) and HTML body extraction using BeautifulSoup cleanup and graceful
  charset handling. Note that `.mbox` files must be extracted into `.eml` format first before scanning.
- **Test Suite Dependency**: The test suite uses `tests/conftest.py` which imports `sqlmodel`.
  If `sqlmodel` is missing from the environment, test collection will fail for the entire suite,
  even for unit tests that do not use database features.
- **Filesystem Synchronization:** `DocumentStatus.NOT_PRESENT` marks files that were previously cataloged but are now deleted or missing from disk. Key behaviors:
  - Set during incremental scans when a file is no longer found (bypasses the standard processing pipeline).
  - Automatically purges the document from the Full-Text Search (FTS) index, preventing stale search results.

- **File Hashing Optimization**: In Python 3.11+, use `hashlib.file_digest(file_obj, "algorithm")` (e.g., `hashlib.file_digest(f, "sha256")`) for faster, C-optimized file hashing instead of manually reading files in chunks and calling `hasher.update()`. Do not include a `hasattr(hashlib, 'file_digest')` fallback or unused `chunk_size` parameters, as they are considered dead code.
- **Git Fetch Warning**: If `git log` shows limited commit history (e.g., only 1 commit),
  the repository environment may be a shallow clone. Run `git fetch --unshallow origin`
  to retrieve the full commit history before comparing branches or generating diffs. If this
  causes a fatal error on a complete repository, it is already fully cloned.
- **CLI Script Introspection**: When documenting or executing internal Python CLI scripts,
  do not guess CLI arguments based on function signatures. Verify the actual exposed flags
  by inspecting the script's `argparse` configuration (e.g., via `grep add_argument`).
- **Code Formatting**: Code formatting and linting should be performed using
  `uv run ruff format <modified_files>` and `uv run ruff check <modified_files>`.
  Avoid running formatting on the entire codebase (e.g., `uv run ruff format .`) to prevent
  out-of-scope changes that can introduce Python compatibility issues or clutter Pull Requests.
  Don't run `ruff format` on Markdown files: with `--preview` it can delete bullets.
- **Line Length**: Wrap new Markdown text at 80-120 characters. No CI check enforces this.
- **Missing Module Testing**: The test suite in `tests/` uses `tests/conftest.py` which
  imports `sqlmodel`. If `sqlmodel` is missing from the environment, test collection will
  fail for the entire suite, even for unit tests that do not use database features.

## 📝 Development Conventions

- **Checks Before Finishing:** Run `uv run pytest` and the pre-commit hooks on the final state of a change.

- **No Private Data in Git:** Never commit databases, logs or backups, or force-add an ignored file. They hold text and
  file names from private documents. The `no-private-data-files` hook blocks them by name. If it stops you, unstage the
  file; don't rename it or change the hook.

- **Test Growth Limit:** CI flags a Pull Request that adds more than 150 net lines to `tests/*.py`. First remove tests that
  repeat existing coverage. If the rest are needed, add a commit message line `Test-Growth-Reason: <why>`. Don't delete
  or compress useful tests to get under the limit.

- **No Invented Changes:** If the existing code is already correct, say so and don't open a Pull Request. Don't make a
  trivial edit or use `git commit --allow-empty` to produce one.

- **Async First:** The core pipeline is fully asynchronous. Always use `await` for I/O and DB operations.
- **Expected Empty Outcomes:** In the plugin architecture, plugins must gracefully handle expected empty outcomes (e.g., an image with no text in OCR) by returning success with empty content (e.g. `{"text": "", "extracted": True}`). Raising exceptions for expected empty conditions triggers the `TaskEngine` retry loop and inappropriately marks tasks as failed.
- **Files With Nothing to Read:** When a file gives no text, `find_unread_reason` in `src/core/unread_text.py` decides
  what that means. Document formats and locked files fail, so they stay visible and are tried again. Anything else is
  a success with empty text. Add a new document format there, even if no reader for it exists yet.
  A document that is complete but empty also succeeds: a blank Word file or workbook, a program's index file, or a PDF
  whose pages were all drawn and hold no words. A page without words is also tried sideways and upside down.
- **Plugin Architecture:** To add a new analyzer, create a new file in `src/plugins/` with a class that inherits
  from `AnalyzerBase` and is decorated with `@register_analyzer(name=..., depends_on=[...], version=...)`.
  `load_plugins` imports every file in that directory, but only decorated classes are registered. The
  `TaskEngine` then runs it based on its `should_run()` condition.
- **LLM Abstraction:** Do not call LLM libraries directly in plugins. Use the `LLMProvider`
  interface to ensure model portability. `OpenAIProvider` implements connection caching via a
  class-level `_cache` dict and a `get_provider()` class method, ensuring underlying HTTP clients
  are reused across file processing tasks.
- **Type Safety:** Use type hints throughout the codebase. `SQLModel` provides dual-purpose classes for both DB schema and Pydantic validation.
- **Error Handling:** If an LLM call fails or its reply can't be parsed, raise an exception. The `TaskEngine` retries the
  task and records the error in its `AnalysisTask`. Returning `skipped` with an `error` saves the task as completed, so
  it is never retried. `RouterPlugin` is the exception: it falls back to `GenericText`, and `idle_review.py` repairs it.
- **Linting:** The project uses `ruff` for linting and formatting. Ensure pre-commit hooks are enabled.
  - Run formatting with `uv run ruff format <modified_files>` and linting with `uv run ruff check <modified_files>`.
  - Do not run formatting on the entire codebase (e.g., `uv run ruff format .`) to prevent out-of-scope changes.
  - Don't run `ruff format` on Markdown files.

## ⚙️ Configuration
Settings are managed in `.env` or via CLI arguments in `scanner.py`. The `src/core/config.py` file includes an `update_config_from_cli` utility function designed to patch the global `config` object with CLI arguments, applying only non-`None` values that correspond to existing attributes in the `Settings` class.
- `LLM_PROVIDER` / `VISION_PROVIDER`: `openai` is the only supported value.
- `ASR_MODEL_PATH`: Speech-to-text model name on the server (default: `asr-default`).
- `DOCUMENT_MODEL_PATH`: Document converter name on the server (default: `MarkItDown`). `TextExtractorPlugin` uses it for
  `.docx` files and reads them locally if it isn't available. oMLX lists it only when "expose model" is on.
- `OMLX_API_KEY`: API key for the endpoint. It takes precedence over `OPENAI_API_KEY`.
- `MAX_CONCURRENT`: Number of files to process in parallel.
- `OPENAI_CONTEXT_WINDOW`: Context window of the text model in tokens (default: 237568). Must match the server's limit.
- `DEEP_SUMMARY_CHUNK_CHARS`: Longest text `DeepSummarizer` sends in one request (default: 200000).
- `VISION_MAX_PIXELS`: Limit image resolution to prevent OOM on local GPU/NPU.
