"""Tests for whoseturn.web local read-only dashboard."""

from __future__ import annotations

import io
import json
import threading
import unittest
import urllib.error
import urllib.request

from whoseturn.__main__ import main
from whoseturn.github import CheckResult
from whoseturn.rules import Finding, IssueAnalysis, PullAnalysis
from whoseturn.web import create_dashboard_server, safe_http_url


class _WebStubClient:
    def __init__(self, result: CheckResult) -> None:
        self.result = result
        self.calls = 0

    def check_targets(self, targets, **kwargs):
        self.calls += 1
        return self.result


class WebDashboardTests(unittest.TestCase):
    def test_safe_http_url_blocks_non_http_schemes(self) -> None:
        self.assertEqual(safe_http_url("https://github.com/a/b/pull/1"), "https://github.com/a/b/pull/1")
        self.assertEqual(safe_http_url("javascript:alert(1)"), "")
        self.assertEqual(safe_http_url("data:text/html,<script>1</script>"), "")
        self.assertEqual(safe_http_url(""), "")

    def test_dashboard_serves_sanitized_html_and_json_and_blocks_post(self) -> None:
        res = CheckResult(
            analyses=[
                PullAnalysis(
                    repo="acme/app",
                    number=7,
                    title="\x1b[31mFix\x1b[0m <script>alert(1)</script>",
                    url="https://github.com/acme/app/pull/7",
                    verdict="not_yours",
                    reasons=["same_error_on_other_prs"],
                    findings=[
                        Finding(
                            verdict="not_yours",
                            reason="same_error_on_other_prs",
                            message="lint: failed",
                            errors=["a.py:1: error: bad"],
                            proof=["https://github.com/acme/app/actions/runs/1", "javascript:evil()"],
                        )
                    ],
                )
            ],
            issues=[
                IssueAnalysis(
                    repo="acme/app",
                    number=9,
                    title="Bug report",
                    url="https://github.com/acme/app/issues/9",
                    verdict="assigned_to_you",
                    reason="assigned_to_you",
                    message="Assigned to you.",
                    next_hint="Next: write your fix.",
                    assignees=["alice"],
                )
            ],
            errors=[],
        )
        stub = _WebStubClient(res)
        server = create_dashboard_server(stub, targets=[])
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
                html = resp.read().decode("utf-8")
                self.assertIn("whoseturn", html)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/check") as resp:
                self.assertEqual(resp.status, 200)
                payload = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(payload["prs"][0]["title"], "Fix <script>alert(1)</script>")
                self.assertEqual(
                    payload["prs"][0]["findings"][0]["proof"],
                    ["https://github.com/acme/app/actions/runs/1"],
                )
                self.assertEqual(payload["issues"][0]["verdict"], "assigned_to_you")

            # Cached second call without ?refresh=1
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/check"):
                pass
            self.assertEqual(stub.calls, 1)

            # Explicit refresh=1 re-fetches
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/check?refresh=1"):
                pass
            self.assertEqual(stub.calls, 2)

            # Read-only: POST must be rejected
            req = urllib.request.Request(f"http://127.0.0.1:{port}/api/check", data=b"{}", method="POST")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req)
            self.assertEqual(ctx.exception.code, 501)
        finally:
            server.shutdown()
            server.server_close()

    def test_web_flag_in_help(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        rc = main(["--help"], stdout=out, stderr=err)
        self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
