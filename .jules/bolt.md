## 2025-02-27 - Dashboard Metrics N+1 Query Optimization
**Learning:** The Streamlit dashboard's `get_global_metrics` function
originally made three separate, sequential database queries to calculate total,
completed, and failed document counts on every dashboard load or filter action.
Because this is executed constantly as users interact with the UI, this
"1+1+1" query pattern caused unnecessary database overhead and lock
contention.
**Action:** Always look for opportunities to consolidate multiple sequential
scalar queries into a single query using conditional aggregation (e.g.,
`func.sum(case(...))`) to reduce database round-trips and improve
responsiveness.

## 2025-02-27 - Replace DB queries for distinct statuses with Enum iteration
**Learning:** The `get_all_statuses` and `get_all_task_statuses` functions in
the Streamlit app queried the database for distinct statuses using `SELECT
DISTINCT`. These statuses are statically defined in `DocumentStatus` and
`TaskStatus` enums. Querying a potentially large table for static enum values
is unnecessary overhead.
**Action:** Replace `SELECT DISTINCT` queries on enum columns with direct
iteration over the Python Enum values to avoid database queries entirely.

## 2023-10-27 - Batch Fetching to Resolve N+1 Queries
**Learning:** In script utilities like `evaluate_summaries.py`, fetching
related data (like `Document` and `AnalysisTask`) inside a loop for each item
(N+1 query problem) can cause significant performance bottlenecks, especially
since the `session.execute` round trips are asynchronous and add overhead.
**Action:** When fetching related data for a known list of IDs, use a single
batch fetch with `Column.in_(ids)` and construct a Python dictionary (e.g.,
`defaultdict`) to map the results back to the original entities. This replaces
O(N) queries with O(1) queries.

## 2026-09-12 - SQLite json_each for IN clauses
**Learning:** SQLite's default parameter limit is 999, requiring chunking of
`IN()` clauses for large batches. This causes N+1 queries. Using SQLite's
`json_each()` table-valued function on a JSON-serialized list of IDs allows
for single-query expansion, eliminating round trips while supporting large
`IN()` clauses natively.
**Action:** Always prefer `json_each` over chunked `IN()` clauses for batch
SQLite queries when dealing with large lists of identifiers.

## 2026-10-15 - Offloading Blocking OCR and Image File I/O in Async Contexts
**Learning:** Synchronous image file operations (e.g. `PIL.Image.open`) and
blocking CPU/I/O-heavy OCR extraction (e.g. `pytesseract.image_to_data`) called directly
inside async plugin methods block the main asyncio event loop, slowing down concurrent document processing.
**Action:** Offload synchronous image file operations and pytesseract calls to worker threads using `asyncio.to_thread`.

## 2026-03-31 - Offloading Synchronous File Hashing in Async Context
**Learning:** Calling synchronous file I/O operations (such as computing
file hashes chunk by chunk) inside `async def` methods blocks the asyncio
event loop thread, causing severe latency spikes (e.g., ~610ms event loop
blocking) for concurrent tasks.
**Action:** Always wrap synchronous disk or CPU bound operations in
`await asyncio.to_thread(...)` when operating within an async call path.

## 2026-10-24 - Faster File Hashing with hashlib.file_digest
**Learning:** In Python 3.11+, `hashlib.file_digest(file_obj, "algorithm")` provides a fast, C-optimized way to compute file hashes instead of manually reading files in chunks and calling `hasher.update()`. This significantly reduces overhead for large files.
**Action:** Always prefer `hashlib.file_digest` over manual chunked reading when computing file hashes. Do not include a `hasattr(hashlib, 'file_digest')` fallback or unused `chunk_size` parameters, as they are considered dead code.

## 2026-11-16 - TaskEngine per-plugin session.refresh was redundant
**Learning:** `TaskEngine.process_document` ran `await session.refresh(task)` after
committing each plugin task, issuing one extra SELECT per executed plugin run. It was
redundant: the row is created/modified in that same session, sessions are configured with
`expire_on_commit=False`, and new-task ids are assigned at flush (commit) time, so the
in-memory attributes were already current. Related non-issue: `session.get(AnalysisTask, ...)`
inside `execute_plugin`'s retry loop is an identity-map hit on the same session, NOT a DB
round trip — it only looks like per-retry queries. Also noticed (not fixed):
`src/scripts/inspect_file.py::get_matching_files` still queries tasks per matched document,
but it is a CLI utility that almost always matches one file, so impact is low.
**Action:** When auditing TaskEngine for query waste, ignore `session.get()` calls on a
shared session (identity-map hits) and focus on real round trips: `session.execute`,
`session.refresh`, and reads across *different* sessions. Removed the refresh (verified by
full suite, 269 passed).

