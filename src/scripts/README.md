# Utility Scripts

This directory contains standalone utility scripts for pre-processing data, managing the Full-Text Search (FTS) index, and performing maintenance on the file catalog.

## Available Scripts

### 1. MBOX Exploder (`extract_and_cleanup_mbox.py`)
Bulk extract mailbox files (`.mbox`, `.mbx`, `.mbs`) into individual `.eml` files. This script automatically groups conversation threads into subdirectories based on `Message-ID` and `Subject` headers.

**Why use this?**
The main scanner ignores mailbox container files such as `.mbox`, `.mbx`, and `.mbs`. Running this script first converts them into individual `.eml` files so the emails are indexed and searchable.

**Examples:**
```bash
# Preview what would be extracted without making changes
python -m src.scripts.extract_and_cleanup_mbox /path/to/mail --dry-run

# Extract all mailboxes and DELETE the original .mbox files (Standard usage)
python -m src.scripts.extract_and_cleanup_mbox /path/to/mail

# Extract mailboxes but KEEP the original files
python -m src.scripts.extract_and_cleanup_mbox /path/to/mail --keep
```

---

### 2. Archive Extractor (`extract_and_cleanup_archives.py`)
Recursively extracts compressed archives (`.zip`, `.tar.gz`, `.7z`, etc.) into nested folders and removes the original archive.

**Note on .7z Support:**
Extraction of `.7z` files requires the `archives` optional dependency (`uv add "file-catalog[archives]"`). If missing, the script will log a warning and skip `.7z` files.

**Examples:**
```bash
# Extract all archives in a directory recursively
python -m src.scripts.extract_and_cleanup_archives /path/to/archives

# Extract archives but keep the original compressed files
python -m src.scripts.extract_and_cleanup_archives /path/to/archives --keep
```

---

### 3. FTS Index Synchronizer (`sync_fts.py`)
Manually trigger a synchronization between the primary SQLite database and the Full-Text Search (FTS5) index for documents currently marked `DocumentStatus.COMPLETED`.

**Examples:**
```bash
# Synchronize documents in the COMPLETED state to the search index
python -m src.scripts.sync_fts
```

---

### 4. Performance Benchmarking (`perf_test_llms.py`)
Test the inference speed and memory consumption of configured LLM providers (`mlx`, `llama_cpp`, `gemini`) on your local hardware. The provider and model are taken from the configuration (e.g., `LLM_PROVIDER`, `LLM_MODEL_PATH`).

**Examples:**
```bash
# Benchmark the configured provider using sample files in the current directory
python -m src.scripts.perf_test_llms

# Use sample text files from a specific directory
python -m src.scripts.perf_test_llms --dir /path/to/sample/files
```

---

### 5. Summary Evaluation (`evaluate_summaries.py`)
Uses an LLM-as-a-judge to evaluate the accuracy, coverage, and hallucination rate of generated document summaries by comparing them against the original extracted text.

**Examples:**
```bash
# Randomly sample 10 documents and evaluate their summaries
python -m src.scripts.evaluate_summaries --samples 10

# Save detailed evaluation results to a JSON file
python -m src.scripts.evaluate_summaries --samples 5 --output eval_results.json
```

---

### 6. Inspect File (`inspect_file.py`)
Retrieves and displays all database metadata and analysis results for a specific file in a formatted Rich terminal layout. You can optionally use the `--yaml` flag to output the full record as YAML, including document metadata and analysis results. If using iTerm2, it will also display a visual preview of the image or a video thumbnail.

**Example:**
```bash
python -m src.scripts.inspect_file "/path/to/your/document.pdf"
```

---

### 7. Remove XML Records (`remove_xml_records.py`)
Finds and removes XML-related documents that match `.xml` file paths or XML/XHTML MIME types such as `text/xml`, `application/xml`, and `application/xhtml+xml`, along with their associated analysis tasks from the database. It also removes the corresponding Full-Text Search (FTS) records. This is useful for purging noise files that were ingested prior to being added to the ignore list.

**Example:**
```bash
python -m src.scripts.remove_xml_records
```

---

### 8. Report Failures (`report_failures.py`)
Generate a report of pipeline failures from the database, utilizing a refactored
architecture that separates database fetching logic from presentation logic.

**Examples:**
```bash
# Output failures in a table format (default)
python -m src.scripts.report_failures

# Output failures in JSON format
python -m src.scripts.report_failures --format json

# Filter by specific task name
python -m src.scripts.report_failures --task TextExtractor

# Filter by file extension
python -m src.scripts.report_failures --ext .pdf
```

---

### 9. Scan Text Extraction Failures (`scan_text_failures.py`)
Scan a directory to identify files that fail text extraction, allowing you to test out the extraction logic locally on specific directories without running the full ingest pipeline.

**Examples:**
```bash
# Scan a directory
python -m src.scripts.scan_text_failures "/path/to/directory"

# Scan a directory with a limit on the number of files
python -m src.scripts.scan_text_failures "/path/to/directory" --limit 10
```

---

### 10. Duplicate Remover (`delete_duplicates.py`)
Finds and deletes duplicate files based on SHA-256 hashes. In case of duplicates, it automatically preserves the version with the shortest file path (fewer characters) and deletes the rest.

**Examples:**
```bash
# Preview duplicates that would be deleted (Recommended first step)
python -m src.scripts.delete_duplicates "/path/to/directory" --dry-run

# Delete duplicates for real
python -m src.scripts.delete_duplicates "/path/to/directory"
```

**Flags:**
- `--dry-run`: Preview deletions without removing files (recommended first step)
- `--allow-cwd`: Allow scanning the current working directory (blocked by default to prevent accidental self-deletion)
- `--allow-root`: Allow scanning the filesystem root directory (blocked by default; use with extreme caution)
- `--yes`: Skip the interactive y/N confirmation prompt before deleting (use with caution)

The script prompts for confirmation before performing real deletions (unless `--yes` is provided).

---

### 11. Task Invalidation (`invalidate_failed_tasks.py`)
Finds tasks in the database matching your filters and resets them to `PENDING`, along with
their parent documents, so they are re-scanned by the pipeline. Supports dry-runs and filters
by task name, error message sub-string, MIME type sub-string, and task status.

**Examples:**
```bash
# Preview tasks that would be invalidated (default status filter: FAILED)
python -m src.scripts.invalidate_failed_tasks --task Summarizer --dry-run

# Invalidate COMPLETED tasks whose error message contains a sub-string
python -m src.scripts.invalidate_failed_tasks --status COMPLETED --error "timeout"
```

**Flags:**
- `--task`: Filter by specific task name (e.g. `EmailParser`, `Summarizer`)
- `--error`: Filter by sub-string in error message
- `--mime`: Filter by MIME type sub-string (e.g. `message/rfc822`)
- `--status`: Filter by task status to invalidate, `FAILED` (default) or `COMPLETED`
- `--dry-run`: Print matching records without making changes

## General Usage Note
All scripts should be run from the root of the project using the `python -m src.scripts.<script_name>` syntax to ensure that internal imports and the `PYTHONPATH` are handled correctly.
