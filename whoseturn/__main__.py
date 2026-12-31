"""CLI entry point and exit-code handling for whoseturn."""

from __future__ import annotations

import argparse
import sys
from typing import Sequence, TextIO

from whoseturn import __version__
from whoseturn.github import GitHubClient, WhoseturnError, parse_repo_filter, parse_target
from whoseturn.show import format_json, format_text, should_use_color


def _configure_utf8_stdio(out: TextIO, err: TextIO) -> None:
    """Ensure Unicode output does not fail on legacy Windows/locale consoles."""
    for stream in (out, err):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="whoseturn",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Saw a red X on your GitHub pull request? Find out whether it is yours to fix,\n"
            "waiting on a maintainer, or already broken for everyone else — with proof."
        ),
        epilog=(
            "examples:\n"
            "  whoseturn                                      check all your open PRs\n"
            "  whoseturn octocat                              check another user's open PRs\n"
            "  whoseturn --repo owner/repo                    check your open PRs in one repo\n"
            "  whoseturn owner/repo#123                       check one PR by shorthand\n"
            "  whoseturn https://github.com/o/r/pull/123      check one PR by URL\n"
            "  whoseturn --json                               machine-readable JSON output"
        ),
    )
    parser.add_argument(
        "targets",
        nargs="*",
        help="GitHub username, owner/repo#123, or PR URL (default: your open PRs).",
    )
    parser.add_argument(
        "--repo",
        help="Filter open PRs to a single repository (owner/repo).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output machine-readable JSON.",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI colour output.",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Hide interactive progress updates on stderr.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    client: GitHubClient | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    if stdout is None or stderr is None:
        _configure_utf8_stdio(out, err)

    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    if args.repo is not None:
        try:
            parse_repo_filter(args.repo)
        except ValueError as exc:
            print(f"error: {exc}", file=err)
            return 2

    for target in args.targets:
        try:
            parse_target(target)
        except ValueError as exc:
            print(f"error: {exc}", file=err)
            return 2

    err_isatty = getattr(err, "isatty", None)
    show_progress = bool(err_isatty and err_isatty() and not args.json and not args.quiet)
    last_len = 0

    def on_progress(done: int, total: int, label: str) -> None:
        nonlocal last_len
        if not show_progress:
            return
        msg = f"Checking PRs ({done}/{total}): {label}"
        pad = " " * max(0, last_len - len(msg))
        last_len = len(msg)
        err.write(f"\r{msg}{pad}")
        err.flush()

    def clear_progress() -> None:
        if show_progress and last_len:
            err.write(f"\r{' ' * last_len}\r")
            err.flush()

    gh_client = client or GitHubClient()
    try:
        result = gh_client.check_targets(
            args.targets,
            repo_filter=args.repo,
            on_progress=on_progress if show_progress else None,
        )
    except WhoseturnError as exc:
        clear_progress()
        print(f"error: {exc}", file=err)
        return 1
    except Exception as exc:
        clear_progress()
        print(f"error: {exc}", file=err)
        return 1
    finally:
        close_fn = getattr(gh_client, "close", None)
        if callable(close_fn):
            close_fn()

    clear_progress()
    if args.json:
        print(format_json(result), file=out)
    else:
        use_color = should_use_color(no_color_flag=args.no_color, stream=out)
        print(format_text(result, use_color=use_color), file=out)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