## 2026-11-22 - app.py detail view parsed task result_data twice per task
**Learning:** In `app.py`'s document detail view, `get_task_status_color(task)` (which does
`json.loads` on potentially multi-MB `result_data`) was called once per task in the
sort key AND twice inside the render loop (skip check + expander label). The loop double-call
was fixed in this run. A further optimization remains: colors could be memoized once per task
before sorting (3 parses -> 1), but that is a slightly bigger restructure. Also, in
`src/plugins/text_extractor.py`, per-call `re.findall` with constant patterns is a non-issue:
CPython's `re` module caches compiled patterns internally, so "regex in loop" candidates there
save nothing. `TaskEngine.execute_plugin` commits on every status transition (crash-safety),
so reducing commit frequency is NOT a safe Bolt change. `scanner.py::_load_and_queue_existing_docs`
does blocking `os.path.exists` per doc in an async fn, but only at startup and each call is a
single cheap syscall — not worth `asyncio.to_thread` (thread hop costs more).
**Action:** Next run: consider memoizing task colors in app.py before sorting; skip the
text_extractor regex, TaskEngine commit cadence, and startup os.path.exists candidates.

## 2026-12-03 - app.py task color memoization completed
**Learning:** The detail view now computes `get_task_status_color` once per task via a `{t.id: color}` dict before sorting; both the sort key and the render loop do dict lookups. Remaining waste (not fixed, deliberately out of scope): for COMPLETED tasks with result_data the same JSON is still parsed a 3rd time by the render loop's `json.loads(task.result_data)` at ~app.py:631 — sharing the parsed dict with the color logic needs a larger restructure. `scanner.py` main-loop queries are already batched; task_engine `session.get` calls remain identity-map hits, not round trips.
**Action:** If revisiting app.py detail-view performance, the only remaining per-task JSON parse to eliminate is reusing one parsed result_data dict for both coloring and rendering.

## 2026-12-07 - app.py detail view now parses result_data once per task
**Learning:** The remaining double-parse flagged in the 2026-12-03 entry is fixed:
`_load_result_data(task)` parses each task's `result_data` once into a
`{task_id: parsed_or_None}` dict, shared by `get_task_status_color(t, parsed_data=...)`
(and the sort key) and the render loop. The `_UNSET` sentinel distinguishes "not
supplied" from "parse failed (None)". The render loop's visualization chain was kept
at its original indent by wrapping it in an `else:` instead of dedenting, which keeps
the diff small.
**Action:** The app.py detail view no longer has per-task JSON parse waste. Remaining
low-value candidates: `inspect_file.py::get_matching_files` per-doc task query (CLI,
rarely matches >1 file) and the smart-filter JSON parses in app.py's list view (only
run when a smart filter is selected). Skip both unless bigger wins are exhausted.

## 2026-12-10 - inspect_file.py N+1 task fetch batched
**Learning:** `src/scripts/inspect_file.py::get_matching_files` ran one task query per
matched document. The suffix/basename fallback steps can match many documents (e.g. a bare
filename like "report.pdf" across the whole catalog), so this was a real N+1, not just a
single-file CLI path. It is now batched with chunked `IN()` (900) and a dict keyed by
document_id; per-document task order is unchanged (rowid order preserved).
**Action:** The known low-value candidates from the 2026-12-07 entry are now exhausted
(inspect_file N+1 fixed). Remaining: app.py smart-filter JSON parses (only run when a smart
filter is selected) — still low value; skip unless something bigger appears. scanner.py,
task_engine.py, fts.py and app.py detail/list views are all well optimized; don't re-audit
them from scratch.

