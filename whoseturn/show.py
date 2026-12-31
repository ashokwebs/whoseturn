"""Text and JSON formatting for whoseturn output."""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Callable, Mapping, TextIO

from whoseturn.github import CheckResult
from whoseturn.logs import sanitize_text
from whoseturn.rules import (
    ISSUE_VERDICT_LABELS,
    ISSUE_VERDICT_ORDER,
    VERDICT_LABELS,
    VERDICT_ORDER,
    Finding,
    IssueAnalysis,
    PullAnalysis,
)

_VERDICT_COLORS: dict[str, str] = {
    "your_turn": "\x1b[1;31m",
    "probably_yours": "\x1b[1;33m",
    "cant_tell": "\x1b[1;35m",
    "not_yours": "\x1b[1;36m",
    "waiting": "\x1b[1;34m",
    "running": "\x1b[1;33m",
    "green": "\x1b[1;32m",
}
_ISSUE_COLORS: dict[str, str] = {
    "assigned_to_you": "\x1b[1;32m",
    "your_turn": "\x1b[1;31m",
    "waiting": "\x1b[1;34m",
    "assigned_to_other": "\x1b[1;36m",
}
_RESET = "\x1b[0m"
_DIM = "\x1b[2m"


def _enable_windows_ansi(env: Mapping[str, str] | None = None) -> bool:
    """Enable Virtual Terminal Processing on Windows 10+ consoles when possible."""
    environ = os.environ if env is None else env
    if environ.get("WT_SESSION") or environ.get("ANSICON") or environ.get("TERM_PROGRAM"):
        return True
    if sys.platform != "win32":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        if handle in (0, -1):
            return False
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
        if mode.value & ENABLE_VIRTUAL_TERMINAL_PROCESSING:
            return True
        return bool(kernel32.SetConsoleMode(handle, mode.value | ENABLE_VIRTUAL_TERMINAL_PROCESSING))
    except Exception:
        return False


def should_use_color(
    no_color_flag: bool = False,
    stream: TextIO | None = None,
    environ: Mapping[str, str] | None = None,
    platform: str | None = None,
) -> bool:
    """Return True only when colour output is appropriate and allowed."""
    if no_color_flag:
        return False
    env = os.environ if environ is None else environ
    if env.get("NO_COLOR"):
        return False
    if env.get("TERM") == "dumb":
        return False
    out = sys.stdout if stream is None else stream
    isatty = getattr(out, "isatty", None)
    if not (isatty and isatty()):
        return False
    plat = sys.platform if platform is None else platform
    if plat == "win32":
        return _enable_windows_ansi(env)
    return True


def _collapse_same_reason(
    findings: list[Finding],
    reason: str,
    verdict: str,
    plural_message: Callable[[int], str],
) -> list[Finding]:
    matches = [f for f in findings if f.reason == reason]
    if len(matches) <= 1:
        return findings

    proof: list[str] = []
    for f in matches:
        for p in f.proof:
            if p not in proof:
                proof.append(p)

    grouped = Finding(
        verdict=verdict,
        reason=reason,
        message=plural_message(len(matches)),
        proof=proof,
    )
    result: list[Finding] = []
    inserted = False
    for f in findings:
        if f.reason == reason:
            if not inserted:
                result.append(grouped)
                inserted = True
        else:
            result.append(f)
    return result


def _display_findings(findings: list[Finding]) -> list[Finding]:
    """Collapse repetitive check findings into clean summaries."""
    out = _collapse_same_reason(
        findings,
        "maintainer_must_start_checks",
        "waiting",
        lambda n: f"A maintainer must start {n} checks.",
    )
    out = _collapse_same_reason(
        out,
        "waiting_for_environment_approval",
        "waiting",
        lambda n: f"{n} checks are waiting for environment approval.",
    )
    out = _collapse_same_reason(
        out,
        "still_running",
        "running",
        lambda n: f"{n} checks are still running.",
    )
    return out


