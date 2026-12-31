"""Tests for whoseturn.logs and end-to-end pwntools log comparison."""

from __future__ import annotations

import json
from pathlib import Path
import unittest

from whoseturn.logs import (
    is_error_line,
    normalize_error,
    parse_job_log,
    parse_job_log_text,
    sanitize_text,
)
from whoseturn.rules import analyze_pull_request, compare_job_errors, select_comparison_runs

FIXTURES = Path(__file__).parent / "fixtures"


class LogParsingTests(unittest.TestCase):
    def test_pwntools_logs_extract_3_errors_and_ignore_earlier_flake8_warnings(self) -> None:
        d = FIXTURES / "Gallopsled_pwntools_2848"
        with (d / "job-162405371110.log").open(encoding="utf-8", errors="replace") as fh:
            res = parse_job_log(fh)
        self.assertTrue(res.had_fail_marker)
        self.assertEqual(len(res.errors), 3)
        self.assertTrue(all("pwnlib/util/packing.py" in raw for raw, _ in res.errors))

        # Compare against the two other PR logs in the fixture
        pull = json.loads((d / "pull.json").read_text())
        files = json.loads((d / "files.json").read_text())
        runs = json.loads((d / "runs.json").read_text())["workflow_runs"]
        check_runs = json.loads((d / "check-runs.json").read_text())["check_runs"]
        status = json.loads((d / "status.json").read_text())
        history = json.loads((d / "workflow-history.json").read_text())["workflow_runs"]
        changed = {f["filename"] for f in files}

        log_map = {
            52425804336: d / "other-run-52425804336-job-162172865263.log",
            51785721591: d / "other-run-51785721591-job-160095266604.log",
        }

        def resolve_job(cr: dict, parent_run: dict | None):
            assert parent_run is not None
            _, other_runs = select_comparison_runs(
                history,
                parent_run,
                base_ref=pull["base"]["ref"],
                pr_author=pull["user"]["login"],
                pr_head_branch=pull["head"]["ref"],
            )
            other_data = []
            for r in other_runs:
                if r["id"] in log_map:
                    with log_map[r["id"]].open(encoding="utf-8", errors="replace") as f:
                        parsed = parse_job_log(f)
                    other_data.append(
                        {
                            "actor": r["actor"]["login"],
                            "head_branch": r["head_branch"],
                            "url": f"https://github.com/Gallopsled/pwntools/actions/runs/{r['id']}",
                            "errors": {norm for _, norm in parsed.errors},
                        }
                    )
            return compare_job_errors(
                check_name=cr["name"],
                job_url=cr["details_url"],
                this_errors=res.errors,
                base_runs_errors=[],
                other_runs_errors=other_data,
                changed_files=changed,
                has_temporary_hint=res.has_temporary_hint,
                had_fail_marker=res.had_fail_marker,
            )

        analysis = analyze_pull_request(
            pull=pull,
            files=files,
            reviews=[],
            comments=[],
            runs=runs,
            check_runs=check_runs,
            status=status,
            analyze_failed_job=resolve_job,
        )
        self.assertEqual(analysis.verdict, "not_yours")
        self.assertEqual(analysis.reasons, ["same_error_on_other_prs"])
        self.assertEqual(len(analysis.findings[0].proof), 2)

    def test_ignores_steps_after_failure_and_requires_fail_marker(self) -> None:
        log = "\n".join(
            [
                "2026-12-30T00:00:01Z ##[group]Run pytest",
                "2026-12-30T00:00:02Z FAILED tests/test_a.py::test_one - AssertionError",
                "2026-12-30T00:00:03Z ##[error]Process completed with exit code 1.",
                "2026-12-30T00:00:04Z ##[group]Run upload-artifacts",
                "2026-12-30T00:00:05Z src/clean.py:10: error: should be ignored",
            ]
        )
        res = parse_job_log_text(log)
        self.assertTrue(res.had_fail_marker)
        self.assertEqual(len(res.errors), 1)
        self.assertIn("FAILED tests/test_a.py::test_one", res.errors[0][0])

        no_marker = "\n".join(
            [
                "2026-12-30T00:00:01Z ##[group]Run pytest",
                "2026-12-30T00:00:02Z FAILED tests/test_a.py::test_one",
            ]
        )
        res2 = parse_job_log_text(no_marker)
        self.assertFalse(res2.had_fail_marker)
        self.assertEqual(res2.errors, [])

    def test_error_patterns_and_normalization(self) -> None:
        samples = [
            "/home/runner/work/app/app/src/main.py:42:10: error: bad type at 0x7fff1234abcd in 1.25s",
            "FAILED tests/test_x.py::test_y - AssertionError",
            "E   AssertionError: expected 1 at 0xdeadbeef",
            "error[E0308]: mismatched types in /tmp/build-xyz123/out.rs",
            "test parser::tests::handles_empty ... FAILED",
            "web/app.ts(12,5): error TS2345: Argument of type 'string'",
            "--- FAIL: TestServer (0.42s)",
            "FAIL: test_login (tests.test_auth.AuthTests)",
            "FAIL src/components/Button.test.tsx",
            "[FAIL] the refusal explains what is missing",
            "FAILED: verdict rendered in the window",
        ]
        for s in samples:
            self.assertTrue(is_error_line(s), msg=f"Should match: {s}")

        self.assertEqual(
            normalize_error(samples[0]),
            "src/main.py: error: bad type at <hex> in <time>",
        )
        self.assertEqual(
            normalize_error(samples[3]),
            "error[E0308]: mismatched types in <tmp>",
        )
        self.assertEqual(
            normalize_error(samples[5]),
            "web/app.ts: error TS2345: Argument of type 'string'",
        )
        self.assertEqual(
            normalize_error(samples[6]),
            "--- FAIL: TestServer (<time>)",
        )
        # Windows and macOS runner paths normalize to the same relative path
        win_err = r"D:\a\app\app\src\main.py:99: error: bad type in D:\a\_temp\run123\out.txt"
        mac_err = "/Users/runner/work/app/app/src/main.py:12: error: bad type in /private/var/folders/xx/abc/T/out.txt"
        self.assertEqual(normalize_error(win_err), "src/main.py: error: bad type in <tmp>")
        self.assertEqual(normalize_error(mac_err), "src/main.py: error: bad type in <tmp>")

    def test_temporary_failure_detection_and_sanitization(self) -> None:
        log = "\n".join(
            [
                "2026-12-30T00:00:01Z ##[group]Run npm test",
                "2026-12-30T00:00:02Z \x1b[31mError: No space left on device\x1b[0m\x07",
                "2026-12-30T00:00:03Z ##[error]Process completed with exit code 1.",
            ]
        )
        res = parse_job_log_text(log)
        self.assertTrue(res.had_fail_marker)
        self.assertEqual(res.errors, [])
        self.assertTrue(res.has_temporary_hint)

        self.assertEqual(sanitize_text("\x1b[31mhello\x1b[0m\x07\x1b]0;title\x07"), "hello")

    def test_large_log_streams_line_by_line(self) -> None:
        # 5 MB synthetic log with 40k harmless lines before failing step
        filler = ("2026-12-30T00:00:01Z harmless warning line " + ("x" * 100) + "\n" for _ in range(40000))

        def stream():
            yield "2026-12-30T00:00:00Z ##[group]Run flake8\n"
            yield from filler
            yield "2026-12-30T00:01:00Z ##[group]Run mypy\n"
            yield "2026-12-30T00:01:01Z pkg/mod.py:9: error: boom\n"
            yield "2026-12-30T00:01:02Z ##[error]Process completed with exit code 1.\n"

        res = parse_job_log(stream())
        self.assertEqual(len(res.errors), 1)
        self.assertEqual(res.errors[0][1], "pkg/mod.py: error: boom")


if __name__ == "__main__":
    unittest.main()
