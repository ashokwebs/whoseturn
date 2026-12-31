# Contributing to whoseturn

Contributions are welcome!

## Running tests

`whoseturn` uses Python's standard library only and runs its entire test suite offline using saved GitHub API fixtures and mocked `gh` runners:

```bash
python3 -m unittest discover -s tests -v
```

Please keep `tests/fixtures/` unchanged unless adding a new fixture directory, and keep `whoseturn/rules.py` free of network calls so rule logic stays fast and deterministic to test.

## Design principles

- **Never claim `NOT YOUR FAULT` without proof.** When evidence is ambiguous, fall back to `CAN'T TELL` and link the log or check.
- **Read-only always.** All GitHub requests must remain `GET`-only.
- **Zero runtime dependencies.** Stick to Python 3.10+ standard library so installation works everywhere.
- **Sanitize untrusted text.** Strip ANSI escape sequences and control characters from PR titles, branches, and logs before display.
