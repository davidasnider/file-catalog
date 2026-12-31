## 2024-05-15 - Streamlit Accessibility and Empty States
**Learning:** Adding `help` parameters to Streamlit UI components (like
multiselects and columns) acts as accessible tooltips, significantly
improving the experience for users unsure about filter functionality.
Additionally, replacing generic "No documents found" messages with actionable
empty states (e.g., "Try adjusting your criteria in the sidebar") reduces
user frustration when filtering yields no results.
**Action:** Always provide `help` tooltips on interactive filters and ensure
empty states guide the user on how to resolve the empty condition.

## 2024-05-16 - Empty States and Warnings
**Learning:** Generic `st.info` messages for empty states (e.g., "No documents
found") lack visual prominence and clear indication that user action might be
required. Using `st.warning` instead draws more attention and better suits
situations where a filter yielded no results, prompting the user to adjust
their criteria. Adding context (like "It may still be processing") to empty
state messages prevents user confusion when data is temporarily missing.
**Action:** Use `st.warning` for empty states resulting from active filtering
to better highlight the need for user adjustment. Always provide helpful
context in empty state messages to explain *why* it might be empty (e.g.,
queueing, processing) rather than just stating that it *is* empty.

## 2024-06-25 - Streamlit Layout Constraints and State Management
**Learning:** Placing wide dataframes inside `st.sidebar` severely restricts
readability and creates a cramped UX. Following constraints to place tables in
the main view significantly improves data accessibility. Additionally,
providing feedback for actions that trigger a page reload (like clearing
cache) requires persisting a flag in `st.session_state` before `st.rerun()`,
then checking and clearing it at the top of the script to display an
`st.toast()`.
**Action:** Always place dataframes in the main layout and use
`st.session_state` for cross-rerun UI feedback.

## 2026-09-26 - Document Index Layout Consistency
**Learning:** Hiding structural UI elements like section headers (e.g.,
`st.subheader("Document Index")`) when the content beneath them is empty
(like a filtered-out dataframe) causes jarring layout shifts and context loss.
Users benefit from seeing the header remain in place, acting as an anchor, even
if the content below it is an empty state warning.
**Action:** Always render structural headers before evaluating conditional
logic that might early-return or display empty states, ensuring the layout
remains consistent regardless of filter results.

## 2026-10-17 - Selection Empty State Visibility
**Learning:** Using `st.info` for the primary selection prompt empty state ("Select a document from the table above...") is often overlooked by users because it blends in too much with the UI, especially when data is present in the table but nothing is selected. `st.warning` is more effective at drawing attention to actionable next steps when the detail view is empty.
**Action:** Use `st.warning` instead of `st.info` for empty states that require user action to populate the view, even if it's just selecting an item from a list.

## 2026-10-24 - Empty State Actionability
**Learning:** Using `st.write` or generic strings for empty states (like "No text extracted" or "No result data available") fails to provide users with actionable next steps or context on *why* the data is missing. Replacing these with `st.warning` visually draws the user's attention, and providing explicit context (e.g., "The task may still be processing" or "Try ensuring the file... requires OCR") significantly reduces user frustration and confusion.
**Action:** Always use `st.warning` for empty data states, and accompany the warning with specific context or troubleshooting steps explaining the absence of data.

## 2026-11-16 - CLI Surface Untouched by Earlier Runs
**Learning:** All prior Palette work targeted the Streamlit dashboard, but this repo's CLI (src/scanner.py plus the scripts in src/scripts/) is also an interface. Most of it is already well-behaved: bad directory paths are caught with logger.error, and inspect_file.py reports errors through a rich Console (stderr by default). src/scanner.py's missing-directory error was the lone offender, printing "Error:" plus full help to stdout; it is now on stderr (exit code 1 unchanged).
**Action:** If looking for more CLI candidates, try checklist B-6 (add an epilog with a real example to scanner.py --help) or raw value formatting in CLI output; verify whether errors already reach stderr before assuming they don't.

## 2026-11-21 - Exit code and stderr for bad-directory errors
**Learning:** `src/scripts/scan_text_failures.py` printed its "not a valid directory"
error to stdout (this repo's rich version defaults `Console()` to stdout) and returned,
exiting 0 — so a typo'd path looked like a successful scan. Fixed by adding the same
`parser.error(...)` guard in `main()` that `delete_duplicates.py` already uses (stderr,
exit 2). Note: an earlier journal entry called rich Console "stderr by default"; in the
installed version the default is stdout — scripts that look like they report errors via a
plain `Console()` may still be writing to stdout.
**Action:** Other directory-taking scripts were not re-audited for the same exit-0
pattern; check any script whose error path does `console.print(...)` + `return` before
assuming it signals failure correctly. The scanner.py --help epilog (B-6) is still an
open, known-good candidate.

## 2026-12-05 - Added example epilog to scanner.py --help
**Learning:** The long-open B-6 candidate (scanner.py --help epilog) is now done.
Note: argparse's default HelpFormatter collapses newlines in `epilog=` via
textwrap.fill; you must also pass
`formatter_class=argparse.RawDescriptionHelpFormatter` to keep example lines
on separate lines. That formatter only affects description/epilog, not option help.
**Action:** CLI B-6 is no longer an open candidate in src/scanner.py. Other
scripts (inspect_file.py, delete_duplicates.py, report_failures.py) do not yet
have example epilogs if you want a follow-up run.

## 2026-12-08 - Added example epilog to report_failures.py --help
**Learning:** The 2026-12-05 journal note listed inspect_file.py, delete_duplicates.py
and report_failures.py as scripts without example epilogs. report_failures.py is now done.
**Action:** Remaining B-6 candidates: inspect_file.py and delete_duplicates.py (if they
lack epilogs). Also still open: audit remaining directory-taking scripts for the
console.print + return exit-0 pattern.

## 2026-12-11 - Added example epilog to delete_duplicates.py --help
**Learning:** The 2026-12-08 journal note listed inspect_file.py and delete_duplicates.py
as the remaining B-6 candidates. delete_duplicates.py is now done (epilog with --dry-run
and --yes examples, using RawDescriptionHelpFormatter).
**Action:** Remaining B-6 candidate: inspect_file.py (no epilog yet). Also still open:
audit remaining directory-taking scripts for the console.print + return exit-0 pattern.

## 2026-12-14 - Added example epilog to inspect_file.py --help
**Learning:** The last remaining B-6 candidate (inspect_file.py epilog) is now done.
**Action:** All known B-6 candidates are complete. Next runs should audit the remaining
directory-taking scripts (extract_and_cleanup_mbox.py, extract_and_cleanup_archives.py)
for the console.print + return exit-0 pattern, or look at Streamlit checklist items not
yet covered (raw value formatting, destructive-button confirmations).

## 2026-12-17 - Exit non-zero for bad directories in extract scripts
**Learning:** The 2026-12-14 journal item (audit extract_and_cleanup_mbox.py and
extract_and_cleanup_archives.py for the exit-0 pattern) is now done: both scripts'
`main()` gained a `parser.error(...)` guard right after `parse_args()`, matching
scan_text_failures.py and delete_duplicates.py (stderr, exit 2). The guard runs before
the "Are you sure?" confirmation prompt, so a typo'd path fails fast.
**Action:** Remaining directory-taking scripts still to audit for the same pattern:
remove_xml_records.py, invalidate_failed_tasks.py, evaluate_summaries.py (if they take a
directory). Otherwise the CLI exit-code/stderr work looks complete.

## 2026-12-20 - Status column emoji paired with status name
**Learning:** The main document table's "Document Status" column previously showed only a colored emoji (e.g. 🟡), so status meaning was carried by colour alone — hard for screen readers and unclear to new users. It now shows "🟡 PENDING" (emoji + status name), and the column width was bumped from small to medium.
**Action:** If more colour-only UI remains (e.g., task expander headers use bare status emojis), pair the emoji with a word. The remove_xml_records.py / invalidate_failed_tasks.py scripts take no directory argument, so the exit-0 audit from 2026-12-17 does not apply to them; evaluate_summaries.py still has no epilog if a B-6 follow-up is wanted.

## 2026-12-23 - Added example epilog to evaluate_summaries.py --help
**Learning:** The last B-6 candidate from the 2026-12-14 journal (evaluate_summaries.py epilog) is now done, using the same pattern as report_failures.py (epilog + RawDescriptionHelpFormatter).
**Action:** All known B-6 CLI candidates are complete. Remaining open ideas: pair the task expander header emoji with a status word in app.py (careful: get_task_status_color has special cases — ⚪ skipped, 🔴 no-text-extracted — that can contradict task.status.name), or raw-value formatting in CLI output.

## 2026-12-26 - Human-readable byte counts in delete_duplicates.py
**Learning:** `delete_duplicates.py` printed raw byte counts ("1048576 bytes") in its
dry-run lines and the "Total space saved" summary. It now formats them with a local
`format_size` helper (same style as `src/ui/details.py::_format_size`). No tests asserted
the old strings, so no test changes were needed.
**Action:** Remaining open ideas: raw-value formatting in other CLI output (check
find_locked_files.py, idle_review.py summaries), or Streamlit destructive-button
confirmations. The dashboard pages (files.py, processing.py) are already well polished.

## 2026-12-28 - Readable judge scores in idle_review.py --show
**Learning:** `idle_review.py --show <id>` printed the stored JSON scores as a raw
string (`Scores: {"current": {"accuracy": 2, ...}}`). It now renders one readable
line via `_format_scores` ("current: accuracy 2, coverage 3; proposed: accuracy 5"),
falling back to the raw string when it is not valid JSON. The stored format stays
unchanged; only display changed. No tests asserted the old output.
**Action:** Remaining open ideas: raw-value formatting in other CLI output
(find_locked_files.py prints only counts, looks fine; check extract_and_cleanup_*
summaries), or Streamlit destructive-button confirmations. The dashboard pages are
already well polished.

## 2026-12-31 - --clean now says what it destroys
**Learning:** `scanner.py --clean` drops every table (SQLModel.metadata.drop_all) but only printed
"Cleaning database...", so a user could lose months of LLM analysis without understanding it. It now
warns "All documents and analysis results will be deleted." at run time, and `--help` says
"Delete all documents and analysis results from the database before scanning." No test asserted the old strings.
Note: plain `uv run ruff check src/scanner.py` reports 32 pre-existing style findings on main
(no [tool.ruff] config in the repo); use `pre-commit run --files ...` to judge a change, which passes.
**Action:** No confirmation prompt was added to --clean because scripts and cron call the scanner
non-interactively; keep it warning-only. Remaining open ideas: raw-value formatting in CLI output,
or Streamlit destructive confirmations (the dashboard currently has no destructive buttons).
