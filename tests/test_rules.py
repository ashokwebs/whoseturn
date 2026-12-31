"""Tests for whoseturn.rules against real fixtures and synthetic edge cases."""

from __future__ import annotations

import json
from pathlib import Path
import re
import unittest

from whoseturn.rules import (
    Finding,
    analyze_issue,
    analyze_pull_request,
    compare_job_errors,
    dedupe_workflow_runs,
    is_vercel_authorize_url,
    select_comparison_runs,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _load_fixture(name: str) -> dict:
    d = FIXTURES / name
    return {
        "pull": json.loads((d / "pull.json").read_text()),
        "files": json.loads((d / "files.json").read_text()),
        "reviews": json.loads((d / "reviews.json").read_text()),
        "comments": json.loads((d / "comments.json").read_text()),
        "runs": json.loads((d / "runs.json").read_text())["workflow_runs"],
        "check_runs": json.loads((d / "check-runs.json").read_text())["check_runs"],
        "status": json.loads((d / "status.json").read_text()),
        "base_check_runs": json.loads((d / "base-check-runs.json").read_text())["check_runs"],
    }


def _simple_pwntools_errors(log_path: Path) -> list[tuple[str, str]]:
    """Minimal step-scoped extractor used before logs.py is implemented."""
    lines = log_path.read_text(errors="replace").splitlines()
    step: list[str] = []
    for line in lines:
        clean = re.sub(r"^\d{4}-\d{2}-\d{2}T\S+Z\s?", "", line)
        clean = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", clean)
        if clean.startswith("##[group]Run"):
            step = []
        elif clean.startswith("##[error]Process completed with exit code"):
            break
        else:
            step.append(clean)
    out: list[tuple[str, str]] = []
    for ln in step:
        if re.match(r"^[^:\s]+:\d+(?::\d+)?:\s*error:", ln):
            norm = re.sub(r":\d+(?::\d+)?(?=:)", "", ln)
            norm = re.sub(r"\s+", " ", norm).strip()
            out.append((ln, norm))
    return out


class FixtureRulesTests(unittest.TestCase):
    def test_non_pwntools_fixtures_match_expected(self) -> None:
        expected = json.loads((FIXTURES / "expected.json").read_text())
        for name, exp in expected.items():
            if name == "Gallopsled_pwntools_2848":
                continue
            with self.subTest(fixture=name):
                fx = _load_fixture(name)
                result = analyze_pull_request(
                    pull=fx["pull"],
                    files=fx["files"],
                    reviews=fx["reviews"],
                    comments=fx["comments"],
                    runs=fx["runs"],
                    check_runs=fx["check_runs"],
                    status=fx["status"],
                )
                self.assertEqual(result.verdict, exp["verdict"])
                self.assertEqual(result.reasons, exp["reasons"])

    def test_pwntools_fixture_matches_expected(self) -> None:
        expected = json.loads((FIXTURES / "expected.json").read_text())[
            "Gallopsled_pwntools_2848"
        ]
        fx = _load_fixture("Gallopsled_pwntools_2848")
        d = FIXTURES / "Gallopsled_pwntools_2848"
        history = json.loads((d / "workflow-history.json").read_text())["workflow_runs"]
        changed = {f["filename"] for f in fx["files"]}

        def resolve_job(check_run: dict, parent_run: dict | None) -> Finding:
            self.assertIsNotNone(parent_run)
            assert parent_run is not None
            base_runs, other_runs = select_comparison_runs(
                history,
                parent_run,
                base_ref=fx["pull"]["base"]["ref"],
                pr_author=fx["pull"]["user"]["login"],
                pr_head_branch=fx["pull"]["head"]["ref"],
            )
            self.assertEqual(base_runs, [])
            log_by_run = {
                52425804336: d / "other-run-52425804336-job-162172865263.log",
                51785721591: d / "other-run-51785721591-job-160095266604.log",
            }
            other_errors = []
            for r in other_runs:
                if r["id"] in log_by_run:
                    errs = {norm for _, norm in _simple_pwntools_errors(log_by_run[r["id"]])}
                    other_errors.append(
                        {
                            "actor": r["actor"]["login"],
                            "head_branch": r["head_branch"],
                            "url": f"https://github.com/Gallopsled/pwntools/actions/runs/{r['id']}",
                            "errors": errs,
                        }
                    )
            this_errs = _simple_pwntools_errors(d / f"job-{check_run['id']}.log")
            return compare_job_errors(
                check_name=check_run["name"],
                job_url=check_run["details_url"],
                this_errors=this_errs,
                base_runs_errors=[],
                other_runs_errors=other_errors,
                changed_files=changed,
            )

        result = analyze_pull_request(
            pull=fx["pull"],
            files=fx["files"],
            reviews=fx["reviews"],
            comments=fx["comments"],
            runs=fx["runs"],
            check_runs=fx["check_runs"],
            status=fx["status"],
            analyze_failed_job=resolve_job,
        )
        self.assertEqual(result.verdict, expected["verdict"])
        self.assertEqual(result.reasons, expected["reasons"])
        self.assertEqual(len(result.findings[0].errors), 3)
        self.assertEqual(len(result.findings[0].proof), 2)


class SyntheticRulesTests(unittest.TestCase):
    """Made-up test cases required by SPEC.md section 7."""

    @staticmethod
    def _base_pull(**overrides) -> dict:
        pull = {
            "number": 42,
            "title": "Test PR",
            "html_url": "https://github.com/acme/widget/pull/42",
            "draft": False,
            "mergeable": True,
            "base": {"ref": "main", "sha": "base000"},
            "head": {"ref": "feat", "sha": "head111"},
            "user": {"login": "alice"},
        }
        pull.update(overrides)
        return pull

    def test_made_up_merge_conflict(self) -> None:
        # Made-up case: mergeable is false
        res = analyze_pull_request(
            pull=self._base_pull(mergeable=False),
            files=[],
            reviews=[],
            comments=[],
            runs=[],
            check_runs=[],
            status={"statuses": []},
        )
        self.assertEqual(res.verdict, "your_turn")
        self.assertEqual(res.reasons, ["merge_conflict"])

    def test_made_up_mergeable_null_unknown_note(self) -> None:
        # Made-up case: mergeable still null after retry
        res = analyze_pull_request(
            pull=self._base_pull(mergeable=None),
            files=[],
            reviews=[],
            comments=[],
            runs=[],
            check_runs=[],
            status={"statuses": []},
        )
        self.assertEqual(res.verdict, "green")
        self.assertIn("merge status unknown", res.notes)

    def test_made_up_changes_requested_without_newer_commits(self) -> None:
        # Made-up case: CHANGES_REQUESTED on current head, later COMMENTED does not cancel it
        reviews = [
            {
                "user": {"login": "bob", "type": "User"},
                "state": "CHANGES_REQUESTED",
                "commit_id": "head111",
                "submitted_at": "2026-12-30T10:00:00Z",
            },
            {
                "user": {"login": "bob", "type": "User"},
                "state": "COMMENTED",
                "commit_id": "head111",
                "submitted_at": "2026-12-30T11:00:00Z",
            },
        ]
        res = analyze_pull_request(
            pull=self._base_pull(),
            files=[],
            reviews=reviews,
            comments=[],
            runs=[],
            check_runs=[],
            status={"statuses": []},
        )
        self.assertEqual(res.verdict, "your_turn")
        self.assertEqual(res.reasons, ["changes_requested"])

    def test_made_up_changes_requested_with_newer_commits(self) -> None:
        # Made-up case: CHANGES_REQUESTED on old commit, newer commits pushed
        reviews = [
            {
                "user": {"login": "bob", "type": "User"},
                "state": "CHANGES_REQUESTED",
                "commit_id": "old000",
                "submitted_at": "2026-12-30T10:00:00Z",
            }
        ]
        res = analyze_pull_request(
            pull=self._base_pull(),
            files=[],
            reviews=reviews,
            comments=[],
            runs=[],
            check_runs=[],
            status={"statuses": []},
        )
        self.assertEqual(res.verdict, "waiting")
        self.assertEqual(res.reasons, ["waiting_for_new_review"])

    def test_made_up_changes_requested_dismissed_or_approved(self) -> None:
        # Made-up case: APPROVED/DISMISSED cancels CHANGES_REQUESTED, bots ignored
        reviews = [
            {
                "user": {"login": "bot[bot]", "type": "Bot"},
                "state": "CHANGES_REQUESTED",
                "commit_id": "head111",
                "submitted_at": "2026-12-30T09:00:00Z",
            },
            {
                "user": {"login": "bob", "type": "User"},
                "state": "CHANGES_REQUESTED",
                "commit_id": "head111",
                "submitted_at": "2026-12-30T10:00:00Z",
            },
            {
                "user": {"login": "bob", "type": "User"},
                "state": "APPROVED",
                "commit_id": "head111",
                "submitted_at": "2026-12-30T12:00:00Z",
            },
        ]
        res = analyze_pull_request(
            pull=self._base_pull(),
            files=[],
            reviews=reviews,
            comments=[],
            runs=[],
            check_runs=[],
            status={"statuses": []},
        )
        self.assertEqual(res.verdict, "green")
        self.assertEqual(res.reasons, ["approved_waiting_for_merge"])

    def test_made_up_error_in_changed_file(self) -> None:
        # Made-up case: unique error in a file changed by this PR
        finding = compare_job_errors(
            check_name="lint",
            job_url="https://github.com/acme/widget/actions/runs/1/job/2",
            this_errors=[("src/app.py:12: error: bad call", "src/app.py: error: bad call")],
            base_runs_errors=[],
            other_runs_errors=[],
            changed_files={"src/app.py"},
        )
        self.assertEqual(finding.verdict, "probably_yours")
        self.assertEqual(finding.reason, "error_in_changed_file")

    def test_made_up_error_in_unchanged_file(self) -> None:
        # Made-up case: unique error in a file NOT changed by this PR -> cant_tell
        finding = compare_job_errors(
            check_name="test",
            job_url="https://github.com/acme/widget/actions/runs/1/job/2",
            this_errors=[("src/other.py:12: error: bad call", "src/other.py: error: bad call")],
            base_runs_errors=[],
            other_runs_errors=[],
            changed_files={"src/app.py"},
        )
        self.assertEqual(finding.verdict, "cant_tell")
        self.assertEqual(finding.reason, "error_in_unchanged_file")

    def test_made_up_shared_plus_new_error_not_yours_forbidden(self) -> None:
        # Made-up case: shared errors plus one new error MUST NOT be not_yours, new shown first
        finding = compare_job_errors(
            check_name="lint",
            job_url="https://github.com/acme/widget/actions/runs/1/job/2",
            this_errors=[
                ("shared.py:10: error: old", "shared.py: error: old"),
                ("mine.py:20: error: new", "mine.py: error: new"),
            ],
            base_runs_errors=[],
            other_runs_errors=[
                {"actor": "bob", "head_branch": "b1", "url": "https://run/1", "errors": {"shared.py: error: old"}},
                {"actor": "carol", "head_branch": "c1", "url": "https://run/2", "errors": {"shared.py: error: old"}},
            ],
            changed_files={"mine.py"},
        )
        self.assertNotEqual(finding.verdict, "not_yours")
        self.assertEqual(finding.verdict, "probably_yours")
        self.assertEqual(finding.reason, "new_errors")
        self.assertEqual(finding.errors[0], "mine.py:20: error: new")

    def test_made_up_same_error_on_only_one_other_pr(self) -> None:
        # Made-up case: same error on only 1 other PR MUST NOT be not_yours
        finding = compare_job_errors(
            check_name="lint",
            job_url="https://github.com/acme/widget/actions/runs/1/job/2",
            this_errors=[("a.py:1: error: boom", "a.py: error: boom")],
            base_runs_errors=[],
            other_runs_errors=[
                {"actor": "bob", "head_branch": "b1", "url": "https://run/1", "errors": {"a.py: error: boom"}},
            ],
            changed_files={"x.py"},
        )
        self.assertNotEqual(finding.verdict, "not_yours")
        self.assertEqual(finding.verdict, "cant_tell")
        self.assertEqual(finding.reason, "same_error_on_one_pr")
        self.assertIn("https://run/1", finding.proof)

    def test_made_up_same_error_on_two_prs_by_same_person(self) -> None:
        # Made-up case: two PRs by the SAME person MUST NOT be not_yours
        finding = compare_job_errors(
            check_name="lint",
            job_url="https://github.com/acme/widget/actions/runs/1/job/2",
            this_errors=[("a.py:1: error: boom", "a.py: error: boom")],
            base_runs_errors=[],
            other_runs_errors=[
                {"actor": "bob", "head_branch": "branch-1", "url": "https://run/1", "errors": {"a.py: error: boom"}},
                {"actor": "bob", "head_branch": "branch-2", "url": "https://run/2", "errors": {"a.py: error: boom"}},
            ],
            changed_files={"x.py"},
        )
        self.assertNotEqual(finding.verdict, "not_yours")
        self.assertEqual(finding.verdict, "cant_tell")
        self.assertEqual(finding.reason, "same_error_on_one_pr")

    def test_made_up_same_error_on_base_branch(self) -> None:
        # Made-up case: all errors also appear on base branch
        finding = compare_job_errors(
            check_name="test",
            job_url="https://github.com/acme/widget/actions/runs/1/job/2",
            this_errors=[("a.py:1: error: boom", "a.py: error: boom")],
            base_runs_errors=[("https://run/base", {"a.py: error: boom"})],
            other_runs_errors=[],
            changed_files={"a.py"},
        )
        self.assertEqual(finding.verdict, "not_yours")
        self.assertEqual(finding.reason, "same_error_on_base")
        self.assertEqual(finding.proof, ["https://run/base"])

    def test_made_up_no_recognisable_error_in_log(self) -> None:
        # Made-up case: failed job whose log has no recognisable error
        finding = compare_job_errors(
            check_name="test",
            job_url="https://github.com/acme/widget/actions/runs/1/job/2",
            this_errors=[],
            base_runs_errors=[],
            other_runs_errors=[],
            changed_files={"a.py"},
            has_temporary_hint=False,
            had_fail_marker=True,
        )
        self.assertEqual(finding.verdict, "cant_tell")
        self.assertEqual(finding.reason, "no_error_in_log")

    def test_made_up_temporary_failure_in_log(self) -> None:
        # Made-up case: network/disk/timeout with no other error
        finding = compare_job_errors(
            check_name="test",
            job_url="https://github.com/acme/widget/actions/runs/1/job/2",
            this_errors=[],
            base_runs_errors=[],
            other_runs_errors=[],
            changed_files={"a.py"},
            has_temporary_hint=True,
            had_fail_marker=True,
        )
        self.assertEqual(finding.verdict, "cant_tell")
        self.assertEqual(finding.reason, "maybe_temporary")

    def test_made_up_startup_failure_when_workflow_file_changed(self) -> None:
        # Made-up case: startup_failure where PR changes that workflow file
        res = analyze_pull_request(
            pull=self._base_pull(),
            files=[{"filename": ".github/workflows/ci.yml", "status": "modified"}],
            reviews=[],
            comments=[],
            runs=[
                {
                    "id": 99,
                    "name": "CI",
                    "path": ".github/workflows/ci.yml",
                    "event": "pull_request",
                    "status": "completed",
                    "conclusion": "startup_failure",
                    "created_at": "2026-12-30T10:00:00Z",
                    "html_url": "https://github.com/acme/widget/actions/runs/99",
                }
            ],
            check_runs=[],
            status={"statuses": []},
        )
        self.assertEqual(res.verdict, "probably_yours")
        self.assertEqual(res.reasons, ["workflow_file_changed"])

    def test_made_up_vercel_lookalike_url(self) -> None:
        # Made-up case: URL that only looks like Vercel's
        self.assertFalse(is_vercel_authorize_url("https://vercel.com.example.org/git/authorize?x=1"))
        self.assertFalse(is_vercel_authorize_url("https://evilvercel.com/git/authorize"))
        self.assertFalse(is_vercel_authorize_url("https://vercel.com/other/git/authorize"))
        self.assertTrue(is_vercel_authorize_url("https://vercel.com/git/authorize?team=x"))

        res = analyze_pull_request(
            pull=self._base_pull(),
            files=[],
            reviews=[],
            comments=[],
            runs=[],
            check_runs=[],
            status={
                "statuses": [
                    {
                        "context": "Vercel",
                        "state": "failure",
                        "description": "Fake preview failure",
                        "target_url": "https://vercel.com.example.org/git/authorize?team=x",
                    }
                ]
            },
        )
        self.assertEqual(res.verdict, "cant_tell")
        self.assertEqual(res.reasons, ["unknown_failure"])

    def test_made_up_comment_and_draft_notes_and_cancelled_and_running(self) -> None:
        # Made-up case: notes do not change verdict; cancelled and running precedences
        res = analyze_pull_request(
            pull=self._base_pull(draft=True),
            files=[],
            reviews=[],
            comments=[
                {"created_at": "2026-12-30T10:00:00Z", "user": {"login": "alice", "type": "User"}},
                {"created_at": "2026-12-30T11:00:00Z", "user": {"login": "carol", "type": "User"}},
                {"created_at": "2026-12-30T12:00:00Z", "user": {"login": "bot[bot]", "type": "Bot"}},
            ],
            runs=[],
            check_runs=[
                {
                    "id": 1,
                    "name": "build",
                    "status": "in_progress",
                    "conclusion": None,
                    "details_url": "https://github.com/acme/widget/actions/runs/10/job/1",
                },
                {
                    "id": 2,
                    "name": "lint",
                    "status": "completed",
                    "conclusion": "cancelled",
                    "details_url": "https://github.com/acme/widget/actions/runs/11/job/2",
                },
            ],
            status={"statuses": []},
        )
        self.assertEqual(res.verdict, "cant_tell")
        self.assertEqual(res.reasons, ["cancelled", "still_running"])
        self.assertEqual(res.notes, ["draft", "carol commented after you"])

    def test_dedupe_workflow_runs_keeps_newest_per_path_and_event(self) -> None:
        runs = [
            {"id": 1, "path": ".github/workflows/lint.yml", "event": "pull_request", "created_at": "2026-12-28T01:00:00Z"},
            {"id": 2, "path": ".github/workflows/lint.yml", "event": "pull_request", "created_at": "2026-12-29T01:00:00Z"},
            {"id": 3, "path": ".github/workflows/lint.yml", "event": "push", "created_at": "2026-12-27T01:00:00Z"},
        ]
        deduped = dedupe_workflow_runs(runs)
        self.assertEqual([r["id"] for r in deduped], [2, 3])

        # Older startup_failure superseded by newer success -> green (must not blame older run)
        res = analyze_pull_request(
            pull=self._base_pull(),
            files=[],
            reviews=[],
            comments=[],
            runs=[
                {
                    "id": 10,
                    "name": "Lint",
                    "path": ".github/workflows/lint.yml",
                    "event": "pull_request",
                    "status": "completed",
                    "conclusion": "startup_failure",
                    "created_at": "2026-12-28T01:00:00Z",
                },
                {
                    "id": 11,
                    "name": "Lint",
                    "path": ".github/workflows/lint.yml",
                    "event": "pull_request",
                    "status": "completed",
                    "conclusion": "success",
                    "created_at": "2026-12-29T01:00:00Z",
                },
            ],
            check_runs=[],
            status={"statuses": []},
        )
        self.assertEqual(res.verdict, "green")

    def test_cancelled_workflow_run_without_check_runs(self) -> None:
        res = analyze_pull_request(
            pull=self._base_pull(),
            files=[],
            reviews=[],
            comments=[],
            runs=[
                {
                    "id": 20,
                    "name": "Deploy",
                    "path": ".github/workflows/deploy.yml",
                    "event": "pull_request",
                    "status": "completed",
                    "conclusion": "cancelled",
                    "created_at": "2026-12-29T01:00:00Z",
                    "html_url": "https://github.com/acme/widget/actions/runs/20",
                }
            ],
            check_runs=[],
            status={"statuses": []},
        )
        self.assertEqual(res.verdict, "cant_tell")
        self.assertEqual(res.reasons, ["cancelled"])

    def test_select_comparison_runs_filters_window_author_branch_and_caps_at_5(self) -> None:
        current = {"id": 100, "created_at": "2026-12-29T10:00:00Z"}
        history = [
            # Future run: must be excluded
            {"id": 101, "conclusion": "failure", "created_at": "2026-12-30T10:00:00Z", "event": "pull_request", "head_branch": "other", "actor": {"login": "bob"}},
            # Same branch: must be excluded
            {"id": 102, "conclusion": "failure", "created_at": "2026-12-29T09:00:00Z", "event": "pull_request", "head_branch": "feat", "actor": {"login": "bob"}},
            # Same actor: must be excluded
            {"id": 103, "conclusion": "failure", "created_at": "2026-12-29T08:00:00Z", "event": "pull_request", "head_branch": "other2", "actor": {"login": "alice"}},
            # Too old (>14 days): must be excluded
            {"id": 104, "conclusion": "failure", "created_at": "2026-12-10T10:00:00Z", "event": "pull_request", "head_branch": "old", "actor": {"login": "bob"}},
            # Base branch push run: included in base_runs
            {"id": 105, "conclusion": "failure", "created_at": "2026-12-28T10:00:00Z", "event": "push", "head_branch": "main", "actor": {"login": "maintainer"}},
        ] + [
            {"id": 200 + i, "conclusion": "failure", "created_at": f"2026-12-2{i}T10:00:00Z", "event": "pull_request", "head_branch": f"b{i}", "actor": {"login": f"u{i}"}}
            for i in range(1, 8)
        ]
        base_runs, other_runs = select_comparison_runs(
            history, current, base_ref="main", pr_author="alice", pr_head_branch="feat"
        )
        self.assertEqual([r["id"] for r in base_runs], [105])
        self.assertEqual(len(other_runs), 5)
        self.assertEqual([r["id"] for r in other_runs], [207, 206, 205, 204, 203])

    def test_made_up_dismissed_review_and_third_party_check_failure(self) -> None:
        # DISMISSED cancels CHANGES_REQUESTED; non-Actions check failure yields cant_tell
        res = analyze_pull_request(
            pull=self._base_pull(),
            files=[],
            reviews=[
                {"user": {"login": "bob", "type": "User"}, "state": "CHANGES_REQUESTED", "commit_id": "head111", "submitted_at": "2026-12-30T10:00:00Z"},
                {"user": {"login": "bob", "type": "User"}, "state": "DISMISSED", "commit_id": "head111", "submitted_at": "2026-12-30T11:00:00Z"},
            ],
            comments=[],
            runs=[],
            check_runs=[
                {
                    "id": 55,
                    "name": "codecov/patch",
                    "app": {"slug": "codecov"},
                    "status": "completed",
                    "conclusion": "failure",
                    "details_url": "https://app.codecov.io/gh/acme/widget/pull/42",
                    "output": {"title": "Coverage dropped by 2%"},
                }
            ],
            status={"statuses": []},
        )
        self.assertEqual(res.verdict, "cant_tell")
        self.assertEqual(res.reasons, ["unknown_failure"])
        self.assertIn("Coverage dropped by 2%", res.findings[0].message)


class IssueRulesTests(unittest.TestCase):
    @staticmethod
    def _issue(**overrides) -> dict:
        item = {
            "number": 10,
            "title": "Fix widget crash",
            "html_url": "https://github.com/acme/widget/issues/10",
            "repository_url": "https://api.github.com/repos/acme/widget",
            "user": {"login": "maintainer"},
            "assignees": [],
        }
        item.update(overrides)
        return item

    def test_assigned_to_you_with_and_without_open_pr(self) -> None:
        res1 = analyze_issue(self._issue(assignees=[{"login": "alice"}]), [], "alice")
        self.assertEqual(res1.verdict, "assigned_to_you")
        self.assertIn("open a pull request", res1.next_hint)

        res2 = analyze_issue(
            self._issue(assignees=[{"login": "alice"}]),
            [],
            "alice",
            open_pr_repos={"acme/widget"},
        )
        self.assertEqual(res2.verdict, "assigned_to_you")
        self.assertIn("you have an open PR in this repo", res2.notes)

    def test_assigned_to_someone_else(self) -> None:
        res = analyze_issue(self._issue(assignees=[{"login": "bob"}]), [], "alice")
        self.assertEqual(res.verdict, "assigned_to_other")
        self.assertIn("bob", res.message)

    def test_authored_issue_triage_and_maintainer_reply(self) -> None:
        res_wait = analyze_issue(self._issue(user={"login": "alice"}), [], "alice")
        self.assertEqual(res_wait.verdict, "waiting")
        self.assertEqual(res_wait.reason, "waiting_for_issue_triage")

        res_reply = analyze_issue(
            self._issue(user={"login": "alice"}),
            [
                {"created_at": "2026-12-30T10:00:00Z", "user": {"login": "maintainer", "type": "User"}},
                {"created_at": "2026-12-30T11:00:00Z", "user": {"login": "helper[bot]", "type": "Bot"}},
            ],
            "alice",
        )
        self.assertEqual(res_reply.verdict, "your_turn")
        self.assertEqual(res_reply.reason, "maintainer_replied_on_your_issue")

    def test_unassigned_commented_waiting_for_assignment(self) -> None:
        res = analyze_issue(
            self._issue(),
            [{"created_at": "2026-12-30T10:00:00Z", "user": {"login": "alice", "type": "User"}}],
            "alice",
        )
        self.assertEqual(res.verdict, "waiting")
        self.assertEqual(res.reason, "waiting_for_assignment")


if __name__ == "__main__":
    unittest.main()