## 2026-12-16 - mbox thread builder parsed headers twice per message
**Learning:** `_build_threads` in `src/scripts/extract_and_cleanup_mbox.py` ran
`_get_message_id` and `_get_references` (header lookups + regex findall) once in
its phase-1 loop and again in its phase-2 loop for the same messages. Now parsed
once into a `parsed_headers` list reused by both phases. Other scripts audited
this run (delete_duplicates, report_failures, scanner get_stats/main loop) were
already efficient; deep_summarizer's sequential Map-phase LLM calls look parallelizable
but are deliberately serialized for local single-model providers — do not gather them.
**Action:** Don't re-audit delete_duplicates.py or report_failures.py; check the mbox
script's remaining per-message helpers (`_extract_date_prefix`/`_extract_addr_local`)
only if a real bottleneck appears.

## 2026-12-19 - language_detector ran full detection twice per document
**Learning:** `LanguageDetectorPlugin.analyze` called both `detect()` and
`detect_langs()` on the same text. langdetect's `detect()` is literally just
the top entry of `get_probabilities()` (what `detect_langs` returns), so the
whole detection pipeline ran twice per document. Fixed by calling
`detect_langs()` once and deriving the code from `language_probs[0].lang`.
Note: langdetect's UNKNOWN_LANG is `'unknown'` (not `'und'`).
**Action:** Don't re-audit language_detector.py; the double detection is gone.
judge.py, video_analyzer.py and spreadsheet-ish plugins were skimmed this run —
their costs are dominated by LLM calls, no safe Bolt win found there.

## 2026-12-22 - video_analyzer keyframe extraction offloaded to thread
**Learning:** `VideoAnalyzerPlugin.analyze` called the synchronous, CPU/IO-heavy
`extract_keyframes` (PyAV seek+decode of up to 100 frames, JPEG saves) directly inside
the async method, blocking the event loop for seconds per video. Now wrapped in
`asyncio.to_thread`, matching the earlier OCR/hashing offloads. Existing tests patch
`extract_keyframes` with plain functions, which work unchanged inside `to_thread`.
**Action:** Don't re-audit video_analyzer's blocking decode path. The remaining
per-batch LLM calls in its loop are sequential by design (map-reduce over segments);
do not gather them.

## 2026-12-25 - process_image blocked the event loop on image encoding
**Learning:** `OpenAIProvider.process_image` (src/llm/openai.py) did PIL open/convert,
resize, JPEG encode and base64 inline in the async method — blocking the event loop for
every image VisionAnalyzer (runs on all images) and VideoAnalyzer process. Now the per-image
work is a nested `_load_image` helper awaited via `asyncio.to_thread`; output order and
error handling (log + skip) are unchanged. The existing tests in tests/test_openai.py cover
single and multi-image paths, so no new test was needed.
**Action:** Don't re-audit openai.py's process_image; the remaining LLM-provider methods
(generate, transcribe, convert_document) are already non-blocking or offloaded.

## 2026-12-28 - fetch_smart_filter_counts consolidated to one query
**Learning:** `fetch_smart_filter_counts` in `src/ui/queries.py` ran four separate
`COUNT(DISTINCT document_id)` queries over AnalysisTask (one per smart filter), each a
full json_valid/json_extract scan, on every Processing page render (cached 300s). It now
builds one SELECT with four `count(DISTINCT ...) FILTER (WHERE <condition>)` aggregates
via SQLAlchemy's `.filter()` on the aggregate — verified identical output and key order
against the old per-filter queries. SQLite 3.50 in this env supports FILTER + DISTINCT.
**Action:** Don't re-audit fetch_smart_filter_counts; it is one scan now. The rest of
src/ui/queries.py was already cached and batched; app_pages/files.py, details.py,
gallery.py and previews.py were audited this run and are clean. gpu_idle.py's polling
loop is by design; scan_text_failures.py / find_locked_files.py / invalidate_failed_tasks.py
are occasional CLI scripts with no N+1.

## 2027-01-01 - read_fpt recomputed memo column slices per row
**Learning:** `read_fpt` in `src/core/dbase_text.py` called `table.positions("M")`
inside the per-row loop, rebuilding the slice list for every table row; `read_dbf`
in the same file already hoisted its equivalent call. Hoisting it is a 2-line fix.
The repo is otherwise very well optimized: scanner main loop, task_engine, FTS sync,
UI queries and the LLM providers have all been audited by earlier runs. The only
known remaining item is smart-filter JSON parses in app.py's list view (only run
when a smart filter is selected).
**Action:** Don't re-audit dbase_text.py's read_dbf/read_fpt hoisting; next run,
check small core readers (file_text.py, email_text.py, office_text.py, legacy_text.py)
for the same hoisting pattern before looking at scripts.
