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

### 4. Summary Evaluation (`evaluate_summaries.py`)
Uses an LLM-as-a-judge to evaluate the accuracy, coverage, and hallucination rate of generated document summaries by comparing them against the original extracted text.

**Examples:**
```bash
# Randomly sample 10 documents and evaluate their summaries
python -m src.scripts.evaluate_summaries --samples 10

# Save detailed evaluation results to a JSON file
python -m src.scripts.evaluate_summaries --samples 5 --output eval_results.json
```

---

### 5. Inspect File (`inspect_file.py`)
Retrieves and displays all database metadata and analysis results for a specific file in a formatted Rich terminal layout. You can optionally use the `--yaml` flag to output the full record as YAML, including document metadata and analysis results. If using iTerm2, it will also display a visual preview of the image or a video thumbnail.

**Example:**
```bash
python -m src.scripts.inspect_file "/path/to/your/document.pdf"
```

---

### 6. Remove XML Records (`remove_xml_records.py`)
Finds and removes XML-related documents that match `.xml` file paths or XML/XHTML MIME types such as `text/xml`, `application/xml`, and `application/xhtml+xml`, along with their associated analysis tasks from the database. It also removes the corresponding Full-Text Search (FTS) records. This is useful for purging noise files that were ingested prior to being added to the ignore list.

**Example:**
```bash
python -m src.scripts.remove_xml_records
```

---

### 7. Report Failures (`report_failures.py`)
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

### 8. Scan Text Extraction Failures (`scan_text_failures.py`)
Scan a directory to identify files that fail text extraction, allowing you to test out the extraction logic locally on specific directories without running the full ingest pipeline.

**Examples:**
```bash
# Scan a directory
python -m src.scripts.scan_text_failures "/path/to/directory"

# Scan a directory with a limit on the number of files
python -m src.scripts.scan_text_failures "/path/to/directory" --limit 10
```

---

### 9. Duplicate Remover (`delete_duplicates.py`)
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

### 10. Task Invalidation (`invalidate_failed_tasks.py`)
Finds tasks in the database matching your filters and resets them to `PENDING`, along with
their parent documents, so they are re-scanned by the pipeline. Supports dry-runs and filters
by task name, error message sub-string, MIME type sub-string, and task status.

**Examples:**
```bash
# Preview tasks that would be invalidated (default status filter: FAILED)
python -m src.scripts.invalidate_failed_tasks --task Summarizer --dry-run

# Invalidate COMPLETED tasks whose error message contains a sub-string
python -m src.scripts.invalidate_failed_tasks --status COMPLETED --error "timeout"

# Preview the images whose saved vision analysis has no usable rating
python -m src.scripts.invalidate_failed_tasks --unrated-images --dry-run
```

**Flags:**
- `--task`: Filter by specific task name (e.g. `EmailParser`, `Summarizer`)
- `--error`: Filter by sub-string in error message
- `--mime`: Filter by MIME type sub-string (e.g. `message/rfc822`)
- `--status`: Filter by task status to invalidate, `FAILED` (default) or `COMPLETED`
- `--unrated-images`: Select only completed `VisionAnalyzer` tasks saved without a usable reply from the model, plus
  the `Summarizer` tasks for the same images. Can't be combined with `--task`, `--error` or `--status`
- `--ids-file`: Look only at the documents whose IDs are in this file, one per line. Also corrects their stored MIME
  types where the type is known to be wrong for the extension
- `--with-dependents`: Reset `TextExtractor` tasks together with every task that uses their text, such as `Router` and
  `Summarizer`. Can't be combined with `--task` or `--unrated-images`
- `--dry-run`: Print matching records without making changes

**Rescanning chosen documents:** after text extraction improves, reset the documents it helps, then process only those.
Without `--with-dependents` they get text but no new summary or category.
```bash
python -m src.scripts.invalidate_failed_tasks --ids-file ids.txt --with-dependents --dry-run
python -m src.scripts.invalidate_failed_tasks --ids-file ids.txt --with-dependents
python src/scanner.py --ids-file ids.txt
```

---

### 11. Idle GPU Review (`idle_review.py`)
Repairs and reviews a few analysis results, but only while nothing else uses the GPU. It is meant for a cron job:
it prints nothing if the GPU is busy or another run is still working.

It starts after 60 seconds without model server requests, with a GPU load of 20% or less and the model already loaded.
It checks for other requests again before every LLM call, and waits or stops if it finds any. A call that is already
running can't be paused.

Checks, in order of priority:

| Check | What it does |
|---|---|
| `repair-router`, `repair-estate`, `repair-passwords`, `repair-pii`, `repair-deep-summary` | Runs tasks again that were saved as completed after an LLM error, and **saves the new result** |
| `estate`, `passwords` | Runs the analyzer again and reports results that differ |
| `missed-estate` | Runs the estate check on 300 random documents that the Router kept away from it |
| `repair-important-summaries` | Regenerates summaries of financial and legal documents that contain the model's reasoning, and **saves the new summary** |
| `important-summaries` | Has the LLM score the other summaries of financial and legal documents |
| `repair-other-summaries`, `other-summaries` | The same two checks for other text documents. Images and code are left out |

Only the `repair-*` checks change results. The others save their verdict, and a proposed result if the check failed, in
the `reviewresult` table. Summaries and deep repairs skip texts over 200,000 characters.

**Examples:**
```bash
# Process up to 20 results
python -m src.scripts.idle_review

# Run a single check
python -m src.scripts.idle_review --check estate --max-files 5

# Show the progress of each check, then the failed reviews, then one review in full
python -m src.scripts.idle_review --status
python -m src.scripts.idle_review --failed
python -m src.scripts.idle_review --show 12
```

**Flags:**
- `--max-files`: Most results to process in one run (default: 20)
- `--minutes`: Start no new document after this many minutes (default: 10)
- `--check`: Run only this check. Can be repeated
- `--status`: Show the progress of each check. Doesn't use the GPU
- `--failed [N]`: List the latest N failed reviews (default: 20). Doesn't use the GPU
- `--show ID`: Show one review with the current and the proposed result. **This can print passwords**

## Find Locked Files (`find_locked_files.py`)

Checks every cataloged file that is still on disk, and lists the ones that need a password to open or may need one. It
reads only each file's structure and never tries a password. New files are checked during a scan, so run this for files
that were cataloged earlier, or after you unlock a file.

```bash
# List them without changing the catalog
python -m src.scripts.find_locked_files

# Also flag them for the dashboard's Locked filter, and clear flags that no longer apply
python -m src.scripts.find_locked_files --save
```

It can't tell whether Outlook data files (`.pst`), OneNote, Microsoft Money, TurboTax or Acronis files have a password.
For newer RAR archives (version 5), it notices only those that also hide their file names.

## Split Outlook Mailboxes (`split_pst.py`)

Writes each message of a `.pst` file to its own `.eml` file, so every email gets its own summary. The mailbox is only
read. Junk mail and the Deleted Items folder are left out, and a message found in several mailboxes is written once. Needs `readpst`, which
`make install` installs.

```bash
# The output folder must be new or empty. Keep it, because the catalog points to the files in it
python -m src.scripts.split_pst /path/to/mailbox.pst --output /path/to/new/folder

# Then catalog the messages
python src/scanner.py /path/to/new/folder
```

## General Usage Note
All scripts should be run from the root of the project using the `python -m src.scripts.<script_name>` syntax to ensure that internal imports and the `PYTHONPATH` are handled correctly.
