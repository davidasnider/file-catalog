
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
