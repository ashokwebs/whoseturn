# whoseturn

[![CI](https://github.com/ashokwebs/whoseturn/actions/workflows/ci.yml/badge.svg)](https://github.com/ashokwebs/whoseturn/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Read-only](https://img.shields.io/badge/GitHub%20API-GET%20only-lightgrey.svg)](#read-only-guarantee)

**"Is this red X my fault?"**

`whoseturn` inspects your open GitHub pull requests and tells you, **with proof**, whether failing checks are yours to fix, waiting on a maintainer or preview approval, or broken on the base branch and other contributors' PRs too.

## Why

GitHub marks a PR with **"All checks have failed"** even when you did nothing wrong — for example when:

- a maintainer has to approve running workflows on a first-time contribution (`action_required`)
- a workflow file on the base branch failed to start (`startup_failure`)
- Vercel needs the project team's preview approval (`/git/authorize`)
- an unrelated lint or CI check is failing identically across other people's PRs

`whoseturn` separates real failures caused by your PR from noise, and **never says `NOT YOUR FAULT` without linking proof**.

## How it works

1. **Combines all three GitHub check sources** for each PR's head commit:
   - `commits/{sha}/check-runs` (GitHub Actions jobs & GitHub Apps)
   - `commits/{sha}/status` (commit statuses like Vercel, Read the Docs, Coveralls)
   - `actions/runs?head_sha={sha}` (workflows that never started jobs, deduplicated to the newest run per workflow path & event)
2. **Checks PR state & reviews:** merge conflicts (`mergeable`), `CHANGES_REQUESTED` reviews (ignoring bot accounts, checking whether newer commits were pushed), draft status, and non-bot follow-up comments.
3. **Pins blame on failed GitHub Actions jobs:**
   - Streams the job log once line-by-line, scoping strictly to the step between `##[group]Run` and the first `##[error]Process completed with exit code` (so earlier harmless warnings are ignored).
   - Strips timestamps, ANSI colour codes, line/column numbers, hex addresses, durations, and runner/temp paths.
   - Compares the normalized errors against recent failed runs (within 14 days, up to 5 runs) on the base branch and on PRs by **other** people (`actor` and `head_branch` both different).

| Verdict | Meaning |
|---|---|
| `YOUR TURN` | Merge conflict or unresolved `CHANGES_REQUESTED` review |
| `PROBABLY YOURS` | Error in a file you changed, new errors alongside shared ones, or `startup_failure` on a workflow file you edited |
| `CAN'T TELL` | Not enough evidence (e.g. only 1 other person's PR has the error, unchanged file, cancelled, or unrecognised log) — links the check/log |
| `NOT YOUR FAULT` | Backed by proof: same errors on base branch, same errors on ≥2 other people's PRs, Vercel team approval needed, or untouched workflow `startup_failure` |
| `WAITING FOR A MAINTAINER` | `action_required`, environment `waiting` approval, or waiting for re-review after new commits |
| `STILL RUNNING` | Checks queued, in progress, or pending |
| `ALL GOOD` | Checks passed, waiting for review or merge |

## Read-only guarantee

`whoseturn` **only reads** from GitHub. Every request uses `GET` only (`gh` auth + persistent keep-alive `HTTPSConnection` to `api.github.com`, or `gh api --method GET` fallback). It never comments, pushes, re-runs workflows, approves, or modifies anything, and it stores no tokens of its own.

## Requirements

- **Python:** 3.10, 3.11, 3.12, 3.13+ (standard library only, zero third-party runtime dependencies)
- **OS:** Linux, macOS, Windows (including `cmd.exe` / PowerShell / Windows Terminal), Termux
- **GitHub CLI:** [`gh`](https://cli.github.com/) installed and signed in (`gh auth login`)

## Install

Using `pipx` (recommended so the CLI stays isolated):

```bash
pipx install git+https://github.com/ashokwebs/whoseturn.git
```

Or with `pip` from a local clone:

```bash
git clone https://github.com/ashokwebs/whoseturn.git
cd whoseturn
pip install .
```

Or run directly from source without installing:

```bash
python -m whoseturn      # Windows
python3 -m whoseturn     # Linux / macOS
```

## Usage

```bash
whoseturn                                                  # all your open PRs
whoseturn someone                                          # another user's open PRs
whoseturn --repo owner/repo                                # filter open PRs to one repo
whoseturn https://github.com/Gallopsled/pwntools/pull/2848 # one PR by URL
whoseturn owner/repo#123                                   # one PR by shorthand
whoseturn --json                                           # machine-readable JSON output
whoseturn --no-color                                       # disable ANSI colours
whoseturn --quiet                                          # hide progress updates on stderr
```

Colours are disabled automatically when stdout is not a terminal, when `NO_COLOR` is set, or when `TERM=dumb`. Exit codes: `0` when it ran (failing PRs are not errors), `1` on a fatal error (missing/unauthenticated `gh` or API rate limit), `2` for invalid arguments.

## Real example

Running `whoseturn --no-color` on open PRs:

```text
NOT YOUR FAULT (4)
  AnjaniBeesu/VISOR #78  Vercel: the project's team must approve the preview.
                         Proof: https://vercel.com/git/authorize?...
  Gallopsled/pwntools #2848
                         lint (3.10, ubuntu-latest): the same 3 errors appear on 2 PRs by other people.
                         PR: Accept bytes in urlencode
                         Error: pwnlib/util/packing.py:1188: error: Too many arguments for "read" of "_IOBase"  [call-arg]
                         Error: pwnlib/util/packing.py:1195: error: Too many arguments for "read" of "_IOBase"  [call-arg]
                         Error: pwnlib/util/packing.py:1223: error: Too many arguments for "read" of "_IOBase"  [call-arg]
                         Proof: https://github.com/Gallopsled/pwntools/actions/runs/52425804336, https://github.com/Gallopsled/pwntools/actions/runs/51785721591
  fortra/impacket #2436  Label PRs: workflow could not start.
                         Proof: https://github.com/fortra/impacket/actions/runs/52472851966
                         Build and test Impacket: a maintainer must start this workflow.
                         Link: https://github.com/fortra/impacket/actions/runs/52472850534
  django-cms/django-cms #9057
                         Lint PR: workflow could not start.
                         PR: fix: Bundled jQuery violated a Content-Security-Policy when it loaded
                         Proof: https://github.com/django-cms/django-cms/actions/runs/52310921146
                         New contributor message: workflow could not start.
                         Proof: https://github.com/django-cms/django-cms/actions/runs/51286912530

WAITING FOR A MAINTAINER (1)
  nabla-c0d3/sslyze #768 A maintainer must start 2 checks.
                         Link: https://github.com/nabla-c0d3/sslyze/actions/runs/52488861309, https://github.com/nabla-c0d3/sslyze/actions/runs/52488859277

ALL GOOD (2)
  mitmproxy/mitmproxy #8775
                         Checks passed, waiting for a review.
  erocarrera/pefile #771 Approved, waiting for a merge.
```

## Limits

- Only public/accessible GitHub repositories via `gh` (no GitLab, Bitbucket, or web UI).
- Log comparison only inspects GitHub Actions job logs (`actions/jobs/{id}/logs`); third-party CI logs are reported as `CAN'T TELL` with their link.
- Only failed steps marked with `##[group]Run` and `##[error]Process completed with exit code` matching known error formats (compiler, linter, pytest, unittest, cargo test, TypeScript/MSBuild, Jest/Vitest, Go test, `[FAIL]`/`FAILED:`) are extracted; unrecognised log output becomes `CAN'T TELL`.
- Compares against at most 5 recent failed runs on the base branch and 5 on other people's PRs within the 14 days before the run.
- Expired job logs or per-PR API errors fall back to `CAN'T TELL` or `COULD NOT CHECK` so other PRs still complete.

## Contributing & License

See [CONTRIBUTING.md](CONTRIBUTING.md). Licensed under the [MIT License](LICENSE).
