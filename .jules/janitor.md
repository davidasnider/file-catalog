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