def format_json(result: CheckResult) -> str:
    """Serialize CheckResult as sanitized JSON."""
    payload: dict[str, Any] = {
        "prs": [
            {
                "repo": sanitize_text(a.repo),
                "number": a.number,
                "title": sanitize_text(a.title),
                "url": sanitize_text(a.url),
                "verdict": a.verdict,
                "reasons": list(a.reasons),
                "notes": [sanitize_text(n) for n in a.notes],
                "findings": [
                    {
                        "verdict": f.verdict,
                        "reason": f.reason,
                        "message": sanitize_text(f.message),
                        "detail": sanitize_text(f.detail) if f.detail else None,
                        "check_name": sanitize_text(f.check_name) if f.check_name else None,
                        "errors": [sanitize_text(e) for e in f.errors],
                        "proof": [sanitize_text(p) for p in f.proof],
                    }
                    for f in a.findings
                ],
            }
            for a in result.analyses
        ],
        "issues": [
            {
                "repo": sanitize_text(iss.repo),
                "number": iss.number,
                "title": sanitize_text(iss.title),
                "url": sanitize_text(iss.url),
                "verdict": iss.verdict,
                "reason": iss.reason,
                "message": sanitize_text(iss.message),
                "next_hint": sanitize_text(iss.next_hint),
                "assignees": [sanitize_text(x) for x in iss.assignees],
                "notes": [sanitize_text(n) for n in iss.notes],
            }
            for iss in result.issues
        ],
        "errors": [
            {
                "target": sanitize_text(err.target),
                "reason": sanitize_text(err.reason),
            }
            for err in result.errors
        ],
    }
    return json.dumps(payload, indent=2)


_NEXT_HINTS: dict[str, str] = {
    "changes_requested": "Next: address the requested changes, commit, and push to update this PR.",
    "workflow_file_changed": "Next: check the workflow file changes in this PR (syntax or permissions).",
    "new_errors": "Next: start with the first error(s) listed above — those look new in your PR.",
    "error_in_changed_file": "Next: fix the error in the file you changed and push a new commit.",
    "same_error_on_base": "Next: no fix needed from you — this failure is already on the base branch.",
    "same_error_on_other_prs": "Next: do not edit unrelated files — this same failure happens on other people's PRs too.",
    "preview_needs_team_approval": "Next: no action needed — wait for a project maintainer to approve the Vercel preview.",
    "workflow_could_not_start": "Next: nothing to fix in your PR — this workflow failed before your code ran.",
    "maintainer_must_start_checks": "Next: wait for a maintainer to approve running checks (normal for first-time contributors).",
    "waiting_for_environment_approval": "Next: wait for a maintainer to approve this step in the repository.",
    "waiting_for_new_review": "Next: wait for the reviewer to check your new commits.",
    "same_error_on_one_pr": "Next: open the link to check if it's unrelated; only 1 other PR shows this error so far.",
    "error_in_unchanged_file": "Next: open the link to inspect the full log before making changes.",
    "no_error_in_log": "Next: open the link to read the full log (no standard error line was matched).",
    "maybe_temporary": "Next: this looks like a temporary runner/network issue — ask to re-run the check.",
    "cancelled": "Next: open the link to see why the check was cancelled.",
    "unknown_failure": "Next: open the link to view the external check details.",
}


