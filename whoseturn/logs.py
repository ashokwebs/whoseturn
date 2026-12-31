"""GitHub Actions log parsing and error normalization (section 5, steps 1 and 2)."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable

_TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z\s?")
_ANSI_RE = re.compile(
    r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]"
)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")

_GROUP_RUN_PREFIX = "##[group]Run"
_FAIL_EXIT_PREFIX = "##[error]Process completed with exit code"

_ERROR_PATTERNS: tuple[re.Pattern[str], ...] = (
    # path:line: error: ... / path:line:col: error: ... / path:line: fatal error: ...
    re.compile(r"^(?:[A-Za-z]:)?[^:\s]+:\d+(?::\d+)?:\s*(?:fatal\s+)?error(?:\s*\[[^\]]+\])?:\s*\S.*"),
    # pytest summary line: FAILED path::test
    re.compile(r"^FAILED\s+\S+::\S+.*"),
    # pytest failure detail: E   SomeError: ...
    re.compile(r"^E\s{2,}\S.*"),
    # Rust compiler error: error[E0308]: ...
    re.compile(r"^error\[[A-Za-z0-9_]+\]:\s*\S.*"),
    # Rust cargo test: test foo::bar ... FAILED
    re.compile(r"^test\s+\S+\s+\.\.\.\s+FAILED$"),
    # TypeScript / MSBuild: path(12,5): error TS2345: ...
    re.compile(r"^(?:[A-Za-z]:)?[^\s(]+\(\d+,\d+\):\s*(?:fatal\s+)?error(?:\s+[A-Z0-9]+)?:\s*\S.*"),
    # Go test failure: --- FAIL: TestName
    re.compile(r"^---\s+FAIL:\s+\S+.*"),
    # Python unittest: FAIL: test_name (pkg.mod.TestClass)
    re.compile(r"^(?:FAIL|ERROR):\s+\S+\s+\([^)]+\)$"),
    # Jest / Vitest: FAIL src/foo.test.ts
    re.compile(r"^FAIL\s+\S+\.(?:test|spec)\.[A-Za-z0-9]+(?:\s.*)?$"),
    # Structured runner failure lines: [FAIL] ... / FAILED: ...
    re.compile(r"^\[FAIL\]\s+\S.*"),
    re.compile(r"^FAILED:\s+\S.*"),
)

_TEMP_FAILURE_RE = re.compile(
    r"(?:no space left on device|disk full|connection timed out|operation timed out|"
    r"tls handshake timeout|i/o timeout|etimedout|econnreset|econnrefused|"
    r"connection reset by peer|temporary failure in name resolution|"
    r"could not resolve host|network is unreachable|502 bad gateway|"
    r"503 service unavailable|504 gateway timeout|timed out)",
    re.IGNORECASE,
)

# Normalization regexes (section 5, step 2)
_RUNNER_HOME_RE = re.compile(
    r"(?:/home/runner/work/[^/\s]+/[^/\s]+/|"
    r"/home/runner/|"
    r"/Users/runner/work/[^/\s]+/[^/\s]+/|"
    r"/Users/runner/|"
    r"/__w/[^/\s]+/[^/\s]+/|"
    r"[A-Za-z]:\\a\\(?!_temp\\)[^\\\s]+\\[^\\\s]+\\|"
    r"[A-Za-z]:\\Users\\runneradmin\\)"
)
_TEMP_DIR_RE = re.compile(
    r"(?:/tmp/[^\s:]+|/private/var/folders/[^\s:]+|/var/folders/[^\s:]+|"
    r"/home/runner/work/_temp/[^\s:]+|/Users/runner/work/_temp/[^\s:]+|"
    r"[A-Za-z]:\\a\\_temp\\[^\s:]+|"
    r"[A-Za-z]:\\Users\\[^\\\s]+\\AppData\\Local\\Temp\\[^\s:]+)"
)
_WIN_PATH_SEP_RE = re.compile(r"(?<=[A-Za-z0-9_.-])\\(?=[A-Za-z0-9_.-])")
_HEX_ADDR_RE = re.compile(r"\b0x[0-9a-fA-F]+\b")
_PAREN_DURATION_RE = re.compile(r"\(\s*\d+(?:\.\d+)?\s*(?:ms|us|ns|s|m)\s*\)")
_DURATION_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:ms|us|ns|s)\b")
_LINE_COL_RE = re.compile(r"(?<=[^\s:]):\d+(?::\d+)?(?=:)")
_TS_LINE_COL_RE = re.compile(r"\(\d+,\d+\)(?=:)")
_WS_RE = re.compile(r"\s+")


@dataclass
class LogParseResult:
    """Result of scanning a job log once."""

    errors: list[tuple[str, str]]
    has_temporary_hint: bool
    had_fail_marker: bool


def sanitize_text(text: str) -> str:
    """Strip ANSI escape codes and control characters from untrusted text."""
    cleaned = _ANSI_RE.sub("", text)
    cleaned = cleaned.replace("\r", "")
    return _CONTROL_RE.sub("", cleaned)


def strip_log_prefix(line: str) -> str:
    """Remove leading GitHub Actions timestamp, ANSI colour codes, and control chars."""
    line = _TIMESTAMP_RE.sub("", line, count=1)
    return sanitize_text(line)


def is_error_line(line: str) -> bool:
    """Return True if a cleaned log line matches a known error format."""
    stripped = line.strip()
    if not stripped or stripped.startswith("##["):
        return False
    return any(pat.match(stripped) for pat in _ERROR_PATTERNS)


def normalize_error(line: str) -> str:
    """Normalize an error line for cross-run comparison (section 5, step 2)."""
    text = sanitize_text(line).strip()
    text = _TEMP_DIR_RE.sub("<tmp>", text)
    text = _RUNNER_HOME_RE.sub("", text)
    text = _WIN_PATH_SEP_RE.sub("/", text)
    text = _HEX_ADDR_RE.sub("<hex>", text)
    text = _PAREN_DURATION_RE.sub("(<time>)", text)
    text = _DURATION_RE.sub("<time>", text)
    text = _LINE_COL_RE.sub("", text)
    text = _TS_LINE_COL_RE.sub("", text)
    text = _WS_RE.sub(" ", text).strip()
    return text


def parse_job_log(lines: Iterable[str]) -> LogParseResult:
    """Scan a job log once, line by line, and extract errors from the failed step."""
    step_lines: list[str] = []
    saw_run_group = False
    saw_fail_marker = False
    any_temp_hint = False

    for raw_line in lines:
        clean = strip_log_prefix(raw_line.rstrip("\n"))
        if _TEMP_FAILURE_RE.search(clean):
            any_temp_hint = True
        if clean.startswith(_GROUP_RUN_PREFIX):
            step_lines = []
            saw_run_group = True
            continue
        if clean.startswith(_FAIL_EXIT_PREFIX):
            saw_fail_marker = True
            break
        if saw_run_group:
            step_lines.append(clean)

    if not saw_fail_marker:
        return LogParseResult(
            errors=[],
            has_temporary_hint=any_temp_hint,
            had_fail_marker=False,
        )

    errors: list[tuple[str, str]] = []
    step_temp_hint = False
    for line in step_lines:
        if _TEMP_FAILURE_RE.search(line):
            step_temp_hint = True
        if is_error_line(line):
            raw = line.strip()
            errors.append((raw, normalize_error(raw)))

    return LogParseResult(
        errors=errors,
        has_temporary_hint=step_temp_hint or (not saw_run_group and any_temp_hint),
        had_fail_marker=True,
    )


def parse_job_log_text(text: str) -> LogParseResult:
    """Parse a complete log string line by line without building extra copies."""
    return parse_job_log(text.splitlines())
