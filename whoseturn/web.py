"""Local read-only web dashboard for whoseturn (`whoseturn --web`)."""

from __future__ import annotations

from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit
import webbrowser

from whoseturn import __version__
from whoseturn.github import CheckResult, GitHubClient, WhoseturnError, parse_repo_filter
from whoseturn.logs import sanitize_text
from whoseturn.show import _NEXT_HINTS


def safe_http_url(url: str | None) -> str:
    """Allow only http/https URLs in rendered links."""
    if not url:
        return ""
    cleaned = sanitize_text(url).strip()
    parsed = urlsplit(cleaned)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return cleaned
    return ""


def serialize_dashboard_payload(result: CheckResult) -> dict[str, Any]:
    """Convert CheckResult into sanitized JSON payload for the web UI."""
    prs = []
    for a in result.analyses:
        prs.append(
            {
                "repo": sanitize_text(a.repo),
                "number": a.number,
                "title": sanitize_text(a.title),
                "url": safe_http_url(a.url),
                "verdict": a.verdict,
                "reasons": list(a.reasons),
                "notes": [sanitize_text(n) for n in a.notes],
                "findings": [
                    {
                        "verdict": f.verdict,
                        "reason": f.reason,
                        "message": sanitize_text(f.message),
                        "detail": sanitize_text(f.detail)
                        if f.detail
                        else _NEXT_HINTS.get(f.reason),
                        "check_name": sanitize_text(f.check_name) if f.check_name else None,
                        "errors": [sanitize_text(e) for e in f.errors],
                        "proof": [u for p in f.proof if (u := safe_http_url(p))],
                    }
                    for f in a.findings
                ],
            }
        )

    issues = []
    for iss in result.issues:
        issues.append(
            {
                "repo": sanitize_text(iss.repo),
                "number": iss.number,
                "title": sanitize_text(iss.title),
                "url": safe_http_url(iss.url),
                "verdict": iss.verdict,
                "reason": iss.reason,
                "message": sanitize_text(iss.message),
                "next_hint": sanitize_text(iss.next_hint),
                "assignees": [sanitize_text(x) for x in iss.assignees],
                "notes": [sanitize_text(n) for n in iss.notes],
            }
        )

    errors = [
        {"target": sanitize_text(e.target), "reason": sanitize_text(e.reason)}
        for e in result.errors
    ]

    return {
        "version": __version__,
        "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "prs": prs,
        "issues": issues,
        "errors": errors,
    }


_DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>whoseturn — PR &amp; Issue Triage</title>
  <style>
    :root {
      --bg: #f6f8fa;
      --surface: #ffffff;
      --surface-2: #f0f3f6;
      --border: #d0d7de;
      --text: #1f2328;
      --muted: #656d76;
      --your-turn: #cf222e;
      --your-turn-bg: #ffebe9;
      --probably: #9a6700;
      --probably-bg: #fff8c5;
      --cant-tell: #8250df;
      --cant-tell-bg: #fbefff;
      --not-yours: #0969da;
      --not-yours-bg: #ddf4ff;
      --waiting: #1b7c83;
      --waiting-bg: #dafbe1;
      --running: #9a6700;
      --running-bg: #fff8c5;
      --green: #1a7f37;
      --green-bg: #dafbe1;
      --shadow: 0 1px 3px rgba(31, 35, 40, 0.08);
    }
    [data-theme="dark"] {
      --bg: #0d1117;
      --surface: #161b22;
      --surface-2: #21262d;
      --border: #30363d;
      --text: #e6edf3;
      --muted: #8b949e;
      --your-turn: #ff7b72;
      --your-turn-bg: rgba(248, 81, 73, 0.15);
      --probably: #d29922;
      --probably-bg: rgba(187, 128, 9, 0.15);
      --cant-tell: #d2a8ff;
      --cant-tell-bg: rgba(163, 113, 247, 0.15);
      --not-yours: #58a6ff;
      --not-yours-bg: rgba(56, 139, 253, 0.15);
      --waiting: #56d4dd;
      --waiting-bg: rgba(57, 211, 83, 0.12);
      --running: #e3b341;
      --running-bg: rgba(187, 128, 9, 0.15);
      --green: #3fb950;
      --green-bg: rgba(46, 160, 67, 0.15);
      --shadow: 0 1px 3px rgba(0, 0, 0, 0.35);
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }
    .wrap { max-width: 1120px; margin: 0 auto; padding: 24px 16px 48px; }
    header {
      display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
      gap: 12px; margin-bottom: 20px;
    }
    .brand { display: flex; align-items: center; gap: 10px; }
    .brand h1 { margin: 0; font-size: 22px; letter-spacing: -0.02em; }
    .pill {
      font-size: 12px; font-weight: 600; padding: 3px 9px; border-radius: 999px;
      background: var(--surface-2); border: 1px solid var(--border); color: var(--muted);
    }
    .actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
    button, select, input {
      font: inherit; font-size: 13px; border-radius: 8px;
      border: 1px solid var(--border); background: var(--surface); color: var(--text);
      padding: 7px 12px;
    }
    button { cursor: pointer; font-weight: 600; }
    button:hover { background: var(--surface-2); }
    button.primary { background: #1f883d; color: #fff; border-color: #1f883d; }
    button.primary:hover { filter: brightness(1.06); }
    button:disabled { opacity: 0.6; cursor: wait; }
    .summary-grid {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(135px, 1fr));
      gap: 10px; margin-bottom: 18px;
    }
    .stat-card {
      text-align: left; background: var(--surface); border: 1px solid var(--border);
      border-radius: 10px; padding: 12px 14px; box-shadow: var(--shadow);
      cursor: pointer; transition: transform 0.08s ease, border-color 0.12s ease;
    }
    .stat-card:hover { transform: translateY(-1px); border-color: var(--not-yours); }
    .stat-card.active { border-color: var(--not-yours); box-shadow: 0 0 0 2px var(--not-yours-bg); }
    .stat-num { font-size: 24px; font-weight: 700; line-height: 1.1; }
    .stat-lbl { font-size: 12px; color: var(--muted); margin-top: 4px; font-weight: 600; }
    .toolbar {
      display: flex; flex-wrap: wrap; gap: 10px; align-items: center;
      margin-bottom: 18px;
    }
    .tabs { display: flex; gap: 6px; }
    .tab.active { background: var(--text); color: var(--bg); border-color: var(--text); }
    .search { flex: 1 1 220px; min-width: 180px; }
    .section-title {
      font-size: 13px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.04em;
      color: var(--muted); margin: 22px 0 10px;
    }
    .card {
      background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
      padding: 16px; margin-bottom: 12px; box-shadow: var(--shadow);
    }
    .card-top {
      display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px; align-items: flex-start;
    }
    .repo-link { font-weight: 700; color: var(--text); text-decoration: none; font-size: 15px; }
    .repo-link:hover { text-decoration: underline; color: var(--not-yours); }
    .title-line { color: var(--muted); font-size: 13px; margin-top: 3px; }
    .badge {
      display: inline-block; font-size: 11px; font-weight: 700; padding: 3px 9px;
      border-radius: 999px; text-transform: uppercase; letter-spacing: 0.03em;
    }
    .v-your_turn { color: var(--your-turn); background: var(--your-turn-bg); }
    .v-probably_yours { color: var(--probably); background: var(--probably-bg); }
    .v-cant_tell { color: var(--cant-tell); background: var(--cant-tell-bg); }
    .v-not_yours { color: var(--not-yours); background: var(--not-yours-bg); }
    .v-waiting { color: var(--waiting); background: var(--waiting-bg); }
    .v-running { color: var(--running); background: var(--running-bg); }
    .v-green, .v-assigned_to_you { color: var(--green); background: var(--green-bg); }
    .v-assigned_to_other { color: var(--not-yours); background: var(--not-yours-bg); }
    .finding { border-top: 1px solid var(--border); margin-top: 12px; padding-top: 12px; }
    .finding-msg { font-size: 14px; font-weight: 600; }
    .next-box {
      margin-top: 8px; padding: 8px 11px; border-radius: 8px;
      background: var(--surface-2); font-size: 13px;
    }
    .err-box {
      margin-top: 8px; padding: 10px 12px; border-radius: 8px;
      background: var(--surface-2); border: 1px solid var(--border);
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 12px; overflow-x: auto; white-space: pre-wrap; word-break: break-word;
    }
    .links-row {
      margin-top: 8px; display: flex; flex-wrap: wrap; gap: 8px; align-items: center;
      font-size: 12px;
    }
    .chip-link {
      color: var(--not-yours); background: var(--not-yours-bg);
      padding: 3px 9px; border-radius: 6px; text-decoration: none; font-weight: 600;
    }
    .chip-link:hover { text-decoration: underline; }
    .note-tag {
      font-size: 11px; background: var(--surface-2); border: 1px solid var(--border);
      padding: 2px 7px; border-radius: 6px; color: var(--muted);
    }
    .empty {
      text-align: center; padding: 48px 16px; color: var(--muted);
      background: var(--surface); border: 1px dashed var(--border); border-radius: 12px;
    }
    .error-banner {
      padding: 12px 14px; border-radius: 10px; background: var(--your-turn-bg);
      color: var(--your-turn); border: 1px solid var(--your-turn); margin-bottom: 16px;
      font-weight: 600;
    }
    .meta-foot { font-size: 12px; color: var(--muted); }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div class="brand">
        <h1>whoseturn</h1>
        <span class="pill">Read-only · Local</span>
        <span id="status-pill" class="pill">Loading…</span>
      </div>
      <div class="actions">
        <button id="theme-btn" type="button" title="Toggle light/dark theme">Theme</button>
        <button id="refresh-btn" class="primary" type="button">Refresh</button>
      </div>
    </header>

    <div id="fatal-banner" class="error-banner" hidden></div>
    <div id="summary-grid" class="summary-grid"></div>

    <div class="toolbar">
      <div class="tabs">
        <button class="tab active" data-kind="all" type="button">All</button>
        <button class="tab" data-kind="prs" type="button">Pull Requests</button>
        <button class="tab" data-kind="issues" type="button">Issues</button>
      </div>
      <input id="search-input" class="search" type="search" placeholder="Filter by repo, title, or error…">
      <select id="repo-select"><option value="">All repositories</option></select>
    </div>

    <main id="content"><div class="empty">Checking your GitHub pull requests and issues…</div></main>
    <p id="meta-foot" class="meta-foot"></p>
  </div>

  <script>
    const PR_LABELS = {
      your_turn: "Your Turn",
      probably_yours: "Probably Yours",
      cant_tell: "Can't Tell",
      not_yours: "Not Your Fault",
      waiting: "Waiting",
      running: "Running",
      green: "All Good"
    };
    const ISSUE_LABELS = {
      assigned_to_you: "Assigned to You",
      your_turn: "Your Turn",
      waiting: "Waiting",
      assigned_to_other: "Assigned to Other"
    };

    const state = {
      data: null,
      kind: "all",
      verdictFilter: "",
      search: "",
      repo: ""
    };

    function applyTheme(dark) {
      document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
    }
    const prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    applyTheme(prefersDark);
    document.getElementById("theme-btn").addEventListener("click", () => {
      const cur = document.documentElement.getAttribute("data-theme") === "dark";
      applyTheme(!cur);
    });

    function safeLink(url, text) {
      const a = document.createElement("a");
      a.className = "chip-link";
      a.textContent = text;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      if (typeof url === "string" && (url.startsWith("https://") || url.startsWith("http://"))) {
        a.href = url;
      }
      return a;
    }

    function buildReplyText(pr) {
      const f = (pr.findings || [])[0];
      if (!f) return "";
      const proofs = (f.proof || []).slice(0, 3).join(", ");
      if (pr.verdict === "not_yours") {
        return `Hi! Checked this PR with whoseturn: ${f.message}${proofs ? " Proof: " + proofs : ""}`;
      }
      if (pr.verdict === "waiting") {
        return `Hi! Whenever you have a moment, this PR is waiting for workflow approval to run CI.`;
      }
      return "";
    }

    function render() {
      const data = state.data;
      if (!data) return;
      const prs = data.prs || [];
      const issues = data.issues || [];
      const errors = data.errors || [];

      document.getElementById("status-pill").textContent = `${prs.length} PRs · ${issues.length} Issues`;
      document.getElementById("meta-foot").textContent = `Updated ${data.fetched_at} · whoseturn v${data.version}`;

      // Populate repo dropdown
      const repoSel = document.getElementById("repo-select");
      const curRepo = state.repo;
      const repos = Array.from(new Set([...prs.map(p => p.repo), ...issues.map(i => i.repo)].filter(Boolean))).sort();
      repoSel.replaceChildren(new Option("All repositories", ""));
      for (const r of repos) repoSel.appendChild(new Option(r, r));
      repoSel.value = repos.includes(curRepo) ? curRepo : "";
      state.repo = repoSel.value;

      // Summary cards
      const counts = {
        your_turn: prs.filter(p => p.verdict === "your_turn").length + issues.filter(i => i.verdict === "your_turn" || i.verdict === "assigned_to_you").length,
        probably_yours: prs.filter(p => p.verdict === "probably_yours").length,
        cant_tell: prs.filter(p => p.verdict === "cant_tell").length,
        not_yours: prs.filter(p => p.verdict === "not_yours").length,
        waiting: prs.filter(p => p.verdict === "waiting").length + issues.filter(i => i.verdict === "waiting").length,
        running: prs.filter(p => p.verdict === "running").length,
        green: prs.filter(p => p.verdict === "green").length
      };
      const cardsMeta = [
        ["your_turn", "Action Needed", "v-your_turn"],
        ["probably_yours", "Probably Yours", "v-probably_yours"],
        ["cant_tell", "Can't Tell", "v-cant_tell"],
        ["not_yours", "Not Your Fault", "v-not_yours"],
        ["waiting", "Waiting", "v-waiting"],
        ["running", "Running", "v-running"],
        ["green", "All Good", "v-green"]
      ];
      const grid = document.getElementById("summary-grid");
      grid.replaceChildren();
      for (const [key, label, cls] of cardsMeta) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "stat-card" + (state.verdictFilter === key ? " active" : "");
        const num = document.createElement("div");
        num.className = "stat-num";
        num.textContent = String(counts[key] || 0);
        const lbl = document.createElement("div");
        lbl.className = "stat-lbl";
        lbl.textContent = label;
        btn.append(num, lbl);
        btn.addEventListener("click", () => {
          state.verdictFilter = state.verdictFilter === key ? "" : key;
          render();
        });
        grid.appendChild(btn);
      }

      const q = state.search.trim().toLowerCase();
      const matchSearch = (obj, extra = "") => {
        if (state.repo && obj.repo !== state.repo) return false;
        if (!q) return true;
        return `${obj.repo} #${obj.number} ${obj.title} ${extra}`.toLowerCase().includes(q);
      };

      const filteredPrs = (state.kind === "issues" ? [] : prs).filter(p => {
        if (state.verdictFilter && p.verdict !== state.verdictFilter) return false;
        const extra = (p.findings || []).map(f => `${f.message} ${(f.errors || []).join(" ")}`).join(" ");
        return matchSearch(p, extra);
      });

      const filteredIssues = (state.kind === "prs" ? [] : issues).filter(i => {
        if (state.verdictFilter) {
          if (state.verdictFilter === "your_turn") {
            if (i.verdict !== "your_turn" && i.verdict !== "assigned_to_you") return false;
          } else if (i.verdict !== state.verdictFilter) {
            return false;
          }
        }
        return matchSearch(i, i.message);
      });

      const main = document.getElementById("content");
      main.replaceChildren();

      if (filteredPrs.length) {
        const h = document.createElement("div");
        h.className = "section-title";
        h.textContent = `Pull Requests (${filteredPrs.length})`;
        main.appendChild(h);
        for (const pr of filteredPrs) main.appendChild(renderPrCard(pr));
      }

      if (filteredIssues.length) {
        const h = document.createElement("div");
        h.className = "section-title";
        h.textContent = `Issues (${filteredIssues.length})`;
        main.appendChild(h);
        for (const iss of filteredIssues) main.appendChild(renderIssueCard(iss));
      }

      if (errors.length && state.kind !== "issues") {
        const h = document.createElement("div");
        h.className = "section-title";
        h.textContent = `Could Not Check (${errors.length})`;
        main.appendChild(h);
        for (const er of errors) {
          const card = document.createElement("div");
          card.className = "card";
          const strong = document.createElement("strong");
          strong.textContent = `${er.target}: `;
          const span = document.createElement("span");
          span.textContent = er.reason;
          card.append(strong, span);
          main.appendChild(card);
        }
      }

      if (!filteredPrs.length && !filteredIssues.length && !errors.length) {
        const empty = document.createElement("div");
        empty.className = "empty";
        empty.textContent = "No matching pull requests or issues found.";
        main.appendChild(empty);
      }
    }

    function renderPrCard(pr) {
      const card = document.createElement("div");
      card.className = "card";
      const top = document.createElement("div");
      top.className = "card-top";
      const left = document.createElement("div");
      const link = document.createElement("a");
      link.className = "repo-link";
      link.textContent = `${pr.repo} #${pr.number}`;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      if (pr.url) link.href = pr.url;
      left.appendChild(link);
      if (pr.title) {
        const t = document.createElement("div");
        t.className = "title-line";
        t.textContent = pr.title;
        left.appendChild(t);
      }
      const right = document.createElement("div");
      right.style.display = "flex";
      right.style.gap = "6px";
      right.style.flexWrap = "wrap";
      for (const n of pr.notes || []) {
        const nt = document.createElement("span");
        nt.className = "note-tag";
        nt.textContent = n;
        right.appendChild(nt);
      }
      const badge = document.createElement("span");
      badge.className = `badge v-${pr.verdict}`;
      badge.textContent = PR_LABELS[pr.verdict] || pr.verdict;
      right.appendChild(badge);
      top.append(left, right);
      card.appendChild(top);

      for (const f of pr.findings || []) {
        const fb = document.createElement("div");
        fb.className = "finding";
        const msg = document.createElement("div");
        msg.className = "finding-msg";
        msg.textContent = f.message;
        fb.appendChild(msg);
        if (f.detail) {
          const nb = document.createElement("div");
          nb.className = "next-box";
          nb.textContent = f.detail;
          fb.appendChild(nb);
        }
        if (f.errors && f.errors.length) {
          const eb = document.createElement("pre");
          eb.className = "err-box";
          eb.textContent = f.errors.slice(0, 6).join("\\n") + (f.errors.length > 6 ? `\\n(+${f.errors.length - 6} more)` : "");
          fb.appendChild(eb);
        }
        if (f.proof && f.proof.length) {
          const lr = document.createElement("div");
          lr.className = "links-row";
          const lbl = document.createElement("span");
          lbl.className = "meta-foot";
          lbl.textContent = f.verdict === "not_yours" ? "Proof:" : "Links:";
          lr.appendChild(lbl);
          f.proof.slice(0, f.verdict === "not_yours" ? f.proof.length : 5).forEach((u, idx) => {
            lr.appendChild(safeLink(u, f.verdict === "not_yours" ? `Proof ${idx + 1}` : `Check ${idx + 1}`));
          });
          fb.appendChild(lr);
        }
        card.appendChild(fb);
      }

      const replyText = buildReplyText(pr);
      if (replyText && navigator.clipboard) {
        const row = document.createElement("div");
        row.className = "links-row";
        row.style.marginTop = "10px";
        const copyBtn = document.createElement("button");
        copyBtn.type = "button";
        copyBtn.textContent = "Copy polite update";
        copyBtn.addEventListener("click", async () => {
          await navigator.clipboard.writeText(replyText);
          copyBtn.textContent = "Copied!";
          setTimeout(() => { copyBtn.textContent = "Copy polite update"; }, 1500);
        });
        row.appendChild(copyBtn);
        card.appendChild(row);
      }
      return card;
    }

    function renderIssueCard(iss) {
      const card = document.createElement("div");
      card.className = "card";
      const top = document.createElement("div");
      top.className = "card-top";
      const left = document.createElement("div");
      const link = document.createElement("a");
      link.className = "repo-link";
      link.textContent = `${iss.repo} #${iss.number}`;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      if (iss.url) link.href = iss.url;
      left.appendChild(link);
      if (iss.title) {
        const t = document.createElement("div");
        t.className = "title-line";
        t.textContent = iss.title;
        left.appendChild(t);
      }
      const right = document.createElement("div");
      right.style.display = "flex";
      right.style.gap = "6px";
      for (const n of iss.notes || []) {
        const nt = document.createElement("span");
        nt.className = "note-tag";
        nt.textContent = n;
        right.appendChild(nt);
      }
      const badge = document.createElement("span");
      badge.className = `badge v-${iss.verdict}`;
      badge.textContent = ISSUE_LABELS[iss.verdict] || iss.verdict;
      right.appendChild(badge);
      top.append(left, right);
      card.appendChild(top);

      const fb = document.createElement("div");
      fb.className = "finding";
      const msg = document.createElement("div");
      msg.className = "finding-msg";
      msg.textContent = iss.message;
      fb.appendChild(msg);
      if (iss.next_hint) {
        const nb = document.createElement("div");
        nb.className = "next-box";
        nb.textContent = iss.next_hint;
        fb.appendChild(nb);
      }
      card.appendChild(fb);
      return card;
    }

    async function loadData(refresh = false) {
      const btn = document.getElementById("refresh-btn");
      const banner = document.getElementById("fatal-banner");
      btn.disabled = true;
      banner.hidden = true;
      document.getElementById("status-pill").textContent = refresh ? "Refreshing…" : "Checking…";
      try {
        const resp = await fetch(refresh ? "/api/check?refresh=1" : "/api/check", { cache: "no-store" });
        const payload = await resp.json();
        if (!resp.ok) {
          throw new Error(payload.error || `HTTP ${resp.status}`);
        }
        state.data = payload;
        render();
      } catch (err) {
        banner.textContent = String(err.message || err);
        banner.hidden = false;
        document.getElementById("status-pill").textContent = "Error";
      } finally {
        btn.disabled = false;
      }
    }

    document.getElementById("refresh-btn").addEventListener("click", () => loadData(true));
    document.getElementById("search-input").addEventListener("input", (e) => { state.search = e.target.value; render(); });
    document.getElementById("repo-select").addEventListener("change", (e) => { state.repo = e.target.value; render(); });
    for (const tab of document.querySelectorAll(".tab")) {
      tab.addEventListener("click", () => {
        for (const t of document.querySelectorAll(".tab")) t.classList.remove("active");
        tab.classList.add("active");
        state.kind = tab.dataset.kind;
        render();
      });
    }

    loadData(false);
  </script>
