"""GitHub data fetching via `gh api` (read-only GET requests only)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import gzip
import http.client
import io
import json
import os
from pathlib import PurePosixPath
import queue
import re
import subprocess
import threading
import time
from typing import Any, Callable, Iterable
from urllib.parse import quote, urlsplit

from whoseturn.logs import LogParseResult, parse_job_log
from whoseturn.rules import (
    Finding,
    IssueAnalysis,
    PullAnalysis,
    analyze_issue,
    analyze_pull_request,
    compare_job_errors,
    parse_iso_timestamp,
    repo_from_issue,
    select_comparison_runs,
)

MAX_CONCURRENT_REQUESTS = 6
_LINK_NEXT_RE = re.compile(r'<([^>]+)>;\s*rel="next"')
_PR_TARGET_URL_RE = re.compile(
    r"^https?://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/(\d+)(?:[/?#].*)?$"
)
_ISSUE_TARGET_URL_RE = re.compile(
    r"^https?://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/issues/(\d+)(?:[/?#].*)?$"
)
_PR_TARGET_SHORT_RE = re.compile(r"^([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)#(\d+)$")
_REPO_FILTER_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_USER_TARGET_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")


class WhoseturnError(Exception):
    """Base fatal error that stops the run with exit code 1."""


class GhNotFoundError(WhoseturnError):
    """Raised when `gh` CLI is not installed or not on PATH."""


class GhAuthError(WhoseturnError):
    """Raised when `gh` CLI is not authenticated."""


class RateLimitError(WhoseturnError):
    """Raised when GitHub API rate limit is exhausted."""

    def __init__(self, reset_at: int | None = None, message: str | None = None) -> None:
        self.reset_at = reset_at
        super().__init__(message or format_rate_limit_message(reset_at))


class PrFetchError(Exception):
    """Raised when a single PR cannot be read (other PRs still continue)."""

    def __init__(self, target: str, reason: str) -> None:
        self.target = target
        self.reason = reason
        super().__init__(f"{target}: {reason}")


@dataclass
class PrTarget:
    """Explicit pull request reference."""

    owner: str
    repo: str
    number: int

    @property
    def label(self) -> str:
        return f"{self.owner}/{self.repo}#{self.number}"


@dataclass
class IssueTarget:
    """Explicit GitHub issue reference."""

    owner: str
    repo: str
    number: int

    @property
    def label(self) -> str:
        return f"{self.owner}/{self.repo}#{self.number}"


@dataclass
class PrError:
    """A PR or issue that could not be checked."""

    target: str
    reason: str


@dataclass
class CheckResult:
    """Complete result of checking all requested PRs and issues."""

    analyses: list[PullAnalysis]
    errors: list[PrError]
    issues: list[IssueAnalysis] = field(default_factory=list)


def format_rate_limit_message(reset_at: int | None) -> str:
    """Format a clear rate-limit error message including reset time."""
    if reset_at:
        utc_dt = datetime.fromtimestamp(reset_at, tz=timezone.utc)
        local_dt = utc_dt.astimezone()
        tz_label = local_dt.strftime("%Z") or local_dt.strftime("%z")
        return (
            "GitHub API rate limit reached. "
            f"Resets at {local_dt.strftime('%Y-%m-%d %H:%M:%S')} {tz_label} "
            f"({utc_dt.strftime('%Y-%m-%d %H:%M:%S UTC')})."
        )
    return "GitHub API rate limit reached. Try again after the limit resets."


def parse_repo_filter(raw: str) -> str:
    """Validate an owner/repo filter flag."""
    value = raw.strip()
    if not _REPO_FILTER_RE.match(value):
        raise ValueError(f"Invalid repository {raw!r}. Expected owner/repo.")
    return value


def parse_target(raw: str) -> PrTarget | IssueTarget | str:
    """Parse a CLI target into a PrTarget, IssueTarget, or a GitHub username.

    Raises ValueError for invalid target syntax.
    """
    value = raw.strip()
    m_url = _PR_TARGET_URL_RE.match(value)
    if m_url:
        return PrTarget(m_url.group(1), m_url.group(2), int(m_url.group(3)))
    m_issue = _ISSUE_TARGET_URL_RE.match(value)
    if m_issue:
        return IssueTarget(m_issue.group(1), m_issue.group(2), int(m_issue.group(3)))
    m_short = _PR_TARGET_SHORT_RE.match(value)
    if m_short:
        return PrTarget(m_short.group(1), m_short.group(2), int(m_short.group(3)))
    if _USER_TARGET_RE.match(value):
        return value
    raise ValueError(
        f"Invalid target {raw!r}. Expected a username, owner/repo#123, or a GitHub PR/issue URL."
    )


def _split_http_response(raw: str) -> tuple[int, dict[str, str], str]:
    """Parse status code, lowercase headers, and body from `gh api -i` output."""
    sep = "\r\n\r\n" if "\r\n\r\n" in raw else "\n\n"
    if sep not in raw:
        return 0, {}, raw
    header_block, body = raw.split(sep, 1)
    lines = header_block.splitlines()
    status_code = 0
    if lines and lines[0].startswith("HTTP/"):
        parts = lines[0].split()
        if len(parts) >= 2 and parts[1].isdigit():
            status_code = int(parts[1])
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return status_code, headers, body


def _next_page_endpoint(link_header: str | None) -> str | None:
    if not link_header:
        return None
    match = _LINK_NEXT_RE.search(link_header)
    if not match:
        return None
    parsed = urlsplit(match.group(1))
    path = parsed.path.lstrip("/")
    return f"{path}?{parsed.query}" if parsed.query else path


def _with_per_page(endpoint: str, per_page: int = 100) -> str:
    sep = "&" if "?" in endpoint else "?"
    if "per_page=" in endpoint:
        return endpoint
    return f"{endpoint}{sep}per_page={per_page}"


def _parse_reset_header(headers: dict[str, str]) -> int | None:
    val = headers.get("x-ratelimit-reset")
    if val and val.isdigit():
        return int(val)
    return None


def _is_auth_failure(status_code: int, text: str) -> bool:
    low = text.lower()
    return (
        status_code == 401
        or "gh auth login" in low
        or "not logged into any github hosts" in low
        or "bad credentials" in low
    )


def _is_rate_limit(status_code: int, headers: dict[str, str], text: str) -> bool:
    if status_code == 429:
        return True
    if headers.get("x-ratelimit-remaining") == "0" and status_code in (403, 429):
        return True
    low = text.lower()
    if status_code in (0, 403, 429) and (
        "api rate limit exceeded" in low
        or "secondary rate limit" in low
        or "rate limit" in low
    ):
        return True
    return False


class GitHubClient:
    """Thread-safe, read-only GitHub REST client backed by `gh` auth + keep-alive HTTPS."""

    def __init__(
        self,
        max_workers: int = MAX_CONCURRENT_REQUESTS,
        runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
        popen_factory: Callable[..., subprocess.Popen[str]] = subprocess.Popen,
        sleep_fn: Callable[[float], None] = time.sleep,
        use_http_pool: bool | None = None,
    ) -> None:
        self._max_workers = max(1, min(max_workers, MAX_CONCURRENT_REQUESTS))
        self._semaphore = threading.BoundedSemaphore(self._max_workers)
        self._runner = runner
        self._popen_factory = popen_factory
        self._sleep = sleep_fn
        self._cache_lock = threading.Lock()
        self._workflow_history_cache: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        self._run_jobs_cache: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
        self._job_log_cache: dict[tuple[str, str, int], LogParseResult] = {}

        if use_http_pool is None:
            gh_host = os.environ.get("GH_HOST", "github.com")
            self._use_http = (
                runner is subprocess.run
                and popen_factory is subprocess.Popen
                and gh_host == "github.com"
                and os.environ.get("WHOSETURN_USE_GH_CLI") != "1"
            )
        else:
            self._use_http = use_http_pool
        self._token_lock = threading.Lock()
        self._token: str | None = None
        self._current_user: str | None = None
        self._conn_pool: queue.LifoQueue[http.client.HTTPSConnection] = queue.LifoQueue()

    def close(self) -> None:
        """Close any pooled HTTPS connections."""
        while True:
            try:
                conn = self._conn_pool.get_nowait()
            except queue.Empty:
                break
            try:
                conn.close()
            except Exception:
                pass

    def _ensure_token(self) -> str | None:
        if not self._use_http:
            return None
        with self._token_lock:
            if self._token is not None:
                return self._token
            if not self._use_http:
                return None
            try:
                proc = self._runner(
                    ["gh", "auth", "token"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
            except FileNotFoundError as exc:
                raise GhNotFoundError(
                    "GitHub CLI (`gh`) is not installed.\n"
                    "Install it from https://cli.github.com/ (for example: "
                    "`winget install GitHub.cli` on Windows, `brew install gh` on macOS, "
                    "or `sudo apt install gh` on Debian/Ubuntu), then run `gh auth login`."
                ) from exc

            tok = proc.stdout.strip()
            if proc.returncode == 0 and tok:
                self._token = tok
                return tok

            err_low = proc.stderr.lower()
            if (
                _is_auth_failure(0, proc.stderr)
                or "no oauth token" in err_low
                or "not logged" in err_low
                or "no token" in err_low
            ):
                raise GhAuthError(
                    "You are not signed in to GitHub CLI (`gh`). Run `gh auth login` first."
                )
            # Older `gh` without `gh auth token`: fall back to `gh api --method GET`.
            self._use_http = False
            return None

    def _acquire_conn(self) -> http.client.HTTPSConnection:
        try:
            return self._conn_pool.get_nowait()
        except queue.Empty:
            return http.client.HTTPSConnection("api.github.com", timeout=30)

    def _release_conn(self, conn: http.client.HTTPSConnection, headers: dict[str, str]) -> None:
        if headers.get("connection", "").lower() == "close":
            try:
                conn.close()
            except Exception:
                pass
            return
        try:
            self._conn_pool.put_nowait(conn)
        except Exception:
            conn.close()

    def _http_get(self, endpoint: str, token: str) -> tuple[int, dict[str, str], str]:
        path = "/" + endpoint.lstrip("/")
        req_headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Accept-Encoding": "gzip",
            "User-Agent": "whoseturn/0.1.0",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        with self._semaphore:
            last_exc: Exception | None = None
            for attempt in range(2):
                conn = self._acquire_conn() if attempt == 0 else http.client.HTTPSConnection("api.github.com", timeout=30)
                try:
                    conn.request("GET", path, headers=req_headers)
                    resp = conn.getresponse()
                    raw = resp.read()
                    status_code = resp.status
                    headers = {k.lower(): v for k, v in resp.getheaders()}
                    self._release_conn(conn, headers)
                    break
                except (http.client.HTTPException, OSError) as exc:
                    last_exc = exc
                    try:
                        conn.close()
                    except Exception:
                        pass
            else:
                raise RuntimeError(f"GitHub request failed: {last_exc}") from last_exc

        if headers.get("content-encoding", "").lower() == "gzip" and raw:
            raw = gzip.decompress(raw)
        body = raw.decode("utf-8", errors="replace")

        if _is_auth_failure(status_code, body):
            raise GhAuthError(
                "You are not signed in to GitHub CLI (`gh`). Run `gh auth login` first."
            )
        if _is_rate_limit(status_code, headers, body):
            raise RateLimitError(_parse_reset_header(headers))
        if status_code >= 400:
            raise RuntimeError(self._extract_error_message(body, "", status_code))
        return status_code, headers, body

    def _run_gh_api(self, endpoint: str, include_headers: bool = True) -> tuple[int, dict[str, str], str]:
        token = self._ensure_token()
        if token is not None:
            return self._http_get(endpoint, token)

        cmd = ["gh", "api", "--method", "GET"]
        if include_headers:
            cmd.append("-i")
        cmd.append(endpoint)

        with self._semaphore:
            try:
                proc = self._runner(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
            except FileNotFoundError as exc:
                raise GhNotFoundError(
                    "GitHub CLI (`gh`) is not installed.\n"
                    "Install it from https://cli.github.com/ (for example: "
                    "`winget install GitHub.cli` on Windows, `brew install gh` on macOS, "
                    "or `sudo apt install gh` on Debian/Ubuntu), then run `gh auth login`."
                ) from exc

        status_code, headers, body = (
            _split_http_response(proc.stdout)
            if include_headers
            else (0 if proc.returncode != 0 else 200, {}, proc.stdout)
        )
        combined_err = f"{proc.stderr}\n{body}"

        if _is_auth_failure(status_code, combined_err):
            raise GhAuthError(
                "You are not signed in to GitHub CLI (`gh`). Run `gh auth login` first."
            )

        if _is_rate_limit(status_code, headers, combined_err):
            raise RateLimitError(_parse_reset_header(headers))

        if proc.returncode != 0 or status_code >= 400:
            msg = self._extract_error_message(body, proc.stderr, status_code)
            raise RuntimeError(msg)

        return status_code, headers, body

    @staticmethod
    def _extract_error_message(body: str, stderr: str, status_code: int) -> str:
        try:
            payload = json.loads(body)
            if isinstance(payload, dict) and payload.get("message"):
                return f"HTTP {status_code}: {payload['message']}" if status_code else str(payload["message"])
        except json.JSONDecodeError:
            pass
        text = stderr.strip() or body.strip()
        if status_code:
            return f"HTTP {status_code}: {text}" if text else f"HTTP {status_code}"
        return text or "gh api failed"

    def get_json(self, endpoint: str) -> Any:
        """Send a single GET request via `gh api` and return parsed JSON."""
        _, _, body = self._run_gh_api(endpoint, include_headers=True)
        return json.loads(body)

    def get_paginated(self, endpoint: str, list_key: str | None = None) -> list[dict[str, Any]]:
        """Follow Link rel=next pages (100 per page) and combine results."""
        next_ep: str | None = _with_per_page(endpoint, 100)
        items: list[dict[str, Any]] = []
        while next_ep:
            _, headers, body = self._run_gh_api(next_ep, include_headers=True)
            data = json.loads(body)
            if list_key is None:
                if isinstance(data, list):
                    items.extend(data)
                else:
                    raise RuntimeError(f"Expected list response from {next_ep}")
            else:
                if isinstance(data, dict):
                    items.extend(data.get(list_key) or [])
                else:
                    raise RuntimeError(f"Expected object response from {next_ep}")
            next_ep = _next_page_endpoint(headers.get("link"))
        return items

    def get_status_all(self, owner: str, repo: str, sha: str) -> dict[str, Any]:
        """Fetch commit status, following pagination for statuses if needed."""
        next_ep: str | None = _with_per_page(f"repos/{owner}/{repo}/commits/{sha}/status", 100)
        statuses: list[dict[str, Any]] = []
        top_state = "pending"
        while next_ep:
            _, headers, body = self._run_gh_api(next_ep, include_headers=True)
            data = json.loads(body)
            if isinstance(data, dict):
                top_state = str(data.get("state") or top_state)
                statuses.extend(data.get("statuses") or [])
            next_ep = _next_page_endpoint(headers.get("link"))
        return {"state": top_state, "statuses": statuses}

    def _http_get_job_log(self, owner: str, repo: str, job_id: int, token: str) -> LogParseResult:
        path = f"/repos/{owner}/{repo}/actions/jobs/{job_id}/logs"
        req_headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "whoseturn/0.1.0",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        with self._semaphore:
            conn: http.client.HTTPSConnection | None = None
            redir_conn: http.client.HTTPSConnection | None = None
            try:
                for attempt in range(2):
                    conn = self._acquire_conn() if attempt == 0 else http.client.HTTPSConnection("api.github.com", timeout=30)
                    try:
                        conn.request("GET", path, headers=req_headers)
                        resp = conn.getresponse()
                        status = resp.status
                        headers = {k.lower(): v for k, v in resp.getheaders()}
                        if status in (301, 302, 303, 307, 308) and headers.get("location"):
                            resp.read()
                            self._release_conn(conn, headers)
                            conn = None
                            loc = urlsplit(headers["location"])
                            if loc.scheme != "https" or not loc.netloc:
                                return LogParseResult([], False, False)
                            redir_path = f"{loc.path}?{loc.query}" if loc.query else loc.path
                            redir_conn = http.client.HTTPSConnection(loc.netloc, timeout=45)
                            redir_conn.request(
                                "GET",
                                redir_path,
                                headers={"Accept-Encoding": "gzip", "User-Agent": "whoseturn/0.1.0"},
                            )
                            log_resp = redir_conn.getresponse()
                            if log_resp.status >= 400:
                                log_resp.read()
                                return LogParseResult([], False, False)
                            return self._stream_http_response_log(log_resp)
                        if status >= 400:
                            body = resp.read().decode("utf-8", errors="replace")
                            self._release_conn(conn, headers)
                            conn = None
                            if _is_auth_failure(status, body):
                                raise GhAuthError(
                                    "You are not signed in to GitHub CLI (`gh`). Run `gh auth login` first."
                                )
                            if _is_rate_limit(status, headers, body):
                                raise RateLimitError(_parse_reset_header(headers))
                            return LogParseResult([], False, False)
                        result = self._stream_http_response_log(resp)
                        self._release_conn(conn, {"connection": "close"})
                        conn = None
                        return result
                    except (http.client.HTTPException, OSError):
                        if conn is not None:
                            try:
                                conn.close()
                            except Exception:
                                pass
                            conn = None
                        if attempt == 1:
                            return LogParseResult([], False, False)
            finally:
                if redir_conn is not None:
                    try:
                        redir_conn.close()
                    except Exception:
                        pass
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
        return LogParseResult([], False, False)

    @staticmethod
    def _stream_http_response_log(resp: http.client.HTTPResponse) -> LogParseResult:
        enc = (resp.getheader("Content-Encoding") or "").lower()
        stream: Any = gzip.GzipFile(fileobj=resp) if enc == "gzip" else resp
        text_stream = io.TextIOWrapper(stream, encoding="utf-8", errors="replace")
        return parse_job_log(text_stream)

    def get_job_log_errors(self, owner: str, repo: str, job_id: int) -> LogParseResult:
        """Stream a job's raw log line by line once and extract errors."""
        key = (owner, repo, job_id)
        with self._cache_lock:
            cached = self._job_log_cache.get(key)
        if cached is not None:
            return cached

        token = self._ensure_token()
        if token is not None:
            result = self._http_get_job_log(owner, repo, job_id, token)
            with self._cache_lock:
                self._job_log_cache[key] = result
            return result

        cmd = ["gh", "api", "--method", "GET", f"repos/{owner}/{repo}/actions/jobs/{job_id}/logs"]
        with self._semaphore:
            try:
                proc = self._popen_factory(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
            except FileNotFoundError as exc:
                raise GhNotFoundError(
                    "GitHub CLI (`gh`) is not installed.\n"
                    "Install it from https://cli.github.com/ (for example: "
                    "`winget install GitHub.cli` on Windows, `brew install gh` on macOS, "
                    "or `sudo apt install gh` on Debian/Ubuntu), then run `gh auth login`."
                ) from exc

            try:
                assert proc.stdout is not None
                result = parse_job_log(proc.stdout)
                # Drain any remaining stdout cleanly so the subprocess does not SIGPIPE before exit.
                for _ in proc.stdout:
                    pass
                stderr_text = proc.stderr.read() if proc.stderr is not None else ""
                rc = proc.wait()
            finally:
                if proc.stdout is not None:
                    proc.stdout.close()
                if proc.stderr is not None:
                    proc.stderr.close()

        if rc != 0:
            if _is_auth_failure(0, stderr_text):
                raise GhAuthError(
                    "You are not signed in to GitHub CLI (`gh`). Run `gh auth login` first."
                )
            if _is_rate_limit(0, {}, stderr_text):
                reset_at = self._probe_rate_limit_reset()
                raise RateLimitError(reset_at)
            # Expired/unavailable logs (e.g. 410 Gone) become cant_tell instead of failing the PR.
            result = LogParseResult(errors=[], has_temporary_hint=False, had_fail_marker=False)

        with self._cache_lock:
            self._job_log_cache[key] = result
        return result

    def _probe_rate_limit_reset(self) -> int | None:
        try:
            data = self.get_json("rate_limit")
            core = (data.get("resources") or {}).get("core") or {}
            reset = core.get("reset")
            return int(reset) if reset is not None else None
        except Exception:
            return None

    def get_current_user_login(self) -> str:
        """Return the authenticated GitHub user's login (cached per client)."""
        with self._cache_lock:
            if self._current_user:
                return self._current_user
        data = self.get_json("user")
        login = data.get("login")
        if not login:
            raise GhAuthError("Could not determine authenticated GitHub user. Run `gh auth login`.")
        with self._cache_lock:
            self._current_user = str(login)
        return str(login)

    def search_open_prs(
        self, username: str | None = None, repo_filter: str | None = None
    ) -> list[PrTarget]:
        """List all open PRs authored by username (or the authenticated user)."""
        author = username or self.get_current_user_login()
        q_parts = ["is:pr", "is:open", f"author:{author}"]
        if repo_filter:
            q_parts.append(f"repo:{parse_repo_filter(repo_filter)}")
        query = quote(" ".join(q_parts), safe="")
        items = self.get_paginated(f"search/issues?q={query}", list_key="items")
        targets: list[PrTarget] = []
        for item in items:
            html_url = str(item.get("html_url") or "")
            try:
                parsed = parse_target(html_url)
            except ValueError:
                continue
            if isinstance(parsed, PrTarget):
                targets.append(parsed)
        return targets

    def search_open_issues(
        self, username: str | None = None, repo_filter: str | None = None
    ) -> tuple[str, list[dict[str, Any]]]:
        """List open issues involving username (authored, assigned, or commented)."""
        user = username or self.get_current_user_login()
        q_parts = ["is:issue", "is:open", f"involves:{user}"]
        if repo_filter:
            q_parts.append(f"repo:{parse_repo_filter(repo_filter)}")
        query = quote(" ".join(q_parts), safe="")
        items = self.get_paginated(f"search/issues?q={query}", list_key="items")
        return user, items

    def get_issue_last_comments(
        self, owner: str, repo: str, number: int, total_comments: int
    ) -> list[dict[str, Any]]:
        """Fetch only the last page of comments for an issue (1 request)."""
        if total_comments <= 0:
            return []
        last_page = ((total_comments - 1) // 100) + 1
        data = self.get_json(
            f"repos/{owner}/{repo}/issues/{number}/comments?per_page=100&page={last_page}"
        )
        return data if isinstance(data, list) else []

    def check_issue_item(
        self,
        item: dict[str, Any],
        username: str,
        open_pr_repos: set[str] | None = None,
    ) -> IssueAnalysis:
        """Analyze one issue search item, fetching its last comment page only when helpful."""
        repo_full = repo_from_issue(item)
        number = int(item.get("number") or 0)
        assignees = [
            str(a.get("login"))
            for a in (item.get("assignees") or [])
            if a and a.get("login")
        ]
        user_low = username.lower()
        assigned_to_other = bool(assignees) and not any(
            a.lower() == user_low for a in assignees
        )
        comments_count = int(item.get("comments") or 0)
        comments: list[dict[str, Any]] = []
        if not assigned_to_other and comments_count > 0 and "/" in repo_full:
            owner, repo = repo_full.split("/", 1)
            try:
                comments = self.get_issue_last_comments(owner, repo, number, comments_count)
            except WhoseturnError:
                raise
            except Exception as exc:
                raise PrFetchError(f"{repo_full}#{number}", str(exc)) from exc
        return analyze_issue(item, comments, username, open_pr_repos=open_pr_repos)

    def check_issue(
        self,
        target: IssueTarget,
        username: str | None = None,
        open_pr_repos: set[str] | None = None,
    ) -> IssueAnalysis:
        """Fetch and analyze a single explicit issue target."""
        user = username or self.get_current_user_login()
        try:
            issue = self.get_json(f"repos/{target.owner}/{target.repo}/issues/{target.number}")
            if issue.get("pull_request"):
                raise PrFetchError(target.label, "Target is a pull request, not an issue.")
            total_comments = int(issue.get("comments") or 0)
            comments = (
                self.get_issue_last_comments(
                    target.owner, target.repo, target.number, total_comments
                )
                if total_comments > 0
                else []
            )
        except WhoseturnError:
            raise
        except PrFetchError:
            raise
        except Exception as exc:
            raise PrFetchError(target.label, str(exc)) from exc
        return analyze_issue(issue, comments, user, open_pr_repos=open_pr_repos)

    def get_workflow_history(
        self,
        owner: str,
        repo: str,
        workflow_ref: str,
        cutoff_dt: datetime | None = None,
    ) -> list[dict[str, Any]]:
        key = (owner, repo, workflow_ref)
        with self._cache_lock:
            cached = self._workflow_history_cache.get(key)
        if cached is not None:
            return cached

        encoded = quote(workflow_ref, safe="")
        base_ep = f"repos/{owner}/{repo}/actions/workflows/{encoded}/runs"
        if cutoff_dt is not None:
            since = (cutoff_dt - timedelta(days=1)).strftime("%Y-%m-%d")
            base_ep = f"{base_ep}?created=>={since}"
        next_ep: str | None = _with_per_page(base_ep, 100)
        runs: list[dict[str, Any]] = []
        while next_ep:
            _, headers, body = self._run_gh_api(next_ep, include_headers=True)
            data = json.loads(body)
            page_runs = data.get("workflow_runs") or [] if isinstance(data, dict) else []
            runs.extend(page_runs)
            if cutoff_dt and page_runs:
                oldest_dt = parse_iso_timestamp(page_runs[-1].get("created_at"))
                if oldest_dt and oldest_dt < cutoff_dt:
                    break
            next_ep = _next_page_endpoint(headers.get("link"))

        with self._cache_lock:
            self._workflow_history_cache[key] = runs
        return runs

    def get_run_jobs(self, owner: str, repo: str, run_id: int) -> list[dict[str, Any]]:
        key = (owner, repo, run_id)
        with self._cache_lock:
            cached = self._run_jobs_cache.get(key)
        if cached is not None:
            return cached
        jobs = self.get_paginated(
            f"repos/{owner}/{repo}/actions/runs/{run_id}/jobs",
            list_key="jobs",
        )
        with self._cache_lock:
            self._run_jobs_cache[key] = jobs
        return jobs

    def check_pr(self, target: PrTarget) -> PullAnalysis:
        """Fetch all data for one PR and evaluate its verdict."""
        owner, repo, num = target.owner, target.repo, target.number
        base = f"repos/{owner}/{repo}"

        try:
            pull = self.get_json(f"{base}/pulls/{num}")
            if pull.get("mergeable") is None:
                self._sleep(2.0)
                pull = self.get_json(f"{base}/pulls/{num}")
        except WhoseturnError:
            raise
        except Exception as exc:
            raise PrFetchError(target.label, str(exc)) from exc

        head_sha = str(((pull.get("head") or {}).get("sha")) or "")
        base_ref = str(((pull.get("base") or {}).get("ref")) or "main")
        pr_author = str(((pull.get("user") or {}).get("login")) or "")
        pr_head_branch = str(((pull.get("head") or {}).get("ref")) or "")

        try:
            with ThreadPoolExecutor(max_workers=self._max_workers) as pool:
                fut_reviews = pool.submit(self.get_paginated, f"{base}/pulls/{num}/reviews")
                fut_comments = pool.submit(self.get_paginated, f"{base}/issues/{num}/comments")
                fut_runs = pool.submit(
                    self.get_paginated,
                    f"{base}/actions/runs?head_sha={quote(head_sha, safe='')}",
                    "workflow_runs",
                )
                fut_check_runs = pool.submit(
                    self.get_paginated,
                    f"{base}/commits/{quote(head_sha, safe='')}/check-runs",
                    "check_runs",
                )
                fut_status = pool.submit(self.get_status_all, owner, repo, head_sha)

                reviews = fut_reviews.result()
                comments = fut_comments.result()
                runs = fut_runs.result()
                check_runs = fut_check_runs.result()
                status = fut_status.result()

            needs_files = any(r.get("conclusion") == "startup_failure" for r in runs) or any(
                cr.get("conclusion") in ("failure", "timed_out")
                for cr in check_runs
            )
            has_changes_requested = any(
                r.get("state") == "CHANGES_REQUESTED"
                and (r.get("user") or {}).get("type") != "Bot"
                for r in reviews
            )
            files: list[dict[str, Any]] = []
            commits: list[dict[str, Any]] | None = None
            if needs_files or has_changes_requested:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    fut_files = (
                        pool.submit(self.get_paginated, f"{base}/pulls/{num}/files")
                        if needs_files
                        else None
                    )
                    fut_commits = (
                        pool.submit(self.get_paginated, f"{base}/pulls/{num}/commits")
                        if has_changes_requested
                        else None
                    )
                    if fut_files is not None:
                        files = fut_files.result()
                    if fut_commits is not None:
                        commits = fut_commits.result()
        except WhoseturnError:
            raise
        except Exception as exc:
            raise PrFetchError(target.label, str(exc)) from exc

        changed_files = {
            str(f.get("filename") or "").lstrip("./")
            for f in files
            if f.get("filename")
        }

        def analyze_failed_job(check_run: dict[str, Any], parent_run: dict[str, Any] | None) -> Finding:
            job_id = int(check_run["id"])
            check_name = str(check_run.get("name") or "job")
            job_url = check_run.get("details_url") or check_run.get("html_url")
            is_timed_out = check_run.get("conclusion") == "timed_out"

            wf_ref = (
                (
                    parent_run.get("workflow_id")
                    or PurePosixPath(str(parent_run.get("path") or "")).name
                )
                if parent_run is not None
                else None
            )
            if not wf_ref:
                this_log = self.get_job_log_errors(owner, repo, job_id)
                return compare_job_errors(
                    check_name=check_name,
                    job_url=job_url,
                    this_errors=this_log.errors,
                    base_runs_errors=[],
                    other_runs_errors=[],
                    changed_files=changed_files,
                    has_temporary_hint=this_log.has_temporary_hint or is_timed_out,
                    had_fail_marker=this_log.had_fail_marker,
                )

            run_dt = parse_iso_timestamp(parent_run.get("created_at"))
            cutoff_dt = run_dt - timedelta(days=14) if run_dt else None
            with ThreadPoolExecutor(max_workers=2) as pool:
                fut_log = pool.submit(self.get_job_log_errors, owner, repo, job_id)
                fut_hist = pool.submit(
                    self.get_workflow_history, owner, repo, str(wf_ref), cutoff_dt
                )
                this_log = fut_log.result()
                if not this_log.had_fail_marker or not this_log.errors:
                    return compare_job_errors(
                        check_name=check_name,
                        job_url=job_url,
                        this_errors=this_log.errors,
                        base_runs_errors=[],
                        other_runs_errors=[],
                        changed_files=changed_files,
                        has_temporary_hint=this_log.has_temporary_hint or is_timed_out,
                        had_fail_marker=this_log.had_fail_marker,
                    )
                history = fut_hist.result()
            base_runs, other_runs = select_comparison_runs(
                history,
                parent_run,
                base_ref=base_ref,
                pr_author=pr_author,
                pr_head_branch=pr_head_branch,
            )

            this_norms = {norm for _, norm in this_log.errors}
            base_runs_errors: list[tuple[str, set[str]]] = []
            other_runs_errors: list[dict[str, Any]] = []
            actors_by_norm: dict[str, set[str]] = {n: set() for n in this_norms}

            def _fetch_batch(b_slice: list[dict[str, Any]], o_slice: list[dict[str, Any]]) -> None:
                tasks: list[tuple[str, dict[str, Any]]] = [("base", r) for r in b_slice] + [
                    ("other", r) for r in o_slice
                ]
                if not tasks:
                    return
                with ThreadPoolExecutor(max_workers=self._max_workers) as pool:
                    fut_map = {
                        pool.submit(
                            self._errors_for_matching_job, owner, repo, int(r["id"]), check_name
                        ): (kind, r)
                        for kind, r in tasks
                    }
                    for fut in as_completed(fut_map):
                        kind, r = fut_map[fut]
                        errs = fut.result()
                        if errs is None:
                            continue
                        run_url = str(
                            r.get("html_url")
                            or f"https://github.com/{owner}/{repo}/actions/runs/{r['id']}"
                        )
                        if kind == "base":
                            base_runs_errors.append((run_url, errs))
                        else:
                            actor = str(((r.get("actor") or {}).get("login")) or "")
                            other_runs_errors.append(
                                {
                                    "actor": actor,
                                    "head_branch": str(r.get("head_branch") or ""),
                                    "url": run_url,
                                    "errors": errs,
                                }
                            )
                            if actor:
                                for n in this_norms & errs:
                                    actors_by_norm[n].add(actor)

            _fetch_batch(base_runs[:2], other_runs[:2])
            all_on_base = bool(
                base_runs_errors
                and all(any(n in errs for _, errs in base_runs_errors) for n in this_norms)
            )
            all_on_two_others = all(len(actors_by_norm[n]) >= 2 for n in this_norms)
            if not all_on_base and not all_on_two_others:
                _fetch_batch(base_runs[2:], other_runs[2:])

            return compare_job_errors(
                check_name=check_name,
                job_url=job_url,
                this_errors=this_log.errors,
                base_runs_errors=base_runs_errors,
                other_runs_errors=other_runs_errors,
                changed_files=changed_files,
                has_temporary_hint=this_log.has_temporary_hint or is_timed_out,
                had_fail_marker=this_log.had_fail_marker,
            )

        return analyze_pull_request(
            pull=pull,
            files=files,
            reviews=reviews,
            comments=comments,
            runs=runs,
            check_runs=check_runs,
            status=status,
            commits=commits,
            analyze_failed_job=analyze_failed_job,
        )

    def _errors_for_matching_job(
        self, owner: str, repo: str, run_id: int, job_name: str
    ) -> set[str] | None:
        jobs = self.get_run_jobs(owner, repo, run_id)
        for job in jobs:
            if job.get("name") == job_name and job.get("conclusion") in ("failure", "timed_out"):
                parsed = self.get_job_log_errors(owner, repo, int(job["id"]))
                return {norm for _, norm in parsed.errors}
        return None

    def check_targets(
        self,
        raw_targets: Iterable[str],
        repo_filter: str | None = None,
        on_progress: Callable[[int, int, str], None] | None = None,
        include_prs: bool = True,
        include_issues: bool = True,
    ) -> CheckResult:
        """Resolve CLI targets and check PRs and issues concurrently."""
        pr_targets: list[PrTarget] = []
        issue_targets: list[IssueTarget] = []
        user_queries: list[str | None] = []
        seen_pr_labels: set[str] = set()
        seen_issue_labels: set[str] = set()
        raw_list = list(raw_targets)
        normalized_repo = parse_repo_filter(repo_filter) if repo_filter else None

        if not raw_list:
            user_queries.append(None)
        else:
            for raw in raw_list:
                parsed = parse_target(raw)
                if isinstance(parsed, PrTarget):
                    if not include_prs:
                        continue
                    if normalized_repo and f"{parsed.owner}/{parsed.repo}" != normalized_repo:
                        continue
                    if parsed.label not in seen_pr_labels:
                        seen_pr_labels.add(parsed.label)
                        pr_targets.append(parsed)
                elif isinstance(parsed, IssueTarget):
                    if not include_issues:
                        continue
                    if normalized_repo and f"{parsed.owner}/{parsed.repo}" != normalized_repo:
                        continue
                    if parsed.label not in seen_issue_labels:
                        seen_issue_labels.add(parsed.label)
                        issue_targets.append(parsed)
                else:
                    user_queries.append(parsed)

        issue_search_items: list[tuple[str, dict[str, Any]]] = []
        if user_queries:
            if None in user_queries:
                self.get_current_user_login()
            for u in user_queries:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    fut_prs = (
                        pool.submit(self.search_open_prs, u, normalized_repo)
                        if include_prs
                        else None
                    )
                    fut_issues = (
                        pool.submit(self.search_open_issues, u, normalized_repo)
                        if include_issues
                        else None
                    )
                    if fut_prs is not None:
                        for t in fut_prs.result():
                            if t.label not in seen_pr_labels:
                                seen_pr_labels.add(t.label)
                                pr_targets.append(t)
                    if fut_issues is not None:
                        resolved_user, items = fut_issues.result()
                        for it in items:
                            repo_full = repo_from_issue(it)
                            lbl = f"{repo_full}#{it.get('number')}"
                            if lbl not in seen_issue_labels:
                                seen_issue_labels.add(lbl)
                                issue_search_items.append((resolved_user, it))

        analyses: list[PullAnalysis] = []
        issues: list[IssueAnalysis] = []
        errors: list[PrError] = []
        total = len(pr_targets) + len(issue_targets) + len(issue_search_items)
        if total == 0:
            return CheckResult(analyses=analyses, errors=errors, issues=issues)

        done = 0
        progress_lock = threading.Lock()

        def report_done(label: str) -> None:
            nonlocal done
            if on_progress is None:
                return
            with progress_lock:
                done += 1
                on_progress(done, total, label)

        pr_results_by_idx: dict[int, PullAnalysis | PrError] = {}
        if pr_targets:
            with ThreadPoolExecutor(max_workers=self._max_workers) as pool:
                future_map = {
                    pool.submit(self.check_pr, t): (idx, t)
                    for idx, t in enumerate(pr_targets)
                }
                for fut in as_completed(future_map):
                    idx, t = future_map[fut]
                    try:
                        pr_results_by_idx[idx] = fut.result()
                    except PrFetchError as exc:
                        pr_results_by_idx[idx] = PrError(target=exc.target, reason=exc.reason)
                    except WhoseturnError:
                        for pending in future_map:
                            pending.cancel()
                        raise
                    report_done(t.label)

            for idx in range(len(pr_targets)):
                item = pr_results_by_idx[idx]
                if isinstance(item, PrError):
                    errors.append(item)
                else:
                    analyses.append(item)

        open_pr_repos = {a.repo for a in analyses}
        total_issues = len(issue_targets) + len(issue_search_items)
        if total_issues:
            explicit_user: str | None = None
            if issue_targets:
                explicit_user = self.get_current_user_login()
            issue_results: dict[int, IssueAnalysis | PrError] = {}
            with ThreadPoolExecutor(max_workers=self._max_workers) as pool:
                fut_map: dict[Any, tuple[int, str]] = {}
                offset = 0
                for idx, it_target in enumerate(issue_targets):
                    fut = pool.submit(
                        self.check_issue, it_target, explicit_user, open_pr_repos
                    )
                    fut_map[fut] = (offset + idx, it_target.label)
                offset += len(issue_targets)
                for idx, (u, raw_item) in enumerate(issue_search_items):
                    lbl = f"{repo_from_issue(raw_item)}#{raw_item.get('number')}"
                    fut = pool.submit(self.check_issue_item, raw_item, u, open_pr_repos)
                    fut_map[fut] = (offset + idx, lbl)

                for fut in as_completed(fut_map):
                    idx, lbl = fut_map[fut]
                    try:
                        issue_results[idx] = fut.result()
                    except PrFetchError as exc:
                        issue_results[idx] = PrError(target=exc.target, reason=exc.reason)
                    except WhoseturnError:
                        for pending in fut_map:
                            pending.cancel()
                        raise
                    report_done(lbl)

            for idx in range(total_issues):
                res_item = issue_results[idx]
                if isinstance(res_item, PrError):
                    errors.append(res_item)
                else:
                    issues.append(res_item)

        return CheckResult(analyses=analyses, errors=errors, issues=issues)
