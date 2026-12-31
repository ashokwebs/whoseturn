"""Pure decision rules for PR verdicts and findings (no network calls)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import re
from typing import Any, Callable
from urllib.parse import urlsplit

VERDICT_ORDER: tuple[str, ...] = (
    "your_turn",
    "probably_yours",
    "cant_tell",
    "not_yours",
    "waiting",
    "running",
    "green",
)

VERDICT_LABELS: dict[str, str] = {
    "your_turn": "YOUR TURN",
    "probably_yours": "PROBABLY YOURS",
    "cant_tell": "CAN'T TELL",
    "not_yours": "NOT YOUR FAULT",
    "waiting": "WAITING FOR A MAINTAINER",
    "running": "STILL RUNNING",
    "green": "ALL GOOD",
}

ISSUE_VERDICT_ORDER: tuple[str, ...] = (
    "assigned_to_you",
    "your_turn",
    "waiting",
    "assigned_to_other",
)

ISSUE_VERDICT_LABELS: dict[str, str] = {
    "assigned_to_you": "ISSUES ASSIGNED TO YOU",
    "your_turn": "ISSUES — YOUR TURN",
    "waiting": "ISSUES WAITING FOR A MAINTAINER",
    "assigned_to_other": "ISSUES ASSIGNED TO OTHERS",
}

_ACTIONS_RUN_RE = re.compile(r"^/[^/]+/[^/]+/actions/runs/(\d+)(?:/|$)")
_PR_URL_REPO_RE = re.compile(r"^/([^/]+/[^/]+)/(?:pull|issues)/\d+")
_DECISION_STATES = {"CHANGES_REQUESTED", "APPROVED", "DISMISSED"}
_WORKFLOW_LOOKBACK = timedelta(days=14)
_MAX_COMPARISON_RUNS = 5


@dataclass
class Finding:
    """A single finding explaining why a PR needs action, is blocked, or passed."""

    verdict: str
    reason: str
    message: str
    detail: str | None = None
    errors: list[str] = field(default_factory=list)
    proof: list[str] = field(default_factory=list)
    check_name: str | None = None


@dataclass
class PullAnalysis:
    """Complete verdict and findings for a single pull request."""

    repo: str
    number: int
    title: str
    url: str
    verdict: str
    reasons: list[str]
    findings: list[Finding]
    notes: list[str] = field(default_factory=list)


@dataclass
class IssueAnalysis:
    """Verdict and next-step guidance for an open GitHub issue."""

    repo: str
    number: int
    title: str
    url: str
    verdict: str
    reason: str
    message: str
    next_hint: str
    assignees: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def is_vercel_authorize_url(url: str | None) -> bool:
    """Return True only when url points to vercel.com/git/authorize*."""
    if not url:
        return False
    parsed = urlsplit(url)
    return (
        parsed.scheme in ("http", "https")
        and (parsed.hostname or "").lower() == "vercel.com"
        and parsed.path.startswith("/git/authorize")
    )


def extract_run_id_from_url(url: str | None) -> int | None:
    """Extract the GitHub Actions run ID from a job or run URL, if present."""
    if not url:
        return None
    parsed = urlsplit(url)
    if parsed.hostname and parsed.hostname.lower() != "github.com":
        return None
    match = _ACTIONS_RUN_RE.match(parsed.path)
    return int(match.group(1)) if match else None


def repo_from_pull(pull: dict[str, Any]) -> str:
    """Infer owner/repo from a pull request payload."""
    base_repo = ((pull.get("base") or {}).get("repo") or {}).get("full_name")
    if base_repo:
        return str(base_repo)
    html_url = pull.get("html_url") or ""
    match = _PR_URL_REPO_RE.match(urlsplit(html_url).path)
    if match:
        return match.group(1)
    return ""


def parse_iso_timestamp(value: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp (including trailing Z) into UTC datetime."""
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def dedupe_workflow_runs(workflow_runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep only the newest run for each (workflow path, event) pair."""
    best: dict[tuple[str, str], tuple[tuple[str, int, int], int, dict[str, Any]]] = {}
    for idx, run in enumerate(workflow_runs):
        key = (
            str(run.get("path") or run.get("name") or run.get("id") or idx),
            str(run.get("event") or ""),
        )
        sort_key = (
            str(run.get("created_at") or ""),
            int(run.get("run_attempt") or 0),
            int(run.get("id") or 0),
        )
        existing = best.get(key)
        if existing is None or sort_key > existing[0]:
            best[key] = (sort_key, idx, run)
    return [item[2] for item in sorted(best.values(), key=lambda x: x[1])]


def select_comparison_runs(
    workflow_history: list[dict[str, Any]],
    current_run: dict[str, Any],
    base_ref: str,
    pr_author: str,
    pr_head_branch: str,
    max_runs: int = _MAX_COMPARISON_RUNS,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Select failed base-branch and other-PR runs within 14 days before current_run.

    Returns (base_runs, other_pr_runs), each ordered newest first and capped at max_runs.
    """
    current_id = current_run.get("id")
    current_dt = parse_iso_timestamp(current_run.get("created_at"))
    cutoff_dt = current_dt - _WORKFLOW_LOOKBACK if current_dt else None

    base_runs: list[dict[str, Any]] = []
    other_runs: list[dict[str, Any]] = []

    ordered = sorted(
        workflow_history,
        key=lambda r: (str(r.get("created_at") or ""), int(r.get("id") or 0)),
        reverse=True,
    )
    for run in ordered:
        if current_id is not None and run.get("id") == current_id:
            continue
        if run.get("conclusion") not in ("failure", "timed_out"):
            continue
        run_dt = parse_iso_timestamp(run.get("created_at"))
        if current_dt and run_dt:
            if run_dt > current_dt or (cutoff_dt and run_dt < cutoff_dt):
                continue

        event = str(run.get("event") or "")
        head_branch = str(run.get("head_branch") or "")
        actor = str(((run.get("actor") or {}).get("login")) or "")

        is_pr_event = event in ("pull_request", "pull_request_target")
        if head_branch == base_ref and not is_pr_event:
            base_runs.append(run)
        elif is_pr_event and actor and head_branch and actor != pr_author and head_branch != pr_head_branch:
            other_runs.append(run)

    return base_runs[:max_runs], other_runs[:max_runs]


def _mentions_changed_file(error_line: str, changed_files: set[str]) -> bool:
    """Return True if any changed file path is referenced in error_line."""
    if not changed_files:
        return False
    normalized_line = error_line.replace("\\", "/")
    for path in changed_files:
        norm_path = path.lstrip("./")
        if not norm_path:
            continue
        pattern = rf"(?:^|[\s(:]){re.escape(norm_path)}(?:$|[\s):,])"
        if re.search(pattern, normalized_line):
            return True
    return False


def compare_job_errors(
    check_name: str,
    job_url: str | None,
    this_errors: list[tuple[str, str]],
    base_runs_errors: list[tuple[str, set[str]]],
    other_runs_errors: list[dict[str, Any]],
    changed_files: set[str],
    has_temporary_hint: bool = False,
    had_fail_marker: bool = True,
) -> Finding:
    """Decide blame for a failed GitHub Actions job per section 5 step 4."""
    proof_fallback = [job_url] if job_url else []

    if not had_fail_marker or not this_errors:
        if has_temporary_hint:
            return Finding(
                verdict="cant_tell",
                reason="maybe_temporary",
                message=f"{check_name}: failed with a possible temporary issue; try re-running.",
                proof=proof_fallback,
                check_name=check_name,
            )
        return Finding(
            verdict="cant_tell",
            reason="no_error_in_log",
            message=f"{check_name}: failed, but no recognisable error was found in the log.",
            proof=proof_fallback,
            check_name=check_name,
        )

    # Deduplicate exact raw error lines while keeping distinct occurrences (e.g. different lines).
    unique_errors: list[tuple[str, str]] = []
    seen_raw: set[str] = set()
    for raw, norm in this_errors:
        if raw not in seen_raw:
            seen_raw.add(raw)
            unique_errors.append((raw, norm))

    base_urls_by_norm: dict[str, list[str]] = {norm: [] for _, norm in unique_errors}
    for run_url, errs in base_runs_errors:
        for _, norm in unique_errors:
            if norm in errs and run_url and run_url not in base_urls_by_norm[norm]:
                base_urls_by_norm[norm].append(run_url)

    other_actors_by_norm: dict[str, dict[str, str]] = {norm: {} for _, norm in unique_errors}
    for run in other_runs_errors:
        actor = str(run.get("actor") or "")
        run_url = str(run.get("url") or "")
        errs: set[str] = run.get("errors") or set()
        if not actor:
            continue
        for _, norm in unique_errors:
            if norm in errs and actor not in other_actors_by_norm[norm]:
                other_actors_by_norm[norm][actor] = run_url

    if all(base_urls_by_norm[norm] for _, norm in unique_errors):
        proof = _unique_nonempty(
            url for _, norm in unique_errors for url in base_urls_by_norm[norm]
        )
        n = len(unique_errors)
        return Finding(
            verdict="not_yours",
            reason="same_error_on_base",
            message=f"{check_name}: the same {n} error{'s' if n != 1 else ''} also appear on the base branch.",
            errors=[raw for raw, _ in unique_errors],
            proof=proof or proof_fallback,
            check_name=check_name,
        )

    if all(len(other_actors_by_norm[norm]) >= 2 for _, norm in unique_errors):
        proof = _unique_nonempty(
            url for _, norm in unique_errors for url in other_actors_by_norm[norm].values()
        )
        people = {
            actor for _, norm in unique_errors for actor in other_actors_by_norm[norm]
        }
        n = len(unique_errors)
        p = len(people)
        return Finding(
            verdict="not_yours",
            reason="same_error_on_other_prs",
            message=(
                f"{check_name}: the same {n} error{'s' if n != 1 else ''} "
                f"appear on {p} PR{'s' if p != 1 else ''} by other people."
            ),
            errors=[raw for raw, _ in unique_errors],
            proof=proof or proof_fallback,
            check_name=check_name,
        )

    shared = [
        (raw, norm)
        for raw, norm in unique_errors
        if base_urls_by_norm[norm] or other_actors_by_norm[norm]
    ]
    new = [
        (raw, norm)
        for raw, norm in unique_errors
        if not base_urls_by_norm[norm] and not other_actors_by_norm[norm]
    ]

    if shared and new:
        proof = _unique_nonempty(
            url
            for _, norm in shared
            for url in [*base_urls_by_norm[norm], *other_actors_by_norm[norm].values()]
        )
        return Finding(
            verdict="probably_yours",
            reason="new_errors",
            message=(
                f"{check_name}: {len(new)} new error{'s' if len(new) != 1 else ''} "
                f"plus {len(shared)} shared error{'s' if len(shared) != 1 else ''}."
            ),
            errors=[raw for raw, _ in new] + [raw for raw, _ in shared],
            proof=proof or proof_fallback,
            check_name=check_name,
        )

    if shared and not new:
        proof = _unique_nonempty(
            url
            for _, norm in unique_errors
            for url in [*base_urls_by_norm[norm], *other_actors_by_norm[norm].values()]
        )
        return Finding(
            verdict="cant_tell",
            reason="same_error_on_one_pr",
            message=f"{check_name}: the same error appears on only 1 other person's PR.",
            errors=[raw for raw, _ in unique_errors],
            proof=proof or proof_fallback,
            check_name=check_name,
        )

    if any(_mentions_changed_file(raw, changed_files) for raw, _ in unique_errors):
        return Finding(
            verdict="probably_yours",
            reason="error_in_changed_file",
            message=f"{check_name}: error is in a file changed by this PR.",
            errors=[raw for raw, _ in unique_errors],
            proof=proof_fallback,
            check_name=check_name,
        )

    return Finding(
        verdict="cant_tell",
        reason="error_in_unchanged_file",
        message=f"{check_name}: error does not point to a file changed by this PR.",
        errors=[raw for raw, _ in unique_errors],
        proof=proof_fallback,
        check_name=check_name,
    )


def _unique_nonempty(items: Any) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def _is_bot_user(user: dict[str, Any] | None) -> bool:
    return bool(user and user.get("type") == "Bot")


def _has_newer_commits_after_review(
    review: dict[str, Any],
    head_sha: str,
    commits: list[dict[str, Any]] | None,
) -> bool:
    review_commit = str(review.get("commit_id") or "")
    if commits:
        shas = [str(c.get("sha") or "") for c in commits]
        if review_commit and review_commit in shas:
            return shas[-1] != review_commit
        submitted_dt = parse_iso_timestamp(review.get("submitted_at"))
        if submitted_dt:
            for c in commits:
                c_info = c.get("commit") or {}
                c_date = (c_info.get("committer") or {}).get("date") or (
                    c_info.get("author") or {}
                ).get("date")
                c_dt = parse_iso_timestamp(c_date)
                if c_dt and c_dt > submitted_dt:
                    return True
            return False
    return bool(head_sha and review_commit and review_commit != head_sha)


def _evaluate_pr_metadata(
    pull: dict[str, Any],
    reviews: list[dict[str, Any]],
    comments: list[dict[str, Any]],
    commits: list[dict[str, Any]] | None = None,
) -> tuple[list[Finding], list[str], bool]:
    findings: list[Finding] = []
    notes: list[str] = []

    if pull.get("draft"):
        notes.append("draft")

    base_ref = str(((pull.get("base") or {}).get("ref")) or "main")
    head_sha = str(((pull.get("head") or {}).get("sha")) or "")
    pr_author = str(((pull.get("user") or {}).get("login")) or "")

    mergeable = pull.get("mergeable")
    if mergeable is False:
        findings.append(
            Finding(
                verdict="your_turn",
                reason="merge_conflict",
                message="You have a merge conflict.",
                detail=f"Next: update your branch from {base_ref} and fix the conflict.",
            )
        )
    elif mergeable is None:
        notes.append("merge status unknown")

    # Reviews: group by non-bot reviewer login, sorted chronologically.
    ordered_reviews = sorted(
        (r for r in reviews if not _is_bot_user(r.get("user"))),
        key=lambda r: str(r.get("submitted_at") or ""),
    )
    latest_decisions: dict[str, dict[str, Any]] = {}
    for review in ordered_reviews:
        state = str(review.get("state") or "")
        if state not in _DECISION_STATES:
            continue
        login = str(((review.get("user") or {}).get("login")) or "")
        if login:
            latest_decisions[login] = review

    has_approval = False
    for login, review in latest_decisions.items():
        state = str(review.get("state") or "")
        if state == "CHANGES_REQUESTED":
            if _has_newer_commits_after_review(review, head_sha, commits):
                findings.append(
                    Finding(
                        verdict="waiting",
                        reason="waiting_for_new_review",
                        message=f"Waiting for {login} to review your new commits.",
                    )
                )
            else:
                findings.append(
                    Finding(
                        verdict="your_turn",
                        reason="changes_requested",
                        message=f"{login} requested changes.",
                    )
                )
        elif state == "APPROVED":
            has_approval = True

    # Comments: last non-bot comment from someone other than the author.
    human_comments = sorted(
        (c for c in comments if not _is_bot_user(c.get("user"))),
        key=lambda c: str(c.get("created_at") or ""),
    )
    if human_comments:
        last_login = str(((human_comments[-1].get("user") or {}).get("login")) or "")
        if last_login and last_login != pr_author:
            notes.append(f"{last_login} commented after you")

    return findings, notes, has_approval


def analyze_pull_request(
    pull: dict[str, Any],
    files: list[dict[str, Any]],
    reviews: list[dict[str, Any]],
    comments: list[dict[str, Any]],
    runs: list[dict[str, Any]],
    check_runs: list[dict[str, Any]],
    status: dict[str, Any],
    commits: list[dict[str, Any]] | None = None,
    analyze_failed_job: Callable[[dict[str, Any], dict[str, Any] | None], Finding] | None = None,
) -> PullAnalysis:
    """Evaluate all PR and check rules on plain GitHub API data."""
    findings, notes, has_approval = _evaluate_pr_metadata(
        pull, reviews, comments, commits=commits
    )

    changed_files = {
        str(f.get("filename") or "").lstrip("./")
        for f in files
        if f.get("filename")
    }

    # 1. Commit statuses (Vercel, Read the Docs, Coveralls, etc.)
    for st in status.get("statuses") or []:
        state = str(st.get("state") or "")
        context = str(st.get("context") or "status")
        target_url = st.get("target_url")
        description = str(st.get("description") or "")
        proof = [str(target_url)] if target_url else []

        if state == "pending":
            findings.append(
                Finding(
                    verdict="running",
                    reason="still_running",
                    message=f"{context}: still running.",
                    check_name=context,
                    proof=proof,
                )
            )
        elif state in ("failure", "error"):
            if is_vercel_authorize_url(target_url):
                findings.append(
                    Finding(
                        verdict="not_yours",
                        reason="preview_needs_team_approval",
                        message="Vercel: the project's team must approve the preview.",
                        check_name=context,
                        proof=proof,
                    )
                )
            else:
                msg = f"{context}: {description}" if description else f"{context}: failed."
                findings.append(
                    Finding(
                        verdict="cant_tell",
                        reason="unknown_failure",
                        message=msg,
                        detail=description or None,
                        check_name=context,
                        proof=proof,
                    )
                )

    # 2. Workflow runs: keep only newest per (path, event).
    all_run_ids = {int(r["id"]) for r in runs if r.get("id") is not None}
    deduped_runs = dedupe_workflow_runs(runs)
    kept_runs_by_id = {int(r["id"]): r for r in deduped_runs if r.get("id") is not None}
    superseded_run_ids = all_run_ids - set(kept_runs_by_id)

    # Map check-runs to kept workflow runs so we do not double-count waiting/running items.
    run_ids_with_check_runs: set[int] = set()
    for cr in check_runs:
        rid = extract_run_id_from_url(cr.get("details_url") or cr.get("html_url"))
        if rid is not None and rid in kept_runs_by_id:
            run_ids_with_check_runs.add(rid)

    action_required_run_ids: set[int] = set()
    startup_failure_run_ids: set[int] = set()

    for run in deduped_runs:
        rid = int(run["id"]) if run.get("id") is not None else None
        run_name = str(run.get("name") or run.get("path") or "workflow")
        run_path = str(run.get("path") or "").lstrip("./")
        run_url = run.get("html_url")
        proof = [str(run_url)] if run_url else []
        conclusion = run.get("conclusion")
        run_status = str(run.get("status") or "")

        if conclusion == "action_required":
            if rid is not None:
                action_required_run_ids.add(rid)
            findings.append(
                Finding(
                    verdict="waiting",
                    reason="maintainer_must_start_checks",
                    message=f"{run_name}: a maintainer must start this workflow.",
                    check_name=run_name,
                    proof=proof,
                )
            )
            continue

        if conclusion == "startup_failure":
            if rid is not None:
                startup_failure_run_ids.add(rid)
            if run_path and run_path in changed_files:
                findings.append(
                    Finding(
                        verdict="probably_yours",
                        reason="workflow_file_changed",
                        message=(
                            f"{run_name}: workflow could not start "
                            f"(this PR changes {run_path})."
                        ),
                        check_name=run_name,
                        proof=proof,
                    )
                )
            else:
                findings.append(
                    Finding(
                        verdict="not_yours",
                        reason="workflow_could_not_start",
                        message=f"{run_name}: workflow could not start.",
                        check_name=run_name,
                        proof=proof,
                    )
                )
            continue

        if rid is not None and rid in run_ids_with_check_runs:
            continue

        if run_status == "waiting":
            findings.append(
                Finding(
                    verdict="waiting",
                    reason="waiting_for_environment_approval",
                    message=f"{run_name}: waiting for environment approval.",
                    check_name=run_name,
                    proof=proof,
                )
            )
        elif run_status in ("queued", "in_progress"):
            findings.append(
                Finding(
                    verdict="running",
                    reason="still_running",
                    message=f"{run_name}: still running.",
                    check_name=run_name,
                    proof=proof,
                )
            )
        elif conclusion == "cancelled":
            findings.append(
                Finding(
                    verdict="cant_tell",
                    reason="cancelled",
                    message=f"{run_name}: cancelled.",
                    check_name=run_name,
                    proof=proof,
                )
            )
        elif conclusion not in (None, "success", "neutral", "skipped"):
            findings.append(
                Finding(
                    verdict="cant_tell",
                    reason="unknown_failure",
                    message=f"{run_name}: {conclusion}.",
                    detail=str(conclusion),
                    check_name=run_name,
                    proof=proof,
                )
            )

    # 3. Check runs (GitHub Actions jobs and GitHub Apps).
    for cr in check_runs:
        link = cr.get("details_url") or cr.get("html_url")
        rid = extract_run_id_from_url(link)
        if rid is not None and rid in superseded_run_ids:
            continue

        cr_name = str(cr.get("name") or "check")
        cr_status = str(cr.get("status") or "")
        conclusion = cr.get("conclusion")
        proof = [str(link)] if link else []
        parent_run = kept_runs_by_id.get(rid) if rid is not None else None

        if cr_status == "waiting":
            findings.append(
                Finding(
                    verdict="waiting",
                    reason="waiting_for_environment_approval",
                    message=f"{cr_name}: waiting for environment approval.",
                    check_name=cr_name,
                    proof=proof,
                )
            )
        elif cr_status in ("queued", "in_progress"):
            findings.append(
                Finding(
                    verdict="running",
                    reason="still_running",
                    message=f"{cr_name}: still running.",
                    check_name=cr_name,
                    proof=proof,
                )
            )
        elif conclusion == "action_required":
            if rid is None or rid not in action_required_run_ids:
                findings.append(
                    Finding(
                        verdict="waiting",
                        reason="maintainer_must_start_checks",
                        message=f"{cr_name}: a maintainer must start this check.",
                        check_name=cr_name,
                        proof=proof,
                    )
                )
        elif conclusion == "startup_failure":
            if rid is None or rid not in startup_failure_run_ids:
                findings.append(
                    Finding(
                        verdict="not_yours",
                        reason="workflow_could_not_start",
                        message=f"{cr_name}: workflow could not start.",
                        check_name=cr_name,
                        proof=proof,
                    )
                )
        elif conclusion == "cancelled":
            findings.append(
                Finding(
                    verdict="cant_tell",
                    reason="cancelled",
                    message=f"{cr_name}: cancelled.",
                    check_name=cr_name,
                    proof=proof,
                )
            )
        elif conclusion in (None, "success", "neutral", "skipped"):
            continue
        elif conclusion in ("failure", "timed_out"):
            app_slug = ((cr.get("app") or {}).get("slug")) or ""
            is_actions = app_slug == "github-actions" or rid is not None
            if is_actions and analyze_failed_job is not None:
                findings.append(analyze_failed_job(cr, parent_run))
            else:
                output = cr.get("output") or {}
                desc = str(output.get("title") or output.get("summary") or conclusion)
                findings.append(
                    Finding(
                        verdict="cant_tell",
                        reason="unknown_failure",
                        message=f"{cr_name}: {desc}",
                        detail=desc,
                        check_name=cr_name,
                        proof=proof,
                    )
                )
        else:
            findings.append(
                Finding(
                    verdict="cant_tell",
                    reason="unknown_failure",
                    message=f"{cr_name}: {conclusion}.",
                    detail=str(conclusion),
                    check_name=cr_name,
                    proof=proof,
                )
            )

    if not findings:
        if has_approval:
            findings.append(
                Finding(
                    verdict="green",
                    reason="approved_waiting_for_merge",
                    message="Approved, waiting for a merge.",
                )
            )
        else:
            findings.append(
                Finding(
                    verdict="green",
                    reason="waiting_for_review",
                    message="Checks passed, waiting for a review.",
                )
            )

    order_index = {v: i for i, v in enumerate(VERDICT_ORDER)}
    findings.sort(key=lambda f: order_index.get(f.verdict, len(VERDICT_ORDER)))
    verdict = findings[0].verdict
    reasons = _unique_nonempty(f.reason for f in findings)

    return PullAnalysis(
        repo=repo_from_pull(pull),
        number=int(pull.get("number") or 0),
        title=str(pull.get("title") or ""),
        url=str(pull.get("html_url") or ""),
        verdict=verdict,
        reasons=reasons,
        findings=findings,
        notes=notes,
    )


def repo_from_issue(issue: dict[str, Any]) -> str:
    """Infer owner/repo from a GitHub issue payload."""
    repo_url = str(issue.get("repository_url") or "")
    if "/repos/" in repo_url:
        return repo_url.split("/repos/", 1)[1].strip("/")
    html_url = str(issue.get("html_url") or "")
    match = _PR_URL_REPO_RE.match(urlsplit(html_url).path)
    if match:
        return match.group(1)
    return ""


def analyze_issue(
    issue: dict[str, Any],
    comments: list[dict[str, Any]],
    username: str,
    open_pr_repos: set[str] | None = None,
) -> IssueAnalysis:
    """Evaluate whose turn an open GitHub issue is (no network calls)."""
    repo = repo_from_issue(issue)
    number = int(issue.get("number") or 0)
    title = str(issue.get("title") or "")
    url = str(issue.get("html_url") or "")
    author = str(((issue.get("user") or {}).get("login")) or "")
    assignees = [
        str(a.get("login"))
        for a in (issue.get("assignees") or [])
        if a and a.get("login")
    ]
    user_low = username.lower()
    is_assigned_to_user = any(a.lower() == user_low for a in assignees)
    is_author = author.lower() == user_low

    human_comments = sorted(
        (c for c in comments if not _is_bot_user(c.get("user"))),
        key=lambda c: str(c.get("created_at") or ""),
    )
    last_login = (
        str(((human_comments[-1].get("user") or {}).get("login")) or "")
        if human_comments
        else ""
    )
    notes: list[str] = []
    if last_login and last_login.lower() != user_low:
        notes.append(f"{last_login} commented last")

    if is_assigned_to_user:
        if open_pr_repos and repo in open_pr_repos:
            notes.append("you have an open PR in this repo")
            next_hint = "Next: finish your open PR or make sure it links/closes this issue."
        else:
            next_hint = "Next: this issue is assigned to you — write your fix and open a pull request."
        return IssueAnalysis(
            repo=repo,
            number=number,
            title=title,
            url=url,
            verdict="assigned_to_you",
            reason="assigned_to_you",
            message="Assigned to you.",
            next_hint=next_hint,
            assignees=assignees,
            notes=notes,
        )

    if assignees:
        return IssueAnalysis(
            repo=repo,
            number=number,
            title=title,
            url=url,
            verdict="assigned_to_other",
            reason="assigned_to_other",
            message=f"Assigned to {', '.join(assignees)}.",
            next_hint="Next: someone else is already assigned to this issue — check before starting work.",
            assignees=assignees,
            notes=notes,
        )

    if is_author:
        if last_login and last_login.lower() != user_low:
            return IssueAnalysis(
                repo=repo,
                number=number,
                title=title,
                url=url,
                verdict="your_turn",
                reason="maintainer_replied_on_your_issue",
                message=f"{last_login} replied on the issue you opened.",
                next_hint="Next: read their reply and respond (they may have accepted it or asked for info).",
                assignees=assignees,
                notes=notes,
            )
        return IssueAnalysis(
            repo=repo,
            number=number,
            title=title,
            url=url,
            verdict="waiting",
            reason="waiting_for_issue_triage",
            message="You opened this issue — waiting for a maintainer to accept or label it.",
            next_hint="Next: wait for a maintainer to review it, or comment if you plan to work on it.",
            assignees=assignees,
            notes=notes,
        )

    if last_login and last_login.lower() == user_low:
        return IssueAnalysis(
            repo=repo,
            number=number,
            title=title,
            url=url,
            verdict="waiting",
            reason="waiting_for_assignment",
            message="Unassigned — waiting for a maintainer to assign this issue to you.",
            next_hint="Next: wait for a maintainer to assign you before starting work.",
            assignees=assignees,
            notes=notes,
        )

    if last_login:
        return IssueAnalysis(
            repo=repo,
            number=number,
            title=title,
            url=url,
            verdict="waiting",
            reason="unassigned_other_commented",
            message=f"Unassigned — {last_login} commented last.",
            next_hint="Next: open the issue link to see if a maintainer replied or asked you a question.",
            assignees=assignees,
            notes=notes,
        )

    return IssueAnalysis(
        repo=repo,
        number=number,
        title=title,
        url=url,
        verdict="waiting",
        reason="unassigned_mentioned",
        message="Unassigned (you were mentioned on this issue).",
        next_hint="Next: open the issue link to check if any action is needed from you.",
        assignees=assignees,
        notes=notes,
    )