</body>
</html>
"""


def create_dashboard_server(
    client: GitHubClient,
    targets: list[str],
    repo_filter: str | None = None,
    include_prs: bool = True,
    include_issues: bool = True,
    port: int = 0,
) -> ThreadingHTTPServer:
    """Create a local-only read-only HTTP server for the whoseturn dashboard."""
    cache_lock = threading.Lock()
    cached_payload: dict[str, Any] | None = None
    norm_repo = parse_repo_filter(repo_filter) if repo_filter else None

    def fetch_payload(force_refresh: bool = False) -> dict[str, Any]:
        nonlocal cached_payload
        with cache_lock:
            if cached_payload is not None and not force_refresh:
                return cached_payload
        result = client.check_targets(
            targets,
            repo_filter=norm_repo,
            include_prs=include_prs,
            include_issues=include_issues,
        )
        payload = serialize_dashboard_payload(result)
        with cache_lock:
            cached_payload = payload
        return payload

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urlsplit(self.path)
            if parsed.path == "/":
                body = _DASHBOARD_HTML.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return

            if parsed.path == "/api/check":
                qs = parse_qs(parsed.query)
                force_refresh = qs.get("refresh", ["0"])[0] == "1"
                try:
                    payload = fetch_payload(force_refresh=force_refresh)
                    raw = json.dumps(payload).encode("utf-8")
                    self.send_response(HTTPStatus.OK)
                except WhoseturnError as exc:
                    raw = json.dumps({"error": str(exc)}).encode("utf-8")
                    self.send_response(HTTPStatus.BAD_GATEWAY)
                except Exception as exc:
                    raw = json.dumps({"error": str(exc)}).encode("utf-8")
                    self.send_response(HTTPStatus.INTERNAL_SERVER_ERROR)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw)
                return

            self.send_error(HTTPStatus.NOT_FOUND)

        def log_message(self, format: str, *args: object) -> None:
            return

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def serve_dashboard(
    client: GitHubClient,
    targets: list[str],
    repo_filter: str | None = None,
    include_prs: bool = True,
    include_issues: bool = True,
    port: int = 0,
    open_browser: Callable[[str], bool] = webbrowser.open,
    out: Any = None,
) -> int:
    """Run the local web dashboard until Ctrl+C."""
    server = create_dashboard_server(
        client=client,
        targets=targets,
        repo_filter=repo_filter,
        include_prs=include_prs,
        include_issues=include_issues,
        port=port,
    )
    actual_port = server.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/"
    if out is not None:
        print(f"whoseturn dashboard running at {url} (Ctrl+C to stop)", file=out, flush=True)
    try:
        open_browser(url)
    except Exception:
        pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
