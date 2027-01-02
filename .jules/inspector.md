
## 2026-11-21 - inspect_file.py has zero test coverage
**Learning:** `src/scripts/inspect_file.py` (714 lines) had no test file at all. Its
module import is side-effect free (no model loading, no DB init), so pure helpers like
`format_size`, `format_mtime`, `format_pii_value`, and the missing-file guard in
`display_image_iterm2` are trivially unit-testable (added 11 tests in
`tests/test_inspect_file_formatting.py`). Remaining untested: `get_matching_files()` /
`get_file_info()` (DB path-exact/endswith/basename matching) and `print_rich_analysis()`.
## 2026-12-05 - get_matching_files() DB matching cascade tested
**Learning:** Added tests/test_inspect_file_matching.py covering get_matching_files()
(exact path / suffix fragment / basename fallback cascade, empty-result + get_file_info
None case, malformed task JSON -> {"data": {}}). Pattern that works: sync fixture that
mock.patch.object's `inspect_file_module.async_session_maker` with a sessionmaker over the
conftest `test_engine`, then open sessions per test (`async with maker() as s:`). Avoid
opening a setup session across the yield — StaticPool in-memory SQLite is shared. Still
untested in inspect_file.py: get_file_info happy path (partially covered now) and the
rich-print helpers.

## 2026-12-08 - invalidate_failed_tasks.py now covered
**Learning:** `src/scripts/invalidate_failed_tasks.py` had zero tests; added
tests/test_invalidate_failed_tasks.py (8 tests) covering filters, dry-run and status reset.
Pattern: patch BOTH `async_session_maker` AND `init_db` via mock.patch.object on the imported
module (patching "src.db.engine.init_db" by string does not affect the module's imported
reference). Untested scripts remaining: perf_test_llms.py, scan_text_failures.py.

## 2026-12-10 - scan_text_failures.py now covered
**Learning:** `src/scripts/scan_text_failures.py` had zero tests; added
tests/test_scan_text_failures.py (5 tests) covering the invalid-directory guard, hidden-file
skipping, `--limit`, success/failure counting by MIME type and the all-success message.
Pattern: mock.patch.object on the imported module for `TextExtractorPlugin` (fake class with
scripted async analyze) and `detect_file_type`; the script builds its own rich Console, so
assertions use pytest's capsys on plain stdout text. Remaining untested scripts: perf_test_llms.py.

## 2026-12-12 - text_utils edge cases covered
**Learning:** `src/core/text_utils.py` email-parser aggregation branch and the
last-resort truncation heuristics in `repair_and_load_json` were untested; added
tests/test_text_utils_edges.py (8 tests). Note: the heuristic branch only fires when
`json_repair.repair_json` *returns* unparseable output — if it raises, the exception
propagates out of `repair_and_load_json` (the try only wraps `json.loads`). To force
the heuristic path in tests, monkeypatch `json_repair.repair_json` to return "" (it is
imported inside the function, so patching the module attribute works). Also: passing a
non-list `emails` value crashes with AttributeError in get_all_extracted_text.

## 2026-12-15 - remove_xml_records.py now covered
**Learning:** `src/scripts/remove_xml_records.py` had zero tests; added
tests/test_remove_xml_records.py (4 tests) covering extension match (case-insensitive),
MIME-type-only match, the empty-result no-op path, and multi-batch deletion (>500 docs).
Pattern: mock.patch.object on the imported module for `init_db` (async no-op) and
`async_session_maker`; create the `document_fts` FTS5 virtual table manually via raw SQL
(it is not part of SQLModel.metadata, same as tests/test_fts.py's fts_setup fixture).

## 2026-12-18 - video_analyzer.py now covered
**Learning:** `src/plugins/video_analyzer.py` had zero tests; added
tests/test_video_analyzer.py (8 tests) covering should_run gating, no-video-stream
and unknown-duration branches of extract_keyframes (fake PyAV container + patched
`av.open`, real tiny PIL image so JPEG save works; PyAV 19 is installed), the
vision-LLM load failure, no-keyframes skip result, single-frame (non-OpenAI) flow
and the all-segments-fail wrapped exception. Pattern: patch
`src.plugins.video_analyzer.get_llm_provider`; note the "Failed to load vision LLM"
raise happens BEFORE the try/except, so its message is not wrapped in "Video analysis
failed". Still untested: the OpenAI multi-image map-reduce synthesis flow (isinstance
check against OpenAIProvider makes it awkward to fake) and the transcript-trimming
branch.

