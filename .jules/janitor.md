## 2026-12-21 - Removed hello-world main.py stub
**Learning:** `src/db/engine.py`'s `set_sqlite_pragma` and all plugin classes
(`AudioTranscriberPlugin`, `VisionAnalyzerPlugin`, etc.) appear unreferenced by grep
but are live: the former is a SQLAlchemy `@event.listens_for` callback, the latter are
loaded dynamically by `plugin_registry`. Don't flag them. The root `main.py` hello-world
stub was dead and has been removed (no pyproject entry point).

## 2026-12-25 - Unused loop variable in text_extractor mbox parse
**Learning:** The project's ruff config does not enable B007/F841, so unused loop
variables slip through lint. `uv run ruff check --select F401,F841,B007 src` still
flags a few (delete_duplicates.py, extract_and_cleanup_mbox.py x2,
invalidate_failed_tasks.py) — future janitor runs can remove one per run. Plugin
classes and SQLAlchemy event callbacks are live despite grep misses (see earlier entry).

## 2026-12-28 - Removed unused size loop variable in delete_duplicates
**Learning:** One B007 item from the 2026-12-25 entry is now fixed (delete_duplicates.py).
Remaining for future runs: extract_and_cleanup_mbox.py lines 232 ('msg') and 276
('root_id'), invalidate_failed_tasks.py line 163 ('i'). Fix one per run.

## 2026-12-30 - Unused root_id loop variable in extract_and_cleanup_mbox
**Learning:** Fixed the 2026-12-28 `root_id` item (phase 3 now iterates
`thread_groups.values()`). Remaining for future runs: extract_and_cleanup_mbox.py
line 232 (`msg` in the phase-1 loop over `parsed_headers`; rename to `_msg`) and
invalidate_failed_tasks.py line 163 (`i`). Fix one per run. Note: repo ruff config
does not enable B007, so pre-commit stays green even with the remaining warnings.
