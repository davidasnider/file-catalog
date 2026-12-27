# CI Baseline

Measured on 2026-12-23, before any workflow change, so later CI changes have something to be compared with.
It covers every workflow run from 2026-11-25 to 2026-12-23 and the last 20 merged pull requests (#298 to #317).

## Summary

- **CI feedback on a pull request takes 3m46s at the median and 4m59s at p90.** Tests are about 30 seconds of that.
- **Installing dependencies is 75% of CI job time** (277 of 368 job-minutes). Most of it is compiling
  `llama-cpp-python` from source, which both CI jobs do separately.
- **CI and review are 1.3% of open-to-merge time.** Faster CI shortens feedback, but it can't noticeably shorten the
  time to merge.
- **No status check is required on `main`,** and most merges to `main` get no CI run afterwards.

## Workflow runs

Wall clock is run creation to last update. Job time adds up the time jobs spent on a runner.

| Workflow | Trigger | Runs | Wall p50 | Wall p90 | Job time |
| --- | --- | ---: | ---: | ---: | ---: |
| CI | pull request | 60 | 226s | 299s | 368 min, with the row below |
| CI | push to `main` | 7 | 277s | 310s | included above |
| PR Gatekeeper, label missing | pull request | 101 | 8s | 13s | 12 min, with the row below |
| PR Gatekeeper, label present | pull request | 31 | 21s | 40s | included above |
| Claude Code Review, cancelled | comment | 42 | 41s | 50s | 28 min, with the row below |
| Claude Code Review, successful | comment | 4 | 52s | 54s | included above |
| Claude Code Review, skipped | comment | 55 | 4s | 10s | none |
| Dependabot and dependency graph | GitHub | 10 | 49s | 50s | 7 min |

- All 67 CI runs passed.
- Queue time is negligible: CI jobs wait 3s at the median and about 7s at p90 for a runner.
- A failed Gatekeeper run means the `ready-to-merge` label is missing. It isn't a defect.

## Where CI time goes

| Step | `pre-commit` job p50 | `test` job p50 |
| --- | ---: | ---: |
| Install dependencies (`uv sync --all-extras --dev`) | 168s | 166s |
| The check itself | 8s | 31s |
| Install `antiword` | not used | 8s |
| Whole job | 189s | 222s |

Runs fall into two groups, depending on whether the uv cache was found:

| Runs | Count | Wall p50 | Wall p90 |
| --- | ---: | ---: | ---: |
| Cold (install over 100s) | 36 | 277s | 312s |
| Warm, before 2026-12-20 | 26 | 80s | 89s |
| Warm, from 2026-12-20 | 5 | 144s | 163s |

### Why most pull requests start cold

30 of 38 pull requests had a cold first run. The six cold runs whose logs were read all show the same thing: no cache
found, then a 3 to 4 minute `llama-cpp-python` build in each job.

1. The uv cache key changes whenever `uv.lock` changes, which was every 4 to 5 days in December.
2. A cache saved by a pull request can only be reused by that pull request. Only a cache saved on `main` is shared.
3. `main` saves a cache only when CI runs on a push. Merges made by the `automerge` job use `GITHUB_TOKEN`, and GitHub
   doesn't start workflows for those pushes.
4. Of 38 merges, 31 were made by `automerge` and got no CI run on `main`. The other 7 match the 7 push runs.

All 8 pull requests that started warm came after a push run on `main` and before the next `uv.lock` change.

### Why warm runs got slower

From 2026-12-20 the uv cache is 3.1 GB, up from 18 MB, and restoring it often takes 45 to 65 seconds. Large wheels such
as `torch` are still downloaded. The change coincides with uv 0.14.0 and the dependency upgrade in #310; the cause isn't
established. The repository's caches total 13 GB, above GitHub's default 10 GB limit, so older ones may be evicted.

## Agent cycle time

Open to merge for the last 20 merged pull requests: **4.4h at the median, 15.6h at p90**, 123.6h in total.

| Part of the cycle | Hours | Share |
| --- | ---: | ---: |
| CI or Claude review running | 1.7 | 1.3% |
| Idle before the last CI or review result | 38.1 | 30.8% |
| After the last result, until merge | 83.9 | 67.9% |

- Machine time per pull request is 4.8 min at the median and 7.3 min at p90.
- Four pull requests (#298, #307, #310 and #317) account for nearly all of the idle time before the last result. Each
  sat for hours, then was force-pushed and tested again. Three of those followed within 6 minutes of another merge,
  which suggests they were waiting for a rebase.
- The time after the last result is spent waiting for approval, and includes nights. Once the `ready-to-merge` label is
  added, the merge takes about 30 seconds.
- A Claude review takes 37s from request to verdict at the median, and 46s at p90.

## Checks required on `main`

**None.** Neither branch protection nor the repository ruleset lists a status check.

- Branch protection requires a pull request (with no approvals), resolved conversations and linear history. It also
  applies to admins.
- The `automerge` job depends only on the label check, so a labelled pull request can merge while CI is running or after
  it fails. That didn't happen in this period: every CI run passed.

## Cancelled reviews are not lost reviews

42 of the 46 reviews that ran are marked cancelled. Claude's own verdict comment triggers the workflow again, and the
new run cancels the one that is just finishing. All 22 reviews requested on the last 20 pull requests
still got a verdict. Any other comment made during a review would cancel it too, possibly before the verdict.

## Acceptance numbers

Agreed on 2026-12-23, before any workflow change.

| Measure | Today | Target |
| --- | ---: | ---: |
| CI feedback p90, ordinary pull requests (52 runs) | 297s | 120s or less |
| CI feedback p90, dependency upgrades (8 runs) | 308s | no worse |
| Open-to-merge time, median and p90 | 4.4h, 15.6h | report only |

Dependency upgrades are separate because they change `uv.lock` and so usually start cold. Cycle time has no target
because CI is too small a part of it.

The 120s target needs two fixes: fewer cold starts, and undoing the warm-run slowdown since 2026-12-20. Warm runs now
have a p90 of 163s, so fixing cold starts alone would miss it.

## Results

Measured on 2026-12-24, over the 19 successful pull request runs created after #321 merged. **Both targets are met.**

| Measure | Baseline | Target | Result |
| --- | ---: | ---: | ---: |
| CI feedback p90, ordinary pull requests (16 runs) | 297s | 120s or less | 89s |
| CI feedback p90, dependency changes (3 runs) | 308s | no worse | 75s |

The slowest run took 92s. This is about one day of runs, and they are not the same commits as the baseline.
Open-to-merge time was not measured again.

What changed:

- #320 removed `llama-cpp-python`, and #321 turned off the uv cache, which took longer to restore than installing.
- #319 moved full validation of `main` to a daily run.
- #323 cancels outdated pull request runs.
- #325 limits test growth. #329 and #330 fixed weak tests, removed duplicates and cut a 14-second wait.

Selecting tests by diff, splitting them across runners and predicting failures were skipped. The full test step takes
about 17 seconds, so they would save little and could miss failures.

Not proven yet: the issue that a failed daily run should open. No daily run has failed so far.

## Measuring again

- Run lists and timings come from the GitHub API: `/actions/runs`, `/actions/runs/{id}/jobs` and
  `/issues/{number}/timeline`. Percentiles are linearly interpolated.
- Compare the same commit before and after a change, and compare cold runs with cold and warm with warm.
- Reference runs, both for #317: cold `51293346386` (261s) and warm `51353038091` (170s).
