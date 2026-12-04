
## 2026-12-03 - Removed duplicated config bullets in README
**Learning:** The "Key Configuration Options" section of README.md had four env vars
(USE_DOCUMENT_AI, DOC_AI_PROCESSOR_ID, GOOGLE_CLOUD_PROJECT, DOCUMENT_AI_LOCATION)
listed twice with conflicting detail — a merge artifact. All other config defaults in
README/AGENTS.md verified accurate against src/core/config.py on this run. Note:
DOC_AI_PROCESSOR_ID is read via os.getenv, NOT a Settings field; everything else maps
to pydantic-settings attributes. AGENTS.md script/CLI claims (flags in scanner.py,
argparse of all 7 utility scripts) also verified correct.