def format_text(result: CheckResult, use_color: bool = False) -> str:
    """Render CheckResult as human-readable terminal text."""
    if not result.analyses and not result.issues and not result.errors:
        return (
            "No open pull requests or issues found.\n"
            "Tip: check a specific PR or issue with `whoseturn owner/repo#123` or a GitHub URL."
        )

    grouped: dict[str, list[PullAnalysis]] = {v: [] for v in VERDICT_ORDER}
    for analysis in result.analyses:
        grouped.setdefault(analysis.verdict, []).append(analysis)

    sections: list[str] = []
    for verdict in VERDICT_ORDER:
        items = grouped.get(verdict) or []
        if not items:
            continue
        heading = f"{VERDICT_LABELS[verdict]} ({len(items)})"
        if use_color:
            heading = f"{_VERDICT_COLORS.get(verdict, '')}{heading}{_RESET}"
        lines = [heading]

        for pr in items:
            label = sanitize_text(f"{pr.repo} #{pr.number}")
            title = sanitize_text(pr.title)
            note_suffix = (
                f" [{', '.join(sanitize_text(n) for n in pr.notes)}]"
                if pr.notes
                else ""
            )
            display_list = _display_findings(pr.findings)
            first = display_list[0]
            first_msg = sanitize_text(first.message)

            if len(label) <= 22:
                lines.append(f"  {label:<22} {first_msg}{note_suffix}")
            else:
                lines.append(f"  {label}{note_suffix}")
                lines.append(f"  {'':22} {first_msg}")

            if title and (len(label) > 22 or pr.verdict in ("your_turn", "probably_yours", "cant_tell")):
                title_line = f"  {'':22} PR: {title}"
                lines.append(f"{_DIM}{title_line}{_RESET}" if use_color else title_line)

            _append_finding_details(lines, first)

            for extra in display_list[1:]:
                lines.append(f"  {'':22} {sanitize_text(extra.message)}")
                _append_finding_details(lines, extra)

        sections.append("\n".join(lines))

    issue_grouped: dict[str, list[IssueAnalysis]] = {v: [] for v in ISSUE_VERDICT_ORDER}
    for iss in result.issues:
        issue_grouped.setdefault(iss.verdict, []).append(iss)

    for verdict in ISSUE_VERDICT_ORDER:
        items = issue_grouped.get(verdict) or []
        if not items:
            continue
        heading = f"{ISSUE_VERDICT_LABELS[verdict]} ({len(items)})"
        if use_color:
            heading = f"{_ISSUE_COLORS.get(verdict, '')}{heading}{_RESET}"
        lines = [heading]
        for iss in items:
            label = sanitize_text(f"{iss.repo} #{iss.number}")
            title = sanitize_text(iss.title)
            note_suffix = (
                f" [{', '.join(sanitize_text(n) for n in iss.notes)}]"
                if iss.notes
                else ""
            )
            msg = sanitize_text(iss.message)
            if len(label) <= 22:
                lines.append(f"  {label:<22} {msg}{note_suffix}")
            else:
                lines.append(f"  {label}{note_suffix}")
                lines.append(f"  {'':22} {msg}")
            if title:
                title_line = f"  {'':22} Issue: {title}"
                lines.append(f"{_DIM}{title_line}{_RESET}" if use_color else title_line)
            if iss.next_hint:
                lines.append(f"  {'':22} {sanitize_text(iss.next_hint)}")
            if iss.url:
                lines.append(f"  {'':22} Link: {sanitize_text(iss.url)}")
        sections.append("\n".join(lines))

    if result.errors:
        heading = f"COULD NOT CHECK ({len(result.errors)})"
        if use_color:
            heading = f"{_VERDICT_COLORS['your_turn']}{heading}{_RESET}"
        err_lines = [heading]
        for err in result.errors:
            err_lines.append(
                f"  {sanitize_text(err.target)}  {sanitize_text(err.reason)}"
            )
        sections.append("\n".join(err_lines))

    return "\n\n".join(sections)


def _append_finding_details(lines: list[str], finding: Finding) -> None:
    pad = " " * 25
    if finding.detail:
        lines.append(f"{pad}{sanitize_text(finding.detail)}")
    elif finding.reason in _NEXT_HINTS:
        lines.append(f"{pad}{_NEXT_HINTS[finding.reason]}")
    if finding.errors:
        for err in finding.errors[:3]:
            lines.append(f"{pad}Error: {sanitize_text(err)}")
        if len(finding.errors) > 3:
            lines.append(f"{pad}       (+{len(finding.errors) - 3} more)")
    if finding.proof:
        if finding.verdict != "not_yours" and len(finding.proof) > 3:
            shown = ", ".join(sanitize_text(p) for p in finding.proof[:3])
            proof_str = f"{shown} (+{len(finding.proof) - 3} more)"
        else:
            proof_str = ", ".join(sanitize_text(p) for p in finding.proof)
        label = "Proof" if finding.verdict == "not_yours" else "Link"
        lines.append(f"{pad}{label}: {proof_str}")