## 2026-12-20 - mbox header helpers covered
**Learning:** Added tests/test_mbox_helpers.py (17 tests) covering _extract_sort_timestamp,
_get_message_id, _get_references and _make_eml_filename in extract_and_cleanup_mbox.py.
Note: the "no_subject" fallback in _make_eml_filename is dead code — _sanitize_filename("")
returns "unnamed", so the `or "no_subject"` branch can never fire (missing subjects produce
"..._unnamed.eml"). Also note pre-commit's ruff-format rewrites the file on first run;
re-run it until clean.

## 2026-12-23 - email_parser attachment edge cases covered
**Learning:** `src/plugins/email_parser.py` had only happy-path tests; added
tests/test_email_parser_edges.py (14 tests) covering attachment filename sanitisation
(`Path(name).name` strips `../../`, so nothing escapes the `[file]_attachments/` dir),
the `"unnamed"` fallback, RFC 2047 encoded-word filename decoding, the swallowed
mkdir/write failure branch (attachment still reported, body preserved), empty-payload
attachments (size 0 and NO directory created — `if payload:` guard), the no-overwrite
rule, `_is_mbox` matrix, extension-driven mbox selection in `analyze`, the wrapped
"Email parsing failed" error, empty .eml/.mbox results and the mbox `0_`/`1_` index
prefix for duplicate attachment names. Patterns that work: build multipart bytes with a
helper and parse via `plugin._parse_eml(str(path))` (sync, no asyncio needed); use
`asyncio.run(plugin.analyze(...))` only where the async wrapper is under test. Note an
encoded-word filename must include the trailing `?=` (`=?utf-8?B?...?=`) or
`get_filename()` returns None. Also: `MAX_EMAILS_FROM_MBOX` truncation is untestable
without 1000 messages — left uncovered on purpose.

## 2026-12-28 - find_unread_reason covered
**Learning:** `src/core/unread_text.py` had zero direct tests; added tests/test_unread_text.py
(11 tests) covering empty-file short-circuit, document MIME/extension/tax-prefix matching,
case-insensitive extensions, NEEDS_PASSWORD vs SUSPECTED lock reporting and the swallowed
find_lock exception. Pattern: monkeypatch `src.core.unread_text.find_lock` (imported into the
module namespace). Note: find_unread_reason calls path.stat() unguarded, so a missing file
raises FileNotFoundError — callers must pass existing paths.

## 2026-12-30 - OpenAIProvider kwargs preparation covered
**Learning:** `src/llm/openai.py::_prepare_chat_kwargs` had zero direct tests; added
tests/test_openai_kwargs.py (16 tests) covering the o1/o3 reasoning branch
(reasoning_effort, max_completion_tokens, no temperature), the extra_body
"thinking" branch for local servers, None-value omission, the OpenAI whitelist
that drops arbitrary plugin kwargs (they would raise TypeError and fail the task),
response_format consumption, `_get_kwargs_hash` order-insensitivity/"default" for
empty kwargs, and generate()'s json/json_schema/None response-format mapping. Note:
generate() always passes `response_format=` explicitly to the client (possibly None),
so assert on its value, not on absence. No new tests for get_context_window/
get_max_output_tokens (one-liners reading config).

## 2027-01-02 - gpu_idle.py direct branches covered
**Learning:** `src/core/gpu_idle.py`'s `_get_json`, `gpu_percent`, `_model_is_loaded` and the
APIStatusError mapping in `guard()` had no direct tests because test_idle_review.py patches `_get_json`
away. Added tests/test_gpu_idle_gate.py (18 tests): URL building strips a trailing `/v1` and slash,
OSError/ValueError -> ServerUnavailable with the path in the message, missing status keys raise,
alias-or-id model matching, ioreg parsing (max over devices, 100 fallback), and guard() turning
429/507 into ServerUnavailable while a 400 propagates. Patterns: patch `gpu_idle.urllib.request.urlopen`
with a fake returning io.BytesIO(json); `subprocess.run` via SimpleNamespace(stdout=...);
APIStatusError needs (message, response=MagicMock(status_code=N), body=None). Careful with
`guard()`'s `llm.client = llm.client.with_options(...)` — hold a reference to the old client mock
before calling guard, or its call log is orphaned. New test file exceeds the CI 150-line growth
limit; commit needs `Test-Growth-Reason:`.
