"""Tests for whoseturn.show and whoseturn.__main__ (CLI, colour, sanitization, exit codes)."""

from __future__ import annotations

import io
import json
import unittest

from whoseturn.__main__ import main
from whoseturn.github import CheckResult, GhAuthError, PrError, RateLimitError
from whoseturn.rules import Finding, IssueAnalysis, PullAnalysis
from whoseturn.show import format_json, format_text, should_use_color


class _FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


class _StubClient:
    def __init__(self, result: CheckResult | None = None, exc: Exception | None = None) -> None:
        self._result = result
        self._exc = exc
        self.last_calls: list[tuple[list[str], str | None]] = []

    def check_targets(self, raw_targets, repo_filter=None, on_progress=None, **kwargs):
        self.last_calls.append((list(raw_targets), repo_filter))
        if self._exc is not None:
            raise self._exc
        assert self._result is not None
        if on_progress is not None and self._result.analyses:
            on_progress(1, 1, f"{self._result.analyses[0].repo}#{self._result.analyses[0].number}")
        return self._result


class ShowAndCliTests(unittest.TestCase):
    def test_color_disabled_on_non_tty_no_color_env_and_flag(self) -> None:
        tty = _FakeTTY()
        non_tty = io.StringIO()
        self.assertTrue(should_use_color(no_color_flag=False, stream=tty, environ={}, platform="linux"))
        self.assertFalse(should_use_color(no_color_flag=True, stream=tty, environ={}, platform="linux"))
        self.assertFalse(should_use_color(no_color_flag=False, stream=tty, environ={"NO_COLOR": "1"}, platform="linux"))
        self.assertFalse(should_use_color(no_color_flag=False, stream=tty, environ={"TERM": "dumb"}, platform="linux"))
        self.assertFalse(should_use_color(no_color_flag=False, stream=non_tty, environ={}, platform="linux"))
        self.assertTrue(should_use_color(no_color_flag=False, stream=tty, environ={"WT_SESSION": "1"}, platform="win32"))

    def test_repo_flag_invalid_and_progress_display(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        rc_bad_repo = main(["--repo", "badrepo"], client=_StubClient(), stdout=out, stderr=err)
        self.assertEqual(rc_bad_repo, 2)
        self.assertIn("Invalid repository", err.getvalue())

        stub = _StubClient(
            CheckResult(
                analyses=[
                    PullAnalysis(
                        repo="acme/app",
                        number=3,
                        title="Running",
                        url="https://github.com/acme/app/pull/3",
                        verdict="running",
                        reasons=["still_running"],
                        findings=[
                            Finding(verdict="running", reason="still_running", message="job1: still running.", proof=["https://run/1"]),
                            Finding(verdict="running", reason="still_running", message="job2: still running.", proof=["https://run/2"]),
                        ],
                    )
                ],
                errors=[],
            )
        )
        tty_err = _FakeTTY()
        out2 = io.StringIO()
        rc = main(["--repo", "acme/app"], client=stub, stdout=out2, stderr=tty_err)
        self.assertEqual(rc, 0)
        self.assertEqual(stub.last_calls, [([], "acme/app")])
        self.assertIn("2 checks are still running.", out2.getvalue())
        self.assertIn("Checking (1/1): acme/app#3", tty_err.getvalue())

    def test_issue_formatting_and_json_output(self) -> None:
        iss = IssueAnalysis(
            repo="acme/app",
            number=10,
            title="Fix bug",
            url="https://github.com/acme/app/issues/10",
            verdict="assigned_to_you",
            reason="assigned_to_you",
            message="Assigned to you.",
            next_hint="Next: write your fix.",
            assignees=["alice"],
        )
        res = CheckResult(analyses=[], errors=[], issues=[iss])
        text = format_text(res, use_color=False)
        self.assertIn("ISSUES ASSIGNED TO YOU (1)", text)
        self.assertIn("Assigned to you.", text)
        self.assertIn("Next: write your fix.", text)
        data = json.loads(format_json(res))
        self.assertEqual(data["issues"][0]["verdict"], "assigned_to_you")

    def test_waiting_links_capped_but_not_yours_shows_all_proof(self) -> None:
        waiting_pr = PullAnalysis(
            repo="acme/app",
            number=1,
            title="Matrix",
            url="https://github.com/acme/app/pull/1",
            verdict="waiting",
            reasons=["maintainer_must_start_checks"],
            findings=[
                Finding(
                    verdict="waiting",
                    reason="maintainer_must_start_checks",
                    message="job: maintainer",
                    proof=[f"https://github.com/acme/app/actions/runs/{i}" for i in range(1, 7)],
                )
                for _ in range(2)
            ],
        )
        not_yours_pr = PullAnalysis(
            repo="acme/app",
            number=2,
            title="Broken",
            url="https://github.com/acme/app/pull/2",
            verdict="not_yours",
            reasons=["same_error_on_other_prs"],
            findings=[
                Finding(
                    verdict="not_yours",
                    reason="same_error_on_other_prs",
                    message="lint: failed",
                    proof=[f"https://github.com/acme/app/actions/runs/{i}" for i in range(10, 15)],
                )
            ],
        )
        text = format_text(CheckResult(analyses=[waiting_pr, not_yours_pr], errors=[]), use_color=False)
        self.assertIn("(+3 more)", text)
        for i in range(10, 15):
            self.assertIn(f"https://github.com/acme/app/actions/runs/{i}", text)

    def test_made_up_control_chars_and_ansi_stripped_from_pr_title_and_errors(self) -> None:
        # Made-up case from SPEC.md section 7: colour codes and control chars in PR title
        analysis = PullAnalysis(
            repo="evil/repo",
            number=7,
            title="\x1b[31mFix\x1b[0m \x07bug\x1b]0;pwn\x07\x1b[2J",
            url="https://github.com/evil/repo/pull/7",
            verdict="not_yours",
            reasons=["same_error_on_other_prs"],
            findings=[
                Finding(
                    verdict="not_yours",
                    reason="same_error_on_other_prs",
                    message="lint: the same 1 error appears on 2 PRs by other people.",
                    errors=["\x1b[31ma.py:1: error: bad\x1b[0m\x00"],
                    proof=["https://github.com/evil/repo/actions/runs/1"],
                )
            ],
            notes=["\x1b[33malice\x1b[0m commented after you"],
        )
        res = CheckResult(analyses=[analysis], errors=[PrError("bad/repo#1", "\x1b[31m404\x1b[0m")])
        text = format_text(res, use_color=False)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x07", text)
        self.assertNotIn("\x00", text)
        self.assertIn("NOT YOUR FAULT (1)", text)
        self.assertIn("Next: do not edit unrelated files", text)
        self.assertIn("Proof: https://github.com/evil/repo/actions/runs/1", text)
        self.assertIn("COULD NOT CHECK (1)", text)

        parsed = json.loads(format_json(res))
        self.assertEqual(parsed["prs"][0]["title"], "Fix bug")
        self.assertEqual(parsed["prs"][0]["findings"][0]["errors"], ["a.py:1: error: bad"])
        self.assertEqual(parsed["errors"][0]["reason"], "404")

    def test_cli_exit_codes_and_json_mode(self) -> None:
        analysis = PullAnalysis(
            repo="acme/app",
            number=12,
            title="Fix thing",
            url="https://github.com/acme/app/pull/12",
            verdict="your_turn",
            reasons=["merge_conflict"],
            findings=[
                Finding(
                    verdict="your_turn",
                    reason="merge_conflict",
                    message="You have a merge conflict.",
                    detail="Next: update your branch from main and fix the conflict.",
                )
            ],
        )
        out = io.StringIO()
        err = io.StringIO()
        rc = main(
            ["--json", "acme/app#12"],
            client=_StubClient(CheckResult(analyses=[analysis], errors=[])),
            stdout=out,
            stderr=err,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(err.getvalue(), "")
        data = json.loads(out.getvalue())
        self.assertEqual(data["prs"][0]["verdict"], "your_turn")

        # Invalid arguments -> exit code 2
        out2, err2 = io.StringIO(), io.StringIO()
        rc_bad = main(["not/a/valid/target"], client=_StubClient(), stdout=out2, stderr=err2)
        self.assertEqual(rc_bad, 2)
        self.assertIn("Invalid target", err2.getvalue())

        # Auth error -> exit code 1, nothing on stdout
        out3, err3 = io.StringIO(), io.StringIO()
        rc_auth = main([], client=_StubClient(exc=GhAuthError("run gh auth login")), stdout=out3, stderr=err3)
        self.assertEqual(rc_auth, 1)
        self.assertEqual(out3.getvalue(), "")
        self.assertIn("gh auth login", err3.getvalue())

        # Rate limit -> exit code 1, nothing partial on stdout
        out4, err4 = io.StringIO(), io.StringIO()
        rc_rl = main([], client=_StubClient(exc=RateLimitError(1798710000)), stdout=out4, stderr=err4)
        self.assertEqual(rc_rl, 1)
        self.assertEqual(out4.getvalue(), "")
        self.assertIn("Resets at", err4.getvalue())


if __name__ == "__main__":
    unittest.main()
