"""Offline tests for whoseturn.github using mocked `gh api` runners."""

from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import threading
import time
import unittest

from whoseturn.github import (
    GhAuthError,
    GhNotFoundError,
    GitHubClient,
    IssueTarget,
    PrTarget,
    RateLimitError,
    parse_repo_filter,
    parse_target,
)

FIXTURES = Path(__file__).parent / "fixtures"


class _FakePopen:
    def __init__(self, text: str, rc: int = 0, stderr: str = "") -> None:
        self.stdout = io.StringIO(text)
        self.stderr = io.StringIO(stderr)
        self._rc = rc

    def wait(self) -> int:
        return self._rc


def _http_ok(payload: object, headers: dict[str, str] | None = None) -> str:
    hdrs = {"X-RateLimit-Remaining": "4999"}
    if headers:
        hdrs.update(headers)
    header_lines = "\r\n".join(f"{k}: {v}" for k, v in hdrs.items())
    return f"HTTP/2.0 200 OK\r\n{header_lines}\r\n\r\n{json.dumps(payload)}"


class GitHubClientTests(unittest.TestCase):
    def test_parse_target(self) -> None:
        t1 = parse_target("https://github.com/Gallopsled/pwntools/pull/2848")
        self.assertEqual(t1, PrTarget("Gallopsled", "pwntools", 2848))

        t1_sub = parse_target("https://github.com/Gallopsled/pwntools/pull/2848/checks")
        self.assertEqual(t1_sub, PrTarget("Gallopsled", "pwntools", 2848))

        t_issue = parse_target("https://github.com/AnjaniBeesu/VISOR/issues/37")
        self.assertEqual(t_issue, IssueTarget("AnjaniBeesu", "VISOR", 37))

        t2 = parse_target("owner/repo#123")
        self.assertEqual(t2, PrTarget("owner", "repo", 123))

        t3 = parse_target("ashokwebs")
        self.assertEqual(t3, "ashokwebs")

        for bad in ("", "owner/repo", "https://gitlab.com/a/b/pull/1", "-baduser", "a/b#abc"):
            with self.assertRaises(ValueError):
                parse_target(bad)

        self.assertEqual(parse_repo_filter("Gallopsled/pwntools"), "Gallopsled/pwntools")
        for bad_repo in ("", "onlyowner", "a/b/c", "a/b#1"):
            with self.assertRaises(ValueError):
                parse_repo_filter(bad_repo)

    def test_http_token_fallback_and_auth_detection(self) -> None:
        # Older gh without `gh auth token` falls back to `gh api --method GET`.
        seen_cmds: list[list[str]] = []

        def fallback_runner(cmd, **kwargs):
            seen_cmds.append(cmd)
            if cmd == ["gh", "auth", "token"]:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr='unknown command "token" for "gh auth"')
            return subprocess.CompletedProcess(cmd, 0, stdout=_http_ok({"login": "alice"}), stderr="")

        client = GitHubClient(runner=fallback_runner, use_http_pool=True)
        self.assertEqual(client.get_current_user_login(), "alice")
        self.assertEqual(seen_cmds[0], ["gh", "auth", "token"])
        self.assertEqual(seen_cmds[1][:4], ["gh", "api", "--method", "GET"])

        # Missing login in `gh auth token` raises GhAuthError immediately.
        def unauth_token_runner(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="no oauth token found for github.com")

        client2 = GitHubClient(runner=unauth_token_runner, use_http_pool=True)
        with self.assertRaises(GhAuthError):
            client2.get_current_user_login()

    def test_search_and_analyze_issues_uses_last_comment_page(self) -> None:
        seen_eps: list[str] = []

        def runner(cmd, **kwargs):
            ep = cmd[-1]
            seen_eps.append(ep)
            if ep == "user":
                return subprocess.CompletedProcess(cmd, 0, stdout=_http_ok({"login": "alice"}), stderr="")
            if ep.startswith("search/issues?q=is%3Apr"):
                return subprocess.CompletedProcess(cmd, 0, stdout=_http_ok({"items": []}), stderr="")
            if ep.startswith("search/issues?q=is%3Aissue"):
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=_http_ok(
                        {
                            "items": [
                                {
                                    "number": 5,
                                    "title": "Long thread",
                                    "html_url": "https://github.com/acme/app/issues/5",
                                    "repository_url": "https://api.github.com/repos/acme/app",
                                    "user": {"login": "bob"},
                                    "assignees": [{"login": "alice"}],
                                    "comments": 250,
                                },
                                {
                                    "number": 6,
                                    "title": "Taken",
                                    "html_url": "https://github.com/acme/app/issues/6",
                                    "repository_url": "https://api.github.com/repos/acme/app",
                                    "user": {"login": "bob"},
                                    "assignees": [{"login": "carol"}],
                                    "comments": 10,
                                },
                            ]
                        }
                    ),
                    stderr="",
                )
            if ep == "repos/acme/app/issues/5/comments?per_page=100&page=3":
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=_http_ok([{"created_at": "2026-12-30T10:00:00Z", "user": {"login": "bob", "type": "User"}}]),
                    stderr="",
                )
            raise AssertionError(f"Unexpected endpoint: {ep}")

        client = GitHubClient(runner=runner)
        res = client.check_targets([])
        self.assertEqual(len(res.issues), 2)
        self.assertEqual(res.issues[0].verdict, "assigned_to_you")
        self.assertEqual(res.issues[1].verdict, "assigned_to_other")
        # Issue #6 (assigned to someone else) should not fetch comments at all; #5 fetches page 3 only.
        self.assertIn("repos/acme/app/issues/5/comments?per_page=100&page=3", seen_eps)
        self.assertFalse(any("issues/6/comments" in ep for ep in seen_eps))

    def test_gh_missing_raises_clear_error(self) -> None:
        def missing_runner(cmd, **kwargs):
            raise FileNotFoundError("gh")

        client = GitHubClient(runner=missing_runner)
        with self.assertRaises(GhNotFoundError) as ctx:
            client.get_current_user_login()
        self.assertIn("gh auth login", str(ctx.exception))

    def test_gh_not_signed_in_raises_clear_error(self) -> None:
        def unauth_runner(cmd, **kwargs):
            return subprocess.CompletedProcess(
                cmd,
                1,
                stdout="HTTP/2.0 401 Unauthorized\r\n\r\n{\"message\": \"Bad credentials\"}",
                stderr="To get started with GitHub CLI, please run:  gh auth login",
            )

        client = GitHubClient(runner=unauth_runner)
        with self.assertRaises(GhAuthError) as ctx:
            client.get_current_user_login()
        self.assertIn("gh auth login", str(ctx.exception))

    def test_rate_limit_reports_reset_time_and_aborts(self) -> None:
        reset_ts = 1798710000

        def limit_runner(cmd, **kwargs):
            ep = cmd[-1]
            if ep == "repos/a/b/pulls/1":
                return subprocess.CompletedProcess(
                    cmd,
                    1,
                    stdout=(
                        "HTTP/2.0 403 Forbidden\r\n"
                        "X-RateLimit-Remaining: 0\r\n"
                        f"X-RateLimit-Reset: {reset_ts}\r\n\r\n"
                        '{"message": "API rate limit exceeded"}'
                    ),
                    stderr="",
                )
            return subprocess.CompletedProcess(cmd, 0, stdout=_http_ok({"number": 2}), stderr="")

        client = GitHubClient(runner=limit_runner)
        with self.assertRaises(RateLimitError) as ctx:
            client.check_targets(["a/b#1", "a/b#2"])
        self.assertEqual(ctx.exception.reset_at, reset_ts)
        self.assertIn("Resets at", str(ctx.exception))
        self.assertIn("UTC", str(ctx.exception))

    def test_pagination_follows_next_links_and_uses_get_only(self) -> None:
        seen_cmds: list[list[str]] = []

        def paged_runner(cmd, **kwargs):
            seen_cmds.append(cmd)
            ep = cmd[-1]
            if ep == "repos/a/b/pulls/1/files?per_page=100":
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=_http_ok(
                        [{"filename": f"f{i}.py"} for i in range(100)],
                        headers={
                            "Link": '<https://api.github.com/repos/a/b/pulls/1/files?per_page=100&page=2>; rel="next"'
                        },
                    ),
                    stderr="",
                )
            if ep == "repos/a/b/pulls/1/files?per_page=100&page=2":
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=_http_ok([{"filename": "f100.py"}]),
                    stderr="",
                )
            raise AssertionError(f"Unexpected endpoint: {ep}")

        client = GitHubClient(runner=paged_runner)
        files = client.get_paginated("repos/a/b/pulls/1/files")
        self.assertEqual(len(files), 101)
        for cmd in seen_cmds:
            self.assertEqual(cmd[:4], ["gh", "api", "--method", "GET"])

    def test_mergeable_null_retries_once_after_2_seconds(self) -> None:
        calls = 0
        sleeps: list[float] = []

        def runner(cmd, **kwargs):
            nonlocal calls
            ep = cmd[-1]
            if ep == "repos/a/b/pulls/1":
                calls += 1
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=_http_ok(
                        {
                            "number": 1,
                            "title": "Test",
                            "html_url": "https://github.com/a/b/pull/1",
                            "mergeable": None if calls == 1 else False,
                            "base": {"ref": "main", "sha": "b1"},
                            "head": {"ref": "feat", "sha": "h1"},
                            "user": {"login": "alice"},
                        }
                    ),
                    stderr="",
                )
            if "status" in ep:
                return subprocess.CompletedProcess(cmd, 0, stdout=_http_ok({"state": "pending", "statuses": []}), stderr="")
            if "check-runs" in ep:
                return subprocess.CompletedProcess(cmd, 0, stdout=_http_ok({"check_runs": []}), stderr="")
            if "actions/runs" in ep:
                return subprocess.CompletedProcess(cmd, 0, stdout=_http_ok({"workflow_runs": []}), stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout=_http_ok([]), stderr="")

        client = GitHubClient(runner=runner, sleep_fn=sleeps.append)
        res = client.check_targets(["a/b#1"])
        self.assertEqual(sleeps, [2.0])
        self.assertEqual(calls, 2)
        self.assertEqual(res.analyses[0].verdict, "your_turn")
        self.assertEqual(res.analyses[0].reasons, ["merge_conflict"])

    def test_concurrency_capped_at_6_and_partial_pr_error_isolated(self) -> None:
        active = 0
        peak = 0
        lock = threading.Lock()

        def runner(cmd, **kwargs):
            nonlocal active, peak
            with lock:
                active += 1
                if active > peak:
                    peak = active
            try:
                time.sleep(0.01)
                ep = cmd[-1]
                if ep.startswith("repos/a/b/pulls/999"):
                    return subprocess.CompletedProcess(
                        cmd,
                        1,
                        stdout='HTTP/2.0 404 Not Found\r\n\r\n{"message": "Not Found"}',
                        stderr="",
                    )
                if ep.startswith("repos/a/b/pulls/") and ep.count("/") == 4:
                    num = int(ep.split("/")[-1])
                    return subprocess.CompletedProcess(
                        cmd,
                        0,
                        stdout=_http_ok(
                            {
                                "number": num,
                                "title": f"PR {num}",
                                "html_url": f"https://github.com/a/b/pull/{num}",
                                "mergeable": True,
                                "base": {"ref": "main", "sha": "b1"},
                                "head": {"ref": "feat", "sha": f"h{num}"},
                                "user": {"login": "alice"},
                            }
                        ),
                        stderr="",
                    )
                if "status" in ep:
                    return subprocess.CompletedProcess(cmd, 0, stdout=_http_ok({"state": "pending", "statuses": []}), stderr="")
                if "check-runs" in ep:
                    return subprocess.CompletedProcess(cmd, 0, stdout=_http_ok({"check_runs": []}), stderr="")
                if "actions/runs" in ep:
                    return subprocess.CompletedProcess(cmd, 0, stdout=_http_ok({"workflow_runs": []}), stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout=_http_ok([]), stderr="")
            finally:
                with lock:
                    active -= 1

        client = GitHubClient(runner=runner)
        targets = [f"a/b#{i}" for i in range(1, 10)] + ["a/b#999"]
        res = client.check_targets(targets)
        self.assertLessEqual(peak, 6)
        self.assertEqual(len(res.analyses), 9)
        self.assertEqual(len(res.errors), 1)
        self.assertEqual(res.errors[0].target, "a/b#999")
        self.assertIn("Not Found", res.errors[0].reason)

    def test_all_8_fixtures_through_github_client(self) -> None:
        expected = json.loads((FIXTURES / "expected.json").read_text())
        fixture_map: dict[str, Path] = {}
        pr_targets: list[str] = []
        for fx_name in expected:
            d = FIXTURES / fx_name
            pull = json.loads((d / "pull.json").read_text())
            parts = pull["html_url"].split("/")
            owner, repo, num = parts[3], parts[4], parts[6]
            key = f"{owner}/{repo}#{num}"
            fixture_map[key] = d
            pr_targets.append(key)

        pwntools_dir = FIXTURES / "Gallopsled_pwntools_2848"
        pwntools_history = json.loads((pwntools_dir / "workflow-history.json").read_text())

        def runner(cmd, **kwargs):
            ep = cmd[-1]
            # Match repos/{owner}/{repo}/...
            parts = ep.split("?")[0].split("/")
            owner, repo = parts[1], parts[2]
            if parts[3] == "pulls":
                num = parts[4]
                d = fixture_map[f"{owner}/{repo}#{num}"]
                if len(parts) == 5:
                    return subprocess.CompletedProcess(cmd, 0, stdout=_http_ok(json.loads((d / "pull.json").read_text())), stderr="")
                if parts[5] == "files":
                    return subprocess.CompletedProcess(cmd, 0, stdout=_http_ok(json.loads((d / "files.json").read_text())), stderr="")
                if parts[5] == "reviews":
                    return subprocess.CompletedProcess(cmd, 0, stdout=_http_ok(json.loads((d / "reviews.json").read_text())), stderr="")
            if parts[3] == "issues" and parts[5] == "comments":
                num = parts[4]
                d = fixture_map[f"{owner}/{repo}#{num}"]
                return subprocess.CompletedProcess(cmd, 0, stdout=_http_ok(json.loads((d / "comments.json").read_text())), stderr="")
            if parts[3] == "commits":
                sha = parts[4]
                for d in fixture_map.values():
                    pull = json.loads((d / "pull.json").read_text())
                    if pull["head"]["sha"] == sha:
                        fname = "check-runs.json" if parts[5] == "check-runs" else "status.json"
                        return subprocess.CompletedProcess(cmd, 0, stdout=_http_ok(json.loads((d / fname).read_text())), stderr="")
            if parts[3] == "actions" and parts[4] == "runs" and len(parts) == 5:
                head_sha = ep.split("head_sha=")[1].split("&")[0]
                for d in fixture_map.values():
                    pull = json.loads((d / "pull.json").read_text())
                    if pull["head"]["sha"] == head_sha:
                        return subprocess.CompletedProcess(cmd, 0, stdout=_http_ok(json.loads((d / "runs.json").read_text())), stderr="")
            if ep.startswith("repos/Gallopsled/pwntools/actions/workflows/lint.yml/runs"):
                return subprocess.CompletedProcess(cmd, 0, stdout=_http_ok(pwntools_history), stderr="")
            if ep.startswith("repos/Gallopsled/pwntools/actions/runs/52425804336/jobs"):
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=_http_ok({"jobs": [{"id": 162172865263, "name": "lint (3.10, ubuntu-latest)", "conclusion": "failure"}]}),
                    stderr="",
                )
            if ep.startswith("repos/Gallopsled/pwntools/actions/runs/51785721591/jobs"):
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=_http_ok({"jobs": [{"id": 160095266604, "name": "lint (3.10, ubuntu-latest)", "conclusion": "failure"}]}),
                    stderr="",
                )
            raise AssertionError(f"Unhandled mock endpoint: {ep}")

        def popen_factory(cmd, **kwargs):
            ep = cmd[-1]
            log_map = {
                "repos/Gallopsled/pwntools/actions/jobs/162405371110/logs": pwntools_dir / "job-162405371110.log",
                "repos/Gallopsled/pwntools/actions/jobs/162172865263/logs": pwntools_dir / "other-run-52425804336-job-162172865263.log",
                "repos/Gallopsled/pwntools/actions/jobs/160095266604/logs": pwntools_dir / "other-run-51785721591-job-160095266604.log",
            }
            if ep in log_map:
                return _FakePopen(log_map[ep].read_text(encoding="utf-8", errors="replace"))
            return _FakePopen("", rc=1, stderr="Not found")

        client = GitHubClient(runner=runner, popen_factory=popen_factory)
        result = client.check_targets(pr_targets)
        self.assertEqual(result.errors, [])
        by_repo_num = {f"{a.repo}#{a.number}": a for a in result.analyses}
        for fx_name, exp in expected.items():
            d = FIXTURES / fx_name
            pull = json.loads((d / "pull.json").read_text())
            parts = pull["html_url"].split("/")
            key = f"{parts[3]}/{parts[4]}#{parts[6]}"
            with self.subTest(fixture=fx_name):
                self.assertEqual(by_repo_num[key].verdict, exp["verdict"])
                self.assertEqual(by_repo_num[key].reasons, exp["reasons"])


if __name__ == "__main__":
    unittest.main()
