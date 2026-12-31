# whoseturn: build spec

"Is this red X my fault?" A command-line tool that looks at your open pull requests and says, for each one, whether the failing checks are yours to fix.

`whoseturn` is a working name. It was free on PyPI on 31 Dec 2026. A few small GitHub repos already use it.

## 1. Why

GitHub says "All checks have failed" even when the contributor did nothing wrong. First-time contributors then panic, push random changes, or give up. Often the real reason is one of these:

- a maintainer has to press a button before the checks can run
- a preview service such as Vercel needs the project team's approval
- the check is broken for everybody

**For:** people who contribute to other people's projects, above all beginners in open source programs.

**Similar tools** (a short search on 31 Dec 2026, not a complete one):

| Tool | What it does | What is missing |
|---|---|---|
| [gh-own](https://github.com/snrsw/gh-own) | Lists your PRs across projects, with check status | Its README does not mention why a check failed or whose fault it is |
| [frontdesk](https://github.com/senthalan/frontdesk) | Shows whose turn each PR is, for one project's maintainers | Made for maintainers, and set up per project |
| BrowserStack Test Companion | Compares a failed run with earlier ones | Commercial |

So **the reason for a failure, with proof**, is the product. The list of PRs is only how it is shown.

## 2. What the user sees

```
$ whoseturn                      # all your open PRs
$ whoseturn someone              # another user's open PRs
$ whoseturn https://github.com/Gallopsled/pwntools/pull/2848
$ whoseturn owner/repo#123
```

```
YOUR TURN (1)
  some/repo #12          You have a merge conflict.
                         Next: update your branch from main and fix the conflict.

NOT YOUR FAULT (2)
  AnjaniBeesu/VISOR #78  Vercel: the project's team must approve the preview.
  Gallopsled/pwntools #2848
                         lint: the same 3 errors appear on 2 PRs by other people.
                         Error: pwnlib/util/packing.py:1188 Too many arguments for "read"
                         Proof: <link to other run 1>, <link to other run 2>

WAITING FOR A MAINTAINER (1)
  nabla-c0d3/sslyze #768 A maintainer must start 2 checks.
```

Options: `--json` (the same facts for scripts) and `--no-color`. Turn colour off by itself when the output is not a terminal, or when `NO_COLOR` is set. Never use colour as the only signal: the words must be enough.

Exit code: 0 when it ran, 1 for an error, 2 for wrong arguments. A failing PR is not an error.

## 3. Verdicts

| Code | Shown as | Meaning |
|---|---|---|
| `your_turn` | YOUR TURN | Certain. Conflict, or changes requested |
| `probably_yours` | PROBABLY YOURS | Evidence points to this PR |
| `cant_tell` | CAN'T TELL | Not enough evidence. Always link the log |
| `not_yours` | NOT YOUR FAULT | There is proof, and it is shown |
| `waiting` | WAITING FOR A MAINTAINER | Nothing failed. Someone else must act |
| `running` | STILL RUNNING | Checks have not finished |
| `green` | ALL GOOD | Checks passed. Waiting for a review or a merge |

One PR can have several findings. The heading is the first match in the table's order from top to bottom, and **every** finding is listed under it.

**The most important rule: never say NOT YOUR FAULT without proof.** Telling someone to ignore a bug they caused is the worst mistake this tool can make. When in doubt, say CAN'T TELL.

## 4. Rules

### The PR itself

| Fact | Finding |
|---|---|
| `mergeable` is `false` | `your_turn`: merge conflict |
| `mergeable` is `null` | GitHub is still working it out. Ask again once after 2 seconds, then say it is unknown |
| A reviewer's latest decision is `CHANGES_REQUESTED` and no commit was pushed after it | `your_turn`: changes requested |
| Same, but there are newer commits | `waiting`: for a new review |
| The last comment is from a person who is not the author | Add the note "X commented after you". Do not change the verdict |
| Draft | Add the note "draft" |

A reviewer's later `COMMENTED` review does not cancel their `CHANGES_REQUESTED`. `APPROVED` and `DISMISSED` do. Ignore accounts whose type is `Bot`.

### The checks

Three different API answers have to be put together. Using only one of them misses cases:

| Source | Holds |
|---|---|
| `commits/{sha}/check-runs` | GitHub Actions jobs and apps |
| `commits/{sha}/status` | Older style statuses. **Vercel, Read the Docs and Coveralls are here** |
| `actions/runs?head_sha={sha}` | Runs that never started. **These are missing from the other two** |

When a workflow has several runs for the same commit, use only the newest one for each workflow `path` and `event`. (django CMS #9057 has six runs of "Lint PR".)

| Fact | Finding | Reason code |
|---|---|---|
| Run conclusion `action_required` | `waiting` | `maintainer_must_start_checks` |
| Check or run status `waiting` | `waiting` | `waiting_for_environment_approval` |
| Failed status whose `target_url` is on `vercel.com` with a path that starts with `/git/authorize` | `not_yours` | `preview_needs_team_approval` |
| Run conclusion `startup_failure`, and the PR does not change that workflow file | `not_yours` | `workflow_could_not_start` |
| Run conclusion `startup_failure`, and the PR changes that workflow file | `probably_yours` | `workflow_file_changed` |
| `queued` or `in_progress` | `running` | `still_running` |
| `cancelled` | `cant_tell` | `cancelled` |
| `success`, `neutral`, `skipped` | no finding | |
| `failure` or `timed_out` in a GitHub Actions job | go to section 5 | |
| Any other failure | `cant_tell`, with its description and link | `unknown_failure` |

Check the web address by parsing it and comparing the host exactly. Do not search for text inside it: `vercel.com.example.org` is not Vercel.

## 5. Whose fault is a failed job?

This is the heart of the tool. Work it out in this order.

**Step 1. Get the errors from the log** (`actions/jobs/{job_id}/logs`). The job ID is the check run's `id`.

- Look only at **the step that failed**. Find the first `##[error]Process completed with exit code` line, then go back to the nearest `##[group]Run` line before it. Do not simply take the last step in the log: cleanup and upload steps can run after the failure. If there is no such line, the result is `cant_tell`.
  In the real pwntools log, an earlier step prints about 40,000 harmless style warnings. A search for "error" in the whole file blames the wrong thing.
- Remove the timestamp at the start of each line, and the colour codes.
- Keep lines that look like errors: `path:line: error: ...`, `FAILED path::test`, `E   SomeError: ...`, `error[E0308]: ...`, `path(12,5): error TS2345: ...`, `--- FAIL: TestName`.
- No match? Then there is no evidence from the log. The result can only be `cant_tell`. "Process completed with exit code 1" is not evidence.
- Logs can be over 4 MB. Read them once, line by line.

**Step 2. Make the errors comparable.** Remove line and column numbers, durations, hex addresses, temporary folders and the runner's home folder. Keep file names, test names and messages.

**Step 3. Find the same job elsewhere.** List recent completed runs of the same workflow file (`actions/workflows/{file}/runs`). Use:

- runs on the base branch, and
- runs for PRs **by other people**: a different `actor` *and* a different `head_branch`.

Take failed runs from the last 14 days before this run, newest first, 5 at most. Find the job with exactly the same name, and get its errors in the same way.

**Step 4. Decide.**

| Evidence | Verdict | Reason code |
|---|---|---|
| **All** of this PR's errors also appear on the base branch | `not_yours` | `same_error_on_base` |
| **All** of them also appear on PRs by at least 2 other people | `not_yours` | `same_error_on_other_prs` |
| All of them appear on only 1 other person's PR | `cant_tell`, and say so with the link | `same_error_on_one_pr` |
| Some are shared and some are new | `probably_yours`. **Show the new ones first** | `new_errors` |
| None are shared, and an error is in a file this PR changes | `probably_yours` | `error_in_changed_file` |
| None are shared, and no error is in a changed file | `cant_tell` | `error_in_unchanged_file` |
| The log mentions a network failure, a timeout or a full disk, and there is no other error | `cant_tell`, suggest running it again | `maybe_temporary` |

Two mistakes to avoid:

- **"The error is in a file I did not touch" is not proof.** Changing a function in one file can break another file.
- **"The base branch is green" is not proof either.** pwntools' lint job runs only on PRs, so its base branch shows no failure although the job is broken for many people.

## 6. How to build it

- Python 3.10 or newer, standard library only.
- Get data by running `gh api`, so there is no token to handle. Pass arguments as a list and never use `shell=True`.
- Say clearly what to do when `gh` is missing or not signed in.
- **Read only.** Send only GET requests. The tool must not be able to comment, push, re-run or change anything.
- At most 6 requests at the same time. Aim for under 60 seconds for 30 PRs. Fetch logs only for jobs that failed.
- Follow pages (100 per page), so large projects are not cut off without a word.
- One PR that cannot be read must not stop the others. Show it under "Could not check" with the reason.
- If GitHub's limit is reached, say when it resets. Never show a half-finished result as if it were complete.
- Log text, PR titles and branch names come from strangers. Remove control characters before printing them, and never run or open anything they contain.

```
whoseturn/
  whoseturn/
    __main__.py     arguments and exit codes
    github.py       the only file that calls gh
    logs.py         section 5, steps 1 and 2
    rules.py        sections 3, 4 and 5 step 4: plain data in, findings out, no network
    show.py         text and JSON output
  tests/
    fixtures/       real GitHub answers, already here
  pyproject.toml    command name: whoseturn
  README.md
  LICENSE           MIT
```

Keep `rules.py` free of network calls. That is what makes it easy to test.

## 7. Test data

`tests/fixtures/` has real answers for 8 PRs, saved on 31 Dec 2026. **Test against these files, not against live GitHub:** the live PRs will change. `expected.json` has the right verdict and reasons for each one.

| Fixture | Verdict | Why |
|---|---|---|
| `AnjaniBeesu_VISOR_78` | not yours | Vercel needs the team's approval |
| `Gallopsled_pwntools_2848` | not yours | Same 3 errors on PRs by 2 other people |
| `django-cms_django-cms_9057` | not yours | 2 workflows cannot start, everything else passed |
| `fortra_impacket_2436` | not yours | 1 cannot start, 1 needs a maintainer |
| `nabla-c0d3_sslyze_768` | waiting | A maintainer must start 2 checks |
| `strands-agents_shell_507` | waiting | A maintainer must start checks, and one waits for approval |
| `mitmproxy_mitmproxy_8775` | green | Waiting for a review |
| `erocarrera_pefile_771` | green | Approved, waiting for a merge |

The JSON files hold only the fields that are needed. The three pwntools logs are shortened: they keep 150 lines of the harmless warnings and the whole ending. `workflow-history.json` lists that project's recent lint runs. The number after `other-run-` in a log's name is the run ID in that list.

There are no real examples yet for the verdicts below, so write small made-up ones and say in the test that they are made up:

- merge conflict
- changes requested, with and without newer commits
- an error in a changed file
- shared errors plus one new error (**must not** be `not_yours`)
- the same error on only one other PR (**must not** be `not_yours`)
- the same error on two PRs by the same person (**must not** be `not_yours`)
- a failed job whose log has no recognisable error
- `startup_failure` where the PR changes that workflow file
- a web address that only looks like Vercel's
- colour codes and control characters in a PR title

## 8. Done when

- [ ] All 8 fixtures give the verdict and reasons in `expected.json`
- [ ] Every made-up case in section 7 has a test
- [ ] Each rule has a test that fails when the rule is removed. Try it, and list what was tried
- [ ] Tests run with no network
- [ ] `whoseturn` runs on real open PRs, and every NOT YOUR FAULT was checked by hand against its links
- [ ] Every NOT YOUR FAULT in the output shows its proof
- [ ] The README has: what it does, install, one real example, its limits, and that it only reads

Report real results only. If something was not run or does not work, say so.

## 9. Not in version 1

A web page, notifications, a browser extension, private projects, GitLab, automatic fixes, AI-written explanations, and any kind of tracking. The web page comes next, once the verdicts are right on real PRs.

## 10. Rules for the builder

- Work only inside `~/open/whoseturn`. Do not change other folders in `~/open`.
- Do not publish: no GitHub repo, push, PyPI upload, comment or message. Ashok decides that after trying it.
- Local commits are fine, only as `Ashok <225555565+ashokwebs@users.noreply.github.com>`. No co-author lines, and no names of AI tools in commits, code or the README.
- Do not edit `tests/fixtures/` to make a test pass. If an expected answer looks wrong, explain why and ask.
- Build in this order: `rules.py` with the fixtures, `logs.py`, `github.py`, `show.py`, README. Run the tests after each one.
