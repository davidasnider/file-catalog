
## 2026-12-03 - Removed duplicated config bullets in README
**Learning:** The "Key Configuration Options" section of README.md had four env vars
(USE_DOCUMENT_AI, DOC_AI_PROCESSOR_ID, GOOGLE_CLOUD_PROJECT, DOCUMENT_AI_LOCATION)
listed twice with conflicting detail — a merge artifact. All other config defaults in
README/AGENTS.md verified accurate against src/core/config.py on this run. Note:
DOC_AI_PROCESSOR_ID is read via os.getenv, NOT a Settings field; everything else maps
to pydantic-settings attributes. AGENTS.md script/CLI claims (flags in scanner.py,
argparse of all 7 utility scripts) also verified correct.

## 2026-12-08 - Missing invalidate_failed_tasks section in scripts README
**Learning:** The main README's "Utility Scripts" pointer lists Task Invalidation as covered by
src/scripts/README.md, but that file lacked a section for invalidate_failed_tasks.py — added one.
src/scripts/README.md is the canonical script reference; always cross-check its section list against
`ls src/scripts/` for missing scripts.

## 2026-12-12 - Stale --model-path flag in scripts README
**Learning:** src/scripts/README.md documented a `--model-path` flag for perf_test_llms.py
that does not exist (argparse only has `--dir`); models come from config (LLM_PROVIDER,
LLM_MODEL_PATH). When auditing script docs, diff each README example's flags against the
argparse add_argument list — this repo has had stale-flag bugs before. All other script
flags verified accurate against argparse in this run.

## 2026-12-16 - Dead docstring in src/db/engine.py init_db
**Learning:** `init_db()` had its "Initialize the database schema." docstring placed after
the local imports, making it a dead string expression (ast.get_docstring returned None).
Fixed by moving it to the first line of the body. To find more candidates, run an AST scan
for public functions where `ast.get_docstring` is None — several remain (e.g.,
`src/llm/*/get_provider`, `src/scanner.py:setup_logging`). Also verified this run: all
README config defaults match src/core/config.py, and every flag in src/scripts/README.md
matches the scripts' argparse definitions.

## 2026-12-20 - Stale --mime help text in invalidate_failed_tasks.py
**Learning:** The argparse help for `--mime` said "prefix" but the code uses `.contains()`
(substring); README already said sub-string. When auditing script docs, also diff argparse
*help strings* against actual filter semantics (contains vs startswith), not just flag names.

## 2026-12-26 - Docstring for OpenAIProvider.get_provider
**Learning:** Added the missing docstring to `OpenAIProvider.get_provider` (AGENTS.md documents
its caching behavior but the method had none; `clear_cache` right below it already had one).
Remaining no-docstring public functions from the AST scan include `src/scanner.py:setup_logging`,
`src/db/fts.py:get_fts_semaphore`, `src/core/gpu_idle.py:before_call/guarded_generate`, and many
plugin `should_run`/`analyze` methods — pick at most one per run.

## 2026-12-31 - Docstring for scanner.py setup_logging
**Learning:** Added the missing docstring to `setup_logging` in src/scanner.py. Remaining
no-docstring public functions: `src/db/fts.py:get_fts_semaphore`, `src/core/gpu_idle.py`
before_call/guarded_generate, and plugin `should_run`/`analyze` methods. Also note the doc
style in scanner.py is one-line and names config/LOG_FILE explicitly — match that.
