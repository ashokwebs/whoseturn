# whoseturn

[![CI](https://github.com/ashokwebs/whoseturn/actions/workflows/ci.yml/badge.svg)](https://github.com/ashokwebs/whoseturn/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Read-only](https://img.shields.io/badge/GitHub%20API-GET%20only-lightgrey.svg)](#read-only-guarantee)

**"Is this red X on my pull request my fault?"**

When you open a pull request on GitHub, seeing **"All checks have failed"** is stressful — especially on your first open-source contribution. Often you did nothing wrong: a maintainer just hasn't clicked "Approve and run", Vercel needs team approval, or the check is already broken for everyone else too.

`whoseturn` checks your open PRs and tells you **in plain English, with proof** whether you actually need to fix anything or just wait.

---

## Quick Start (3 steps)

You only need **Python 3.10+** and the **GitHub CLI (`gh`)**. No API tokens to copy or configure.

1. **Install the GitHub CLI (`gh`)** if you don't have it yet:
   - **Windows:** `winget install GitHub.cli`
   - **macOS:** `brew install gh`
   - **Ubuntu / Debian:** `sudo apt install gh`
   - *(Other systems: [cli.github.com](https://cli.github.com/))*

2. **Sign in once:**
   ```bash
   gh auth login
   ```

3. **Clone & run right away (no `pip install` needed):**
   ```bash
   git clone https://github.com/ashokwebs/whoseturn.git
   cd whoseturn
   ./run          # Linux / macOS (or python3 -m whoseturn)
   whoseturn      # Windows (runs whoseturn.cmd)
   ```

   Or install it globally so `whoseturn` works from any folder:
   ```bash
   pip install git+https://github.com/ashokwebs/whoseturn.git
   whoseturn
   ```
   *(Or with `pipx`: `pipx install git+https://github.com/ashokwebs/whoseturn.git`)*

---

## Common commands

```bash
whoseturn                                                  # Check your open PRs & issues
whoseturn --web                                            # Open the local web dashboard in your browser
whoseturn --prs                                            # Check only your open PRs
whoseturn --issues                                         # Check only your open issues
whoseturn https://github.com/Gallopsled/pwntools/pull/2848 # Check one PR by URL
whoseturn https://github.com/AnjaniBeesu/VISOR/issues/37   # Check one issue by URL
whoseturn owner/repo#123                                   # Check one PR by shorthand
whoseturn --repo owner/repo                                # Filter to one repo
whoseturn someone                                          # Check someone else's PRs & issues
whoseturn --json                                           # JSON output for scripts
whoseturn --no-color                                       # Plain text without colours
whoseturn --quiet                                          # Hide progress line while loading
```

### Local Web Dashboard (`whoseturn --web`)

Prefer a visual UI? Run `whoseturn --web` (or `./run --web`) to launch a local, read-only dashboard at `http://127.0.0.1:<port>/`:

- **Summary cards & instant filters** (`Action Needed`, `Not Your Fault`, `Waiting`, `All Good`, `Pull Requests`, `Issues`, search & repo dropdown)
- **Clickable proof & log links** plus a **Copy polite update** button for `NOT YOUR FAULT` / `WAITING` PRs (never posts automatically)
- **Light & dark theme**, zero JavaScript build step, and bound strictly to `127.0.0.1`

---

## What each answer means

### Pull Requests

| Answer | What it means | What to do |
|---|---|---|
| **YOUR TURN** | Merge conflict or a reviewer asked for changes | Fix the conflict or update your PR and push |
| **PROBABLY YOURS** | The error is in a file you changed (or is new in your PR) | Check the shown error and fix it |
| **CAN'T TELL** | Not enough proof to blame or clear your PR | Open the linked log before changing code |
| **NOT YOUR FAULT** | Proven broken elsewhere (base branch, ≥2 other PRs, or Vercel/workflow setup) | Do nothing — don't push random changes |
| **WAITING FOR A MAINTAINER** | Checks are waiting for a maintainer to approve/start them | Wait for a project maintainer |
| **STILL RUNNING** | Checks haven't finished yet | Check back in a few minutes |
| **ALL GOOD** | All checks passed | Wait for a review or merge |

### Issues

| Answer | What it means | What to do |
|---|---|---|
| **ISSUES ASSIGNED TO YOU** | You were assigned to this issue | Write the fix and open a PR (or finish your open PR in that repo) |
| **ISSUES — YOUR TURN** | Someone replied on an issue you opened | Read their reply and respond |
| **ISSUES WAITING FOR A MAINTAINER** | Issue you opened or commented on is still unassigned / unaccepted | Wait for a maintainer to triage or assign it to you |
| **ISSUES ASSIGNED TO OTHERS** | Another contributor is already assigned | Check before doing any work |

---

## Real example

```text
NOT YOUR FAULT (4)
  AnjaniBeesu/VISOR #78  Vercel: the project's team must approve the preview.
                         Next: no action needed — wait for a project maintainer to approve the Vercel preview.
                         Proof: https://vercel.com/git/authorize?...
  Gallopsled/pwntools #2848
                         lint (3.10, ubuntu-latest): the same 3 errors appear on 2 PRs by other people.
                         PR: Accept bytes in urlencode
                         Next: do not edit unrelated files — this same failure happens on other people's PRs too.
                         Error: pwnlib/util/packing.py:1188: error: Too many arguments for "read" of "_IOBase"  [call-arg]
                         Error: pwnlib/util/packing.py:1195: error: Too many arguments for "read" of "_IOBase"  [call-arg]
                         Error: pwnlib/util/packing.py:1223: error: Too many arguments for "read" of "_IOBase"  [call-arg]
                         Proof: https://github.com/Gallopsled/pwntools/actions/runs/52425804336, https://github.com/Gallopsled/pwntools/actions/runs/51785721591
  fortra/impacket #2436  Label PRs: workflow could not start.
                         Next: nothing to fix in your PR — this workflow failed before your code ran.
                         Proof: https://github.com/fortra/impacket/actions/runs/52472851966
                         Build and test Impacket: a maintainer must start this workflow.
                         Next: wait for a maintainer to approve running checks (normal for first-time contributors).
                         Link: https://github.com/fortra/impacket/actions/runs/52472850534

WAITING FOR A MAINTAINER (1)
  nabla-c0d3/sslyze #768 A maintainer must start 2 checks.
                         Next: wait for a maintainer to approve running checks (normal for first-time contributors).
                         Link: https://github.com/nabla-c0d3/sslyze/actions/runs/52488861309, https://github.com/nabla-c0d3/sslyze/actions/runs/52488859277

ALL GOOD (2)
  mitmproxy/mitmproxy #8775
                         Checks passed, waiting for a review.
  erocarrera/pefile #771 Approved, waiting for a merge.
```

---

## Read-only guarantee

`whoseturn` **only reads** from GitHub. Every request uses `GET` only (`gh` authentication + keep-alive HTTPS `GET`, or `gh api --method GET` fallback). It **cannot** comment, push, re-run checks, approve, or change anything on your account or pull requests.

## Works everywhere

- **Operating systems:** Linux, macOS, Windows (`cmd.exe`, PowerShell, Windows Terminal), Termux
- **Python versions:** 3.10, 3.11, 3.12, 3.13+ (standard library only — zero third-party packages required)
- Colours turn off automatically when piped, when `NO_COLOR` is set, or when `TERM=dumb`. Exit codes: `0` when it ran (a failing PR is not an error), `1` on a fatal error (missing/logged-out `gh` or rate limit), `2` for invalid arguments.

---

<details>
<summary>How it works under the hood &amp; limits</summary>

1. **Combines all three GitHub check sources** for each PR's head commit:
   - `commits/{sha}/check-runs` (GitHub Actions jobs &amp; GitHub Apps)
   - `commits/{sha}/status` (commit statuses like Vercel, Read the Docs, Coveralls)
   - `actions/runs?head_sha={sha}` (workflows that never started jobs, deduplicated to the newest run per workflow path &amp; event)
2. **Checks PR state &amp; reviews:** merge conflicts (`mergeable`), `CHANGES_REQUESTED` reviews (ignoring bot accounts, checking whether newer commits were pushed), draft status, and non-bot follow-up comments.
3. **Compares failed GitHub Actions logs:**
   - Streams each failed job log once line-by-line, reading only the failing step between `##[group]Run` and `##[error]Process completed with exit code`.
   - Strips timestamps, ANSI codes, line/column numbers, hex addresses, durations, and Linux/macOS/Windows runner/temp paths.
   - Compares normalized errors against up to 5 recent failed runs (within 14 days) on the base branch and on PRs by other authors (`actor` and `head_branch` both different).

**Limits:**
- Only public/accessible GitHub repositories via `gh` (no GitLab, Bitbucket, or web UI).
- Log comparison only inspects GitHub Actions job logs; third-party CI logs are reported as `CAN'T TELL` with their link.
- Unrecognised log formats, expired logs, or errors seen on only 1 other person's PR stay `CAN'T TELL` — `whoseturn` never guesses `NOT YOUR FAULT` without proof.

</details>

## Contributing & License

See [CONTRIBUTING.md](CONTRIBUTING.md). Licensed under the [MIT License](LICENSE).
